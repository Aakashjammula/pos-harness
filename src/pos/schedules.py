"""Scheduled tasks: a prompt that runs on its own at set times.

Each run is an ordinary chat (app.run_turn, the same path as typing it),
started by a timer instead of a browser, in a new chat titled
"⏰ <name> · <date>" and marked unread until opened.

The timer is one asyncio loop in the server (Scheduler). Each tick it takes
the schedules that are due and claims each one by moving its next_run_at on
-- an UPDATE that only succeeds if nobody moved it first -- so a schedule
never starts twice for one time, whatever else is ticking. It sleeps until
the next one is due, at most a minute: a laptop that slept through a run
notices within a minute of waking, because each tick reads the wall clock.

Nobody watches a scheduled run, so nobody can answer an approval. Those are
answered here (decide), by the schedule's permission:

    read_only   may look, never change: every write, edit, delete and
                outside connector call is refused. Shell commands run (tests,
                say), with the folder mounted read-only -- refused when
                there is no sandbox to do that.
    auto        what Auto mode runs on its own runs; what it would ask about
                is refused.
    full        everything runs, except shell commands when there is no
                sandbox and files that run later outside it -- refused.

The browser connector is only offered when the schedule allows it.

When pos was closed at a run time, startup decides (recover): a schedule
that catches up runs once, for the latest time it missed, if that was within
CATCH_UP_WINDOW; anything else is recorded as missed. Runs that were going
when pos stopped are recorded as interrupted and not retried.

Spending limits: each schedule has a token limit per run (token_limit,
DEFAULT_TOKEN_LIMIT unless set), counted over every model call the run makes
(app._LimitHandler). Reaching it stops the run the way Stop does. On top,
POS_SCHEDULE_DAILY_TOKENS (optional) caps what all scheduled runs together
may use in a day: a run gets what is left of it at most, and once it is used
up, runs are recorded as skipped until midnight.

A schedule may email its result (email_result), through the SMTP server in
.env (mail.py) -- sent after the run is recorded; whether it went is kept on
the run (email_status). A NOTHING_NEW run sends nothing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from pos import config
from pos import db
from pos import folders
from pos import mail
from pos import stats
from pos import when as when_mod

logger = logging.getLogger(__name__)

PERMISSIONS = ("read_only", "auto", "full")
# A run whose reply starts with this had nothing to report: its chat is
# marked read, so the sidebar's dot only means "something to look at".
# Asked for in the prompt (see _prompt); a rule the model can follow and the
# code can check, unlike guessing from the reply's length.
NOTHING_NEW = "NOTHING_NEW"
CATCH_UP_WINDOW = timedelta(days=7)
# Due this recently at startup is just due, not missed: the first tick runs it.
STARTUP_GRACE = timedelta(seconds=60)
MAX_SLEEP = 60.0
# Approval rounds one run may go through before it is given up on, so a model
# that keeps asking for refused things can't loop forever.
MAX_ROUNDS = 25
NOBODY_THERE = "No one is present to approve this scheduled run; describe what you would do instead."

ACTIVE = ("queued", "running")
# Tokens one run may use unless its schedule says otherwise: input + output,
# over all its model calls. A short read-and-report task with a big model
# uses ~20-100k; this stops a run that loops long before it costs much.
DEFAULT_TOKEN_LIMIT = 500_000
TOKEN_LIMIT_RANGE = (10_000, 50_000_000)


def daily_token_limit() -> int | None:
    """POS_SCHEDULE_DAILY_TOKENS: all scheduled runs' tokens per day, or None."""
    raw = os.environ.get("POS_SCHEDULE_DAILY_TOKENS", "").strip().replace("_", "").replace(",", "")
    try:
        value = int(raw) if raw else 0
    except ValueError:
        logger.warning("POS_SCHEDULE_DAILY_TOKENS isn't a whole number: ignored")
        return None
    return value if value > 0 else None


def tokens_today(now: datetime | None = None) -> int:
    """Tokens scheduled runs started since this computer's midnight have used."""
    now = now or _now()
    zone = when_mod.default_zone()
    midnight = when_mod.local(now, zone).replace(hour=0, minute=0, second=0, microsecond=0)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(tokens), 0) FROM schedule_runs WHERE started_at >= ?", (when_mod.iso(midnight),)
        ).fetchone()
    return int(row[0])


class ScheduleError(ValueError):
    """A schedule that can't be saved; the message says why."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


# -- storage -------------------------------------------------------------


def _out(row: sqlite3.Row, last_run: sqlite3.Row | None) -> dict:
    """A schedule as the API shows it."""
    item = dict(row)
    for key in ("allow_browser", "catch_up", "enabled", "email_result"):
        item[key] = bool(item[key])
    item["token_limit"] = item["token_limit"] or DEFAULT_TOKEN_LIMIT
    try:
        item["when_text"] = when_mod.describe(when_mod.parse(item["when_spec"]))
    except when_mod.WhenError:
        item["when_text"] = item["when_spec"]
    item["last_run"] = dict(last_run) if last_run else None
    return item


def list_all() -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM schedules ORDER BY created_at DESC, id DESC").fetchall()
        if not rows:
            return []
        last_rows = conn.execute(
            "SELECT * FROM schedule_runs WHERE id IN (SELECT MAX(id) FROM schedule_runs GROUP BY schedule_id)"
        ).fetchall()
        last_by_schedule = {r["schedule_id"]: r for r in last_rows}
        return [_out(r, last_by_schedule.get(r["id"])) for r in rows]


def get(schedule_id: int) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        if not row:
            return None
        last = conn.execute(
            "SELECT * FROM schedule_runs WHERE schedule_id = ? ORDER BY id DESC LIMIT 1", (schedule_id,)
        ).fetchone()
        return _out(row, last)


def runs(schedule_id: int, limit: int = 30) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT r.*, s.title AS chat_title FROM schedule_runs r
               LEFT JOIN sessions s ON s.id = r.thread_id
               WHERE r.schedule_id = ? ORDER BY r.id DESC LIMIT ?""",
            (schedule_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


_FIELDS = ("name", "prompt", "folder", "model", "reasoning_effort", "when_spec", "timezone",
           "permission", "allow_browser", "catch_up", "enabled", "email_result", "token_limit")


def _validate(fields: dict) -> dict:
    """Checks and tidies a whole schedule's fields.

    Raises:
        ScheduleError: naming what is wrong.
    """
    out = dict(fields)
    out["name"] = " ".join(str(out.get("name") or "").split())
    if not 1 <= len(out["name"]) <= 100:
        raise ScheduleError("A name needs 1-100 characters.")
    out["prompt"] = str(out.get("prompt") or "").strip()
    if not 1 <= len(out["prompt"]) <= 20_000:
        raise ScheduleError("Say what the task should do (up to 20,000 characters).")
    try:
        spec = when_mod.parse(out.get("when_spec") or "")
        out["when_spec"] = " ".join(str(out["when_spec"]).lower().split())
        out["timezone"] = when_mod.check_zone(out.get("timezone") or when_mod.default_zone())
    except when_mod.WhenError as e:
        raise ScheduleError(str(e)) from e
    if out.get("permission") not in PERMISSIONS:
        raise ScheduleError(f"Permission must be one of {', '.join(PERMISSIONS)}.")
    # The same folders the file panel serves: one the user opened in pos.
    try:
        out["folder"] = folders.require_opened(out.get("folder"))
    except folders.FolderError as e:
        raise ScheduleError(e.message) from e
    out["model"] = out.get("model") or config.MODEL_NAME
    if not out["model"]:
        raise ScheduleError("Pick a model.")
    problem = config.model_error(out["model"])
    if problem:
        raise ScheduleError(problem)
    out["reasoning_effort"] = str(out.get("reasoning_effort") or "")
    if out.get("catch_up") is None:
        out["catch_up"] = when_mod.default_catch_up(spec)
    for key in ("allow_browser", "catch_up"):
        out[key] = bool(out.get(key))
    out["enabled"] = bool(out.get("enabled", True))
    out["email_result"] = bool(out.get("email_result"))
    limit = out.get("token_limit")
    if limit in (None, ""):
        out["token_limit"] = None
    else:
        try:
            out["token_limit"] = int(limit)
        except (TypeError, ValueError) as e:
            raise ScheduleError("The token limit must be a whole number.") from e
        low, high = TOKEN_LIMIT_RANGE
        if not low <= out["token_limit"] <= high:
            raise ScheduleError(f"The token limit must be between {low:,} and {high:,}.")
    return out


def _check_email(fields: dict) -> None:
    """Switching "email me the result" on needs email set up. (Checked only
    when switched on: a schedule saved earlier still saves, and its runs
    record that sending failed.)"""
    if fields.get("email_result") and not mail.configured():
        raise ScheduleError("Email isn't set up: add POS_SMTP_HOST and POS_SMTP_FROM to .env (see .env.example).")


def _next_iso(fields: dict, now: datetime) -> str:
    spec = when_mod.parse(fields["when_spec"])
    return when_mod.iso(when_mod.next_after(spec, fields["timezone"], now))


def create(fields: dict, now: datetime | None = None) -> dict:
    """Saves a new schedule; its first run is the next time it is due."""
    now = now or _now()
    clean = _validate({"permission": "read_only", **{k: v for k, v in fields.items() if k in _FIELDS}})
    _check_email(clean)
    clean["next_run_at"] = _next_iso(clean, now)
    names = [*_FIELDS, "next_run_at"]
    with db.connect() as conn:
        cur = conn.execute(
            f"INSERT INTO schedules ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",  # noqa: S608 -- names are ours
            [clean[n] for n in names],
        )
        new_id = cur.lastrowid
    scheduler.poke()
    return get(new_id)  # type: ignore[return-value]


def update(schedule_id: int, changes: dict, now: datetime | None = None) -> dict | None:
    """Changes a schedule. A new time, or switching it back on, sets the
    next run to the next time due from now -- never at once, even if a run
    was missed while it was off."""
    now = now or _now()
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
    if row is None:
        return None
    old = dict(row)
    merged = _validate({**{k: old[k] for k in _FIELDS}, **{k: v for k, v in changes.items() if k in _FIELDS}})
    if not old["email_result"]:
        _check_email(merged)
    retime = (
        merged["when_spec"] != old["when_spec"]
        or merged["timezone"] != old["timezone"]
        or (merged["enabled"] and not old["enabled"])
    )
    merged["next_run_at"] = _next_iso(merged, now) if retime else old["next_run_at"]
    names = [*_FIELDS, "next_run_at"]
    with db.connect() as conn:
        conn.execute(
            f"UPDATE schedules SET {', '.join(f'{n} = ?' for n in names)} WHERE id = ?",  # noqa: S608 -- names are ours
            [*(merged[n] for n in names), schedule_id],
        )
    scheduler.poke()
    return get(schedule_id)


def delete(schedule_id: int) -> bool:
    """Removes a schedule and its run history. Its chats stay."""
    with db.connect() as conn:
        conn.execute("DELETE FROM schedule_runs WHERE schedule_id = ?", (schedule_id,))
        return conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,)).rowcount > 0


def claim(conn: sqlite3.Connection, schedule_id: int, old_next: str | None, new_next: str) -> bool:
    """Moves a schedule's next run on, if nobody else already did.

    The guard on the old value is what makes a run start once: two ticks
    (or a tick and startup) that both saw it due can't both win.
    """
    cur = conn.execute(
        "UPDATE schedules SET next_run_at = ? WHERE id = ? AND next_run_at IS ?",
        (new_next, schedule_id, old_next),
    )
    conn.commit()
    return cur.rowcount == 1


def _add_run(conn: sqlite3.Connection, schedule_id: int, due_at: str | None, status: str,
             error: str | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO schedule_runs (schedule_id, due_at, status, error) VALUES (?, ?, ?, ?)",
        (schedule_id, due_at, status, error),
    )
    conn.commit()
    return cur.lastrowid


# -- running one ---------------------------------------------------------


def _prompt(schedule: dict, at: datetime) -> str:
    """The task, with what the model needs to know about running alone."""
    shown = when_mod.local(at, schedule["timezone"])
    rules = {
        "read_only": "You may read files, search and run commands (the folder is read-only to them; /tmp is "
                     "writable), but not change files: writes, edits and deletes will be refused.",
        "auto": "Risky actions (deleting folders, unsafe commands) will be refused.",
        "full": "",
    }[schedule["permission"]]
    return (
        f"{schedule['prompt']}\n\n"
        f"---\nThis is the scheduled task \"{schedule['name']}\", running on its own at "
        f"{shown:%Y-%m-%d %H:%M}. Nobody is watching: don't ask questions, do the task and report. {rules} "
        f"If there is nothing new worth reporting, start your reply with {NOTHING_NEW}."
    ).strip()


def _title(schedule: dict, at: datetime) -> str:
    shown = when_mod.local(at, schedule["timezone"])
    return f"⏰ {schedule['name']} · {shown:%a} {shown.day} {shown:%b} {shown:%H:%M}"


def decide(schedule: dict, items: list[dict]) -> list[dict]:
    """Answers an approval nobody is there to give, one decision per call.

    Everything that stopped to ask is refused -- the permission mode already
    let through what it allows (see the module docstring) -- except the
    browser's own tools when the schedule may browse, and those only on
    Auto mode's terms: no query strings in fetched URLs (they can carry what
    was just read off to a site), nothing typed that looks like a secret.
    """
    from pos import agent as agent_mod
    from pos import mcp

    builtin = mcp.registry.builtin_servers()
    out = []
    for item in items:
        tool, args = item.get("tool") or item.get("name") or "", item.get("args") or {}
        browsing = schedule.get("allow_browser") and mcp.registry.server_of(tool) == agent_mod.BROWSER_SERVER
        if browsing:
            args = _strip_written_queries(tool, args, schedule.get("prompt") or "")
        hosts = {f"host:{h}" for h in agent_mod.approved_hosts(tool, args)}
        if browsing and not agent_mod._looks_unsafe(tool, args, schedule["folder"], builtin, hosts):
            out.append({"type": "approve"})
        else:
            out.append({"type": "reject", "message": NOBODY_THERE})
    return out


_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'`)\]]+", re.I)


def _strip_written_queries(tool: str, args: dict, prompt: str) -> dict:
    """The call's URLs with the query string taken off where the user wrote it.

    Auto mode won't fetch a URL with a query string (agent._fetch_is_unsafe):
    `?q=<something just read>` would carry it off to the site. A query the
    user wrote can't carry anything the run read, so a URL is let through --
    judged without its query -- when it is one the task's prompt contains, or
    when it is on a site the prompt names and every value in its query
    (decoded) appears in the prompt word for word, as in "search
    example.com for rust 1.90". Anything else keeps its query and is refused.
    """
    from urllib.parse import parse_qsl, urlsplit, urlunsplit

    from pos import agent as agent_mod

    urls = agent_mod._urls(tool, args)
    if not urls:
        return args
    arg = agent_mod._URL_TOOLS[tool.split("__", 2)[-1]]
    written = {u.rstrip(".,;:!?").lower() for u in _URL_IN_TEXT.findall(prompt)}
    written_hosts = set()
    for u in written:
        try:
            written_hosts.add((urlsplit(u).hostname or "").rstrip("."))
        except ValueError:
            continue
    # Bare names too: "search example.com for ...".
    written_hosts |= {h.lower().rstrip(".") for h in re.findall(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", prompt, re.I)}
    text = " ".join(prompt.lower().split())

    def allowed(url: str) -> str:
        try:
            parts = urlsplit(url.strip())
            host = (parts.hostname or "").lower().rstrip(".")
        except ValueError:
            return url
        if not (parts.query or parts.fragment) or parts.scheme not in ("http", "https") or not host:
            return url
        bare = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        if url.strip().rstrip("/").lower() in {w.rstrip("/") for w in written}:
            return bare
        if host not in written_hosts and not any(host.endswith("." + h) for h in written_hosts if h):
            return url
        try:
            values = [v for _, v in parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)]
        except ValueError:
            return url
        if parts.fragment and " ".join(parts.fragment.lower().split()) not in text:
            return url
        if all(" ".join(v.lower().split()) in text for v in values if v):
            return bare
        return url

    checked = [allowed(u) for u in urls]
    value = args.get(arg)
    return {**args, arg: checked[0] if isinstance(value, str) else checked}


def _finish(run_id: int, status: str, *, error: str | None = None, cost: float | None = None,
            tokens: int | None = None, thread_id: str | None = None, read: bool = False, now: datetime) -> None:
    with db.connect() as conn:
        conn.execute(
            # COALESCE: a run that failed outside the turn keeps the usage
            # _record_usage wrote while it went.
            "UPDATE schedule_runs SET status = ?, error = ?, cost = COALESCE(?, cost), tokens = COALESCE(?, tokens),"
            " finished_at = ? WHERE id = ?",
            (status, error, cost, tokens, when_mod.iso(now), run_id),
        )
        if thread_id and read:
            conn.execute("UPDATE sessions SET unread = 0 WHERE id = ?", (thread_id,))


def _cost_of(unattended: Any) -> float | None:
    """A run's cost so far; None when no call of it had a known price."""
    if not unattended.cost_known and not unattended.cost_usd:
        return None
    return round(unattended.cost_usd, 6)


def _record_usage(run_id: int, unattended: Any) -> None:
    """Writes a running run's tokens and cost so far onto its row.

    After every model call: a run cut off by pos stopping keeps what it
    used, so the daily limit (tokens_today) still counts it.
    """
    try:
        with db.connect() as conn:
            conn.execute(
                "UPDATE schedule_runs SET tokens = ?, cost = ? WHERE id = ?",
                (unattended.used_tokens, _cost_of(unattended), run_id),
            )
    except sqlite3.Error as e:
        logger.warning("Scheduled run %s: could not record its usage so far: %s", run_id, e)


def _email(run_id: int, schedule: dict, started: datetime, *, text: str, error: str | None) -> None:
    """Sends a finished run's result, if its schedule asks; records whether it went."""
    if not schedule.get("email_result"):
        return
    if not error and text.lstrip().startswith(NOTHING_NEW):
        status = "not sent: nothing new"
    else:
        shown = when_mod.local(started, schedule["timezone"])
        subject = f"pos: {schedule['name']} · {shown:%a} {shown.day} {shown:%b} {shown:%H:%M}"
        if error:
            subject += " (failed)"
        body = "\n\n".join(p for p in (
            f"The run failed: {error}" if error else "",
            text.strip() or ("(No reply.)" if not error else ""),
            f"--\nScheduled task \"{schedule['name']}\" in {schedule['folder']}. The whole run is a chat in pos.",
        ) if p)
        try:
            status = f"sent to {mail.send(subject, body)}"
        except mail.MailError as e:
            logger.warning("Scheduled run %s: %s", run_id, e)
            status = f"failed: {e}"
    with db.connect() as conn:
        conn.execute("UPDATE schedule_runs SET email_status = ? WHERE id = ?", (status, run_id))


def _events(chunks: list[str]) -> list[tuple[str, dict]]:
    out = []
    for chunk in chunks:
        lines = dict(line.split(": ", 1) for line in chunk.strip().splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


async def execute_run(run_id: int, now: Callable[[], datetime] = _now) -> None:
    """Runs one queued run to the end, recording how it went. Never raises."""
    try:
        await _execute(run_id, now)
    except Exception as e:  # noqa: BLE001 -- recorded on the run, not raised into the timer
        logger.exception("Scheduled run %s failed", run_id)
        error = str(e) or type(e).__name__
        _finish(run_id, "failed", error=error, now=now())
        try:
            with db.connect() as conn:
                row = conn.execute(
                    "SELECT s.* FROM schedules s JOIN schedule_runs r ON r.schedule_id = s.id WHERE r.id = ?",
                    (run_id,),
                ).fetchone()
            if row is not None:
                await asyncio.to_thread(_email, run_id, dict(row), now(), text="", error=error)
        except Exception:  # noqa: BLE001 -- the failure is already recorded
            logger.exception("Scheduled run %s: could not email the failure", run_id)


async def _execute(run_id: int, now: Callable[[], datetime]) -> None:
    from pos import app as app_mod

    with db.connect() as conn:
        run = conn.execute("SELECT * FROM schedule_runs WHERE id = ?", (run_id,)).fetchone()
        row = conn.execute("SELECT * FROM schedules WHERE id = ?", (run["schedule_id"],)).fetchone() if run else None
    if run is None or run["status"] != "queued":
        return
    if row is None:
        _finish(run_id, "failed", error="The schedule was deleted.", now=now())
        return
    schedule = dict(row)
    started = now()
    with db.connect() as conn:
        conn.execute("UPDATE schedule_runs SET status = 'running', started_at = ? WHERE id = ?",
                     (when_mod.iso(started), run_id))
        conn.execute("UPDATE schedules SET last_run_at = ? WHERE id = ?", (when_mod.iso(started), schedule["id"]))

    # Checked before making a chat: a run that can't start leaves no empty one.
    # Not retried -- the reason won't go away by itself.
    # These are emailed too: a run that never started is news worth sending.
    problem = None
    if not folders.folder_exists(schedule["folder"]):
        problem = f"The folder no longer exists: {schedule['folder']}"
    else:
        problem = config.model_error(schedule["model"] or config.MODEL_NAME)
    if problem:
        _finish(run_id, "failed", error=problem, now=now())
        await asyncio.to_thread(_email, run_id, schedule, started, text="", error=problem)
        return
    # The spending limit: this schedule's, or what is left of the day's.
    limit = schedule["token_limit"] or DEFAULT_TOKEN_LIMIT
    daily = daily_token_limit()
    if daily is not None:
        left = daily - await asyncio.to_thread(tokens_today, started)
        if left <= 0:
            _finish(run_id, "skipped", now=now(), error=(
                f"The daily limit for scheduled tasks ({daily:,} tokens, POS_SCHEDULE_DAILY_TOKENS) is used up."))
            return
        limit = min(limit, left)

    thread_id = str(uuid.uuid4())
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO sessions (id, folder, title, schedule_id, unread) VALUES (?, ?, ?, ?, 1)",
            (thread_id, schedule["folder"], _title(schedule, started), schedule["id"]),
        )
        conn.execute("UPDATE schedule_runs SET thread_id = ? WHERE id = ?", (thread_id, run_id))
        stats.refresh(conn, thread_id)

    common = {"thread_id": thread_id, "folder": schedule["folder"], "model": schedule["model"],
              "reasoning_effort": schedule["reasoning_effort"]}
    body = app_mod.ChatBody(message=_prompt(schedule, started), **common)
    unattended = app_mod.Unattended(mode=schedule["permission"], allow_browser=bool(schedule["allow_browser"]),
                                    token_limit=limit, on_usage=lambda u: _record_usage(run_id, u))
    text, error = "", None
    over = (f"Stopped at the spending limit: {{used:,}} tokens used, the limit is {limit:,}"
            + (" (what was left of today's)" if limit != (schedule["token_limit"] or DEFAULT_TOKEN_LIMIT) else "") + ".")
    for _ in range(MAX_ROUNDS):
        events = dict(_events([c async for c in app_mod.run_turn(body, unattended)]))
        if "error" in events:
            error = events["error"].get("message") or "The run failed."
            break
        done = events.get("done") or {}
        text = done.get("text") or ""
        if unattended.over_limit and done.get("finish_reason") in ("stopped", "approval"):
            # Cut off by the limit (a run that finished on the very call
            # that reached it just finished: it isn't marked).
            error = over.format(used=unattended.used_tokens)
            break
        if done.get("finish_reason") != "approval":
            break
        unattended.decisions = decide(schedule, done["approval"]["items"])
        body = app_mod.ChatBody(resume=app_mod.ResumeBody(decision="reject"), **common)
    else:
        error = f"Stopped after {MAX_ROUNDS} refused actions in a row."
    # Cost and tokens from every model call the run made (meter.py) --
    # also those of a round that failed, which the old sum of each reply's
    # cost skipped.
    _finish(
        run_id, "failed" if error else "done", error=error, cost=_cost_of(unattended), tokens=unattended.used_tokens,
        thread_id=thread_id, read=not error and text.lstrip().startswith(NOTHING_NEW), now=now(),
    )
    await asyncio.to_thread(_email, run_id, schedule, started, text=text, error=error)


# -- the timer -----------------------------------------------------------


class Scheduler:
    """The timer loop, and the queue that runs one scheduled task at a time.

    Args:
        now: The clock. Tests pass their own, so nothing waits on real time.
    """

    def __init__(self, now: Callable[[], datetime] = _now) -> None:
        self.now = now
        self.last_tick: datetime | None = None
        self.last_error: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._one_at_a_time: asyncio.Lock | None = None
        # Strong references to running runs (asyncio keeps only weak ones).
        self._runs: set[asyncio.Task] = set()

    def attach(self) -> None:
        """Binds to the running event loop, without ticking (start does both)."""
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._one_at_a_time = asyncio.Lock()

    async def start(self) -> None:
        """Settles what happened while pos was closed, then starts ticking."""
        self.attach()
        await asyncio.to_thread(self._recover_db)
        self.recover()
        self._task = asyncio.create_task(self._run_forever())

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._runs) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task, self._loop = None, None
        # Whatever was cut off is recorded now, not only at the next start.
        await asyncio.to_thread(self._recover_db)

    def poke(self) -> None:
        """Wakes the timer early: schedules changed. Safe from any thread."""
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None and not loop.is_closed():
            loop.call_soon_threadsafe(wake.set)

    def status(self) -> dict:
        with db.connect() as conn:
            latest = conn.execute(
                """SELECT r.id, r.schedule_id, r.status, r.thread_id, r.finished_at, s.name
                   FROM schedule_runs r JOIN schedules s ON s.id = r.schedule_id
                   WHERE r.finished_at IS NOT NULL AND r.status IN ('done', 'failed')
                   ORDER BY r.id DESC LIMIT 1"""
            ).fetchone()
            active = conn.execute("SELECT COUNT(*) FROM schedule_runs WHERE status IN ('queued', 'running')").fetchone()[0]
        return {
            "running": self._task is not None and not self._task.done(),
            "last_tick": when_mod.iso(self.last_tick) if self.last_tick else None,
            "now": when_mod.iso(self.now()),
            "last_error": self.last_error,
            "active_runs": active,
            "latest_finished": dict(latest) if latest else None,
            "email_configured": mail.configured(),
            "default_token_limit": DEFAULT_TOKEN_LIMIT,
            "daily_token_limit": daily_token_limit(),
            "tokens_today": tokens_today(self.now()),
        }

    async def _run_forever(self) -> None:
        while True:
            try:
                await self.tick()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 -- the timer must never die silently
                logger.exception("Scheduler tick failed")
                self.last_error = str(e) or type(e).__name__
            assert self._wake is not None
            try:
                await asyncio.wait_for(self._wake.wait(), self._sleep_for())
            except TimeoutError:
                pass
            self._wake.clear()

    def _sleep_for(self) -> float:
        with db.connect() as conn:
            row = conn.execute("SELECT MIN(next_run_at) FROM schedules WHERE enabled = 1").fetchone()
        if not row or not row[0]:
            return MAX_SLEEP
        wait = (when_mod.from_iso(row[0]) - self.now()).total_seconds()
        return min(MAX_SLEEP, max(1.0, wait))

    async def tick(self) -> list[int]:
        """Starts every schedule that is due. Returns the runs queued."""
        now = self.now()
        self.last_tick = now
        started = []
        with db.connect() as conn:
            due = conn.execute(
                "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at <= ?", (when_mod.iso(now),)
            ).fetchall()
            for row in due:
                spec = when_mod.parse(row["when_spec"])
                new_next = when_mod.iso(when_mod.next_after(spec, row["timezone"], now))
                if claim(conn, row["id"], row["next_run_at"], new_next):
                    run_id = self._queue(conn, row["id"], row["next_run_at"])
                    if run_id is not None:
                        started.append(run_id)
        return started

    def run_now(self, schedule_id: int) -> int | None:
        """Runs a schedule now, off its timetable (its next run stays)."""
        with db.connect() as conn:
            return self._queue(conn, schedule_id, when_mod.iso(self.now()))

    def _queue(self, conn: sqlite3.Connection, schedule_id: int, due_at: str | None) -> int | None:
        """Records the run as queued before anything runs, then starts it --
        so a crash in between still leaves a trace. A schedule whose last
        run is still going gets this one recorded as skipped instead."""
        busy = conn.execute(
            "SELECT 1 FROM schedule_runs WHERE schedule_id = ? AND status IN ('queued', 'running')", (schedule_id,)
        ).fetchone()
        if busy:
            _add_run(conn, schedule_id, due_at, "skipped", "The previous run was still going.")
            return None
        run_id = _add_run(conn, schedule_id, due_at, "queued")
        task = asyncio.get_running_loop().create_task(self._execute(run_id))
        self._runs.add(task)
        task.add_done_callback(self._runs.discard)
        return run_id

    async def _execute(self, run_id: int) -> None:
        # One scheduled run at a time: several due at once queue up rather
        # than all calling the model (and writing folders) together.
        assert self._one_at_a_time is not None
        async with self._one_at_a_time:
            await execute_run(run_id, self.now)

    async def wait_idle(self) -> None:
        """Waits for every run started so far (tests)."""
        while self._runs:
            await asyncio.gather(*list(self._runs), return_exceptions=True)

    def _recover_db(self) -> None:
        """Runs left going by a pos that stopped are interrupted, not retried.

        Their tokens count towards the daily limit: written as they went
        (_record_usage), or else summed from the turns their chat saved.
        """
        with db.connect() as conn:
            conn.execute(
                """UPDATE schedule_runs SET tokens = (
                       SELECT SUM(json_extract(t.usage_json, '$.total_tokens')) FROM turns t
                       WHERE t.thread_id = schedule_runs.thread_id AND t.role = 'assistant'
                   ) WHERE status IN ('queued', 'running') AND tokens IS NULL AND thread_id IS NOT NULL"""
            )
            conn.execute(
                "UPDATE schedule_runs SET status = 'interrupted', finished_at = ? WHERE status IN ('queued', 'running')",
                (when_mod.iso(self.now()),),
            )

    def recover(self) -> list[int]:
        """Settles the runs missed while pos was closed (see the module
        docstring). Each schedule then waits for its next time from now."""
        now = self.now()
        started = []
        with db.connect() as conn:
            overdue = conn.execute(
                "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at <= ?",
                (when_mod.iso(now - STARTUP_GRACE),),
            ).fetchall()
            for row in overdue:
                spec = when_mod.parse(row["when_spec"])
                new_next = when_mod.iso(when_mod.next_after(spec, row["timezone"], now))
                if not claim(conn, row["id"], row["next_run_at"], new_next):
                    continue
                # The latest time it should have run -- from the schedule
                # itself, so a weekly task catches up on its own day.
                latest = when_mod.last_at_or_before(spec, row["timezone"], now)
                due = when_mod.iso(latest) if latest else row["next_run_at"]
                if row["catch_up"] and latest is not None and now - latest <= CATCH_UP_WINDOW:
                    run_id = self._queue(conn, row["id"], due)
                    if run_id is not None:
                        started.append(run_id)
                else:
                    _add_run(conn, row["id"], due, "missed", "pos wasn't running at this time.")
        return started


scheduler = Scheduler()


# -- scheduling from a chat ----------------------------------------------


def make_schedule_tool(folder: str | None, model: str | None, reasoning_effort: str) -> Any:
    """The `schedule_task` tool: sets up a task from a chat, in its folder
    and with its model. It always waits for the user's yes (agent.ALWAYS_ASK)
    -- the approval card shows what will be scheduled."""
    from langchain_core.tools import StructuredTool

    def schedule_task(
        name: str,
        prompt: str,
        when: str,
        catch_up: bool | None = None,
        permission: str = "read_only",
        allow_browser: bool = False,
        email_result: bool = False,
    ) -> str:
        try:
            made = create({
                "name": name, "prompt": prompt, "when_spec": when, "catch_up": catch_up,
                "permission": permission, "allow_browser": allow_browser, "email_result": email_result,
                "folder": folder, "model": model, "reasoning_effort": reasoning_effort,
            })
        except ScheduleError as e:
            return f"Not scheduled: {e}"
        nxt = when_mod.local(when_mod.from_iso(made["next_run_at"]), made["timezone"])
        return (f"Scheduled ✓ next run {nxt:%a} {nxt.day} {nxt:%b} {nxt:%H:%M} ({made['when_text']}). "
                "The user can change or stop it on the Scheduled page.")

    return StructuredTool.from_function(
        schedule_task,
        name="schedule_task",
        description=(
            "Set up a task that runs on its own later, in this folder with this model, as a new chat each time. "
            "Only when the user asks for something recurring or later. The user approves it first. "
            "`prompt`: the full instructions, standalone. `when`: 'daily 08:00', 'weekdays 08:00', "
            "'weekly fri 17:00' (or mon,wed), 'every 2 hours', 'every 30 minutes' (min 15), 24-hour, local time. "
            "`permission`: 'read_only' (default; look but don't change), 'auto', or 'full'. "
            "`allow_browser`: true only if it must read web pages. "
            "`email_result`: true only if the user asks to get the result by email."
        ),
    )
