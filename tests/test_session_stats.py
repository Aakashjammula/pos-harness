"""Per-chat usage stats (session_stats) outlive the chat: the Usage page
counts active and deleted chats alike, by range, local day and hour."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import config, db, stats, titles
from pos import usage as usage_mod

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _usage(cost: float = 0.01, **extra: Any) -> dict:
    return {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110, "cost_usd": cost, "cost_known": True,
            **extra}


def _session(sid: str, folder: str | None = None, schedule_id: int | None = None) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO sessions (id, folder, title, schedule_id) VALUES (?, ?, 'secret title', ?)",
                     (sid, folder, schedule_id))
        stats.refresh(conn, sid)


def _add(sid: str, role: str, at: str, parent: int | None = None, text: str = "hello", **cols: Any) -> int:
    names = ["thread_id", "role", "text", "parent_id", "created_at", *cols]
    with db.connect() as conn:
        return conn.execute(
            f"INSERT INTO turns ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",  # noqa: S608
            (sid, role, text, parent, at, *cols.values()),
        ).lastrowid


def _exchange(sid: str, at: str, usage: dict | None = None, parent: int | None = None, **cols: Any) -> tuple[int, int]:
    user = _add(sid, "user", at, parent)
    reply = _add(sid, "assistant", at, user, text="answer", model=cols.pop("model", "m1"),
                 finish_reason=cols.pop("finish_reason", "completed"),
                 usage_json=json.dumps(usage or _usage()), **cols)
    return user, reply


def _row(sid: str) -> sqlite3.Row:
    with db.connect() as conn:
        return conn.execute("SELECT * FROM session_stats WHERE session_id = ?", (sid,)).fetchone()


# -- recompute ---------------------------------------------------------------------


def test_a_row_is_made_with_the_session():
    _session("c")
    row = _row("c")
    assert row["mode"] == "chat" and row["user_messages"] == 0 and row["deleted_at"] is None


def test_recompute_counts_a_chat():
    _session("s", folder="/proj")
    tools = [{"name": "read_file", "args": {"path": "/secret"}, "result": "x"},
             {"name": "execute", "args": {"command": "rm"}, "result": "boom", "error": True}]
    rounds = [{"output_tokens": 40, "gen_ms": 2000}, {"output_tokens": 10, "gen_ms": None}]
    _, reply = _exchange("s", "2026-12-10 10:00:00", _usage(0.5, reasoning_tokens=7, rounds=rounds,
                         breakdown={"chat": {"cost_usd": 0.4}, "explore": {"cost_usd": 0.1}}),
                         tool_calls_json=json.dumps(tools))
    _exchange("s", "2026-12-10 10:20:00", _usage(None, cost_known=False), parent=reply, finish_reason="stopped")
    # An edit of the first message: a second user turn beside it.
    _add("s", "user", "2026-12-10 10:30:00", None, text="hello again")
    stats.refresh_session("s")

    row = _row("s")
    assert row["mode"] == "code" and row["user_messages"] == 3 and row["replies"] == 2 and row["edits"] == 1
    assert row["tool_calls"] == 2 and row["tool_errors"] == 1 and json.loads(row["tools_json"]) == {
        "read_file": 1, "execute": 1}
    assert row["stops"] == 1 and json.loads(row["finish_json"]) == {"completed": 1, "stopped": 1}
    assert row["input_tokens"] == 200 and row["reasoning_tokens"] == 7 and row["unpriced"] == 1
    assert row["cost"] == pytest.approx(0.5)
    assert json.loads(row["cost_kinds_json"]) == pytest.approx({"chat": 0.4, "explore": 0.1})
    assert row["gen_ms"] == 2000 and row["gen_output_tokens"] == 40  # only the timed round
    assert row["model"] == "m1" and row["last_active_at"] == "2026-12-10 10:30:00"
    assert sorted(json.loads(row["activity_json"])) == ["2026-12-10T10:00", "2026-12-10T10:15", "2026-12-10T10:30"]
    # Nothing readable outlives the chat.
    dumped = json.dumps(dict(row))
    for secret in ("secret title", "/proj", "/secret", "rm", "hello", "answer", "boom"):
        assert secret not in dumped, secret


def test_recompute_is_idempotent():
    _session("s")
    _exchange("s", "2026-12-10 10:00:00")
    stats.refresh_session("s")
    first = dict(_row("s"))
    stats.refresh_session("s")
    stats.refresh_session("s")
    second = dict(_row("s"))
    first.pop("updated_at"), second.pop("updated_at")
    assert first == second and first["replies"] == 1


def test_approval_and_plan_rounds_are_not_messages():
    _session("s", folder="/p")
    user, asked = _exchange("s", "2026-12-10 10:00:00", finish_reason="approval")
    # The answer to the card carries on from the reply, with no user turn.
    _add("s", "assistant", "2026-12-10 10:01:00", asked, model="m1", finish_reason="completed",
         usage_json=json.dumps(_usage(rejected_approval=True)))
    # A plan answer is stored as a user turn, but it is a button, not a message.
    plan = _add("s", "user", "2026-12-10 10:02:00", asked, text="Build it (Auto)")
    _add("s", "assistant", "2026-12-10 10:03:00", plan, model="m1", finish_reason="completed",
         usage_json=json.dumps(_usage()))
    stats.refresh_session("s")
    row = _row("s")
    assert row["user_messages"] == 1 and row["replies"] == 1 and row["resumes"] == 2 and row["rejected"] == 1
    s = usage_mod.summary(now=NOW)
    assert s["messages"] == 1 and s["replies"] == 1 and s["outcomes"]["rejected"] == 1


def test_compact_usage_is_counted_but_is_not_a_message():
    _session("s")
    db.record_chat_usage("s", "compaction", "m2", {**_usage(0.2), "breakdown": {"compaction": {"cost_usd": 0.2}}})
    row = _row("s")
    assert row["user_messages"] == 0 and row["cost"] == pytest.approx(0.2)
    assert json.loads(row["cost_kinds_json"]) == pytest.approx({"compaction": 0.2})
    assert json.loads(row["models_json"])["m2"]["cost"] == pytest.approx(0.2)


# -- title usage ---------------------------------------------------------------


def test_title_usage_goes_to_the_title_model():
    """The chat runs on a free local model; the title on a priced one. Its
    cost and tokens are the title model's, under the "title" kind."""
    from pos import app as app_mod

    turn = _usage(0.0, breakdown={"chat": {"cost_usd": 0.0}})
    merged = app_mod._add_title_usage(
        turn, {"input_tokens": 50, "output_tokens": 5, "model_name": "gpt-title"}, "openai:gpt-title"
    )
    assert merged["breakdown"]["title"]["model"] == "gpt-title"
    merged["breakdown"]["title"]["cost_usd"] = merged["cost_usd"] = 0.03  # whatever the price list says
    _session("s")
    _exchange("s", "2026-12-10 10:00:00", merged, model="local-qwen")
    stats.refresh_session("s")
    models = json.loads(_row("s")["models_json"])
    assert models["local-qwen"] == {"input": 100, "output": 10, "replies": 1}
    assert models["gpt-title"] == {"input": 50, "output": 5, "cost": pytest.approx(0.03)}
    assert json.loads(_row("s")["cost_kinds_json"])["title"] == pytest.approx(0.03)
    by_model = {m["model"]: m for m in usage_mod.summary(now=NOW)["by_model"]}
    assert by_model["local-qwen"]["cost"] == 0 and by_model["gpt-title"]["cost"] == pytest.approx(0.03)
    assert usage_mod.summary(now=NOW)["totals"]["cost_by_kind"]["title"] == pytest.approx(0.03)


class _Quick(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "quick"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_Quick":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            "ok", usage_metadata={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}))])


def test_title_usage_lands_on_its_own_reply_not_the_newest_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The title is written after the chat's lock is released: a turn saved
    meanwhile (the next message's) must not get it."""
    from pos import app as app_mod

    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: _Quick())
    monkeypatch.setattr(config, "TITLE_MODEL", "openai:gpt-title")
    app_mod.app.state.checkpointer = InMemorySaver()

    def generate(*_: Any) -> tuple[str, dict, str]:
        _add("t", "assistant", "2026-12-10 10:00:00", None, text="newer", usage_json=json.dumps(_usage()))
        return "Title", {"input_tokens": 50, "output_tokens": 5, "model_name": "gpt-title"}, "openai:gpt-title"

    monkeypatch.setattr(titles, "generate", generate)
    folder = tmp_path / "p"
    folder.mkdir()

    async def run() -> None:
        body = app_mod.ChatBody(message="list the files", folder=str(folder), thread_id="t", model="lmstudio:x")
        response = await app_mod.chat_stream(body)
        async for _ in response.body_iterator:
            pass

    asyncio.run(run())
    with db.connect() as conn:
        rows = {r["text"]: json.loads(r["usage_json"]) for r in conn.execute(
            "SELECT text, usage_json FROM turns WHERE role = 'assistant'")}
    assert "title" in rows["ok"]["breakdown"]
    assert "title" not in (rows["newer"].get("breakdown") or {})
    assert json.loads(_row("t")["models_json"])["gpt-title"]["input"] == 50


# -- deletion and backfill -----------------------------------------------------------


def test_deleting_keeps_the_stats_and_marks_them():
    _session("s")
    _exchange("s", "2026-12-10 10:00:00")
    # Not refreshed since the reply: the delete does it one last time.
    assert usage_mod.summary(now=NOW)["replies"] == 0
    assert db.delete_session("s")
    row = _row("s")
    assert row["deleted_at"] is not None and row["replies"] == 1
    stats.refresh_session("s")  # a late refresh leaves a deleted chat alone
    assert _row("s")["deleted_at"] == row["deleted_at"] and _row("s")["replies"] == 1
    after = usage_mod.summary(now=NOW)
    assert after["sessions"] == {"total": 1, "active": 0, "deleted": 1, "chat": 1, "code": 0, "scheduled": 0}
    assert after["messages"] == 1 and after["replies"] == 1 and after["totals"]["cost"] == pytest.approx(0.01)
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM usage_ledger").fetchone()[0] == 0  # no longer written


def test_backfill_makes_rows_for_existing_chats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "old" / "checkpoint.db"
    path.parent.mkdir()
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, folder TEXT, title TEXT,
                               created_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, role TEXT NOT NULL,
            text TEXT NOT NULL, model TEXT, finish_reason TEXT, reasoning_effort TEXT, usage_json TEXT,
            tool_calls_json TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO sessions (id, folder, title) VALUES ('a', NULL, 'x'), ('b', '/p', 'y');
        INSERT INTO turns (thread_id, role, text) VALUES ('a', 'user', 'hi');
        INSERT INTO turns (thread_id, role, text, model, usage_json)
            VALUES ('a', 'assistant', 'yo', 'm', '{"input_tokens": 3, "output_tokens": 1, "cost_usd": 0.5}');
        CREATE TABLE usage_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, model TEXT,
            turns INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0,
            cache_read INTEGER NOT NULL DEFAULT 0, cache_creation INTEGER NOT NULL DEFAULT 0,
            cost REAL NOT NULL DEFAULT 0);
        INSERT INTO usage_ledger (day, model, turns, input_tokens, cost) VALUES ('2026-01-01', 'gone', 4, 9, 1.5);
    """)
    old.commit()
    old.close()
    monkeypatch.setattr(db, "DB_DIR", path.parent)
    monkeypatch.setattr(db, "DB_PATH", path)
    with db.connect() as conn:
        rows = {r["session_id"]: r for r in conn.execute("SELECT * FROM session_stats")}
    assert set(rows) == {"a", "b"}  # nothing made up from the ledger
    assert rows["a"]["mode"] == "chat" and rows["a"]["replies"] == 1 and rows["a"]["cost"] == 0.5
    assert rows["b"]["mode"] == "code" and rows["b"]["user_messages"] == 0

    s = usage_mod.summary()
    assert s["legacy"]["messages"] == 4 and s["legacy"]["cost"] == 1.5
    # Legacy ledger rows count replies, not user messages, so messages stays 1.
    assert s["totals"]["cost"] == pytest.approx(2.0) and s["messages"] == 1
    assert s["sessions"]["total"] == 1  # b had no activity


# -- the summary -----------------------------------------------------------------


def test_ranges_cut_deleted_chats_by_time_too():
    _session("old")
    _exchange("old", "2026-11-20 10:00:00", _usage(1.0))  # 21 days before NOW
    _session("new")
    _exchange("new", "2026-12-10 23:50:00", _usage(0.25))
    stats.refresh_session("old"), stats.refresh_session("new")
    db.delete_session("old")
    db.delete_session("new")

    assert usage_mod.summary("all", now=NOW)["totals"]["cost"] == pytest.approx(1.25)
    week = usage_mod.summary("7d", now=NOW)
    assert week["totals"]["cost"] == pytest.approx(0.25) and week["sessions"]["deleted"] == 1
    # Every day of the window is there, the empty ones as zeros.
    days = [d["day"] for d in week["by_day"]]
    assert days[0] == "2026-12-04" and days[-1] == "2026-12-11" and len(days) == 8
    assert sum(1 for d in week["by_day"] if d["messages"]) == 1
    # 23:50 UTC is the next morning in Kolkata: the deleted chat moves too.
    local = usage_mod.summary("7d", tz="Asia/Kolkata", now=NOW)
    assert [d["day"] for d in local["by_day"] if d["messages"]] == ["2026-12-11"]
    assert local["peak_hour"] == 5  # 05:20 IST
    assert usage_mod.summary("30d", now=NOW)["totals"]["cost"] == pytest.approx(1.25)


def test_a_quarter_hour_zone_lands_on_the_right_local_hour():
    """Nepal is UTC+05:45: 18:15 UTC is 00:00 the next day there."""
    _session("s")
    _exchange("s", "2026-12-10 18:15:00")
    stats.refresh_session("s")
    s = usage_mod.summary(tz="Asia/Kathmandu", now=NOW)
    assert [d["day"] for d in s["by_day"] if d["messages"]] == ["2026-12-11"] and s["peak_hour"] == 0


def test_sessions_split_by_mode_and_state():
    _session("chat1")
    _session("code1", folder="/a")
    _session("code2", folder="/b", schedule_id=3)
    for sid in ("chat1", "code1", "code2"):
        _exchange(sid, "2026-12-10 10:00:00")
        stats.refresh_session(sid)
    db.delete_session("code1")
    assert usage_mod.summary(now=NOW)["sessions"] == {
        "total": 3, "active": 2, "deleted": 1, "chat": 1, "code": 2, "scheduled": 1}


def test_legacy_ledger_is_in_the_totals_and_its_own_line():
    with db.connect() as conn:
        conn.execute("""INSERT INTO usage_ledger (day, model, turns, input_tokens, output_tokens, total_tokens, cost,
                        unpriced_turns) VALUES ('2026-12-09', 'gone', 3, 30, 3, 33, 0.75, 1)""")
    _session("s")
    _exchange("s", "2026-12-10 10:00:00", _usage(0.25))
    stats.refresh_session("s")
    s = usage_mod.summary(now=NOW)
    assert s["legacy"] == {"messages": 3, "input": 30, "output": 3, "total": 33, "cache_read": 0,
                           "cache_creation": 0, "cost": 0.75, "unpriced": 1}
    assert s["messages"] == 1 and s["replies"] == 1
    assert s["totals"]["cost"] == pytest.approx(1.0) and s["totals"]["unpriced"] == 1
    assert s["totals"]["total"] == 110 + 33
    assert {m["model"] for m in s["by_model"]} == {"gone", "m1"}
    assert s["totals"]["cost_by_kind"]["chat"] == pytest.approx(0.25)  # the ledger never said


def test_favorite_model_ranks_by_tokens_not_cost():
    """A free local model with more tokens beats an expensive cloud model."""
    _session("local")
    _exchange("local", "2026-12-10 10:00:00",
              {"input_tokens": 9000, "output_tokens": 1000, "total_tokens": 10000, "cost_usd": 0.0, "cost_known": True},
              model="qwen4-35b")
    _session("paid")
    _exchange("paid", "2026-12-10 11:00:00",
              {"input_tokens": 400, "output_tokens": 100, "total_tokens": 500, "cost_usd": 52.0, "cost_known": True},
              model="expensive-model")
    stats.refresh_session("local")
    stats.refresh_session("paid")

    s = usage_mod.summary(now=NOW)
    assert s["favorite_model"] == "qwen4-35b"
    assert [m["model"] for m in s["by_model"]] == ["qwen4-35b", "expensive-model"]


def test_api_shape_and_forget_deleted():
    from pos import app as app_mod

    _session("keep")
    _exchange("keep", "2026-12-10 10:00:00", _usage(0.1, rounds=[{"output_tokens": 50, "gen_ms": 1000}]),
              tool_calls_json=json.dumps([{"name": "grep", "args": {}}]))
    _session("gone")
    _exchange("gone", "2026-12-10 10:00:00", finish_reason="error")
    stats.refresh_session("keep")
    db.delete_session("gone")
    with db.connect() as conn:
        conn.execute("INSERT INTO usage_ledger (day, model, turns, cost) VALUES ('2026-12-09', 'x', 1, 1.0)")

    client = TestClient(app_mod.app)
    body = client.get("/usage", params={"range": "all", "tz": "UTC"}).json()
    for key in ("range", "sessions", "messages", "replies", "edits", "active_days", "peak_hour", "favorite_model",
                "totals", "tokens_per_sec", "tools", "outcomes", "by_day", "by_model", "legacy", "prices"):
        assert key in body, key
    assert set(body["totals"]["cost_by_kind"]) == {"chat", "compaction", "explore", "title", "other"}
    assert body["tokens_per_sec"] == 50.0
    assert body["tools"]["top"] == [{"name": "grep", "calls": 1}]
    assert body["outcomes"] == {"stopped": 0, "errors": 1, "rejected": 0}

    assert client.delete("/usage/deleted").json()["cleared"] == 2  # one stats row, one ledger row
    after = client.get("/usage").json()
    assert after["sessions"]["deleted"] == 0 and after["sessions"]["active"] == 1 and after["legacy"] is None

    exp = client.get("/usage/export", params={"tz": "UTC"})
    assert exp.status_code == 200
    assert "attachment" in exp.headers.get("content-disposition", "")
    assert exp.headers.get("cache-control") == "no-store"
    data = exp.json()
    assert "exported_at" in data and "summary" in data
    assert len(data["sessions"]) == 1 and data["sessions"][0]["id"] == "keep"
    assert len(data["sessions"][0]["turns"]) == 2
    assert "chat_usage" in data["sessions"][0]
    assert len(data["session_stats"]) == 1


def test_by_day_stays_chronological_with_positive_tz_and_legacy_row():
    """UTC-dated legacy rows on since.date() must stay sorted before later local days."""
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO usage_ledger (day, model, turns, input_tokens, output_tokens, total_tokens, cost) "
            "VALUES ('2026-12-04', 'legacy', 1, 10, 5, 15, 0.0)"
        )
    now = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)  # 2026-12-12 01:30 in Asia/Kolkata
    s = usage_mod.summary("7d", tz="Asia/Kolkata", now=now)
    days = [d["day"] for d in s["by_day"]]
    assert days == sorted(days)
    assert days[0] == "2026-12-04"


def test_metered_preserves_trace_reasoning_tokens_when_meter_reports_zero():
    from pos import app as app_mod

    trace_usage = {"input_tokens": 100, "output_tokens": 50, "reasoning_tokens": 42, "rounds": 1}
    measured = {
        "calls": 1,
        "input_tokens": 100,
        "output_tokens": 50,
        "total_tokens": 150,
        "cache_read": 0,
        "cache_creation": 0,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "cost_known": True,
        "estimated": False,
        "breakdown": {},
    }
    merged = app_mod._metered(trace_usage, measured)
    assert merged["reasoning_tokens"] == 42

    measured_nonzero = {**measured, "reasoning_tokens": 99}
    assert app_mod._metered(trace_usage, measured_nonzero)["reasoning_tokens"] == 99


def test_db_indexes_pragmas_and_project_sessions_cleanup():
    with db.connect() as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
        # PRAGMA synchronous=NORMAL is 1 in SQLite.
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        for expected in (
            "idx_sessions_created",
            "idx_sessions_folder_created",
            "idx_session_stats_last_active",
            "idx_session_stats_deleted",
            "idx_usage_ledger_day",
            "idx_schedules_enabled_next",
            "idx_schedule_runs_started",
            "idx_schedule_runs_status",
        ):
            assert expected in indexes, expected

        # Verify delete_session cleans up project_sessions rows when table exists.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS project_sessions (session_id TEXT PRIMARY KEY, project_id TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO sessions (id, title) VALUES ('ps-1', 'proj chat')")
        conn.execute("INSERT INTO project_sessions (session_id, project_id) VALUES ('ps-1', 'proj-1')")

    assert db.delete_session("ps-1") is True
    with db.connect() as conn:
        assert conn.execute("SELECT 1 FROM project_sessions WHERE session_id = 'ps-1'").fetchone() is None
