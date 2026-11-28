"""Security headers for the packaged app.

When the UI is served by Next.js (development), `next.config.ts` sends
these. A static export can't -- `headers()` is one of the features
`output: 'export'` doesn't support, since there's no Node server left to
send them. So the same headers are sent from here instead, which is also
the only place that can send them once FastAPI is serving the UI itself.
"""

from __future__ import annotations

from typing import Any

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

# Same policy as next.config.ts. 'unsafe-inline' is required by Next's
# hydration scripts and Tailwind's injected styles; 'unsafe-eval' is not
# included because the packaged build is production, never `next dev`.
# connect-src is 'self' alone: packaged, the API and the UI are one origin.
_CSP = "; ".join((
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "media-src 'self' blob:",
    "connect-src 'self'",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))

_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "microphone=(), camera=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def add_security_headers(app: FastAPI) -> None:
    """Attaches the security headers to every response.

    Args:
        app: The app to attach the middleware to.
    """

    @app.middleware("http")
    async def _headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        # setdefault, not assignment: a route that deliberately sets its own
        # policy should keep it.
        for name, value in _HEADERS.items():
            response.headers.setdefault(name, value)
        return response


def _hostname(value: str) -> str:
    """"localhost:8000" -> "localhost", "[::1]:8000" -> "::1"."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def add_host_guard(app: Any) -> None:
    """Refuses requests not addressed to, or not sent from, this machine.

    Host: a page on evil.example can make its own name resolve to 127.0.0.1
    and then call this API as same-origin. Checking the Host header the
    browser sends ("evil.example") stops that. Origin: a page on another
    site can still send a form-style POST to 127.0.0.1; a state-changing
    request must come from one of our own hosts.
    """
    from urllib.parse import urlsplit

    from starlette.responses import PlainTextResponse

    from pos import config

    @app.middleware("http")
    async def host_guard(request: Any, call_next: Any) -> Any:
        allowed = config.ALLOWED_HOSTS
        if _hostname(request.headers.get("host", "")) not in allowed:
            return PlainTextResponse("Unknown host.", status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            # Same origin exactly: another port on localhost (a dev server, a
            # page the agent wrote) is a different site with its own scripts.
            origin = request.headers.get("origin")
            host = request.headers.get("host", "").lower()
            if origin is not None and urlsplit(origin).netloc.lower() != host:
                return PlainTextResponse("Cross-site request refused.", status_code=403)
            if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
                return PlainTextResponse("Cross-site request refused.", status_code=403)
        return await call_next(request)
