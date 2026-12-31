"""
Message management for Example Chatbot.

Two responsibilities, split by latency budget:

  prepare_messages_view  -- runs in `pre_model_hook` BEFORE every LLM call.
                            Pure transformation: trim tool messages from
                            completed turns, snap split to a HumanMessage
                            boundary, return the view. NO LLM CALL.

  maybe_update_summary   -- runs in `persist_user_memory` AFTER the user
                            has been answered. Optionally calls the LLM
                            (incremental when possible) to refresh the
                            rolling summary. Result is written to state +
                            store and used on the NEXT turn.
"""

from typing import List, Sequence, Optional, Tuple
from langchain_core.messages import (
    BaseMessage,
    SystemMessage,
    HumanMessage,
    AIMessage,
    ToolMessage,
)
from langchain_aws import ChatBedrockConverse

from example_chatbot.utils.logger import get_logger

logger = get_logger(__name__)


def msg_text(msg: BaseMessage) -> str:
    """Flatten a message's content (str or Bedrock block list) into plain text.

    ChatBedrockConverse returns AI content as a list of blocks
    ([{"type": "text", "text": "..."}]) for some models. Stringifying that
    list directly leaks JSON syntax into prompts and breaks summarization.
    """
    content = getattr(msg, "content", "")
    if isinstance(content, list):
        return " ".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        ).strip()
    return str(content).strip()


# Backwards-compat alias for in-module callers.
_msg_text = msg_text


def remove_tool_messages(messages: Sequence[BaseMessage]) -> List[BaseMessage]:
    """
    Remove tool messages and AI messages with tool calls SAFELY.

    Strategy:
    - Identify COMPLETED turns (HM -> ... -> AI final response -> HM)
    - Clean tool sequences from COMPLETED turns only
    - Keep current turn (incomplete/in-progress) untouched
    """
    if len(messages) <= 2:
        return list(messages)

    last_completed_turn_end = -1
    for i in range(len(messages) - 1):
        if isinstance(messages[i], AIMessage) and not messages[i].tool_calls:
            if i + 1 < len(messages) and isinstance(messages[i + 1], HumanMessage):
                last_completed_turn_end = i

    if last_completed_turn_end == -1:
        return list(messages)

    completed_turns = messages[: last_completed_turn_end + 1]
    current_turn = messages[last_completed_turn_end + 1 :]

    cleaned_completed = _remove_tool_messages_safe(completed_turns)
    return cleaned_completed + list(current_turn)


def _remove_tool_messages_safe(messages: Sequence[BaseMessage]) -> List[BaseMessage]:
    """Remove tool messages by complete SEQUENCES (AI(tool_calls) + ToolMessages)."""
    result = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        if isinstance(msg, AIMessage) and msg.tool_calls:
            i += 1
            while i < len(messages) and isinstance(messages[i], ToolMessage):
                i += 1
            continue
        if isinstance(msg, ToolMessage):
            logger.warning(f"Found orphan ToolMessage at index {i}, removing it")
            i += 1
            continue
        result.append(msg)
        i += 1
    return result


def _safe_split_index(messages: Sequence[BaseMessage], target_keep: int) -> int:
    """
    Return the start index for the 'most recent' slice, snapped to a
    HumanMessage boundary so we never start mid-tool-sequence.

    The slice must always contain at least the last HumanMessage — if
    snapping forward would walk past it (e.g. because the current turn
    has more tool messages than `target_keep`), we fall back to the last
    HumanMessage instead of returning len(messages) (which produces an
    empty slice and causes the agent to lose all context).
    """
    # Find the index of the last HumanMessage — the hard floor.
    last_human_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage):
            last_human_idx = i
            break

    # If there's no HumanMessage at all, keep everything.
    if last_human_idx == -1:
        return 0

    idx = max(0, len(messages) - target_keep)

    # Snap forward to the next HumanMessage boundary.
    while idx < len(messages) and not isinstance(messages[idx], HumanMessage):
        idx += 1

    # Safety: if snap walked past (or to) the last human message, fall back
    # to that last human message so the slice is never empty.
    if idx >= len(messages) or idx > last_human_idx:
        idx = last_human_idx

    return idx


def prepare_messages_view(
    messages: Sequence[BaseMessage],
    *,
    most_recent_count: int = 5,
    summarize_threshold: int = 20,
) -> List[BaseMessage]:
    """
    Trim a message history into the slice the LLM should see THIS turn.

    Stages:
      1. Drop orphan ToolMessages globally 
      2. <= 2 messages: keep all.
      3. > 2: strip completed-turn tool sequences (AI(tool_calls) + their
         ToolMessages) so the LLM doesn't pay for old tool noise.
      4. <= summarize_threshold: keep all cleaned messages.
      5. > summarize_threshold: keep most recent messages (snapped to a
         HumanMessage boundary). 
    """
    messages_list = validate_and_fix_tool_messages(messages)
    total_count = len(messages_list)
    logger.debug("prepare_messages_view: total=%d", total_count)

    if total_count <= 2:
        return messages_list

    messages_list = remove_tool_messages(messages_list)
    if len(messages_list) <= summarize_threshold:
        return messages_list

    split = _safe_split_index(messages_list, most_recent_count)
    result = messages_list[split:]

    # Safety guard: never return a slice that is empty or has no HumanMessage.
    # If that somehow still happens (e.g. every message is a ToolMessage),
    # fall back to the full cleaned list so the LLM always has context.
    has_human = any(isinstance(m, HumanMessage) for m in result)
    if not result or not has_human:
        logger.warning(
            "prepare_messages_view: trimmed slice empty or missing HumanMessage "
            "(total=%d, split=%d) — falling back to full cleaned list",
            len(messages_list),
            split,
        )
        return messages_list

    return result


def _format_for_summary(messages: Sequence[BaseMessage]) -> str:
    parts: List[str] = []
    for msg in messages:
        text = _msg_text(msg)
        if not text:
            continue
        if isinstance(msg, HumanMessage):
            parts.append(f"User: {text}")
        elif isinstance(msg, AIMessage):
            parts.append(f"Assistant: {text}")
    return "\n".join(parts)


def create_conversation_summary(
    messages: Sequence[BaseMessage],
    llm: ChatBedrockConverse,
) -> Optional[str]:
    """Full-history summarization. Returns None on failure or empty input."""
    conversation_text = _format_for_summary(messages)
    if not conversation_text:
        return None

    prompt = f"""Summarize the following technical support conversation concisely.
Keep key technical details, issues discussed, solutions provided, and document references mentioned.
Use the same language as the conversation (Vietnamese or English).

Conversation:
{conversation_text}

Concise Summary:"""

    try:
        response = llm.invoke([HumanMessage(content=prompt)])
        summary = _msg_text(response)
        if not summary:
            return None
        logger.info(f"Generated full summary ({len(summary)} chars)")
        return summary
    except Exception as e:
        logger.error(f"Failed to generate summary: {e}")
        return None


def _incremental_summary(
    existing_summary: str,
    delta_messages: Sequence[BaseMessage],
    llm: ChatBedrockConverse,
) -> Optional[str]:
    """Merge new turns into an existing summary without reprocessing the full history."""
    delta_text = _format_for_summary(delta_messages)
    if not delta_text:
        return None

    prompt = f"""You are updating a rolling summary of a technical support conversation.
Merge the new turns into the existing summary. Do NOT just append: rewrite cleanly,
preserving key technical details, issues, solutions, and document references.
Use the same language as the conversation (Vietnamese or English).

Existing summary:
{existing_summary}

New turns to incorporate:
{delta_text}

Updated concise summary:"""

    try:
        response = llm.invoke([HumanMessage(content=prompt)])
        summary = _msg_text(response)
        if not summary:
            return None
        logger.info(
            f"Incrementally updated summary ({len(summary)} chars, "
            f"delta={len(delta_messages)} msgs)"
        )
        return summary
    except Exception as e:
        logger.error(f"Failed to update summary incrementally: {e}")
        return None


def maybe_update_summary(
    messages: Sequence[BaseMessage],
    llm: ChatBedrockConverse,
    *,
    existing_summary: Optional[str] = None,
    summary_message_count: int = 0,
    most_recent_count: int = 5,
    summarize_threshold: int = 20,
    refresh_every: int = 5,
) -> Tuple[Optional[str], int]:
    """
    Generate or refresh the rolling summary if it's stale enough to be worth it.

    Args:
        messages: Full message history (raw, may include tool messages).
        llm: Summarization model.
        existing_summary: The summary saved on the previous turn, if any.
        summary_message_count: Cleaned-list index up to which `existing_summary` covers.
        most_recent_count: Trailing window kept verbatim (ignored by summarizer).
        summarize_threshold: Don't summarize until cleaned-list count exceeds this.
        refresh_every: Minimum new messages before refreshing an existing summary.

    Returns:
        (new_summary, new_count) when a fresh summary was produced.
        (None, summary_message_count) when nothing changed (cache hit, below
        threshold, empty delta, or LLM failure).
    """
    cleaned = remove_tool_messages(list(messages))
    if len(cleaned) <= summarize_threshold:
        return None, summary_message_count

    delta_size = len(cleaned) - summary_message_count
    if existing_summary and delta_size < refresh_every:
        logger.debug(
            f"summary cache hit: delta={delta_size} < refresh_every={refresh_every}"
        )
        return None, summary_message_count

    new_split = _safe_split_index(cleaned, most_recent_count)
    if new_split <= 0:
        return None, summary_message_count

    if existing_summary and 0 < summary_message_count <= new_split:
        delta = cleaned[summary_message_count:new_split]
        if delta:
            summary = _incremental_summary(existing_summary, delta, llm)
            if summary:
                return summary, new_split

    to_summarize = cleaned[:new_split]
    summary = create_conversation_summary(to_summarize, llm)
    if summary:
        return summary, new_split
    return None, summary_message_count


def inject_summary_as_message(
    messages: List[BaseMessage],
    summary: Optional[str],
    position: Optional[int] = None,
) -> List[BaseMessage]:
    """Inject summary as a SystemMessage. No-op when summary is empty/None."""
    if not summary:
        return messages

    summary_msg = SystemMessage(
        content=f"""<previous_conversation_summary>
{summary}
</previous_conversation_summary>"""
    )

    if position is None:
        position = 0

    return messages[:position] + [summary_msg] + messages[position:]


def validate_and_fix_tool_messages(messages: Sequence[BaseMessage]) -> List[BaseMessage]:
    """
    Validate messages to ensure all ToolMessages have corresponding AIMessage with tool_calls.
    Remove orphan ToolMessages that don't have a matching tool_use.

    This prevents Bedrock ValidationException:
    "tool_result block must have a corresponding tool_use block in the previous message"
    """
    if not messages:
        return []

    result = []
    available_tool_call_ids: set[str] = set()

    for i, msg in enumerate(messages):
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for tool_call in msg.tool_calls:
                available_tool_call_ids.add(tool_call.get("id"))
            result.append(msg)
            continue

        if isinstance(msg, ToolMessage):
            if msg.tool_call_id in available_tool_call_ids:
                result.append(msg)
            else:
                logger.warning(
                    f"[{i}] Removing orphan ToolMessage (id: {msg.tool_call_id}) "
                    f"- no matching tool_use found in previous messages"
                )
            continue

        result.append(msg)
        if isinstance(msg, HumanMessage):
            available_tool_call_ids.clear()

    removed = len(messages) - len(result)
    if removed > 0:
        logger.info(f"Removed {removed} orphan ToolMessage(s)")

    return result
