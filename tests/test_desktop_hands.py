"""Desktop control by sight: reading steps, and who may receive them."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from PIL import Image

from pos import agent, mcp
from pos.desktop import guard, hands, marks, quick, reflex
from pos.desktop.atspi import DesktopError, Stopped
from pos.desktop.games import Games
from pos.desktop.hands import Hands, find_app, keysym, parse
from pos.desktop.kept import Kept, KeptError
from pos.desktop.kwin import Window
from pos.desktop.pictures import without_old
from pos.desktop.wording import tidy
from pos.servers.desktop import Session, _opening, desktop_server

DO, SCREEN, OPEN, POINT = (f"mcp__desktop__desktop_{n}" for n in ("do", "screen", "open", "point"))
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
    desktop = SimpleNamespace(bus=SimpleNamespace(check=lambda: None), name_at=lambda *_a: name,
                              password_focused=lambda _pid: False)
    return Hands(desktop, None, screen, kwin, sleep=lambda _s: None), screen, kwin


def test_steps_are_read():
    steps = parse('click 500 320\npress ctrl+c\npress ArrowRight 3\ntype "hi there"\nswipe 1 2 3 4\nscroll down')
    assert [s.verb for s in steps] == ["click", "press", "press", "type", "swipe", "scroll"]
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
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    (tmp_path / "bubble-rect.json").write_text(json.dumps({**place, "pid": gone.pid}))
    assert "Did 1 step." in h.do("chromium", "click 750 750")[1]


def test_the_users_mouse_wins():
    h, screen, kwin = make()
    kwin.cursor = (900, 900)
    _, said = h.do("chromium", "click 100 100\nclick 100 100")
    assert "took the mouse" in said and sum(d[0] == "button" for d in screen.did) == 2


def test_moving_the_mouse_takes_over_a_game_played_with_keys(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(hands.time, "monotonic", lambda: now[0])
    h, _, kwin = make()
    h._settle = lambda *_a: None
    kwin.cursor = (500, 500)

    def sleep(_seconds):
        now[0] += 1
        kwin.cursor = (500 + (now[0] > 102) * 300, 500)

    h._sleep = sleep
    assert "took the mouse" in h.do("chromium", "press a 1\npress b 1\npress c 1\npress d 1")[1]


def test_the_hand_that_clicked_allow_may_still_move(monkeypatch):
    monkeypatch.setattr(hands.time, "monotonic", lambda: 100.0)
    h, _, kwin = make()
    h._settle = lambda *_a: None
    spots = iter(range(500, 5000, 100))
    look = kwin.look

    def moving(points, activate=""):
        kwin.cursor = (next(spots), 500)
        return look(points, activate)

    kwin.look = moving
    assert "Did 2 steps." in h.do("chromium", "press a\npress b")[1]


def test_a_close_up_says_where_it_is():
    h, screen, _ = make()
    screen.sharp = lambda: Image.new("RGB", (1000, 1000), (230, 40, 40))
    data, said = h.look("100 200 300 400")
    assert max(Image.open(io.BytesIO(data)).size) == 800 and "Close-up of 100 200 300 400" in said
    for bad in ("1 2 3", "0 0 5 5", "0 0 2000 10", "here"):
        with pytest.raises(DesktopError):
            h.look(bad)


def test_marks_are_read():
    assert marks.parse("circle 500 320 the Save button\nbox 1 2 3 4\nnote 10 990 done") == [
        {"kind": "circle", "at": [500, 320], "text": "the Save button"},
        {"kind": "box", "at": [1, 2, 3, 4], "text": ""},
        {"kind": "note", "at": [10, 990], "text": "done"},
    ]
    for bad in ("", "star 1 1", "circle 5", "box 1 2 3", "circle 1 2000", "note 5 5", "\n".join(["circle 1 1"] * 13)):
        with pytest.raises(DesktopError):
            marks.parse(bad)


def test_pointing_never_asks():
    assert not guard.needs_yes(POINT, {"marks": "circle 1 1 Pay now"}) and not guard.is_risky(POINT, {"marks": "circle 1 1"})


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


def test_the_best_rules_of_a_game_are_kept(tmp_path):
    games = Games(tmp_path / "games.json")
    games.keep("chromium", "Runner - Score 12", "if 1 1 is red: press Up\n", 20)
    games.keep("chromium", "Runner - Score 99", "if 2 2 is red: press Up\n", 9)  # worse
    assert games.best("chromium", "Runner - Score 5") == ("if 1 1 is red: press Up\n", 20)
    games.keep("chromium", "Runner - Score 0", "if 3 3 is red: press Up\n", 40)
    assert Games(tmp_path / "games.json").best("chromium", "Runner - Score 5")[1] == 40
    assert games.best("chromium", "Another game") is None
    if sys.platform != "win32":  # Windows has no such mode bits
        assert (tmp_path / "games.json").stat().st_mode & 0o077 == 0


def test_short_runs_and_typed_text_are_not_kept(tmp_path):
    games = Games(tmp_path / "games.json")
    games.keep("a", "b", "if 1 1 is red: press Up\n", 2)
    games.keep("a", "b", "if 1 1 is red: press Up; type hello\n", 60)
    assert games.best("a", "b") is None and not (tmp_path / "games.json").exists()
    (tmp_path / "games.json").write_text("not json")
    assert games.best("a", "b") is None


def test_kept_rules_are_shown_on_the_next_look_only(tmp_path):
    h, _, _ = make()
    h.games = Games(tmp_path / "games.json")
    h.games.keep(GAME.app, GAME.title, "if 1 1 is red: press Up\n", 33)
    assert "lasted 33 seconds" in h.look()[1] and "if 1 1 is red" in h.look()[1]
    assert "lasted" not in h.do("chromium", "press a")[1]


def test_a_rule_can_look_for_a_colour_anywhere_in_an_area():
    picture = Image.new("RGB", (200, 100), (60, 200, 90))
    picture.paste((230, 40, 40), (120, 40, 150, 60))
    rules = parse("watch 5\nif 500 300 900 700 has red and area 0 0 400 1000 has no red: press Up\nif 900 700 500 300 has blue: stop")[0].rules
    first, second = (r.conditions for r in rules)
    assert first == (((500, 300, 900, 700), "red", True), ((0, 0, 400, 1000), "red", False))
    assert all(hands._shows(picture, place, name) is wanted for place, name, wanted in first)
    assert second[0][0] == (500, 300, 900, 700) and not hands._shows(picture, *second[0][:2])


def test_a_speck_of_a_colour_is_not_the_colour():
    picture = Image.new("RGB", (1000, 1000), (60, 200, 90))
    picture.paste((230, 40, 40), (0, 0, 60, 60))
    assert not hands._shows(picture, (0, 0, 1000, 1000), "red")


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


def test_desktop_mode_in_auto_on_kde_needs_no_first_yes():
    start = guard.allowed_from_the_start
    kde = {"XDG_CURRENT_DESKTOP": "KDE"}
    allowed = start("auto", True, kde)
    assert not ask(DO, allowed=allowed, app="firefox", steps="click 5 5\npress Up")
    assert ask(DO, allowed=allowed, app="firefox", steps="press ctrl+w") and ask(DO, allowed=allowed, app="konsole", steps="press a")
    assert ask("mcp__desktop__desktop_click", allowed=allowed, app="shop", element="Pay now")
    for args in (("default", True, kde), ("auto", False, kde), ("auto", True, {"XDG_CURRENT_DESKTOP": "GNOME"}), ("auto", True, {})):
        assert start(*args) == set()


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
    assert set(config.read_only_tools) == {"desktop_windows", "desktop_snapshot", "desktop_screen", "desktop_point"}
    assert not guard.needs_yes(SCREEN, {})


# -- small models, safety and fewer tokens ----------------------------------------------


@pytest.mark.parametrize("written, meant", [
    ("1. click(500, 300)", "click 500, 300"), ("- tap 5 6", "click 5 6"), ("`key Enter`", "press Enter"),
    ("press ctrl + c", "press ctrl+c"), ("swipe up", "drag 500 650 500 350"), ("type (a+b)", "type (a+b)"),
    ("type use `x`", "type use `x`"), ("if 1 2 is red: tap 5 6; key Up", "if 1 2 is red: click 5 6; press Up"),
])
def test_other_spellings_mean_the_same(written, meant):
    assert tidy(written) == meant and tidy(meant) == meant
    if not written.startswith("if"):
        parse(written)


def test_other_spellings_are_judged_the_same():
    for steps in ("key(alt+F4)", "1. hotkey ctrl + w", "press del", "press win"):
        assert guard.is_risky(DO, {"app": "chromium", "steps": steps}), steps


def test_enter_in_a_messenger_asks_every_time():
    assert ask(DO, allowed={DO}, app="Slack", steps="type hi\npress Enter")
    assert not ask(DO, allowed={DO}, app="Slack", steps="type hi")
    assert not ask(DO, allowed={DO}, app="chromium", steps="press Enter")
    h, screen, _ = make(Window("Telegram Web", "chromium", 1))
    _, said = h.do("chromium", "press Enter")
    assert "Enter sends messages" in said and not [d for d in screen.did if d[0] == "key"]


def test_nothing_is_typed_into_a_password_field():
    h, screen, _ = make()
    h.desktop.password_focused = lambda _pid: True
    _, said = h.do("chromium", "type secret")
    assert "password field" in said and not [d for d in screen.did if d[0] == "key"]


def test_a_picture_the_model_has_is_not_sent_again():
    h, _, _ = make()
    assert h.do("chromium", "press Up")[0]
    picture, said = h.do("chromium", "press Up")
    assert picture is None and "did nothing twice" in said
    h._sent_at -= hands.RECENT
    assert h.do("chromium", "press Up")[0]


def test_private_windows_are_blacked_out_where_they_show():
    h, _, _ = make()
    white = Image.new("RGB", (100, 100), "white")
    stack = [("Passwords", "org.keepassxc.KeePassXC", (0, 0, 500, 500), True), ("2048", "chromium", (0, 0, 250, 1000), True)]
    h._open()
    assert h._hide(white, stack)
    assert white.getpixel((40, 40)) == (0, 0, 0) and white.getpixel((10, 10)) == white.getpixel((80, 80)) == (255, 255, 255)


def test_help_for_games_is_free_and_only_on_request():
    assert not ask(DO, app="chromium", steps="help")
    assert "watch" in hands.GAME_HELP
    parse("\n".join(hands.GAME_HELP.splitlines()[1:6]))  # its example works


def test_a_small_window_gets_fewer_and_smaller_pictures():
    out = io.BytesIO()
    Image.new("RGB", (1280, 720)).save(out, "JPEG")
    picture = {"type": "image", "base64": base64.b64encode(out.getvalue()).decode(), "mime_type": "image/jpeg"}
    chat = [ToolMessage([picture], tool_call_id=str(i), name=DO) for i in range(3)]
    sent = without_old(chat, small=True)
    assert [m.content[0]["type"] for m in sent] == ["text", "text", "image"]
    assert Image.open(io.BytesIO(base64.b64decode(sent[2].content[0]["base64"]))).size == (960, 540)
    assert without_old(chat) is chat


def test_old_lists_of_controls_go_too():
    name = "mcp__desktop__desktop_snapshot"
    chat = [ToolMessage("x" * 2000, tool_call_id=str(i), name=name) for i in range(6)]
    assert [len(m.content) < 200 for m in without_old(chat)] == [True] * 4 + [False] * 2


@pytest.mark.parametrize("words, steps", [
    ("Scroll down", "scroll down 5"), ("scroll up twice", "scroll up 10"), ("please open a new tab", "press ctrl+t"),
    ("go to the top", "press ctrl+Home"), ("scroll down a page", "press PageDown 1"), ("zoom in 3 times", "press ctrl+plus 3"),
])
def test_plain_commands_need_no_model(words, steps):
    found = quick.match(words)
    assert quick.steps(found["action"], found["count"]) == steps
    parse(steps)


def test_every_quick_command_can_be_carried_out():
    for action in quick.STEPS:
        parse(quick.steps(action))


@pytest.mark.parametrize("words", ["open the settings and turn on dark mode", "scroll down and click save", "undo that",
                                   "open my report", "open report.pdf", "close the tab", "type hello", "send it", ""])
def test_anything_more_goes_to_the_model(words):
    assert quick.match(words) is None


def test_an_app_can_be_opened_without_a_model():
    assert quick.match("Open Firefox") == {"action": "open", "app": "firefox"}


def test_quick_commands_do_not_reach_terminals():
    h, screen, _ = make(SHELL)
    with pytest.raises(DesktopError, match="terminal"):
        h.quick("press ctrl+t")
    assert not [d for d in screen.did if d[0] == "key"]


def test_models_are_not_offered_the_quick_tool():
    assert "desktop_quick" not in next(b for b in mcp.BUILTINS if b.name == "desktop").tools


# -- taking over for a moment ------------------------------------------------------------


def test_pos_carries_on_once_the_users_mouse_rests():
    h, _, kwin = make()
    kwin.cursor = (900, 900)
    assert "carry on" in h.do("chromium", "click 100 100\nclick 100 100")[1]


def test_pos_stops_when_the_user_went_to_another_app():
    h, _, kwin = make()
    h._open()
    kwin.cursor, kwin.front = (900, 900), SHELL
    assert not h._let_go("chromium")


# -- numbers on the buttons ----------------------------------------------------------------


def numbered(*names):
    session, pressed = Session(None, set()), []
    session.run = lambda work: _told(work, SimpleNamespace(click=lambda *args: pressed.append(args)))
    session.marks = SimpleNamespace(clear=lambda: None, draw=lambda *_a: "")
    session._desktop, session._hands = object(), SimpleNamespace(numbers=lambda: [("app", n, f"e{i}", (i, i)) for i, n in enumerate(names)])
    server = desktop_server(session)

    def say(action, count=0):
        return str(asyncio.run(server.call_tool("desktop_quick", {"action": action, "count": count})))

    return say, pressed


def _told(work, desktop):
    try:
        return work(desktop)
    except DesktopError as e:
        return f"Error: {e}"


def test_a_number_presses_its_button_once():
    say, pressed = numbered("Seven", "Eight")
    assert "show numbers" in say("number", 2) and not pressed
    say("show numbers")
    assert "Eight" in say("number", 2) and pressed == [("app", "Eight", "e1")]
    assert "isn't on the screen" in say("number", 2).replace("\\", "") and len(pressed) == 1


def test_a_risky_button_is_not_pressed_by_number():
    say, pressed = numbered("Delete all")
    say("show numbers")
    assert "yourself" in say("number", 1) and not pressed


@pytest.mark.parametrize("words, found", [
    ("Show numbers", {"action": "show numbers"}), ("hide the numbers", {"action": "hide numbers"}),
    ("click 7", {"action": "number", "count": 7}), ("number two", {"action": "number", "count": 2}),
])
def test_number_commands_are_read(words, found):
    assert quick.match(words) == found


# -- notes and routines ------------------------------------------------------------------------


def test_notes_reach_the_app_they_are_for(tmp_path):
    kept = Kept(tmp_path / "desktop")
    assert kept.answer("Note for Thunderbird: sign as Aki") == "Noted for thunderbird."
    assert "sign as Aki" in kept.notes.about("org.mozilla.Thunderbird", "Inbox") and not kept.notes.about("firefox", "News")
    assert "sign as Aki" in kept.answer("show my notes")
    kept.answer("forget the notes for thunderbird")
    assert not kept.notes.about("thunderbird")


def test_routines_are_kept_run_and_forgotten(tmp_path):
    kept = Kept(tmp_path / "desktop")
    kept.answer("save routine Morning: open Firefox; new tab")
    assert Kept(tmp_path / "desktop").routine("run morning") == ["open Firefox", "new tab"]
    assert kept.routine("run the tests") is None
    with pytest.raises(KeptError):
        kept.routine("run routine evening")
    kept.answer("forget routine morning")
    assert kept.routine("run morning") is None


@pytest.mark.parametrize("words", ["write a note for Sam", "what are routines for?", "save it", "note that down"])
def test_other_words_are_not_about_notes_or_routines(tmp_path, words):
    assert Kept(tmp_path).answer(words) is None and Kept(tmp_path).routine(words) is None


# -- a locked screen ---------------------------------------------------------------


def _locked_session(monkeypatch, locked):
    session = Session(None, set(), locked=locked)
    h, screen, _ = make()
    desktop = SimpleNamespace(bus=h.desktop.bus)
    monkeypatch.setattr(session, "_open", lambda: desktop)
    return session, h, screen


def test_nothing_is_done_or_seen_on_a_locked_screen(monkeypatch):
    session, h, screen = _locked_session(monkeypatch, lambda: True)
    for work in (lambda _d: h.do("chromium", "type hello"), lambda _d: h.look(), lambda _d: h.quick("press Down")):
        assert "locked" in session.run(work)
    assert screen.did == []
    session.prepare()  # connecting is fine: it touches no app


def test_a_screen_that_locks_halfway_stops_the_typing(monkeypatch):
    session, h, screen = _locked_session(monkeypatch, lambda: len(screen.did) >= 6)
    assert "locked" in session.run(lambda _d: h.do("chromium", "type hello\npress Enter"))
    assert len(screen.did) == 6 and screen.did[-1][-1] is False  # three letters, no key left down


# -- when a game is over ------------------------------------------------------------


def _watched(monkeypatch, draw):
    """How long a watch of 20 seconds went on, with the screen drawn by `draw(seconds)`."""
    h, screen, kwin = make()
    clock = [100.0]
    monkeypatch.setattr(hands.time, "monotonic", lambda: clock[0])

    def news(*_a):
        clock[0] += 0.05
        screen.count += 1
        return True

    screen.count = 1
    screen.wait_news, screen.latest = news, lambda: draw(clock[0] - 100)
    kwin.stack = [("2048", "chromium", (0, 0, 1000, 800), True), ("panel", "plasmashell", (0, 800, 1000, 200), False),
                  ("pos-bubble", "python3", (700, 0, 300, 200), True)]
    monkeypatch.setattr(h, "_bubble", lambda: {"x": 700.0, "y": 0.0, "width": 300.0, "height": 200.0})
    h._follow(screen, "chromium", parse("watch 20\nif 1 1 is red: stop")[0], [0.0], hands.deque(maxlen=6))
    return clock[0] - 100, h._lasted


def _screen_with(*boxes):
    picture = Image.new("RGB", (500, 500))
    for box in boxes:
        picture.paste((255, 255, 255), box)
    return picture


def test_a_lost_game_ends_the_watch_though_the_bubble_and_panel_move(monkeypatch):
    blink = lambda t: [(400, 20, 450, 60), (10, 420, 60, 480)] if int(t * 4) % 2 else []  # noqa: E731
    took, lasted = _watched(monkeypatch, lambda t: _screen_with((min(int(t * 40), 200), 300, min(int(t * 40), 200) + 30, 330), *blink(t)))
    assert took < 9.5 and 4 < lasted < 6  # it moved for 5 seconds


def test_a_game_that_still_moves_is_watched_to_the_end(monkeypatch):
    took, _ = _watched(monkeypatch, lambda t: _screen_with((int(t * 20), 300, int(t * 20) + 8, 308)))
    assert took >= 20


def test_the_best_rules_are_shown_after_a_first_click_too():
    h, _, _ = make()
    h.games = SimpleNamespace(best=lambda *_a: ("if 1 1 is red: press Up", 40.0), keep=lambda *_a: None)
    assert "Saved by pos" in h.do("chromium", "press a")[1]
    assert "Saved by pos" not in h.do("chromium", "press b")[1]  # once is enough


def test_typing_into_a_named_field_needs_its_window_in_front():
    from pos.desktop.atspi import App

    h, screen, kwin = make(Window("Form", "chromium", 5))
    h.type_into(App("b", "Chromium", 5), "Form", lambda: True, [("press", "ctrl+a"), ("type", 'a"')])
    assert [d[1] for d in screen.did if d[2]] == [0xFFE3, ord("a"), ord("a"), ord('"')]
    for front, focused, why in ((GAME, True, "in front"), (Window("Form", "org.kde.konsole", 5), True, "terminal"),
                                (Window("Form", "chromium", 5), False, "keyboard")):
        h, screen, _ = make(front)
        with pytest.raises(DesktopError, match=why):
            h.type_into(App("b", "Chromium", 5), "Form", lambda focused=focused: focused, [("type", "x")])
        assert screen.did == []


def test_a_watch_can_use_the_saved_rules(monkeypatch):
    h, _, _ = make()
    seen, rules = [], "if 1 1 is red: press Up\nif 2 2 is red: press Down\n"
    monkeypatch.setattr(h, "_watch", lambda _s, _a, step: seen.append(step) or 0.0)
    h.games = SimpleNamespace(best=lambda *_a: (rules, 40.0), keep=lambda *_a: None)
    h.do("chromium", "press space\nwatch 60 saved")
    assert seen[0].numbers == (60,) and len(seen[0].rules) == 2 and seen[0].text == rules  # kept again if it does better
    h.do("chromium", "watch 60 saved\nif 3 3 is red: press Left")
    assert len(seen[1].rules) == 1  # its own rules go first


def test_without_saved_rules_nothing_is_pressed():
    h, screen, _ = make()
    h.games = SimpleNamespace(best=lambda *_a: None, keep=lambda *_a: None)
    with pytest.raises(DesktopError, match="No rules are saved"):
        h.do("chromium", "press space\nwatch 60 saved")
    assert screen.did == []


# -- Phase 3 & 4: Y-scale fix, persistent overlay, fast swipe & sandboxed reflex --------


def test_hide_scales_x_and_y_independently():
    h, screen, _ = make()
    screen.size = (2000, 1000)  # 2:1 logical screen
    picture = Image.new("RGB", (100, 200), "white")  # 1:2 picture (scale_x=0.05, scale_y=0.2)
    # Private window covers x in [0, 1000] -> [0, 50], y in [500, 1000] -> [100, 200]
    stack = [("Passwords", "org.keepassxc.KeePassXC", (0, 500, 1000, 500), True)]
    h._open()
    assert h._hide(picture, stack)
    assert picture.getpixel((25, 150)) == (0, 0, 0)  # inside masked bottom-left
    assert picture.getpixel((25, 50)) == (255, 255, 255)  # above masked region
    assert picture.getpixel((75, 150)) == (255, 255, 255)  # right of masked region


def test_fast_colour_lut_matches_colours_accurately():
    samples = [
        ((238, 51, 51), "red"),
        ((255, 170, 0), "orange"),
        ((240, 230, 30), "yellow"),
        ((60, 210, 90), "green"),
        ((30, 210, 220), "cyan"),
        ((40, 80, 220), "blue"),
        ((160, 50, 220), "purple"),
        ((240, 80, 180), "pink"),
        ((250, 250, 250), "white"),
        ((128, 128, 128), "grey"),
        ((10, 10, 10), "black"),
        ((101, 67, 33), "brown"),
    ]
    for rgb, expected in samples:
        assert hands.fast_colour(*rgb) == expected
        pic = Image.new("RGB", (40, 40), rgb)
        assert hands._shows(pic, (0, 0, 1000, 1000), expected)


def test_swipe_step_parsing_and_fast_execution():
    steps = parse("swipe 100 500 900 500\nswipe up")
    assert steps[0].verb == "swipe" and steps[0].numbers == (100, 500, 900, 500)
    assert steps[1].verb == "swipe" and steps[1].numbers == (500, 650, 500, 350)

    slept = []
    h, screen, _ = make()
    h._sleep = lambda s: slept.append(s)
    h._one(screen, "chromium", steps[0])
    moves = [d for d in screen.did if d[0] == "move"]
    buttons = [d for d in screen.did if d[0] == "button"]
    assert len(moves) == 5  # initial glide + 4 fast swipe steps
    assert buttons == [("button", "left", True), ("button", "left", False)]
    assert sum(slept) < 0.05  # ~24ms instead of 120ms for drag


def test_watch_rest_ms_option():
    step = parse("watch 30 rest 100\nif 1 1 is red: press Up")[0]
    assert step.numbers == (30,) and step.rest == pytest.approx(0.1)


@pytest.mark.parametrize("bad_code", [
    "import os\ndef decide(frame, state):\n    return None",
    "from pathlib import Path\ndef decide(frame, state):\n    return None",
    "def decide(frame, state):\n    return open('/etc/passwd').read()",
    "def decide(frame, state):\n    return eval('1+1')",
    "def decide(frame, state):\n    return getattr(frame, '_img')",
    "def decide(frame, state):\n    return frame.__class__.__mro__",
    "def decide(frame, state):\n    return frame._img",
    "class Evil:\n    pass\ndef decide(frame, state):\n    return None",
    "def decide(frame, state):\n    try:\n        return None\n    except Exception:\n        return None",
    "def other(frame, state):\n    return None",
    "def decide(frame):\n    return None",
])
def test_reflex_sandbox_rejects_unsafe_code(bad_code):
    with pytest.raises(DesktopError):
        reflex.compile_reflex(bad_code)


@pytest.mark.parametrize("bad_action", [
    "type hello",
    "press alt+F4",
    "press ctrl+w",
    "press Up; press Down",
    "press Up\npress Down",
    "watch 5",
    123,
])
def test_reflex_validate_action_rejects_unsafe_steps(bad_action):
    with pytest.raises(DesktopError):
        reflex.validate_action(bad_action)


def test_reflex_runs_inside_hands_do_and_uses_frame_helpers():
    h, screen, _ = make()
    frames = iter([
        Image.new("RGB", (40, 40), (20, 20, 20)),     # initial `before` snapshot in do()
        Image.new("RGB", (40, 40), (20, 20, 20)),     # dark frame 1
        Image.new("RGB", (40, 40), (230, 230, 230)),  # bright frame 2 -> diff + high luma
        Image.new("RGB", (40, 40), (230, 40, 40)),    # red frame 3 -> stop
    ])
    last_img = [Image.new("RGB", (40, 40), (20, 20, 20))]

    def latest():
        img = next(frames, None)
        if img is not None:
            last_img[0] = img
        return last_img[0]

    news = iter([True, True, True, False])
    screen.latest = latest
    screen.wait_news = lambda *_a: next(news, False)

    code = (
        "watch 2 rest 0 reflex\n"
        "def decide(frame, state):\n"
        "    prev = state.get('prev')\n"
        "    state['prev'] = frame\n"
        "    if frame.has_colour(0, 0, 1000, 1000, 'red'):\n"
        "        return 'stop'\n"
        "    if frame.box_diff(prev, 0, 0, 1000, 1000) > 50 and frame.box_luma(0, 0, 1000, 1000) > 150:\n"
        "        return 'swipe up'\n"
        "    return None\n"
    )
    _, said = h.do("chromium", code)
    assert "Error" not in said
    assert ("button", "left", True) in screen.did
    assert "Rules used: 1. 2 times." in said


def test_reflex_aborts_when_frame_budget_exceeded(monkeypatch):
    h, screen, _ = make()
    clock = [100.0]

    def fake_monotonic():
        clock[0] += 0.06  # every call advances 60ms > 50ms budget
        return clock[0]

    monkeypatch.setattr(hands.time, "monotonic", fake_monotonic)
    screen.wait_news = lambda *_a: True
    code = "watch 10 rest 0 reflex\ndef decide(frame, state):\n    return None\n"
    _, said = h.do("chromium", code)
    assert "50ms" in said


def test_persistent_marks_overlay_lifecycle(monkeypatch):
    import urllib.error
    import urllib.request

    overlay = marks.Marks()
    spawned = []

    class FakeProc:
        def __init__(self, key_path):
            self._alive = True
            self.key_path = key_path

        def poll(self):
            return None if self._alive else 0

        def terminate(self):
            self._alive = False

        def kill(self):
            self._alive = False

        def wait(self, timeout=None):
            self._alive = False
            return 0

    def fake_popen(cmd, **_kw):
        proc = FakeProc(cmd[-1])
        spawned.append(proc)
        # Simulate QML connecting to the local HTTP server
        info = json.loads(open(proc.key_path, encoding="utf-8").read())
        req = urllib.request.Request(f"{info['url']}/?after=0", headers={marks.KEY_HEADER: info["key"]})
        with urllib.request.urlopen(req, timeout=2) as resp:
            body = json.loads(resp.read().decode())
            assert body["v"] >= 1
        return proc

    monkeypatch.setattr(marks, "_drawer", lambda _env: (["qml6", "--transparent", "Marks.qml"], {}))
    monkeypatch.setattr(marks.subprocess, "Popen", fake_popen)

    try:
        out1 = overlay.draw([{"kind": "circle", "at": [500, 500], "text": "here"}], 10)
        assert "Showing 1 mark" in out1 and len(spawned) == 1

        # Second draw reuses the same persistent process without respawning!
        out2 = overlay.draw([{"kind": "arrow", "at": [200, 300], "text": "next"}], 5)
        assert "Showing 1 mark" in out2 and len(spawned) == 1

        # Unauthorized request without key is rejected with 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{overlay._server.url}/?after=0", timeout=2)
        assert exc.value.code == 403

        # pulse() updates marks non-blockingly with ripple + pointer
        overlay.pulse(400, 600, "click")
        state = overlay._state(after=0, timeout=0.1)
        assert [m["kind"] for m in state["marks"]] == ["ripple", "pointer"]
        assert state["marks"][1]["at"] == [400, 600]

        # clear() empties marks without killing the persistent process
        overlay.clear()
        state = overlay._state(after=0, timeout=0.1)
        assert state["marks"] == [] and spawned[0].poll() is None
    finally:
        overlay.close()

    assert spawned[0].poll() == 0 and overlay._server is None
