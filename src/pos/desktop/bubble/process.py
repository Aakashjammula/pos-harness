"""Starting and stopping the bubble, from pos's side."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from pos.desktop.bubble import views

logger = logging.getLogger(__name__)

_START_TIMEOUT = 30.0


class BubbleError(Exception):
    """Why the bubble can't be shown, in words for the user."""


def unavailable() -> str | None:
    """Why there can't be a bubble here, or None when there can."""
    if sys.platform != "linux":
        return "the bubble works on Linux only"
    if Path("/.dockerenv").exists():
        return "not possible in Docker: a container can't open a window on your desktop"
    if not os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        return "no desktop session found; start pos from your desktop"
    if not views.candidates(os.environ, gtk=_gtk_once):
        return views.INSTALL_HINT
    return None


_gtk: dict[str, bool] = {}


def _gtk_once() -> bool:
    if "found" not in _gtk:
        _gtk["found"] = views._has_gtk()
    return _gtk["found"]


class Bubble:
    """The one bubble this pos has."""

    def __init__(self, command: tuple[str, ...] = (sys.executable, "-m", "pos.desktop.bubble")) -> None:
        self._command = command
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._stopped = False

    @property
    def closed(self) -> bool:
        """Closed by the user (its ×, or `pos bubble --stop`): it stays so
        until there is something new to show."""
        return self._stopped or (self._process is not None and not self.running)

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _tell(self, message: dict) -> None:
        self._process.stdin.write(json.dumps(message) + "\n")
        self._process.stdin.flush()

    def start(self, config: dict) -> None:
        """Opens the bubble, or opens it up again if it is already there."""
        with self._lock:
            self._stopped = False
            if self.running:
                try:
                    self._tell({k: v for k, v in config.items() if k in ("model", "permission_mode", "notice", "thread_id", "working")})
                    return
                except OSError:  # it was just closing
                    self._end()
            if reason := unavailable():
                raise BubbleError(reason)
            package_root = str(Path(__file__).resolve().parents[3])
            self._process = subprocess.Popen(
                self._command,
                env={**views.window_env(os.environ), "PYTHONPATH": package_root},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None, text=True, encoding="utf-8",
                start_new_session=True,  # Ctrl+C in pos's terminal reaches it as a closed stdin
            )
            timer = threading.Timer(_START_TIMEOUT, self._process.kill)
            timer.start()
            try:
                self._tell(config)
                answer = self._process.stdout.readline().strip()
            except OSError:
                answer = ""
            finally:
                timer.cancel()
            if answer != "ready":
                self._end()
                raise BubbleError(answer.removeprefix("error: ") or "the bubble didn't start")

    def stop(self, by_user: bool = True) -> bool:
        """Closes the bubble. `by_user=False` is pos hiding it by itself (the
        user came back to the page, or left desktop mode): that isn't the user
        closing it, so it opens again the next time they leave the page."""
        with self._lock:
            was = self.running
            # One the user already closed with its × stays closed, whoever ends it.
            if by_user or not was:
                self._stopped = self._stopped or self._process is not None
            self._end()
            return was

    def _end(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdout.close()


bubble = Bubble()
