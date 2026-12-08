"""Running the agent's shell commands so that Stop can end them.

A command runs in its own process group (its own session on Linux/macOS),
so stopping it ends everything it started -- a dev server, a test runner's
workers -- not just the shell. On Windows, `taskkill /T` does the same by
walking the process tree.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

IS_WINDOWS = sys.platform == "win32"
_POLL = 0.2  # how often a running command checks whether Stop was pressed
_GRACE = 2.0  # SIGTERM, then this long before SIGKILL


class Stopped(Exception):
    """The user pressed Stop; the command and everything it started are gone.

    Attributes:
        out, err: What it had printed before it was stopped.
    """

    def __init__(self, out: str, err: str) -> None:
        super().__init__("stopped by the user")
        self.out, self.err = out, err


def kill_tree(proc: subprocess.Popen) -> None:
    """Ends `proc` and every process it started."""
    if IS_WINDOWS:
        from pos import winshell

        winshell.kill_tree(proc.pid)
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)  # a chance to clean up first
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=_GRACE)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run(
    args: list[str] | str,
    *,
    cwd: str,
    env: dict[str, str],
    timeout: float,
    stop: threading.Event | None = None,
) -> tuple[int, str, str]:
    """Runs a command; returns (exit code, stdout, stderr).

    A string runs through the system shell, a list runs as is.

    Raises:
        subprocess.TimeoutExpired: After killing it, when it ran past `timeout`.
        Stopped: After killing it, when `stop` was set while it ran.
    """
    proc = subprocess.Popen(  # noqa: S602 -- running the model's command is the point
        args,
        shell=isinstance(args, str),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        **({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if IS_WINDOWS else {"start_new_session": True}),
    )
    deadline = time.monotonic() + timeout
    while True:
        try:
            # Called again after a timeout, communicate() keeps what it has
            # read so far, so polling loses no output.
            out, err = proc.communicate(timeout=min(_POLL, max(deadline - time.monotonic(), 0.01)))
            return proc.returncode, out or "", err or ""
        except subprocess.TimeoutExpired:
            stopped = stop is not None and stop.is_set()
            if not stopped and time.monotonic() < deadline:
                continue
            kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                # Something that escaped the kill (a grandchild in its own
                # session) still holds the pipes, so they may never reach
                # end-of-file. Reading on would hang the agent forever: give
                # up on the output instead and only make sure the shell is gone.
                proc.kill()
                out, err = "", ""
                if not IS_WINDOWS:
                    # On Windows the reader threads hold these files' locks,
                    # so closing them could block; they die with the process.
                    for pipe in (proc.stdout, proc.stderr):
                        try:
                            if pipe is not None:
                                pipe.close()
                        except OSError:
                            pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            if stopped:
                raise Stopped(out or "", err or "") from None
            raise
