"""
Configuration module for Example Chatbot.

This module handles environment variable loading and configuration management
for AWS Bedrock and application settings.
"""

import os
from dataclasses import dataclass


@dataclass
class BedrockConfig:
    """Configuration for AWS Bedrock services."""

    model_id: str
    temperature: float
    region_name: str
    knowledge_base_id: str

    @classmethod
    def from_env(cls) -> "BedrockConfig":
        """
        Load Bedrock configuration from environment variables.

        Returns:
            BedrockConfig: Configuration instance with values from environment.

        Raises:
            ValueError: If required environment variables are missing.
        """
        return cls(
            model_id=os.getenv(
                "BEDROCK_MODEL_ID",
                "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
            ),
            temperature=float(os.getenv("BEDROCK_TEMPERATURE", "0")),
            region_name=os.getenv("AWS_REGION", "us-east-1"),
            knowledge_base_id=os.getenv("BEDROCK_KB_ID", "EXAMPLEKB1"),
        )


@dataclass
class RetrievalConfig:
    """Configuration for knowledge base retrieval."""

    number_of_results: int = 5
    search_type: str = "HYBRID"
    score_threshold: float = 0.38

    @classmethod
    def from_env(cls) -> "RetrievalConfig":
        """
        Load retrieval configuration from environment variables.

        Returns:
            RetrievalConfig: Configuration instance with values from environment.
        """
        return cls(
            number_of_results=int(os.getenv("RETRIEVAL_NUM_RESULTS", "5")),
            search_type=os.getenv("RETRIEVAL_SEARCH_TYPE", "HYBRID"),
            score_threshold=float(os.getenv("RETRIEVAL_SCORE_THRESHOLD", "0.38")),
        )


@dataclass
class RateLimitConfig:
    """Configuration for per-user rate limiting.

    Backends:
        ``redis``  — production. Counters are shared across replicas; safe
                     under horizontal scale.
        ``inmem``  — dev/test. Per-process counters; do NOT use behind a
                     load balancer.
        ``auto``   — pick ``redis`` if ``REDIS_URL`` is set, else ``inmem``.
    """

    # Per-user limits
    per_minute: int = 20
    per_day: int = 500

    # Backend selection.
    backend: str = "auto"          # auto | redis | inmem
    redis_url: str = ""            # redis://[:password@]host:port/db
    redis_key_prefix: str = "example:rl:"

    allow_anonymous: bool = False

    @classmethod
    def from_env(cls) -> "RateLimitConfig":
        """Load rate-limit configuration from ECS environment variables."""
        return cls(
            per_minute=int(os.getenv("RATE_LIMIT_PER_MINUTE", "20")),
            per_day=int(os.getenv("RATE_LIMIT_PER_DAY", "500")),
            backend=os.getenv("RATE_LIMIT_BACKEND", "auto").lower(),
            redis_url=os.getenv("REDIS_URL", ""),
            redis_key_prefix=os.getenv("RATE_LIMIT_KEY_PREFIX", "example:rl:"),
            allow_anonymous=os.getenv("RATE_LIMIT_ALLOW_ANONYMOUS", "false").lower()
            in ("1", "true", "yes"),
        )


@dataclass
class MessageManagementConfig:
    """Configuration for message history management."""

    most_recent_count: int = 20  # Keep 20 most recent messages when summarizing
    summarize_threshold: int = 20  # Start summarizing when messages > 20
    summary_refresh_every: int = 5  # Re-summarize after this many new messages

    @classmethod
    def from_env(cls) -> "MessageManagementConfig":
        """
        Load message management configuration from environment variables.

        Returns:
            MessageManagementConfig: Configuration instance with values from environment.
        """
        return cls(
            most_recent_count=int(os.getenv("MESSAGE_MOST_RECENT_COUNT", "20")),
            summarize_threshold=int(os.getenv("MESSAGE_SUMMARIZE_THRESHOLD", "20")),
            summary_refresh_every=int(os.getenv("MESSAGE_SUMMARY_REFRESH_EVERY", "5")),
        )


class Config:
    """Main configuration class for the Example Chatbot application."""

    def __init__(self):
        """Initialize all configuration sections."""
        self.bedrock = BedrockConfig.from_env()
        self.retrieval = RetrievalConfig.from_env()
        self.message_management = MessageManagementConfig.from_env()
        self.rate_limit = RateLimitConfig.from_env()

    def validate(self) -> bool:
        """
        Validate that all required configurations are properly set.

        Returns:
            bool: True if configuration is valid.

        Raises:
            ValueError: If configuration is invalid.
        """
        if not self.bedrock.model_id:
            raise ValueError("BEDROCK_MODEL_ID must be set")

        if not self.bedrock.knowledge_base_id:
            raise ValueError("BEDROCK_KB_ID must be set")

        if self.bedrock.temperature < 0 or self.bedrock.temperature > 1:
            raise ValueError("BEDROCK_TEMPERATURE must be between 0 and 1")

        return True


# Global configuration instance
config = Config()
