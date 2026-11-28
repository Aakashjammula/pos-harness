"""Signing in to remote MCP servers (OAuth), the way claude.ai connectors do.

The MCP SDK's OAuthClientProvider does the whole dance -- protected-resource
metadata, authorization-server metadata, client registration (DCR, or
CIMD), PKCE, token refresh. pos supplies three things:

- where tokens and the registered client live: SQLite, per server name;
- the redirect: the browser comes back to GET /mcp/oauth/callback;
- `check`: the same probe claude.ai shows while adding a connector
  ("Connecting to the server 401 / Looking up sign-in settings 200 / ...").
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from pos import db

logger = logging.getLogger(__name__)

CALLBACK_PATH = "/mcp/oauth/callback"


class NeedsSignIn(Exception):
    """The server wants a sign-in that hasn't happened (no stored tokens)."""


def redirect_uri() -> str:
    return f"http://localhost:{os.environ.get('POS_PORT', '8000')}{CALLBACK_PATH}"


def _ensure_table(conn: Any) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS mcp_oauth (name TEXT PRIMARY KEY, tokens TEXT, client TEXT)")


def _get(name: str, column: str) -> str | None:
    conn = db.connect()
    try:
        _ensure_table(conn)
        row = conn.execute(f"SELECT {column} FROM mcp_oauth WHERE name = ?", (name,)).fetchone()  # noqa: S608 -- fixed columns
        return row[0] if row else None
    finally:
        conn.close()


def _set(name: str, column: str, value: str | None) -> None:
    conn = db.connect()
    try:
        _ensure_table(conn)
        conn.execute("INSERT OR IGNORE INTO mcp_oauth (name) VALUES (?)", (name,))
        conn.execute(f"UPDATE mcp_oauth SET {column} = ? WHERE name = ?", (value, name))  # noqa: S608 -- fixed columns
        conn.commit()
    finally:
        conn.close()


def forget(name: str) -> None:
    """Drops a server's tokens and client registration (on remove / sign out)."""
    conn = db.connect()
    try:
        _ensure_table(conn)
        conn.execute("DELETE FROM mcp_oauth WHERE name = ?", (name,))
        conn.commit()
    finally:
        conn.close()


def signed_in(name: str) -> bool:
    return _get(name, "tokens") is not None


class DbTokenStorage(TokenStorage):
    """Tokens and the registered OAuth client, in pos's own database."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def get_tokens(self) -> OAuthToken | None:
        raw = _get(self.name, "tokens")
        return OAuthToken.model_validate_json(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        _set(self.name, "tokens", tokens.model_dump_json())

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = _get(self.name, "client")
        return OAuthClientInformationFull.model_validate_json(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        _set(self.name, "client", client_info.model_dump_json())


def _metadata() -> OAuthClientMetadata:
    return OAuthClientMetadata(
        client_name="pos",
        redirect_uris=[redirect_uri()],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )


async def _no_redirect(url: str) -> None:
    raise NeedsSignIn(url)


async def _no_callback() -> tuple[str, str | None]:
    raise NeedsSignIn("no sign-in in progress")


def provider(name: str, url: str, redirect: Any = None, callback: Any = None) -> OAuthClientProvider:
    """The auth for a server's connection. Without handlers, a server that
    needs a fresh sign-in fails with NeedsSignIn instead of waiting."""
    return OAuthClientProvider(
        server_url=url,
        client_metadata=_metadata(),
        storage=DbTokenStorage(name),
        redirect_handler=redirect or _no_redirect,
        callback_handler=callback or _no_callback,
    )


# -- interactive sign-in --------------------------------------------------------

# state -> future that the browser's callback resolves with (code, state).
_pending: dict[str, asyncio.Future] = {}


async def start_login(name: str, url: str) -> tuple[str, asyncio.Task]:
    """Starts signing in; returns the page to open in the browser, and the
    task that finishes the sign-in once the browser comes back."""
    loop = asyncio.get_running_loop()
    auth_url: asyncio.Future = loop.create_future()
    code: asyncio.Future = loop.create_future()

    async def redirect(u: str) -> None:
        state = (parse_qs(urlsplit(u).query).get("state") or [""])[0]
        _pending[state] = code
        if not auth_url.done():
            auth_url.set_result(u)

    async def callback() -> tuple[str, str | None]:
        return await asyncio.wait_for(code, 300)

    forget(name)  # a fresh sign-in replaces old tokens
    auth = provider(name, url, redirect, callback)

    async def connect() -> None:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(url, auth=auth) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()

    task = asyncio.create_task(connect())
    done, _ = await asyncio.wait({auth_url, task}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    if auth_url in done:
        return auth_url.result(), task
    if task in done and task.exception() is None:
        return "", task  # signed in without the browser (tokens still valid)
    task.cancel()
    raise RuntimeError(f"Could not start sign-in: {task.exception() if task in done else 'no answer'}")


def complete(code: str, state: str) -> bool:
    """Called by the browser's redirect: hands the code to the waiting sign-in."""
    future = _pending.pop(state, None)
    if future is None or future.done():
        return False
    future.set_result((code, state))
    return True


# -- the check shown while adding a connector -----------------------------------

_RESOURCE_META = re.compile(r'resource_metadata="([^"]+)"')


async def check(url: str, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Probes a server the way claude.ai does before adding it.

    Returns the steps with their HTTP status, and what was found: "oauth"
    (sign-in needed), "open" (answers without one), or "error".
    """
    steps: list[dict] = []
    result: dict = {"steps": steps, "result": "error", "dcr": False, "cimd": False, "message": ""}
    async with httpx.AsyncClient(transport=transport, timeout=10, follow_redirects=True) as client:
        try:
            r = await client.post(url, headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
                                  content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                                      "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pos", "version": "1"}}}))
        except httpx.HTTPError as e:
            steps.append({"label": "Connecting to the server", "status": None, "ok": False})
            result["message"] = f"Couldn't reach the server: {e}"
            return result
        steps.append({"label": "Connecting to the server", "status": r.status_code, "ok": r.status_code in (200, 202, 401)})
        if r.status_code in (200, 202):
            result.update(result="open", message="Server found. It works without signing in.")
            return result
        if r.status_code != 401:
            result["message"] = f"The server answered {r.status_code}; is this an MCP URL?"
            return result

        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        found = _RESOURCE_META.search(r.headers.get("www-authenticate", ""))
        candidates = [found.group(1)] if found else []
        candidates += [f"{origin}/.well-known/oauth-protected-resource{parts.path}", f"{origin}/.well-known/oauth-protected-resource"]
        prm, status = None, None
        for c in candidates:
            pr = await client.get(c)
            status = pr.status_code
            if pr.status_code == 200:
                prm = pr.json()
                break
        steps.append({"label": "Looking up sign-in settings", "status": status, "ok": prm is not None})
        if not prm or not prm.get("authorization_servers"):
            result["message"] = "The server asks for sign-in but doesn't say where. Try 'No sign-in' with an API key header."
            return result

        issuer = str(prm["authorization_servers"][0]).rstrip("/")
        ip = urlsplit(issuer)
        base, path = f"{ip.scheme}://{ip.netloc}", ip.path
        meta, status = None, None
        for c in (f"{base}/.well-known/oauth-authorization-server{path}", f"{base}/.well-known/openid-configuration{path}",
                  f"{issuer}/.well-known/openid-configuration"):
            ar = await client.get(c)
            status = ar.status_code
            if ar.status_code == 200:
                meta = ar.json()
                break
        steps.append({"label": "Checking the sign-in provider", "status": status, "ok": meta is not None})
        if not meta:
            result["message"] = "Couldn't read the sign-in provider's settings."
            return result
        result.update(result="oauth", dcr=bool(meta.get("registration_endpoint")),
                      cimd=bool(meta.get("client_id_metadata_document_supported")), message="Server found")
        return result
