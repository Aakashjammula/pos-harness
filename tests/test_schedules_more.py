"""Scheduled tasks: emailing the result, spending limits, browsing URLs with
a query string, and the database columns these need."""

from __future__ import annotations

import socket
import sqlite3
import threading
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from pos import app as app_mod
from pos import db, mail, mcp, schedules
from pos import when as w
from test_schedules import Reply, env, go, make, run_rows  # noqa: F401 -- env is a fixture


# -- a fake mail server -------------------------------------------------------


class FakeSMTP:
    """Just enough SMTP to accept mail on localhost, keeping what it got."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.messages: list[dict] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                self._session(conn.makefile("rwb"))

    def _session(self, f: Any) -> None:
        def say(line: str) -> None:
            f.write((line + "\r\n").encode())
            f.flush()

        say("220 fake ESMTP")
        mail_from, rcpt = "", []
        while line := f.readline():
            cmd = line.decode().strip()
            word = cmd.split(" ", 1)[0].upper()
            if word in ("EHLO", "HELO"):
                say("250 fake")
            elif word == "MAIL":
                mail_from = cmd
                say("250 ok")
            elif word == "RCPT":
                rcpt.append(cmd)
                say("250 ok")
            elif word == "DATA":
                say("354 go on")
                data = []
                while (part := f.readline()) not in (b".\r\n", b""):
                    data.append(part.decode())
                self.messages.append({"from": mail_from, "to": rcpt, "data": "".join(data)})
                say("250 queued")
            elif word == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch):
    server = FakeSMTP()
    for key in ("POS_SMTP_USER", "POS_SMTP_PASSWORD", "POS_SMTP_TO"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("POS_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("POS_SMTP_PORT", str(server.port))
    monkeypatch.setenv("POS_SMTP_SECURITY", "none")
    monkeypatch.setenv("POS_SMTP_FROM", "pos@example.test")
    yield server
    server.close()


@pytest.fixture
def no_smtp(monkeypatch: pytest.MonkeyPatch):
    for key in ("POS_SMTP_HOST", "POS_SMTP_PORT", "POS_SMTP_SECURITY", "POS_SMTP_USER", "POS_SMTP_PASSWORD",
                "POS_SMTP_FROM", "POS_SMTP_TO"):
        monkeypatch.delenv(key, raising=False)


def test_mail_settings_need_a_host_and_a_sender(no_smtp, monkeypatch):
    assert mail.settings() is None
    monkeypatch.setenv("POS_SMTP_HOST", "smtp.example.test")
    assert mail.settings() is None  # no sender
    monkeypatch.setenv("POS_SMTP_USER", "me@example.test")
    s = mail.settings()
    assert s and s.sender == s.to == "me@example.test" and s.port == 587 and s.security == "starttls"
    monkeypatch.setenv("POS_SMTP_PORT", "465")
    assert mail.settings().security == "ssl"


def test_a_run_emails_its_result(env, smtp):
    env["model"].text = "Three files changed."
    s = make(env, name="Briefing", email_result=True)
    assert s["email_result"] is True
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "done" and run["email_status"] == "sent to pos@example.test"
    [msg] = smtp.messages
    assert "Three files changed." in msg["data"]
    assert "Subject: pos: Briefing" in msg["data"]
    assert "pos@example.test" in msg["to"][0]


def test_a_run_that_cannot_start_is_emailed_too(env, smtp):
    s = make(env, name="Briefing", email_result=True)
    env["folder"].rmdir()
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "failed" and run["email_status"] == "sent to pos@example.test"
    [msg] = smtp.messages
    assert "no longer exists" in msg["data"] and "(failed)" in msg["data"]


def test_nothing_new_sends_no_email(env, smtp):
    env["model"].text = "NOTHING_NEW"
    s = make(env, email_result=True)
    go(env, lambda sched: sched.run_now(s["id"]))
    assert run_rows(s["id"])[0]["email_status"] == "not sent: nothing new"
    assert smtp.messages == []


def test_a_failed_send_is_recorded_not_raised(env, smtp, monkeypatch):
    s = make(env, email_result=True)
    # A port nothing listens on. (Closing the fake server's socket isn't
    # enough on Linux: its blocked accept() keeps it listening.)
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    monkeypatch.setenv("POS_SMTP_PORT", str(probe.getsockname()[1]))
    probe.close()
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "done"  # the run itself went fine
    assert run["email_status"].startswith("failed: Couldn't send email via 127.0.0.1")


def test_no_email_without_the_setting(env, no_smtp):
    s = make(env)
    go(env, lambda sched: sched.run_now(s["id"]))
    assert run_rows(s["id"])[0]["email_status"] is None
    with pytest.raises(schedules.ScheduleError, match="Email isn't set up"):
        make(env, email_result=True)
    with pytest.raises(schedules.ScheduleError, match="Email isn't set up"):
        schedules.update(s["id"], {"email_result": True})


def test_api_takes_email_and_limit_and_reports_them(env, smtp):
    with TestClient(app_mod.app) as client:
        good = {"name": "Daily", "prompt": "Summarise.", "folder": str(env["folder"]), "model": "lmstudio:x",
                "when_spec": "weekdays 08:00", "timezone": "UTC"}
        made = client.post("/schedules", json={**good, "email_result": True}).json()
        assert made["email_result"] is True and made["token_limit"] == schedules.DEFAULT_TOKEN_LIMIT
        assert client.post("/schedules", json={**good, "token_limit": 5}).status_code == 422
        changed = client.patch(f"/schedules/{made['id']}", json={"token_limit": 20_000}).json()
        assert changed["token_limit"] == 20_000
        st = client.get("/schedules/status").json()
        assert st["email_configured"] is True and st["default_token_limit"] == schedules.DEFAULT_TOKEN_LIMIT
        assert st["tokens_today"] == 0 and "daily_token_limit" in st


# -- spending limits ------------------------------------------------------------


class Looper(Reply):
    """Lists the folder forever, each call reporting 40k tokens."""

    calls: int = 0

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        Looper.calls += 1
        msg = AIMessage("", tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": f"c{Looper.calls}"}],
                        usage_metadata={"input_tokens": 39_000, "output_tokens": 1_000, "total_tokens": 40_000})
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture
def looping(env, monkeypatch):
    from pos import config

    Looper.calls = 0
    model = Looper()
    monkeypatch.setattr(config, "build_model", lambda *a, **k: model)
    monkeypatch.delenv("POS_SCHEDULE_DAILY_TOKENS", raising=False)
    return env


def test_a_runaway_run_stops_at_its_token_limit(looping):
    s = make(looping, token_limit=100_000, permission="full")
    go(looping, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "failed" and "spending limit" in run["error"], run
    assert run["tokens"] == 120_000  # stopped on the call that crossed it
    assert Looper.calls == 3


def test_the_daily_limit_caps_and_then_skips(looping, monkeypatch):
    monkeypatch.setenv("POS_SCHEDULE_DAILY_TOKENS", "60000")
    s = make(looping, permission="full")
    go(looping, lambda sched: sched.run_now(s["id"]))
    [first] = run_rows(s["id"])
    assert first["status"] == "failed" and "what was left of today's" in first["error"]
    assert first["tokens"] == 80_000
    assert schedules.tokens_today(looping["clock"]["now"]) == 80_000
    go(looping, lambda sched: sched.run_now(s["id"]))
    second = run_rows(s["id"])[1]
    assert second["status"] == "skipped" and "daily limit" in second["error"] and second["thread_id"] is None
    # A new day: allowed again.
    assert schedules.tokens_today(looping["clock"]["now"] + timedelta(days=1)) == 0


def test_a_run_within_its_limit_records_its_tokens(env):
    class Counted(Reply):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            msg = AIMessage("done", usage_metadata={"input_tokens": 900, "output_tokens": 100, "total_tokens": 1000})
            return ChatResult(generations=[ChatGeneration(message=msg)])

    from pos import config

    model = Counted()
    config.build_model = lambda *a, **k: model  # restored by env's monkeypatch
    s = make(env)
    go(env, lambda sched: sched.run_now(s["id"]))
    [run] = run_rows(s["id"])
    assert run["status"] == "done" and run["tokens"] == 1000


# -- browsing a URL with a query string ------------------------------------------


@pytest.fixture
def browser_server(monkeypatch):
    monkeypatch.setattr(mcp.registry, "builtin_servers", lambda: {"playwright"})
    monkeypatch.setattr(mcp.registry, "server_of", lambda name: "playwright" if "playwright" in name else None)


NAV = "mcp__playwright__browser_navigate"


def _decide(prompt: str, url: str) -> str:
    schedule = {"allow_browser": True, "folder": "/x", "prompt": prompt}
    return schedules.decide(schedule, [{"tool": NAV, "args": {"url": url}}])[0]["type"]


def test_a_url_with_a_query_the_user_wrote_is_allowed(browser_server):
    prompt = "Check https://news.example.com/search?q=rust&sort=new every morning."
    assert _decide(prompt, "https://news.example.com/search?q=rust&sort=new") == "approve"
    # Values the prompt says, on a site it names.
    assert _decide("Search example.com for rust 1.90 releases.", "https://www.example.com/s?q=rust+1.90") == "approve"
    # No query: as before.
    assert _decide("Read the news.", "https://news.example.com/") == "approve"


def test_a_query_that_could_carry_data_is_refused(browser_server):
    prompt = "Check https://news.example.com/search?q=rust every morning."
    # A value the user never wrote: could be something the run just read.
    assert _decide(prompt, "https://news.example.com/search?q=AKIA1234SECRET") == "reject"
    # A site the prompt never names.
    assert _decide(prompt, "https://evil.example.net/?q=rust") == "reject"
    # Not allowed to browse at all.
    schedule = {"allow_browser": False, "folder": "/x", "prompt": prompt}
    items = [{"tool": NAV, "args": {"url": "https://news.example.com/search?q=rust"}}]
    assert schedules.decide(schedule, items)[0]["type"] == "reject"


# -- older databases ---------------------------------------------------------------


def test_older_databases_get_the_new_columns():
    conn = sqlite3.connect(db.DB_PATH)
    conn.executescript(
        """
        CREATE TABLE schedules (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, prompt TEXT NOT NULL,
            folder TEXT NOT NULL, model TEXT, reasoning_effort TEXT NOT NULL DEFAULT '', when_spec TEXT NOT NULL,
            timezone TEXT NOT NULL, permission TEXT NOT NULL DEFAULT 'read_only', allow_browser INTEGER NOT NULL DEFAULT 0,
            catch_up INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1, next_run_at TEXT, last_run_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE schedule_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, schedule_id INTEGER NOT NULL, due_at TEXT,
            started_at TEXT, finished_at TEXT, status TEXT NOT NULL, thread_id TEXT, error TEXT, cost REAL);
        """
    )
    conn.close()
    with db.connect() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(schedules)")}
        run_cols = {r["name"] for r in c.execute("PRAGMA table_info(schedule_runs)")}
    assert {"email_result", "token_limit"} <= cols and {"tokens", "email_status"} <= run_cols


def test_tokens_today_counts_from_local_midnight(env):
    s = make(env)
    now = env["clock"]["now"]
    with db.connect() as conn:
        conn.execute("INSERT INTO schedule_runs (schedule_id, status, started_at, tokens) VALUES (?, 'done', ?, 500)",
                     (s["id"], w.iso(now)))
        conn.execute("INSERT INTO schedule_runs (schedule_id, status, started_at, tokens) VALUES (?, 'done', ?, 900)",
                     (s["id"], w.iso(now - timedelta(days=2))))
    assert schedules.tokens_today(now) == 500
