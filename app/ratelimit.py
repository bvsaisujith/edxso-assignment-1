"""Per-user fixed-window rate limiting in Redis.

The limit is keyed by authenticated user id and route bucket, so one user
cannot exhaust another user's budget. Used to blunt scripted extraction and
Generate spam even behind a shared IP (for example behind Cloudflare Tunnel).

Limits are enforced in the API only; Cloudflare's edge rule is a second,
coarser layer. If Redis is unavailable the limiter fails open and logs a
warning: a Redis outage should not take down the whole API, and the edge rule
still applies.
"""

from __future__ import annotations

import logging

import redis
from fastapi import HTTPException, status
from prometheus_client import Counter

from app.config import Settings
from app.queueing import redis_connection

logger = logging.getLogger("app.ratelimit")

RATE_LIMIT_HITS_TOTAL = Counter(
    "rate_limit_hits_total",
    "Requests rejected by the API per-user rate limiter.",
    ["reason"],
)

# One pooled Redis client per process: a new client per request would open a
# new connection pool each time and eventually exhaust sockets under load.
_client: redis.Redis | None = None
_client_url: str | None = None


def _client_for(settings: Settings) -> redis.Redis:
    global _client, _client_url
    if _client is None or _client_url != settings.redis_url:
        _client = redis_connection(settings)
        _client_url = settings.redis_url
    return _client


def check_rate_limit(
    *,
    user_id: str,
    bucket: str,
    limit: int,
    settings: Settings,
    redis_conn: redis.Redis | None = None,
) -> None:
    """Raise HTTP 429 when ``user_id`` exceeds ``limit`` in the current window.

    The window is anchored at the user's first request in the bucket: the key
    is a plain counter whose TTL is set when it is created. This avoids the
    clock-boundary double-burst of a clock-aligned fixed window.
    """
    window = max(1, int(settings.rate_limit_window_seconds))
    key = f"ratelimit:{bucket}:{user_id}"
    try:
        conn = redis_conn or _client_for(settings)
        pipe = conn.pipeline()
        pipe.incr(key)
        pipe.ttl(key)
        count, ttl = pipe.execute()
        count = int(count)
        ttl = int(ttl)
        if ttl < 0:
            # First hit in this window (or a lost EXPIRE): start the window now.
            conn.expire(key, window)
            ttl = window
    except Exception:
        logger.warning("rate limiter unavailable; allowing request", exc_info=True)
        return

    if count > limit:
        RATE_LIMIT_HITS_TOTAL.labels(reason=bucket).inc()
        retry_after = max(1, ttl)
        logger.warning(
            "rate limit exceeded",
            extra={"user_id": user_id, "bucket": bucket, "limit": limit, "count": count},
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Slow down and try again shortly.",
            headers={"Retry-After": str(max(1, retry_after))},
        )
