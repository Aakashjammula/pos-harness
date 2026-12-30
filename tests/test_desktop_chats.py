"""Desktop chats have a list of their own, and a reply can be watched from a
second window (the bubble) while it is written."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from contextlib import aclosing

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from pos import app as app_mod
from pos import config, db
from test_branches import Echo


class Slow(Echo):
    """Answers once it is let go."""

    go: threading.Event

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        while not self.go.wait(0.02):
            for handler in run_manager.handlers if run_manager else []:
                if hasattr(handler, "on_wait"):
                    handler.on_wait()  # raises once the run is stopped
        return ChatResult(generations=[ChatGeneration(message=AIMessage("done it"))])


@pytest.fixture
def slow(monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Slow(go=go))
    with TestClient(app_mod.app) as client:
        yield client, go
        go.set()


def _body(**extra):
    return app_mod.ChatBody(message="open the shop", model="lmstudio:x", chat_mode=True, **extra)


def _names(chunks):
    return [c.split("\n", 1)[0].removeprefix("event: ") for c in chunks]


def _data(chunk):
    return json.loads(chunk.split("data: ", 1)[1])




@pytest.mark.parametrize("desktop", [True, False])
def test_a_chat_keeps_the_mode_it_was_made_in(slow, desktop):
    client, go = slow
    go.set()
    r = client.post("/chat/stream", json=_body(desktop_mode=desktop).model_dump())
    thread = r.text.split('"id": "')[1].split('"')[0]
    assert [s["desktop"] for s in client.get("/sessions").json() if s["id"] == thread] == [desktop]
    assert client.get(f"/sessions/{thread}").json()["desktop"] is desktop


def test_older_chats_are_sorted_by_the_tools_they_used(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = db.connect()
    conn.executemany("INSERT INTO sessions (id, folder) VALUES (?, ?)", [("used", None), ("talked", None), ("code", "/x")])
    call = json.dumps([{"name": "mcp__desktop__desktop_do", "args": {}, "result": "ok"}])
    said = json.dumps([{"name": "web_search", "args": {"query": "mcp__desktop__desktop_do"}, "result": ""}])
    conn.executemany("INSERT INTO turns (thread_id, role, text, tool_calls_json) VALUES (?, 'assistant', '', ?)",
                     [("used", call), ("talked", said), ("talked", None), ("code", call)])
    conn.execute("ALTER TABLE sessions DROP COLUMN desktop")
    conn.commit()
    with sqlite3.connect(path) as old:
        conn.backup(old)
    conn.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    for _ in range(2):  # and only once: a later start leaves the marks alone
        conn = db.connect()
        assert {r["id"]: r["desktop"] for r in conn.execute("SELECT id, desktop FROM sessions")} == {"used": 1, "talked": 0, "code": 0}
        conn.close()
        db._INITIALIZED.clear()


def test_a_second_window_sees_the_same_reply_from_its_start(slow):
    client, go = slow

    async def both():
        page, bubble = [], []
        async with aclosing(app_mod.run_turn(_body(desktop_mode=True))) as reply:
            async for chunk in reply:
                page.append(chunk)
                if chunk.startswith("event: turn"):
                    break
            thread = _data(page[0])["id"]
            rest = asyncio.ensure_future(_collect(reply, page))
            follow = await app_mod.chat_follow(thread)
            assert (await app_mod.chat_state(thread))["running"]
            watching = asyncio.ensure_future(_collect(follow.body_iterator, bubble))
            await asyncio.sleep(0.1)
            go.set()
            await asyncio.gather(rest, watching)
        assert not (await app_mod.chat_state(thread))["running"]
        with pytest.raises(HTTPException) as e:
            await app_mod.chat_follow(thread)
        assert e.value.status_code == 409
        return page, bubble

    page, bubble = client.portal.call(both)
    assert _names(bubble)[0] == "session" and _names(bubble)[-1] == "done"
    assert _data(bubble[-1])["text"] == "done it"
    assert [c for c in page if c.startswith("event: token")] == [c for c in bubble if c.startswith("event: token")]


@pytest.mark.parametrize("watched", [True, False])
def test_leaving_the_page_stops_a_reply_only_when_nobody_else_watches(slow, watched):
    client, go = slow

    async def leave():
        bubble: list[str] = []
        reply = app_mod.run_turn(_body(desktop_mode=True))
        thread = _data(await anext(reply))["id"]
        rest = asyncio.ensure_future(_collect(reply, []))
        while thread not in app_mod._RUNS:
            await asyncio.sleep(0.01)
        run = app_mod._RUNS[thread]
        watching = None
        if watched:
            follow = await app_mod.chat_follow(thread)
            watching = asyncio.ensure_future(_collect(follow.body_iterator, bubble))
        await asyncio.sleep(0.1)
        rest.cancel()
        await asyncio.gather(rest, return_exceptions=True)
        assert run.stop.is_set() is not watched
        go.set()
        if watching:
            await watching
        await run.finished
        return bubble

    bubble = client.portal.call(leave)
    if watched:
        assert _data(bubble[-1])["text"] == "done it"


async def _collect(events, into):
    async for chunk in events:
        into.append(chunk)
