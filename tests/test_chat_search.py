"""Tests for GET /sessions/search (routes_search.py)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pos import db, routes_search


@pytest.fixture
def client() -> TestClient:
    test_app = FastAPI()
    test_app.include_router(routes_search.router)
    return TestClient(test_app)


def _seed_session(
    session_id: str,
    title: str | None,
    folder: str | None = None,
    created_at: str = "2026-01-01 00:00:00",
    turns: list[tuple[str, str, str]] | None = None,
) -> None:
    """Inserts a session and optional (role, text, created_at) turns."""
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO sessions (id, folder, title, created_at) VALUES (?, ?, ?, ?)",
            (session_id, folder, title, created_at),
        )
        for role, text, ts in turns or []:
            conn.execute(
                "INSERT INTO turns (thread_id, role, text, created_at) VALUES (?, ?, ?, ?)",
                (session_id, role, text, ts),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.mark.parametrize("query", ["", "   ", "\t\n"])
def test_empty_or_whitespace_query_returns_empty(client: TestClient, query: str):
    _seed_session("s1", "Anything here")
    r = client.get("/sessions/search", params={"q": query})
    assert r.status_code == 200
    assert r.json() == {"results": []}


def test_search_by_title_case_insensitive(client: TestClient):
    _seed_session("s1", "Fix OAuth login bug", folder="/proj/web", created_at="2026-01-01 10:00:00")
    _seed_session("s2", "Refactor database migrations", folder="/proj/api", created_at="2026-01-02 10:00:00")

    r = client.get("/sessions/search", params={"q": "oauth"})
    assert r.status_code == 200
    results = r.json()["results"]
    assert len(results) == 1
    hit = results[0]
    assert hit["id"] == "s1"
    assert hit["title"] == "Fix OAuth login bug"
    assert hit["folder"] == "/proj/web"
    assert hit["updated_at"] == "2026-01-01 10:00:00"
    assert hit["match_type"] == "title"
    assert "OAuth" in hit["snippet"]


def test_search_by_message_text_and_snippet(client: TestClient):
    long_prefix = "alpha " * 25
    long_suffix = " omega" * 25
    body = f"{long_prefix}the_secret_needle_42\n\twith extra whitespace{long_suffix}"
    _seed_session(
        "s1",
        "General discussion",
        folder=None,
        created_at="2026-01-01 09:00:00",
        turns=[
            ("user", "Hello there", "2026-01-01 09:01:00"),
            ("assistant", body, "2026-01-01 09:05:00"),
        ],
    )
    _seed_session(
        "s2",
        "Unrelated chat",
        created_at="2026-01-02 09:00:00",
        turns=[("user", "Nothing matching here", "2026-01-02 09:01:00")],
    )

    r = client.get("/sessions/search", params={"q": "SECRET_NEEDLE"})
    assert r.status_code == 200
    results = r.json()["results"]
    assert len(results) == 1
    hit = results[0]
    assert hit["id"] == "s1"
    assert hit["title"] == "General discussion"
    assert hit["folder"] is None
    assert hit["updated_at"] == "2026-01-01 09:05:00"
    assert hit["match_type"] == "message"
    assert "the_secret_needle_42" in hit["snippet"]
    assert "\n" not in hit["snippet"]
    assert "\t" not in hit["snippet"]
    assert len(hit["snippet"]) <= 105


def test_title_match_deduplicates_message_match(client: TestClient):
    _seed_session(
        "s1",
        "Kubernetes deployment",
        created_at="2026-01-01 10:00:00",
        turns=[("user", "Help me debug Kubernetes pods", "2026-01-01 10:01:00")],
    )
    r = client.get("/sessions/search", params={"q": "kubernetes"})
    assert r.status_code == 200
    results = r.json()["results"]
    assert len(results) == 1
    assert results[0]["match_type"] == "title"


def test_sql_wildcard_escaping(client: TestClient):
    _seed_session("plain", "Normal chat title", turns=[("user", "Just regular text", "2026-01-01 00:01:00")])
    _seed_session("pct", "CPU at 100% load", turns=[("user", "Still high", "2026-01-01 00:02:00")])
    _seed_session("under", "Notes", turns=[("user", "Check snake_case_var please", "2026-01-01 00:03:00")])

    # '%' must NOT match every row.
    r_pct = client.get("/sessions/search", params={"q": "%"})
    assert r_pct.status_code == 200
    assert [item["id"] for item in r_pct.json()["results"]] == ["pct"]

    # '_' must NOT act as a single-character wildcard.
    r_under = client.get("/sessions/search", params={"q": "_"})
    assert r_under.status_code == 200
    assert [item["id"] for item in r_under.json()["results"]] == ["under"]

    # Wildcards combined with text still match literally.
    r_combo = client.get("/sessions/search", params={"q": "100%"})
    assert r_combo.status_code == 200
    assert [item["id"] for item in r_combo.json()["results"]] == ["pct"]


def test_limit_parameter(client: TestClient):
    for i in range(5):
        _seed_session(f"s{i}", f"Deploy service {i}", created_at=f"2026-01-0{i + 1} 00:00:00")

    r = client.get("/sessions/search", params={"q": "deploy", "limit": 2})
    assert r.status_code == 200
    results = r.json()["results"]
    assert len(results) == 2
    assert [item["id"] for item in results] == ["s4", "s3"]
