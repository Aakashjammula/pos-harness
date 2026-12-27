"""Desktop control by sight: reading steps, and who may receive them."""

from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from PIL import Image

from pos import agent, mcp
from pos.desktop import guard, hands
from pos.desktop.atspi import DesktopError, Stopped
from pos.desktop.hands import Hands, find_app, keysym, parse
from pos.desktop.kwin import Window
from pos.desktop.pictures import without_old
from pos.servers.desktop import _opening

DO, SCREEN, OPEN = (f"mcp__desktop__desktop_{n}" for n in ("do", "screen", "open"))
GAME, POS, VAULT, SHELL = (Window("2048", "chromium", 1), Window("POS — Mozilla Firefox", "firefox", 2),
                           Window("Passwords", "org.keepassxc.KeePassXC", 3), Window("~ : fish", "org.kde.konsole", 4))


class FakeScreen:
    alive, count, size, origin = True, 1, (1000, 1000), (0, 0)

    def __init__(self):
        self.did = []
        self.screen = self

    def latest(self):
        return Image.new("RGB", (20, 20))

    def wait_news(self, _seen, _timeout):
        return False

    def __getattr__(self, name):
        return lambda *args: self.did.append((name, *args))


class FakeKWin:
    def __init__(self, front, under=None):
        self.front, self.under, self.cursor, self.activated = front, under or front, None, []

    def look(self, points, activate=""):
        if activate:
            self.activated.append(activate)
        return self.front, [self.under] * len(points)

    def close(self):
        pass


def make(front=GAME, under=None, name=""):
    screen, kwin = FakeScreen(), FakeKWin(front, under)
    desktop = SimpleNamespace(bus=SimpleNamespace(check=lambda: None), name_at=lambda *_a: name)
    return Hands(desktop, None, screen, kwin, sleep=lambda _s: None), screen, kwin


def test_steps_are_read():
    steps = parse('click 500 320\npress ctrl+c\npress ArrowRight 3\ntype "hi there"\nswipe 1 2 3 4\nscroll down')
    assert [s.verb for s in steps] == ["click", "press", "press", "type", "drag", "scroll"]
    assert steps[1].keys == (0xFFE3, ord("c")) and steps[2].count == 3 and steps[3].text == "hi there"


@pytest.mark.parametrize("bad", ["", "jump", "click 5", "click 2000 5", "press Bogus", "press", "scroll sideways",
                                 "wait soon", "\n".join(["press a"] * 61)])
def test_a_bad_step_means_nothing_runs(bad):
    h, screen, _ = make()
    with pytest.raises(DesktopError):
        h.do("chromium", f"press Left\n{bad}" if bad else bad)
    assert screen.did == []


def test_keys_go_down_and_up_in_order():
    h, screen, _ = make()
    _, said = h.do("chromium", "press ctrl+a")
    assert screen.did == [("key", 0xFFE3, True), ("key", 97, True), ("key", 97, False), ("key", 0xFFE3, False)]
    assert said.startswith("Did 1 step.")


def test_characters_outside_latin_have_a_key_symbol():
    assert (keysym("a"), keysym("é"), keysym("₹")) == (97, 0xE9, 0x010020B9)


@pytest.mark.parametrize(("window", "why"), [(POS, "own window"), (VAULT, "off limits"), (SHELL, "terminal"),
                                             (Window("Mail", "thunderbird"), "not chromium"), (None, "no window")])
def test_a_click_only_reaches_the_app_that_was_named(window, why):
    h, screen, kwin = make()
    kwin.under = window
    _, said = h.do("chromium", "click 500 500")
    assert why in said and "Did 0 of 1" in said and screen.did == []


def test_naming_pos_or_a_vault_does_not_help():
    for window, app in ((POS, "firefox"), (VAULT, "keepassxc")):
        h, screen, _ = make(window)
        assert "Error" in h.do(app, "press Enter")[1] and screen.did == []


def test_a_click_on_something_costly_is_left_to_an_approval():
    h, screen, _ = make(name="Pay now")
    assert "desktop_click" in h.do("chromium", "click 1 1")[1] and screen.did == []


def test_the_bubble_is_never_clicked(tmp_path):
    h, screen, _ = make()
    (tmp_path / "desktop").mkdir()
    h._token_file = tmp_path / "desktop" / "portal-token"
    place = {"x": 700, "y": 700, "width": 200, "height": 100}
    (tmp_path / "bubble-rect.json").write_text(json.dumps({**place, "pid": os.getpid()}))
    assert "own bubble" in h.do("chromium", "click 750 750")[1] and screen.did == []
    assert "own bubble" in h.do("chromium", "drag 10 10 750 750")[1] and not any(d[0] == "button" for d in screen.did)
    assert "Did 1 step." in h.do("chromium", "click 600 600")[1]
    gone = subprocess.Popen(["true"])
    gone.wait()
    (tmp_path / "bubble-rect.json").write_text(json.dumps({**place, "pid": gone.pid}))
    assert "Did 1 step." in h.do("chromium", "click 750 750")[1]


def test_the_users_mouse_wins():
    h, screen, kwin = make()
    kwin.cursor = (900, 900)
    _, said = h.do("chromium", "click 100 100\nclick 100 100")
    assert "took the mouse" in said and sum(d[0] == "button" for d in screen.did) == 2


def test_stop_lets_go_of_held_keys():
    h, screen, _ = make()
    calls = []

    def check():
        calls.append(1)
        if len(calls) > 6:
            raise Stopped

    h.desktop.bus.check = check
    with pytest.raises(Stopped):
        h.do("chromium", "hold Left 5000")
    assert screen.did == [("key", 0xFF51, True), ("key", 0xFF51, False)]


def test_a_dialog_in_the_middle_ends_the_steps():
    h, _, kwin = make()
    fronts = iter([GAME, GAME, SHELL, SHELL, SHELL])
    kwin.look = lambda points, activate="": (next(fronts), [GAME] * len(points))
    assert "Did 1 of 3" in h.do("chromium", "press a\npress b\npress c")[1]


# -- rules for fast games -----------------------------------------------------------


def test_rules_act_on_what_the_screen_shows():
    h, screen, _ = make()
    h._screen.latest = lambda: Image.new("RGB", (20, 20), (230, 40, 40))
    seen = iter([True, False] + [True] * 3)
    screen.wait_news = lambda *_a: next(seen, False)
    _, said = h.do("chromium", "watch 1\nif 500 500 is red and 10 10 is not green: press Up\nif 500 500 is blue: press Down")
    assert ("key", 0xFF52, True) in screen.did and ("key", 0xFF54, True) not in screen.did
    assert "1. 1 times, 2. 0 times" in said


def test_a_watch_ends_when_another_window_comes_in_front():
    h, screen, kwin = make()
    screen.wait_news = lambda *_a: True
    looks = []

    def look(points, activate=""):
        looks.append(1)
        return (GAME if len(looks) < 4 else SHELL), []

    kwin.look = look
    _, said = h.do("chromium", "watch 60\nif 5 5 is red: press Up")
    assert "terminal" in said and "Did 0 of 1" in said and screen.did == []


def test_a_watch_shows_the_model_its_last_moments():
    h, screen, _ = make()
    seen = iter([True, True])
    screen.wait_news = lambda *_a: next(seen, False)
    h.do("chromium", "watch 1\nif 5 5 is red: press Up")
    assert h.film and h.film.startswith(b"\xff\xd8")
    h.do("chromium", "press a")
    assert h.film is None


def test_watches_share_ten_minutes():
    rule = "\nif 1 1 is red: stop"
    assert [s.numbers[0] for s in parse(f"watch 500{rule}\nwatch 500{rule}")] == [500, 100]
    assert mcp.LONG_CALLS[DO] > hands.MAX_WATCH + hands.MAX_SECONDS


def test_a_rule_can_end_the_watch():
    h, screen, _ = make()
    screen.wait_news = lambda *_a: True
    assert "Did 2 steps" in h.do("chromium", "watch 60\nif 5 5 is black: stop\npress a")[1]


@pytest.mark.parametrize("bad", ["watch 5", "if 1 1 is red: press a", "watch 5\nif 1 1 is mauve: press a",
                                 "watch 5\nif red: press a", "watch 5\nif 1 1 is red press a", "watch 5\nif 1 1 is red: watch 5"])
def test_an_unclear_rule_means_nothing_runs(bad):
    h, screen, _ = make()
    with pytest.raises(DesktopError):
        h.do("chromium", bad)
    assert screen.did == []


@pytest.mark.parametrize(("rgb", "name"), [((238, 51, 51), "red"), ((255, 170, 0), "orange"), ((68, 255, 136), "green"),
                                           ((51, 68, 85), "blue"), ((128, 128, 128), "grey"), ((101, 67, 33), "brown")])
def test_colour_names(rgb, name):
    assert hands.colour(*rgb) == name


def test_risky_keys_inside_rules_ask():
    rules = "watch 5\nif 1 1 is red: press a; press alt+F4"
    assert guard.is_risky(DO, {"app": "chromium", "steps": rules})
    assert guard.needs_yes(DO, {"app": "chromium", "steps": 'watch 5\nif 1 1 is red: type ghp_abcdefgh12345678'})


# -- approvals ---------------------------------------------------------------------


def ask(tool, mode="auto", allowed=(), **args):
    call = SimpleNamespace(tool_call={"name": tool, "args": args, "id": "c"})
    return agent._must_ask(call, set(allowed), mode, "/tmp", builtin_servers={"desktop"})


def test_auto_asks_for_the_mouse_and_keyboard_once():
    game = {"app": "chromium", "steps": "press Left\nclick 5 5"}
    assert ask(DO, **game) and not ask(DO, allowed=[DO], **game)


@pytest.mark.parametrize("args", [
    {"app": "chromium", "steps": "press alt+F4"}, {"app": "chromium", "steps": "press a\npress ctrl+shift+w"},
    {"app": "chromium", "steps": "press Delete"}, {"app": "konsole", "steps": "type ls"},
    {"app": "chromium", "steps": 'type "ghp_abcdefgh12345678"'},
])
def test_always_allow_still_asks_for_these(args):
    assert ask(DO, allowed=[DO], **args)


def test_terminals_ask_even_in_full_mode():
    assert ask(DO, "full", app="konsole", steps="type ls") and not ask(DO, "full", app="chromium", steps="press a")
    assert ask(OPEN, "full", app="konsole")


def test_opening_an_app_is_free_but_a_page_asks():
    assert not ask(OPEN, app="kcalc") and ask(OPEN, app="firefox", url="https://example.com/?q=1")


def test_opening_refuses_pos_and_vaults(monkeypatch):
    monkeypatch.setattr(hands, "_entries", lambda: {"firefox": ("firefox", "Firefox"), "secret box": ("org.keepassxc", "Secret Box"),
                                                    "my shell": ("org.kde.konsole", "My Shell")})
    assert _opening("firefox", "https://example.com", set())[0] == ["gtk-launch", "firefox", "https://example.com"]
    for app, url in (("firefox", "http://localhost:8000/"), ("firefox", "file:///etc/passwd"), ("secret box", ""), ("my shell", "")):
        with pytest.raises(DesktopError):
            _opening(app, url, {("localhost", 8000)})


def test_an_unclear_app_name_lists_the_choices(monkeypatch):
    monkeypatch.setattr(hands, "_entries", lambda: {"text editor": ("a", "Text Editor"), "photo editor": ("b", "Photo Editor")})
    with pytest.raises(DesktopError, match="Photo Editor, Text Editor"):
        find_app("editor")


def test_only_the_newest_pictures_are_sent():
    picture = {"type": "image", "base64": "x", "mime_type": "image/jpeg"}
    chat = [HumanMessage("play"), *(ToolMessage([{"type": "text", "text": str(i)}, picture], tool_call_id=str(i), name=DO) for i in range(9))]
    sent = without_old(chat)
    assert [picture in m.content for m in sent[1:]] == [False] * 4 + [True] * 5
    assert picture in chat[1].content and sent[1].content[0]["text"] == "0"


def test_looking_is_the_only_new_tool_that_never_asks():
    config = next(b for b in mcp.BUILTINS if b.name == "desktop")
    assert set(config.read_only_tools) == {"desktop_windows", "desktop_snapshot", "desktop_screen"}
    assert not guard.needs_yes(SCREEN, {})
