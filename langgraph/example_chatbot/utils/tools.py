"""
Knowledge retrieval tools for Example Chatbot.

This module provides tools for retrieving technical documents from the
Example knowledge base using AWS Bedrock.
"""

import os
import json
import re
import boto3
from typing import Dict, List, Any, Optional
from langchain_core.tools import tool
from botocore.exceptions import ClientError

from example_chatbot.utils.config import config
from example_chatbot.utils.logger import get_logger

logger = get_logger(__name__)


class CitationEntry:
    """Represents a citation entry from knowledge base retrieval."""

    def __init__(
        self,
        content: str,
        source: str,
        page_number: Optional[float],
        score: float,
        preview_url: Optional[str] = None
    ):
        """
        Initialize a citation entry.

        Args:
            content: The text content or description of the document.
            source: Source URI (S3 or web location).
            page_number: Page number in the document (if applicable).
            score: Relevance score from the retrieval.
            preview_url: Presigned URL for previewing the document.
        """
        self.content = content
        self.source = source
        self.page_number = page_number
        self.score = score
        self.preview_url = preview_url

    def to_dict(self) -> Dict[str, Any]:
        """
        Convert citation entry to dictionary format.

        Returns:
            Dict containing citation information.
        """
        citation_dict = {
            "content": self.content,
            "source": self.source,
            "page_number": self.page_number,
            "score": self.score,
        }
        if self.preview_url:
            citation_dict["preview_url"] = self.preview_url
        return citation_dict

# Initialize AWS clients
try:
    bedrock_client = boto3.client(
        "bedrock-agent-runtime",
        region_name=config.bedrock.region_name
    )
    s3_client = boto3.client(
        "s3",
        region_name=config.bedrock.region_name
    )
    logger.info("AWS clients initialized successfully")
except Exception as e:
    logger.error(f"Failed to initialize AWS clients: {e}")
    raise


def _extract_content_from_result(result: Dict[str, Any]) -> str:
    """
    Extract content text based on content type.

    Args:
        result: Retrieval result from Bedrock.

    Returns:
        Extracted content text.
    """
    content = result.get("content", {})
    metadata = result.get("metadata", {})
    content_type = content.get("type", "")

    if content_type == "IMAGE":
        return metadata.get("x-amz-bedrock-kb-description", "")
    else:
        return content.get("text", "")


def _generate_preview_url(source_uri: str, page_number: Optional[float] = None, expiration: int = 3600) -> Optional[str]:
    """
    Generate a presigned URL for S3 objects to allow preview access.
    For PDF files, appends #page=N fragment to link to specific page.

    Args:
        source_uri: S3 URI (e.g., s3://bucket/key).
        page_number: Optional page number to link to (for PDF files).
        expiration: URL expiration time in seconds (default: 1 hour, max: 7 days).

    Returns:
        Presigned URL string or None if not an S3 URI.
    """
    if not source_uri.startswith("s3://"):
        # For web URLs, append page fragment if applicable
        if source_uri.startswith("http://") or source_uri.startswith("https://"):
            if page_number is not None and source_uri.lower().endswith('.pdf'):
                return f"{source_uri}#page={int(page_number)}"
            return source_uri
        return None

    try:
        # Parse S3 URI
        s3_uri = source_uri.replace("s3://", "")
        parts = s3_uri.split("/", 1)
        if len(parts) != 2:
            logger.warning(f"Invalid S3 URI format: {source_uri}")
            return None

        bucket, key = parts

        # Ensure expiration is within AWS limits (max 7 days = 604800 seconds)
        max_expiration = 604800
        safe_expiration = min(expiration, max_expiration)

        if safe_expiration != expiration:
            logger.warning(
                f"Expiration time {expiration}s exceeds maximum {max_expiration}s, "
                f"using {safe_expiration}s instead"
            )

        # Generate presigned URL
        presigned_url = s3_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=safe_expiration
        )

        # Append page number fragment for PDF files
        if page_number is not None and key.lower().endswith('.pdf'):
            presigned_url = f"{presigned_url}#page={int(page_number)}"

        logger.debug(f"Generated presigned URL for {source_uri} (expires in {safe_expiration}s)")
        return presigned_url

    except ClientError as e:
        error_code = e.response.get("Error", {}).get("Code", "Unknown")
        logger.error(
            f"Failed to generate presigned URL for {source_uri}: "
            f"AWS Error {error_code} - {e}"
        )
        return None
    except Exception as e:
        logger.error(f"Failed to generate presigned URL for {source_uri}: {e}")
        return None


def _create_citation_entry(result: Dict[str, Any]) -> CitationEntry:
    """
    Create a citation entry from a retrieval result.

    Args:
        result: Retrieval result from Bedrock.

    Returns:
        CitationEntry object.
    """
    location = result.get("location", {})
    metadata = result.get("metadata", {})
    score = result.get("score", 0.0)

    # Extract source URI
    source_uri = (
        location.get("s3Location", {}).get("uri")
        or location.get("webLocation", {}).get("url")
        or "Unknown Source"
    )

    # Extract page number. Bedrock KB returns this as 0-indexed, but PDF
    # viewers (and users) expect 1-indexed pages — without the +1 the
    # preview link lands one page earlier than the cited content.
    raw_page = metadata.get("x-amz-bedrock-kb-document-page-number")
    page_number = raw_page + 1 if raw_page is not None else None

    # Extract content
    content_text = _extract_content_from_result(result)

    # Generate preview URL with page number fragment
    preview_url = _generate_preview_url(source_uri, page_number)

    return CitationEntry(
        content=content_text,
        source=source_uri,
        page_number=page_number,
        score=score,
        preview_url=preview_url
    )


def _is_duplicate_citation(
    citation: CitationEntry,
    existing_citations: List[CitationEntry]
) -> bool:
    """
    Check if citation already exists in the list.

    Args:
        citation: Citation to check.
        existing_citations: List of existing citations.

    Returns:
        True if duplicate exists, False otherwise.
    """
    for existing in existing_citations:
        if (existing.source == citation.source and
                existing.page_number == citation.page_number):
            return True
    return False


def _retrieve_from_kb(query: str, kb_id: str, kb_name: str) -> Dict[str, Any]:
    """
    Internal helper function to retrieve documents from a specific knowledge base.

    Args:
        query: The search query for retrieving documents.
        kb_id: The knowledge base ID to query.
        kb_name: The name of the knowledge base (for logging).

    Returns:
        Dictionary containing:
            - citations: List of citation entries with content, metadata, and preview URLs.
    """
    logger.info(f"Retrieving documents from {kb_name} KB for query: {query}")

    try:
        # Call Bedrock retrieve API
        response = bedrock_client.retrieve(
            knowledgeBaseId=kb_id,
            retrievalQuery={"text": query},
            retrievalConfiguration={
                "vectorSearchConfiguration": {
                    "numberOfResults": config.retrieval.number_of_results,
                    "overrideSearchType": config.retrieval.search_type,
                }
            },
        )

        logger.debug(f"Received {len(response.get('retrievalResults', []))} results from {kb_name}")

        # Process retrieval results
        citations: List[CitationEntry] = []

        for result in response.get("retrievalResults", []):
            score = result.get("score", 0.0)

            # Filter by score threshold
            if score < config.retrieval.score_threshold:
                logger.debug(
                    f"Skipping result with score {score:.4f} "
                    f"(below threshold {config.retrieval.score_threshold})"
                )
                continue

            # Create citation entry
            citation = _create_citation_entry(result)

            # Check for duplicates
            if not _is_duplicate_citation(citation, citations):
                citations.append(citation)
                logger.debug(
                    f"Added citation from {citation.source} "
                    f"(page {citation.page_number}, score: {score:.4f})"
                )

        logger.info(f"Retrieved {len(citations)} unique citations from {kb_name}")

        return {
            "citations": [citation.to_dict() for citation in citations],
        }

    except ClientError as e:
        error_msg = f"AWS Bedrock retrieve API call failed for {kb_name}: {e}"
        logger.error(error_msg)
        return {
            "error": str(e),
            "citations": []
        }

    except Exception as e:
        error_msg = f"Unexpected error during document retrieval from {kb_name}: {e}"
        logger.error(error_msg)
        return {
            "error": str(e),
            "citations": []
        }

@tool
def retrieve_kb_documents(query: str) -> Dict[str, Any]:
    """
    Retrieve relevant technical documents from the Example knowledge base.

    Use this tool to search for information about:
    - Network and connectivity troubleshooting
    - Printer configuration and detection issues
    - WiFi connectivity problems and solutions
    - Account and software error resolution
    - IT operating procedures and manuals

    Args:
        query: Search query to find relevant documents.
               Use error descriptions keywords, do not extend the query too much with other keywords.

    Returns:
        Dictionary with 'citations' list containing:
            - content: Document text or description
            - source: Original source URI (S3 or web)
            - page_number: Page number if applicable
            - score: Relevance score (0-1)
            - preview_url: Presigned URL to preview/download the document
    """
    kb_id = config.bedrock.knowledge_base_id
    if not kb_id:
        logger.error("Knowledge base ID not configured")
        return {
            "error": "Knowledge base not configured",
            "citations": []
        }

    return _retrieve_from_kb(query, kb_id, "Technical KB")


@tool
def retrieve_location_documents(query: str) -> Dict[str, Any]:
    """
    Retrieve location and facility information from the location knowledge base.

    Use this tool to search for information about:
    - Office and site locations
    - Facility addresses and directions

    Args:
        query: Search query about locations, addresses, or facilities.

    Returns:
        Dictionary with 'citations' list containing:
            - content: Document text or description
            - source: Original source URI (S3 or web)
            - page_number: Page number if applicable
            - score: Relevance score (0-1)
            - preview_url: Presigned URL to preview/download the document
    """
    kb_id = config.bedrock.knowledge_base_id
    if not kb_id:
        logger.error("Knowledge base ID not configured")
        return {
            "error": "Knowledge base not configured",
            "citations": []
        }

    return _retrieve_from_kb(query, kb_id, "Location KB")


def get_retrieval_tools() -> List:
    """Return the technical KB retrieval tools."""
    return [retrieve_kb_documents]


def get_location_tools() -> List:
    """Return the location KB retrieval tools."""
    return [retrieve_location_documents]

# Ticket management tools

# Initialize Lambda client for ticket creation
try:
    lambda_client = boto3.client(
        "lambda",
        region_name=os.getenv("AWS_REGION", config.bedrock.region_name),
    )
    logger.info("AWS Lambda client initialized successfully")
except Exception as e:
    logger.warning(f"Failed to initialize Lambda client: {e}. Ticket creation via Lambda may not work.")
    lambda_client = None

# Support-type classification: the catalogue lives in a database table and the
# LLM picks one row based on the conversation summary.
_SUPPORT_TYPE_QUERY = "SELECT id, name_en, name_vi FROM ticket_categories"


def _load_support_types() -> List[Dict[str, Any]]:
    """Fetch the support-type catalogue from PostgreSQL."""
    uri = os.getenv("POSTGRES_URI")
    if not uri:
        raise RuntimeError("POSTGRES_URI is not set")
    import psycopg  # lazy import, only needed by this tool
    with psycopg.connect(uri, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(_SUPPORT_TYPE_QUERY)
            rows = cur.fetchall()
    if not rows:
        raise RuntimeError("ticket_categories is empty")
    return [{"id": int(i), "name_en": str(en or ""), "name_vi": str(vi or "")}
            for i, en, vi in rows]


def _llm_classify_support_type(summary: str, types: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Ask the model to pick the best category for the summary."""
    from langchain_aws import ChatBedrockConverse
    from langchain_core.messages import HumanMessage, SystemMessage

    catalogue = "\n".join(f"- {t['id']}: {t['name_en']} / {t['name_vi']}" for t in types)
    system = (
        "Classify the IT issue into ONE category from the catalogue.\n"
        'Reply with one JSON object: {"id": <int>, "confidence": <float 0..1>}.\n\n'
        f"Catalogue:\n{catalogue}"
    )
    llm = ChatBedrockConverse(
        model_id=config.bedrock.model_id,
        temperature=0,
        region_name=config.bedrock.region_name,
    )
    raw = llm.invoke([
        SystemMessage(content=system),
        HumanMessage(content=f"Conversation summary:\n{summary}"),
    ]).content
    if isinstance(raw, list):
        raw = " ".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in raw)

    match = re.search(r"\{[^{}]*\}", raw or "")
    if not match:
        raise RuntimeError("Model returned no JSON classification")
    parsed = json.loads(match.group(0))
    chosen = {t["id"]: t for t in types}.get(int(parsed.get("id")))
    if chosen is None:
        raise RuntimeError("Model picked a category that is not in the catalogue")
    return {**chosen, "confidence": float(parsed.get("confidence", 0.0))}


@tool
def classify_support_type(summary: str) -> Dict[str, Any]:
    """
    Pick the ticket category that best matches an issue summary.

    Call this before `create_ticket`.

    Args:
        summary: Short summary of the user's issue.

    Returns:
        `support_type_id`, names and confidence, or an `error` field.
    """
    if not summary or not summary.strip():
        return {"support_type_id": None, "error": "Empty summary"}
    try:
        pick = _llm_classify_support_type(summary, _load_support_types())
    except Exception as exc:
        logger.error(f"classify_support_type failed: {exc}")
        return {"support_type_id": None, "error": "Classification unavailable"}
    return {
        "support_type_id": pick["id"],
        "support_type_name_en": pick["name_en"],
        "support_type_name_vi": pick["name_vi"],
        "confidence": pick["confidence"],
    }


TICKET_FUNCTION_NAME = os.getenv("TICKET_FUNCTION_NAME", "example-create-ticket")


def _current_username() -> str:
    """Read the authenticated `username` from the LangGraph runtime config."""
    try:
        from langgraph.config import get_config
        configurable = (get_config() or {}).get("configurable", {}) or {}
    except Exception:
        return "anonymous"
    nested = configurable.get("user") or {}
    return nested.get("username") or configurable.get("username") or "anonymous"


@tool
def create_ticket(
    description: str,
    content: str,
    support_type_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Open a support ticket by invoking the ticketing function.

    Use only when the user asks for a ticket or confirms one.

    Args:
        description: One-line title of the issue.
        content: Problem details and what has been tried.
        support_type_id: Category id from `classify_support_type`.

    Returns:
        `ticket_id` and `status` ("open" or "failed").
    """
    failed = {"ticket_id": None, "status": "failed", "error": "Ticket service unavailable"}
    if lambda_client is None:
        return failed

    payload = {
        "requester": _current_username(),
        "description": (description or "")[:255],
        "content": (content or "")[:2000],
        "support_type_id": support_type_id,
    }
    try:
        response = lambda_client.invoke(
            FunctionName=TICKET_FUNCTION_NAME,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )
        result = json.loads(response["Payload"].read().decode("utf-8"))
    except (ClientError, ValueError) as exc:
        logger.error(f"Ticket creation failed: {exc}")
        return failed

    if "FunctionError" in response or not result.get("ticket_id"):
        return failed
    return {"ticket_id": result["ticket_id"], "status": "open",
            "description": payload["description"]}


@tool
def resolve_ticket(ticket_id: str, resolution: str) -> Dict[str, Any]:
    """
    Mark a ticket as resolved with a resolution note.

    Args:
        ticket_id: The ticket ID to resolve.
        resolution: Description of how the issue was resolved.

    Returns:
        Dictionary with updated ticket status.
    """
    logger.info(f"Resolved ticket {ticket_id}: {resolution}")
    return {"ticket_id": ticket_id, "status": "resolved", "resolution": resolution}


def get_ticket_tools() -> List:
    """Return all ticket management tools."""
    return [create_ticket, resolve_ticket]


def get_ticket_creation_tools() -> List:
    """Return the tools needed by the ticket-creation agent.

    `classify_support_type` is exposed alongside `create_ticket` so the agent
    can pick the correct `support_type_id` from the database catalogue before
    opening the ticket.
    """
    return [classify_support_type, create_ticket]


def get_tools() -> List:
    """Return all available tools."""
    return get_retrieval_tools() + get_location_tools() + get_ticket_tools()
