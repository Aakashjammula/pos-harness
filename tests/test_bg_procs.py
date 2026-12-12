"""Unit tests for the background shell / dev-server runner (pos.bg_procs)."""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

from langchain_core.tools import BaseTool
import pytest

from pos.bg_procs import (
    MAX_CONCURRENT_PER_THREAD,
    MAX_OUTPUT_LINES,
    BackgroundProcessError,
    BackgroundProcessManager,
    make_background_tools,
    manager,
)


def _alive(pid: int) -> bool:
    """Return True if process ``pid`` is still alive (not dead or zombie)."""
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return "Z" not in Path(f"/proc/{pid}/stat").read_text().split()[2]
    except OSError:
        return True


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _py_cmd(code: str) -> str:
    if sys.platform == "win32":
        return subprocess.list2cmdline([sys.executable, "-u", "-c", code])
    return f"{shlex.quote(sys.executable)} -u -c {shlex.quote(code)}"


@pytest.fixture
def mgr() -> BackgroundProcessManager:
    instance = BackgroundProcessManager()
    try:
        yield instance
    finally:
        instance.stop_all()


def test_module_singleton_and_tool_factory(tmp_path: Path) -> None:
    assert isinstance(manager, BackgroundProcessManager)
    tools = make_background_tools(str(tmp_path), "thread-singleton-check")
    assert len(tools) == 3
    assert all(isinstance(t, BaseTool) for t in tools)
    assert [t.name for t in tools] == [
        "start_background_command",
        "check_background_command",
        "stop_background_command",
    ]


def test_tools_start_check_live_output_and_stop(tmp_path: Path, mgr: BackgroundProcessManager) -> None:
    tools = {t.name: t for t in make_background_tools(str(tmp_path), "thread-live", mgr=mgr)}
    start_tool = tools["start_background_command"]
    check_tool = tools["check_background_command"]
    stop_tool = tools["stop_background_command"]

    # Short-lived loop that prints ticks continuously to stdout/stderr.
    loop_code = (
        "import sys, time; "
        "print('server-ready', flush=True); "
        "i = 0\n"
        "while True:\n"
        "    i += 1\n"
        "    print(f'tick-{i}', flush=True)\n"
        "    time.sleep(0.08)\n"
    )
    started = start_tool.invoke({"command": _py_cmd(loop_code), "name": "dev-loop"})
    assert "status: running" in started
    assert "server-ready" in started

    # Extract task_id and pid from tool output.
    lines = dict(line.split(": ", 1) for line in started.splitlines()[:4])
    task_id = lines["task_id"]
    pid = int(lines["pid"])
    assert _alive(pid)

    # Wait briefly and read live output via check_background_command.
    time.sleep(0.25)
    checked = check_tool.invoke({"task_id": task_id, "tail_lines": 20})
    assert "status: running" in checked
    assert "tick-" in checked

    # Stop cleanly and verify process exits.
    stopped = stop_tool.invoke({"task_id": task_id})
    assert "status: exited" in stopped
    assert _wait_dead(pid)


def test_immediate_crash_caught_during_startup_wait(tmp_path: Path, mgr: BackgroundProcessManager) -> None:
    crash_code = "import sys; sys.stderr.write('boom-error\\n'); sys.exit(42)"
    info = mgr.start(_py_cmd(crash_code), folder=str(tmp_path), thread_id="t-crash", startup_wait=0.5)
    assert info["running"] is False
    assert info["exit_code"] == 42
    assert "boom-error" in info["output"]


def test_stop_kills_child_processes_in_group(tmp_path: Path, mgr: BackgroundProcessManager) -> None:
    pid_file = tmp_path / "child.pid"
    script = tmp_path / "spawner.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(c.pid))\n"
        "print('spawned', flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    cmd = (
        subprocess.list2cmdline([sys.executable, "-u", str(script)])
        if sys.platform == "win32"
        else f"{shlex.quote(sys.executable)} -u {shlex.quote(str(script))}"
    )
    info = mgr.start(cmd, folder=str(tmp_path), thread_id="t-group", startup_wait=0.4)
    assert info["running"] is True

    # Wait until child pid file is written.
    deadline = time.monotonic() + 3.0
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid_file.exists()
    child_pid = int(pid_file.read_text().strip())
    assert _alive(child_pid)

    final = mgr.stop(info["task_id"], thread_id="t-group")
    assert final["running"] is False
    assert _wait_dead(info["pid"])
    assert _wait_dead(child_pid)


def test_output_ring_buffer_caps_at_500_lines(tmp_path: Path, mgr: BackgroundProcessManager) -> None:
    spam_code = "for i in range(700): print(f'line-{i}')"
    info = mgr.start(_py_cmd(spam_code), folder=str(tmp_path), thread_id="t-ring", startup_wait=1.0)
    assert info["running"] is False
    assert info["exit_code"] == 0

    full = mgr.status(info["task_id"], thread_id="t-ring", tail_lines=1000)
    out_lines = full["output"].splitlines()
    assert len(out_lines) == MAX_OUTPUT_LINES
    assert out_lines[0] == f"line-{700 - MAX_OUTPUT_LINES}"
    assert out_lines[-1] == "line-699"

    tail_5 = mgr.status(info["task_id"], thread_id="t-ring", tail_lines=5)
    assert tail_5["output"].splitlines() == [f"line-{i}" for i in range(695, 700)]


def test_max_concurrent_cap_per_thread(tmp_path: Path, mgr: BackgroundProcessManager) -> None:
    sleeper = _py_cmd("import time; time.sleep(60)")
    started_ids: list[str] = []

    for idx in range(MAX_CONCURRENT_PER_THREAD):
        info = mgr.start(sleeper, folder=str(tmp_path), thread_id="t-cap", name=f"job-{idx}", startup_wait=0.05)
        assert info["running"] is True
        started_ids.append(info["task_id"])

    # 6th concurrent task in the same thread must fail cleanly.
    with pytest.raises(BackgroundProcessError, match="Maximum concurrent background tasks"):
        mgr.start(sleeper, folder=str(tmp_path), thread_id="t-cap", startup_wait=0.05)

    # Tool wrapper should also surface a clean error string.
    tools = {t.name: t for t in make_background_tools(str(tmp_path), "t-cap", mgr=mgr)}
    err_msg = tools["start_background_command"].invoke({"command": sleeper})
    assert "Error starting background command" in err_msg
    assert "Maximum concurrent" in err_msg

    # Another thread is unaffected by t-cap's limit.
    other = mgr.start(sleeper, folder=str(tmp_path), thread_id="t-other", startup_wait=0.05)
    assert other["running"] is True

    # Stopping one task in t-cap frees a slot.
    mgr.stop(started_ids[0], thread_id="t-cap")
    replacement = mgr.start(sleeper, folder=str(tmp_path), thread_id="t-cap", startup_wait=0.05)
    assert replacement["running"] is True


def test_cross_thread_isolation(tmp_path: Path, mgr: BackgroundProcessManager) -> None:
    sleeper = _py_cmd("import time; print('secret-log', flush=True); time.sleep(60)")
    info = mgr.start(sleeper, folder=str(tmp_path), thread_id="thread-a", startup_wait=0.2)
    task_id = info["task_id"]

    # Direct manager calls from thread-b must be rejected.
    with pytest.raises(PermissionError):
        mgr.status(task_id, thread_id="thread-b")
    with pytest.raises(PermissionError):
        mgr.stop(task_id, thread_id="thread-b")

    # Tool calls scoped to thread-b must also reject without stopping thread-a's task.
    tools_b = {t.name: t for t in make_background_tools(str(tmp_path), "thread-b", mgr=mgr)}
    check_err = tools_b["check_background_command"].invoke({"task_id": task_id})
    assert "Error checking background command" in check_err
    assert "secret-log" not in check_err

    stop_err = tools_b["stop_background_command"].invoke({"task_id": task_id})
    assert "Error stopping background command" in stop_err

    # Task is still alive for thread-a.
    st_a = mgr.status(task_id, thread_id="thread-a")
    assert st_a["running"] is True
    assert "secret-log" in st_a["output"]


def test_list_tasks_and_stop_thread_and_stop_all(tmp_path: Path, mgr: BackgroundProcessManager) -> None:
    sleeper = _py_cmd("import time; time.sleep(60)")
    t1 = mgr.start(sleeper, folder=str(tmp_path), thread_id="t1", name="svc-1", startup_wait=0.05)
    t2 = mgr.start(sleeper, folder=str(tmp_path), thread_id="t2", name="svc-2", startup_wait=0.05)
    t3 = mgr.start(sleeper, folder=str(tmp_path), thread_id="t2", name="svc-3", startup_wait=0.05)

    assert len(mgr.list_tasks()) == 3
    assert [t["task_id"] for t in mgr.list_tasks("t1")] == [t1["task_id"]]
    assert len(mgr.list_tasks("t2")) == 2

    # stop_thread("t1") stops only t1 and leaves t2's tasks running.
    stopped_t1 = mgr.stop_thread("t1")
    assert stopped_t1 == 1
    assert _wait_dead(t1["pid"])
    assert mgr.list_tasks("t1") == []
    assert _alive(t2["pid"]) and _alive(t3["pid"])

    # stop_all() stops all remaining tasks and clears the registry.
    stopped_all = mgr.stop_all()
    assert stopped_all == 2
    assert _wait_dead(t2["pid"])
    assert _wait_dead(t3["pid"])
    assert mgr.list_tasks() == []
