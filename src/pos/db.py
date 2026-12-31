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

CREATE INDEX IF NOT EXISTS idx_sessions_created ON sessions (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_folder_created ON sessions (folder, created_at DESC);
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

-- What a deleted chat cost, from before session_stats: one row per day and
-- model, counts only. No longer written (session_stats now outlives the
-- chat, with far more in it); kept, and still counted on the usage page,
-- for the chats deleted before it. Nothing here says which chats they were.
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

CREATE INDEX IF NOT EXISTS idx_usage_ledger_day ON usage_ledger (day);

-- Model calls that belong to a chat but to none of its replies: today a
-- /compact the user asked for (routes_commands.py). Shaped like a turn's
-- usage_json, counted into the chat's session_stats row beside its turns.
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

-- One row per chat, counts only (stats.py): what the usage page reads.
-- Recomputed from the chat's turns and chat_usage rows whenever they change,
-- and never deleted -- deleting the chat sets deleted_at and leaves the
-- counts, so the page treats active and deleted chats alike. Nothing
-- readable: no messages, titles, folders or tool arguments.
CREATE TABLE IF NOT EXISTS session_stats (
    session_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,                 -- 'chat' (no folder) or 'code'
    scheduled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_active_at TEXT,
    deleted_at TEXT,                    -- NULL while the chat exists
    model TEXT,                         -- the one that answered most
    user_messages INTEGER NOT NULL DEFAULT 0,
    replies INTEGER NOT NULL DEFAULT 0, -- assistant turns answering a message
    resumes INTEGER NOT NULL DEFAULT 0, -- ...and carrying on after an approval or plan answer
    edits INTEGER NOT NULL DEFAULT 0,   -- edited or retried messages (branch forks)
    tool_calls INTEGER NOT NULL DEFAULT 0,
    tool_errors INTEGER NOT NULL DEFAULT 0,
    stops INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER NOT NULL DEFAULT 0, -- approvals answered no
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_creation INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    unpriced INTEGER NOT NULL DEFAULT 0, -- replies/calls whose cost was unknown or only partly known
    gen_ms INTEGER NOT NULL DEFAULT 0,  -- time spent generating, timed rounds only...
    gen_output_tokens INTEGER NOT NULL DEFAULT 0, -- ...and their output: tokens per second
    models_json TEXT NOT NULL DEFAULT '{}',     -- per model: tokens, cost, replies, gen
    tools_json TEXT NOT NULL DEFAULT '{}',      -- per tool name: calls
    finish_json TEXT NOT NULL DEFAULT '{}',     -- per finish reason: replies
    cost_kinds_json TEXT NOT NULL DEFAULT '{}', -- per meter kind (chat, compaction, explore, title...): cost
    activity_json TEXT NOT NULL DEFAULT '{}',   -- all of the above per UTC quarter-hour
    updated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_session_stats_last_active ON session_stats (last_active_at);
CREATE INDEX IF NOT EXISTS idx_session_stats_deleted ON session_stats (deleted_at) WHERE deleted_at IS NOT NULL;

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

CREATE INDEX IF NOT EXISTS idx_schedules_enabled_next ON schedules (enabled, next_run_at);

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
CREATE INDEX IF NOT EXISTS idx_schedule_runs_started ON schedule_runs (started_at);
CREATE INDEX IF NOT EXISTS idx_schedule_runs_status ON schedule_runs (status);
"""


_INIT_LOCK = threading.Lock()
_INITIALIZED: dict[Path, tuple[int, int]] = {}


def _file_id(path: Path) -> tuple[tuple[int, int], int]:
    try:
        st = path.stat()
        return (st.st_dev, st.st_ino), st.st_size
    except OSError:
        return (-1, -1), 0


class _ClosingConnection(sqlite3.Connection):
    """Connection that commits/rolls back AND closes when used as a context manager."""

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            return super().__exit__(exc_type, exc_val, exc_tb)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    """Opens a connection to the app database, creating its tables if new.

    Returns:
        A connection with `row_factory` set so query results behave like
        dicts (`row["field"]`) instead of positional tuples.
    """
    DB_DIR.mkdir(parents=True, exist_ok=True)
    path = Path(DB_PATH).resolve()
    conn = sqlite3.connect(path, timeout=15.0, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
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
                _add_desktop_column(conn)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_thread_parent ON turns (thread_id, parent_id)")
                _backfill_session_stats(conn)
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


def _backfill_session_stats(conn: sqlite3.Connection) -> None:
    """Gives every session from before session_stats its row, from its
    turns. Chats deleted before then stay as usage_ledger rows: what
    they were (which chats, which hour, which tools) was never kept, and
    none is made up here."""
    from pos import stats  # stats imports this module

    if stats.backfill(conn):
        conn.commit()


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


def _add_desktop_column(conn: sqlite3.Connection) -> None:
    """Marks the chats made in Desktop mode, which has a list of its own.
    Older databases never kept that: there, a chat that used the desktop's
    tools is one."""
    if "desktop" in {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}:
        return
    # One transaction, as in _add_branch_columns: the column without the
    # marks would look finished, and the marks would never be made.
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if "desktop" not in {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}:
            conn.execute("ALTER TABLE sessions ADD COLUMN desktop INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """UPDATE sessions SET desktop = 1 WHERE folder IS NULL AND id IN
                   (SELECT thread_id FROM turns WHERE instr(tool_calls_json, '"name": "mcp__desktop__') > 0)"""
            )
        conn.commit()
    except BaseException:
        conn.rollback()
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
    from pos import stats  # stats imports this module

    with connect() as conn:
        conn.execute(
            "INSERT INTO chat_usage (thread_id, kind, model, usage_json) VALUES (?, ?, ?, ?)",
            (thread_id, kind, model, json.dumps(usage)),
        )
        stats.refresh(conn, thread_id)


def delete_session(session_id: str) -> bool:
    """Removes a session and its stored turns, keeping what it cost.

    The conversation goes; its session_stats row stays, recomputed one last
    time from the turns about to go and marked deleted. The LangGraph
    checkpoint for the same thread is deleted separately, by the caller,
    since it belongs to the checkpointer rather than to us.

    Args:
        session_id: The session (and thread) id to remove.

    Returns:
        True if a session row was actually deleted.
    """
    from pos import stats  # stats imports this module

    with connect() as conn:
        stats.refresh(conn, session_id)
        conn.execute(
            "UPDATE session_stats SET deleted_at = datetime('now') WHERE session_id = ? AND deleted_at IS NULL",
            (session_id,),
        )
        conn.execute("DELETE FROM turns WHERE thread_id = ?", (session_id,))
        conn.execute("DELETE FROM chat_usage WHERE thread_id = ?", (session_id,))
        conn.execute("DELETE FROM session_permissions WHERE thread_id = ?", (session_id,))
        try:
            conn.execute("DELETE FROM project_sessions WHERE session_id = ?", (session_id,))
        except sqlite3.OperationalError:
            pass
        cursor = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return cursor.rowcount > 0


def forget_deleted_usage() -> int:
    """Forgets what deleted chats cost: their session_stats rows and the
    older ledger.

    Totals otherwise only ever grow, with no way to start again. Chats that
    still exist are untouched.

    Returns:
        How many rows were removed (stats rows and ledger rows).
    """
    with connect() as conn:
        stats_rows = conn.execute("DELETE FROM session_stats WHERE deleted_at IS NOT NULL").rowcount
        return stats_rows + conn.execute("DELETE FROM usage_ledger").rowcount


def allowed_tools(thread_id: str) -> set[str]:
    """Tools the user chose "Always allow in this chat" for."""
    with connect() as conn:
        rows = conn.execute("SELECT tool FROM session_permissions WHERE thread_id = ?", (thread_id,))
        return {r["tool"] for r in rows}


def allow_tool(thread_id: str, tool: str) -> None:
    """Remembers "Always allow in this chat" for `tool`, across restarts."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO session_permissions (thread_id, tool) VALUES (?, ?)", (thread_id, tool))
