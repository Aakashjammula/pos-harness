"""The bubble: its route and lifecycle, its conversation with pos, its window."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pos import db, http_headers, mcp
from pos.desktop.bubble import __main__ as helper
from pos.desktop.bubble import labels, process, views
from pos.desktop.bubble.mic import Mic
from pos.desktop.bubble.talk import Pos, PosError, Talk, events

HERE = views.HERE


def _until(check, seconds: float = 5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := check():
            return value
        time.sleep(0.01)
    raise AssertionError("timed out")


class MockPos:
    """Answers like pos: each reply is a list of events, or a function of (send, body)."""

    def __init__(self) -> None:
        self.replies: list = []
        self.sessions: dict[str, dict] = {}
        self.sessions_list: list[dict] = []
        self.seen: list[tuple[str, dict, dict]] = []
        self.stopped = threading.Event()
        self.followed: list[str] = []
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _json(self, body, status=200):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.startswith("/chat/follow"):
                    mock.followed.append(self.path.partition("=")[2])
                    self._reply(mock.replies.pop(0), None)
                    return
                if self.path == "/sessions":
                    self._json(mock.sessions_list)
                    return
                found = mock.sessions.get(self.path.rpartition("/")[2])
                self._json(found or {"detail": "session not found"}, 200 if found else 404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                mock.seen.append((self.path, body, dict(self.headers)))
                if self.path == "/chat/stop":
                    mock.stopped.set()
                    self._json({"stopped": True})
                    return
                self._reply(mock.replies.pop(0), body)

            def _reply(self, reply, body):
                if isinstance(reply, int):
                    self._json({"detail": "Missing or wrong API token. Reload pos."}, reply)
                    return
                self.send_response(200)
                self.end_headers()

                def send(name, data):
                    self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
                    self.wfile.flush()

                if callable(reply):
                    reply(send, body)
                else:
                    for name, data in reply:
                        send(name, data)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"

    def bodies(self, path: str = "/chat/stream") -> list[dict]:
        return [b for p, b, _ in self.seen if p == path]


@pytest.fixture
def pos_mock():
    mock = MockPos()
    yield mock
    mock.http.shutdown()
    mock.http.server_close()


@pytest.fixture
def talk(pos_mock, tmp_path):
    t = Talk(Pos(pos_mock.url, "secret-token"), tmp_path / "bubble.json", model="m1")
    yield t
    t.close()


def _idle(talk: Talk) -> dict:
    return _until(lambda: (s := talk.state()) and not s["busy"] and s)


PAY = {"tool": "mcp__desktop__desktop_click", "args": {"app": "Shop", "element": "Pay now", "ref": "e9"}}
ASKS = [("session", {"id": "t1"}), ("done", {"text": "", "finish_reason": "approval", "approval": {**PAY, "count": 1, "items": [PAY]}})]


# -- events and words -----------------------------------------------------------


def test_events_are_parsed_and_bad_ones_skipped():
    raw = b': hello\n\nevent: token\ndata: {"text": "a\\nb"}\n\nevent: token\ndata: {oops\n\nevent: x\n\nevent: done\r\ndata: {"text": "z"}\r\n\r\nevent: token\ndata: {"text": "cut"}'
    assert list(events(iter(raw.splitlines(keepends=True)))) == [("token", {"text": "a\nb"}), ("done", {"text": "z"})]


@pytest.mark.parametrize(("tool", "args", "line"), [
    ("mcp__desktop__desktop_click", {"app": "kcalc", "element": "Seven", "ref": "e1"}, "Pressing Seven in kcalc"),
    ("mcp__desktop__desktop_type", {"app": "Kate", "element": "Name", "text": "x"}, "Typing into Name in Kate"),
    ("mcp__desktop__desktop_snapshot", {"app": "Kate"}, "Reading Kate"),
    ("mcp__desktop__desktop_new_thing", {"app": "Kate"}, "New thing in Kate"),
    ("mcp__desktop__desktop_open", {"app": "firefox", "url": "https://x.org"}, "Opening firefox"),
    ("mcp__desktop__desktop_screen", {}, "Looking at the screen"),
    ("mcp__desktop__desktop_do", {"app": "Game", "steps": "press Left\npress Up\n"}, "In Game: press Left (+1 more)"),
    ("mcp__desktop__desktop_do", {}, "Using an app"),
    ("execute", {"command": "ls"}, "Running a command"),
    ("mcp__github__list_issues", {}, "Using list issues"),
])
def test_live_line(tool, args, line):
    assert labels.live(tool, args) == line


def test_an_approval_shows_every_argument_and_says_when_it_is_cut():
    item = labels.approval_item(PAY["tool"], {**PAY["args"], "text": "hello", "replace_all": True})
    assert item["title"] == "Press Pay now in Shop"
    assert "text: hello" in item["detail"] and "replace_all: true" in item["detail"]
    steps = "press Left\npress Up"
    assert steps in labels.approval_item("mcp__desktop__desktop_do", {"app": "Game", "steps": steps})["detail"]
    assert "500 more characters" in labels.approval_item("execute", {"command": "x" * (labels._MAX_APPROVAL + 500 - 9)})["detail"]


# -- the conversation -------------------------------------------------------------


def test_a_message_is_sent_as_the_page_would_and_the_chat_goes_on(talk, pos_mock, tmp_path):
    pos_mock.replies = [[("session", {"id": "t1"}), ("token", {"text": "**42"}), ("done", {"text": "**42**"})], [("done", {"text": "ok"})]]
    assert talk.send(" 7 x 6? ")
    assert _idle(talk)["reply"] == "42"
    assert talk.send("again")
    assert _idle(talk)["reply"] == "ok"
    first, second = pos_mock.bodies()
    assert first == {"message": "7 x 6?", "model": "m1", "permission_mode": "auto", "chat_mode": True, "desktop_mode": True}
    assert second["thread_id"] == "t1"
    headers = pos_mock.seen[0][2]
    assert headers["Cookie"] == f"{http_headers.COOKIE}=secret-token"
    assert headers["Origin"] == pos_mock.url
    assert json.loads((tmp_path / "bubble.json").read_text())["thread_id"] == "t1"


def test_live_line_then_stop(talk, pos_mock):
    def reply(send, _body):
        send("session", {"id": "t1"})
        send("activity", {"id": "1", "tool": "mcp__desktop__desktop_click", "args": {"app": "kcalc", "element": "Seven"}})
        assert pos_mock.stopped.wait(5)
        send("done", {"text": "Half", "finish_reason": "stopped"})

    pos_mock.replies = [reply]
    talk.send("go")
    _until(lambda: talk.state()["line"] == "Pressing Seven in kcalc")
    talk.stop()
    state = _idle(talk)
    assert (state["reply"], state["notice"], state["line"]) == ("Half", "Stopped.", "")
    assert pos_mock.bodies("/chat/stop") == [{"thread_id": "t1"}]


def test_the_window_gets_every_step_and_what_the_model_thinks(talk, pos_mock):
    do, go = "mcp__desktop__desktop_do", threading.Event()

    def reply(send, _body):
        send("session", {"id": "t1"})
        send("activity", {"id": "1", "tool": "mcp__desktop__desktop_screen", "args": {}})
        send("activity_result", {"id": "1", "result": "In front: Game"})
        send("activity", {"id": "2", "tool": do, "args": {"app": "Game", "steps": "click 5 5\nwait 1500\npress Up"}})
        send("activity_result", {"id": "2", "result": "Error: There is no window there."})
        send("reasoning", {"text": "The game is "})
        send("reasoning", {"text": "paused."})
        assert go.wait(5)
        send("activity", {"id": "3", "tool": do, "args": {"app": "Game", "steps": "press a"}})
        send("done", {"text": "", "finish_reason": "approval", "approval": {**PAY, "items": [PAY]}})

    def resumed(send, _body):
        send("activity", {"id": "3", "tool": do, "args": {"app": "Game", "steps": "press a"}})
        send("activity_result", {"id": "3", "result": "Did 1 step."})
        send("done", {"text": "ok"})

    pos_mock.replies = [reply, resumed, [("done", {"text": "x"})]]
    talk.send("play the game")
    state = _until(lambda: (s := talk.state())["thought"] == "The game is paused." and s)
    assert [(s["state"], s["text"]) for s in state["steps"]] == [("ok", "Looking at the screen"), ("bad", "In Game: click, wait 1.5 s, press Up")]
    assert "no window" in state["steps"][1]["note"]
    go.set()
    asked = _until(lambda: talk.state()["approval"])
    _idle(talk)
    assert talk.answer(asked["id"], "approve")  # the list goes on, and a step isn't listed twice
    state = _idle(talk)
    assert [s["state"] for s in state["steps"]] == ["ok", "bad", "ok"] and state["thought"] == ""
    talk.send("what is next?")
    assert _idle(talk)["steps"] == []


def _until_stopped(pos_mock):
    def reply(send, _body):
        send("session", {"id": "t1"})
        send("activity", {"id": "1", "tool": "mcp__desktop__desktop_click", "args": {"app": "kcalc", "element": "Seven"}})
        assert pos_mock.stopped.wait(5)
        send("done", {"text": "Half", "finish_reason": "stopped"})

    return reply


def test_a_message_while_pos_works_changes_the_task(talk, pos_mock):
    pos_mock.replies = [_until_stopped(pos_mock), [("done", {"text": "Changed."})]]
    talk.send("open the first file")
    _until(lambda: talk.state()["line"] == "Pressing Seven in kcalc")
    assert talk.send("no, the second") and talk.send("and make it big")
    _until(lambda: talk.state()["reply"] == "Changed.")
    assert _idle(talk)["asked"] == "no, the second and make it big"
    assert pos_mock.bodies()[1]["message"] == "no, the second\nand make it big"
    assert pos_mock.bodies()[1]["thread_id"] == "t1"
    assert len(pos_mock.bodies("/chat/stop")) == 1


def test_stop_also_drops_a_change_that_was_waiting(talk, pos_mock):
    pos_mock.replies = [_until_stopped(pos_mock)]
    talk._halt = lambda _line: None  # the change has been typed, but pos has not stopped yet
    talk.send("go")
    _until(lambda: talk.state()["line"] == "Pressing Seven in kcalc")
    assert talk.send("something else")
    del talk._halt
    talk.stop()
    assert _idle(talk)["notice"] == "Stopped." and len(pos_mock.bodies()) == 1


def test_stop_before_the_chat_has_a_name_still_stops(talk, pos_mock):
    go = threading.Event()

    def reply(send, _body):
        assert go.wait(5)
        send("session", {"id": "t1"})
        assert pos_mock.stopped.wait(5)
        send("done", {"text": "", "finish_reason": "stopped"})

    pos_mock.replies = [reply]
    talk.send("go")
    talk.stop()
    go.set()
    assert _idle(talk)["notice"] == "Stopped."


def test_only_mouse_and_keyboard_control_can_be_allowed_for_the_chat():
    talk = Talk(None)
    do = {"tool": "mcp__desktop__desktop_do", "args": {"app": "Game", "steps": "press Up"}}
    assert talk._approval({"items": [do]})["always"] and not talk._approval({"items": [do, PAY]})["always"]
    talk.update(approval=talk._approval({"items": [PAY]}))
    assert not talk.answer(talk.state()["approval"]["id"], "always")
    sent = []
    talk._start = lambda _run, body: sent.append(body)
    talk.update(approval=talk._approval({"items": [do]}))
    assert talk.answer(talk.state()["approval"]["id"], "always")
    assert sent == [{"resume": {"decision": "approve", "always": True}}]


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_an_approval_waits_for_a_click_and_is_answered_once(talk, pos_mock, decision):
    pos_mock.replies = [ASKS, [("done", {"text": "Done."})]]
    talk.send("buy it")
    asked = _until(lambda: talk.state()["approval"])
    _idle(talk)
    assert asked["items"][0]["title"] == "Press Pay now in Shop"
    assert not talk.send("yes")  # words, typed or spoken, never answer it
    assert not talk.answer(asked["id"] + 1, decision)  # another request's button
    assert not talk.answer(asked["id"], "yes")
    assert len(pos_mock.bodies()) == 1
    assert talk.answer(asked["id"], decision)
    assert not talk.answer(asked["id"], decision)
    assert _idle(talk)["reply"] == "Done."
    assert pos_mock.bodies()[1]["resume"] == {"decision": decision}
    assert pos_mock.bodies()[1]["thread_id"] == "t1"
    assert "message" not in pos_mock.bodies()[1]


def test_new_chat_stops_the_old_one_and_ignores_what_it_still_says(talk, pos_mock):
    late = threading.Event()

    def reply(send, _body):
        send("session", {"id": "t1"})
        assert pos_mock.stopped.wait(5)
        assert late.wait(5)
        send("done", {"text": "old", "approval": {**PAY, "items": [PAY]}})

    pos_mock.replies = [reply, [("session", {"id": "t2"}), ("done", {"text": "new"})]]
    talk.send("one")
    _until(lambda: talk._thread)
    talk.new_chat()
    assert talk.send("two")
    assert _idle(talk)["reply"] == "new"
    late.set()
    time.sleep(0.2)
    assert talk.state()["reply"] == "new" and talk.state()["approval"] is None
    assert "thread_id" not in pos_mock.bodies()[1]


def test_errors_reach_the_window(talk, pos_mock):
    pos_mock.replies = [401, [("session", {"id": "t1"})], [("error", {"message": "No such model."})]]
    for expected in ("Missing or wrong API token. Reload pos.", "Lost the connection to pos.", "No such model."):
        talk.send("x")
        assert _idle(talk)["error"] == expected
    with pytest.raises(PosError, match="isn't answering"):
        Pos("http://127.0.0.1:1", "t").call("GET", "/x")


def test_the_last_chat_and_its_approval_come_back(pos_mock, tmp_path):
    store = tmp_path / "bubble.json"
    store.write_text(json.dumps({"thread_id": "t1", "right": 5, "bottom": "bad"}))
    pos_mock.sessions["t1"] = {"turns": [{"role": "user", "text": "q"}, {"role": "assistant", "text": "a"}], "pending_approval": {**PAY, "items": [PAY]}}
    talk = Talk(Pos(pos_mock.url, "t"), store)
    assert (talk.state()["right"], talk.state()["bottom"]) == (5, 72)
    talk.restore()
    assert talk.state()["reply"] == "a" and talk.state()["approval"]
    assert talk.state()["turns"] == [
        {"role": "user", "text": "q", "steps": []},
        {"role": "assistant", "text": "a", "steps": []},
    ]
    assert talk.state()["asked"] == "q"
    del pos_mock.sessions["t1"]
    talk.restore()
    assert talk._thread is None and json.loads(store.read_text())["thread_id"] is None


def test_multi_turn_history_is_preserved_and_cleared_on_new_chat(talk, pos_mock):
    pos_mock.replies = [
        [("session", {"id": "t1"}), ("activity", {"id": "1", "tool": "execute", "args": {"command": "ls"}}),
         ("activity_result", {"id": "1", "result": "ok"}), ("done", {"text": "**First** reply"})],
        [("done", {"text": "Second reply"})],
    ]
    assert talk.state()["model"] == "m1"
    assert talk.state()["permission_mode"] == "auto"
    assert talk.state()["live_voice"] is False
    assert talk.state()["pos_url"] == pos_mock.url

    assert talk.send("hello")
    s1 = _idle(talk)
    assert len(s1["turns"]) == 2
    assert s1["turns"][0] == {"role": "user", "text": "hello", "steps": []}
    assert s1["turns"][1]["role"] == "assistant"
    assert s1["turns"][1]["text"] == "First reply"
    assert len(s1["turns"][1]["steps"]) == 1 and s1["turns"][1]["steps"][0]["state"] == "ok"
    assert s1["session_title"] == "hello"

    assert talk.send("follow up")
    s2 = _idle(talk)
    assert [(t["role"], t["text"]) for t in s2["turns"]] == [
        ("user", "hello"),
        ("assistant", "First reply"),
        ("user", "follow up"),
        ("assistant", "Second reply"),
    ]
    assert s2["reply"] == "Second reply"

    talk.new_chat()
    s3 = talk.state()
    assert s3["turns"] == [] and s3["session_title"] == "" and s3["reply"] == "" and s3["thread_id"] == ""


def test_list_sessions_and_switch_session(talk, pos_mock, tmp_path):
    pos_mock.sessions_list = [{"id": "c", "title": "Not a desktop chat", "desktop": False}]
    pos_mock.sessions_list += [{"id": f"s{i}", "title": f"Chat {i}", "desktop": True} for i in range(20)]
    pos_mock.sessions["s2"] = {
        "title": "Chat 2",
        "turns": [
            {"role": "user", "text": "old q"},
            {"role": "assistant", "text": "**old a**"},
            {"role": "user", "text": "next q"},
            {"role": "assistant", "text": "next a"},
        ],
    }
    listed = talk.list_sessions()
    assert len(listed) == 15
    assert talk.state()["sessions"][0] == {"id": "s0", "title": "Chat 0"}

    talk.switch_session("s2")
    state = talk.state()
    assert talk._thread == "s2"
    assert state["thread_id"] == "s2"
    assert state["session_title"] == "Chat 2"
    assert state["asked"] == "next q"
    assert state["reply"] == "next a"
    assert [(t["role"], t["text"]) for t in state["turns"]] == [
        ("user", "old q"),
        ("assistant", "old a"),
        ("user", "next q"),
        ("assistant", "next a"),
    ]
    assert json.loads((tmp_path / "bubble.json").read_text())["thread_id"] == "s2"


def test_a_task_given_on_the_page_is_shown_as_it_is_done(talk, pos_mock):
    going = threading.Event()

    def reply(send, _body):
        send("session", {"id": "t9"})
        send("activity", {"id": "c1", "tool": "mcp__desktop__desktop_open", "args": {"app": "Shop"}})
        going.wait(5)
        send("done", {"text": "Opened.", "finish_reason": "stop"})

    # Its old request was just answered on the page: not shown again.
    pos_mock.sessions["t9"] = {"turns": [{"role": "user", "text": "open the shop"}], "pending_approval": {**PAY, "items": [PAY]}}
    pos_mock.replies = [reply]
    talk.follow("t9")
    state = _until(lambda: (s := talk.state())["steps"] and s)
    assert state["busy"] and state["asked"] == "open the shop" and not state["approval"]
    talk.follow("t9")  # told again: nothing starts over
    going.set()
    state = _idle(talk)
    assert [(t["role"], t["text"]) for t in state["turns"]] == [("user", "open the shop"), ("assistant", "Opened.")]
    assert pos_mock.followed == ["t9"] and not pos_mock.bodies()


def test_a_task_that_was_over_at_once_is_read_from_the_chat(talk, pos_mock):
    pos_mock.sessions["t9"] = {"turns": [{"role": "user", "text": "q"}, {"role": "assistant", "text": "a"}]}
    pos_mock.replies = [409]
    talk.follow("t9")
    state = _until(lambda: (s := talk.state())["reply"] and not s["busy"] and s)
    assert state["reply"] == "a" and not state["error"]


# -- the window ---------------------------------------------------------------------


def test_every_window_is_called_pos():
    """The desktop connector leaves windows titled exactly "POS" alone, so the
    agent can't press its own Approve button."""
    from pos.desktop.atspi import Node
    from pos.desktop.engine import Desktop

    assert views.TITLE == "POS"
    roots = [p for p in HERE.glob("*.qml") if re.search(r"^Window \{", p.read_text(), re.MULTILINE)]
    assert {p.name for p in roots} == {"BubbleLayer.qml", "BubbleWindow.qml"}
    for path in roots:
        assert re.findall(r"^\s*title:\s*(.*)$", path.read_text(), re.MULTILINE) == ['"POS"'], path.name
    for path in HERE.glob("*.qml"):  # no second window, and nothing that renames the first
        text = path.read_text()
        assert not re.search(r"\b(Popup|Dialog|ApplicationWindow)\s*\{|\.title\s*=", text), path.name
        assert len(re.findall(r"\bWindow \{", text)) == (path in roots), path.name
    gtk = (HERE / "view_gtk.py").read_text()
    assert 'TITLE = "POS"' in gtk and gtk.count("title=TITLE") == gtk.count("ApplicationWindow(") == 1 and "set_title" not in gtk
    assert Desktop._is_pos(Desktop.__new__(Desktop), Node(bus="b", path="/p", role="frame", name=views.TITLE))
    assert f'scope: "{views.APP_ID}"' in (HERE / "BubbleLayer.qml").read_text()


def test_views_fit_the_desktop():
    def names(env, **kw):
        return [v.name for v in views.candidates(env, **{"qml": "/usr/bin/qml6", "layer_shell": True, "gtk": lambda: True, **kw})]

    kde = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "KDE"}
    assert names(kde)[0] == "layer"
    assert names({**kde, "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"})[0] == "x11"
    assert names(kde, layer_shell=False)[0] == "x11"
    assert names({"DISPLAY": ":0"}) == ["x11", "gtk"]
    assert names(kde, qml="") == ["gtk"]
    assert names({}) == []


def test_the_window_gets_no_secrets():
    env = {"HOME": "/h", "WAYLAND_DISPLAY": "w", "XDG_RUNTIME_DIR": "/r", "LC_ALL": "C", "OPENAI_API_KEY": "k", "POS_MODEL": "m"}
    assert set(views.window_env(env)) == {"HOME", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "LC_ALL"}


def test_the_state_server_needs_its_key():
    done = []
    server = views.ViewServer(lambda after, wait: {"v": after + 1}, done.append)
    try:
        def ask(key, data=None):
            req = urllib.request.Request(f"{server.url}/?after=3", data=data, headers={views.KEY_HEADER: key})
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r)

        for data in (None, b'{"do": "answer", "id": 1, "decision": "approve"}'):
            with pytest.raises(urllib.error.HTTPError) as refused:
                ask("wrong", data)
            assert refused.value.code == 403
        assert not done and not server.seen.is_set()
        assert ask(server.key) == {"v": 4}
        ask(server.key, b'{"do": "stop"}')
        assert done == [{"do": "stop"}]
    finally:
        server.close()


@pytest.mark.skipif(sys.platform == "win32", reason="the bubble's window is Linux only")
def test_the_next_view_is_tried_when_one_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    server = views.ViewServer(lambda after, wait: {"v": 1}, lambda body: None)
    good = tmp_path / "good.py"
    good.write_text(
        "import json,sys,time,urllib.request as u\nk=json.load(open(sys.argv[-1]))\n"
        "u.urlopen(u.Request(k['url'],headers={'X-Bubble-Key':k['key']}))\ntime.sleep(30)\n")
    bad = views.View("bad", (sys.executable, "-c", "import sys; sys.exit('no such module')"))
    window = views.Window(server, [bad, views.View("good", (sys.executable, str(good)))])
    try:
        assert window.open() is None and window.view.name == "good"
        key = next(tmp_path.glob("pos-bubble-*/key.json"))
        assert key.stat().st_mode & 0o077 == 0
        assert server.key not in " ".join(window.process.args)
    finally:
        window.close()
    assert window.process.poll() is not None and not list(tmp_path.glob("pos-bubble-*"))
    failed = views.Window(server, [bad])
    assert "no such module" in failed.open()
    failed.close()
    server.close()


def test_window_actions(talk, pos_mock, tmp_path, monkeypatch):
    quit_ = threading.Event()
    started = []
    stopped = []
    mic = Mic(talk.pos.url, talk.pos.headers, talk.update, talk.send, command=("true",), on_stop=talk.stop)
    monkeypatch.setattr(mic, "start", lambda continuous=False: started.append(continuous))
    monkeypatch.setattr(mic, "stop", lambda: stopped.append(True))
    opened = []
    monkeypatch.setattr(helper.subprocess, "Popen", lambda cmd, **kw: opened.append(cmd))
    rect = tmp_path / "rect.json"
    act = helper.actions(talk, mic, quit_, rect)
    act({"do": "move", "right": 10, "bottom": 20})
    act({"do": "move", "right": "x", "bottom": 20})
    assert (talk.state()["right"], talk.state()["bottom"]) == (10, 20)
    act({"do": "where", "x": 1.4, "y": 2, "width": 3, "height": 4, "screen": "eDP-1"})
    act({"do": "where", "x": None})
    assert {k: json.loads(rect.read_text())[k] for k in ("x", "y", "width", "height")} == {"x": 1, "y": 2, "width": 3, "height": 4}
    act({"do": "live", "on": True})
    assert talk.state()["live_voice"] is True and started == [True]
    act({"do": "live", "on": False})
    assert talk.state()["live_voice"] is False and len(stopped) == 1
    pos_mock.sessions_list = [{"id": "s9", "title": "Nine", "desktop": True}]
    pos_mock.sessions["s9"] = {"title": "Nine", "turns": [{"role": "user", "text": "hi"}, {"role": "assistant", "text": "hey"}]}
    act({"do": "sessions"})
    _until(lambda: talk.state()["sessions"] == [{"id": "s9", "title": "Nine"}])
    act({"do": "switch", "id": "s9"})
    _until(lambda: talk.state()["reply"] == "hey")
    act({"do": "open_pos"})
    assert opened == [["xdg-open", f"{pos_mock.url}/?session=s9"]]
    act({"do": "unknown"})
    assert not quit_.is_set()
    act({"do": "quit"})
    assert quit_.is_set()


# -- the microphone --------------------------------------------------------------------


class FakeSocket:
    def __init__(self, said):
        self.said, self.sent = list(said), []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def send(self, data):
        self.sent.append(data)

    def recv(self, timeout=None):
        time.sleep(0.02)
        if not self.said:
            raise TimeoutError
        return json.dumps(self.said.pop(0))


@pytest.mark.parametrize(("said", "heard", "error"), [
    ([{"type": "ready"}, {"type": "partial", "text": "open"}, {"type": "turn", "text": "open kcalc"}], ["open kcalc"], ""),
    ([{"type": "ready"}, {"type": "command", "name": "stop"}], [], ""),
    ([{"type": "error", "message": "Install the listening models."}], [], "Install the listening models."),
])
def test_one_spoken_message(monkeypatch, said, heard, error):
    import websockets.sync.client as client

    monkeypatch.setattr(client, "connect", lambda *a, **kw: FakeSocket(said))
    state, got = {}, []
    mic = Mic("http://127.0.0.1:9", {"Cookie": "c", "Origin": "o"}, lambda **kw: state.update(kw), got.append,
              command=(sys.executable, "-c", "import sys,time; sys.stdout.buffer.write(bytes(1280)); sys.stdout.flush(); time.sleep(20)"))
    mic.start()
    _until(lambda: state.get("voice") == "off")
    time.sleep(0.05)
    assert got == heard and state.get("error", "") == error


@pytest.mark.parametrize("said", [
    [{"type": "ready"}, {"type": "command", "name": "stop"}],
    [{"type": "ready"}, {"type": "turn", "text": "stop now"}],
])
def test_mic_invokes_on_stop_callback(monkeypatch, said):
    import websockets.sync.client as client

    monkeypatch.setattr(client, "connect", lambda *a, **kw: FakeSocket(said))
    state, got, stops = {}, [], []
    mic = Mic(
        "http://127.0.0.1:9",
        {"Cookie": "c", "Origin": "o"},
        lambda **kw: state.update(kw),
        got.append,
        command=(sys.executable, "-c", "import sys,time; sys.stdout.buffer.write(bytes(1280)); sys.stdout.flush(); time.sleep(20)"),
        on_stop=lambda: stops.append(True),
    )
    mic.start()
    _until(lambda: state.get("voice") == "off")
    _until(lambda: len(stops) == 1)
    assert got == [] and stops == [True]


def test_mic_continuous_live_mode_stays_open_across_turns(monkeypatch):
    import websockets.sync.client as client

    said = [
        {"type": "ready"},
        {"type": "turn", "text": "first command"},
        {"type": "command", "name": "stop"},
        {"type": "turn", "text": "second command"},
    ]
    monkeypatch.setattr(client, "connect", lambda *a, **kw: FakeSocket(said))
    state, got, stops = {}, [], []
    mic = Mic(
        "http://127.0.0.1:9",
        {"Cookie": "c", "Origin": "o"},
        lambda **kw: state.update(kw),
        got.append,
        command=(sys.executable, "-c", "import sys,time; sys.stdout.buffer.write(bytes(1280)); sys.stdout.flush(); time.sleep(20)"),
        on_stop=lambda: stops.append(True),
    )
    mic.start(continuous=True)
    _until(lambda: len(got) == 2 and len(stops) == 1)
    assert mic.live is True
    assert state.get("voice") == "listening"
    assert got == ["first command", "second command"]
    assert stops == [True]
    mic.stop()
    _until(lambda: state.get("voice") == "off")
    assert mic.live is False


# -- pos's side ----------------------------------------------------------------------------


STUB = """
import json, sys
print("ready", flush=True)
out = open(sys.argv[1], "a")
for line in sys.stdin:
    out.write(line); out.flush()
out.write("closed\\n")
"""


@pytest.fixture
def stub(tmp_path, monkeypatch):
    """A helper that only writes down what pos tells it."""
    log = tmp_path / "told.txt"
    bubble = process.Bubble((sys.executable, "-c", STUB, str(log)))
    monkeypatch.setattr(process, "bubble", bubble)
    monkeypatch.setattr(process, "unavailable", lambda: None)
    yield log
    bubble.stop()


@pytest.fixture
def client():
    from pos.app import app

    return TestClient(app)


def test_the_route_needs_the_token(stub):
    from pos.app import app

    stranger = TestClient(app)
    stranger.cookies.clear()
    assert stranger.post("/bubble/start", json={}).status_code == 401
    assert not process.bubble.running


def test_start_twice_then_stop(client, stub, monkeypatch):
    monkeypatch.setitem(http_headers._state, "claimed", False)
    assert client.get("/bubble").json() == {"running": False, "closed": False, "unavailable": None}
    r = client.post("/bubble/start", json={"model": "m1", "permission_mode": "full"})
    assert r.json() == {"running": True, "desktop_control": False}
    assert http_headers._state["claimed"]  # a page load no longer gets the token for free
    pid = process.bubble._process.pid
    client.post("/bubble/start", json={"model": "m2", "permission_mode": "manual", "thread_id": "t1", "working": True})
    assert process.bubble._process.pid == pid
    assert client.get("/bubble").json()["running"]
    assert client.post("/bubble/stop").json() == {"stopped": True}
    assert client.get("/bubble").json()["closed"]  # by the user: the page leaves it so
    first, again, end = stub.read_text().splitlines()
    first, again = json.loads(first), json.loads(again)
    assert first["token"] == http_headers.api_token()
    assert first["permission_mode"] == "auto"  # Full never carries over
    assert "Desktop control is off" in first["notice"]
    assert (again["model"], again["permission_mode"]) == ("m2", "default") and "token" not in again
    assert (again["thread_id"], again["working"]) == ("t1", True)
    assert end == "closed"
    assert client.post("/bubble/stop").json() == {"stopped": False}


def test_hidden_by_the_page_it_opens_again_next_time(client, stub):
    client.post("/bubble/start", json={})
    assert client.post("/bubble/hide").json() == {"stopped": True}
    assert client.get("/bubble").json() == {"running": False, "closed": False, "unavailable": None}
    assert stub.read_text().endswith("closed\n")
    assert client.post("/bubble/hide").json() == {"stopped": False}
    assert not client.get("/bubble").json()["closed"]


def test_hiding_keeps_the_users_own_close(client, stub):
    client.post("/bubble/start", json={})
    client.post("/bubble/stop")
    client.post("/bubble/hide")
    assert client.get("/bubble").json()["closed"]
    # Closed with its × (the window's program ended by itself), then hidden by the page.
    client.post("/bubble/start", json={})
    process.bubble._process.stdin.close()
    process.bubble._process.wait(5)
    assert client.get("/bubble").json()["closed"]
    client.post("/bubble/hide")
    assert client.get("/bubble").json()["closed"]
    # Something new to show opens it again.
    client.post("/bubble/start", json={})
    assert client.get("/bubble").json() == {"running": True, "closed": False, "unavailable": None}


def test_the_token_is_not_on_the_command_line(client, stub):
    client.post("/bubble/start", json={})
    assert http_headers.api_token() not in " ".join(process.bubble._process.args)


def test_the_last_chats_model_is_used(client, stub):
    mcp.save_settings({"desktop_control": True})
    with db.connect() as conn:
        conn.execute("INSERT INTO turns (thread_id, role, text, model) VALUES ('t', 'assistant', 'x', 'openai:a')")
        conn.execute("INSERT INTO turns (thread_id, role, text, model) VALUES ('t', 'assistant', 'x', 'openai:b')")
    assert client.post("/bubble/start", json={}).json()["desktop_control"]
    client.post("/bubble/stop")
    told = json.loads(stub.read_text().splitlines()[0])
    assert (told["model"], told["permission_mode"], told["notice"]) == ("openai:b", "auto", "")


def test_it_closes_with_pos(stub):
    from pos import routes_bubble

    process.bubble.start({"token": "t"})
    child = process.bubble._process
    routes_bubble.shutdown()
    assert child.poll() is not None and stub.read_text().endswith("closed\n")


def test_why_it_did_not_open_is_said(client, monkeypatch):
    monkeypatch.setattr(process, "unavailable", lambda: None)
    monkeypatch.setattr(process, "bubble", process.Bubble((sys.executable, "-c", "print('error: no window program')")))
    r = client.post("/bubble/start", json={})
    assert r.status_code == 409 and "no window program" in r.json()["detail"]
    monkeypatch.setattr(process, "unavailable", lambda: "not possible in Docker")
    assert "Docker" in client.post("/bubble/start", json={}).json()["detail"]


def test_no_bubble_without_a_desktop(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert process.unavailable()
    monkeypatch.setattr(sys, "platform", "win32")
    assert "Linux" in process.unavailable()


def test_the_command(monkeypatch, capsys):
    from pos import cli

    monkeypatch.setattr(sys, "argv", ["pos", "bubble", "--port", "1"])
    with pytest.raises(SystemExit, match="isn't running on port 1"):
        cli.main()


@pytest.mark.parametrize(("requested", "expected"), [
    ("default", "default"),
    ("manual", "default"),
    ("acceptEdits", "acceptEdits"),
    ("plan", "plan"),
    ("dontAsk", "dontAsk"),
    ("auto", "auto"),
    ("bypassPermissions", "auto"),
    ("full", "auto"),
])
def test_bubble_preserves_careful_modes_and_drops_bypass(client, stub, requested, expected):
    r = client.post("/bubble/start", json={"model": "m1", "permission_mode": requested})
    assert r.status_code == 200
    client.post("/bubble/stop")
    told = json.loads(stub.read_text().splitlines()[0])
    assert told["permission_mode"] == expected


# -- commands that need no model --------------------------------------------------


def _quiet(call):
    talk = Talk(SimpleNamespace(call=call))
    talk._start = lambda _run, body: (asked.append(body), talk.update(busy=False))
    asked = talk.asked = []
    return talk


def test_a_plain_command_never_reaches_the_model():
    did = []
    talk = _quiet(lambda *args: (did.append(args), {"said": "Done."})[1])
    talk.send("scroll down")
    assert _idle(talk)["notice"] == "Done."
    talk.send("again")
    _until(lambda: len(did) == 2)
    assert did == [("POST", "/bubble/quick", {"text": "scroll down"})] * 2 and not talk.asked


def test_anything_else_does():
    talk = _quiet(lambda *_a: pytest.fail("not a quick command"))
    talk.send("again")  # of nothing
    _idle(talk)
    talk.send("open the settings and turn on dark mode")
    assert [b["message"] for b in talk.asked] == ["again", "open the settings and turn on dark mode"]


def test_a_failed_command_is_shown_and_not_passed_on():
    talk = _quiet(lambda *_a: {"said": "Error: No window is in front."})
    talk.send("scroll down")
    assert _idle(talk)["error"] == "No window is in front." and not talk.asked


def test_the_quick_route_takes_only_quick_commands(client, monkeypatch):
    monkeypatch.setattr(mcp.registry, "call_internal", lambda *args: f"{args}")
    assert client.post("/bubble/quick", json={"text": "write a poem"}).status_code == 422
    mcp.save_settings({"desktop_control": False})
    assert client.post("/bubble/quick", json={"text": "scroll down"}).status_code == 409
    mcp.save_settings({"desktop_control": True})
    assert "desktop_quick" in client.post("/bubble/quick", json={"text": "scroll down"}).json()["said"]


def test_a_routine_of_plain_commands_needs_no_model(tmp_path, monkeypatch):
    monkeypatch.setattr("pos.desktop.bubble.talk.time.sleep", lambda _s: None)
    did = []
    talk = Talk(SimpleNamespace(call=lambda _m, _p, body: (did.append(body["text"]), {"said": "Done."})[1]), tmp_path / "bubble.json")
    asked = []
    talk._start = lambda _run, body: (asked.append(body["message"]), talk.update(busy=False))
    talk.send("save routine reading: new tab; zoom in")
    assert "Saved" in _idle(talk)["notice"]
    talk.send("run reading")
    _idle(talk)
    assert did == ["new tab", "zoom in"] and not asked
    talk.send("save routine news: new tab; find the weather")
    talk.send("run news")
    assert asked == ["Do these in order:\n1. new tab\n2. find the weather"]


def test_a_number_is_for_the_model_unless_numbers_show():
    did = []
    talk = _quiet(lambda *args: (did.append(args[2]["text"]), {"said": "Done."})[1])
    talk.send("press 5")
    assert [b["message"] for b in talk.asked] == ["press 5"]
    talk.send("show numbers")
    _idle(talk)
    talk.send("press 5")
    _idle(talk)
    assert did == ["show numbers", "press 5"] and len(talk.asked) == 1
