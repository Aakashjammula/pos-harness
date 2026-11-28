"""Each turn snapshots the folder, so its changes can be undone."""

from __future__ import annotations

from pathlib import Path

import pytest

from pos import snapshots


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snapshots")
    return tmp_path / "snapshots"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.py").write_text("one\n")
    (root / ".env").write_text("KEY=1\n")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "big.js").write_text("x")
    return root


def test_restore_undoes_edits_new_files_and_deletes(store, folder):
    sha = snapshots.take(folder, "chat-1")
    (folder / "a.py").write_text("two\n")
    (folder / "new.py").write_text("made by the agent\n")
    (folder / "sub").mkdir()
    (folder / "sub" / "x.txt").write_text("x\n")
    snapshots.restore(folder, "chat-1", sha)
    assert (folder / "a.py").read_text() == "one\n"
    assert not (folder / "new.py").exists()
    assert not (folder / "sub").exists()


def test_deleted_files_come_back(store, folder):
    sha = snapshots.take(folder, "chat-1")
    (folder / "a.py").unlink()
    snapshots.restore(folder, "chat-1", sha)
    assert (folder / "a.py").read_text() == "one\n"


def test_secrets_and_dependencies_are_left_alone(store, folder):
    sha = snapshots.take(folder, "chat-1")
    (folder / ".env").write_text("KEY=2\n")
    (folder / "node_modules" / "big.js").write_text("y")
    snapshots.restore(folder, "chat-1", sha)
    assert (folder / ".env").read_text() == "KEY=2\n"  # never stored, never touched
    assert (folder / "node_modules" / "big.js").read_text() == "y"


def test_the_projects_own_git_is_untouched(store, folder):
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    sha = snapshots.take(folder, "chat-1")
    (folder / "a.py").write_text("two\n")
    snapshots.restore(folder, "chat-1", sha)
    out = subprocess.run(["git", "status", "--porcelain"], cwd=folder, capture_output=True, text=True).stdout
    assert "a.py" in out and (folder / "a.py").read_text() == "one\n"  # still just untracked to the project
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True, text=True)
    assert head.returncode != 0  # the project's repo got no commits from us


def test_unknown_snapshot_is_refused(store, folder):
    snapshots.take(folder, "chat-1")
    with pytest.raises(snapshots.SnapshotError):
        snapshots.restore(folder, "chat-1", "0" * 40)


def test_users_global_git_config_cannot_break_or_hook_snapshots(store, folder, tmp_path, monkeypatch):
    home = tmp_path / "home"
    hooks = home / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "post-commit").write_text(f"#!/bin/sh\ntouch {tmp_path}/hook-ran\n")
    (hooks / "post-commit").chmod(0o755)
    (home / ".gitconfig").write_text(f"[commit]\n\tgpgsign = true\n[core]\n\thooksPath = {hooks}\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    sha = snapshots.take(folder, "chat-1")
    assert len(sha) == 40
    assert not (tmp_path / "hook-ran").exists()


def test_exclude_file_is_restored_if_missing(store, folder):
    snapshots.take(folder, "chat-1")
    (store / "chat-1.git" / "info" / "exclude").unlink()
    snapshots.take(folder, "chat-1")
    out = snapshots._git(folder, "chat-1", "ls-files")
    assert ".env" not in out.split()


def test_a_stale_lock_doesnt_disable_undo_for_good(store, folder):
    snapshots.take(folder, "chat-1")
    (store / "chat-1.git" / "index.lock").write_text("")
    assert len(snapshots.take(folder, "chat-1")) == 40
