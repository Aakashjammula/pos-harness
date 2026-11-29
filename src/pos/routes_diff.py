"""Files changed: what a turn or a feature changed (pos's snapshots), or
what the user's own git sees as changed now ("current")."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException

from pos import features, folders, snapshots

router = APIRouter()

# The user's repo config must not run anything: no external diff tools,
# text converters, fsmonitor hooks or pagers (see the H2 security fix).
_SAFE_GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.pager=cat", "-c", "diff.external=",
             "-c", "core.hooksPath=" + os.devnull]
_SAFE_DIFF = ["--no-ext-diff", "--no-textconv", "--no-renames", "--no-color"]


def _user_git(folder: str, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
    done = subprocess.run([*_SAFE_GIT, *args], cwd=folder, env=env, capture_output=True, text=True, timeout=20)
    if done.returncode != 0:
        raise snapshots.SnapshotError(done.stderr.strip() or "git failed")
    return done.stdout


def _is_repo(folder: str) -> bool:
    try:
        return _user_git(folder, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except (snapshots.SnapshotError, OSError, subprocess.TimeoutExpired):
        return False


def _current(folder: str) -> list[snapshots.FileStat]:
    rows = snapshots.parse_stats(_user_git(folder, "diff", *_SAFE_DIFF, "--numstat", "HEAD"),
                                 _user_git(folder, "diff", *_SAFE_DIFF, "--name-status", "HEAD"))
    for path in _user_git(folder, "ls-files", "--others", "--exclude-standard").splitlines():
        try:
            lines = (Path(folder) / path).read_text(encoding="utf-8", errors="replace").count("\n")
        except OSError:
            lines = 0
        rows.append(snapshots.FileStat(path, lines, 0, "A"))
    return sorted(rows, key=lambda r: r.path)


def _untracked(folder: str, path: str) -> bool:
    try:
        _user_git(folder, "ls-files", "--error-unmatch", "--", path)
        return False
    except snapshots.SnapshotError:
        return True


def _safe_path(path: str) -> str:
    parts = Path(path).parts
    if not path or Path(path).is_absolute() or ".." in parts:
        raise HTTPException(status_code=400, detail="That path isn't inside the folder.")
    return path


def _span(source: str, folder: str, thread_id: str | None, feature_id: str | None,
          snapshot: str | None, until: str | None) -> tuple[str, str, str | None]:
    """(thread, from, to) snapshots for a turn or a feature; to=None is now."""
    if source == "feature":
        f = features.get(feature_id or "")
        if f is None or f.folder != folder:
            raise HTTPException(status_code=404, detail="No such feature in this folder.")
        if not f.start_snapshot:
            raise HTTPException(status_code=409, detail="This feature hasn't started building yet.")
        return f.thread_id, f.start_snapshot, f.end_snapshot
    if source == "turn":
        if not thread_id or not snapshot:
            raise HTTPException(status_code=400, detail="A turn needs thread_id and snapshot.")
        if not _chat_in_folder(thread_id, folder):
            raise HTTPException(status_code=404, detail="No such chat in this folder.")
        return thread_id, snapshot, until
    raise HTTPException(status_code=400, detail="source is current, turn or feature.")


def _chat_in_folder(thread_id: str, folder: str) -> bool:
    """The chat exists and works in `folder` (its snapshots hold that folder)."""
    from pos import db

    conn = db.connect()
    try:
        row = conn.execute("SELECT folder FROM sessions WHERE id = ?", (thread_id,)).fetchone()
    finally:
        conn.close()
    return bool(row and row[0]) and Path(row[0]).resolve() == Path(folder).resolve()


def _folder(folder: str) -> str:
    try:
        return folders.require_opened(folder)
    except folders.FolderError as e:
        raise HTTPException(status_code=400, detail=e.message) from e


@router.get("/diff")
async def diff(folder: str, source: str = "current", thread_id: str | None = None, feature_id: str | None = None,
               snapshot: str | None = None, until: str | None = None):
    folder = _folder(folder)
    try:
        if source == "current":
            if not await asyncio.to_thread(_is_repo, folder):
                return {"files": [], "note": "This folder is not a git repository, so there is no current diff."}
            rows = await asyncio.to_thread(_current, folder)
        else:
            thread, a, b = _span(source, folder, thread_id, feature_id, snapshot, until)
            rows = await asyncio.to_thread(snapshots.diff_stat, folder, thread, a, b)
    except snapshots.SnapshotError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"files": [dataclasses.asdict(r) for r in rows], "note": ""}


@router.get("/diff/file")
async def diff_file(folder: str, path: str, source: str = "current", thread_id: str | None = None,
                    feature_id: str | None = None, snapshot: str | None = None, until: str | None = None):
    folder = _folder(folder)
    path = _safe_path(path)
    try:
        if source == "current":
            text = await asyncio.to_thread(_user_git, folder, "diff", *_SAFE_DIFF, "HEAD", "--", path)
            target = Path(folder) / path
            if not text and target.is_file() and not target.is_symlink() and await asyncio.to_thread(_untracked, folder, path):
                body = target.read_text(encoding="utf-8", errors="replace")  # untracked: all of it is new
                text = f"--- /dev/null\n+++ b/{path}\n" + "".join(f"+{line}\n" for line in body.splitlines())
        else:
            thread, a, b = _span(source, folder, thread_id, feature_id, snapshot, until)
            text = await asyncio.to_thread(snapshots.diff_file, folder, thread, a, b, path)
    except snapshots.SnapshotError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"diff": text}
