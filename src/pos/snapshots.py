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
from dataclasses import dataclass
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
*.p12
*.pfx
id_rsa*
id_ed25519*
id_ecdsa*
id_dsa*
.ssh/
.aws/
.gnupg/
.kube/
.docker/
.azure/
.netrc
.pgpass
.git-credentials
.npmrc
.pypirc
.dockercfg
credentials.json
providers.json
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


def _git(folder: Path, thread_id: str, *args: str, index: str | None = None) -> str:
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_DIR": str(_repo(thread_id)),
        "GIT_WORK_TREE": str(folder),
        # The user's own git settings stay out: commit signing would make
        # every snapshot fail, and global hooks would run on each one.
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        **({"GIT_INDEX_FILE": index} if index else {}),
    }
    cmd = [
        "git",
        "-c", "user.name=pos", "-c", "user.email=pos@localhost",
        "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}",
        *args,
    ]
    try:
        done = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=_TIMEOUT)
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
        if not exclude.is_file() or exclude.read_text(encoding="utf-8") != _EXCLUDE:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text(_EXCLUDE, encoding="utf-8")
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


# -- what changed between snapshots (Files changed panel) -----------------------


@dataclass
class FileStat:
    path: str
    added: int
    removed: int
    status: str  # "A" | "M" | "D"


_SHA = re.compile(r"[0-9a-f]{7,64}")


def _known(folder: Path, thread_id: str, sha: str) -> None:
    if not _SHA.fullmatch(sha) or not _repo(thread_id).exists():
        raise SnapshotError("unknown snapshot")
    _git(folder, thread_id, "cat-file", "-e", f"{sha}^{{commit}}")


def _diff(folder: Path, thread_id: str, a: str, b: str | None, *args: str, path: str | None = None) -> str:
    """`git diff <args> a b`, or from `a` to the folder as it is now: that is
    staged into a throwaway index, never the one snapshots use (a snapshot
    may be running)."""
    import tempfile

    _known(folder, thread_id, a)
    if b is not None:
        _known(folder, thread_id, b)
        return _git(folder, thread_id, "diff", *args, a, b, *(["--", path] if path else []))
    with tempfile.TemporaryDirectory() as tmp:
        index = str(Path(tmp) / "index")
        _git(folder, thread_id, "add", "-A", index=index)
        return _git(folder, thread_id, "diff", *args, "--cached", a, *(["--", path] if path else []), index=index)


def parse_stats(numstat: str, name_status: str) -> list[FileStat]:
    """`git diff --numstat` + `--name-status` output, joined by path."""
    status = {}
    for line in name_status.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            status[parts[-1]] = parts[0][:1]
    rows = []
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, removed, path = parts
        rows.append(FileStat(path, int(added) if added.isdigit() else 0, int(removed) if removed.isdigit() else 0,
                             {"A": "A", "D": "D"}.get(status.get(path, "M"), "M")))
    return sorted(rows, key=lambda r: r.path)


def diff_stat(folder: str | Path, thread_id: str, a: str, b: str | None) -> list[FileStat]:
    folder = Path(folder)
    flags = ["--no-ext-diff", "--no-textconv", "--no-renames"]
    return parse_stats(_diff(folder, thread_id, a, b, *flags, "--numstat"),
                       _diff(folder, thread_id, a, b, *flags, "--name-status"))


def diff_file(folder: str | Path, thread_id: str, a: str, b: str | None, path: str) -> str:
    return _diff(Path(folder), thread_id, a, b, "--no-ext-diff", "--no-textconv", "--no-renames", path=path)
