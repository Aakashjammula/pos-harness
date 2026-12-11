"""Per-session usage counts that outlive the chat (the `session_stats` table).

The Usage page used to read the turns themselves, and a deleted chat's
turns are gone: it then survived only as day-and-model ledger rows, so
deleted chats lost their hour, their tools, their mode and everything else
the page shows. Here each session keeps one row of counts -- no text, no
titles, no tool arguments -- which deleting the chat leaves in place, so
active and deleted chats are counted the same way.

The row is recomputed from the session's turns and chat_usage rows whenever
they change, never incremented: a recompute is cheap for one chat, and
running it twice gives the same row, so a write path that refreshes too
often (or a crash between two writes) can't make the numbers drift.

Activity is kept per UTC quarter-hour (`activity_json`), each bucket a full
set of counts. That is what lets the page cut a rolling range and put each
message on the user's local day and hour for deleted chats too: every real
time zone is a whole number of quarter-hours off UTC, so a quarter-hour
lands on exactly one local hour.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from pos import db

# How activity is bucketed, in minutes. See the module docstring.
BUCKET_MINUTES = 15

# What pos itself stores as the user's turn for a plan card's answer
# (branches.PLAN_ANSWERS, "Keep planning: ..."): a button press, not a
# message the user wrote, so it is counted as a resume.
_PLAN_ANSWERS = ("Build it (Auto)", "Build it (ask each step)")


def bucket_of(created_at: str | None) -> str | None:
    """The UTC quarter-hour a stored timestamp falls in, as "YYYY-MM-DDTHH:MM".

    Args:
        created_at: SQLite's "YYYY-MM-DD HH:MM:SS" (UTC), as every table
            here stores it.
    """
    try:
        when = datetime.fromisoformat(created_at or "")
    except ValueError:
        return None
    return when.replace(minute=when.minute - when.minute % BUCKET_MINUTES).strftime("%Y-%m-%dT%H:%M")


def bucket_time(key: str) -> datetime:
    """A bucket key back as an aware UTC datetime (its start)."""
    return datetime.strptime(key, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)


def merge(into: dict, more: dict) -> dict:
    """Adds one counts dict to another, nested dicts key by key. Returns `into`."""
    for key, value in more.items():
        if isinstance(value, dict):
            merge(into.setdefault(key, {}), value)
        else:
            into[key] = into.get(key, 0) + value
    return into


def _add(counts: dict, path: tuple[str, ...], value: float) -> None:
    """counts[path[0]][path[1]]... += value, skipping zeros to keep rows small."""
    if not value:
        return
    for key in path[:-1]:
        counts = counts.setdefault(key, {})
    counts[path[-1]] = counts.get(path[-1], 0) + value


def _title_model(part: dict, fallback: str) -> str:
    """Which model a turn's title call ran on.

    Stored with the call since it was split out (app._add_title_usage);
    older turns don't say, and get the title model configured now -- the
    likeliest one, and never the chat's model, which made no such call.
    """
    if part.get("model"):
        return part["model"]
    from pos import config  # here: config reads the environment on import

    return config.split_model(config.TITLE_MODEL)[1] if config.TITLE_MODEL else fallback


def _model_call(counts: dict, model: str, usage: dict) -> None:
    """Tokens, cost and kinds of one call (or one turn's calls) on `model`."""
    breakdown = usage.get("breakdown") or {}
    cost = usage.get("cost_usd") or 0.0
    for key, field in (("input", "input_tokens"), ("output", "output_tokens"), ("total", "total_tokens"),
                       ("cache_read", "cache_read"), ("cache_creation", "cache_creation"),
                       ("reasoning", "reasoning_tokens")):
        _add(counts, (key,), usage.get(field) or 0)
    _add(counts, ("cost",), cost)
    if not db.cost_known(usage):
        _add(counts, ("unpriced",), 1)
    if breakdown:
        for kind, part in breakdown.items():
            _add(counts, ("kinds", kind), (part or {}).get("cost_usd") or 0.0)
    else:
        # Turns from before the breakdown: every call was the chat's.
        _add(counts, ("kinds", "chat"), cost)

    # Per model. A title call made on another model is that model's, not
    # the chat's (a cloud title model's cost must not show under a free
    # local one).
    title = breakdown.get("title") or {}
    t_in, t_out, t_cost = title.get("input_tokens") or 0, title.get("output_tokens") or 0, title.get("cost_usd") or 0.0
    _add(counts, ("models", model, "input"), (usage.get("input_tokens") or 0) - t_in)
    _add(counts, ("models", model, "output"), (usage.get("output_tokens") or 0) - t_out)
    _add(counts, ("models", model, "cost"), cost - t_cost)
    if title:
        other = _title_model(title, model)
        _add(counts, ("models", other, "input"), t_in)
        _add(counts, ("models", other, "output"), t_out)
        _add(counts, ("models", other, "cost"), t_cost)


def _reply(counts: dict, row: sqlite3.Row, usage: dict, answers_message: bool) -> None:
    """One assistant turn's counts."""
    model = row["model"] or "unknown"
    _model_call(counts, model, usage)
    if answers_message:
        _add(counts, ("replies",), 1)
        _add(counts, ("models", model, "replies"), 1)
    else:
        _add(counts, ("resumes",), 1)
    _add(counts, ("finish", row["finish_reason"] or "other"), 1)
    if usage.get("rejected_approval"):
        _add(counts, ("rejected",), 1)

    # Tokens per second: only rounds that were timed, over their own output.
    for rnd in usage.get("rounds") or []:
        if rnd.get("gen_ms"):
            for prefix in ((), ("models", model)):
                _add(counts, (*prefix, "gen_ms"), rnd["gen_ms"])
                _add(counts, (*prefix, "gen_output"), rnd.get("output_tokens") or 0)

    try:
        calls = json.loads(row["tool_calls_json"] or "[]")
    except ValueError:
        calls = []
    if not isinstance(calls, list):
        calls = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        _add(counts, ("tool_calls",), 1)
        _add(counts, ("tools", call.get("name") or "unknown"), 1)
        if call.get("error"):
            _add(counts, ("tool_errors",), 1)


def _is_message(row: sqlite3.Row) -> bool:
    text = row["text"] or ""
    return text not in _PLAN_ANSWERS and not text.startswith("Keep planning")


def activity(turns: list[sqlite3.Row], extra: list[sqlite3.Row]) -> dict[str, dict]:
    """A session's counts per UTC quarter-hour (see the module docstring).

    Args:
        turns: All the session's turns, every branch: a retried reply was
            billed as much as the one kept.
        extra: Its chat_usage rows (a /compact): spend, but no message.

    Returns:
        {bucket key: counts}. Counts hold only what is non-zero: messages,
        replies, resumes (an assistant turn that carries on after an
        approval or a plan answer, rather than answering a message), edits,
        tokens, cost, unpriced, kinds (cost per meter kind), tools,
        tool_calls, tool_errors, finish (per finish reason), rejected,
        gen_ms / gen_output (tokens per second) and models (per model).
    """
    by_id = {r["id"]: r for r in turns}
    buckets: dict[str, dict] = {}
    first_child: dict[Any, int] = {}  # parent id -> its first user turn

    for row in sorted(turns, key=lambda r: r["id"]):
        key = bucket_of(row["created_at"])
        if key is None:
            continue
        counts = buckets.setdefault(key, {})
        if row["role"] == "user":
            if _is_message(row):
                _add(counts, ("messages",), 1)
            # An edit or retry is a later user turn beside an earlier one.
            if row["parent_id"] in first_child:
                _add(counts, ("edits",), 1)
            else:
                first_child[row["parent_id"]] = row["id"]
            continue
        try:
            usage = json.loads(row["usage_json"]) if row["usage_json"] else {}
        except ValueError:
            usage = {}
        if not isinstance(usage, dict):
            usage = {}
        parent = by_id.get(row["parent_id"])
        answers = parent is None or (parent["role"] == "user" and _is_message(parent))
        _reply(counts, row, usage, answers)

    for row in extra:
        key = bucket_of(row["created_at"])
        if key is None:
            continue
        try:
            usage = json.loads(row["usage_json"])
        except (TypeError, ValueError):
            continue
        if not isinstance(usage, dict):
            continue
        if not usage.get("breakdown"):
            usage = {**usage, "breakdown": {row["kind"]: {"cost_usd": usage.get("cost_usd")}}}
        _model_call(buckets.setdefault(key, {}), row["model"] or "unknown", usage)

    return {k: v for k, v in buckets.items() if v}


def main_model(models: dict[str, dict]) -> str | None:
    """The model that answered most (then used most tokens)."""
    if not models:
        return None
    return max(models, key=lambda m: (models[m].get("replies", 0), models[m].get("input", 0) + models[m].get("output", 0)))


def refresh(conn: sqlite3.Connection, session_id: str) -> None:
    """Recomputes a session's stats row from its turns. Not committed.

    Does nothing for a session that no longer exists: its row, if any, is
    a deleted chat's and stays as it was when the chat was deleted.

    Args:
        conn: An open connection; the caller commits.
        session_id: The session (and thread) id.
    """
    session = conn.execute(
        "SELECT folder, schedule_id, created_at FROM sessions WHERE id = ?", (session_id,)
    ).fetchone()
    if session is None:
        return
    turns = conn.execute("SELECT * FROM turns WHERE thread_id = ?", (session_id,)).fetchall()
    extra = conn.execute(
        "SELECT kind, model, usage_json, created_at FROM chat_usage WHERE thread_id = ?", (session_id,)
    ).fetchall()
    buckets = activity(turns, extra)
    total: dict = {}
    for counts in buckets.values():
        merge(total, counts)
    stamps = [r["created_at"] for r in [*turns, *extra] if r["created_at"]]
    finish = total.get("finish", {})

    row = {
        "session_id": session_id,
        "mode": "chat" if session["folder"] is None else "code",
        "scheduled": int(session["schedule_id"] is not None),
        "created_at": session["created_at"],
        "last_active_at": max(stamps) if stamps else None,
        "model": main_model(total.get("models", {})),
        "user_messages": total.get("messages", 0),
        "replies": total.get("replies", 0),
        "resumes": total.get("resumes", 0),
        "edits": total.get("edits", 0),
        "tool_calls": total.get("tool_calls", 0),
        "tool_errors": total.get("tool_errors", 0),
        "stops": finish.get("stopped", 0),
        "errors": finish.get("error", 0),
        "rejected": total.get("rejected", 0),
        "input_tokens": total.get("input", 0),
        "output_tokens": total.get("output", 0),
        "total_tokens": total.get("total", 0),
        "cache_read": total.get("cache_read", 0),
        "cache_creation": total.get("cache_creation", 0),
        "reasoning_tokens": total.get("reasoning", 0),
        "cost": total.get("cost", 0.0),
        "unpriced": total.get("unpriced", 0),
        "gen_ms": total.get("gen_ms", 0),
        "gen_output_tokens": total.get("gen_output", 0),
        "models_json": json.dumps(total.get("models", {})),
        "tools_json": json.dumps(total.get("tools", {})),
        "finish_json": json.dumps(finish),
        "cost_kinds_json": json.dumps(total.get("kinds", {})),
        "activity_json": json.dumps(buckets),
    }
    names = list(row)
    # Upsert, keeping deleted_at: a refresh never brings a deleted chat back.
    conn.execute(
        f"""INSERT INTO session_stats ({", ".join(names)}, updated_at)
            VALUES ({", ".join("?" * len(names))}, datetime('now'))
            ON CONFLICT(session_id) DO UPDATE SET
            {", ".join(f"{n} = excluded.{n}" for n in names[1:])}, updated_at = excluded.updated_at""",  # noqa: S608 -- names are ours
        tuple(row.values()),
    )


def refresh_session(session_id: str | None) -> None:
    """`refresh` on its own connection, committed. For callers outside a
    transaction (the end of a turn, a title, a /compact)."""
    if not session_id:
        return
    with db.connect() as conn:
        refresh(conn, session_id)


def backfill(conn: sqlite3.Connection) -> int:
    """Creates the rows for sessions that have none (every session, on the
    first start after this table was added). Not committed.

    Returns:
        How many rows were made.
    """
    missing = [
        r["id"] for r in conn.execute(
            "SELECT id FROM sessions WHERE id NOT IN (SELECT session_id FROM session_stats)"
        ).fetchall()
    ]
    for session_id in missing:
        refresh(conn, session_id)
    return len(missing)
