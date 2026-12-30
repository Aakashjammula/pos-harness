"""The bubble's helper process: `python -m pos.desktop.bubble`, started by pos.

pos writes JSON lines to its stdin: first the address, login token and
settings, later requests to open up again. When stdin closes, pos has gone,
so the bubble goes too. The token comes this way so that it never shows in a
process list. It prints one line back: `ready`, or `error: <why>`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pos.desktop.bubble import views
from pos.desktop.bubble.mic import Mic
from pos.desktop.bubble.shortcut import StopShortcut
from pos.desktop.bubble.speaker import Speaker
from pos.desktop.bubble.talk import Pos, Talk


def actions(talk: Talk, mic: Mic, quit_: threading.Event, rect: Path, speaker_off: Any = lambda: None):
    """What the window may ask for. `rect` is the file saying where it is."""

    def act(body: dict[str, Any]) -> None:
        name = body.get("do")
        if name == "send":
            talk.send(str(body.get("text") or ""))
        elif name == "stop":
            mic.stop()
            talk.set_live_voice(False)
            talk.stop()
        elif name == "answer" and type(body.get("id")) is int:
            talk.answer(body["id"], str(body.get("decision")))
        elif name == "new":
            mic.stop()
            talk.set_live_voice(False)
            talk.new_chat()
        elif name == "sessions":
            threading.Thread(target=talk.list_sessions, daemon=True).start()
        elif name == "switch" and isinstance(body.get("id"), str) and body["id"]:
            mic.stop()
            talk.set_live_voice(False)
            threading.Thread(target=talk.switch_session, args=(body["id"],), daemon=True).start()
        elif name == "live":
            on = bool(body.get("on"))
            talk.set_live_voice(on)
            if on:
                speaker_off()
                if not talk.state()["approval"]:
                    mic.start(continuous=True)
            else:
                mic.stop()
        elif name == "open_pos":
            url = getattr(talk.pos, "url", "") or ""
            if url:
                target = f"{url}/?session={quote(talk._thread, safe='')}" if talk._thread else url
                try:
                    subprocess.Popen(["xdg-open", target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError:
                    pass
        elif name == "listen":
            speaker_off()
            if not talk.state()["approval"]:  # while pos works too: what is said then changes the task
                mic.start()
        elif name == "unlisten":
            mic.stop()
            talk.set_live_voice(False)
        elif name == "move" and type(body.get("right")) is int and type(body.get("bottom")) is int:
            talk.move(body["right"], body["bottom"])
        elif name == "where":
            _write_rect(rect, body)
        elif name == "quit":
            quit_.set()

    return act


def _write_rect(path: Path, body: dict[str, Any]) -> None:
    """The window's place on the screen, for the desktop connector: a window
    list doesn't have it (on Wayland an overlay isn't in one)."""
    try:
        place = {k: round(body[k]) for k in ("x", "y", "width", "height")}
        new = path.with_suffix(".tmp")
        new.write_text(json.dumps({**place, "screen": str(body.get("screen") or ""), "pid": os.getpid()}), encoding="utf-8")
        new.replace(path)  # never half-written
    except (KeyError, TypeError, ValueError, OSError):
        pass


def _follow(talk: Talk, quit_: threading.Event) -> None:
    """Later lines from pos, until it goes away."""
    for line in sys.stdin:
        try:
            body = json.loads(line)
        except ValueError:
            continue
        talk.model = body.get("model") or talk.model
        talk.permission_mode = body.get("permission_mode") or talk.permission_mode
        if isinstance(tid := body.get("thread_id"), str) and tid:
            if body.get("working"):
                threading.Thread(target=talk.follow, args=(tid,), daemon=True).start()
            elif tid != talk._thread:
                threading.Thread(target=talk.switch_session, args=(tid,), daemon=True).start()
        talk.update(
            open=talk.state()["open"] + 1,
            notice=body.get("notice") or "",
            model=talk.model or "",
            permission_mode=talk.permission_mode,
        )
    quit_.set()


def main() -> int:
    config = json.loads(sys.stdin.readline() or "{}")
    if not config.get("token"):
        print("error: start the bubble with `pos bubble`", flush=True)
        return 2
    quit_ = threading.Event()
    pos = Pos(config["url"], config["token"])
    speaker = Speaker(pos.url, pos.headers, lambda why: talk.update(notice=why))
    talk = Talk(
        pos,
        store=Path(config["store"]),
        model=config.get("model"),
        permission_mode=config.get("permission_mode") or "auto",
        notice=config.get("notice") or "",
        say=speaker.say,
        hush=speaker.stop,
    )
    if isinstance(tid := config.get("thread_id"), str) and tid:
        talk._thread = tid
        talk._save(thread_id=tid)
        if config.get("working"):
            talk.update(open=1)
    mic = Mic(talk.pos.url, talk.pos.headers, talk.update, talk.send, on_stop=talk.stop)
    talk.update(mic=mic.available)
    rect = Path(config["store"]).with_name("bubble-rect.json")
    server = views.ViewServer(talk.state, actions(talk, mic, quit_, rect, speaker.stop))
    shortcut = StopShortcut(lambda: threading.Thread(target=talk.stop_all, daemon=True).start())
    window = views.Window(server, views.candidates(os.environ))
    try:
        if why := window.open():
            print(f"error: {why}", flush=True)
            return 1
        print("ready", flush=True)
        if shortcut.open():
            talk.stop_keys = shortcut.keys
        if tid and config.get("working"):
            threading.Thread(target=talk.follow, args=(tid,), daemon=True).start()
        else:
            threading.Thread(target=talk.restore, daemon=True).start()
        threading.Thread(target=_follow, args=(talk, quit_), daemon=True).start()
        while not quit_.wait(0.5) and window.process and window.process.poll() is None:
            pass
        return 0
    finally:
        mic.stop()
        speaker.stop()
        shortcut.close()
        talk.close()
        window.close()
        server.close()
        rect.unlink(missing_ok=True)


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # the stdin reader may still be blocked
