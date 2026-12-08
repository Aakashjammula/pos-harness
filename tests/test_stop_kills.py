"""Stop kills a running command and what it started; file writes are all-or-nothing."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from pos import procs
from pos.sandbox import SandboxedShellBackend

# A parent that starts a child which would outlive it, then both sleep.
_SPAWNER = (
    "import subprocess, sys, time;"
    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
    "open(sys.argv[1], 'w').write(str(c.pid)); print('started', flush=True); time.sleep(60)"
)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child not yet reaped by its (also killed) parent is a zombie.
    try:
        return "Z" not in Path(f"/proc/{pid}/stat").read_text().split()[2]
    except OSError:
        return True


def test_stop_kills_the_command_and_its_children(tmp_path):
    pid_file = tmp_path / "child.pid"
    stop = threading.Event()
    threading.Timer(1.5, stop.set).start()
    started = time.monotonic()
    with pytest.raises(procs.Stopped) as caught:
        procs.run([sys.executable, "-c", _SPAWNER, str(pid_file)], cwd=str(tmp_path), env=dict(os.environ), timeout=60, stop=stop)
    assert time.monotonic() - started < 15  # not the full 60 s sleep
    assert "started" in caught.value.out  # what it printed before is kept
    child = int(pid_file.read_text())
    for _ in range(50):
        if not _alive(child):
            break
        time.sleep(0.1)
    assert not _alive(child)


def test_a_finished_command_is_unaffected(tmp_path):
    code, out, err = procs.run([sys.executable, "-c", "print('hi')"], cwd=str(tmp_path), env=dict(os.environ), timeout=30)
    assert (code, out.strip(), err) == (0, "hi", "")


def test_timeout_still_kills(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        procs.run([sys.executable, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), env=dict(os.environ), timeout=1)


def test_the_agent_is_told_its_command_was_stopped(tmp_path, monkeypatch):
    from pos import sandbox

    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(ok=False, reason="test"))
    stop = threading.Event()
    stop.set()
    b = SandboxedShellBackend(root_dir=str(tmp_path), virtual_mode=True, env=dict(os.environ), stop=stop)
    r = b._run([sys.executable, "-c", "import time; print('x', flush=True); time.sleep(30)"])
    assert r.exit_code == 130 and "the user pressed Stop" in r.output


def test_writes_replace_the_file_whole(tmp_path):
    b = SandboxedShellBackend(root_dir=str(tmp_path), virtual_mode=True, env={})
    assert b.write("/a.txt", "one\ntwo\n").error is None
    assert (tmp_path / "a.txt").read_bytes() == b"one\ntwo\n"  # LF kept, even on Windows
    r = b.edit("/a.txt", "two", "three")
    assert r.error is None and r.occurrences == 1
    assert (tmp_path / "a.txt").read_text() == "one\nthree\n"
    assert b.edit("/a.txt", "missing", "x").error
    assert b.edit("/nope.txt", "a", "b").error
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".pos-tmp")]  # no temp files left behind


def test_a_failed_write_leaves_the_old_file(tmp_path, monkeypatch):
    b = SandboxedShellBackend(root_dir=str(tmp_path), virtual_mode=True, env={})
    b.write("/a.txt", "old")

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    assert b.write("/a.txt", "new").error
    assert (tmp_path / "a.txt").read_text() == "old"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".pos-tmp")]


def test_a_read_only_file_fails_cleanly(tmp_path):
    # Windows refuses to replace a read-only file; the error should say so and
    # no temp file should be left behind.
    b = SandboxedShellBackend(root_dir=str(tmp_path), virtual_mode=True, env={})
    b.write("/ro.txt", "old")
    os.chmod(tmp_path / "ro.txt", 0o444)
    try:
        r = b.write("/ro.txt", "new")
        if r.error:
            assert "ro.txt" in r.error
            assert (tmp_path / "ro.txt").read_text() == "old"
    finally:
        os.chmod(tmp_path / "ro.txt", 0o644)
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".pos-tmp")]


def test_output_held_open_by_an_escaped_process_does_not_hang(tmp_path, monkeypatch):
    # Stand-in for a grandchild that escaped the kill and keeps the pipes open:
    # every bounded read times out, and an unbounded one would hang forever.
    real = subprocess.Popen.communicate

    def communicate(self, input=None, timeout=None):  # noqa: A002
        if timeout is None:
            raise AssertionError("read the output without a time limit")
        if getattr(self, "_killed_once", False):
            raise subprocess.TimeoutExpired(self.args, timeout)
        return real(self, input, timeout)

    def kill_tree(proc):
        proc._killed_once = True  # the tree "survives": reads keep timing out

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    monkeypatch.setattr(procs, "kill_tree", kill_tree)
    stop = threading.Event()
    stop.set()
    started = time.monotonic()
    with pytest.raises(procs.Stopped):
        procs.run([sys.executable, "-c", "import time; time.sleep(60)"], cwd=str(tmp_path), env=dict(os.environ), timeout=60, stop=stop)
    assert time.monotonic() - started < 20
