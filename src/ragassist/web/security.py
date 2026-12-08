"""Web security helpers: admin login, throttling, CSRF, body limits and response headers."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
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
            if path.startswith(UPLOAD_PATHS) and request.method == "POST"
            else MAX_BODY_BYTES
        )
        length = request.headers.get("content-length")
        if length is None and request.method in ("POST", "PUT", "PATCH"):
            return Response("Content-Length required", status_code=411)
        if length is not None and (not length.isdigit() or int(length) > limit):
            return Response("request body too large", status_code=413)
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    return middleware


class SlidingWindow:
    """At most `limit` events per key within `window_seconds` (in memory, per process)."""

    def __init__(
        self, limit: int, window_seconds: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def _recent(self, key: str) -> deque[float]:
        q = self._events[key]
        cutoff = self.clock() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        """Return True if this key has used up its events in the window."""
        return len(self._recent(key)) >= self.limit

    def hit(self, key: str) -> None:
        """Record one event."""
        self._recent(key).append(self.clock())

    def reset(self, key: str) -> None:
        """Forget this key's events (after a successful login)."""
        self._events.pop(key, None)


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
