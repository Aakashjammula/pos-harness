"""Sign-in bookkeeping doesn't pile up: abandoned sign-ins and the refresh
locks of finished event loops are let go."""

from __future__ import annotations

import asyncio
import contextlib
import gc
from types import SimpleNamespace

import mcp.client.streamable_http as streamable_http

from pos import mcp_auth


def test_an_abandoned_sign_in_leaves_nothing_pending(monkeypatch):
    monkeypatch.setattr(mcp_auth, "provider", lambda name, url, redirect, callback: SimpleNamespace(
        redirect=redirect, callback=callback))

    @contextlib.asynccontextmanager
    async def fake_client(url, auth):
        await auth.redirect("https://as.example/authorize?state=S1")
        await auth.callback()  # the browser never comes back
        yield None, None, None

    monkeypatch.setattr(streamable_http, "streamablehttp_client", fake_client)

    async def go():
        url, task = await mcp_auth.start_login("srv", "https://srv.example/mcp")
        assert "S1" in mcp_auth._pending
        mcp_auth.cancel_login("srv")
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)

    asyncio.run(go())
    assert "S1" not in mcp_auth._pending


def test_refresh_locks_go_with_their_event_loop():
    async def go():
        a = mcp_auth._refresh_lock("srv")
        assert a is mcp_auth._refresh_lock("srv")
        assert a is not mcp_auth._refresh_lock("other")

    for _ in range(3):
        asyncio.run(go())
    gc.collect()
    assert len(mcp_auth._refresh_locks) == 0
