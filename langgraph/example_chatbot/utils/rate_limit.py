"""
Per-user sliding-window rate limiter.

Selection happens once at import time:
  RATE_LIMIT_BACKEND=auto   → redis if REDIS_URL is set, else inmem
  RATE_LIMIT_BACKEND=redis  → redis (raises on missing/unreachable)
  RATE_LIMIT_BACKEND=inmem  → inmem (single-process)

The graph treats this module as a black box: it calls
``check_user(user_id)`` and gets a ``Verdict``. All policy lives here so
limits and storage can change without touching graph wiring.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional, Protocol

from example_chatbot.utils.config import config
from example_chatbot.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class Verdict:
    """Result of a rate-limit check.

    Attributes:
        allowed: Whether the request may proceed.
        retry_after_seconds: How long the client should wait before retrying.
            Always ``>= 0`` when ``allowed`` is ``False``; ``0`` when allowed.
        reason: Human-readable label, e.g. ``"per_minute"`` / ``"per_day"`` /
            ``"anonymous_refused"``. Used for LangSmith metadata + ticket text.
    """

    allowed: bool
    retry_after_seconds: float = 0.0
    reason: Optional[str] = None

class _Backend(Protocol):
    def hit(self, key: str, window_seconds: int, limit: int) -> tuple[bool, float]:
        """Record a hit and report whether it fits within `limit` over the window.

        Returns:
            (allowed, retry_after_seconds). When allowed=True, retry_after is 0.
            When allowed=False, retry_after is the time until the oldest in-window
            hit ages out (so the client can try again then).
        """
        ...

class InMemoryBackend:
    """Process-local sliding window. Thread-safe; NOT replica-safe.

    Stores per-key deques of recent hit timestamps. Old timestamps are
    evicted lazily on each call so memory stays bounded by the active
    set × the largest window.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def hit(self, key: str, window_seconds: int, limit: int) -> tuple[bool, float]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            timestamps = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(timestamps) >= limit:
                # Reject WITHOUT recording the hit — otherwise a flood of
                # rejected calls would extend the window indefinitely.
                self._hits[key] = timestamps
                retry_after = window_seconds - (now - timestamps[0])
                return False, max(retry_after, 0.0)
            timestamps.append(now)
            self._hits[key] = timestamps
            return True, 0.0


# Atomic sliding-window check executed entirely on the Redis server.
# We use a sorted set per (key, window): score = unix timestamp, value =
# unique token. ZREMRANGEBYSCORE evicts old hits, ZCARD counts the
# current window, and ZADD records the new hit only when accepted.
# Returns: {1, 0}  (allowed, retry_after_ms)
_REDIS_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

local cutoff = now_ms - window_ms
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)

if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = 0
    if oldest[2] then
        retry_after = (tonumber(oldest[2]) + window_ms) - now_ms
        if retry_after < 0 then retry_after = 0 end
    end
    return {0, retry_after}
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return {1, 0}
"""


class RedisBackend:
    """Sliding window backed by a Redis sorted set, evaluated atomically."""

    def __init__(self, url: str, key_prefix: str) -> None:
        try:
            import redis
        except ImportError as exc:
            raise RuntimeError(
                "RATE_LIMIT_BACKEND=redis but the `redis` package is not "
                "installed.Use RATE_LIMIT_BACKEND=inmem for local dev."
            ) from exc

        self._client = redis.Redis.from_url(url, decode_responses=False)
        # Ping eagerly so misconfigured Redis fails fast at startup
        # rather than on first request.
        self._client.ping()
        self._prefix = key_prefix
        self._script = self._client.register_script(_REDIS_LUA)
        logger.info("RedisBackend ready (prefix=%s)", key_prefix)

    def hit(self, key: str, window_seconds: int, limit: int) -> tuple[bool, float]:
        now_ms = int(time.time() * 1000)
        # Unique member per call so duplicate timestamps don't overwrite.
        member = f"{now_ms}-{id(object())}"
        full_key = f"{self._prefix}{key}:{window_seconds}"
        allowed_int, retry_after_ms = self._script(
            keys=[full_key],
            args=[now_ms, window_seconds * 1000, limit, member],
        )
        return bool(allowed_int), float(retry_after_ms) / 1000.0


def _resolve_backend() -> _Backend:
    cfg = config.rate_limit
    choice = cfg.backend
    if choice == "auto":
        choice = "redis" if cfg.redis_url else "inmem"

    if choice == "redis":
        if not cfg.redis_url:
            raise RuntimeError(
                "RATE_LIMIT_BACKEND=redis but REDIS_URL is empty. Set "
                "REDIS_URL in the ECS task definition."
            )
        return RedisBackend(cfg.redis_url, cfg.redis_key_prefix)

    if choice == "inmem":
        logger.warning(
            "Rate limiter using in-memory backend — counters are NOT "
            "shared across replicas. Use REDIS_URL in production."
        )
        return InMemoryBackend()

    raise ValueError(f"Unknown RATE_LIMIT_BACKEND: {cfg.backend!r}")


_backend: _Backend = _resolve_backend()


def check_user(user_id: str) -> Verdict:
    """Check both windows for a user and return a Verdict.

    Anonymous traffic (``user_id`` empty or ``"anonymous"``) is refused
    by default — the graph requires the upstream UI's identity to be
    present in ``config["configurable"]``. The
    ``RATE_LIMIT_ALLOW_ANONYMOUS=true`` escape hatch (intended for
    ``langgraph dev`` / Studio) instead buckets all anonymous calls
    under a shared key and rate-limits them like a real user.
    """
    cfg = config.rate_limit

    if not user_id or user_id == "anonymous":
        if not cfg.allow_anonymous:
            return Verdict(
                allowed=False,
                retry_after_seconds=0.0,
                reason="anonymous_refused",
            )
        # Dev mode: treat as a single shared user so floods still hit
        # the limit, but Studio chats without sign-in are allowed.
        user_id = "anonymous"

    ok_day, retry_day = _backend.hit(
        f"{user_id}:day", window_seconds=86_400, limit=cfg.per_day
    )
    if not ok_day:
        return Verdict(
            allowed=False,
            retry_after_seconds=retry_day,
            reason="per_day",
        )

    ok_min, retry_min = _backend.hit(
        f"{user_id}:min", window_seconds=60, limit=cfg.per_minute
    )
    if not ok_min:
        return Verdict(
            allowed=False,
            retry_after_seconds=retry_min,
            reason="per_minute",
        )

    return Verdict(allowed=True)
