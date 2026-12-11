"""The app's own tables, living in the same SQLite file as LangGraph's
checkpointer tables.

LangGraph's checkpointer stores raw conversation state, keyed by
`thread_id` -- it has no concept of a session's title or which folder it
belongs to. These two tables hold exactly that: the metadata the sidebar
needs that the checkpointer doesn't track.
"""

from __future__ import annotations

import os
import json
import sqlite3
import sys
import threading
from pathlib import Path


def _data_dir() -> Path:
    """Where the database lives.

    Three cases, in order:

    1. `POS_DATA_DIR` if set -- the escape hatch, and what the container
       image uses to point at a mounted volume.
    2. A source checkout: `repo_root/data/`, so a developer's chats sit
       beside the code and survive a reinstall of the package.
    3. Installed: the OS user-data folder. Not beside the package -- an
       installed venv is disposable, and `uv tool upgrade` replacing it
       would take every stored conversation with it.

    Returns:
        The directory to put `checkpoint.db` in. Not created here;
        `connect()` does that.
    """
    override = os.environ.get("POS_DATA_DIR")
    if override:
        return Path(override)

    # .../src/pos/db.py -> repo_root. Only a checkout has this shape.
    repo_root = Path(__file__).resolve().parent.parent.parent
    if (repo_root / "pyproject.toml").is_file():
        return repo_root / "data"

    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "pos"


DB_DIR = _data_dir()
DB_PATH = DB_DIR / "checkpoint.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    folder TEXT,
    title TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    model TEXT,
    finish_reason TEXT,
    reasoning_effort TEXT,
    usage_json TEXT,
    tool_calls_json TEXT,
    attachments_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_turns_thread_id ON turns (thread_id);
CREATE INDEX IF NOT EXISTS idx_turns_role_created ON turns (role, created_at);

-- Folders the user picked with Open folder: the file panel's routes serve
-- only these (and chats' folders), never any path a request names.
CREATE TABLE IF NOT EXISTS opened_folders (
    folder TEXT PRIMARY KEY
);

-- Folders the user explicitly trusted (like Claude Code's Workspace Trust).
-- Untrusted folders skip repo AGENTS.md and stay locked to Manual + Offline.
CREATE TABLE IF NOT EXISTS trusted_folders (
    folder TEXT PRIMARY KEY,
    trusted_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS session_permissions (
    thread_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    PRIMARY KEY (thread_id, tool)
);

-- What a deleted chat cost, without the chat.
--
-- Deleting a conversation should remove the conversation, not the record of
-- what was spent on it: the provider still billed for it, so a usage page
-- that forgets is simply wrong. One row per day and model, holding counts
-- only -- no messages, no tool results, nothing readable.
CREATE TABLE IF NOT EXISTS usage_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    model TEXT,
    turns INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_creation INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    -- Turns whose cost was unknown or only partly known: `cost` leaves them
    -- (or part of them) out, and the usage page says so.
    unpriced_turns INTEGER NOT NULL DEFAULT 0
);

-- Model calls that belong to a chat but to none of its replies: today a
-- /compact the user asked for (routes_commands.py). Shaped like a turn's
-- usage_json, read by usage.summary beside the turns and rolled into the
-- ledger with them when the chat is deleted.
--
-- Its own table rather than folded into the last reply's usage (as the
-- title call is): that would change the numbers shown under a reply that
-- didn't make the call, and a chat whose last message is the user's has no
-- reply to fold into.
CREATE TABLE IF NOT EXISTS chat_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    model TEXT,
    usage_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_chat_usage_thread ON chat_usage (thread_id);

-- Tasks that run on their own at set times (schedules.py). Times are UTC
-- ISO text, so comparing the text compares the times.
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    folder TEXT NOT NULL,
    model TEXT,
    reasoning_effort TEXT NOT NULL DEFAULT '',
    when_spec TEXT NOT NULL,
    timezone TEXT NOT NULL,
    permission TEXT NOT NULL DEFAULT 'read_only',
    allow_browser INTEGER NOT NULL DEFAULT 0,
    catch_up INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    email_result INTEGER NOT NULL DEFAULT 0,
    token_limit INTEGER,
    next_run_at TEXT,
    last_run_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One row per time a schedule came due, whatever happened: run, skipped
-- because the last one was still going, missed while pos was closed...
CREATE TABLE IF NOT EXISTS schedule_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id INTEGER NOT NULL,
    due_at TEXT,
    started_at TEXT,
    finished_at TEXT,
    status TEXT NOT NULL,
    thread_id TEXT,
    error TEXT,
    cost REAL,
    tokens INTEGER,
    email_status TEXT
);

CREATE INDEX IF NOT EXISTS idx_schedule_runs_schedule ON schedule_runs (schedule_id);
"""


_INIT_LOCK = threading.Lock()
_INITIALIZED: dict[Path, tuple[int, int]] = {}


def _file_id(path: Path) -> tuple[tuple[int, int], int]:
    try:
        st = path.stat()
        return (st.st_dev, st.st_ino), st.st_size
    except OSError:
        return (-1, -1), 0


def connect() -> sqlite3.Connection:
    """Opens a connection to the app database, creating its tables if new.

    Returns:
        A connection with `row_factory` set so query results behave like
        dicts (`row["field"]`) instead of positional tuples.
    """
    DB_DIR.mkdir(parents=True, exist_ok=True)
    path = Path(DB_PATH).resolve()
    conn = sqlite3.connect(path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    fid, size = _file_id(path)
    if _INITIALIZED.get(path) != fid or size == 0:
        with _INIT_LOCK:
            fid, size = _file_id(path)
            if _INITIALIZED.get(path) != fid or size == 0:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(_SCHEMA)
                _add_branch_columns(conn)
                _add_schedule_columns(conn)
                _add_schedule_limit_columns(conn)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_thread_parent ON turns (thread_id, parent_id)")
                conn.commit()
                new_fid, new_size = _file_id(path)
                if new_size > 0:
                    _INITIALIZED[path] = new_fid
    return conn


# Added after their tables first shipped: email and spending limits for
# schedules, which deleted turns had no known price, and a chat's sandbox level.
_SCHEDULE_EXTRA = {
    "schedules": {"email_result": "INTEGER NOT NULL DEFAULT 0", "token_limit": "INTEGER"},
    "schedule_runs": {"tokens": "INTEGER", "email_status": "TEXT"},
    "turns": {"attachments_json": "TEXT"},
    "usage_ledger": {"unpriced_turns": "INTEGER NOT NULL DEFAULT 0"},
    # The sandbox level picked for a chat; NULL = pos's default (POS_SANDBOX).
    "sessions": {"sandbox_level": "TEXT"},
}


def _add_schedule_limit_columns(conn: sqlite3.Connection) -> None:
    """Adds the columns in _SCHEDULE_EXTRA to older databases."""
    for table, wanted in _SCHEDULE_EXTRA.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}  # noqa: S608 -- names are ours
        for name, ddl in wanted.items():
            if name in have:
                continue
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")  # noqa: S608 -- names are ours
                conn.commit()
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e):  # another connection just did it
                    raise


def _add_schedule_columns(conn: sqlite3.Connection) -> None:
    """Marks the chats a scheduled task made: which task, and whether the
    user has looked at it yet (the sidebar's dot). Added to older databases."""
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
    if "schedule_id" in columns:
        return
    try:
        conn.executescript(
            """
            ALTER TABLE sessions ADD COLUMN schedule_id INTEGER;
            ALTER TABLE sessions ADD COLUMN unread INTEGER NOT NULL DEFAULT 0;
            """
        )
        conn.commit()
    except sqlite3.OperationalError as e:
        if "duplicate column" not in str(e):  # another connection just did it
            raise


def _add_branch_columns(conn: sqlite3.Connection) -> None:
    """Turns as a tree, so a message can be edited or retried and both
    versions kept (branches.py). Added to databases from before that;
    their chats become one straight branch."""
    if not _missing_branch_columns(conn):
        return
    conn.commit()
    # One transaction for all of it (SQLite can roll back ALTER TABLE): a
    # crash halfway must not leave some columns added and the backfill never
    # run. IMMEDIATE takes the write lock now, so a second connection
    # migrating at the same moment waits, then finds nothing left to do.
    conn.execute("BEGIN IMMEDIATE")
    try:
        _add_columns(conn, _missing_branch_columns(conn))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


# The branch columns, by table. turns.base_checkpoint: the agent's checkpoint
# before this message (user turns), where an edit or retry starts again from.
# turns.end_checkpoint: the checkpoint after this reply (assistant turns),
# where the conversation goes on from when this branch is shown.
# turns.end_snapshot: the folder as this branch left it, taken when another
# branch is shown, so coming back puts the files back too.
_BRANCH_COLUMNS = (
    ("turns", "parent_id", "INTEGER"),
    ("turns", "base_checkpoint", "TEXT"),
    ("turns", "end_checkpoint", "TEXT"),
    ("turns", "end_snapshot", "TEXT"),
    ("sessions", "head_turn_id", "INTEGER"),
)


def _missing_branch_columns(conn: sqlite3.Connection) -> set[str]:
    have = {
        table: {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}  # noqa: S608 -- fixed names
        for table in ("turns", "sessions")
    }
    return {name for table, name, _ in _BRANCH_COLUMNS if name not in have[table]}


def _add_columns(conn: sqlite3.Connection, missing: set[str]) -> None:
    """Adds the missing branch columns, checked one by one, and fills in the
    tree only for a column added just now (never over real branch data)."""
    for table, name, kind in _BRANCH_COLUMNS:
        if name in missing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    # head_turn_id was the last column the old one-ALTER-at-a-time migration
    # added, right before its backfill: missing, the tree was never filled in
    # and the app (which needs it) can't have branched anything yet.
    if "parent_id" in missing or "head_turn_id" in missing:
        # Older chats become one straight branch: each turn follows the one before.
        conn.execute(
            """UPDATE turns SET parent_id = (
                   SELECT MAX(t2.id) FROM turns t2 WHERE t2.thread_id = turns.thread_id AND t2.id < turns.id
               ) WHERE parent_id IS NULL"""
        )
    if "head_turn_id" in missing:
        conn.execute("UPDATE sessions SET head_turn_id = (SELECT MAX(id) FROM turns WHERE thread_id = sessions.id)")


def cost_known(usage: dict) -> bool:
    """Whether a stored turn's cost is all known. Turns from before this was
    recorded have no `cost_known` and count as known: there is no telling."""
    return usage.get("cost_known", True) is not False and not (
        "cost_known" in usage and usage.get("cost_usd") is None
    )


def record_chat_usage(thread_id: str, kind: str, model: str | None, usage: dict) -> None:
    """Keeps the usage of a model call that belongs to a chat but to none of
    its replies (see the chat_usage table), so the usage page counts it.

    Args:
        thread_id: The chat the call was made for.
        kind: What it was for, as in meter.py (e.g. "compaction").
        model: The model id, as turns store it.
        usage: Shaped like a turn's usage_json (meter.summarize's output).
    """
    with connect() as conn:
        conn.execute(
            "INSERT INTO chat_usage (thread_id, kind, model, usage_json) VALUES (?, ?, ?, ?)",
            (thread_id, kind, model, json.dumps(usage)),
        )


def _ledger_session(conn: sqlite3.Connection, session_id: str) -> None:
    """Rolls a session's usage into the ledger before its turns go.

    Grouped by day and model, so a long chat becomes a handful of rows
    rather than one per message, and nothing readable survives. Its
    chat_usage rows (a /compact) go in too, adding tokens and cost but no
    turns: they weren't messages.

    Args:
        conn: An open connection, inside the caller's transaction.
        session_id: The session about to be deleted.
    """
    rows = [
        (row, True) for row in conn.execute(
            """SELECT model, usage_json, created_at FROM turns
               WHERE thread_id = ? AND role = 'assistant' AND usage_json IS NOT NULL""",
            (session_id,),
        ).fetchall()
    ] + [
        (row, False) for row in conn.execute(
            "SELECT model, usage_json, created_at FROM chat_usage WHERE thread_id = ?", (session_id,)
        ).fetchall()
    ]

    buckets: dict[tuple[str, str], dict[str, float]] = {}
    for row, is_turn in rows:
        try:
            usage = json.loads(row["usage_json"])
        except (TypeError, ValueError):
            continue
        key = ((row["created_at"] or "")[:10], row["model"] or "unknown")
        bucket = buckets.setdefault(
            key,
            {"turns": 0, "input": 0, "output": 0, "total": 0, "read": 0, "written": 0, "cost": 0.0, "unpriced": 0},
        )
        bucket["turns"] += 1 if is_turn else 0
        bucket["input"] += usage.get("input_tokens") or 0
        bucket["output"] += usage.get("output_tokens") or 0
        bucket["total"] += usage.get("total_tokens") or 0
        bucket["read"] += usage.get("cache_read") or 0
        bucket["written"] += usage.get("cache_creation") or 0
        bucket["cost"] += usage.get("cost_usd") or 0.0
        if not cost_known(usage):
            bucket["unpriced"] += 1

    conn.executemany(
        """INSERT INTO usage_ledger
           (day, model, turns, input_tokens, output_tokens, total_tokens, cache_read, cache_creation, cost,
            unpriced_turns)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (day, model, b["turns"], b["input"], b["output"], b["total"], b["read"], b["written"], b["cost"],
             b["unpriced"])
            for (day, model), b in buckets.items()
        ],
    )


def delete_session(session_id: str) -> bool:
    """Removes a session and its stored turns, keeping what it cost.

    The conversation goes; the spend stays, as ledger rows (see
    `_ledger_session`). The LangGraph checkpoint for the same thread is
    deleted separately, by the caller, since it belongs to the checkpointer
    rather than to us.

    Args:
        session_id: The session (and thread) id to remove.

    Returns:
        True if a session row was actually deleted.
    """
    with connect() as conn:
        _ledger_session(conn, session_id)
        conn.execute("DELETE FROM turns WHERE thread_id = ?", (session_id,))
        # Already in the ledger: left here, it would be counted twice.
        conn.execute("DELETE FROM chat_usage WHERE thread_id = ?", (session_id,))
        conn.execute("DELETE FROM session_permissions WHERE thread_id = ?", (session_id,))
        cursor = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return cursor.rowcount > 0


def clear_ledger() -> int:
    """Empties the deleted-chat ledger.

    Totals only ever grow otherwise, with no way to start again. Surviving
    chats are untouched -- this clears only the record of deleted ones.

    Returns:
        How many ledger rows were removed.
    """
    with connect() as conn:
        cursor = conn.execute("DELETE FROM usage_ledger")
        return cursor.rowcount


def allowed_tools(thread_id: str) -> set[str]:
    """Tools the user chose "Always allow in this chat" for."""
    with connect() as conn:
        rows = conn.execute("SELECT tool FROM session_permissions WHERE thread_id = ?", (thread_id,))
        return {r["tool"] for r in rows}


def allow_tool(thread_id: str, tool: str) -> None:
    """Remembers "Always allow in this chat" for `tool`, across restarts."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO session_permissions (thread_id, tool) VALUES (?, ?)", (thread_id, tool))
