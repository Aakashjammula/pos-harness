"""Features: one approved plan, its design docs, and the snapshots it made.

Plan mode writes a feature's docs; building it records where it started
and ended in pos's per-turn snapshots, so "files changed for this feature"
is a diff between two snapshots.

Docs live in the project by default (docs-as-code):

    docs/design/hld.md, docs/design/lld.md          the system as built
    docs/features/<date>-<slug>/plan.md, changes.md  this feature

or, for a folder in settings `private_design_folders`, the same tree in
pos's data folder, so nothing is written into the project.
"""

from __future__ import annotations

import hashlib
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pos import db

STATUSES = ("planning", "approved", "building", "done", "abandoned")
_OPEN = ("planning", "approved", "building")
# Not "code": a folder holding only these is a new project.
_NOT_CODE_DIRS = {"docs", ".git"}
_NOT_CODE_FILES = re.compile(r"^(readme|license|licence|changelog)(\..*)?$", re.I)
_COLUMNS = ("id", "folder", "slug", "title", "status", "thread_id", "project_kind",
            "start_snapshot", "end_snapshot", "created", "updated")


@dataclass
class Feature:
    id: str
    folder: str
    slug: str
    title: str
    status: str
    thread_id: str
    project_kind: Literal["new", "existing"]
    start_snapshot: str | None
    end_snapshot: str | None
    created: str
    updated: str


_SCHEMA_LOCK = threading.Lock()
_INITIALIZED_PATHS: dict[Path, tuple[int, int]] = {}


def _conn() -> Any:
    conn = db.connect()
    path = Path(db.DB_PATH).resolve()
    fid, size = db._file_id(path)
    if _INITIALIZED_PATHS.get(path) != fid or size == 0:
        with _SCHEMA_LOCK:
            fid, size = db._file_id(path)
            if _INITIALIZED_PATHS.get(path) != fid or size == 0:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS features (id TEXT PRIMARY KEY, folder TEXT, slug TEXT, title TEXT, status TEXT,"
                    " thread_id TEXT, project_kind TEXT, start_snapshot TEXT, end_snapshot TEXT, created TEXT, updated TEXT)"
                )
                conn.commit()
                new_fid, new_size = db._file_id(path)
                if new_size > 0:
                    _INITIALIZED_PATHS[path] = new_fid
    return conn


def _row(r: Any) -> Feature:
    return Feature(*r)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "feature"


def is_new_project(folder: str) -> bool:
    """No code yet: only dotfiles, docs/, README/LICENSE-style files."""
    root = Path(folder)
    if not root.is_dir():
        return True
    for p in root.iterdir():
        if p.name.startswith(".") or p.name in _NOT_CODE_DIRS:
            continue
        if p.is_file() and _NOT_CODE_FILES.match(p.name):
            continue
        return False
    return True


def design_root(folder: str) -> Path:
    """Where this folder's design docs go: the folder, or pos's data folder if private."""
    from pos import mcp

    private = {str(Path(f).resolve()) for f in mcp.load_settings().get("private_design_folders") or []}
    resolved = Path(folder).resolve()
    if str(resolved) in private:
        key = hashlib.sha256(str(resolved).encode()).hexdigest()[:16]
        return Path(db.DB_DIR) / "designs" / f"{resolved.name}-{key}"
    return resolved


def doc_paths(f: Feature) -> dict[str, Path]:
    """The feature's docs: plan, hld, lld, and changes (existing projects only)."""
    root = design_root(f.folder)
    paths = {
        "plan": root / "docs" / "features" / f.slug / "plan.md",
        "hld": root / "docs" / "design" / "hld.md",
        "lld": root / "docs" / "design" / "lld.md",
    }
    if f.project_kind == "existing":
        paths["changes"] = root / "docs" / "features" / f.slug / "changes.md"
    return paths


def planning_writable(f: Feature) -> set[Path]:
    """What plan mode may write: a new project's proposed design; for an
    existing one only the plan and its changes, never the living HLD/LLD."""
    p = doc_paths(f)
    keys = ("plan", "hld", "lld") if f.project_kind == "new" else ("plan", "changes")
    return {p[k] for k in keys}


def _kind(folder: str) -> Literal["new", "existing"]:
    """Decided once, when the feature starts: a folder with code, or with its
    own HLD/LLD already (design-first), is existing -- its docs are the
    user's. Plan mode's own drafts of a new project's HLD/LLD stay its to edit."""
    probe = Feature("", folder, "_", "", "planning", "", "new", None, None, "", "")
    p = doc_paths(probe)
    if not is_new_project(folder) or p["hld"].exists() or p["lld"].exists():
        return "existing"
    return "new"


def create(folder: str, thread_id: str, title: str) -> Feature:
    base = f"{date.today().isoformat()}-{_slugify(title)}"
    conn = _conn()
    try:
        taken = {r[0] for r in conn.execute("SELECT slug FROM features WHERE folder = ?", (folder,))}
        slug, n = base, 2
        while slug in taken:
            slug, n = f"{base}-{n}", n + 1
        now = _now()
        f = Feature(uuid.uuid4().hex, folder, slug, title.strip()[:60] or "Feature", "planning", thread_id,
                    _kind(folder), None, None, now, now)
        conn.execute(f"INSERT INTO features ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))})",
                     tuple(getattr(f, c) for c in _COLUMNS))
        conn.commit()
        return f
    finally:
        conn.close()


def get(feature_id: str) -> Feature | None:
    conn = _conn()
    try:
        r = conn.execute(f"SELECT {', '.join(_COLUMNS)} FROM features WHERE id = ?", (feature_id,)).fetchone()  # noqa: S608
        return _row(r) if r else None
    finally:
        conn.close()


def for_thread(thread_id: str) -> Feature | None:
    """The chat's open feature (planning, approved or building), newest first."""
    conn = _conn()
    try:
        r = conn.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM features WHERE thread_id = ? AND status IN (?, ?, ?)"  # noqa: S608
            " ORDER BY rowid DESC LIMIT 1",
            (thread_id, *_OPEN),
        ).fetchone()
        return _row(r) if r else None
    finally:
        conn.close()


def list_for(folder: str) -> list[Feature]:
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM features WHERE folder = ? ORDER BY rowid DESC", (folder,)  # noqa: S608
        ).fetchall()
        return [_row(r) for r in rows]
    finally:
        conn.close()


def update(feature_id: str, **fields: Any) -> Feature:
    bad = set(fields) - set(_COLUMNS[2:-2])
    if bad:
        raise ValueError(f"Can't update {sorted(bad)}")
    if "status" in fields and fields["status"] not in STATUSES:
        raise ValueError(f"Unknown status {fields['status']!r}")
    if not fields:
        f = get(feature_id)
        if f is None:
            raise KeyError(feature_id)
        return f
    conn = _conn()
    try:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE features SET {sets}, updated = ? WHERE id = ?", (*fields.values(), _now(), feature_id))  # noqa: S608
        conn.commit()
    finally:
        conn.close()
    f = get(feature_id)
    if f is None:
        raise KeyError(feature_id)
    return f
