"""Search across chats (session titles and stored message turns).

  GET /sessions/search?q=<query>&limit=20
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Query

from pos import db

router = APIRouter(tags=["search"])

_RECENT_SESSION_CAP = 100
_SNIPPET_LEN = 100
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _escape_like(value: str) -> str:
    """Escapes SQLite LIKE wildcards (`%`, `_`) and the escape char (`\\`)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _clean_plain_text(text: str) -> str:
    """Collapses control characters and whitespace into single spaces."""
    return " ".join(_CONTROL_RE.sub(" ", text).split())


def _make_snippet(text: str, query: str, max_len: int = _SNIPPET_LEN) -> str:
    """Extracts a ~100-char plain-text window around the first match."""
    clean = _clean_plain_text(text)
    if not clean:
        return ""
    if len(clean) <= max_len:
        return clean

    match = re.search(re.escape(query), clean, re.IGNORECASE)
    if match is None:
        return clean[: max_len - 1].rstrip() + "…"

    start_idx, end_idx = match.start(), match.end()
    match_len = end_idx - start_idx
    if match_len >= max_len:
        end = start_idx + max_len - 1
        prefix = "…" if start_idx > 0 else ""
        suffix = "…" if end < len(clean) else ""
        return f"{prefix}{clean[start_idx:end].strip()}{suffix}"

    pad = (max_len - match_len) // 2
    win_start = max(0, start_idx - pad)
    win_end = min(len(clean), win_start + max_len)
    if win_end == len(clean):
        win_start = max(0, win_end - max_len)

    prefix = "…" if win_start > 0 else ""
    suffix = "…" if win_end < len(clean) else ""
    return f"{prefix}{clean[win_start:win_end].strip()}{suffix}"


@router.get("/sessions/search")
def search_sessions(
    q: str = "",
    limit: int = Query(default=20, ge=1, le=100),
):
    """Searches session titles and message text across recent sessions."""
    query = q.strip()
    if not query:
        return {"results": []}

    pattern = f"%{_escape_like(query)}%"

    conn = db.connect()
    try:
        recent_rows = conn.execute(
            """
            SELECT s.id,
                   s.title,
                   s.folder,
                   COALESCE(
                       ss.last_active_at,
                       (SELECT MAX(t.created_at) FROM turns t WHERE t.thread_id = s.id),
                       s.created_at
                   ) AS updated_at
              FROM sessions s
              LEFT JOIN session_stats ss ON ss.session_id = s.id
             ORDER BY updated_at DESC, s.created_at DESC
             LIMIT ?
            """,
            (_RECENT_SESSION_CAP,),
        ).fetchall()

        if not recent_rows:
            return {"results": []}

        sessions_by_id = {r["id"]: dict(r) for r in recent_rows}

        title_rows = conn.execute(
            """
            SELECT s.id,
                   s.title,
                   s.folder,
                   COALESCE(
                       ss.last_active_at,
                       (SELECT MAX(t.created_at) FROM turns t WHERE t.thread_id = s.id),
                       s.created_at
                   ) AS updated_at
              FROM sessions s
              LEFT JOIN session_stats ss ON ss.session_id = s.id
             WHERE s.title IS NOT NULL
               AND LOWER(s.title) LIKE LOWER(?) ESCAPE '\\'
             ORDER BY updated_at DESC, s.created_at DESC
             LIMIT ?
            """,
            (pattern, limit),
        ).fetchall()

        results: list[dict] = []
        seen_ids: set[str] = set()

        for r in title_rows:
            sid = r["id"]
            seen_ids.add(sid)
            results.append(
                {
                    "id": sid,
                    "title": r["title"],
                    "folder": r["folder"],
                    "updated_at": r["updated_at"],
                    "match_type": "title",
                    "snippet": _make_snippet(r["title"] or "", query),
                }
            )

        remaining = limit - len(results)
        if remaining > 0:
            candidate_ids = [sid for sid in sessions_by_id if sid not in seen_ids]
            if candidate_ids:
                placeholders = ",".join("?" * len(candidate_ids))
                turn_rows = conn.execute(
                    f"""
                    SELECT thread_id, text
                      FROM turns
                     WHERE id IN (
                         SELECT MAX(id)
                           FROM turns
                          WHERE thread_id IN ({placeholders})
                            AND LOWER(text) LIKE LOWER(?) ESCAPE '\\'
                          GROUP BY thread_id
                     )
                    """,  # noqa: S608 -- placeholders are '?' literals
                    (*candidate_ids, pattern),
                ).fetchall()

                matched_turn_by_session = {tr["thread_id"]: tr["text"] for tr in turn_rows}

                for sid in candidate_ids:
                    if sid in matched_turn_by_session:
                        s = sessions_by_id[sid]
                        results.append(
                            {
                                "id": sid,
                                "title": s["title"],
                                "folder": s["folder"],
                                "updated_at": s["updated_at"],
                                "match_type": "message",
                                "snippet": _make_snippet(matched_turn_by_session[sid], query),
                            }
                        )
                        if len(results) >= limit:
                            break
    finally:
        conn.close()

    return {"results": results}
