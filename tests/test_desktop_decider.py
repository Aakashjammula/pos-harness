"""Tests for FastDecider, DesktopOrderMiddleware decider/stream_exec hooks, and fast_decider option."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from pos.desktop.decider import DeciderResult, FastDecider
from pos.desktop.options import Options, merge, tidy
from pos.desktop.order import DesktopOrderMiddleware


class _ToolReq:
    """Minimal ToolCallRequest stand-in supporting .override(...)."""

    def __init__(self, tool_call: dict, messages: list | None = None) -> None:
        self.tool_call = tool_call
        self.state = {"messages": messages or []}

    def override(self, **kwargs):
        return _ToolReq(kwargs.get("tool_call", self.tool_call), self.state["messages"])


# -- FastDecider -------------------------------------------------------------------------


def test_fast_decider_done_true_and_false():
    seen = []

    def fake_invoke(messages):
        seen.append(messages)
        return AIMessage(content='{"done": true, "reply": "Opened Firefox."}')

    decider = FastDecider("ollama:qwen3-vl:2b-instruct", invoke=fake_invoke)
    img = {"type": "image", "base64": "AAAA", "mime_type": "image/png"}
    res = decider.check("Open Firefox", "desktop_open(app='Firefox')", "Opened Firefox", img)
    assert res == DeciderResult(True, "Opened Firefox.")
    assert len(seen) == 1
    assert isinstance(seen[0][1].content, list)
    assert seen[0][1].content[1] == img

    decider_false = FastDecider("ollama:qwen3-vl:2b-instruct", invoke=lambda _m: '{"done": false, "reply": "Still loading."}')
    assert decider_false.check("Open Firefox", "desktop_open", "Launching...") == DeciderResult(False, "")


def test_fast_decider_markdown_fenced_json():
    fenced = '```json\n{"done": true, "reply": "Saved the document."}\n```'
    decider = FastDecider("ollama:qwen3-vl:2b-instruct", invoke=lambda _m: fenced)
    assert decider.check("Save file", "desktop_do", "Saved") == DeciderResult(True, "Saved the document.")


@pytest.mark.parametrize(
    "bad_output",
    [
        "not json at all",
        '["done", true]',
        '{"done": "true", "reply": "Looks done."}',
        '{"done": true, "reply": "   "}',
        '{"done": true}',
        "",
    ],
)
def test_fast_decider_invalid_or_incomplete_json_falls_back(bad_output):
    decider = FastDecider("ollama:qwen3-vl:2b-instruct", invoke=lambda _m: bad_output)
    assert decider.check("Goal", "Action", "Result") == DeciderResult(False, "")


def test_fast_decider_exception_falls_back():
    def boom(_messages):
        raise RuntimeError("model offline")

    decider = FastDecider("ollama:qwen3-vl:2b-instruct", invoke=boom)
    assert decider.check("Goal", "Action", "Result") == DeciderResult(False, "")


def test_fast_decider_start_check_runs_async():
    decider = FastDecider("ollama:qwen3-vl:2b-instruct", invoke=lambda _m: '{"done": true, "reply": "Done."}')
    fut = decider.start_check("Goal", "Action", "Result", None)
    assert fut.result(timeout=2.0) == DeciderResult(True, "Done.")


# -- DesktopOrderMiddleware + FastDecider ------------------------------------------------


def _messages_for(*calls: dict, goal: str = "Click Save") -> list:
    return [HumanMessage(content=goal), AIMessage(content="", tool_calls=list(calls))]


def test_order_middleware_short_circuits_big_model_when_done():
    decider = FastDecider("test:tiny", invoke=lambda _m: '{"done": true, "reply": "Clicked Save."}')
    mw = DesktopOrderMiddleware(decider=decider)
    call = {"id": "c1", "name": "mcp__desktop__desktop_click", "args": {"app": "Kate", "ref": "e1"}}
    req = _ToolReq(call, _messages_for(call))

    tool_res = mw.wrap_tool_call(req, lambda _r: ToolMessage(content="Clicked Save.", tool_call_id="c1", name=call["name"]))
    assert tool_res.content == "Clicked Save."

    big_called = []
    model_res = mw.wrap_model_call(SimpleNamespace(), lambda _r: big_called.append(True) or AIMessage(content="Big model"))
    assert isinstance(model_res, AIMessage)
    assert model_res.content == "Clicked Save."
    assert big_called == []


def test_order_middleware_async_short_circuits_big_model():
    decider = FastDecider("test:tiny", invoke=lambda _m: '{"done": true, "reply": "Opened Kate."}')
    mw = DesktopOrderMiddleware(decider=decider)
    call = {"id": "c1", "name": "mcp__desktop__desktop_open", "args": {"app": "Kate"}}
    req = _ToolReq(call, _messages_for(call, goal="Open Kate"))

    async def run():
        async def tool_handler(_r):
            return ToolMessage(content="Opened Kate", tool_call_id="c1", name=call["name"])

        await mw.awrap_tool_call(req, tool_handler)

        big_called = []

        async def model_handler(_r):
            big_called.append(True)
            return AIMessage(content="Big model")

        res = await mw.awrap_model_call(SimpleNamespace(), model_handler)
        return res, big_called

    res, big_called = asyncio.run(run())
    assert isinstance(res, AIMessage) and res.content == "Opened Kate." and big_called == []


def test_order_middleware_calls_big_model_when_not_done_or_tool_errored():
    decider = FastDecider("test:tiny", invoke=lambda _m: '{"done": false, "reply": "Need another click."}')
    mw = DesktopOrderMiddleware(decider=decider)
    call = {"id": "c1", "name": "mcp__desktop__desktop_type", "args": {"text": "hi"}}
    req = _ToolReq(call, _messages_for(call))

    mw.wrap_tool_call(req, lambda _r: ToolMessage(content="Typed hi", tool_call_id="c1", name=call["name"]))
    big_called = []
    res = mw.wrap_model_call(SimpleNamespace(), lambda _r: big_called.append(True) or AIMessage(content="Next step"))
    assert res.content == "Next step" and big_called == [True]

    # When the tool errors, decider must not run and big model handles recovery.
    invoked = []
    mw_err = DesktopOrderMiddleware(decider=FastDecider("test:tiny", invoke=lambda _m: invoked.append(True) or '{"done": true, "reply": "x"}'))
    mw_err.wrap_tool_call(
        req,
        lambda _r: ToolMessage(content="Error: element not found", tool_call_id="c1", name=call["name"], status="error"),
    )
    res2 = mw_err.wrap_model_call(SimpleNamespace(), lambda _r: AIMessage(content="Recovering"))
    assert res2.content == "Recovering" and invoked == []


def test_order_middleware_decider_timeout_falls_back_to_big_model():
    def slow_invoke(_m):
        time.sleep(0.3)
        return '{"done": true, "reply": "Too late."}'

    mw = DesktopOrderMiddleware(decider=FastDecider("test:tiny", invoke=slow_invoke, timeout=0.05))
    call = {"id": "c1", "name": "mcp__desktop__desktop_do", "args": {"app": "Kate", "steps": "press Return"}}
    req = _ToolReq(call, _messages_for(call))
    mw.wrap_tool_call(req, lambda _r: ToolMessage(content="Done", tool_call_id="c1", name=call["name"]))

    res = mw.wrap_model_call(SimpleNamespace(), lambda _r: AIMessage(content="Main planner"))
    assert res.content == "Main planner"


def test_order_middleware_only_decides_on_last_mutating_call():
    invoked = []
    mw = DesktopOrderMiddleware(decider=FastDecider("test:tiny", invoke=lambda _m: invoked.append(True) or '{"done": true, "reply": "All done."}'))
    c1 = {"id": "c1", "name": "mcp__desktop__desktop_click", "args": {"app": "Kate", "ref": "e1"}}
    c2 = {"id": "c2", "name": "mcp__desktop__desktop_type", "args": {"app": "Kate", "ref": "e1", "text": "hello"}}
    msgs = _messages_for(c1, c2)

    mw.wrap_tool_call(_ToolReq(c1, msgs), lambda _r: ToolMessage(content="Clicked", tool_call_id="c1", name=c1["name"]))
    assert invoked == []  # not the last desktop call in the reply

    mw.wrap_tool_call(_ToolReq(c2, msgs), lambda _r: ToolMessage(content="Typed", tool_call_id="c2", name=c2["name"]))
    res = mw.wrap_model_call(SimpleNamespace(), lambda _r: AIMessage(content="Main planner"))
    assert res.content == "All done." and len(invoked) == 1


# -- DesktopOrderMiddleware + stream_exec ------------------------------------------------


class _FakeStreamExec:
    def __init__(self, remaining: str, err: str, done_count: int) -> None:
        self.result = (remaining, err, done_count)
        self.seen: list[tuple[str, str, str]] = []

    def consume(self, call_id: str, app: str, steps: str):
        self.seen.append((call_id, app, steps))
        return self.result


def test_stream_exec_overrides_remaining_steps():
    se = _FakeStreamExec(remaining="press Return", err="", done_count=2)
    mw = DesktopOrderMiddleware(stream_exec=se)
    call = {"id": "c1", "name": "mcp__desktop__desktop_do", "args": {"app": "Kate", "steps": "click 10 10\ntype hi\npress Return"}}
    req = _ToolReq(call, _messages_for(call))

    received = []
    mw.wrap_tool_call(req, lambda r: received.append(r.tool_call["args"]["steps"]) or ToolMessage(content="ok", tool_call_id="c1", name=call["name"]))
    assert se.seen == [("c1", "Kate", "click 10 10\ntype hi\npress Return")]
    assert received == ["press Return"]


def test_stream_exec_sets_settle_only_when_all_lines_ran():
    se = _FakeStreamExec(remaining="   ", err="", done_count=3)
    mw = DesktopOrderMiddleware(stream_exec=se)
    call = {"id": "c1", "name": "mcp__desktop__desktop_do", "args": {"app": "Kate", "steps": "press a\npress b"}}
    req = _ToolReq(call, _messages_for(call))

    received = []

    async def run():
        async def handler(r):
            received.append(r.tool_call["args"]["steps"])
            return ToolMessage(content="ok", tool_call_id="c1", name=call["name"])

        return await mw.awrap_tool_call(req, handler)

    asyncio.run(run())
    assert received == ["__settle_only__"]


def test_stream_exec_early_error_skips_handler():
    se = _FakeStreamExec(remaining="", err="Error: mid-stream step failed", done_count=1)
    mw = DesktopOrderMiddleware(stream_exec=se)
    call = {"id": "c1", "name": "mcp__desktop__desktop_do", "args": {"app": "Kate", "steps": "press a"}}
    req = _ToolReq(call, _messages_for(call))

    handler_called = []
    res = mw.wrap_tool_call(req, lambda _r: handler_called.append(True) or ToolMessage(content="ok", tool_call_id="c1", name=call["name"]))
    assert handler_called == []
    assert isinstance(res, ToolMessage)
    assert res.status == "error"
    assert res.content == "Error: mid-stream step failed"


# -- Options.fast_decider ----------------------------------------------------------------


def test_options_fast_decider_tidy_and_merge():
    assert tidy({}).fast_decider == ""
    assert tidy({"fast_decider": 123}).fast_decider == ""
    assert tidy({"fast_decider": "  ollama:qwen3-vl:2b-instruct  "}).fast_decider == "ollama:qwen3-vl:2b-instruct"
    assert len(tidy({"fast_decider": "a" * 200}).fast_decider) == 120

    merged = merge({"mouse": "slow"}, {"fast_decider": " anthropic:claude-haiku-4-5 "})
    assert merged["mouse"] == "slow"
    assert merged["fast_decider"] == "anthropic:claude-haiku-4-5"
    assert Options().fast_decider == ""
