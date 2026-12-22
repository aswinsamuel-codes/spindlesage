"""HTTP hardening for the API: headers, body-size limit, failed-auth throttling.

API keys are 256-bit random values, so guessing one is not a practical attack;
the throttle exists to limit noise and slow scripted misuse, and failed
attempts are logged (client address and path only, never the key).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("spindlesage.security")

MAX_BODY_BYTES = 1024 * 1024

BASE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}

# The dashboard is a static, same-origin bundle: no inline scripts, no third parties.
DASHBOARD_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; media-src 'self' blob:; "
    "frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'; object-src 'none'"
)

DASHBOARD_PERMISSIONS = "camera=(), microphone=(self), geolocation=()"


class FailedAuthThrottle:
    """Sliding-window count of failed authentications per client address."""

    def __init__(self, limit: int = 20, window_s: float = 60.0, clock=time.monotonic):
        self.limit = limit
        self.window_s = window_s
        self.clock = clock
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, client: str, now: float) -> deque[float]:
        events = self._failures[client]
        while events and now - events[0] > self.window_s:
            events.popleft()
        return events

    def blocked(self, client: str) -> bool:
        with self._lock:
            return len(self._prune(client, self.clock())) >= self.limit

    def record_failure(self, client: str) -> None:
        with self._lock:
            now = self.clock()
            self._prune(client, now).append(now)


class RateLimit:
    """At most `limit` calls per key in a sliding window. In memory, so a restart resets it."""

    def __init__(self, limit: int, window_s: float, clock=time.monotonic):
        self.limit, self.window_s, self.clock = limit, window_s, clock
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str = "") -> bool:
        with self._lock:
            now, calls = self.clock(), self._calls[key]
            while calls and now - calls[0] >= self.window_s:
                calls.popleft()
            if len(calls) >= self.limit:
                return False
            calls.append(now)
            return True


class BodyLimitMiddleware:
    """Reads the body before the app does, and stops at the limit.

    The Content-Length check in SecurityMiddleware cannot see the size of a chunked body.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int = MAX_BODY_BYTES):
        self.app, self.max_body_bytes = app, max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                # The client left before sending everything, so nobody reads this answer.
                await JSONResponse({"detail": "Incomplete"}, 400)(scope, receive, send)
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > self.max_body_bytes:
                response = JSONResponse({"detail": "Request body too large"}, status_code=413)
                await response(scope, receive, send)
                return
        waiting: list[Message] = [{"type": "http.request", "body": bytes(body)}]

        async def replay() -> Message:
            return waiting.pop() if waiting else await receive()

        await self.app(scope, replay, send)


class SecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, throttle: FailedAuthThrottle, max_body_bytes: int = MAX_BODY_BYTES):
        super().__init__(app)
        self.throttle = throttle
        self.max_body_bytes = max_body_bytes

    async def dispatch(self, request: Request, call_next) -> Response:
        client = request.client.host if request.client else "unknown"

        if self.throttle.blocked(client):
            response: Response = JSONResponse(
                {"detail": "Too many failed authentication attempts; try again later"},
                status_code=429,
                headers={"Retry-After": str(int(self.throttle.window_s))},
            )
        elif self._too_large(request):
            response = JSONResponse({"detail": "Request body too large"}, status_code=413)
        else:
            response = await call_next(request)
            if response.status_code == 401:
                self.throttle.record_failure(client)
                log.warning("Failed authentication from %s for %s", client, request.url.path)

        for name, value in BASE_HEADERS.items():
            response.headers.setdefault(name, value)
        path = request.url.path
        if path.startswith("/dashboard"):
            response.headers["Content-Security-Policy"] = DASHBOARD_CSP
            # The sound page records only after the user clicks and the browser asks them.
            response.headers["Permissions-Policy"] = DASHBOARD_PERMISSIONS
        elif not path.startswith(("/docs", "/redoc", "/openapi.json")):
            # Data responses may contain operational details: never cache them.
            response.headers["Cache-Control"] = "no-store"
        return response

    def _too_large(self, request: Request) -> bool:
        length = request.headers.get("content-length")
        try:
            return length is not None and int(length) > self.max_body_bytes
        except ValueError:
            return True
