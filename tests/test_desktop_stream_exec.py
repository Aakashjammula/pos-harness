"""Tests for mid-stream desktop action execution (`StreamExecutor`, `Hands.step`, `desktop_step`)."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from pos import mcp
from pos.desktop.atspi import DesktopError, Stopped
from pos.desktop.hands import Hands
from pos.desktop.kwin import Window
from pos.desktop.options import Options
from pos.desktop.stream_exec import DO_TOOL, StreamExecutor, extract_partial_do_args
from pos.servers.desktop import Session, desktop_server

GAME = Window("2048", "chromium", 1)
OTHER = Window("Notes", "kate", 2)


class FakeScreen:
    alive, count, size, origin = True, 1, (1000, 1000), (0, 0)

    def __init__(self) -> None:
        self.did: list[tuple] = []
        self.screen = self

    def latest(self) -> Image.Image:
        return Image.new("RGB", (20, 20))

    def wait_news(self, _seen: int, _timeout: float) -> bool:
        return False

    def __getattr__(self, name: str):
        return lambda *args: self.did.append((name, *args))


class FakeKWin:
    def __init__(self, front: Window = GAME, under: Window | None = None) -> None:
        self.front = front
        self.under = under or front
        self.cursor = None
        self.activated: list[str] = []

    def look(self, points, activate: str = ""):
        if activate:
            self.activated.append(activate)
            self.front = GAME
            self.under = GAME
        return self.front, [self.under] * len(points)

    def close(self) -> None:
        pass


def _make_hands(front: Window = GAME, under: Window | None = None):
    screen, kwin = FakeScreen(), FakeKWin(front, under)
    desktop = SimpleNamespace(
        bus=SimpleNamespace(check=lambda: None),
        name_at=lambda *_a: "",
        password_focused=lambda _pid: False,
    )
    return Hands(desktop, None, screen, kwin, sleep=lambda _s: None), screen, kwin


# -- Partial JSON extraction --------------------------------------------------------


def test_extract_partial_json_app_before_steps_and_escapes():
    raw = r'{"app": "chromium", "steps": "click 100 200\ntype \"hi\\there\"\t\npress a'
    app, steps, closed = extract_partial_do_args(raw)
    assert app == "chromium"
    assert steps == 'click 100 200\ntype "hi\\there"\t\npress a'
    assert closed is False


def test_extract_partial_json_steps_before_app():
    # Before app closes, app is None
    raw1 = r'{"steps": "click 100 200\npress Up\n", "app": "chrom'
    app1, steps1, closed1 = extract_partial_do_args(raw1)
    assert app1 is None
    assert steps1 == "click 100 200\npress Up\n"
    assert closed1 is True

    # Once app closes, both are extracted
    raw2 = r'{"steps": "click 100 200\npress Up\n", "app": "chromium"}'
    app2, steps2, closed2 = extract_partial_do_args(raw2)
    assert app2 == "chromium"
    assert steps2 == "click 100 200\npress Up\n"
    assert closed2 is True


def test_extract_partial_json_ignores_embedded_app_key_and_trailing_backslash():
    raw = r'{"steps": "type {\"app\": \"fake\"}\nclick 10 20' + "\\"
    app, steps, closed = extract_partial_do_args(raw)
    assert app is None
    assert steps == 'type {"app": "fake"}\nclick 10 20'
    assert closed is False


def test_incomplete_trailing_line_not_dispatched_until_newline():
    ran: list[tuple[str, str]] = []
    ex = StreamExecutor(lambda app, line: (ran.append((app, line)), "Done.")[1])
    try:
        # Incomplete line without \n: must NOT dispatch
        ex.feed("c1", DO_TOOL, r'{"app": "chromium", "steps": "click 100 200')
        time.sleep(0.05)
        assert ran == []

        # Non-desktop_do tool: ignored
        ex.feed("c2", "mcp__desktop__desktop_click", r'{"app": "chromium", "steps": "click 100 200\n"}')
        time.sleep(0.05)
        assert ran == []

        # Now \n arrives for line 1, while line 2 is still streaming
        ex.feed("c1", DO_TOOL, r'{"app": "chromium", "steps": "click 100 200\npress Ri')
        remaining, err, done = ex.consume("c1", "chromium", "click 100 200\npress Right")
        assert err is None
        assert done == 1
        assert ran == [("chromium", "click 100 200")]
        assert remaining == "press Right"
    finally:
        ex.close()


def test_steps_before_app_dispatches_once_app_closes():
    ran: list[tuple[str, str]] = []
    ex = StreamExecutor(lambda app, line: (ran.append((app, line)), "Done.")[1])
    try:
        ex.feed("c1", DO_TOOL, r'{"steps": "click 10 20\npress Up\n", "app": "chro')
        time.sleep(0.05)
        assert ran == []

        ex.feed("c1", DO_TOOL, r'{"steps": "click 10 20\npress Up\n", "app": "chromium"}')
        remaining, err, done = ex.consume("c1", "chromium", "click 10 20\npress Up\n")
        assert err is None
        assert done == 2
        assert remaining == ""
        assert ran == [("chromium", "click 10 20"), ("chromium", "press Up")]
    finally:
        ex.close()


# -- Safety gate --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("app", "bad_line"),
    [
        ("chromium", "press shift+ctrl+w"),
        ("chromium", "press alt+F4"),
        ("chromium", "press Delete"),
        ("chromium", "type sk-1234567890"),
        ("Slack", "press Enter"),
        ("konsole", "click 100 100"),
        ("chromium", "watch 30"),
        ("chromium", "aim click the submit button"),
        ("chromium", "help"),
        ("chromium", "if 100 100 is red: press Up"),
    ],
)
def test_safety_gate_halts_and_leaves_remaining_lines(app: str, bad_line: str):
    ran: list[tuple[str, str]] = []
    ex = StreamExecutor(lambda a, ln: (ran.append((a, ln)), "Done.")[1])
    try:
        # Line 1 is safe (unless app itself is a terminal), line 2 is unsafe, line 3 is safe
        first = "type hello" if app == "Slack" else "click 50 50"
        full = f"{first}\n{bad_line}\nclick 90 90"
        raw = '{"app": "' + app + '", "steps": "' + full.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"}'
        ex.feed("c1", DO_TOOL, raw)
        remaining, err, done = ex.consume("c1", app, full)
        assert err is None
        if app == "konsole":
            assert done == 0
            assert ran == []
            assert remaining == full
        else:
            assert done == 1
            assert ran == [(app, first)]
            assert remaining == f"{bad_line}\nclick 90 90"
    finally:
        ex.close()


# -- Ordered execution, consume(), and error propagation ----------------------------


def test_ordered_execution_and_consume_when_all_done():
    ran: list[tuple[str, str]] = []

    def slow_dispatch(app: str, line: str) -> str:
        time.sleep(0.01)
        ran.append((app, line))
        return "Done."

    ex = StreamExecutor(slow_dispatch)
    try:
        steps = ["click 10 10", "press Up", "press Down", "type ok"]
        buf = '{"app": "chromium", "steps": "'
        for s in steps:
            buf += s + r"\n"
            ex.feed("c1", DO_TOOL, buf)
        remaining, err, done = ex.consume("c1", "chromium", "\n".join(steps))
        assert err is None
        assert done == 4
        assert remaining == ""
        assert ran == [("chromium", s) for s in steps]
    finally:
        ex.close()


def test_consume_without_prior_feed_returns_full_steps():
    ex = StreamExecutor(lambda _a, _l: "Done.")
    try:
        remaining, err, done = ex.consume("unknown", "chromium", "click 1 1\npress a")
        assert remaining == "click 1 1\npress a"
        assert err is None
        assert done == 0
    finally:
        ex.close()


@pytest.mark.parametrize("fail_msg", ["Error: window moved", "Stopped by the user."])
def test_error_propagation_stops_subsequent_steps(fail_msg: str):
    ran: list[str] = []

    def dispatch(_app: str, line: str) -> str:
        ran.append(line)
        if line == "press b":
            return fail_msg
        return "Done."

    ex = StreamExecutor(dispatch)
    try:
        raw = r'{"app": "chromium", "steps": "press a\npress b\npress c\n"}'
        ex.feed("c1", DO_TOOL, raw)
        remaining, err, done = ex.consume("c1", "chromium", "press a\npress b\npress c")
        assert remaining is None
        assert err == fail_msg
        assert done == 1
        assert ran == ["press a", "press b"]
    finally:
        ex.close()


def test_stop_event_prevents_dispatch():
    stop = threading.Event()
    stop.set()
    ran: list[str] = []
    ex = StreamExecutor(lambda _a, ln: (ran.append(ln), "Done.")[1], stop=stop)
    try:
        ex.feed("c1", DO_TOOL, r'{"app": "chromium", "steps": "click 10 10\n"}')
        remaining, err, done = ex.consume("c1", "chromium", "click 10 10")
        assert ran == []
        assert remaining == "click 10 10"
        assert err is None
        assert done == 0
    finally:
        ex.close()


# -- Hands.step(), Hands.do(__settle_only__), and desktop_step internal tool --------


def test_hands_step_executes_activates_and_refuses_watch_aim():
    h, screen, kwin = _make_hands(front=OTHER)
    assert h.step("chromium", "press a") == "Done."
    assert kwin.activated == ["chromium"]
    assert screen.did == [("key", ord("a"), True), ("key", ord("a"), False)]

    for bad in ("watch 5 saved", "aim click it", "press a\npress b"):
        with pytest.raises(DesktopError):
            h.step("chromium", bad)


def test_hands_step_releases_keys_on_stop():
    h, screen, _ = _make_hands()
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls > 6:
            raise Stopped

    h.desktop.bus.check = check
    with pytest.raises(Stopped):
        h.step("chromium", "hold Left 5000")
    assert screen.did == [("key", 0xFF51, True), ("key", 0xFF51, False)]


def test_hands_do_settle_only_returns_fresh_screenshot_without_steps():
    h, screen, _ = _make_hands()
    settled = []
    h._settle = lambda s, *_a: settled.append(s)
    picture, said = h.do("chromium", "__settle_only__")
    assert picture is not None and picture.startswith(b"\xff\xd8")
    assert said.startswith("Did steps.")
    assert settled == [screen]
    assert screen.did == []


@pytest.mark.skipif(sys.platform != "linux", reason="D-Bus is Linux only")
def test_desktop_step_is_internal_and_respects_guide_only():
    assert "desktop_step" not in next(b for b in mcp.BUILTINS if b.name == "desktop").tools

    h, screen, _ = _make_hands()
    guide_only = [False]
    session = Session(None, set(), options=lambda: Options(guide_only=guide_only[0]))
    session._desktop = h.desktop
    session._hands = h
    session._open = lambda: h.desktop  # type: ignore[method-assign]
    session.marks = SimpleNamespace(clear=lambda: None)
    server = desktop_server(session)

    res = str(asyncio.run(server.call_tool("desktop_step", {"app": "chromium", "step": "press a"})))
    assert "Done." in res
    assert screen.did == [("key", ord("a"), True), ("key", ord("a"), False)]

    guide_only[0] = True
    res2 = str(asyncio.run(server.call_tool("desktop_step", {"app": "chromium", "step": "press b"})))
    assert "guide only" in res2
    assert len(screen.did) == 2


# -- DesktopOrderMiddleware + stream_exec ------------------------------------------------


class _FakeStreamExec:
    def __init__(self, remaining: str, err: str, done_count: int) -> None:
        self.result = (remaining, err, done_count)
        self.seen: list[tuple[str, str, str]] = []

    def consume(self, call_id: str, app: str, steps: str):
        self.seen.append((call_id, app, steps))
        return self.result


class _ToolReq:
    def __init__(self, tool_call: dict, messages: list) -> None:
        self.tool_call = tool_call
        self.state = {"messages": messages}

    def override(self, **kwargs):
        return _ToolReq(kwargs.get("tool_call", self.tool_call), self.state["messages"])


def test_order_middleware_stream_exec_overrides_and_settle_only():
    from langchain_core.messages import AIMessage, ToolMessage
    from pos.desktop.order import DesktopOrderMiddleware

    se = _FakeStreamExec(remaining="press Return", err="", done_count=2)
    mw = DesktopOrderMiddleware(stream_exec=se)
    call = {"id": "c1", "name": DO_TOOL, "args": {"app": "Kate", "steps": "click 10 10\ntype hi\npress Return"}}
    req = _ToolReq(call, [AIMessage(content="", tool_calls=[call])])

    received = []
    mw.wrap_tool_call(req, lambda r: received.append(r.tool_call["args"]["steps"]) or ToolMessage(content="ok", tool_call_id="c1", name=call["name"]))
    assert se.seen == [("c1", "Kate", "click 10 10\ntype hi\npress Return")]
    assert received == ["press Return"]

    se2 = _FakeStreamExec(remaining="   ", err="", done_count=3)
    mw2 = DesktopOrderMiddleware(stream_exec=se2)
    call2 = {"id": "c2", "name": DO_TOOL, "args": {"app": "Kate", "steps": "press a\npress b"}}
    req2 = _ToolReq(call2, [AIMessage(content="", tool_calls=[call2])])
    received2 = []

    async def run():
        async def handler(r):
            received2.append(r.tool_call["args"]["steps"])
            return ToolMessage(content="ok", tool_call_id="c2", name=call2["name"])

        return await mw2.awrap_tool_call(req2, handler)

    asyncio.run(run())
    assert received2 == ["__settle_only__"]

    se3 = _FakeStreamExec(remaining="", err="Error: mid-stream step failed", done_count=1)
    mw3 = DesktopOrderMiddleware(stream_exec=se3)
    call3 = {"id": "c3", "name": DO_TOOL, "args": {"app": "Kate", "steps": "press a"}}
    req3 = _ToolReq(call3, [AIMessage(content="", tool_calls=[call3])])
    handler_called = []
    res = mw3.wrap_tool_call(req3, lambda _r: handler_called.append(True) or ToolMessage(content="ok", tool_call_id="c3", name=call3["name"]))
    assert handler_called == []
    assert res.status == "error" and res.content == "Error: mid-stream step failed"

