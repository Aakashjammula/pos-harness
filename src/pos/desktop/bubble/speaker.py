"""The bubble's voice: reads a reply out loud with pos's own read-aloud model."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from typing import Any

MAX_SPOKEN = 700  # characters: the rest can be read
_PLAYERS = (
    ("paplay", "--raw", "--format=s16le", "--channels=1", "--rate={rate}"),
    ("pw-cat", "-p", "--raw", "--format=s16", "--channels=1", "--rate={rate}", "-"),
    ("aplay", "-q", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", "{rate}"),
)


def player() -> tuple[str, ...] | None:
    return next((p for p in _PLAYERS if shutil.which(p[0])), None)


def shorten(text: str) -> str:
    """The start of a long reply, up to the end of a sentence."""
    text = " ".join(text.split())
    if len(text) <= MAX_SPOKEN:
        return text
    cut = text[:MAX_SPOKEN]
    end = max(cut.rfind(mark) for mark in (". ", "! ", "? "))
    return cut[: end + 1] if end > MAX_SPOKEN // 3 else cut.rsplit(" ", 1)[0]


class Speaker:
    """Says one thing at a time; something new, or stop(), ends what is being said."""

    def __init__(self, url: str, headers: dict[str, str], failed: Callable[[str], Any], command: tuple[str, ...] | None = None) -> None:
        self._url = url.replace("http", "ws", 1) + "/tts/stream"
        self._headers = {k: headers[k] for k in ("Cookie", "Origin")}
        self._failed = failed
        self._command = command or player()
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def say(self, text: str) -> None:
        self.stop()
        if not (text := shorten(text)):
            return
        if not self._command:
            self._failed("Replies can't be read out: no audio player (paplay, pw-cat or aplay) was found.")
            return
        with self._lock:
            stop = self._stop = threading.Event()
        threading.Thread(target=self._say, args=(text, stop), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()

    def _say(self, text: str, stop: threading.Event) -> None:
        try:
            self._stream(text, stop)
        except Exception as e:  # noqa: BLE001 -- shown in the bubble
            if not stop.is_set():
                self._failed(str(e) if isinstance(e, RuntimeError) else "The reply couldn't be read out. See Settings → Voice.")

    def _stream(self, text: str, stop: threading.Event) -> None:
        from websockets.sync.client import connect

        play: subprocess.Popen | None = None
        with connect(self._url, origin=self._headers["Origin"], additional_headers={"Cookie": self._headers["Cookie"]}, proxy=None) as ws:
            try:
                for message in ({"type": "start"}, {"type": "text", "text": text}, {"type": "end"}):
                    ws.send(json.dumps(message))
                while not stop.is_set():
                    try:
                        got = ws.recv(timeout=0.1)
                    except TimeoutError:
                        continue
                    if isinstance(got, bytes):
                        if play and play.stdin:
                            play.stdin.write(got)
                            play.stdin.flush()
                        continue
                    event = json.loads(got)
                    if event.get("type") == "meta":
                        command = [part.format(rate=int(event["sample_rate"])) for part in self._command or ()]
                        play = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    elif event.get("type") == "error":
                        raise RuntimeError(f"The reply couldn't be read out: {event.get('error')}")
                    elif event.get("type") == "done":
                        break
                if play and play.stdin and not stop.is_set():
                    play.stdin.close()
                    while play.poll() is None and not stop.wait(0.05):
                        pass  # what is left is still being heard
            finally:
                if play:
                    play.kill()
                    play.wait()
