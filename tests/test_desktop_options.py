"""What the user chose for desktop control, and that no model gets around it."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image
from test_desktop_hands import GAME, make

from pos import mcp
from pos.desktop import guard, quick
from pos.desktop.atspi import App, DesktopError, Node
from pos.desktop.bubble import shortcut, speaker
from pos.desktop.bubble.talk import Talk
from pos.desktop.engine import Desktop
from pos.desktop.hands import parse
from pos.desktop.kwin import Window
from pos.desktop.options import Options, Reader, merge, tidy
from pos.servers import desktop as connector

CHAT = Window("WhatsApp - Chromium", "chromium", 7)


@pytest.fixture(autouse=True)
def nothing_private():
    yield
    guard.set_private(())


# -- the settings ---------------------------------------------------------------------


@pytest.mark.parametrize("raw", [None, [], "x", {"area": "moon", "mouse": 3, "guide_only": "yes", "private_apps": "all", "only_app": 4}])
def test_nonsense_is_the_default(raw):
    assert tidy(raw) == Options()


def test_changes_merge_and_unknown_ones_are_dropped():
    saved = merge({"mouse": "slow"}, {"private_apps": [" Whats  App ", "", "x"], "root": True})
    assert saved["mouse"] == "slow" and saved["private_apps"] == ["Whats App"] and "root" not in saved


def test_a_change_counts_at_once_and_a_broken_file_loosens_nothing(tmp_path):
    file = tmp_path / "settings.json"
    read = Reader(file)
    assert read() == Options()
    file.write_text(json.dumps({"desktop": {"guide_only": True}}))
    assert read().guide_only
    file.write_text("{half")
    os.utime(file, (1, 1))
    assert read().guide_only


def test_pos_saves_them(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp.db, "DB_DIR", tmp_path)
    mcp.save_settings({"desktop": {"mouse": "slow"}})
    mcp.save_settings({"desktop": {"only_app": "Kate"}})
    assert Reader(tmp_path / "settings.json")() == Options(mouse="slow", only_app="Kate")


def test_dexter_url_option_validation():
    assert tidy({"dexter_url": "  ws://127.0.0.1:8765/ws  "}).dexter_url == "ws://127.0.0.1:8765/ws"
    assert tidy({"dexter_url": "wss://gpu.local/ws"}).dexter_url == "wss://gpu.local/ws"
    for bad in ("", 123, "http://127.0.0.1:8765/ws", "ws://user:pass@127.0.0.1/ws", "ws://127.0.0.1/bad", "ws://a" + "b" * 200 + "/ws"):
        assert tidy({"dexter_url": bad}).dexter_url == ""


# -- guide only --------------------------------------------------------------------------


def _call(options, tool, **args):
    """One call to the connector, with a desktop that notes what is done to it."""
    did = []
    session = connector.Session(None, set(), locked=lambda: False, options=lambda: options)
    fake = SimpleNamespace(bus=SimpleNamespace(check=None), click=lambda *a: did.append(a) or "Pressed", type=lambda *a: did.append(a) or "Typed",
                           windows=lambda: "windows", options=None)
    session._open = lambda: fake
    session.hands = lambda: SimpleNamespace(do=lambda *a: did.append(a) or (None, "did"), quick=lambda *a: did.append(a) or "Done.", film=None)
    server = connector.desktop_server(session)
    content = asyncio.run(server.call_tool(tool, args))
    return str(content), did


@pytest.mark.parametrize(("tool", "args"), [
    ("desktop_click", {"app": "a", "element": "b", "ref": "e1"}), ("desktop_type", {"app": "a", "element": "b", "ref": "e1", "text": "c"}),
    ("desktop_do", {"app": "a", "steps": "press a"}), ("desktop_open", {"app": "Kate"}), ("desktop_quick", {"action": "scroll down"})])
def test_guide_only_does_nothing_itself(tool, args, monkeypatch):
    monkeypatch.setattr(connector, "_launch", lambda _c: pytest.fail("opened"))
    said, did = _call(Options(guide_only=True), tool, **args)
    assert "uide only" in said and did == []


def test_guide_only_still_looks():
    assert "windows" in _call(Options(guide_only=True), "desktop_windows")[0]
    assert _call(Options(), "desktop_do", app="a", steps="press a")[1]


# -- what stays private --------------------------------------------------------------------


def _white(h):
    return Image.new("RGB", (100, 100), "white")


def _stack():
    return [("Notes", "kate", (0, 0, 1000, 1000), True), ("WhatsApp - Chromium", "chromium", (0, 0, 500, 1000), True),
            ("2048", "chromium", (0, 0, 200, 1000), True)]


def test_a_private_window_is_black_where_it_shows():
    h, _, _ = make()
    guard.set_private(("whatsapp",))
    picture = _white(h)
    assert h._hide(picture, _stack())
    assert [picture.getpixel((x, 50)) for x in (10, 30, 80)] == [(255,) * 3, (0,) * 3, (255,) * 3]


def test_a_private_window_gets_no_steps():
    h, screen, _ = make(CHAT)
    guard.set_private(("whatsapp",))
    assert "off limits" in h.do("chromium", "press a")[1] and screen.did == []


def _bus(*apps):
    windows = {a.pid: [Node("b", f"/{a.pid}", "frame", title, frozenset({"active", "showing"}))] for a, title in apps}
    return SimpleNamespace(apps=lambda: [a for a, _ in apps], windows=lambda a: windows[a.pid], fill=lambda *_a: True, check=lambda: None)


def test_private_apps_and_titles_are_not_read():
    d = Desktop(_bus((App("a", "Chromium", 1), "WhatsApp"), (App("b", "Kate", 2), "Notes"), (App("c", "Thunderbird", 3), "Inbox")))
    guard.set_private(("whatsapp", "Thunderbird"))
    assert "Notes" in d.windows() and "WhatsApp" not in d.windows() and "Inbox" not in d.windows()
    assert "WhatsApp" not in d.snapshot("Chromium")
    with pytest.raises(DesktopError, match="off limits"):
        d.snapshot("Thunderbird")


def test_without_a_window_list_a_private_app_means_no_picture():
    h, _, _ = make()
    h._kwin = None
    h.desktop.bus = _bus((App("a", "Chromium", 1), "WhatsApp"))
    h._can_hide()
    guard.set_private(("whatsapp",))
    with pytest.raises(DesktopError, match="private"):
        h.look()


# -- sharing less ----------------------------------------------------------------------------


def test_only_one_app_is_seen_and_used():
    h, screen, kwin = make(GAME)
    h.options = Options(only_app="kate")
    picture = _white(h)
    h._hide(picture, _stack())
    assert [picture.getpixel((x, 50)) for x in (10, 30, 80)] == [(0,) * 3, (0,) * 3, (255,) * 3]
    assert "shares only kate" in h.do("chromium", "press a")[1] and screen.did == []
    d = Desktop(_bus((App("a", "Chromium", 1), "Web"), (App("b", "Kate", 2), "Notes")))
    d.options = h.options
    assert "Web" not in d.windows() and "Notes" in d.windows()
    with pytest.raises(DesktopError, match="only kate"):
        d.snapshot("Chromium")


def test_only_one_app_can_be_opened(monkeypatch):
    monkeypatch.setattr(connector, "find_app", lambda _a: ("firefox", "Firefox"))
    with pytest.raises(DesktopError, match="only Kate"):
        connector._opening("Firefox", "", set(), "Kate")
    assert connector._opening("Firefox", "", set(), "firefox")[1] == "Firefox"


def test_half_the_screen_is_seen_and_clicked():
    h, screen, _ = make()
    h.options = Options(area="right")
    picture = _white(h)
    h._hide(picture, [])
    assert picture.getpixel((20, 50)) == (0, 0, 0) and picture.getpixel((80, 50)) == (255, 255, 255)
    for steps in ("click 200 500", "drag 800 500 200 500", "scroll down 1 200 500"):
        assert "right half" in h.do("chromium", steps)[1]
        assert not [d for d in screen.did if d[0] in ("button", "scroll")]
    assert "Error" not in h.do("chromium", "click 800 500")[1]


# -- the mouse ----------------------------------------------------------------------------------


def test_the_mouse_can_be_followed():
    h, screen, kwin = make()
    kwin.cursor = (0, 0)
    h.do("chromium", "click 500 500")
    assert len([d for d in screen.did if d[0] == "move"]) == 1
    h.options, screen.did, h._cursor, kwin.cursor = Options(mouse="visible"), [], (0.0, 0.0), None
    h._one(screen, "chromium", parse("click 500 500")[0])
    path = [d[1:] for d in screen.did if d[0] == "move"]
    assert len(path) > 10 and path == sorted(path) and path[-1] == (0.5, 0.5)
    h._watching, screen.did = True, []
    h._one(screen, "chromium", parse("click 100 100")[0])
    assert len([d for d in screen.did if d[0] == "move"]) == 1


# -- more instant commands ------------------------------------------------------------------------


@pytest.mark.parametrize(("said", "action"), [
    ("volume up", "volume up"), ("turn it down", "volume down"), ("mute", "mute"), ("pause the music", "play"), ("next song", "next song"),
    ("switch window", "switch window"), ("copy that", "copy"), ("select all", "select all"), ("save", "save"), ("redo", "redo"),
    ("reopen closed tab", "reopen tab"), ("bookmark this page", "bookmark")])
def test_new_commands(said, action):
    assert quick.match(said)["action"] == action
    parse(quick.steps(action, 2))


@pytest.mark.parametrize("said", ["save the date with Ana", "play chess with me", "copy the table into Kate", "next", "stop the timer app"])
def test_what_is_more_than_a_command_goes_to_the_model(said):
    assert quick.match(said) is None and not quick.is_stop(said) and not quick.is_help(said)


def test_the_volume_needs_no_window():
    h, screen, _ = make(None)
    assert h.quick(quick.steps("volume up", 0), True) == "Done."
    assert [d[2] for d in screen.did] == [True, False] * 3


# -- the bubble: stop, help, reading out ----------------------------------------------------------


def _talk(settings=None):
    said, calls = [], []

    def call(*args):
        calls.append(args)
        return {"desktop": settings or {}} if args[1] == "/settings" else {}

    return Talk(SimpleNamespace(call=call), say=said.append, hush=lambda: said.append("(quiet)")), said, calls


def test_stop_and_help_are_not_messages():
    talk, _, calls = _talk()
    talk.send("help")
    assert "scroll down" in talk.state()["notice"]
    talk.send("stop")
    assert not talk.state()["busy"] and not any("chat/stream" in str(c) for c in calls)


def test_a_reply_is_read_out_only_when_asked_for():
    for on, expected in ((True, ["All done."]), (False, [])):
        talk, said, _ = _talk({"speak": on})
        talk._done({"text": "All done."})
        time.sleep(0.1)
        assert said == expected
    talk, said, _ = _talk({"speak": True})
    talk._done({"text": "Half", "finish_reason": "stopped"})
    time.sleep(0.1)
    assert said == []


def test_a_new_message_ends_the_reading():
    talk, said, _ = _talk()
    talk.send("help")
    assert said == ["(quiet)"]


def test_a_long_reply_is_read_to_the_end_of_a_sentence():
    short = speaker.shorten("One sentence here. " * 100)
    assert len(short) <= speaker.MAX_SPOKEN and short.endswith("here.")


@pytest.mark.skipif(sys.platform != "linux", reason="the bubble's speaker is Linux only")
def test_the_speaker_plays_what_pos_sends(tmp_path):
    from websockets.sync.server import serve

    def answer(ws):
        while json.loads(ws.recv())["type"] != "end":
            pass
        ws.send(json.dumps({"type": "meta", "sample_rate": 24000}))
        ws.send(b"\x01\x02" * 50)
        ws.send(json.dumps({"type": "done"}))

    out = tmp_path / "out"
    with serve(answer, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.socket.getsockname()[1]}"
        failed = []
        s = speaker.Speaker(url, {"Cookie": "a=b", "Origin": url}, failed.append, ("sh", "-c", f"cat > {out}; echo {{rate}} >> {out}"))
        s.say("Hello")
        for _ in range(60):
            if out.exists() and out.read_bytes().endswith(b"24000\n"):
                break
            time.sleep(0.05)
        server.shutdown()
    assert out.read_bytes() == b"\x01\x02" * 50 + b"24000\n" and failed == []


def test_the_shortcut_stops_everything():
    talk, _, calls = _talk()
    talk.stop_all()
    assert ("POST", "/chat/stop-all", {}) in calls


@pytest.mark.skipif(sys.platform != "linux", reason="D-Bus is Linux only")
def test_no_shortcut_service_is_no_problem(monkeypatch):
    import jeepney.io.blocking

    monkeypatch.setattr(jeepney.io.blocking, "open_dbus_connection", lambda *_a: (_ for _ in ()).throw(OSError("no bus")))
    assert shortcut.StopShortcut(lambda: None).open() is False



@pytest.mark.skipif(sys.platform != "linux", reason="D-Bus is Linux only")
@pytest.mark.parametrize(("taken", "keys"), [(0, "Meta+Shift+Backspace"), (1, "Meta+Backspace"), (2, "")])
def test_the_shortcut_is_one_nothing_else_has(monkeypatch, taken, keys):
    import atexit
    import jeepney.io.blocking

    used, asked, registered, unregistered = [k for _, k in shortcut.CHOICES[:taken]], [], [], []

    def call(self, method, signature, body):
        asked.append(method)
        return ([("theirs",)] if body[0] in used else [],) if method == "getGlobalShortcutsByKey" else ([],)

    bus = SimpleNamespace(close=lambda: None, send_and_get_reply=lambda *_a, **_k: None, receive=lambda timeout: time.sleep(9))
    monkeypatch.setattr(jeepney.io.blocking, "open_dbus_connection", lambda *_a: bus)
    monkeypatch.setattr(shortcut.StopShortcut, "_call", call)
    monkeypatch.setattr(atexit, "register", registered.append)
    monkeypatch.setattr(atexit, "unregister", unregistered.append)
    s = shortcut.StopShortcut(lambda: None)
    assert s.open() is bool(keys) and s.keys == keys
    assert ("setShortcutKeys" in asked) is bool(keys)
    assert (s.close in registered) is bool(keys)
    s.close()
    assert s.close in unregistered


def test_desktop_open_returns_early_when_new_window_appears(monkeypatch):
    sleeps: list[float] = []
    clock = [0.0]

    def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        clock[0] += dt

    monkeypatch.setattr(connector.time, "sleep", fake_sleep)
    monkeypatch.setattr(connector.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(connector, "find_app", lambda _a: ("kate", "Kate"))
    monkeypatch.setattr(connector, "_launch", lambda _cmd: None)

    window_calls = [0]

    def fake_windows() -> str:
        window_calls[0] += 1
        # Initial snapshot before launch + 1st poll still unchanged, 2nd poll sees Kate.
        return 'Open windows\nKate: "Untitled"' if window_calls[0] >= 3 else "Open windows\n"

    session = connector.Session(None, set(), locked=lambda: False, options=Options)
    fake = SimpleNamespace(bus=SimpleNamespace(check=lambda: None), windows=fake_windows, options=None)
    session._open = lambda: fake
    server = connector.desktop_server(session)

    out = str(asyncio.run(server.call_tool("desktop_open", {"app": "Kate"})))
    assert "Opening Kate." in out
    assert len(sleeps) == 2
    assert sum(sleeps) == pytest.approx(0.30)

