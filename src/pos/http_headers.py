"""Security headers for the packaged app.

The UI is plain files built by Vite (frontend/), served by FastAPI, so
these headers are sent from here.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

# No inline scripts: Vite's build loads everything from files. Styles keep
# 'unsafe-inline' for React's style attributes and Mermaid's diagrams.
# connect-src is 'self' alone: the API and the UI are one origin.
_CSP = "; ".join((
    "default-src 'self'",
    "script-src 'self'",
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
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=(), payment=()",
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


# -- the API token -------------------------------------------------------------
#
# Host and Origin checks stop other *web pages*; they do nothing against a
# program on this machine. The agent's own shell can be one: with
# POS_SANDBOX=network it shares the network, so `curl localhost:8000` could
# approve its own tool calls, add a connector or read any file. So every API
# route also needs a random token, held by the user's browser as an
# HttpOnly, SameSite=Strict cookie.
#
# How the browser gets it:
# - `/?token=<token>` -- the link pos prints (and `pos` opens) at start;
# - the first load of the UI's page after the server starts. Nothing the
#   agent runs can be first: a chat only starts from the page, so by then
#   the page has loaded;
# - the password, if one was set with `pos password` (password.py): any
#   later browser signs in at /login. Without one, it is told to use the
#   link (`pos link` prints it).
#
# The token is kept in pos's data folder (owner-only), so a restart -- every
# save under `--reload` -- doesn't log the open tab out. That folder is out
# of the agent's reach: hidden in the shell sandbox (sandbox.py) and refused
# to the file tools (guards.py).

COOKIE = "pos_token"
_COOKIE_MAX_AGE = 400 * 24 * 3600  # the longest browsers keep one
_UI_PAGES = ("/", "/index.html")
# Reached by the sign-in provider's redirect -- a cross-site navigation, so
# the SameSite=Strict cookie isn't sent. It needs the sign-in's own `state`.
_PUBLIC_PATHS = ("/mcp/oauth/callback",)
# Preview links carry their own proof (files.folder_key): a sandboxed
# preview page's requests come from an opaque origin and may not carry the
# cookie.
_PUBLIC_PREFIXES = ("/fs/preview/",)
_ASSET_SUFFIXES = (".html", ".txt", ".ico", ".svg", ".png", ".jpg", ".webp", ".css", ".js", ".woff", ".woff2", ".map")

_state: dict[str, bool] = {"claimed": False}
_cached: dict[str, str] = {}


def api_token() -> str:
    """This install's API token, made on first use; read once per process."""
    import secrets

    from pos import db

    if "token" in _cached:
        return _cached["token"]
    path = Path(db.DB_DIR) / "api-token"
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if len(token) < 32:
        token = secrets.token_urlsafe(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)
    _cached["token"] = token
    return token


def claim() -> None:
    """Marks the token as handed out by a page load (see above)."""
    _state["claimed"] = True


def _has_token(request: Any) -> bool:
    import hmac

    sent = request.cookies.get(COOKIE) or ""
    return bool(sent) and hmac.compare_digest(sent.encode(), api_token().encode())


def websocket_allowed(ws: Any) -> bool:
    """The HTTP guards (host, origin, token) don't run for WebSockets, so a
    socket route calls this before accepting. A page on another site can open
    a WebSocket to localhost with the user's cookies; its Origin gives it away."""
    from urllib.parse import urlsplit

    from pos import config

    host = ws.headers.get("host", "")
    if _hostname(host) not in config.ALLOWED_HOSTS:
        return False
    origin = ws.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc.lower() != host.lower():
        return False
    if ws.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
        return False
    return _has_token(ws)


def _is_asset(path: str, static_dir: Path | None) -> bool:
    """A file of the built UI -- nothing secret, served to anyone."""
    if path.startswith("/assets/"):
        return True
    if static_dir is None or not path.endswith(_ASSET_SUFFIXES):
        return False
    try:
        base = static_dir.resolve()
        target = (base / path.lstrip("/")).resolve()
    except (OSError, RuntimeError):
        return False
    return target.is_relative_to(base) and target.is_file()


def _with_cookie(response: Any) -> Any:
    response.set_cookie(COOKIE, api_token(), max_age=_COOKIE_MAX_AGE, httponly=True, samesite="strict", path="/")
    return response


_PAGE_STYLE = (
    "font-family:system-ui;max-width:32rem;margin:4rem auto;padding:0 1rem;"
    "background:#111;color:#eee;line-height:1.5"
)
_HOW_TO = (
    "<p style='color:#aaa'>Set a password once in a terminal with <code>pos password</code> "
    "(Docker: <code>docker compose exec app pos password</code>), or open the sign-in link "
    "from <code>pos link</code>.</p>"
)


def _login_page(error: str = "") -> str:
    """The page a browser without the token gets: a password form once a
    password is set, else how to sign in."""
    from html import escape

    from pos import password

    head = f"<!doctype html><meta charset=utf-8><title>pos</title><body style='{_PAGE_STYLE}'><h2>Sign in to pos</h2>"
    note = f"<p style='color:#f88'>{escape(error)}</p>" if error else ""
    if not password.is_set():
        return head + "<p>pos is already open in another browser.</p>" + _HOW_TO.replace("Set a", "To open it here, set a") + "</body>"
    form = (
        "<form method=post action=/login>"
        "<input type=password name=password autofocus required autocomplete=current-password "
        "style='padding:.5rem;width:100%;box-sizing:border-box;margin-bottom:.5rem'>"
        "<button style='padding:.5rem 1rem'>Sign in</button></form>"
        "<p style='color:#aaa'>Forgot it? Run <code>pos password</code> again to set a new one.</p>"
    )
    return head + note + form + "</body>"


async def _login(request: Any) -> Any:
    """Signs a browser in with the password (POST /login)."""
    from urllib.parse import parse_qs

    from starlette.responses import HTMLResponse, RedirectResponse

    from pos import password

    if not password.is_set():
        return HTMLResponse(_login_page(), status_code=401)
    wait = password.retry_after()
    if wait:
        return HTMLResponse(_login_page(f"Too many wrong tries. Try again in {wait} seconds."), status_code=429)
    body = (await request.body())[:4096].decode("utf-8", "replace")
    typed = (parse_qs(body).get("password") or [""])[0]
    if not password.attempt(typed):
        return HTMLResponse(_login_page("Wrong password."), status_code=401)
    claim()
    return _with_cookie(RedirectResponse("/", status_code=303))


def startup_link(host: str = "127.0.0.1", port: int | str = 8000) -> str:
    """The link that signs a browser in to this server."""
    return f"http://{host}:{port}/?token={api_token()}"


def add_host_guard(app: Any, static_dir: Path | None = None) -> None:

    """Refuses requests not addressed to, or not sent from, this machine.

    Host: a page on evil.example can make its own name resolve to 127.0.0.1
    and then call this API as same-origin. Checking the Host header the
    browser sends ("evil.example") stops that. Origin: a page on another
    site can still send a form-style POST to 127.0.0.1; a state-changing
    request must come from one of our own hosts.
    """
    from urllib.parse import urlsplit

    from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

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
        return await _token_guard(request, call_next)

    async def _token_guard(request: Any, call_next: Any) -> Any:
        import hmac

        path = request.url.path
        if path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES):
            return await call_next(request)
        if path == "/login":
            if request.method == "POST":
                return await _login(request)
            if _has_token(request):
                return RedirectResponse("/", status_code=303)
            return HTMLResponse(_login_page())
        if request.method in ("GET", "HEAD") and path in _UI_PAGES:
            link = request.query_params.get("token")
            if link is not None:
                if not hmac.compare_digest(link.encode(), api_token().encode()):
                    return HTMLResponse(_login_page("That sign-in link is out of date."), status_code=401)
                claim()
                return _with_cookie(RedirectResponse("/", status_code=303))
            if _has_token(request):
                return await call_next(request)
            from pos import password

            if request.method == "GET" and not _state["claimed"] and not password.is_set():
                claim()
                return _with_cookie(await call_next(request))
            return HTMLResponse(_login_page(), status_code=401)
        if _has_token(request):
            return await call_next(request)
        if request.method in ("GET", "HEAD") and _is_asset(path, static_dir):
            return await call_next(request)
        return JSONResponse({"detail": "Missing or wrong API token. Reload pos."}, status_code=401)
