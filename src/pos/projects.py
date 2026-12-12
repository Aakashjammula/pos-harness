"""Chat Mode Projects: custom instructions and uploaded reference files.

Each project has a row in `chat_projects`, optional session links in
`project_sessions`, and optional knowledge files stored under
`db.DB_DIR / "projects" / <project_id>/`.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pos import db

PROJECT_ID_RE = re.compile(r"^[a-z0-9_-]{4,40}$")
MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_NAME_CHARS = 120
MAX_FILENAME_CHARS = 120
MAX_CONTEXT_CHARS = 12_000

_PROJECTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    instructions TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS project_sessions (
    session_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES chat_projects(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_project_sessions_project ON project_sessions (project_id);
"""


_SCHEMA_LOCK = threading.Lock()
_INITIALIZED_PATHS: dict[Path, tuple[int, int]] = {}


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Lazily creates the project tables and enables foreign-key cascades."""
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_PROJECTS_SCHEMA)


def _connect() -> sqlite3.Connection:
    conn = db.connect()
    conn.execute("PRAGMA foreign_keys = ON")
    path = Path(db.DB_PATH).resolve()
    fid, size = db._file_id(path)
    if _INITIALIZED_PATHS.get(path) != fid or size == 0:
        with _SCHEMA_LOCK:
            fid, size = db._file_id(path)
            if _INITIALIZED_PATHS.get(path) != fid or size == 0:
                ensure_schema(conn)
                new_fid, new_size = db._file_id(path)
                if new_size > 0:
                    _INITIALIZED_PATHS[path] = new_fid
    return conn


def _validate_project_id(project_id: str) -> str:
    if not isinstance(project_id, str) or not PROJECT_ID_RE.match(project_id):
        raise ValueError("Invalid project id.")
    return project_id


def _sanitize_filename(filename: str) -> str:
    """Validates and normalizes an uploaded filename, rejecting path traversal."""
    if not isinstance(filename, str):
        raise ValueError("Invalid filename.")
    name = filename.strip()
    if not name or name in (".", ".."):
        raise ValueError("Invalid filename.")
    if "\x00" in name or "/" in name or "\\" in name or ".." in name:
        raise ValueError("Filename contains disallowed path characters.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ValueError("Filename contains control characters.")
    if len(name) > MAX_FILENAME_CHARS:
        raise ValueError(f"Filename must be at most {MAX_FILENAME_CHARS} characters.")
    return name


def _projects_root() -> Path:
    return (db.DB_DIR / "projects").resolve()


def _project_dir(project_id: str) -> Path:
    pid = _validate_project_id(project_id)
    root = _projects_root()
    target = (root / pid).resolve()
    if target.parent != root:
        raise ValueError("Invalid project directory.")
    return target


def _project_file_path(project_id: str, filename: str) -> Path:
    pdir = _project_dir(project_id)
    safe = _sanitize_filename(filename)
    target = (pdir / safe).resolve()
    if target.parent != pdir:
        raise ValueError("Filename escapes project directory.")
    return target


def _row_to_project(row: sqlite3.Row) -> dict[str, Any]:
    pid = row["id"]
    return {
        "id": pid,
        "name": row["name"],
        "instructions": row["instructions"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "files": list_project_files(pid),
    }


def list_projects() -> list[dict[str, Any]]:
    """Returns all projects, most recently updated first."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, name, instructions, created_at, updated_at "
            "FROM chat_projects ORDER BY updated_at DESC, created_at DESC, id ASC"
        ).fetchall()
    return [_row_to_project(r) for r in rows]


def get_project(project_id: str) -> dict[str, Any] | None:
    """Returns one project by id, or None if not found."""
    pid = _validate_project_id(project_id)
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, name, instructions, created_at, updated_at FROM chat_projects WHERE id = ?",
            (pid,),
        ).fetchone()
    return _row_to_project(row) if row is not None else None


def create_project(name: str, instructions: str = "") -> dict[str, Any]:
    """Creates a new Chat Mode Project."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Project name is required.")
    if len(clean_name) > MAX_NAME_CHARS:
        raise ValueError(f"Project name must be at most {MAX_NAME_CHARS} characters.")
    clean_instructions = (instructions or "").strip()
    pid = f"proj_{uuid.uuid4().hex[:12]}"
    with _connect() as conn:
        conn.execute(
            "INSERT INTO chat_projects (id, name, instructions) VALUES (?, ?, ?)",
            (pid, clean_name, clean_instructions),
        )
        row = conn.execute(
            "SELECT id, name, instructions, created_at, updated_at FROM chat_projects WHERE id = ?",
            (pid,),
        ).fetchone()
    assert row is not None
    return _row_to_project(row)


def update_project(
    project_id: str,
    name: str | None = None,
    instructions: str | None = None,
) -> dict[str, Any] | None:
    """Updates a project's name and/or instructions. Returns None if not found."""
    pid = _validate_project_id(project_id)
    sets: list[str] = []
    params: list[Any] = []
    if name is not None:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Project name cannot be empty.")
        if len(clean_name) > MAX_NAME_CHARS:
            raise ValueError(f"Project name must be at most {MAX_NAME_CHARS} characters.")
        sets.append("name = ?")
        params.append(clean_name)
    if instructions is not None:
        sets.append("instructions = ?")
        params.append(instructions.strip())

    with _connect() as conn:
        existing = conn.execute("SELECT id FROM chat_projects WHERE id = ?", (pid,)).fetchone()
        if existing is None:
            return None
        if sets:
            sets.append("updated_at = datetime('now')")
            params.append(pid)
            conn.execute(f"UPDATE chat_projects SET {', '.join(sets)} WHERE id = ?", params)  # noqa: S608
        row = conn.execute(
            "SELECT id, name, instructions, created_at, updated_at FROM chat_projects WHERE id = ?",
            (pid,),
        ).fetchone()
    return _row_to_project(row) if row is not None else None


def delete_project(project_id: str) -> bool:
    """Deletes a project, its session assignments, and its uploaded files directory."""
    pid = _validate_project_id(project_id)
    with _connect() as conn:
        cursor = conn.execute("DELETE FROM chat_projects WHERE id = ?", (pid,))
        deleted = cursor.rowcount > 0
    pdir = _project_dir(pid)
    if pdir.exists():
        shutil.rmtree(pdir, ignore_errors=True)
    return deleted


def list_project_files(project_id: str) -> list[dict[str, Any]]:
    """Lists uploaded knowledge files for a project, sorted by filename."""
    pdir = _project_dir(project_id)
    if not pdir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for entry in sorted(pdir.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_symlink() or not entry.is_file():
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        items.append(
            {
                "name": entry.name,
                "size": st.st_size,
                "updated_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return items


def save_project_file(project_id: str, filename: str, data: bytes) -> dict[str, Any]:
    """Saves an uploaded knowledge file (max 2 MB) for an existing project."""
    pid = _validate_project_id(project_id)
    target = _project_file_path(pid, filename)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds maximum size of {MAX_FILE_BYTES // (1024 * 1024)} MB.")

    with _connect() as conn:
        exists = conn.execute("SELECT 1 FROM chat_projects WHERE id = ?", (pid,)).fetchone()
        if exists is None:
            raise LookupError(f"Project '{pid}' not found.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        conn.execute("UPDATE chat_projects SET updated_at = datetime('now') WHERE id = ?", (pid,))

    st = target.stat()
    return {
        "name": target.name,
        "size": st.st_size,
        "updated_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
    }


def delete_project_file(project_id: str, filename: str) -> bool:
    """Deletes a single uploaded knowledge file from a project."""
    pid = _validate_project_id(project_id)
    target = _project_file_path(pid, filename)
    if target.is_symlink() or not target.is_file():
        return False
    target.unlink()
    with _connect() as conn:
        conn.execute("UPDATE chat_projects SET updated_at = datetime('now') WHERE id = ?", (pid,))
    return True


def assign_session(session_id: str, project_id: str | None) -> None:
    """Assigns a chat session to a project, or clears its assignment when project_id is None."""
    sid = (session_id or "").strip()
    if not sid:
        raise ValueError("Session id is required.")
    with _connect() as conn:
        if project_id is None:
            conn.execute("DELETE FROM project_sessions WHERE session_id = ?", (sid,))
            return
        pid = _validate_project_id(project_id)
        exists = conn.execute("SELECT 1 FROM chat_projects WHERE id = ?", (pid,)).fetchone()
        if exists is None:
            raise LookupError(f"Project '{pid}' not found.")
        conn.execute(
            "INSERT INTO project_sessions (session_id, project_id) VALUES (?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET project_id = excluded.project_id",
            (sid, pid),
        )


def get_session_project(session_id: str) -> dict[str, Any] | None:
    """Returns the project assigned to `session_id`, or None."""
    sid = (session_id or "").strip()
    if not sid:
        return None
    with _connect() as conn:
        row = conn.execute(
            """SELECT p.id, p.name, p.instructions, p.created_at, p.updated_at
               FROM project_sessions ps
               JOIN chat_projects p ON p.id = ps.project_id
               WHERE ps.session_id = ?""",
            (sid,),
        ).fetchone()
    return _row_to_project(row) if row is not None else None


def _read_text_snippet(path: Path, limit: int) -> str | None:
    """Reads up to `limit` characters from a UTF-8 text file; returns None for binary files."""
    if limit <= 0:
        return ""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    text = text.strip()
    if len(text) > limit:
        return text[: max(0, limit - 16)].rstrip() + "\n[...truncated]"
    return text


def build_project_context(project_id: str, max_chars: int = MAX_CONTEXT_CHARS) -> str:
    """Formats project instructions and uploaded knowledge files for prompt injection.

    Capped at `max_chars` (default ~12,000 chars) so project context stays bounded.
    Returns an empty string if the project does not exist or has no instructions/files.
    """
    project = get_project(project_id)
    if project is None:
        return ""

    instructions = (project.get("instructions") or "").strip()
    pdir = _project_dir(project_id)
    file_entries = list_project_files(project_id)

    if not instructions and not file_entries:
        return ""

    parts: list[str] = [f"## Active Project: {project['name']}"]
    used = len(parts[0])

    if instructions:
        header = "\n\n### Project Instructions\n"
        remaining = max_chars - used - len(header)
        if remaining > 0:
            body = instructions
            if len(body) > remaining:
                body = body[: max(0, remaining - 16)].rstrip() + "\n[...truncated]"
            block = header + body
            parts.append(block)
            used += len(block)

    if file_entries and used < max_chars - 64:
        files_header = "\n\n### Project Knowledge Files"
        parts.append(files_header)
        used += len(files_header)
        for info in file_entries:
            remaining = max_chars - used
            if remaining < 80:
                break
            fpath = pdir / info["name"]
            file_header = f"\n\n#### {info['name']}\n"
            budget = remaining - len(file_header)
            if budget <= 0:
                break
            snippet = _read_text_snippet(fpath, budget)
            if snippet is None:
                note = "[binary or non-UTF-8 file omitted]"
                if len(note) <= budget:
                    block = file_header + note
                    parts.append(block)
                    used += len(block)
                continue
            if not snippet:
                continue
            block = file_header + snippet
            parts.append(block)
            used += len(block)

    result = "".join(parts)
    if len(result) > max_chars:
        result = result[: max(0, max_chars - 16)].rstrip() + "\n[...truncated]"
    return result
