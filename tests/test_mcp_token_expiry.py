"""Stored MCP sign-ins survive a restart: an expired token is refreshed, not
sent (which would fall through to a full browser sign-in)."""

import asyncio
import json
import time

import httpx
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from pos import mcp_auth

URL = "https://example.test/mcp"


def _save(tokens: OAuthToken) -> None:
    asyncio.run(mcp_auth.DbTokenStorage("srv", URL).set_tokens(tokens))


def _loaded() -> mcp_auth.OAuthClientProvider:
    mcp_auth._set("srv", "client", OAuthClientInformationFull(client_id="c", redirect_uris=[mcp_auth.redirect_uri()]).model_dump_json(), URL)
    p = mcp_auth.provider("srv", URL)
    asyncio.run(p._initialize())
    return p


def test_fresh_token_is_used_after_restart():
    _save(OAuthToken(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r"))
    assert _loaded().context.is_token_valid()


def test_expired_token_is_refreshed_after_restart():
    _save(OAuthToken(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r"))
    raw = json.loads(mcp_auth._get("srv", "tokens"))
    raw["expires_at"] = time.time() - 10
    mcp_auth._set("srv", "tokens", json.dumps(raw), URL)
    p = _loaded()
    assert not p.context.is_token_valid() and p.context.can_refresh_token()


def test_token_close_to_expiry_is_refreshed():
    _save(OAuthToken(access_token="a", token_type="Bearer", expires_in=60, refresh_token="r"))
    assert not _loaded().context.is_token_valid()


def test_token_saved_without_expiry_time_counts_as_expired():
    mcp_auth._set("srv", "tokens", OAuthToken(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r").model_dump_json(), URL)
    p = _loaded()
    assert not p.context.is_token_valid() and p.context.can_refresh_token()


def test_refresh_without_new_refresh_token_keeps_the_old_one():
    _save(OAuthToken(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r"))
    p = _loaded()
    reply = httpx.Response(200, json={"access_token": "b", "token_type": "Bearer", "expires_in": 3600})
    assert asyncio.run(p._handle_refresh_response(reply))
    assert p.context.current_tokens.refresh_token == "r"
    stored = asyncio.run(mcp_auth.DbTokenStorage("srv", URL).get_tokens())
    assert stored.access_token == "b" and stored.refresh_token == "r"


def _client(uri: str) -> None:
    mcp_auth._set("srv", "client", OAuthClientInformationFull(client_id="c", redirect_uris=[uri]).model_dump_json(), URL)


def test_client_registered_for_another_port_is_registered_again():
    _client("http://localhost:1/mcp/oauth/callback")
    assert asyncio.run(mcp_auth.DbTokenStorage("srv", URL).get_client_info()) is None


def test_sign_out_keeps_the_client_registration():
    _save(OAuthToken(access_token="a", token_type="Bearer", refresh_token="r"))
    _client(mcp_auth.redirect_uri())
    mcp_auth.sign_out("srv")
    assert not mcp_auth.signed_in("srv", URL)
    assert asyncio.run(mcp_auth.DbTokenStorage("srv", URL).get_client_info()).client_id == "c"


def test_tokens_from_a_cleared_sign_in_are_not_saved():
    storage = mcp_auth.DbTokenStorage("srv", URL)  # e.g. a sign-in still waiting on the browser
    mcp_auth.forget("srv")  # ...when the connector is removed
    asyncio.run(storage.set_tokens(OAuthToken(access_token="late", token_type="Bearer")))
    asyncio.run(storage.set_client_info(OAuthClientInformationFull(client_id="c", redirect_uris=[mcp_auth.redirect_uri()])))
    assert mcp_auth._get("srv", "tokens") is None and mcp_auth._get("srv", "client") is None


def test_refused_refresh_token_signs_out_but_keeps_client():
    _save(OAuthToken(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r"))
    p = _loaded()
    assert not asyncio.run(p._handle_refresh_response(httpx.Response(400, json={"error": "invalid_grant"})))
    assert not mcp_auth.signed_in("srv", URL) and mcp_auth._get("srv", "client")


def _drive(p, request, reply):
    """Runs the provider's auth flow for one request; reply(req) answers each step."""
    async def go():
        flow = p._auth_flow(request)
        sent = []
        req = await flow.__anext__()
        try:
            while True:
                sent.append(req)
                req = await flow.asend(reply(req))
        except StopAsyncIteration:
            return sent
    return asyncio.run(go())


def test_uses_a_token_another_connection_already_refreshed():
    _save(OAuthToken(access_token="old", token_type="Bearer", expires_in=3600, refresh_token="r"))
    raw = json.loads(mcp_auth._get("srv", "tokens"))
    raw["expires_at"] = time.time() - 10
    mcp_auth._set("srv", "tokens", json.dumps(raw), URL)
    p = _loaded()
    # meanwhile another connection refreshed and saved a new token
    asyncio.run(mcp_auth.DbTokenStorage("srv", URL).set_tokens(OAuthToken(access_token="new", token_type="Bearer", expires_in=3600, refresh_token="r2")))
    sent = _drive(p, httpx.Request("POST", URL), lambda req: httpx.Response(200, request=req))
    assert [r.url.path for r in sent] == ["/mcp"]  # no refresh request
    assert sent[0].headers["Authorization"] == "Bearer new"


def test_expired_token_is_refreshed_before_the_request():
    _save(OAuthToken(access_token="old", token_type="Bearer", expires_in=3600, refresh_token="r"))
    raw = json.loads(mcp_auth._get("srv", "tokens"))
    raw["expires_at"] = time.time() - 10
    mcp_auth._set("srv", "tokens", json.dumps(raw), URL)
    p = _loaded()

    def reply(req):
        if req.url.path == "/token":
            return httpx.Response(200, request=req, json={"access_token": "fresh", "token_type": "Bearer", "expires_in": 3600})
        return httpx.Response(200, request=req)

    sent = _drive(p, httpx.Request("POST", URL), reply)
    assert [r.url.path for r in sent] == ["/token", "/mcp"]
    assert sent[1].headers["Authorization"] == "Bearer fresh"
    assert asyncio.run(mcp_auth.DbTokenStorage("srv", URL).get_tokens()).refresh_token == "r"


def test_token_server_outage_keeps_the_sign_in():
    _save(OAuthToken(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r"))
    p = _loaded()
    assert not asyncio.run(p._handle_refresh_response(httpx.Response(503, text="down")))
    assert mcp_auth.signed_in("srv", URL)


def test_refresh_after_restart_goes_to_the_servers_real_token_endpoint():
    """The token endpoint is learned at sign-in; after a restart the refresh
    must use it, not a guessed `/token` (Hisaab's is `/oauth/token`)."""
    from mcp.shared.auth import OAuthMetadata

    _save(OAuthToken(access_token="old", token_type="Bearer", expires_in=3600, refresh_token="r"))
    meta = OAuthMetadata(issuer="https://example.test", authorization_endpoint="https://example.test/oauth/authorize",
                         token_endpoint="https://example.test/oauth/token")
    asyncio.run(mcp_auth.DbTokenStorage("srv", URL).set_auth_server(meta))
    raw = json.loads(mcp_auth._get("srv", "tokens"))
    raw["expires_at"] = time.time() - 10
    mcp_auth._set("srv", "tokens", json.dumps(raw), URL)
    p = _loaded()  # a fresh provider, as after a restart

    def reply(req):
        if req.url.path == "/oauth/token":
            return httpx.Response(200, request=req, json={"access_token": "fresh", "token_type": "Bearer", "expires_in": 3600})
        if req.url.path == "/token":
            return httpx.Response(405, request=req)
        return httpx.Response(200, request=req)

    sent = _drive(p, httpx.Request("POST", URL), reply)
    assert [r.url.path for r in sent] == ["/oauth/token", "/mcp"]
    assert sent[1].headers["Authorization"] == "Bearer fresh"


def test_sign_in_saves_the_servers_oauth_settings():
    from mcp.shared.auth import OAuthMetadata

    _save(OAuthToken(access_token="a", token_type="Bearer", expires_in=3600, refresh_token="r"))
    p = _loaded()
    p.context.oauth_metadata = OAuthMetadata(issuer="https://example.test", authorization_endpoint="https://example.test/a",
                                             token_endpoint="https://example.test/oauth/token")
    asyncio.run(p._handle_token_response(httpx.Response(200, json={"access_token": "n", "token_type": "Bearer", "expires_in": 3600, "refresh_token": "r2"})))
    saved = asyncio.run(mcp_auth.DbTokenStorage("srv", URL).get_auth_server())
    assert str(saved.token_endpoint) == "https://example.test/oauth/token"


def test_old_sign_in_without_saved_settings_discovers_them_before_refreshing(monkeypatch):
    """Sign-ins saved before settings were stored: look them up, don't guess."""
    from mcp.shared.auth import OAuthMetadata

    meta = OAuthMetadata(issuer="https://example.test", authorization_endpoint="https://example.test/oauth/authorize",
                         token_endpoint="https://example.test/oauth/token")

    async def found(url):
        return meta

    monkeypatch.setattr(mcp_auth, "discover_auth_server", found)
    _save(OAuthToken(access_token="old", token_type="Bearer", expires_in=3600, refresh_token="r"))
    raw = json.loads(mcp_auth._get("srv", "tokens"))
    raw["expires_at"] = time.time() - 10
    mcp_auth._set("srv", "tokens", json.dumps(raw), URL)
    p = _loaded()

    def reply(req):
        if req.url.path == "/oauth/token":
            return httpx.Response(200, request=req, json={"access_token": "fresh", "token_type": "Bearer", "expires_in": 3600})
        return httpx.Response(405 if req.url.path == "/token" else 200, request=req)

    sent = _drive(p, httpx.Request("POST", URL), reply)
    assert [r.url.path for r in sent] == ["/oauth/token", "/mcp"]
    assert str(asyncio.run(mcp_auth.DbTokenStorage("srv", URL).get_auth_server()).token_endpoint).endswith("/oauth/token")
