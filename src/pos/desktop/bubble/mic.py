"""The bubble's microphone: one spoken message at a time.

The system's recorder feeds pos's voice mode (/voice/session), which says
what it hears and when the speaker has finished. Only a message comes out of
it: an approval is always a click.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from typing import Any

_FRAME = 640  # 20 ms of 16 kHz, 16-bit, one channel: what /voice/session takes
_RECORDERS = (
    ("parec", "--raw", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=20"),
    ("arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", "16000", "-c", "1"),
)


def recorder() -> tuple[str, ...] | None:
    return next((r for r in _RECORDERS if shutil.which(r[0])), None)


class Mic:
    """Listens until the speaker finishes, then hands the text over."""

    def __init__(self, url: str, headers: dict[str, str], update: Callable[..., None], heard: Callable[[str], Any],
                 command: tuple[str, ...] | None = None) -> None:
        self._url = url.replace("http", "ws", 1) + "/voice/session"
        self._headers = {k: headers[k] for k in ("Cookie", "Origin")}
        self._update = update
        self._heard = heard
        self._command = command or recorder()
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None

    @property
    def available(self) -> bool:
        return self._command is not None

    def start(self) -> None:
        with self._lock:
            if self._stop is not None or not self._command:
                return
            stop = self._stop = threading.Event()
        self._update(voice="starting", heard="", error="")
        threading.Thread(target=self._listen, args=(stop,), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            if self._stop is not None:
                self._stop.set()

    def _listen(self, stop: threading.Event) -> None:
        text, error = "", ""
        try:
            text = self._session(stop)
        except Exception as e:  # noqa: BLE001 -- shown in the bubble
            error = str(e) if isinstance(e, RuntimeError) else "The microphone or pos's voice mode isn't working."
        with self._lock:
            self._stop = None
        self._update(voice="off", heard="", **({"error": error} if error else {}))
        if text and not stop.is_set():
            self._heard(text)

    def _session(self, stop: threading.Event) -> str:
        from websockets.sync.client import connect

        origin = self._headers["Origin"]
        with connect(self._url, origin=origin, additional_headers={"Cookie": self._headers["Cookie"]}, proxy=None) as ws:
            ws.send(json.dumps({"type": "start"}))
            record: subprocess.Popen | None = None
            try:
                while not stop.is_set():
                    try:
                        event = json.loads(ws.recv(timeout=0.1))
                    except TimeoutError:
                        if record and record.poll() is not None:
                            raise RuntimeError("The microphone stopped working.") from None
                        continue
                    kind = event.get("type")
                    if kind == "ready" and record is None:
                        record = subprocess.Popen(self._command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                        threading.Thread(target=self._feed, args=(record, ws), daemon=True).start()
                        self._update(voice="listening")
                    elif kind in ("partial", "segment"):
                        self._update(heard=str(event.get("text") or ""))
                    elif kind == "turn":
                        return str(event.get("text") or "")
                    elif kind == "command":  # "stop", said on its own
                        return ""
                    elif kind == "error":
                        raise RuntimeError(str(event.get("message") or "Voice mode isn't working."))
                return ""
            finally:
                if record:
                    record.kill()
                    record.wait()

    @staticmethod
    def _feed(record: subprocess.Popen, ws: Any) -> None:
        try:
            while frame := record.stdout.read(_FRAME):
                ws.send(frame[: len(frame) // 2 * 2])
        except Exception:  # noqa: BLE001 -- the session closed; _session reports real failures
            pass
