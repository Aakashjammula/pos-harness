"""Ready-made connectors (Add connector → browse) and own-OAuth-app clients."""

from __future__ import annotations

import asyncio
import json
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from pos import mcp_auth

# Refuse local apps: allowlists, or registration that rejects a localhost redirect (checked 2026-11-29).
EXCLUDED = {"figma", "vercel", "clickup", "square", "ramp", "dropbox", "gamma", "mermaid chart", "similarweb"}


@pytest.fixture
def client(monkeypatch):
    from pos import routes_mcp
    from pos.app import app

    monkeypatch.setattr(routes_mcp, "_restart_soon", lambda: None)
    return TestClient(app)


def _presets() -> list[dict]:
    return json.loads(resources.files("pos").joinpath("connector_presets.json").read_text(encoding="utf-8"))


def test_presets_file_is_valid():
    presets = _presets()
    assert len(presets) >= 60
    names = [p["name"] for p in presets]
    assert len(names) == len(set(names))
    for p in presets:
        assert {"name", "description", "url", "auth", "category", "domain", "docs"} <= p.keys(), p["name"]
        assert p["url"].startswith("https://"), p["name"]
        assert p["auth"] in {"oauth", "none", "header"}, p["name"]
        assert bool(p.get("header")) == (p["auth"] == "header"), p["name"]
        assert p["name"].lower() not in EXCLUDED, p["name"]


def test_presets_route_marks_added(client):
    first, second = _presets()[:2]
    assert client.post("/mcp/servers", json={"name": "mine", "url": first["url"], "auth": first["auth"] if first["auth"] != "header" else "none"}).status_code == 200
    body = client.get("/mcp/presets").json()
    added = {p["name"]: p["added"] for p in body["presets"]}
    assert added[first["name"]] is True and added[second["name"]] is False
    assert body["redirect_uri"] == mcp_auth.redirect_uri()
    assert body["categories"] == ["dev", "docs", "productivity", "design", "crm", "finance", "data", "search", "comms"]


def test_add_with_client_id_stores_client(client):
    r = client.post("/mcp/servers", json={"name": "Slack", "url": "https://mcp.slack.com/mcp", "auth": "oauth", "client_id": "cid", "client_secret": "sec"})
    assert r.status_code == 200
    info = asyncio.run(mcp_auth.DbTokenStorage(r.json()["name"], "https://mcp.slack.com/mcp").get_client_info())
    assert info.client_id == "cid" and info.client_secret == "sec"
    assert info.token_endpoint_auth_method == "client_secret_post"


def test_client_secret_without_oauth_is_rejected(client):
    r = client.post("/mcp/servers", json={"name": "x", "url": "https://example.com/mcp", "auth": "none", "client_secret": "s"})
    assert r.status_code == 400


def test_adding_existing_name_is_rejected(client):
    assert client.post("/mcp/servers", json={"name": "dup", "url": "https://a.example/mcp"}).status_code == 200
    r = client.post("/mcp/servers", json={"name": "dup", "url": "https://b.example/mcp"})
    assert r.status_code == 400 and "already exists" in r.json()["detail"]


def test_remove_drops_manual_client(client):
    key = client.post("/mcp/servers", json={"name": "box", "url": "https://mcp.box.com", "auth": "oauth", "client_id": "cid"}).json()["name"]
    assert mcp_auth._get(key, "client")
    assert client.delete(f"/mcp/servers/{key}").status_code == 200
    assert mcp_auth._get(key, "client") is None


def test_every_preset_icon_ships_with_the_app():
    from pathlib import Path

    public = Path(__file__).resolve().parents[1] / "frontend" / "public"
    missing = [p["name"] for p in _presets() if not (public / p.get("icon", "-")).is_file()]
    assert not missing


import pytest as _pytest


@_pytest.mark.parametrize("url", ["http://localhost.evil.com/mcp", "http://127.0.0.1.nip.io/mcp", "http://localhost@evil.com/mcp",
                                  "http://evil.com/mcp", "ftp://localhost/mcp"])
def test_only_this_machine_may_use_plain_http(client, url):
    from pos import mcp

    assert not mcp.allowed_server_url(url)
    assert client.post("/mcp/servers", json={"name": "x", "url": url}).status_code == 400
    assert client.post("/mcp/check", json={"url": url}).status_code == 400


@_pytest.mark.parametrize("url", ["https://example.com/mcp", "http://localhost:3000/mcp", "http://127.0.0.1/mcp", "http://[::1]:9/mcp"])
def test_https_and_this_machine_are_allowed(url):
    from pos import mcp

    assert mcp.allowed_server_url(url)


def test_every_preset_docs_link_is_a_url():
    from importlib import resources

    presets = json.loads(resources.files("pos").joinpath("connector_presets.json").read_text(encoding="utf-8"))
    bad = [p["name"] for p in presets if "docs" in p and not str(p["docs"]).startswith("https://")]
    assert bad == []
