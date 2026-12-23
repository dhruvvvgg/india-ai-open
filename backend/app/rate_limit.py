"""Per-IP sliding-window rate limiter for public chat and voice routes.

Eval routes (/api/eval/*) are intentionally excluded so automated single-IP
graders are never throttled (eval spend is capped by MAX_LLM_SPEND_USD).
"""

from __future__ import annotations

import threading
import time
from collections import deque

from fastapi import HTTPException, Request

from .config import load_settings


class IPRateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, limit_per_min: int, window_sec: float = 60.0) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_sec
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                q = deque()
                self._hits[key] = q
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit_per_min:
                retry_after = max(1, int(round(window_sec - (now - q[0]))))
                return False, retry_after
            q.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


IP_RATE_LIMITER = IPRateLimiter()


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def enforce_public_ip_rate_limit(request: Request) -> None:
    limit = load_settings().public_ip_rate_limit_per_min
    ip = _client_ip(request)
    allowed, retry_after = IP_RATE_LIMITER.check(ip, limit_per_min=limit)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded ({limit} requests/min per IP). Retry shortly.",
            headers={"Retry-After": str(retry_after)},
        )
