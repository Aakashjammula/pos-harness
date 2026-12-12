"""Background shell and dev-server process runner.

Allows the agent to start long-running commands (dev servers, file watchers,
log tailers) in the background, inspect their live output, and stop them
cleanly. Each task runs in its own process group so stopping it terminates
the entire process tree, matching ``pos.procs`` conventions.

Tasks are scoped by ``thread_id`` so one chat session can never inspect or
stop another session's background processes.
"""

from __future__ import annotations

import atexit
from collections import deque
from dataclasses import dataclass, field
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any
import uuid

from langchain_core.tools import BaseTool, StructuredTool

from pos import winshell

IS_WINDOWS = sys.platform == "win32"
MAX_CONCURRENT_PER_THREAD = 5
MAX_OUTPUT_LINES = 500
STOP_GRACE_SECONDS = 2.0


class BackgroundProcessError(RuntimeError):
    """Raised when a background process request cannot be fulfilled."""


@dataclass
class _BackgroundTask:
    task_id: str
    thread_id: str
    name: str
    command: str
    folder: str
    proc: subprocess.Popen[str]
    pid: int
    started_at: float
    output_lines: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_OUTPUT_LINES))
    output_lock: threading.Lock = field(default_factory=threading.Lock)
    reader_thread: threading.Thread | None = None

    def poll(self) -> int | None:
        return self.proc.poll()

    def is_running(self) -> bool:
        return self.proc.poll() is None

    def append_line(self, line: str) -> None:
        with self.output_lock:
            self.output_lines.append(line)

    def tail(self, n: int = 50) -> str:
        if n <= 0:
            return ""
        with self.output_lock:
            lines = list(self.output_lines)[-n:]
        return "\n".join(lines)

    def to_status_dict(self, tail_lines: int = 50) -> dict[str, Any]:
        exit_code = self.poll()
        return {
            "task_id": self.task_id,
            "name": self.name,
            "pid": self.pid,
            "running": exit_code is None,
            "exit_code": exit_code,
            "output": self.tail(tail_lines),
        }

    def to_summary_dict(self) -> dict[str, Any]:
        exit_code = self.poll()
        return {
            "task_id": self.task_id,
            "thread_id": self.thread_id,
            "name": self.name,
            "command": self.command,
            "pid": self.pid,
            "running": exit_code is None,
            "exit_code": exit_code,
            "started_at": self.started_at,
        }


def _reader_loop(task: _BackgroundTask) -> None:
    stream = task.proc.stdout
    if stream is None:
        return
    try:
        for line in stream:
            task.append_line(line.rstrip("\r\n"))
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _kill_process_group(proc: subprocess.Popen[str], grace: float = STOP_GRACE_SECONDS) -> None:
    """Terminate ``proc`` and its entire process group (SIGTERM -> SIGKILL)."""
    if IS_WINDOWS:
        winshell.kill_tree(proc.pid)
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        return

    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        return

    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass

    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass

    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _terminate_task(task: _BackgroundTask, grace: float = STOP_GRACE_SECONDS) -> None:
    if task.is_running():
        _kill_process_group(task.proc, grace=grace)
    if task.reader_thread is not None and task.reader_thread.is_alive():
        task.reader_thread.join(timeout=1.0)
        if task.reader_thread.is_alive() and not IS_WINDOWS and task.proc.stdout is not None:
            try:
                task.proc.stdout.close()
            except OSError:
                pass
            task.reader_thread.join(timeout=0.5)


class BackgroundProcessManager:
    """Thread-safe registry of background shell processes scoped by ``thread_id``."""

    def __init__(
        self,
        *,
        max_per_thread: int = MAX_CONCURRENT_PER_THREAD,
        max_output_lines: int = MAX_OUTPUT_LINES,
        stop_grace: float = STOP_GRACE_SECONDS,
    ) -> None:
        self._lock = threading.RLock()
        self._tasks: dict[str, _BackgroundTask] = {}
        self.max_per_thread = max_per_thread
        self.max_output_lines = max_output_lines
        self.stop_grace = stop_grace

    def start(
        self,
        command: str,
        *,
        folder: str,
        thread_id: str,
        name: str = "",
        startup_wait: float = 0.5,
    ) -> dict[str, Any]:
        """Start a command in its own process group and wait briefly for immediate crashes."""
        if not command or not isinstance(command, str) or not command.strip():
            raise ValueError("command must be a non-empty string")
        if not thread_id or not isinstance(thread_id, str):
            raise ValueError("thread_id must be a non-empty string")
        cwd = Path(folder)
        if not cwd.is_dir():
            raise ValueError(f"folder does not exist or is not a directory: {folder}")

        with self._lock:
            running_count = sum(
                1 for t in self._tasks.values() if t.thread_id == thread_id and t.is_running()
            )
            if running_count >= self.max_per_thread:
                raise BackgroundProcessError(
                    f"Maximum concurrent background tasks ({self.max_per_thread}) reached for this session. "
                    "Stop a running task before starting another."
                )

            task_id = uuid.uuid4().hex[:8]
            while task_id in self._tasks:
                task_id = uuid.uuid4().hex[:8]

            display_name = name.strip() or command.strip()[:40]

            if IS_WINDOWS:
                args: list[str] | str = winshell.argv(command)
                popen_kwargs: dict[str, Any] = {
                    "shell": isinstance(args, str),
                    "creationflags": (
                        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    ),
                }
            else:
                args = command
                popen_kwargs = {
                    "shell": True,
                    "start_new_session": True,
                }

            proc = subprocess.Popen(  # noqa: S602 -- running the agent's command is the point
                args,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **popen_kwargs,
            )

            task = _BackgroundTask(
                task_id=task_id,
                thread_id=thread_id,
                name=display_name,
                command=command,
                folder=str(cwd),
                proc=proc,
                pid=proc.pid,
                started_at=time.time(),
                output_lines=deque(maxlen=self.max_output_lines),
            )
            reader = threading.Thread(
                target=_reader_loop,
                args=(task,),
                name=f"pos-bg-{task_id}",
                daemon=True,
            )
            task.reader_thread = reader
            self._tasks[task_id] = task
            reader.start()

        wait_s = max(0.0, float(startup_wait))
        if wait_s > 0:
            try:
                proc.wait(timeout=wait_s)
            except subprocess.TimeoutExpired:
                pass

        if not task.is_running() and task.reader_thread is not None:
            task.reader_thread.join(timeout=0.5)

        return task.to_status_dict(tail_lines=50)

    def _get_for_thread(self, task_id: str, thread_id: str) -> _BackgroundTask:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            raise KeyError(f"Unknown background task: {task_id}")
        if task.thread_id != thread_id:
            raise PermissionError(f"Task '{task_id}' does not belong to this session.")
        return task

    def status(self, task_id: str, *, thread_id: str, tail_lines: int = 50) -> dict[str, Any]:
        """Return running state, exit code, and last ``tail_lines`` of output."""
        task = self._get_for_thread(task_id, thread_id)
        if not task.is_running() and task.reader_thread is not None and task.reader_thread.is_alive():
            task.reader_thread.join(timeout=0.2)
        return task.to_status_dict(tail_lines=tail_lines)

    def stop(self, task_id: str, *, thread_id: str, tail_lines: int = 50) -> dict[str, Any]:
        """Terminate the task's process group cleanly and return final status + tail output."""
        task = self._get_for_thread(task_id, thread_id)
        _terminate_task(task, grace=self.stop_grace)
        return task.to_status_dict(tail_lines=tail_lines)

    def stop_thread(self, thread_id: str) -> int:
        """Stop all running tasks for ``thread_id`` and remove its tasks from the registry."""
        with self._lock:
            targets = [t for t in self._tasks.values() if t.thread_id == thread_id]
            for t in targets:
                self._tasks.pop(t.task_id, None)
        stopped = 0
        for task in targets:
            was_running = task.is_running()
            _terminate_task(task, grace=self.stop_grace)
            if was_running:
                stopped += 1
        return stopped

    def stop_all(self) -> int:
        """Stop all running tasks across all threads and clear the registry."""
        with self._lock:
            targets = list(self._tasks.values())
            self._tasks.clear()
        stopped = 0
        for task in targets:
            was_running = task.is_running()
            _terminate_task(task, grace=self.stop_grace)
            if was_running:
                stopped += 1
        return stopped

    def list_tasks(self, thread_id: str | None = None) -> list[dict[str, Any]]:
        """List registered background tasks, optionally filtered by ``thread_id``."""
        with self._lock:
            tasks = [
                t for t in self._tasks.values()
                if thread_id is None or t.thread_id == thread_id
            ]
        return [t.to_summary_dict() for t in tasks]


manager = BackgroundProcessManager()
atexit.register(manager.stop_all)


def _format_status(info: dict[str, Any]) -> str:
    state = "running" if info["running"] else f"exited (code {info['exit_code']})"
    output = info["output"] or "<no output>"
    return (
        f"task_id: {info['task_id']}\n"
        f"name: {info['name']}\n"
        f"pid: {info['pid']}\n"
        f"status: {state}\n"
        f"output:\n{output}"
    )


def make_background_tools(
    folder: str,
    thread_id: str,
    *,
    mgr: BackgroundProcessManager | None = None,
) -> list[BaseTool]:
    """Build LangChain tools for managing background commands in ``folder`` for ``thread_id``."""
    active_mgr = manager if mgr is None else mgr

    def start_background_command(command: str, name: str = "") -> str:
        """Start a long-running shell command (e.g., dev server, watcher) in the background.

        Returns the task_id, pid, running status, and any initial output.
        """
        try:
            info = active_mgr.start(command, folder=folder, thread_id=thread_id, name=name)
            return _format_status(info)
        except (BackgroundProcessError, ValueError, OSError) as exc:
            return f"Error starting background command: {exc}"

    def check_background_command(task_id: str, tail_lines: int = 50) -> str:
        """Check whether a background command is still running and read its recent output."""
        try:
            info = active_mgr.status(task_id, thread_id=thread_id, tail_lines=tail_lines)
            return _format_status(info)
        except (KeyError, PermissionError, ValueError) as exc:
            return f"Error checking background command: {exc}"

    def stop_background_command(task_id: str) -> str:
        """Stop a running background command and its child processes cleanly."""
        try:
            info = active_mgr.stop(task_id, thread_id=thread_id)
            return _format_status(info)
        except (KeyError, PermissionError, ValueError) as exc:
            return f"Error stopping background command: {exc}"

    return [
        StructuredTool.from_function(start_background_command, name="start_background_command"),
        StructuredTool.from_function(check_background_command, name="check_background_command"),
        StructuredTool.from_function(stop_background_command, name="stop_background_command"),
    ]
