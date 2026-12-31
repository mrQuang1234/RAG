"""
Example Chatbot — Multi-Agent Orchestrator Graph.

Pipeline:
  START
    → rate_limit_gate    (refuse anonymous; enforce per-user quotas)
    → guardrail_gate     (Bedrock Guardrail input-side off-topic filter)
    → orchestrator       (classify intent on the latest human message)
    → [conditional]
        ├─ technical_support   (pre-hook: identity + history + summary)
        ├─ general_knowledge   (pre-hook: identity + history + summary)
        └─ create_ticket       (pre-hook: identity + history + summary)
    → persist_user_memory  (write fresh rolling summary to long-term store)
    → END

Failure / escalation path
  At any point a node can set `state.failure_reason` (rate-limited,
  Bedrock timeout/throttle, unhandled LLM error). The next conditional
  edge routes to ``auto_ticket``, which opens a ticket via the existing
  ``create_ticket`` tool — including a summary of the conversation so
  ops has context — and replies with the ticket id. The failure path
  skips ``persist_user_memory`` so a bad turn doesn't pollute long-term
  memory.

  Anonymous traffic is a different case: it's refused at the gate with
  a short error reply and the run ends — NO ticket is opened (we don't
  want to flood ops with tickets from misconfigured clients that forgot
  to attach identity).

Memory scoping
  • Short-term (per-thread)  — `messages`, `intent`, `ticket_*` live in
                                AgentState and are persisted by the
                                checkpointer (Postgres in prod).
  • Long-term  (per-user)    — keyed by `user_id` in the BaseStore under
                                namespace ("user", user_id, "profile").
                                Read lazily by the pre-hook on the first
                                turn of a thread; written by
                                persist_user_memory whenever a fresh
                                summary is computed.

User identity
  Authentication is handled by the upstream custom UI. The UI passes
  the resolved identity (`username`, `role`) to LangGraph via
  `config["configurable"]` on every invocation. `username` is the
  stable per-user identifier supplied by the client and is used as the
  long-term-memory namespace key and the rate-limit bucket key.
  `role` is the user's role/group. We read both directly from the
  runtime config inside the pre-hook and the persist node — there is
  no `attach_user` node and no `user` field in state, because identity
  is per-run context, not mutable conversation data. Anonymous traffic
  (missing `username`) is refused at the rate_limit_gate.

Rate limiting
  • Per-user sliding-window limits (default 20/min + 500/day) live in
    `utils/rate_limit.py`. Backend is Redis in prod, in-memory for dev.
    Limits + backend are tunable via ECS env vars without code changes.

History management
  • `pre_model_hook` on each sub-agent calls `prepare_messages_view`
    immediately before the LLM, returning a trimmed view via
    `llm_input_messages` so state itself is never mutated by pruning.
    The hook NEVER calls the LLM -- summarization is deferred to
    `persist_user_memory` (off the user-facing critical path).
  • `persist_user_memory` runs `maybe_update_summary` AFTER the reply
    is produced. It re-summarizes only when at least
    `summary_refresh_every` new messages have accumulated since the
    last summary, and uses an incremental prompt (existing summary +
    delta) when possible to keep token cost low.
"""

import json
import os
from typing import Literal

import boto3
from botocore.exceptions import ClientError
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_aws import ChatBedrockConverse
from langgraph.config import get_config, get_store
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import create_react_agent

from example_chatbot.utils.config import config
from example_chatbot.utils.rate_limit import check_user
from example_chatbot.utils.state import AgentState, UserProfile
from example_chatbot.utils.message_manager import (
    prepare_messages_view,
    maybe_update_summary,
    inject_summary_as_message,
    msg_text as _msg_text,
)
from example_chatbot.utils.prompts import (
    ORCHESTRATOR_PROMPT,
    TECHNICAL_SUPPORT_PROMPT,
    GENERAL_KNOWLEDGE_PROMPT,
    TICKET_CREATION_PROMPT,
)
from example_chatbot.utils.tools import (
    create_ticket,
    get_retrieval_tools,
    get_location_tools,
    get_ticket_creation_tools,
)
from example_chatbot.utils.logger import get_logger

logger = get_logger(__name__)

config.validate()
logger.info("Configuration validated")

llm = ChatBedrockConverse(
    model_id=config.bedrock.model_id,
    temperature=config.bedrock.temperature,
    region_name=config.bedrock.region_name,
)
logger.info("LLM initialized: %s", config.bedrock.model_id)

# Bedrock Guardrail (input-side off-topic gate). ID/version come from
# the ECS task definition; on local dev they may be unset, in which case the
# gate is a no-op (fail-open).
GUARDRAIL_ID = os.getenv("BEDROCK_GUARDRAIL_ID") or ""
GUARDRAIL_VERSION = os.getenv("BEDROCK_GUARDRAIL_VERSION") or "DRAFT"
_bedrock_runtime = boto3.client("bedrock-runtime", region_name=config.bedrock.region_name)
if GUARDRAIL_ID:
    logger.info("Guardrail enabled: id=%s version=%s", GUARDRAIL_ID, GUARDRAIL_VERSION)
else:
    logger.warning("BEDROCK_GUARDRAIL_ID not set — guardrail_gate will fail-open")

def _user_from_config(runtime_config: RunnableConfig | None) -> UserProfile:
    """Pull the upstream UI identity off RunnableConfig.

    Public contract with the calling client (the integrator's app):
      configurable.username  — stable per-user identifier (required)
      configurable.role   — user's role/group        (required)
    """
    configurable = (runtime_config or {}).get("configurable", {}) or {}
    nested = configurable.get("user") or {}
    username = nested.get("username") or configurable.get("username") or ""
    role = nested.get("role") or configurable.get("role") or ""
    return {
        "user_id": username or "anonymous",
        "username": username,
        "role": role,
    }


def _user_namespace(user: UserProfile) -> tuple[str, ...]:
    """Long-term memory namespace, keyed on `username` from the upstream UI."""
    return ("user", user.get("user_id") or "anonymous", "profile")


def _user_system_message(user: UserProfile) -> SystemMessage | None:
    """Render the authenticated user as a SystemMessage for the LLM."""
    username = user.get("username")
    if not username:
        return None
    return SystemMessage(
        content=(
            f"<authenticated_user>\n"
            f"  username: {username}\n"
            f"  role: {user.get('role', '')}\n"
            f"</authenticated_user>"
        )
    )


def _last_human_text(state: AgentState) -> str:
    """Return the latest user message as plain text."""
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage):
            return _msg_text(msg)
    return ""


def _last_assistant_text_before_last_human(state: AgentState) -> str:
    """Return the assistant reply that immediately precedes the latest user message.

    Used by the orchestrator to interpret short follow-ups like "có" / "ok"
    in context (e.g. a previous turn offered to open a ticket).
    """
    messages = state.get("messages", [])
    seen_human = False
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            if not seen_human:
                seen_human = True
                continue
            return ""
        if seen_human and isinstance(msg, AIMessage):
            text = _msg_text(msg)
            if text:
                return text
    return ""


def _conversation_summary(state: AgentState, max_turns: int = 6, max_chars: int = 1500) -> str:
    """Render a compact transcript of the most recent turns for ticket context.

    Prefers the rolling `state.summary` (already computed by the message
    manager) plus the last few turns verbatim, so ops sees both the
    long-arc context and the immediate cause of the escalation.
    """
    parts: list[str] = []

    rolling = state.get("summary")
    if rolling:
        parts.append(f"[earlier conversation summary]\n{rolling.strip()}")

    messages = list(state.get("messages") or [])
    # Walk from newest backwards collecting human / AI turns; skip tool noise.
    recent: list[str] = []
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            recent.append(f"USER: {_msg_text(msg)}")
        elif isinstance(msg, AIMessage):
            text = _msg_text(msg)
            if text:
                recent.append(f"ASSISTANT: {text}")
        if len(recent) >= max_turns:
            break

    if recent:
        parts.append("[recent turns]\n" + "\n".join(reversed(recent)))

    transcript = "\n\n".join(parts).strip() or "(no prior conversation)"
    if len(transcript) > max_chars:
        transcript = transcript[: max_chars - 3] + "..."
    return transcript


# Rate-limit gate (runs first; refuses anonymous + over-quota)

_FAILURE_RESET = {
    "failure_reason": None,
    "failure_detail": None,
    "rate_limit_retry_after": None,
}


def rate_limit_gate(state: AgentState) -> AgentState:
    """Reject anonymous traffic and enforce per-user sliding-window quotas.
    """
    user = _user_from_config(get_config())
    user_id = user.get("user_id", "anonymous")
    verdict = check_user(user_id)

    if verdict.allowed:
        return dict(_FAILURE_RESET)

    if verdict.reason == "anonymous_refused":
        logger.warning("rate_limit_gate: refusing anonymous request (no ticket)")
        return {
            "failure_reason": "anonymous_refused",
            "failure_detail": "Authenticated identity required from upstream UI.",
            "rate_limit_retry_after": None,
        }

    logger.warning(
        "rate_limit_gate: user %s blocked (%s, retry_after=%.1fs)",
        user_id,
        verdict.reason,
        verdict.retry_after_seconds,
    )
    return {
        "failure_reason": "rate_limited",
        "failure_detail": f"Quota exceeded ({verdict.reason}).",
        "rate_limit_retry_after": verdict.retry_after_seconds,
    }


def route_after_gate(
    state: AgentState,
) -> Literal["guardrail_gate", "auto_ticket", "refuse_anonymous"]:
    reason = state.get("failure_reason")
    if reason == "anonymous_refused":
        return "refuse_anonymous"
    if reason:
        return "auto_ticket"
    return "guardrail_gate"


def refuse_anonymous(state: AgentState) -> AgentState:
    """Reply with a short auth-required message and end the run — no ticket.
    """
    return {
        "messages": [
            AIMessage(
                content=(
                    "This service requires sign-in. "
                    "Please log in through the Example portal and try again."
                )
            )
        ]
    }


_OFF_TOPIC_FALLBACK = (
    "Mình chỉ hỗ trợ câu hỏi IT: sự cố kỹ thuật, chính sách IT, thông tin "
    "liên hệ và mở ticket. Bạn vui lòng đặt lại câu hỏi trong phạm vi này nhé."
)


def guardrail_gate(state: AgentState) -> AgentState:
    """Apply the input-side Bedrock Guardrail to refuse off-topic requests.

    Off-topic is treated like anonymous traffic: short refusal, run ends,
    NO ticket opened (we don't want ops drowning in jokes / homework
    requests / generic chit-chat).
    """
    if not GUARDRAIL_ID:
        return {}

    text = _last_human_text(state)
    if not text:
        return {}

    try:
        resp = _bedrock_runtime.apply_guardrail(
            guardrailIdentifier=GUARDRAIL_ID,
            guardrailVersion=GUARDRAIL_VERSION,
            source="INPUT",
            content=[{"text": {"text": text}}],
        )
    except ClientError as exc:
        logger.warning("guardrail_gate: ApplyGuardrail failed-open: %s", exc)
        return {}

    if resp.get("action") != "GUARDRAIL_INTERVENED":
        return {}

    outputs = resp.get("outputs") or []
    blocked_msg = (outputs[0].get("text") if outputs else None) or _OFF_TOPIC_FALLBACK
    logger.info("guardrail_gate: blocked off-topic input")
    return {
        "failure_reason": "off_topic",
        "failure_detail": "Input blocked by Bedrock Guardrail topic policy.",
        "messages": [AIMessage(content=blocked_msg)],
    }


def route_after_guardrail(
    state: AgentState,
) -> Literal["orchestrator", "refuse_off_topic"]:
    if state.get("failure_reason") == "off_topic":
        return "refuse_off_topic"
    return "orchestrator"


def refuse_off_topic(state: AgentState) -> AgentState:
    """Terminal node — refusal message was already attached by guardrail_gate.

    Clears the failure flag so it doesn't leak into long-term memory or
    confuse future turns on the same thread.
    """
    return dict(_FAILURE_RESET)


_RATE_LIMIT_MESSAGE = (
    "Bạn đã gửi quá nhiều câu hỏi trong thời gian ngắn. "
    "Vui lòng thử lại sau khoảng {retry_after}s."
)


def auto_ticket(state: AgentState) -> AgentState:
    """Notify the user about a transient failure — no ticket is opened.

    Both rate-limit hits and LLM errors surface the same throttling
    message; we no longer auto-create support tickets for these because
    they're almost always transient and were flooding ops.
    """
    user = _user_from_config(get_config())
    reason = state.get("failure_reason") or "llm_error"
    retry_after = state.get("rate_limit_retry_after") or 60.0

    user_message = _RATE_LIMIT_MESSAGE.format(retry_after=int(retry_after))

    logger.info(
        "auto_ticket: notified failure reason=%s user=%s (no ticket created)",
        reason,
        user.get("user_id"),
    )

    return {
        "messages": [AIMessage(content=user_message)],
        **_FAILURE_RESET,
    }


def orchestrator(state: AgentState) -> AgentState:
    """Classify the user's latest message into one of three intents."""
    last_human = _last_human_text(state)
    prev_ai = _last_assistant_text_before_last_human(state)

    if prev_ai:
        classifier_input = (
            f"<previous_assistant_message>\n{prev_ai}\n</previous_assistant_message>\n"
            f"<user_message>\n{last_human}\n</user_message>"
        )
    else:
        classifier_input = f"<user_message>\n{last_human}\n</user_message>"

    try:
        response = llm.invoke([
            SystemMessage(content=ORCHESTRATOR_PROMPT),
            HumanMessage(content=classifier_input),
        ])
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("ThrottlingException", "TooManyRequestsException"):
            logger.warning("orchestrator: Bedrock throttled (%s)", code)
            return {"failure_reason": "llm_error", "failure_detail": f"Throttled: {code}"}
        raise

    content = response.content
    if isinstance(content, list):
        content = " ".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        )
    intent = content.strip().lower().replace(" ", "_")
    if intent not in ("technical_support", "general_knowledge", "create_ticket"):
        intent = "technical_support"

    logger.info("Orchestrator intent: %s", intent)
    return {"intent": intent}


def route_by_intent(
    state: AgentState,
) -> Literal["technical_support", "general_knowledge", "create_ticket", "auto_ticket"]:
    if state.get("failure_reason"):
        return "auto_ticket"
    return state.get("intent", "technical_support")


def persist_user_memory(state: AgentState) -> AgentState:
    """Refresh the rolling summary (off the user-facing critical path) and persist it.

    Summarization runs HERE (after the sub-agent has already replied) so
    the user never waits for it. The fresh summary lands in state and in
    the long-term store, ready to be injected on the NEXT turn.
    """
    runtime_config = get_config()
    store = get_store()
    user = _user_from_config(runtime_config)
    user_id = user["user_id"]

    new_summary, new_count = maybe_update_summary(
        state.get("messages", []),
        llm=llm,
        existing_summary=state.get("summary"),
        summary_message_count=state.get("summary_message_count") or 0,
        most_recent_count=config.message_management.most_recent_count,
        summarize_threshold=config.message_management.summarize_threshold,
        refresh_every=config.message_management.summary_refresh_every,
    )

    update: dict = {}
    if new_summary:
        update["summary"] = new_summary
        update["summary_message_count"] = new_count

    summary_to_persist = new_summary or state.get("summary")
    if user_id != "anonymous" and store and summary_to_persist:
        store.put(_user_namespace(user), "summary", {"text": summary_to_persist})
        logger.info("persist_user_memory: stored profile summary for %s", user_id)

    return update


def make_pre_model_hook():
    """Build a pre_model_hook that prepares the LLM view -- NO LLM CALL.

    Summarization is deliberately deferred to `persist_user_memory` so the
    user-facing reply is never blocked by it. This hook only:
      1. Strips orphan ToolMessages.
      2. Trims the visible history (snapped to a HumanMessage boundary).
      3. Injects the existing rolling summary (from state, falling back to
         the long-term store) as a SystemMessage.
      4. Prepends the authenticated-user SystemMessage.
    """

    def pre_model_hook(state: AgentState) -> dict:
        runtime_config = get_config()
        store = get_store()
        user = _user_from_config(runtime_config)
        pruned = prepare_messages_view(
            state.get("messages", []),
            most_recent_count=config.message_management.most_recent_count,
            summarize_threshold=config.message_management.summarize_threshold,
        )

        summary_to_show = state.get("summary")
        if summary_to_show is None and store and user["user_id"] != "anonymous":
            item = store.get(_user_namespace(user), "summary")
            if item and item.value.get("text"):
                summary_to_show = item.value["text"]

        if summary_to_show:
            pruned = inject_summary_as_message(pruned, summary_to_show)

        user_msg = _user_system_message(user)
        if user_msg is not None:
            pruned = [user_msg] + pruned

        update: dict = {"llm_input_messages": pruned}
        if summary_to_show and not state.get("summary"):
            update["summary"] = summary_to_show
        return update

    return pre_model_hook


_pre_hook = make_pre_model_hook()

_technical_support_agent = create_react_agent(
    model=llm,
    tools=get_retrieval_tools() + get_location_tools(),
    prompt=TECHNICAL_SUPPORT_PROMPT,
    state_schema=AgentState,
    pre_model_hook=_pre_hook,
)

_general_knowledge_agent = create_react_agent(
    model=llm,
    tools=get_location_tools() + get_retrieval_tools(),
    prompt=GENERAL_KNOWLEDGE_PROMPT,
    state_schema=AgentState,
    pre_model_hook=_pre_hook,
)

_ticket_creation_agent = create_react_agent(
    model=llm,
    tools=get_ticket_creation_tools(),
    prompt=TICKET_CREATION_PROMPT,
    state_schema=AgentState,
    pre_model_hook=_pre_hook,
)


def _make_safe_subagent(agent, name: str):
    """Wrap a compiled ReAct sub-agent so timeouts/throttles route to auto_ticket.

    Bedrock errors otherwise bubble up and abort the whole run with no
    user-facing message; this turns them into a `failure_reason`
    update that the next conditional edge picks up.
    """

    def safe(state: AgentState) -> AgentState:
        try:
            return agent.invoke(state, get_config())
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("ThrottlingException", "TooManyRequestsException"):
                logger.warning("%s: Bedrock throttled (%s)", name, code)
                return {
                    "failure_reason": "llm_error",
                    "failure_detail": f"Bedrock throttled: {code}",
                }
            raise
        except Exception as exc:
            logger.error("%s: unhandled error: %s", name, exc, exc_info=True)
            return {
                "failure_reason": "llm_error",
                "failure_detail": str(exc)[:300],
            }

    safe.__name__ = name
    return safe


def _extract_ticket_from_messages(messages) -> dict:
    """Pull the latest create_ticket tool result out of a message list.

    The ticket-creation ReAct agent calls `create_ticket` as a tool, so its
    return value (with `ticket_id` and `status`) lands in a `ToolMessage` —
    not on state. Walk the messages newest-first, parse the JSON content of
    the most recent `create_ticket` ToolMessage, and surface `ticket_id` +
    `ticket_status` so they end up on `AgentState`.
    """
    for msg in reversed(messages or []):
        if not isinstance(msg, ToolMessage):
            continue
        if getattr(msg, "name", "") != "create_ticket":
            continue
        content = msg.content
        if isinstance(content, list):
            content = " ".join(
                block.get("text", "") if isinstance(block, dict) else str(block)
                for block in content
            )
        try:
            payload = json.loads(content) if isinstance(content, str) else content
        except (TypeError, ValueError):
            logger.warning("create_ticket ToolMessage was not JSON: %r", content)
            return {}
        if not isinstance(payload, dict):
            return {}
        ticket_id = payload.get("ticket_id")
        if not ticket_id:
            continue  # try the next-older invocation if this one failed
        status = payload.get("status") or "open"
        return {
            "ticket_id": str(ticket_id),
            "ticket_status": status if status in ("open", "resolved", "escalated") else "open",
        }
    return {}


def _wrap_ticket_creation_agent(agent):
    """Run the ticket-creation sub-agent, then surface ticket_id/status to state.

    Without this, the ToolMessage from `create_ticket` stays in messages but
    never makes it onto AgentState.ticket_id / ticket_status — downstream
    nodes (and the eventual response) wouldn't see the booking outcome.
    """
    safe = _make_safe_subagent(agent, "create_ticket")

    def run(state: AgentState) -> AgentState:
        result = safe(state)
        if not isinstance(result, dict):
            return result
        ticket_update = _extract_ticket_from_messages(result.get("messages") or [])
        if ticket_update:
            result = {**result, **ticket_update}
        return result

    run.__name__ = "create_ticket"
    return run


technical_support_agent = _make_safe_subagent(_technical_support_agent, "technical_support")
general_knowledge_agent = _make_safe_subagent(_general_knowledge_agent, "general_knowledge")
ticket_creation_agent = _wrap_ticket_creation_agent(_ticket_creation_agent)

logger.info("Sub-agents compiled: technical_support, general_knowledge, create_ticket")


def route_after_subagent(
    state: AgentState,
) -> Literal["persist_user_memory", "auto_ticket"]:
    return "auto_ticket" if state.get("failure_reason") else "persist_user_memory"


workflow = StateGraph(AgentState)

workflow.add_node("rate_limit_gate", rate_limit_gate)
workflow.add_node("refuse_anonymous", refuse_anonymous)
workflow.add_node("guardrail_gate", guardrail_gate)
workflow.add_node("refuse_off_topic", refuse_off_topic)
workflow.add_node("orchestrator", orchestrator)
workflow.add_node("technical_support", technical_support_agent)
workflow.add_node("general_knowledge", general_knowledge_agent)
workflow.add_node("create_ticket", ticket_creation_agent)
workflow.add_node("auto_ticket", auto_ticket)
workflow.add_node("persist_user_memory", persist_user_memory)

workflow.add_edge(START, "rate_limit_gate")
workflow.add_conditional_edges(
    "rate_limit_gate",
    route_after_gate,
    {
        "guardrail_gate": "guardrail_gate",
        "auto_ticket": "auto_ticket",
        "refuse_anonymous": "refuse_anonymous",
    },
)
workflow.add_edge("refuse_anonymous", END)
workflow.add_conditional_edges(
    "guardrail_gate",
    route_after_guardrail,
    {
        "orchestrator": "orchestrator",
        "refuse_off_topic": "refuse_off_topic",
    },
)
workflow.add_edge("refuse_off_topic", END)
workflow.add_conditional_edges(
    "orchestrator",
    route_by_intent,
    {
        "technical_support": "technical_support",
        "general_knowledge": "general_knowledge",
        "create_ticket": "create_ticket",
        "auto_ticket": "auto_ticket",
    },
)
_SUBAGENT_ROUTES = {
    "persist_user_memory": "persist_user_memory",
    "auto_ticket": "auto_ticket",
}
for _subagent_node in ("technical_support", "general_knowledge", "create_ticket"):
    workflow.add_conditional_edges(
        _subagent_node,
        route_after_subagent,
        _SUBAGENT_ROUTES,
    )
workflow.add_edge("auto_ticket", END)
workflow.add_edge("persist_user_memory", END)


graph = workflow.compile()

logger.info("Example multi-agent orchestrator graph compiled successfully")
