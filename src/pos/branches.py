"""A chat's turns as a tree, so a message can be edited or retried.

Editing or retrying never deletes anything: the new message becomes a
sibling of the old one (same parent), and the chat shows one branch -- the
path from its head turn back to the first. Arrows on a message switch
between its versions, as in claude.ai.

Each turn remembers the agent's checkpoint it starts from (user turns) or
ends at (assistant turns), so the agent forks from the right point: by
default LangGraph would carry on from the newest checkpoint, whichever
branch that is on.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any


def head(conn: sqlite3.Connection, thread_id: str) -> sqlite3.Row | None:
    """The last turn of the branch on show."""
    row = conn.execute("SELECT head_turn_id FROM sessions WHERE id = ?", (thread_id,)).fetchone()
    if row is None or row["head_turn_id"] is None:
        return None
    return turn(conn, thread_id, row["head_turn_id"])


def turn(conn: sqlite3.Connection, thread_id: str, turn_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM turns WHERE id = ? AND thread_id = ?", (turn_id, thread_id)).fetchone()


def add(conn: sqlite3.Connection, thread_id: str, role: str, text: str, parent_id: int | None, **cols: Any) -> int:
    """Adds a turn under `parent_id` and makes it the head. Not committed."""
    names = ["thread_id", "role", "text", "parent_id", *cols]
    cur = conn.execute(
        f"INSERT INTO turns ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",  # noqa: S608 -- names are ours
        (thread_id, role, text, parent_id, *cols.values()),
    )
    set_head(conn, thread_id, cur.lastrowid)
    return cur.lastrowid


def set_head(conn: sqlite3.Connection, thread_id: str, turn_id: int | None) -> None:
    conn.execute("UPDATE sessions SET head_turn_id = ? WHERE id = ?", (turn_id, thread_id))


def path(conn: sqlite3.Connection, thread_id: str) -> list[sqlite3.Row]:
    """The branch on show, oldest turn first."""
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM turns WHERE thread_id = ?", (thread_id,))}
    top = head(conn, thread_id)
    if top is None:
        # No head recorded (rows written some other way): plain order.
        return sorted(rows.values(), key=lambda r: r["id"])
    out: list[sqlite3.Row] = []
    at = rows.get(top["id"]) if top else None
    while at is not None and len(out) <= len(rows):
        out.append(at)
        at = rows.get(at["parent_id"])
    return out[::-1]


def versions(conn: sqlite3.Connection, row: sqlite3.Row) -> list[int]:
    """The ids of a user turn's versions (itself and its edits/retries), oldest first."""
    if row["parent_id"] is None:
        cur = conn.execute(
            "SELECT id FROM turns WHERE thread_id = ? AND parent_id IS NULL AND role = 'user' ORDER BY id",
            (row["thread_id"],),
        )
    else:
        cur = conn.execute(
            "SELECT id FROM turns WHERE thread_id = ? AND parent_id = ? AND role = 'user' ORDER BY id",
            (row["thread_id"], row["parent_id"]),
        )
    return [r["id"] for r in cur]


def deepest(conn: sqlite3.Connection, thread_id: str, turn_id: int) -> int:
    """The end of the newest branch below `turn_id`: what to show when
    switching to that version."""
    at = turn_id
    for _ in range(100_000):
        child = conn.execute(
            "SELECT id FROM turns WHERE thread_id = ? AND parent_id = ? ORDER BY id DESC LIMIT 1", (thread_id, at)
        ).fetchone()
        if child is None:
            break
        at = child["id"]
    return at


def snapshot_before(conn: sqlite3.Connection, user_turn: sqlite3.Row) -> str | None:
    """The folder snapshot taken just before a user turn's reply ran."""
    import json

    for r in conn.execute(
        "SELECT usage_json FROM turns WHERE thread_id = ? AND parent_id = ? AND role = 'assistant' ORDER BY id",
        (user_turn["thread_id"], user_turn["id"]),
    ):
        usage = json.loads(r["usage_json"]) if r["usage_json"] else {}
        if usage.get("snapshot"):
            return usage["snapshot"]
    return None


def can_fork(row: sqlite3.Row) -> bool:
    """Whether the agent can start this user turn again (see edit_refusal)."""
    return edit_refusal(row) is None


def resume_point(conn: sqlite3.Connection, row: sqlite3.Row | None) -> str | None:
    """The checkpoint the branch ending at `row` goes on from, or None for
    "the thread's newest".

    An assistant turn ends at its own checkpoint. A user turn at the end is
    one whose reply never started (refused, or failed before running): the
    branch goes on from where that message would have started -- its own
    base, else the nearest reply above it. Never the newest checkpoint,
    which may be another branch's.
    """
    for _ in range(100_000):
        if row is None:
            return None
        if row["role"] == "assistant":
            if row["end_checkpoint"]:
                return row["end_checkpoint"]
        elif row["base_checkpoint"]:
            return row["base_checkpoint"]
        if row["parent_id"] is None:
            return None
        row = turn(conn, row["thread_id"], row["parent_id"])
    return None


# What pos itself stores as the user's turn for a plan card's answer
# (app.run_turn); sending it again as typed text would not answer the plan.
PLAN_ANSWERS = ("Build it (Auto)", "Build it (ask each step)")
_IMAGE_LINE = re.compile(r"^\[image: .*\]$", re.MULTILINE)


def edit_refusal(row: sqlite3.Row) -> str | None:
    """Why this turn can't be edited or retried, or None when it can."""
    if row["role"] != "user":
        return "Only your own messages can be edited."
    if not row["base_checkpoint"]:
        # Chats from before branching have no checkpoint to fork from.
        return "This message can't be edited: it is from before pos kept versions."
    text = row["text"] or ""
    if text in PLAN_ANSWERS or text.startswith("Keep planning"):
        return "A plan answer can't be edited or retried: answer the plan again instead."
    if _IMAGE_LINE.search(text):
        # Only the images' names are stored with the message, so sending it
        # again would send the text without them.
        return "A message with images can't be edited or retried: send it again with the images attached."
    return None
