"""Usage statistics for the Usage page, from the `session_stats` rows.

Every chat, existing or deleted, has one such row (stats.py), with its
activity per UTC quarter-hour: a range and a time zone apply the same way to
both, which is the point -- deleting a chat must not change what the page
says was spent, or when.

Chats deleted before session_stats existed left only `usage_ledger` rows
(per UTC day and model, counts only). They are still in the totals -- the
provider billed for them -- and shown as one line, since which chats, hours
and tools they were was never kept.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pos import db
from pos import stats

# How far back each range goes, back from now. None = everything.
RANGES: dict[str, timedelta | None] = {"all": None, "30d": timedelta(days=30), "7d": timedelta(days=7)}

# The meter kinds (meter.py) the page breaks cost into. Anything else (a
# retried empty reply) is in the total and under "other".
COST_KINDS = ("chat", "compaction", "explore", "title")

TOP_TOOLS = 8


def zone(name: str | None) -> tzinfo:
    """The user's time zone from an IANA name (e.g. "Asia/Kolkata"), which
    the browser sends so days and the peak hour are its own, not UTC's.

    No name, or one this machine doesn't know, is UTC: what the page showed
    before it sent one, and better than refusing to show anything.
    """
    if not name:
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def _in_range(conn, since: datetime | None) -> tuple[dict, dict[str, dict], Counter]:
    """Every session's activity since `since`, merged.

    Returns:
        (all counts merged, counts per bucket merged across sessions,
        sessions active in range by kind: total, active, deleted, chat,
        code, scheduled).
    """
    total: dict = {}
    per_bucket: dict[str, dict] = {}
    sessions: Counter = Counter()
    if since is not None:
        cutoff = since.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            "SELECT mode, scheduled, deleted_at, activity_json FROM session_stats "
            "WHERE last_active_at >= ? OR last_active_at IS NULL",
            (cutoff,),
        )
    else:
        rows = conn.execute("SELECT mode, scheduled, deleted_at, activity_json FROM session_stats")
    for row in rows:
        try:
            buckets = json.loads(row["activity_json"] or "{}")
        except ValueError:
            continue
        if not isinstance(buckets, dict):
            continue
        seen = False
        for key, counts in buckets.items():
            if not isinstance(counts, dict):
                continue
            try:
                bt = stats.bucket_time(key)
            except ValueError:
                continue
            if since is not None and bt < since:
                continue
            seen = True
            stats.merge(total, counts)
            stats.merge(per_bucket.setdefault(key, {}), counts)
        # A session counts in a range it was active in, not one it was made in.
        if seen:
            sessions["total"] += 1
            sessions["deleted" if row["deleted_at"] else "active"] += 1
            sessions[row["mode"]] += 1
            if row["scheduled"]:
                sessions["scheduled"] += 1
    return total, per_bucket, sessions


def _legacy(conn, since: datetime | None) -> list[dict]:
    """Ledger rows (chats deleted before session_stats) in range: by UTC day,
    so a range cuts them at the day, not the hour."""
    sql = """SELECT day, model, turns, input_tokens, output_tokens, total_tokens, cache_read, cache_creation, cost,
                    unpriced_turns FROM usage_ledger"""
    params: tuple = ()
    if since is not None:
        sql += " WHERE day >= ?"
        params = (since.date().isoformat(),)
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _days(first: date, last: date) -> list[str]:
    return [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]


def _speed(gen_ms: float, output: float) -> float | None:
    """Tokens per second over the time spent generating: total output over
    total time, so a long reply weighs more than a short one."""
    return round(output / (gen_ms / 1000), 1) if gen_ms else None


def summary(range_key: str = "all", tz: str | None = None, now: datetime | None = None) -> dict:
    """Aggregate usage for one time range.

    The ranges are rolling windows back from now (the last 7 x 24 hours),
    the same instant wherever you are, so they need no time zone; the days
    and the hour each message is put in do, and use `tz` -- for deleted
    chats as for the rest. Older deleted chats (the ledger) keep only a UTC
    day: they stay on it whatever `tz`, and add no peak-hour vote.

    Args:
        range_key: One of `RANGES` ("all", "30d", "7d"). Unknown values
            fall back to "all".
        tz: The user's IANA time zone; see `zone`. None means UTC.
        now: For tests; the current time.

    Returns:
        Sessions (active/deleted, chat/code), messages and replies, totals
        with cost per kind, tokens per second, tools, outcomes (stops,
        errors, rejected approvals), a per-day series with every day of the
        range, a per-model breakdown, the peak hour, and the legacy line.
    """
    range_key = range_key if range_key in RANGES else "all"
    local_tz = zone(tz)
    now = now or datetime.now(UTC)
    since = now - RANGES[range_key] if RANGES[range_key] else None

    conn = db.connect()
    try:
        total, per_bucket, sessions = _in_range(conn, since)
        ledger = _legacy(conn, since)
    finally:
        conn.close()

    by_day: dict[str, dict] = {}
    hours: Counter = Counter()

    def day_bucket(day: str) -> dict:
        return by_day.setdefault(day, {"input": 0, "output": 0, "messages": 0, "cost": 0.0})

    for key, counts in per_bucket.items():
        when = stats.bucket_time(key).astimezone(local_tz)
        b = day_bucket(when.date().isoformat())
        b["input"] += counts.get("input", 0)
        b["output"] += counts.get("output", 0)
        b["messages"] += counts.get("messages", 0)
        b["cost"] += counts.get("cost", 0.0)
        # The peak hour is when messages are sent.
        if counts.get("messages"):
            hours[when.hour] += counts["messages"]

    models: dict[str, dict] = {}
    for name, m in total.get("models", {}).items():
        models[name] = {"input": m.get("input", 0), "output": m.get("output", 0), "messages": m.get("replies", 0),
                        "cost": m.get("cost", 0.0), "tokens_per_sec": _speed(m.get("gen_ms", 0), m.get("gen_output", 0))}

    legacy = {"messages": 0, "input": 0, "output": 0, "total": 0, "cache_read": 0, "cache_creation": 0,
              "cost": 0.0, "unpriced": 0}
    for row in ledger:
        legacy["messages"] += row["turns"]
        legacy["input"] += row["input_tokens"]
        legacy["output"] += row["output_tokens"]
        legacy["total"] += row["total_tokens"]
        legacy["cache_read"] += row["cache_read"]
        legacy["cache_creation"] += row["cache_creation"]
        legacy["cost"] += row["cost"]
        legacy["unpriced"] += row["unpriced_turns"] or 0
        b = day_bucket(row["day"])
        b["input"] += row["input_tokens"]
        b["output"] += row["output_tokens"]
        b["messages"] += row["turns"]
        b["cost"] += row["cost"]
        m = models.setdefault(row["model"] or "unknown",
                              {"input": 0, "output": 0, "messages": 0, "cost": 0.0, "tokens_per_sec": None})
        m["input"] += row["input_tokens"]
        m["output"] += row["output_tokens"]
        m["messages"] += row["turns"]
        m["cost"] += row["cost"]

    model_total = sum(m["input"] + m["output"] for m in models.values()) or 1
    by_model = sorted(
        ({"model": name, **vals, "share": (vals["input"] + vals["output"]) / model_total} for name, vals in models.items()),
        # Rank by token volume (replies on tie), never cost -- local models are $0.
        key=lambda m: (m["input"] + m["output"], m["messages"]),
        reverse=True,
    )

    # Every day of the range, the empty ones too: a gap is information.
    active = {d for d, v in by_day.items() if v["input"] or v["output"] or v["messages"] or v["cost"]}
    today = now.astimezone(local_tz).date()
    first = since.astimezone(local_tz).date() if since else (min(map(date.fromisoformat, by_day)) if by_day else None)
    days = _days(min(first, today), today) if first else []
    days = sorted(set(days) | set(by_day))  # keep chronological order even with UTC-dated legacy rows or clock skew

    kinds = total.get("kinds", {})
    cost = total.get("cost", 0.0) + legacy["cost"]
    by_kind = {k: kinds.get(k, 0.0) for k in COST_KINDS}
    by_kind["other"] = max(total.get("cost", 0.0) - sum(by_kind.values()), 0.0)
    finish = total.get("finish", {})
    tools = Counter(total.get("tools", {}))

    return {
        "range": range_key,
        "sessions": {k: sessions.get(k, 0) for k in ("total", "active", "deleted", "chat", "code", "scheduled")},
        # Messages the user sent (session_stats only; legacy ledger rows counted
        # assistant replies, not user messages, so they stay on the legacy line).
        # Carrying on after an approval or plan answer is neither.
        "messages": total.get("messages", 0),
        "replies": total.get("replies", 0),
        "edits": total.get("edits", 0),
        "active_days": len(active),
        "peak_hour": hours.most_common(1)[0][0] if hours else None,
        "favorite_model": by_model[0]["model"] if by_model else None,
        "totals": {
            "input": total.get("input", 0) + legacy["input"],
            "output": total.get("output", 0) + legacy["output"],
            "total": total.get("total", 0) + legacy["total"],
            "cache_read": total.get("cache_read", 0) + legacy["cache_read"],
            "cache_creation": total.get("cache_creation", 0) + legacy["cache_creation"],
            "reasoning": total.get("reasoning", 0),
            "cost": cost,
            # Replies and calls whose cost was unknown or only partly known:
            # `cost` leaves (some of) them out.
            "unpriced": total.get("unpriced", 0) + legacy["unpriced"],
            # Of `cost`, by what it was spent on (the legacy ledger never
            # said, so its cost is in `cost` and in none of these).
            "cost_by_kind": by_kind,
        },
        # Weighted: all output over all generating time (see _speed).
        "tokens_per_sec": _speed(total.get("gen_ms", 0), total.get("gen_output", 0)),
        "tools": {
            "calls": total.get("tool_calls", 0),
            "errors": total.get("tool_errors", 0),
            "top": [{"name": n, "calls": c} for n, c in tools.most_common(TOP_TOOLS)],
        },
        "outcomes": {
            "stopped": finish.get("stopped", 0),
            "errors": finish.get("error", 0),
            "rejected": total.get("rejected", 0),
        },
        "by_day": [{"day": d, **by_day.get(d, {"input": 0, "output": 0, "messages": 0, "cost": 0.0})} for d in days],
        "by_model": by_model,
        # Chats deleted before per-chat stats were kept: in every total
        # above, shown as one line since nothing else about them is known.
        "legacy": legacy if ledger else None,
    }
