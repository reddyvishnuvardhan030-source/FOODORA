"""Thread-safe sliding-window rate limiter for authentication and payment endpoints."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from functools import wraps
from typing import Any, Callable

from flask import current_app, flash, jsonify, make_response, render_template, request


class SlidingWindowRateLimiter:
    """In-memory per-IP/scope sliding-window request rate limiter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, max_requests: int, window_seconds: int) -> tuple[bool, int]:
        """Record an attempt and return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                retry_after = max(1, int(bucket[0] + window_seconds - now))
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def _client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or (request.remote_addr or "unknown")


def rate_limit(
    scope: str,
    *,
    methods: tuple[str, ...] = ("POST",),
    max_requests: int | None = None,
    window_seconds: int | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Enforce rate limiting on sensitive endpoints when RATE_LIMIT_ENABLED is true."""

    def decorator(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if request.method not in methods or not current_app.config.get(
                "RATE_LIMIT_ENABLED", True
            ):
                return view(*args, **kwargs)

            limiter: SlidingWindowRateLimiter = current_app.extensions["rate_limiter"]
            limit = max_requests or int(current_app.config.get("AUTH_RATE_LIMIT_MAX", 15))
            window = window_seconds or int(
                current_app.config.get("AUTH_RATE_LIMIT_WINDOW_SECS", 60)
            )
            key = f"{scope}:{_client_ip()}"
            allowed, retry_after = limiter.allow(key, limit, window)
            if not allowed:
                msg = f"Too many requests. Please try again in {retry_after} seconds."
                if request.path.startswith("/api/") or request.is_json:
                    resp = make_response(jsonify({"error": msg}), 429)
                else:
                    flash(msg, "danger")
                    resp = make_response(
                        render_template("errors/400.html", message=msg), 429
                    )
                resp.headers["Retry-After"] = str(retry_after)
                return resp
            return view(*args, **kwargs)

        return wrapped

    return decorator
