"""The Usage page puts days and the peak hour in the user's time zone, and
breaks out what the explore subagent cost."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from pos import db, stats
from pos import usage as usage_mod


def _turn(created_at: str, usage: dict | None = None) -> None:
    """A message and its reply at `created_at`, in chat "s"."""
    usage = usage or {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11, "cost_usd": 0.01}
    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO sessions (id, title) VALUES ('s', 'x')")
        user = conn.execute(
            "INSERT INTO turns (thread_id, role, text, created_at) VALUES ('s', 'user', 'hi', ?)", (created_at,)
        ).lastrowid
        conn.execute(
            """INSERT INTO turns (thread_id, role, text, usage_json, parent_id, created_at)
               VALUES ('s', 'assistant', '', ?, ?, ?)""",
            (json.dumps(usage), user, created_at),
        )
        stats.refresh(conn, "s")


def test_without_a_time_zone_days_and_hours_are_utc():
    _turn("2026-12-10 20:00:00")
    s = usage_mod.summary()
    assert s["by_day"][0]["day"] == "2026-12-10" and s["by_day"][0]["messages"] == 1
    assert s["peak_hour"] == 20


def test_a_time_zone_moves_the_day_and_peak_hour():
    # 20:00 UTC is 01:30 the next morning in Kolkata (UTC+05:30).
    _turn("2026-12-10 20:00:00")
    s = usage_mod.summary(tz="Asia/Kolkata")
    assert s["by_day"][0]["day"] == "2026-12-11" and s["by_day"][0]["messages"] == 1
    assert s["peak_hour"] == 1


def test_a_time_zone_behind_utc_moves_back_a_day():
    _turn("2026-12-11 02:00:00")
    s = usage_mod.summary(tz="America/New_York")  # UTC-5 in December
    assert s["by_day"][0]["day"] == "2026-12-10" and s["by_day"][0]["messages"] == 1
    assert s["peak_hour"] == 21


def test_an_unknown_time_zone_falls_back_to_utc():
    _turn("2026-12-10 20:00:00")
    s = usage_mod.summary(tz="Not/AZone")
    assert s["peak_hour"] == 20 and s["by_day"][0]["day"] == "2026-12-10"


def test_deleted_chats_move_with_the_time_zone_too():
    """session_stats keeps the quarter-hour, so a deleted chat lands on the
    same local day and hour as it did before it was deleted."""
    _turn("2026-12-10 20:00:00")
    db.delete_session("s")
    s = usage_mod.summary(tz="Asia/Kolkata")
    assert s["by_day"][0]["day"] == "2026-12-11" and s["by_day"][0]["messages"] == 1
    assert s["peak_hour"] == 1


def test_older_deleted_chats_stay_on_their_utc_day():
    """The legacy ledger keeps no hour, so there is nothing to shift by."""
    with db.connect() as conn:
        conn.execute("INSERT INTO usage_ledger (day, model, turns, input_tokens) VALUES ('2026-12-10', 'm', 2, 5)")
    s = usage_mod.summary(tz="Asia/Kolkata")
    assert s["by_day"][0] == {"day": "2026-12-10", "input": 5, "output": 0, "messages": 2, "cost": 0.0}
    assert s["peak_hour"] is None


def test_usage_endpoint_takes_tz():
    from pos import app as app_mod

    _turn("2026-12-10 20:00:00")
    client = TestClient(app_mod.app)
    assert client.get("/usage", params={"tz": "Asia/Kolkata"}).json()["peak_hour"] == 1
    assert client.get("/usage").json()["peak_hour"] == 20


def test_explore_cost_is_its_own_part_of_the_total():
    _turn(
        "2026-12-10 20:00:00",
        {"input_tokens": 30, "output_tokens": 3, "total_tokens": 33, "cost_usd": 0.5, "cost_known": True,
         "breakdown": {"chat": {"cost_usd": 0.2}, "explore": {"cost_usd": 0.3}}},
    )
    totals = usage_mod.summary()["totals"]
    assert totals["cost"] == pytest.approx(0.5)
    assert totals["cost_by_kind"]["explore"] == pytest.approx(0.3)
    assert totals["cost_by_kind"]["chat"] == pytest.approx(0.2)
    assert totals["cost_by_kind"]["compaction"] == 0
