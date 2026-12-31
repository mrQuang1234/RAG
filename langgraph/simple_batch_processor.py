#!/usr/bin/env python3
"""
Batch processor for Example multi-agent chatbot with accuracy evaluation.

Graph flow being evaluated:
    attach_user → orchestrator → {technical_support | general_knowledge | create_ticket}
                → persist_user_memory → END

The graph is invoked anonymously (no upstream-UI identity in
`configurable`). To prevent `rate_limit_gate` from refusing those
calls, this script sets `RATE_LIMIT_ALLOW_ANONYMOUS=true` before
importing the chatbot — anonymous traffic then shares one bucket
under the "anonymous" key (still rate-limited per `RATE_LIMIT_*`
env vars). `persist_user_memory` short-circuits for the anonymous
user, so long-term memory in the BaseStore stays untouched.

Input CSV columns : id, question, expected_answer
Output CSV columns: id, question, expected_answer, generated_answer,
                    intent, tools_used, references,
                    accuracy_pct, accuracy_reason, success, ttft, processing_time
"""

import csv
import json
import time
import sys
import os
import random
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.append(os.path.dirname(__file__))

# Load .env BEFORE importing example_chatbot. The chatbot's config (BEDROCK_KB_ID,
# BEDROCK_MODEL_ID, RATE_LIMIT_*, …) is materialised at import time, so any env
# vars not set by the OS must be in os.environ before that import. `langgraph
# dev` loads .env automatically — running this script directly does not.
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
except ImportError:
    pass

# Bypass the rate_limit_gate's anonymous refusal during batch eval.
os.environ.setdefault("RATE_LIMIT_ALLOW_ANONYMOUS", "true")

try:
    from example_chatbot import graph
    import boto3
    from botocore.exceptions import ClientError
    from langchain_aws import ChatBedrockConverse
    from langchain_core.messages import HumanMessage, AIMessage, ToolMessage
    from example_chatbot.utils.config import config
except ImportError as e:
    print(f"Error importing chatbot modules: {e}")
    print("Make sure you're running this from the langgraph directory.")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Retry helper
# ---------------------------------------------------------------------------

def _retry(func, max_retries=5, base_delay=2.0, max_delay=90.0):
    """Exponential backoff retry for throttling errors."""
    for attempt in range(max_retries + 1):
        try:
            return func()
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code in ("ThrottlingException", "TooManyRequestsException") and attempt < max_retries:
                delay = min(base_delay * (2 ** attempt), max_delay) * (0.5 + random.random() * 0.5)
                print(f"  Throttled – retrying in {delay:.1f}s ({attempt+1}/{max_retries})…")
                time.sleep(delay)
            else:
                raise

# ---------------------------------------------------------------------------
# Agent invocation + response parsing
# ---------------------------------------------------------------------------

def _invoke_agent(question: str) -> tuple[dict, float]:
    """Invoke the multi-agent graph with a user question.

    Returns (final_state, time_to_first_token).

    TTFT = wall-clock until the first AI-generated message (with content
    or tool_calls) appears in the streamed state. State snapshots from
    pure-bookkeeping nodes (attach_user, orchestrator's intent write,
    persist_user_memory) are ignored so we measure the latency to real
    sub-agent output, not graph plumbing.

    Each invocation runs on a fresh `thread_id` so the checkpointer
    can't leak messages from a previous question into this one.
    """
    def _stream():
        start = time.time()
        ttft = None
        final_state = None
        seen_ai = 0
        thread_id = str(uuid.uuid4())

        for event in graph.stream(
            {"messages": [HumanMessage(content=question)]},
            config={"configurable": {"thread_id": thread_id}},
            stream_mode="values",
        ):
            final_state = event
            if ttft is None:
                ai_count = sum(1 for m in event.get("messages", []) if isinstance(m, AIMessage))
                if ai_count > seen_ai:
                    ttft = time.time() - start
                    seen_ai = ai_count
        return final_state, ttft or 0.0

    return _retry(_stream)


def _extract_text(content) -> str:
    """Extract plain text from message content (str or list of blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content) if content else ""


def _parse_response(response: dict) -> tuple[str, str, list[str], list[str]]:
    """
    Parse the multi-agent graph response.

    Returns (answer_text, intent, tools_used, references).
    """
    messages = response.get("messages", [])
    intent = response.get("intent", "unknown")
    tools_used: list[str] = []
    references: list[str] = []
    answer = ""

    for msg in messages:
        # AI messages — capture tool calls and final answer text
        if isinstance(msg, AIMessage):
            for tc in (msg.tool_calls or []):
                name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)
                if name and name not in tools_used:
                    tools_used.append(name)

            text = _extract_text(msg.content).strip()
            if text and not msg.tool_calls:
                answer = text

        # Tool result messages — extract citation sources
        elif isinstance(msg, ToolMessage):
            raw = msg.content or ""
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except (json.JSONDecodeError, ValueError):
                    pass
            if isinstance(raw, dict):
                for citation in raw.get("citations", []):
                    src = citation.get("source", "")
                    if src and src not in references:
                        references.append(src)

    # Fallback: take the last AI message with text
    if not answer:
        for msg in reversed(messages):
            if isinstance(msg, AIMessage):
                text = _extract_text(msg.content).strip()
                if text:
                    answer = text
                    break

    return answer, intent, tools_used, references

# ---------------------------------------------------------------------------
# LLM-as-judge accuracy evaluation
# ---------------------------------------------------------------------------

# Evaluator uses Claude Haiku — cheaper than the chatbot's Sonnet model and
# less prone to Bedrock throttling under parallel batch load. Override via
# BEDROCK_EVAL_MODEL_ID if needed.
_EVAL_MODEL_ID = os.getenv(
    "BEDROCK_EVAL_MODEL_ID",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
)
_eval_llm = ChatBedrockConverse(
    model=_EVAL_MODEL_ID,
    region_name=config.bedrock.region_name,
    temperature=0,
)

_EVAL_PROMPT = """\
You are an evaluator for a chatbot. Compare the GENERATED ANSWER to the EXPECTED ANSWER and Question and score the accuracy. Response in Vietnamese.

QUESTION: {question}

EXPECTED ANSWER:
{expected}

GENERATED ANSWER:
{generated}

Scoring criteria:
- 90-100: Fully correct, all key facts match
- 70-89 : Mostly correct, slight inaccuracies, generated answer contains more information than the expected answer is ok
- 50-69 : Partially correct, some key facts present but significant gaps
- 30-49 : Mostly incorrect, a few relevant points but significant errors
- 0-29  : Incorrect or completely off-topic

Respond with ONLY a JSON object, no other text:
{{"score": <integer 0-100>, "reason": "<one sentence>"}}"""


def _evaluate_accuracy(question: str, expected: str, generated: str) -> tuple[int, str]:
    """Returns (score 0-100, reason string)."""
    if not expected.strip():
        return -1, "No expected answer provided"
    if not generated.strip():
        return 0, "No generated answer"

    prompt = _EVAL_PROMPT.format(
        question=question,
        expected=expected,
        generated=generated,
    )
    try:
        result = _retry(lambda: _eval_llm.invoke(prompt))
        text = _extract_text(result.content) if hasattr(result, "content") else str(result)
        start, end = text.find("{"), text.rfind("}") + 1
        data = json.loads(text[start:end])
        return int(data["score"]), data.get("reason", "")
    except Exception as e:
        return -1, f"Evaluation error: {e}"


# ---------------------------------------------------------------------------
# Single-question processing
# ---------------------------------------------------------------------------

def process_single_question(q: dict) -> dict:
    start = time.time()
    try:
        response, ttft = _invoke_agent(q["question"])
        answer, intent, tools_used, references = _parse_response(response)
        score, reason = _evaluate_accuracy(q["question"], q.get("expected_answer", ""), answer)
        pct = f"{score}%" if score >= 0 else "N/A"
        return {
            "id": q["id"],
            "question": q["question"],
            "expected_answer": q.get("expected_answer", ""),
            "generated_answer": answer,
            "intent": intent,
            "tools_used": "; ".join(tools_used),
            "references": "; ".join(references),
            "accuracy_pct": pct,
            "accuracy_reason": reason,
            "success": True,
            "ttft": round(ttft, 3),
            "processing_time": round(time.time() - start, 2),
        }
    except Exception as e:
        return {
            "id": q["id"],
            "question": q["question"],
            "expected_answer": q.get("expected_answer", ""),
            "generated_answer": "",
            "intent": "error",
            "tools_used": "",
            "references": "",
            "accuracy_pct": "N/A",
            "accuracy_reason": str(e),
            "success": False,
            "ttft": 0.0,
            "processing_time": round(time.time() - start, 2),
        }

# ---------------------------------------------------------------------------
# Batch orchestration
# ---------------------------------------------------------------------------

FIELDNAMES = [
    "id", "question", "expected_answer", "generated_answer",
    "intent", "tools_used", "references",
    "accuracy_pct", "accuracy_reason",
    "success", "ttft", "processing_time",
]


def process_questions(input_file: str, output_file: str,
                      delay_between_batches: float = 6.0, batch_size: int = 3):
    questions = []
    with open(input_file, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            questions.append({
                "id": row.get("id", ""),
                "question": row.get("question", "").strip(),
                "expected_answer": row.get("expected_answer", "").strip(),
            })

    print(f"Loaded {len(questions)} questions from {input_file}")
    total_batches = (len(questions) + batch_size - 1) // batch_size
    results = []

    for b in range(total_batches):
        batch = questions[b * batch_size: (b + 1) * batch_size]
        print(f"\n=== Batch {b+1}/{total_batches} (Q{b*batch_size+1}–{b*batch_size+len(batch)}) ===")

        batch_results: dict[int, dict] = {}
        with ThreadPoolExecutor(max_workers=batch_size) as ex:
            futures = {ex.submit(process_single_question, q): i for i, q in enumerate(batch)}
            for future in as_completed(futures):
                i = futures[future]
                r = future.result()
                batch_results[i] = r
                status = "✓" if r["success"] else "✗"
                print(f"  {status} [{r['accuracy_pct']}] ({r['intent']}) {r['id']}: "
                      f"{r['question'][:50]}… (TTFT:{r['ttft']}s | Total:{r['processing_time']}s)")

        for i in sorted(batch_results):
            results.append(batch_results[i])

        if b < total_batches - 1:
            d = delay_between_batches * (0.8 + random.random() * 0.4)
            print(f"  Waiting {d:.1f}s…")
            time.sleep(d)

    with open(output_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(results)

    # Summary
    success = [r for r in results if r["success"]]
    scored  = [r for r in success if r["accuracy_pct"] != "N/A"]
    avg_pct = (sum(int(r["accuracy_pct"].rstrip('%')) for r in scored) / len(scored)) if scored else 0

    # Intent distribution
    intent_counts: dict[str, int] = {}
    for r in success:
        intent_counts[r["intent"]] = intent_counts.get(r["intent"], 0) + 1

    avg_ttft = (sum(r["ttft"] for r in success) / len(success)) if success else 0

    print(f"\n{'='*50}")
    print(f"Results saved to: {output_file}")
    print(f"Processed: {len(success)}/{len(results)} successfully")
    if scored:
        print(f"Average accuracy: {avg_pct:.1f}%")
    print(f"Average TTFT: {avg_ttft:.3f}s")
    print(f"Intent distribution: {intent_counts}")
    return results

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    if len(sys.argv) < 3:
        print("Usage: python simple_batch_processor.py <input_csv> <output_csv> [delay] [batch_size]")
        print("Input CSV columns : id, question, expected_answer")
        print("Output CSV columns: id, question, expected_answer, generated_answer,")
        print("                    intent, tools_used, references,")
        print("                    accuracy_pct, accuracy_reason, success, ttft, processing_time")
        sys.exit(1)

    input_file  = sys.argv[1]
    output_file = sys.argv[2]
    delay       = float(sys.argv[3]) if len(sys.argv) > 3 else 6.0
    batch_size  = int(sys.argv[4])   if len(sys.argv) > 4 else 3

    if not os.path.exists(input_file):
        print(f"Error: '{input_file}' not found")
        sys.exit(1)

    process_questions(input_file, output_file, delay, batch_size)


if __name__ == "__main__":
    main()
