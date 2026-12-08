"""Web security helpers: admin login, throttling, CSRF, body limits and response headers."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable

from fastapi import HTTPException, Request, Response

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    ),
}
MAX_BODY_BYTES = 64 * 1024
UPLOAD_PATHS = ("/admin/documents", "/api/documents")
MULTIPART_OVERHEAD = 64 * 1024
MAX_TRACKED_KEYS = 10_000


class LoginRequiredError(Exception):
    """Raised by the `admin` dependency; turned into a redirect to /login."""


def body_limit_middleware(
    max_upload_bytes: int,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    """Reject oversized or unsized bodies and add security headers to every response.

    Upload endpoints accept the configured file size plus multipart overhead; everything
    else accepts 64 KB. Bodies without a Content-Length are refused, so the limit cannot
    be sidestepped with a chunked upload.
    """

    async def middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        limit = (
            max_upload_bytes + MULTIPART_OVERHEAD
            if path in UPLOAD_PATHS and request.method == "POST"
            else MAX_BODY_BYTES
        )
        length = request.headers.get("content-length")
        if length is None and request.method in ("POST", "PUT", "PATCH"):
            response = Response("Content-Length required", status_code=411)
        elif length is not None and (not length.isdigit() or int(length) > limit):
            response = Response("request body too large", status_code=413)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    return middleware


class SlidingWindow:
    """At most `limit` events per key within `window_seconds` (in memory, per process).

    Thread-safe: `allow` checks and records in one step, so a burst of parallel requests
    cannot slip past the limit. Keys whose events have all expired are dropped.
    """

    def __init__(
        self, limit: int, window_seconds: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque[float]:
        q = self._events.setdefault(key, deque())
        while q and q[0] < now - self.window:
            q.popleft()
        return q

    def _sweep(self, now: float) -> None:
        stale = [k for k, q in self._events.items() if not q or q[-1] < now - self.window]
        for key in stale:
            del self._events[key]

    def allow(self, key: str) -> bool:
        """Record one event and return True, or return False if the key is at its limit."""
        with self._lock:
            now = self.clock()
            if len(self._events) > MAX_TRACKED_KEYS:
                self._sweep(now)
            q = self._recent(key, now)
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True

    def reset(self, key: str) -> None:
        """Forget this key's events (after a successful login)."""
        with self._lock:
            self._events.pop(key, None)

    def __len__(self) -> int:
        """Return the number of keys currently tracked."""
        return len(self._events)


def check_secret(given: str, expected: str) -> bool:
    """Constant-time comparison; an empty configured secret never matches."""
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


def escalation_token(secret: str, question_id: int) -> str:
    """Proof that the caller received this answer: only they can escalate the question."""
    return hmac.new(secret.encode(), f"escalate:{question_id}".encode(), hashlib.sha256).hexdigest()


def csrf_token(request: Request) -> str:
    """Return the session's CSRF token, creating it if needed."""
    token = request.session.get("csrf")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def require_csrf(request: Request, submitted: str) -> None:
    """Raise 403 unless the form's token matches the session's token."""
    expected = request.session.get("csrf")
    if not isinstance(expected, str) or not hmac.compare_digest(expected, submitted):
        raise HTTPException(status_code=403, detail="invalid CSRF token")


def admin(request: Request) -> str:
    """Dependency: the logged-in admin's name, or a redirect to the login page."""
    user = request.session.get("user")
    if not isinstance(user, str) or not user:
        raise LoginRequiredError
    return user
