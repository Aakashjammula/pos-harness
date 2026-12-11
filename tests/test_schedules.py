"""Scheduled tasks: the time maths, the timer, startup, unattended runs, the API."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import config, db, folders, sandbox, schedules
from pos import when as w

UTC = timezone.utc
NY = "America/New_York"


# -- the "when" format ----------------------------------------------------


def test_parse_and_describe():
    assert w.describe(w.parse("daily 08:00")) == "Every day at 08:00"
    assert w.describe(w.parse("Weekdays 8:05")) == "Weekdays at 08:05"
    assert w.describe(w.parse("weekly mon,fri 17:00")) == "Every Mon, Fri at 17:00"
    assert w.describe(w.parse("every 2 hours")) == "Every 2 hours"
    assert w.describe(w.parse("every 30 minutes")) == "Every 30 minutes"


@pytest.mark.parametrize("bad", ["", "daily", "daily 25:00", "weekly funday 09:00", "every 10 minutes", "hourly", "every 2 days"])
def test_parse_refuses_bad_specs(bad):
    with pytest.raises(w.WhenError):
        w.parse(bad)


def test_next_after_daily_weekdays_and_weekly():
    # Fri 2026-12-04 12:00 in New York (17:00 UTC).
    fri_noon = datetime(2026, 12, 4, 17, 0, tzinfo=UTC)
    assert w.next_after(w.parse("daily 08:00"), NY, fri_noon) == datetime(2026, 12, 5, 13, 0, tzinfo=UTC)
    # Weekdays skip the weekend: Monday.
    assert w.next_after(w.parse("weekdays 08:00"), NY, fri_noon) == datetime(2026, 12, 7, 13, 0, tzinfo=UTC)
    # Weekly on Wednesday: the next Wednesday, not tomorrow.
    assert w.next_after(w.parse("weekly wed 09:30"), NY, fri_noon) == datetime(2026, 12, 9, 14, 30, tzinfo=UTC)
    # Every 2 hours from local midnight: 12:00 is a slot, so 14:00 is next.
    assert w.next_after(w.parse("every 2 hours"), NY, fri_noon) == datetime(2026, 12, 4, 19, 0, tzinfo=UTC)


def test_dst_spring_forward_runs_once_at_the_shifted_time():
    # 2026-03-08: New York skips 02:00-03:00. 02:30 doesn't exist that day.
    before = datetime(2026, 3, 8, 5, 0, tzinfo=UTC)  # 00:00 EST
    first = w.next_after(w.parse("daily 02:30"), NY, before)
    assert first == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)  # 03:30 EDT
    # And the next day is back to 02:30 local, now EDT.
    assert w.next_after(w.parse("daily 02:30"), NY, first) == datetime(2026, 3, 9, 6, 30, tzinfo=UTC)
    # A normal time across the change keeps its wall-clock time.
    assert w.next_after(w.parse("daily 08:00"), NY, before) == datetime(2026, 3, 8, 12, 0, tzinfo=UTC)


def test_dst_fall_back_runs_once():
    # 2026-11-01: 01:30 happens twice in New York; it runs the first time only.
    before = datetime(2026, 11, 1, 4, 0, tzinfo=UTC)  # 00:00 EDT
    first = w.next_after(w.parse("daily 01:30"), NY, before)
    assert first == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)  # 01:30 EDT
    second = w.next_after(w.parse("daily 01:30"), NY, first)
    assert second == datetime(2026, 11, 2, 6, 30, tzinfo=UTC)  # the next day, 01:30 EST


def test_last_at_or_before_respects_the_day_of_week():
    thu = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)  # Thursday 10:00 New York
    assert w.last_at_or_before(w.parse("weekly mon 08:00"), NY, thu) == datetime(2026, 12, 7, 13, 0, tzinfo=UTC)


# -- the timer -------------------------------------------------------------


class Reply(BaseChatModel):
    """Answers with a fixed text; can first ask for one tool call."""

    text: str = "all good"
    call: dict | None = None
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "reply"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Reply":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        Reply.seen.append(messages)
        if self.call and not isinstance(messages[-1], ToolMessage):
            msg = AIMessage("", tool_calls=[{**self.call, "id": f"c{len(messages)}"}])
        else:
            msg = AIMessage(self.text)
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    model = Reply()
    Reply.seen = []
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: model)
    app_mod.app.state.checkpointer = InMemorySaver()
    folder = tmp_path / "project"
    folder.mkdir()
    folders.remember(str(folder))
    clock = {"now": datetime(2026, 12, 8, 15, 0, tzinfo=UTC)}  # Tuesday 10:00 New York
    sched = schedules.Scheduler(now=lambda: clock["now"])
    monkeypatch.setattr(schedules, "scheduler", sched)
    return {"folder": folder, "clock": clock, "sched": sched, "model": model}


def make(env, **fields) -> dict:
    base = {"name": "Check", "prompt": "Look around.", "folder": str(env["folder"]), "model": "lmstudio:x",
            "when_spec": "daily 08:00", "timezone": NY}
    return schedules.create({**base, **fields}, now=env["clock"]["now"])


def run_rows(schedule_id: int) -> list[dict]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM schedule_runs WHERE schedule_id = ? ORDER BY id", (schedule_id,))]


def set_next(schedule_id: int, moment: datetime) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE schedules SET next_run_at = ? WHERE id = ?", (w.iso(moment), schedule_id))


def go(env, fn):
    """Runs `fn(scheduler)` on an event loop, then waits for its runs."""
    async def main():
        env["sched"].attach()
        out = fn(env["sched"])
        if asyncio.iscoroutine(out):
            out = await out
        await env["sched"].wait_idle()
        return out

    return asyncio.run(main())


def test_claim_lets_only_one_start():
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO schedules (name, prompt, folder, when_spec, timezone, next_run_at) VALUES ('a','b','c','daily 08:00','UTC','t1')"
        )
        assert schedules.claim(conn, 1, "t1", "t2") is True
        assert schedules.claim(conn, 1, "t1", "t3") is False  # someone already moved it


def test_a_due_schedule_runs_once_even_if_ticked_twice(env):
    s = make(env)
    env["clock"]["now"] = datetime.fromisoformat(s["next_run_at"]) + timedelta(seconds=5)

    async def two_ticks(sched):
        return await sched.tick() + await sched.tick()

    started = go(env, two_ticks)
    assert len(started) == 1
    [run] = run_rows(s["id"])
    assert run["status"] == "done" and run["due_at"] == s["next_run_at"]
    assert schedules.get(s["id"])["next_run_at"] > w.iso(env["clock"]["now"])


def test_a_run_makes_a_marked_unread_chat(env):
    s = make(env, name="Briefing")
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "done", run["error"]
    with db.connect() as conn:
        chat = dict(conn.execute("SELECT * FROM sessions WHERE id = ?", (run["thread_id"],)).fetchone())
        turns = conn.execute("SELECT role, text FROM turns WHERE thread_id = ?", (run["thread_id"],)).fetchall()
    assert chat["schedule_id"] == s["id"] and chat["unread"] == 1
    assert chat["title"].startswith("⏰ Briefing · ")
    assert [t["role"] for t in turns] == ["user", "assistant"] and turns[1]["text"] == "all good"
    assert schedules.NOTHING_NEW in turns[0]["text"]  # the model is told how to say "nothing new"


def test_nothing_new_is_marked_read(env):
    env["model"].text = "NOTHING_NEW - all quiet."
    s = make(env)
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    with db.connect() as conn:
        assert conn.execute("SELECT unread FROM sessions WHERE id = ?", (run["thread_id"],)).fetchone()[0] == 0


def test_overlapping_run_is_skipped(env):
    s = make(env)
    with db.connect() as conn:
        schedules._add_run(conn, s["id"], "earlier", "running")
    env["clock"]["now"] = datetime.fromisoformat(s["next_run_at"]) + timedelta(seconds=1)
    assert go(env, lambda sched: sched.tick()) == []
    assert [r["status"] for r in run_rows(s["id"])] == ["running", "skipped"]


def test_a_missing_folder_fails_without_a_chat(env):
    s = make(env)
    env["folder"].rmdir()
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "failed" and "no longer exists" in run["error"] and run["thread_id"] is None


def test_enabling_does_not_fire_at_once(env):
    s = make(env)
    schedules.update(s["id"], {"enabled": False}, now=env["clock"]["now"])
    env["clock"]["now"] += timedelta(days=3)  # several run times pass while it is off
    on = schedules.update(s["id"], {"enabled": True}, now=env["clock"]["now"])
    assert on["next_run_at"] > w.iso(env["clock"]["now"])
    assert go(env, lambda sched: sched.tick()) == []


# -- startup ---------------------------------------------------------------


def test_restart_marks_running_runs_interrupted(env):
    s = make(env)
    with db.connect() as conn:
        schedules._add_run(conn, s["id"], "x", "running")
    env["sched"]._recover_db()
    assert run_rows(s["id"])[0]["status"] == "interrupted"


def test_startup_catches_up_once_for_the_latest_missed_time(env):
    s = make(env)  # daily 08:00, catch-up on by default
    set_next(s["id"], env["clock"]["now"] - timedelta(days=3))
    go(env, lambda sched: sched.recover())
    [run] = run_rows(s["id"])
    # Today's 08:00 New York (13:00 UTC): the latest missed time, run once.
    assert run["status"] == "done" and run["due_at"] == "2026-12-08T13:00:00+00:00"
    assert schedules.get(s["id"])["next_run_at"] == "2026-12-09T13:00:00+00:00"


def test_startup_catch_up_respects_the_day_of_week(env):
    s = make(env, when_spec="weekly fri 17:00")
    set_next(s["id"], env["clock"]["now"] - timedelta(days=5))
    go(env, lambda sched: sched.recover())
    [run] = run_rows(s["id"])
    assert run["due_at"] == "2026-12-04T22:00:00+00:00"  # last Friday 17:00 New York


def test_startup_records_missed_without_catch_up(env):
    s = make(env, when_spec="every 2 hours")
    assert s["catch_up"] is False  # the default for intervals
    set_next(s["id"], env["clock"]["now"] - timedelta(hours=5))
    go(env, lambda sched: sched.recover())
    assert [r["status"] for r in run_rows(s["id"])] == ["missed"]
    assert schedules.get(s["id"])["next_run_at"] > w.iso(env["clock"]["now"])


def test_startup_catch_up_only_within_the_window(env, monkeypatch):
    monkeypatch.setattr(schedules, "CATCH_UP_WINDOW", timedelta(days=1))
    s = make(env, when_spec="weekly sat 09:00")  # last Saturday: 3 days ago
    set_next(s["id"], env["clock"]["now"] - timedelta(days=3))
    go(env, lambda sched: sched.recover())
    assert [r["status"] for r in run_rows(s["id"])] == ["missed"]


# -- nobody there to approve -------------------------------------------------


def test_read_only_refuses_a_write(env):
    env["model"].call = {"name": "write_file", "args": {"file_path": "/note.txt", "content": "hi"}}
    s = make(env, permission="read_only")
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "done", run["error"]
    assert not (env["folder"] / "note.txt").exists()
    results = [m.content for m in Reply.seen[-1] if isinstance(m, ToolMessage)]
    assert any("No one is present to approve" in str(r) for r in results)


def test_full_lets_a_write_through(env):
    env["model"].call = {"name": "write_file", "args": {"file_path": "/note.txt", "content": "hi"}}
    s = make(env, permission="full")
    go(env, lambda sched: sched.run_now(s["id"]))
    assert (env["folder"] / "note.txt").read_text() == "hi"


def test_decide_refuses_everything_but_allowed_browsing():
    items = [{"tool": "execute", "args": {"command": "ls"}}, {"tool": "delete", "args": {"path": "/a"}}]
    decisions = schedules.decide({"allow_browser": True, "folder": "/x"}, items)
    assert [d["type"] for d in decisions] == ["reject", "reject"]
    assert decisions[0]["message"] == schedules.NOBODY_THERE


# -- the API ---------------------------------------------------------------


def test_api_validates_and_manages_schedules(env):
    with TestClient(app_mod.app) as client:
        good = {"name": "Daily", "prompt": "Summarise.", "folder": str(env["folder"]), "model": "lmstudio:x",
                "when_spec": "weekdays 08:00", "timezone": NY}
        for bad, word in (
            ({"when_spec": "sometimes"}, "Use one of"),
            ({"when_spec": "every 5 minutes"}, "15 minutes"),
            ({"folder": str(env["folder"].parent)}, "opened"),
            ({"timezone": "Mars/Base"}, "time zone"),
            ({"model": "openai:gpt-x"}, "OPENAI_API_KEY"),
        ):
            r = client.post("/schedules", json={**good, **bad})
            assert r.status_code == 422, bad
            assert word in json.dumps(r.json()), r.json()
        made = client.post("/schedules", json=good).json()
        assert made["when_text"] == "Weekdays at 08:00" and made["catch_up"] is True and made["permission"] == "read_only"
        assert client.get("/schedules").json()["schedules"][0]["id"] == made["id"]
        changed = client.patch(f"/schedules/{made['id']}", json={"enabled": False}).json()
        assert changed["enabled"] is False
        assert client.get(f"/schedules/{made['id']}/runs").json() == {"runs": []}
        assert "last_tick" in client.get("/schedules/status").json()
        assert client.delete(f"/schedules/{made['id']}").status_code == 200
        assert client.get(f"/schedules/{made['id']}/runs").status_code == 404


# -- scheduling from a chat ---------------------------------------------------


def _send(folder: Path, thread_id: str | None, message: str = "", resume: dict | None = None, mode: str = "full"):
    async def run():
        body = app_mod.ChatBody(message=message, folder=str(folder), thread_id=thread_id, model="lmstudio:x",
                                resume=resume, permission_mode=mode)
        response = await app_mod.chat_stream(body)
        return [c async for c in response.body_iterator]

    return dict(schedules._events(asyncio.run(run())))


def test_schedule_task_tool_asks_first_even_in_full_mode(env):
    env["model"].call = {"name": "schedule_task", "args": {
        "name": "Morning", "prompt": "Brief me.", "when": "weekdays 08:00"}}
    first = _send(env["folder"], None, "brief me every weekday morning")
    assert first["done"]["finish_reason"] == "approval"
    assert first["done"]["approval"]["tool"] == "schedule_task"
    assert schedules.list_all() == []  # nothing until the user says yes

    after = _send(env["folder"], first["session"]["id"], resume={"decision": "approve", "always": True})
    [made] = schedules.list_all()
    assert made["name"] == "Morning" and made["folder"] == str(env["folder"]) and made["model"] == "lmstudio:x"
    results = [str(m.content) for m in Reply.seen[-1] if isinstance(m, ToolMessage)]
    assert any(r.startswith("Scheduled ✓ next run") for r in results)
    assert after["done"]["finish_reason"] != "approval"
    assert "schedule_task" not in db.allowed_tools(first["session"]["id"])  # "always" never sticks


@pytest.mark.skipif(not sandbox.status().ok, reason="no shell sandbox here")
def test_read_only_runs_commands_on_a_read_only_folder(env):
    """21: a read-only task may run tests; its commands can't change the folder."""
    (env["folder"] / "keep.txt").write_text("same")
    command = "cat keep.txt; echo changed > keep.txt; echo x > new.txt; echo tmp > /tmp/t && cat /tmp/t"
    env["model"].call = {"name": "execute", "args": {"command": command}}
    s = make(env, permission="read_only")
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "done", run["error"]
    results = [str(m.content) for m in Reply.seen[-1] if isinstance(m, ToolMessage)]
    assert any("same" in r and "Read-only file system" in r and "tmp" in r for r in results), results
    assert (env["folder"] / "keep.txt").read_text() == "same" and not (env["folder"] / "new.txt").exists()
