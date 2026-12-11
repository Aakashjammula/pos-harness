"""A reply is saved even if the browser leaves; one run per chat; delete waits."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import config, db


# Set once the model is answering: a turn first takes a snapshot, which
# takes longer on Windows (git starts slowly there), so a fixed sleep can
# leave before the model has said anything.
ANSWERING = threading.Event()


class SlowModel(BaseChatModel):
    """Answers "ok" after a pause, so a test can leave mid-reply."""

    delay: float = 0.6

    @property
    def _llm_type(self) -> str:
        return "slow"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "SlowModel":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        ANSWERING.set()
        time.sleep(self.delay)
        return ChatResult(generations=[ChatGeneration(message=AIMessage("ok"))])


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data = tmp_path / "data"
    monkeypatch.setattr(db, "DB_DIR", data)
    monkeypatch.setattr(db, "DB_PATH", data / "checkpoint.db")
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: SlowModel())
    ANSWERING.clear()
    app_mod.app.state.checkpointer = InMemorySaver()
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


def body(folder: Path, thread_id: str | None = None, text: str = "hi"):
    return app_mod.ChatBody(message=text, folder=str(folder), thread_id=thread_id, model="lmstudio:x")


def assistant_turns(thread_id: str) -> list[str]:
    conn = db.connect()
    try:
        rows = conn.execute("SELECT text FROM turns WHERE thread_id = ? AND role = 'assistant'", (thread_id,))
        return [r["text"] for r in rows]
    finally:
        conn.close()


def test_reply_is_saved_when_the_browser_leaves(setup):
    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t1"))

        async def browser():
            async for _ in response.body_iterator:
                pass

        reader = asyncio.create_task(browser())
        for _ in range(100):  # until the model is answering
            if ANSWERING.is_set():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)  # mid-reply: the model is still answering
        reader.cancel()  # what Starlette does when the browser disconnects
        await asyncio.gather(reader, return_exceptions=True)
        for _ in range(50):  # the finished turn is saved in the background
            if assistant_turns("t1"):
                break
            await asyncio.sleep(0.1)

    asyncio.run(scenario())
    assert len(assistant_turns("t1")) == 1


def test_two_requests_on_one_chat_never_run_together(setup):
    async def drain(b):
        response = await app_mod.chat_stream(b)
        return [chunk async for chunk in response.body_iterator]

    async def scenario():
        await drain(body(setup, "t2", "first"))
        running = {"now": 0, "max": 0}
        real = app_mod._stream_turn

        def counting(*a, **k):
            running["now"] += 1
            running["max"] = max(running["max"], running["now"])
            try:
                yield from real(*a, **k)
            finally:
                running["now"] -= 1

        app_mod._stream_turn = counting
        try:
            await asyncio.gather(drain(body(setup, "t2", "a")), drain(body(setup, "t2", "b")))
        finally:
            app_mod._stream_turn = real
        return running["max"]

    assert asyncio.run(scenario()) == 1


def test_delete_waits_for_a_running_reply(setup):
    conn = db.connect()
    conn.execute("INSERT INTO sessions (id, folder, title) VALUES ('t3', ?, 'x')", (str(setup),))
    conn.commit()
    conn.close()

    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t3"))
        it = response.body_iterator
        await it.__anext__()
        consumer = asyncio.create_task(_drain(it))
        for _ in range(100):  # until the reply is actually running
            if "t3" in app_mod._RUNS:
                break
            await asyncio.sleep(0.02)
        await app_mod.delete_session("t3")
        await consumer
        await asyncio.sleep(0.3)

    async def _drain(it):
        async for _ in it:
            pass

    asyncio.run(scenario())
    assert assistant_turns("t3") == []
    conn = db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE id = 't3'").fetchone()[0] == 0
    finally:
        conn.close()


def test_turn_records_its_timing(setup):
    import json as _json

    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t4"))
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(scenario())
    done = next(c for c in chunks if c.startswith("event: done"))
    usage = _json.loads(done.split("data: ", 1)[1])["usage"]
    assert usage["total_ms"] >= 500  # the model takes 0.6 s
    assert "ttft_ms" in usage


class StreamingModel(BaseChatModel):
    """Streams three pieces 0.2 s apart, after a 0.5 s wait (the prefill)."""

    @property
    def _llm_type(self) -> str:
        return "streaming"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "StreamingModel":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage("a b c"))])

    def _stream(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any):
        from langchain_core.messages import AIMessageChunk
        from langchain_core.outputs import ChatGenerationChunk

        time.sleep(0.5)
        for i, piece in enumerate(["a ", "b ", "c"]):
            if i:
                time.sleep(0.2)
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=piece))
            if run_manager:
                run_manager.on_llm_new_token(piece, chunk=chunk)
            yield chunk


def test_each_round_records_its_generating_time(setup, monkeypatch):
    import json as _json

    monkeypatch.setattr(config, "build_model", lambda *a, **k: StreamingModel())

    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t5"))
        return [chunk async for chunk in response.body_iterator]

    done = next(c for c in asyncio.run(scenario()) if c.startswith("event: done"))
    usage = _json.loads(done.split("data: ", 1)[1])["usage"]
    gen = usage["rounds"][0]["gen_ms"]
    # First piece to last: the two 0.2 s gaps, not the 0.5 s wait before them.
    assert 350 <= gen < 800
    assert usage["gen_ms"] == gen


def test_a_turn_can_be_undone(setup, monkeypatch, tmp_path):
    import json as _json

    from fastapi.testclient import TestClient

    from pos import snapshots

    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    conn = db.connect()
    conn.execute("INSERT INTO sessions (id, folder, title) VALUES ('t5', ?, 'x')", (str(setup),))
    conn.commit()
    conn.close()
    (setup / "a.txt").write_text("before\n")

    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t5"))
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(scenario())
    usage = _json.loads(next(c for c in chunks if c.startswith("event: done")).split("data: ", 1)[1])["usage"]
    (setup / "a.txt").write_text("agent changed this\n")
    r = TestClient(app_mod.app).post("/sessions/t5/restore", json={"snapshot": usage["snapshot"]})
    assert r.status_code == 200
    assert (setup / "a.txt").read_text() == "before\n"


class ToolThenText(BaseChatModel):
    """Round 1: a tool call, at once. Round 2, 1 s later: "Looking." and
    another call. Round 3: "Done."."""

    @property
    def _llm_type(self) -> str:
        return "tool-then-text"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ToolThenText":
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # pragma: no cover -- streamed
        raise NotImplementedError

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.messages import AIMessageChunk, ToolMessage
        from langchain_core.outputs import ChatGenerationChunk

        def call(n):
            return AIMessageChunk(content="", tool_call_chunks=[
                {"name": "ls", "args": '{"path": "/"}', "id": f"call{n}", "index": 0, "type": "tool_call_chunk"}])

        ran = sum(isinstance(m, ToolMessage) for m in messages)
        if ran == 0:
            chunks = [call(1)]
        elif ran == 1:
            time.sleep(1.0)
            chunks = [AIMessageChunk(content="Looking."), call(2)]
        else:
            chunks = [AIMessageChunk(content="Done.")]
        for chunk in chunks:
            yield ChatGenerationChunk(message=chunk)


def test_ttft_counts_any_first_token_and_rounds_are_paragraphs(setup, monkeypatch):
    """15: ttft is the first token of any kind; 16: the stream has the saved text's breaks."""
    import json as _json

    monkeypatch.setattr(config, "build_model", lambda *a, **k: ToolThenText())

    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t6"))
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(scenario())
    done = _json.loads(next(c for c in chunks if c.startswith("event: done")).split("data: ", 1)[1])
    usage = done["usage"]
    # The tool call came at once; the text only a second later.
    assert usage["ttft_ms"] is not None and usage["ttft_ms"] < usage["total_ms"] - 800
    streamed = "".join(_json.loads(c.split("data: ", 1)[1])["text"] for c in chunks if c.startswith("event: token"))
    assert done["text"] == "Looking.\n\nDone." and streamed == done["text"]


class CutOffToolCall(BaseChatModel):
    """Streams a bit, then fails as LM Studio does on a cut-off tool call; fine when asked again."""

    calls: list = []

    @property
    def _llm_type(self) -> str:
        return "cut-off"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "CutOffToolCall":
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # pragma: no cover -- streamed
        raise NotImplementedError

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.messages import AIMessageChunk
        from langchain_core.outputs import ChatGenerationChunk

        CutOffToolCall.calls.append(messages)
        if len(CutOffToolCall.calls) == 1:
            yield ChatGenerationChunk(message=AIMessageChunk(content="Writing"))
            raise RuntimeError("Unterminated string in JSON at position 2090 (line 1 column 2091)")
        yield ChatGenerationChunk(message=AIMessageChunk(content="Done."))


def test_a_cut_off_tool_call_is_asked_for_again(setup, monkeypatch):
    """11: invalid tool-call JSON from the server no longer fails the whole turn."""
    import json as _json

    CutOffToolCall.calls = []
    monkeypatch.setattr(config, "build_model", lambda *a, **k: CutOffToolCall())

    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t7"))
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(scenario())
    assert not any(c.startswith("event: error") for c in chunks), chunks[-1]
    done = _json.loads(next(c for c in chunks if c.startswith("event: done")).split("data: ", 1)[1])
    assert done["text"].endswith("Done.") and len(CutOffToolCall.calls) == 2
    assert "not valid JSON" in str(CutOffToolCall.calls[1][-1].content)


def test_a_model_failure_still_fails_the_turn(setup, monkeypatch):
    class Broken(CutOffToolCall):
        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
            from langchain_core.messages import AIMessageChunk
            from langchain_core.outputs import ChatGenerationChunk

            yield ChatGenerationChunk(message=AIMessageChunk(content="Hm"))
            raise RuntimeError("model server crashed")

    monkeypatch.setattr(config, "build_model", lambda *a, **k: Broken())

    async def scenario():
        response = await app_mod.chat_stream(body(setup, "t8"))
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(scenario())
    assert chunks[-1].startswith("event: error") and "model server crashed" in chunks[-1]
