"""Snapshots of a chat's folder before each turn, so a turn can be undone.

Each chat gets its own hidden git repository under the app's data folder
(never the project's own `.git`), with the open folder as its work tree.
Before a turn, everything in the folder is committed; undoing a turn puts
the folder back to that commit -- edited files restored, deleted files
back, files the agent created removed.

Left out, and so never stored or touched: secrets (`.env` and friends),
dependency and build folders, and whatever the project's `.gitignore`
ignores.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path

from pos import db

logger = logging.getLogger(__name__)

# Where the per-chat repositories live; None = beside the app database.
STORE: Path | None = None
_TIMEOUT = 30
_EXCLUDE = """\
.env
.env.*
*.pem
*.key
id_rsa*
id_ed25519*
.ssh/
.netrc
credentials.json
node_modules/
.venv/
venv/
__pycache__/
.next/
dist/
build/
target/
.DS_Store
"""


class SnapshotError(Exception):
    """A snapshot couldn't be taken or restored."""


def _repo(thread_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", thread_id):
        raise SnapshotError("bad chat id")
    return (STORE or db.DB_DIR / "snapshots") / f"{thread_id}.git"


def _git(folder: Path, thread_id: str, *args: str) -> str:
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_DIR": str(_repo(thread_id)),
        "GIT_WORK_TREE": str(folder),
        # The user's own git settings stay out: commit signing would make
        # every snapshot fail, and global hooks would run on each one.
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    cmd = [
        "git",
        "-c", "user.name=pos", "-c", "user.email=pos@localhost",
        "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}",
        *args,
    ]
    try:
        done = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, text=True, timeout=_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SnapshotError(str(e)) from e
    if done.returncode != 0:
        raise SnapshotError(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout.strip()


def take(folder: str | Path, thread_id: str) -> str:
    """Commits the folder as it is now; returns the snapshot's id."""
    folder = Path(folder)
    repo = _repo(thread_id)
    try:
        if not repo.exists():
            repo.parent.mkdir(parents=True, exist_ok=True)
            _git(folder, thread_id, "init", "-q")
        # Checked every time, before anything is added: without it, secrets
        # and dependency folders would be stored.
        exclude = repo / "info" / "exclude"
        if not exclude.is_file() or exclude.read_text() != _EXCLUDE:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text(_EXCLUDE)
        # Left by a git that was killed (timeout); it would block every
        # later snapshot. Only this app uses this repository.
        (repo / "index.lock").unlink(missing_ok=True)
    except OSError as e:
        raise SnapshotError(str(e)) from e
    _git(folder, thread_id, "add", "-A")
    _git(folder, thread_id, "commit", "-q", "--allow-empty", "--no-verify", "-m", "before turn")
    return _git(folder, thread_id, "rev-parse", "HEAD")


def restore(folder: str | Path, thread_id: str, sha: str) -> None:
    """Puts the folder back exactly as it was in snapshot `sha`."""
    folder = Path(folder)
    if not re.fullmatch(r"[0-9a-f]{7,64}", sha) or not _repo(thread_id).exists():
        raise SnapshotError("unknown snapshot")
    try:
        _git(folder, thread_id, "cat-file", "-e", f"{sha}^{{commit}}")
    except SnapshotError as e:
        raise SnapshotError("unknown snapshot") from e
    (_repo(thread_id) / "index.lock").unlink(missing_ok=True)
    # Stage what's there now, so files created since are known and removed.
    _git(folder, thread_id, "add", "-A")
    _git(folder, thread_id, "read-tree", "-u", "--reset", sha)
    _git(folder, thread_id, "clean", "-fdq")  # emptied folders; ignored files stay


def delete(thread_id: str) -> None:
    """Removes a chat's snapshots (when the chat is deleted)."""
    import shutil

    repo = _repo(thread_id)
    if repo.exists():
        shutil.rmtree(repo, ignore_errors=True)
