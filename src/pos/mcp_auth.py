"""Signing in to remote MCP servers (OAuth), the way claude.ai connectors do.

The MCP SDK's OAuthClientProvider does the whole dance -- protected-resource
metadata, authorization-server metadata, client registration (DCR, or
CIMD), PKCE, token refresh. pos supplies three things:

- where tokens and the registered client live: SQLite, per server name
  and only for the URL they were made for;
- the redirect: the browser comes back to GET /mcp/oauth/callback;
- `check`: the same probe claude.ai shows while adding a connector
  ("Connecting to the server 401 / Looking up sign-in settings 200 / ...").
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
import weakref
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken

from pos import db

logger = logging.getLogger(__name__)

CALLBACK_PATH = "/mcp/oauth/callback"

# Refresh this long before the token runs out (Claude Code uses 5 minutes).
REFRESH_MARGIN = 300


class NeedsSignIn(Exception):
    """The server wants a sign-in that hasn't happened (no stored tokens)."""


def redirect_uri() -> str:
    return f"http://localhost:{os.environ.get('POS_PORT', '8000')}{CALLBACK_PATH}"


def _ensure_table(conn: Any) -> None:
    """The sign-ins table. Each row records the server URL its tokens and
    client were made for: a connector whose URL changes under the same name
    must not hand them to the new host."""
    conn.execute("CREATE TABLE IF NOT EXISTS mcp_oauth (name TEXT PRIMARY KEY, tokens TEXT, client TEXT, url TEXT, meta TEXT)")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(mcp_oauth)")}
    if "meta" not in columns:
        # The server's OAuth settings (token endpoint...), learned at sign-in.
        conn.execute("ALTER TABLE mcp_oauth ADD COLUMN meta TEXT")
        conn.commit()
    if "url" not in columns:
        # Rows from before the URL was stored: bind each to the URL its
        # connector has now (the one they were most likely made for).
        conn.execute("ALTER TABLE mcp_oauth ADD COLUMN url TEXT")
        from pos import mcp

        for name, raw in mcp._user_file()["mcpServers"].items():
            if isinstance(raw, dict) and raw.get("url"):
                conn.execute("UPDATE mcp_oauth SET url = ? WHERE name = ? AND url IS NULL", (raw["url"], name))
        conn.commit()


def _get(name: str, column: str, url: str | None = None) -> str | None:
    """A stored value; with `url`, only if it was stored for that URL."""
    conn = db.connect()
    try:
        _ensure_table(conn)
        row = conn.execute(f"SELECT {column}, url FROM mcp_oauth WHERE name = ?", (name,)).fetchone()  # noqa: S608 -- fixed columns
        if not row or (url is not None and row[1] != url):
            return None
        return row[0]
    finally:
        conn.close()


def _set(name: str, column: str, value: str | None, url: str | None = None) -> None:
    """Stores a value; with `url`, a row made for another URL is wiped first."""
    conn = db.connect()
    try:
        _ensure_table(conn)
        conn.execute("INSERT OR IGNORE INTO mcp_oauth (name, url) VALUES (?, ?)", (name, url))
        if url is not None:
            conn.execute(
                "UPDATE mcp_oauth SET tokens = NULL, client = NULL, meta = NULL, url = ? WHERE name = ? AND (url IS NULL OR url != ?)",
                (url, name, url),
            )
        conn.execute(f"UPDATE mcp_oauth SET {column} = ? WHERE name = ?", (value, name))  # noqa: S608 -- fixed columns
        conn.commit()
    finally:
        conn.close()


# name -> bumped whenever its sign-in is cleared. Storage made before the bump
# drops its writes, so a sign-in (or refresh) that was cancelled part-way can't
# bring back tokens after a remove or a new sign-in.
_generation: dict[str, int] = {}


def forget(name: str) -> None:
    """Drops a server's tokens and client registration (when it is removed)."""
    _generation[name] = _generation.get(name, 0) + 1
    cancel_login(name)
    conn = db.connect()
    try:
        _ensure_table(conn)
        conn.execute("DELETE FROM mcp_oauth WHERE name = ?", (name,))
        conn.commit()
    finally:
        conn.close()


def sign_out(name: str) -> None:
    """Drops the tokens but keeps the client registration, so signing in again
    doesn't register a new client with the server."""
    _generation[name] = _generation.get(name, 0) + 1
    _set(name, "tokens", None)


def set_client(name: str, client_id: str, client_secret: str | None, url: str) -> None:
    """Stores a client the user registered themselves (servers without
    dynamic registration: Slack, HubSpot, GitHub...), so sign-in uses it."""
    client = OAuthClientInformationFull(
        client_id=client_id,
        client_secret=client_secret or None,
        redirect_uris=[redirect_uri()],
        token_endpoint_auth_method="client_secret_post" if client_secret else "none",
    )
    _set(name, "client", client.model_dump_json(), url)


def signed_in(name: str, url: str) -> bool:
    return _get(name, "tokens", url) is not None


class DbTokenStorage(TokenStorage):
    """Tokens and the registered OAuth client, in pos's own database."""

    def __init__(self, name: str, url: str) -> None:
        self.name = name
        self.url = url
        self.generation = _generation.get(name, 0)

    def cleared(self) -> bool:
        """The sign-in this storage belongs to was cleared since it was made."""
        return _generation.get(self.name, 0) != self.generation

    async def get_tokens(self) -> OAuthToken | None:
        raw = _get(self.name, "tokens", self.url)
        return OAuthToken.model_validate_json(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        if self.cleared():
            logger.info("MCP %s: not saving tokens for a sign-in that was cleared", self.name)
            return
        data = tokens.model_dump(mode="json")
        if not data.get("refresh_token"):  # a refresh may not send a new one: keep the old
            old = _get(self.name, "tokens", self.url)
            if old:
                data["refresh_token"] = json.loads(old).get("refresh_token")
        if tokens.expires_in is not None:
            data["expires_at"] = time.time() + tokens.expires_in
        _set(self.name, "tokens", json.dumps(data), self.url)

    def expires_at(self) -> float | None:
        """When the stored access token runs out. The SDK only keeps this in
        memory, so after a restart it would send a dead token and, on the 401,
        start a full browser sign-in instead of using the refresh token.
        Tokens saved before this was recorded count as expired (0)."""
        raw = _get(self.name, "tokens", self.url)
        if not raw:
            return None
        data = json.loads(raw)
        if "expires_at" in data:
            return float(data["expires_at"])
        return 0.0 if data.get("expires_in") is not None else None

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = _get(self.name, "client", self.url)
        if not raw:
            return None
        client = OAuthClientInformationFull.model_validate_json(raw)
        if client.redirect_uris and redirect_uri() not in {str(u) for u in client.redirect_uris}:
            return None  # registered for another port: register again
        return client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        if self.cleared():
            return
        _set(self.name, "client", client_info.model_dump_json(), self.url)

    async def get_auth_server(self) -> OAuthMetadata | None:
        """The server's OAuth settings saved at sign-in (token endpoint...)."""
        raw = _get(self.name, "meta", self.url)
        try:
            return OAuthMetadata.model_validate_json(raw) if raw else None
        except ValueError:
            return None

    async def set_auth_server(self, meta: OAuthMetadata) -> None:
        if self.cleared():
            return
        _set(self.name, "meta", meta.model_dump_json(exclude_none=True), self.url)


async def _safe_discovery_url(url: str) -> bool:
    """Whether `url` is an http(s) URL pointing to a non-private address."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    return not await _is_private(parts.hostname)


async def discover_auth_server(server_url: str) -> OAuthMetadata | None:
    """The authorization server's settings for an MCP server, from the
    well-known addresses (RFC 9728 protected resource, then RFC 8414)."""
    if not await _safe_discovery_url(server_url):
        return None
    parts = urlsplit(server_url)
    origin = f"{parts.scheme}://{parts.netloc}"

    async def guard(request: httpx.Request) -> None:
        if request.url.scheme not in ("http", "https") or not request.url.host:
            raise _Blocked(str(request.url))
        if await _is_private(request.url.host):
            raise _Blocked(str(request.url))

    issuers: list[str] = []
    async with httpx.AsyncClient(
        timeout=10,
        follow_redirects=False,
        event_hooks={"request": [guard]},
    ) as client:
        for prm in (f"{origin}/.well-known/oauth-protected-resource{parts.path}", f"{origin}/.well-known/oauth-protected-resource"):
            try:
                r = await client.get(prm)
                if r.status_code == 200:
                    issuers = [str(s).rstrip("/") for s in r.json().get("authorization_servers") or []]
                    break
            except (_Blocked, httpx.HTTPError, ValueError):
                continue
        for issuer in issuers or [origin]:
            if not await _safe_discovery_url(issuer):
                continue
            ip = urlsplit(issuer)
            base, path = f"{ip.scheme}://{ip.netloc}", ip.path
            for url in (f"{base}/.well-known/oauth-authorization-server{path}", f"{base}/.well-known/openid-configuration{path}"):
                try:
                    r = await client.get(url)
                    if r.status_code == 200:
                        return OAuthMetadata.model_validate(r.json())
                except (_Blocked, httpx.HTTPError, ValueError):
                    continue
    return None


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


# event loop -> server name -> lock held while that server's token is
# refreshed, so two connections don't both spend the same refresh token.
# Weak on the loop: a finished loop's locks go with it.
_refresh_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()


def _refresh_lock(name: str) -> asyncio.Lock:
    """The running loop's refresh lock for server `name`."""
    locks = _refresh_locks.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(name, asyncio.Lock())


class _Provider(OAuthClientProvider):
    """The SDK's provider, plus what Claude Code does on top:

    - the token's expiry is restored on load (minus REFRESH_MARGIN), so a
      token that is expired or nearly so is refreshed instead of sent;
    - one refresh at a time per server: a connection that finds a fresher
      token already saved by another one uses it instead of refreshing;
    - a refresh answer without a new refresh token keeps the old one;
    - a refresh token the server refuses is cleared from storage (client
      registration kept), so the connector shows "needs sign-in".
    """

    def _storage(self) -> DbTokenStorage | None:
        s = self.context.storage
        return s if isinstance(s, DbTokenStorage) else None

    async def _auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        if not self._initialized:
            await self._initialize()
        storage = self._storage()
        refreshing = storage is not None and not self.context.is_token_valid() and self.context.can_refresh_token()
        lock: Any = contextlib.nullcontext()
        if refreshing:  # take the server's refresh lock, then look again
            lock = _refresh_lock(storage.name)
        async with lock:
            if refreshing:
                await self._adopt_stored()
            gen = super()._auth_flow(request)
            try:
                req = await gen.__anext__()
                while True:
                    req = await gen.asend((yield req))
            except StopAsyncIteration:
                return

    async def _adopt_stored(self) -> None:
        storage = self._storage()
        stored = await storage.get_tokens() if storage else None
        if not stored or not self.context.current_tokens or stored.access_token == self.context.current_tokens.access_token:
            return
        at = storage.expires_at()
        self.context.current_tokens = stored
        self.context.token_expiry_time = None if at is None else at - REFRESH_MARGIN

    async def _initialize(self) -> None:
        await super()._initialize()
        storage = self.context.storage
        if isinstance(storage, DbTokenStorage) and self.context.current_tokens:
            at = storage.expires_at()
            self.context.token_expiry_time = None if at is None else at - REFRESH_MARGIN
            # Without the server's settings the SDK refreshes at a guessed
            # `/token`; Hisaab's is `/oauth/token`, so every restart past the
            # token's expiry asked to sign in again.
            if self.context.oauth_metadata is None:
                self.context.oauth_metadata = await storage.get_auth_server()

    async def _refresh_token(self) -> httpx.Request:
        storage = self.context.storage
        if self.context.oauth_metadata is None and isinstance(storage, DbTokenStorage):
            found = await discover_auth_server(self.context.server_url)
            if found is not None:
                self.context.oauth_metadata = found
                await storage.set_auth_server(found)
        return await super()._refresh_token()

    async def _handle_token_response(self, response: httpx.Response) -> None:
        await super()._handle_token_response(response)
        storage = self.context.storage
        if self.context.oauth_metadata is not None and isinstance(storage, DbTokenStorage):
            await storage.set_auth_server(self.context.oauth_metadata)

    async def _handle_refresh_response(self, response: httpx.Response) -> bool:
        old = self.context.current_tokens.refresh_token if self.context.current_tokens else None
        ok = await super()._handle_refresh_response(response)
        tokens = self.context.current_tokens
        if ok and old and tokens and not tokens.refresh_token:
            self.context.current_tokens = tokens.model_copy(update={"refresh_token": old})
        storage = self._storage()
        # Only a refusal (400/401: invalid_grant and the like) means the
        # refresh token is dead; an outage (5xx, 429) keeps the sign-in.
        if not ok and response.status_code in (400, 401) and storage and not storage.cleared():
            logger.warning("MCP %s: the server refused the refresh token; sign in again", storage.name)
            sign_out(storage.name)
        return ok


def provider(name: str, url: str, redirect: Any = None, callback: Any = None) -> OAuthClientProvider:
    """The auth for a server's connection. Without handlers, a server that
    needs a fresh sign-in fails with NeedsSignIn instead of waiting."""
    return _Provider(
        server_url=url,
        client_metadata=_metadata(),
        storage=DbTokenStorage(name, url),
        redirect_handler=redirect or _no_redirect,
        callback_handler=callback or _no_callback,
    )


# -- interactive sign-in --------------------------------------------------------

# state -> future that the browser's callback resolves with (code, state).
_pending: dict[str, asyncio.Future] = {}
# name -> the sign-in in progress; a new one (or removing the server) cancels it.
_logins: dict[str, asyncio.Task] = {}


def cancel_login(name: str) -> None:
    task = _logins.pop(name, None)
    if task and not task.done():
        task.cancel()


def _allowed_auth_url(url: str) -> bool:
    """Whether an OAuth authorization URL has an https scheme (or http for loopback)."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    host = (parts.hostname or "").strip("[]").rstrip(".").lower()
    if parts.scheme == "https":
        return bool(host)
    if parts.scheme == "http":
        return host in ("localhost", "127.0.0.1", "::1")
    return False


async def start_login(name: str, url: str) -> tuple[str, asyncio.Task]:
    """Starts signing in; returns the page to open in the browser, and the
    task that finishes the sign-in once the browser comes back."""
    loop = asyncio.get_running_loop()
    auth_url: asyncio.Future = loop.create_future()
    code: asyncio.Future = loop.create_future()

    async def redirect(u: str) -> None:
        if not _allowed_auth_url(u):
            err = RuntimeError("Refused unsafe authorization URL (must use https, or http on loopback).")
            if not auth_url.done():
                auth_url.set_exception(err)
            raise err
        state = (parse_qs(urlsplit(u).query).get("state") or [""])[0]
        _pending[state] = code
        if not auth_url.done():
            auth_url.set_result(u)

    async def callback() -> tuple[str, str | None]:
        return await asyncio.wait_for(code, 300)

    cancel_login(name)
    sign_out(name)  # a fresh sign-in replaces old tokens, keeps the client
    auth = provider(name, url, redirect, callback)

    async def connect() -> None:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        try:
            async with streamablehttp_client(url, auth=auth) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
        finally:
            # Done, failed, timed out or cancelled: the browser's answer is
            # no longer awaited, so its state stops being one.
            for state in [k for k, v in _pending.items() if v is code]:
                _pending.pop(state, None)

    task = asyncio.create_task(connect())
    _logins[name] = task
    done, _ = await asyncio.wait({auth_url, task}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    if auth_url in done:
        exc = auth_url.exception()
        if exc is not None:
            task.cancel()
            raise RuntimeError(f"Could not start sign-in: {exc}") from exc
        result_url = auth_url.result()
        if not _allowed_auth_url(result_url):
            task.cancel()
            raise RuntimeError("Could not start sign-in: unsafe authorization URL.")
        return result_url, task
    if task in done and task.exception() is None:
        return "", task  # signed in without the browser (tokens still valid)
    task.cancel()
    raise RuntimeError(f"Could not start sign-in: {task.exception() if task in done else 'no answer'}")


def complete(code: str, state: str) -> bool:
    """Called by the browser's redirect: hands the code to the waiting sign-in."""
    future = _pending.pop(state, None)
    if future is None or future.done():
        return False
    loop = future.get_loop()
    if loop.is_closed():
        return False

    def _resolve() -> None:
        if not future.done():
            future.set_result((code, state))

    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        _resolve()
    else:
        loop.call_soon_threadsafe(_resolve)
    return True


# -- the check shown while adding a connector -----------------------------------

_RESOURCE_META = re.compile(r'resource_metadata="([^"]+)"')


class _Blocked(Exception):
    """A hop of the check that would reach a private address."""


async def _is_private(host: str) -> bool:
    """Whether `host` is, or resolves to, a loopback, private, link-local or
    otherwise internal address. A name that doesn't resolve isn't (the
    request then fails on its own)."""
    import ipaddress
    import socket

    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            return False
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
            except ValueError:
                continue
    return any(
        a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified
        for a in addresses
    )


def _json(response: httpx.Response) -> dict | None:
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def check(url: str, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Probes a server the way claude.ai does before adding it.

    Returns the steps with their HTTP status, and what was found: "oauth"
    (sign-in needed), "open" (answers without one), or "error". Never
    raises for anything the server sends.

    The server names the next URLs itself (its metadata, its redirects), so
    a hop to a private, loopback or link-local address -- this machine's own
    API, a cloud metadata endpoint, the LAN -- is refused unless it is the
    server's own host or the server itself is on this machine.
    """
    steps: list[dict] = []
    result: dict = {"steps": steps, "result": "error", "dcr": False, "cimd": False, "message": ""}
    own_host = (urlsplit(url).hostname or "").lower()
    local = own_host in ("localhost", "127.0.0.1", "::1")

    async def guard(request: httpx.Request) -> None:
        host = (request.url.host or "").lower()
        if local or host == own_host:
            return
        if await _is_private(host):
            raise _Blocked(str(request.url))

    try:
        async with httpx.AsyncClient(transport=transport, timeout=10, follow_redirects=True,
                                     event_hooks={"request": [guard]}) as client:
            return await _probe(client, url, steps, result)
    except _Blocked as e:
        result["message"] = f"The server pointed to a private address ({e}); pos won't follow it."
    except httpx.HTTPError as e:
        result["message"] = f"Couldn't read the server's sign-in settings: {e}"
    result["result"] = "error"
    return result


async def _probe(client: httpx.AsyncClient, url: str, steps: list[dict], result: dict) -> dict:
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
        if pr.status_code == 200 and (prm := _json(pr)) is not None:
            break
    steps.append({"label": "Looking up sign-in settings", "status": status, "ok": prm is not None})
    if not prm or not prm.get("authorization_servers"):
        result["message"] = "The server asks for sign-in but doesn't say where. Try 'No sign-in' with an API key header."
        return result

    servers = prm["authorization_servers"]
    issuer = str(servers[0] if isinstance(servers, list) else servers).rstrip("/")
    ip = urlsplit(issuer)
    base, path = f"{ip.scheme}://{ip.netloc}", ip.path
    meta, status = None, None
    for c in (f"{base}/.well-known/oauth-authorization-server{path}", f"{base}/.well-known/openid-configuration{path}",
              f"{issuer}/.well-known/openid-configuration"):
        ar = await client.get(c)
        status = ar.status_code
        if ar.status_code == 200 and (meta := _json(ar)) is not None:
            break
    steps.append({"label": "Checking the sign-in provider", "status": status, "ok": meta is not None})
    if not meta:
        result["message"] = "Couldn't read the sign-in provider's settings."
        return result
    result.update(result="oauth", dcr=bool(meta.get("registration_endpoint")),
                  cimd=bool(meta.get("client_id_metadata_document_supported")), message="Server found")
    return result
