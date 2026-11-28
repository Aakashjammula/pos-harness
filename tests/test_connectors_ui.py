"""Adding custom connectors: the server check, saving, removing, sign-in."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from pos import app as app_mod
from pos import db, mcp, mcp_auth

H = {"host": "localhost:8000", "origin": "http://localhost:8000"}


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "checkpoint.db")
    return tmp_path


def oauth_server(request: httpx.Request) -> httpx.Response:
    u = str(request.url)
    if u == "https://srv.test/mcp":
        return httpx.Response(401, headers={"www-authenticate": 'Bearer resource_metadata="https://srv.test/.well-known/oauth-protected-resource/mcp"'})
    if u.endswith("/.well-known/oauth-protected-resource/mcp"):
        return httpx.Response(200, json={"resource": "https://srv.test/mcp", "authorization_servers": ["https://auth.test"]})
    if u == "https://auth.test/.well-known/oauth-authorization-server":
        return httpx.Response(200, json={"issuer": "https://auth.test", "registration_endpoint": "https://auth.test/reg"})
    return httpx.Response(404)


def test_check_walks_the_sign_in_chain():
    r = asyncio.run(mcp_auth.check("https://srv.test/mcp", transport=httpx.MockTransport(oauth_server)))
    assert [(s["label"], s["status"]) for s in r["steps"]] == [
        ("Connecting to the server", 401), ("Looking up sign-in settings", 200), ("Checking the sign-in provider", 200)]
    assert r["result"] == "oauth" and r["dcr"] is True


def test_check_open_server():
    t = httpx.MockTransport(lambda req: httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}}))
    assert asyncio.run(mcp_auth.check("https://open.test/mcp", transport=t))["result"] == "open"


def test_check_unreachable():
    def boom(req):
        raise httpx.ConnectError("nope")
    r = asyncio.run(mcp_auth.check("https://down.test/mcp", transport=httpx.MockTransport(boom)))
    assert r["result"] == "error" and "reach" in r["message"]


def test_add_list_and_remove(data):
    c = TestClient(app_mod.app)
    r = c.post("/mcp/servers", headers=H, json={"name": "My Server", "url": "https://srv.test/mcp", "auth": "none",
                                                 "headers": {"Authorization": "Bearer secret"}})
    assert r.json()["name"] == "my-server"
    saved = json.loads((data / "mcp.json").read_text())["mcpServers"]["my-server"]
    assert saved["url"] == "https://srv.test/mcp" and saved["headers"]["Authorization"] == "Bearer secret"
    listed = {s["name"]: s for s in c.get("/mcp/servers", headers=H).json()["servers"]}
    assert listed["my-server"]["headers"] == ["Authorization"]  # names only, never values
    assert "secret" not in json.dumps(listed)
    assert c.delete("/mcp/servers/my-server", headers=H).json()["ok"]
    assert c.delete("/mcp/servers/playwright", headers=H).status_code == 404  # built-ins aren't removed


def test_plain_http_to_another_host_is_refused(data):
    r = TestClient(app_mod.app).post("/mcp/servers", headers=H, json={"name": "x", "url": "http://evil.test/mcp"})
    assert r.status_code == 400


def test_tokens_round_trip(data):
    from mcp.shared.auth import OAuthToken

    store = mcp_auth.DbTokenStorage("srv")
    asyncio.run(store.set_tokens(OAuthToken(access_token="a", token_type="Bearer")))
    assert asyncio.run(store.get_tokens()).access_token == "a"
    assert mcp_auth.signed_in("srv")
    mcp_auth.forget("srv")
    assert not mcp_auth.signed_in("srv")


def test_oauth_connector_without_tokens_needs_sign_in(data):
    r = mcp.Registry()
    try:
        r.start([mcp.ServerConfig(name="srv", url="https://srv.test/mcp", auth="oauth")])
        assert r.statuses()["srv"] == "needs sign-in"
    finally:
        r.stop()


def test_callback_completes_a_pending_sign_in_and_escapes_errors():
    async def run():
        fut = asyncio.get_running_loop().create_future()
        mcp_auth._pending["st8"] = fut
        assert mcp_auth.complete("the-code", "st8")
        return await fut
    assert asyncio.run(run()) == ("the-code", "st8")
    page = TestClient(app_mod.app).get("/mcp/oauth/callback", params={"error": "<script>x</script>"}, headers=H).text
    assert "<script>x</script>" not in page
