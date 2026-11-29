"""A connector's sign-in belongs to its URL, not only its name: if the URL
behind a name changes, the stored tokens and client secret must not be sent
to the new host."""

from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3

from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from pos import db, mcp, mcp_auth

A = "https://good.example/mcp"
B = "https://evil.example/mcp"


def _token() -> OAuthToken:
    return OAuthToken(access_token="secret-access", token_type="Bearer", expires_in=3600, refresh_token="r")


def test_tokens_are_not_used_for_another_url():
    asyncio.run(mcp_auth.DbTokenStorage("srv", A).set_tokens(_token()))
    assert mcp_auth.signed_in("srv", A)
    assert not mcp_auth.signed_in("srv", B)
    assert asyncio.run(mcp_auth.DbTokenStorage("srv", B).get_tokens()) is None


def test_client_secret_is_not_used_for_another_url():
    mcp_auth.set_client("srv", "cid", "csecret", A)
    assert asyncio.run(mcp_auth.DbTokenStorage("srv", A).get_client_info()).client_secret == "csecret"
    assert asyncio.run(mcp_auth.DbTokenStorage("srv", B).get_client_info()) is None


def test_saving_for_a_new_url_drops_the_old_sign_in():
    mcp_auth.set_client("srv", "cid", "csecret", A)
    asyncio.run(mcp_auth.DbTokenStorage("srv", A).set_tokens(_token()))
    asyncio.run(mcp_auth.DbTokenStorage("srv", B).set_tokens(_token()))
    assert not mcp_auth.signed_in("srv", A)
    assert asyncio.run(mcp_auth.DbTokenStorage("srv", B).get_client_info()) is None


def test_add_server_never_replaces():
    assert "replace" not in inspect.signature(mcp.add_server).parameters


def test_adding_a_connector_drops_a_stale_sign_in_under_its_name():
    asyncio.run(mcp_auth.DbTokenStorage("srv", A).set_tokens(_token()))
    mcp.add_server("srv", A)
    assert not mcp_auth.signed_in("srv", A)


def test_old_rows_are_bound_to_the_url_configured_now():
    db.DB_DIR.mkdir(parents=True, exist_ok=True)
    (db.DB_DIR / "mcp.json").write_text(json.dumps({"mcpServers": {"srv": {"type": "http", "url": A, "auth": "oauth"}}}))
    conn = sqlite3.connect(db.DB_PATH)
    conn.execute("CREATE TABLE mcp_oauth (name TEXT PRIMARY KEY, tokens TEXT, client TEXT)")
    conn.execute("INSERT INTO mcp_oauth VALUES ('srv', ?, NULL)", (_token().model_dump_json(),))
    conn.commit()
    conn.close()
    assert mcp_auth.signed_in("srv", A)
    assert not mcp_auth.signed_in("srv", B)
