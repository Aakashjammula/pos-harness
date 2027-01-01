"""A model names new chats: beside the reply on a cloud provider, after it on a
local model, and never over a name the user gave."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pos import app as app_mod
from pos import config, db, titles
from test_branches import Echo


@pytest.mark.parametrize(("protocol", "ids", "best"), [
    ("anthropic", ["claude-opus-5-6", "claude-haiku-4-5-20251001", "claude-haiku-5-5", "claude-3-haiku-20240307"], "claude-haiku-5-5"),
    ("claude_plan", ["opus", "haiku", "claude-haiku-4-5-20251001"], "haiku"),
    ("openai", ["gpt-5.6", "gpt-5-nano", "gpt-5.4-nano", "gpt-5-mini", "gpt-4o-mini-tts", "gpt-realtime-mini"], "gpt-5.4-nano"),
    ("codex_plan", ["gpt-5.6", "gpt-5.6-luna", "gpt-5.1-codex-mini"], "gpt-5.6-luna"),
    ("google_genai", ["gemini-3-pro", "gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-3-flash-preview-tts"], "gemini-2.5-flash-lite"),
    ("openai", ["gpt-5.6"], None),
    ("openai_compatible", ["some-mini"], None),
])
def test_the_small_model_of_a_provider(protocol, ids, best):
    assert titles.smallest(protocol, ids) == best


def _said(text):
    return SimpleNamespace(text=text, usage_metadata={"input_tokens": 9, "output_tokens": 3}, response_metadata={})


def test_the_chats_own_model_steps_in_when_the_small_one_fails(monkeypatch):
    asked = []

    def build(spec, **_):
        asked.append(spec)

        def invoke(_messages):
            if "nano" in spec:
                raise RuntimeError("no access")
            return _said("Weekend flight to Goa")

        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(config, "build_model", build)
    monkeypatch.setattr(titles, "_small_model", lambda entry: "gpt-5-nano")
    assert titles.generate("fly me to goa", "openai:gpt-5.6")[::2] == ("Weekend flight to Goa", "openai:gpt-5.6")
    assert asked == ["openai:gpt-5-nano", "openai:gpt-5.6"]
    asked.clear()
    titles.generate("fly me to goa", "lmstudio:x")  # a local chat never leaves the computer
    assert asked == ["lmstudio:x"]


def test_a_long_chat_is_named_by_its_start_and_its_end():
    text = titles.conversation("a" * 9000, [("user", "b" * 9000), ("assistant", "the end")])
    assert text.startswith("aaa") and text.endswith("assistant: the end") and len(text) < 6100
    assert titles.conversation("hi", []) == "hi"


@pytest.fixture
def chat(monkeypatch):
    """Sends a first message; returns its events in order."""
    Echo.seen = []
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Echo())
    with TestClient(app_mod.app) as client:
        def send(text="weather in goa", **extra):
            r = client.post("/chat/stream", json={"message": text, "chat_mode": True, "model": "lmstudio:x", **extra})
            return [(part.split("\n")[0][7:], json.loads(part.split("data: ", 1)[1])) for part in r.text.split("\n\n") if part]

        yield client, send


def _title(thread):
    with db.connect() as conn:
        return conn.execute("SELECT title FROM sessions WHERE id = ?", (thread,)).fetchone()["title"]


def _named(monkeypatch, name="A fine name", before=lambda text: None):
    def generate(text, spec):
        before(text)
        return name, {"input_tokens": 9, "output_tokens": 3, "model_name": "small"}, spec

    monkeypatch.setattr(titles, "generate", generate)


def test_a_local_model_names_the_chat_after_its_reply(chat, monkeypatch):
    client, send = chat
    done = []

    def before(_text):
        with db.connect() as conn:
            done.append(conn.execute("SELECT COUNT(*) FROM turns WHERE role = 'assistant'").fetchone()[0])

    _named(monkeypatch, before=before)
    events = send()
    assert done == [1]
    assert [n for n, _ in events][-2:] == ["done", "title"] and events[-1][1]["usage"]["breakdown"]["title"]["input_tokens"] == 9
    assert _title(events[0][1]["id"]) == "A fine name"
    assert [n for n, _ in send("and more", thread_id=events[0][1]["id"])].count("title") == 0  # once per chat


def test_a_cloud_model_names_it_beside_the_reply(chat, monkeypatch):
    client, send = chat
    monkeypatch.setattr(titles, "is_local", lambda spec: False)
    _named(monkeypatch)
    slow = Echo._generate
    monkeypatch.setattr(Echo, "_generate", lambda *a, **k: (time.sleep(0.5), slow(*a, **k))[1])
    names = [n for n, _ in send()]
    assert names.index("title") < names.index("done")


@pytest.mark.parametrize("name", ["A fine name", None])
def test_a_name_the_user_gave_stays(chat, monkeypatch, name):
    client, send = chat

    def rename(_text):
        with db.connect() as conn:
            conn.execute("UPDATE sessions SET title = 'Mine'")

    _named(monkeypatch, name, before=rename)
    assert _title(send()[0][1]["id"]) == "Mine"


def test_no_name_leaves_the_first_message(chat, monkeypatch):
    client, send = chat
    monkeypatch.setattr(titles, "generate", lambda text, spec: (None, None, spec))
    assert _title(send()[0][1]["id"]) == "Weather in goa"


def test_naming_again_reads_the_chat_and_is_counted(chat, monkeypatch):
    client, send = chat
    seen = []
    _named(monkeypatch, "First")
    thread = send()[0][1]["id"]
    _named(monkeypatch, "Second", before=seen.append)
    r = client.post(f"/sessions/{thread}/name", json={})
    assert r.json() == {"id": thread, "title": "Second"} and _title(thread) == "Second"
    assert seen[0].startswith("weather in goa") and "echo: weather in goa" in seen[0]
    with db.connect() as conn:
        assert conn.execute("SELECT kind FROM chat_usage").fetchall()[0]["kind"] == "title"
    monkeypatch.setattr(titles, "generate", lambda text, spec: (None, None, spec))
    assert client.post(f"/sessions/{thread}/name", json={}).status_code == 502 and _title(thread) == "Second"
    assert client.post("/sessions/nope/name", json={}).status_code == 404


def test_a_refused_message_still_counts_its_naming(chat, monkeypatch):
    client, send = chat
    monkeypatch.setattr(titles, "is_local", lambda spec: False)
    _named(monkeypatch)
    monkeypatch.setattr(app_mod.agent_mod, "build_agent", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop here")))
    assert send()[-1][0] == "error"
    end = time.monotonic() + 5
    while time.monotonic() < end:
        with db.connect() as conn:
            if conn.execute("SELECT COUNT(*) FROM chat_usage").fetchone()[0]:
                return
        time.sleep(0.02)
    raise AssertionError("not counted")


@pytest.mark.parametrize(("message", "greeting"), [
    ("hi", True),
    ("Hello there!", True),
    ("heyyy 👋", True),
    ("hey, how are you?", True),
    ("good morning pos", True),
    ("what's up", True),
    ("", False),
    ("hi, can you fix cart.js", False),
    ("hello world program in python", False),
    ("Hey! what is the weather in Goa", False),
])
def test_a_greeting_alone_is_told_apart(message, greeting):
    assert titles.is_greeting(message) is greeting


def test_a_chat_is_named_by_what_follows_its_greetings():
    turns = [("user", "hi"), ("assistant", "Hello!"), ("user", "hey"), ("assistant", "Hi!"), ("user", "weather in goa")]
    assert titles.to_name(turns) == "weather in goa"
    assert titles.to_name(turns[:4]) is None
    assert "only a greeting" not in titles._SYSTEM  # no more chats all named "Greeting"


def test_a_greeting_is_named_once_the_chat_says_more(chat, monkeypatch):
    client, send = chat
    asked = []
    _named(monkeypatch, "Weekend weather in Goa", before=asked.append)
    events = send("hi!")
    thread = events[0][1]["id"]
    assert asked == [] and _title(thread) == titles.PLACEHOLDER  # no model call for a greeting
    send("how are you?", thread_id=thread)
    assert asked == [] and _title(thread) == titles.PLACEHOLDER
    events = send("what's the weather in goa this weekend", thread_id=thread)
    assert [n for n, _ in events].count("title") == 1 and _title(thread) == "Weekend weather in Goa"
    assert events[-1][1]["usage"]["breakdown"]["title"]["input_tokens"] == 9  # counted with the reply
    assert asked[0].startswith("what's the weather in goa") and "hi!" not in asked[0]
    send("and next weekend?", thread_id=thread)
    assert len(asked) == 1  # once


def test_a_greeting_chat_the_user_renamed_keeps_its_name(chat, monkeypatch):
    client, send = chat
    asked = []
    _named(monkeypatch, before=asked.append)
    thread = send("hello")[0][1]["id"]
    assert client.patch(f"/sessions/{thread}", json={"title": "Mine"}).status_code == 200
    send("weather in goa", thread_id=thread)
    assert asked == [] and _title(thread) == "Mine"


def test_naming_again_looks_past_a_greeting(chat, monkeypatch):
    client, send = chat
    _named(monkeypatch)
    thread = send("hey")[0][1]["id"]
    seen = []
    _named(monkeypatch, "Only hello", before=seen.append)
    assert client.post(f"/sessions/{thread}/name", json={}).json()["title"] == "Only hello"  # all there is
    assert seen[-1].startswith("hey")
