"""Adding the branch columns to an older database, even one a crash left half-done."""

from __future__ import annotations

import sqlite3

from pos import db


def _old_db(path, *, with_parent_id: bool) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE sessions (id TEXT PRIMARY KEY, folder TEXT, title TEXT,
                               created_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, role TEXT NOT NULL,
                            text TEXT NOT NULL, model TEXT, finish_reason TEXT, reasoning_effort TEXT,
                            usage_json TEXT, tool_calls_json TEXT,
                            created_at TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO sessions (id) VALUES ('s');
        INSERT INTO turns (thread_id, role, text) VALUES ('s', 'user', 'hi'), ('s', 'assistant', 'hello'),
                                                         ('s', 'user', 'again');
        """
    )
    if with_parent_id:
        # What the old migration left when it stopped after its first ALTER.
        conn.execute("ALTER TABLE turns ADD COLUMN parent_id INTEGER")
    conn.commit()
    conn.close()


def _check(monkeypatch, tmp_path, *, with_parent_id: bool) -> None:
    path = tmp_path / "checkpoint.db"
    _old_db(path, with_parent_id=with_parent_id)
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", path)
    conn = db.connect()
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(turns)")}
    assert {"parent_id", "base_checkpoint", "end_checkpoint", "end_snapshot"} <= cols
    parents = [r["parent_id"] for r in conn.execute("SELECT parent_id FROM turns ORDER BY id")]
    assert parents == [None, 1, 2]  # one straight branch
    assert conn.execute("SELECT head_turn_id FROM sessions").fetchone()[0] == 3
    conn.close()
    db.connect().close()  # running again is a no-op


def test_an_old_database_gets_the_branch_columns(monkeypatch, tmp_path):
    _check(monkeypatch, tmp_path, with_parent_id=False)


def test_a_half_done_migration_is_finished(monkeypatch, tmp_path):
    _check(monkeypatch, tmp_path, with_parent_id=True)
