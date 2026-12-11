"""Tests for local stdio MCP connectors (PostgreSQL, Blender, SQLite, etc.)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pos import mcp, routes_mcp


@pytest.fixture
def client(monkeypatch):
    from pos.app import app

    monkeypatch.setattr(routes_mcp, "_restart_soon", lambda: None)
    return TestClient(app)


def test_presets_include_postgres_and_blender(client):
    body = client.get("/mcp/presets").json()
    locals_by_id = {p["id"]: p for p in body["local_presets"]}
    assert "postgres" in locals_by_id
    assert "blender" in locals_by_id
    assert "sqlite" in locals_by_id
    assert "docker" in locals_by_id
    assert "gmail" in locals_by_id
    assert "obsidian" in locals_by_id
    assert locals_by_id["postgres"]["command"] == "uvx"
    assert locals_by_id["blender"]["command"] == "uvx"


def test_add_and_remove_stdio_connector(client):
    r = client.post(
        "/mcp/servers",
        json={
            "name": "PostgreSQL",
            "command": "uvx",
            "args": ["postgres-mcp", "--access-mode=restricted"],
            "env": {"DATABASE_URI": "postgresql://u:secret@localhost:5432/mydb"},
        },
    )
    assert r.status_code == 200
    key = r.json()["name"]
    assert key == "postgresql"

    # Secrets in env are never returned by GET /mcp/servers (only env_keys).
    servers = {s["name"]: s for s in client.get("/mcp/servers").json()["servers"]}
    assert key in servers
    assert servers[key]["command"] == "uvx"
    assert servers[key]["args"] == ["postgres-mcp", "--access-mode=restricted"]
    assert servers[key]["env_keys"] == ["DATABASE_URI"]
    assert "secret" not in str(servers[key])

    # Preset is marked as added.
    locals_by_id = {p["id"]: p for p in client.get("/mcp/presets").json()["local_presets"]}
    assert locals_by_id["postgres"]["added"] is True

    # Removing works cleanly.
    assert client.delete(f"/mcp/servers/{key}").status_code == 200
    assert key not in mcp.user_servers()
