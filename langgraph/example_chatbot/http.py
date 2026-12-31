"""
Custom HTTP routes added to the LangGraph API server.

Registered via ``langgraph.json``:
    { "http": { "app": "./example_chatbot/http.py:app" } }

Endpoint:
  - POST /feedback_tokens : mint presigned LangSmith feedback URLs for a run.
    The browser POSTs feedback directly to the returned URLs, so
    ``LANGSMITH_API_KEY`` never leaves this process.
    Docs: https://docs.langchain.com/langsmith/presigned-feedback-tokens

CORS is handled globally by the LangGraph server (``CORS_ALLOW_ORIGINS`` env);
do NOT add another CORSMiddleware here -- a user-side CORS middleware runs
BEFORE the global one and will override its allow-list, breaking the UI for
any origin not in this file.
"""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from example_chatbot.utils.logger import get_logger

logger = get_logger(__name__)

app = FastAPI(title="Example Chatbot — custom routes")

_DEFAULT_FEEDBACK_KEYS = ["thumbs_up", "thumbs_down"]
_TOKEN_TTL_HOURS = 24


class FeedbackTokensRequest(BaseModel):
    run_id: str = Field(..., description="LangSmith run_id of the assistant turn being rated")
    feedback_keys: list[str] = Field(
        default_factory=lambda: list(_DEFAULT_FEEDBACK_KEYS),
        description="Feedback keys to mint presigned URLs for",
    )


@app.post("/feedback_tokens")
def create_feedback_tokens(payload: FeedbackTokensRequest) -> dict[str, str]:
    """Mint presigned feedback URLs for a run.

    Returns a map ``{feedback_key: url}``. The browser POSTs ``{score, value,
    comment}`` directly to each URL without any auth -- the token IS the
    authorization, scoped to one run and one feedback key.
    """
    try:
        from datetime import timedelta

        from langsmith import Client
    except ImportError as exc:
        logger.error("langsmith SDK not installed: %s", exc)
        raise HTTPException(status_code=500, detail="LangSmith SDK unavailable")

    if not payload.feedback_keys:
        raise HTTPException(status_code=400, detail="feedback_keys must not be empty")

    try:
        tokens = Client().create_presigned_feedback_tokens(
            payload.run_id,
            feedback_keys=payload.feedback_keys,
            expiration=timedelta(hours=_TOKEN_TTL_HOURS),
        )
    except Exception as exc:
        logger.error("create_presigned_feedback_tokens failed for run %s: %s", payload.run_id, exc)
        raise HTTPException(status_code=502, detail=f"LangSmith error: {exc}")

    urls = {key: token.url for key, token in zip(payload.feedback_keys, tokens)}
    logger.info("minted %d feedback tokens for run=%s", len(urls), payload.run_id)
    return urls
