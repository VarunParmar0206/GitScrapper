"""In-process sliding-window rate limiter for abuse protection.

Scope: single-instance deployments. For horizontal scaling replace with a
Redis/Mongo-backed limiter — the call sites only depend on `check()`.
"""

import math
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException, Request, status

from app.config.settings import settings


class RateLimiter:
    def __init__(self, max_requests: int, window_seconds: float):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check(self, key: str) -> None:
        """Raise 429 when `key` exceeds the configured rate.

        The raised exception carries a Retry-After header (seconds until the
        oldest hit in the window expires) so well-behaved clients can back off.
        """
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            cutoff = now - self.window_seconds
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry_after = max(
                    1,
                    math.ceil(self.window_seconds - (now - hits[0])),
                )
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many attempts. Please try again shortly.",
                    headers={"Retry-After": str(retry_after)},
                )
            hits.append(now)
            # Bound memory: drop tracking for idle keys periodically.
            if len(self._hits) > 10_000:
                stale = [
                    stale_key
                    for stale_key, stale_hits in self._hits.items()
                    if not stale_hits or stale_hits[-1] < cutoff
                ]
                for stale_key in stale:
                    self._hits.pop(stale_key, None)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        """Drop all tracked state (used by tests and admin resets)."""
        with self._lock:
            self._hits.clear()


login_limiter = RateLimiter(max_requests=10, window_seconds=300)
register_limiter = RateLimiter(max_requests=20, window_seconds=3600)

# Second login dimension keyed by client IP only: caps credential stuffing
# that rotates email/account identifiers from one address. The ceiling is
# several times the per-account limit so shared-NAT users stay unaffected.
login_ip_limiter = RateLimiter(
    max_requests=settings.rate_limit_login_ip_per_5min,
    window_seconds=300,
)

# Expensive-endpoint limiters. Limits come from settings so deployments can
# tune them without code changes; windows are hourly by design because these
# endpoints burn GitHub/Groq quotas and background workers.
ai_analyze_limiter = RateLimiter(
    max_requests=settings.rate_limit_ai_analyze_per_hour,
    window_seconds=3600,
)
repo_analyze_limiter = RateLimiter(
    max_requests=settings.rate_limit_repo_analyze_per_hour,
    window_seconds=3600,
)
ai_analysis_start_limiter = RateLimiter(
    max_requests=settings.rate_limit_ai_analysis_start_per_hour,
    window_seconds=3600,
)
repo_chat_limiter = RateLimiter(
    max_requests=settings.rate_limit_repo_ask_per_hour,
    window_seconds=3600,
)
# Second dimension keyed by client IP: caps multi-account abuse from one
# address without coupling co-located users to a single small bucket.
expensive_ip_limiter = RateLimiter(
    max_requests=settings.rate_limit_ip_per_hour,
    window_seconds=3600,
)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def enforce_expensive_endpoint_limits(
    request: Request,
    user_id,
    *,
    user_limiter: RateLimiter,
) -> None:
    """Rate limit an authenticated expensive endpoint on two dimensions.

    The per-user key keeps normal usage practical; the shared per-IP limiter
    has a much higher ceiling and only engages when many accounts behind one
    address collectively hammer expensive endpoints.
    """
    user_limiter.check(f"user:{user_id}")
    expensive_ip_limiter.check(f"ip:{client_ip(request)}")
