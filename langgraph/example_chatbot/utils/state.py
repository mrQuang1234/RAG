"""
State schema for the Example Chatbot multi-agent graph.

It carries:
  - the running conversation (`messages`)              
  — short-term memory
  - the orchestrator's classification (`intent`)
  - ticket bookkeeping (`ticket_id`, `ticket_status`, `resolved`)
  - a rolling conversation summary (`summary`) — produced by
    `message_manager.maybe_update_summary` (called from the
    `persist_user_memory` node, off the user-facing critical path)
    once history exceeds the summarize threshold.
"""

from typing import Annotated, Sequence, Optional, Literal
from typing_extensions import TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from langgraph.managed import RemainingSteps


class UserProfile(TypedDict, total=False):
    """Shape of the upstream UI's identity payload."""

    user_id: str        # internal alias of `username` (memory namespace + rate-limit key)
    username: str       # stable per-user identifier from the upstream auth step
    role: str        # group/role id from the upstream auth step


class AgentState(TypedDict, total=False):
    """State schema for the Example chatbot multi-agent graph."""

    messages: Annotated[Sequence[BaseMessage], add_messages]
    intent: str
    ticket_id: Optional[str]
    ticket_status: Optional[Literal["open", "resolved", "escalated"]]
    resolved: Optional[bool]
    failure_reason: Optional[Literal[
        "rate_limited", "anonymous_refused", "llm_error"
    ]]
    failure_detail: Optional[str]
    rate_limit_retry_after: Optional[float]
    remaining_steps: RemainingSteps
    summary: Optional[str]
    summary_message_count: Optional[int]
