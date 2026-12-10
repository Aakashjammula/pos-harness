"""A scheduled run's cost and tokens come from every model call it made --
also when it fails, and when pos stops in the middle of it."""

from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from pos import config, db, models, pricing, schedules
from pos import when as w
from test_schedules import Reply, env, go, make, run_rows  # noqa: F401 -- env is a fixture

RATES = models.Rates(input=1.0, cached=1.0, cache_write=1.0, output=10.0)


@pytest.fixture
def priced(monkeypatch: pytest.MonkeyPatch):
    plan = pricing.Plan(short=RATES, long=RATES, long_threshold=None, context_window=None, known=True)
    monkeypatch.setattr(pricing, "plan_for", lambda *a, **k: plan)


class FailsSecond(Reply):
    """Asks for a tool (10k in, 100 out), then the provider fails."""

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        if len(messages) > 2:
            raise RuntimeError("upstream 500")
        msg = AIMessage("", tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "c1"}],
                        usage_metadata={"input_tokens": 10_000, "output_tokens": 100, "total_tokens": 10_100})
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_a_failed_run_still_records_what_it_spent(env, priced, monkeypatch):
    model = FailsSecond()
    monkeypatch.setattr(config, "build_model", lambda *a, **k: model)
    s = make(env, permission="full")
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "failed"
    # The first call, and the failed one's request (estimated: no usage).
    assert run["tokens"] > 10_100
    assert run["cost"] > (10_000 * 1.0 + 100 * 10.0) / 1e6


def test_usage_is_written_while_the_run_goes(env, priced, monkeypatch):
    seen: list[tuple] = []
    real = schedules._record_usage

    def spy(run_id, unattended):
        real(run_id, unattended)
        [row] = [r for r in run_rows(1) if r["id"] == run_id]
        seen.append((row["status"], row["tokens"]))

    monkeypatch.setattr(schedules, "_record_usage", spy)
    s = make(env)
    go(env, lambda sched: sched.run_now(s["id"]))
    assert seen and seen[0][0] == "running" and seen[0][1] is not None


def test_an_interrupted_run_keeps_its_tokens_for_the_daily_limit(env):
    """pos stopped mid-run: on the next start its tokens still count."""
    s = make(env)
    now = env["clock"]["now"]
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO schedule_runs (schedule_id, status, started_at, thread_id) VALUES (?, 'running', ?, 'th')",
            (s["id"], w.iso(now)),
        )
        conn.execute(
            "INSERT INTO turns (thread_id, role, text, usage_json) VALUES ('th', 'assistant', '', ?)",
            (json.dumps({"total_tokens": 4321}),),
        )
    env["sched"]._recover_db()
    [run] = run_rows(s["id"])
    assert run["status"] == "interrupted" and run["tokens"] == 4321
    assert schedules.tokens_today(now) == 4321
