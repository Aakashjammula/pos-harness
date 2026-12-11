"""Edit and Retry make a new version of a message; arrows switch between them."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from pos import app as app_mod
from pos import config


class Echo(BaseChatModel):
    """Replies with what it was asked, and remembers every conversation it saw."""

    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "echo"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Echo":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        asked = [m.text for m in messages if isinstance(m, HumanMessage)]
        Echo.seen.append(asked)
        if asked[-1] == "boom":  # a model call that fails
            raise RuntimeError("model down")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(f"echo: {asked[-1]}"))])


@pytest.fixture
def chat(tmp_path, monkeypatch):
    Echo.seen = []
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Echo())
    folder = tmp_path / "work"
    folder.mkdir()
    with TestClient(app_mod.app) as client:
        state = {"thread": None}

        def send(text: str, **extra: Any) -> dict:
            body = {"message": text, "thread_id": state["thread"], "folder": str(folder), "model": "lmstudio:x", **extra}
            events = {}
            with client.stream("POST", "/chat/stream", json=body) as r:
                for block in r.iter_text():
                    for part in block.split("\n\n"):
                        lines = dict(line.split(": ", 1) for line in part.splitlines() if ": " in line)
                        if "event" in lines:
                            events[lines["event"]] = json.loads(lines["data"])
            state["thread"] = events["session"]["id"]
            assert "error" not in events, events.get("error")
            return events

        def session() -> dict:
            return client.get(f"/sessions/{state['thread']}").json()

        yield send, session, client, state, folder


def _texts(view: dict) -> list[str]:
    return [t["text"] for t in view["turns"]]


def test_edit_makes_a_second_version_and_the_model_forgets_the_first(chat):
    send, session, *_ = chat
    send("one")
    send("two")
    two = session()["turns"][2]
    assert two["versions"] == [two["id"]] and two["can_edit"]

    send("TWO", edit_of=two["id"])
    view = session()
    assert _texts(view) == ["one", "echo: one", "TWO", "echo: TWO"]
    assert Echo.seen[-1] == ["one", "TWO"]  # "two" is not in what the model saw
    assert len(view["turns"][2]["versions"]) == 2

    # The next message carries on from the edited branch.
    send("three")
    assert Echo.seen[-1] == ["one", "TWO", "three"]


def test_edit_the_first_message(chat):
    send, session, *_ = chat
    send("hello")
    first = session()["turns"][0]
    send("HELLO", edit_of=first["id"])
    assert _texts(session()) == ["HELLO", "echo: HELLO"]
    assert Echo.seen[-1] == ["HELLO"]


def test_switch_back_to_an_old_version_and_continue_it(chat):
    send, session, client, state, _ = chat
    send("one")
    send("two")
    two_id = session()["turns"][2]["id"]
    send("TWO", edit_of=two_id)

    r = client.post(f"/sessions/{state['thread']}/switch", json={"turn_id": two_id})
    assert r.status_code == 200
    assert _texts(r.json()) == ["one", "echo: one", "two", "echo: two"]
    send("after two")
    assert Echo.seen[-1] == ["one", "two", "after two"]


def test_edit_puts_the_files_back_and_switching_returns_them(chat):
    send, session, client, state, folder = chat
    send("one")
    send("two")
    made = folder / "made-by-two.txt"
    made.write_text("x")  # as if the reply to "two" had written it
    two_id = session()["turns"][2]["id"]

    send("TWO", edit_of=two_id)
    assert not made.exists()  # back to before "two"

    r = client.post(f"/sessions/{state['thread']}/switch", json={"turn_id": two_id})
    assert r.json()["files_restored"] and made.read_text() == "x"  # as that branch left it


def test_old_chats_without_checkpoints_cannot_be_edited(chat):
    send, session, client, state, _ = chat
    send("one")
    from pos import db

    conn = db.connect()
    conn.execute("UPDATE turns SET base_checkpoint = NULL WHERE thread_id = ?", (state["thread"],))
    conn.commit()
    conn.close()
    first = session()["turns"][0]
    assert first["can_edit"] is False


def _try(client, state, folder, text: str, **extra: Any) -> dict:
    """Like `send`, but a refusal or failure is returned, not asserted away."""
    body = {"message": text, "thread_id": state["thread"], "folder": str(folder), "model": "lmstudio:x", **extra}
    events = {}
    with client.stream("POST", "/chat/stream", json=body) as r:
        for block in r.iter_text():
            for part in block.split("\n\n"):
                lines = dict(line.split(": ", 1) for line in part.splitlines() if ": " in line)
                if "event" in lines:
                    events[lines["event"]] = json.loads(lines["data"])
    return events


def _set_text(state, turn_id: int, text: str) -> None:
    from pos import db

    conn = db.connect()
    conn.execute("UPDATE turns SET text = ? WHERE id = ?", (text, turn_id))
    conn.commit()
    conn.close()


def test_a_failed_reply_is_stored_and_the_branch_moves_past_it(chat):
    send, session, client, state, folder = chat
    send("one")
    events = _try(client, state, folder, "boom")
    assert "model down" in events["error"]["message"]
    view = session()
    assert _texts(view) == ["one", "echo: one", "boom", ""]
    assert view["turns"][-1]["finish_reason"] == "error"
    # The next message goes on from what the failed run wrote, not from
    # before it.
    send("after")
    assert Echo.seen[-1] == ["one", "boom", "after"]


def test_a_refused_message_does_not_send_the_next_one_to_another_branch(chat):
    send, session, client, state, folder = chat
    send("one")
    send("two")
    two_id = session()["turns"][2]["id"]
    send("TWO", edit_of=two_id)
    r = client.post(f"/sessions/{state['thread']}/switch", json={"turn_id": two_id})
    assert _texts(r.json())[-1] == "echo: two"
    # Refused after it was stored: this test model can't see images.
    image = {"name": "a.png", "mime": "image/png", "data": "aGk="}
    assert "can't see images" in _try(client, state, folder, "look", images=[image])["error"]["message"]
    view = session()
    assert view["turns"][-1]["text"].startswith("look")
    send("three")
    assert Echo.seen[-1] == ["one", "two", "three"]  # not the newest checkpoint's "TWO" branch


def test_messages_with_images_or_plan_answers_cannot_be_edited(chat):
    send, session, client, state, folder = chat
    send("one")
    send("two")
    one, two = session()["turns"][0], session()["turns"][2]
    _set_text(state, one["id"], "one\n[image: cat.png]")
    _set_text(state, two["id"], "Build it (Auto)")
    view = session()
    assert view["turns"][0]["can_edit"] is False and view["turns"][2]["can_edit"] is False
    assert "images" in _try(client, state, folder, "x", edit_of=one["id"])["error"]["message"]
    assert "plan" in _try(client, state, folder, "x", edit_of=two["id"])["error"]["message"]
    assert _texts(session())[-1] == "echo: two"  # nothing changed


def test_an_edit_only_restores_files_in_the_chats_own_folder(chat, tmp_path):
    send, session, client, state, folder = chat
    send("one")
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("mine")
    first = session()["turns"][0]
    events = _try(client, state, other, "ONE", edit_of=first["id"])
    assert "another folder" in events["error"]["message"]
    assert (other / "keep.txt").read_text() == "mine"
    assert _texts(session()) == ["one", "echo: one"]


class TwoRounds(BaseChatModel):
    """Says a line and lists the folder, then says what it found."""

    @property
    def _llm_type(self) -> str:
        return "two-rounds"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "TwoRounds":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        if messages[-1].type == "tool":
            msg = AIMessage("Found nothing.")
        else:
            msg = AIMessage("Looking.", tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "c1"}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_each_rounds_text_is_its_own_paragraph(chat, monkeypatch):
    """The saved reply keeps the break the UI shows live between rounds,
    instead of "Looking.Found nothing."."""
    send, session, *_ = chat
    monkeypatch.setattr(config, "build_model", lambda *a, **k: TwoRounds())
    done = send("look")["done"]
    assert done["text"] == "Looking.\n\nFound nothing."
    assert _texts(session())[-1] == "Looking.\n\nFound nothing."


def _turn_events(client, state, folder, text: str) -> tuple[list[dict], dict]:
    """Every `turn` event a message's stream sent, in order, and the rest by name."""
    body = {"message": text, "thread_id": state["thread"], "folder": str(folder), "model": "lmstudio:x"}
    turns, events = [], {}
    with client.stream("POST", "/chat/stream", json=body) as r:
        for block in r.iter_text():
            for part in block.split("\n\n"):
                lines = dict(line.split(": ", 1) for line in part.splitlines() if ": " in line)
                if "event" in lines:
                    data = json.loads(lines["data"])
                    events[lines["event"]] = data
                    if lines["event"] == "turn":
                        turns.append(data)
    state["thread"] = events.get("session", {}).get("id", state["thread"])
    return turns, events


def test_a_new_chats_first_message_becomes_editable_once_its_reply_ran(chat):
    send, session, client, state, folder = chat
    turns, events = _turn_events(client, state, folder, "hello")
    assert "done" in events
    # Not while the reply runs (nothing to fork from yet); yes once it has.
    assert [t["can_edit"] for t in turns] == [False, True]
    assert turns[0]["id"] == turns[1]["id"] == session()["turns"][0]["id"]
    assert session()["turns"][0]["can_edit"] is True
    send("HELLO", edit_of=turns[0]["id"])
    assert _texts(session()) == ["HELLO", "echo: HELLO"]


def test_a_first_message_whose_reply_never_ran_offers_no_edit(chat, monkeypatch):
    _, session, client, state, folder = chat

    def broken(*a, **k):
        raise RuntimeError("bad key")

    monkeypatch.setattr(app_mod.agent_mod, "build_agent", broken)
    turns, events = _turn_events(client, state, folder, "hello")
    assert "error" in events
    # The server would refuse the edit, so the button isn't offered.
    assert turns[-1]["can_edit"] is False
    assert session()["turns"][0]["can_edit"] is False


def test_a_later_message_is_editable_from_the_start(chat):
    send, session, client, state, folder = chat
    send("one")
    turns, _ = _turn_events(client, state, folder, "two")
    assert [t["can_edit"] for t in turns] == [True, True]


def test_no_turn_event_for_a_chat_deleted_mid_reply():
    # The chat (and so the turn) went while the reply ran: nothing to announce.
    assert app_mod._stored_turn_event("no-such-chat", 12345) is None


def test_the_next_message_goes_on_from_a_compacted_chat(chat, monkeypatch):
    """/compact writes a new checkpoint; the branch's last turn moves to it,
    so the next run starts compacted instead of forking from the old one."""
    import dataclasses

    from pos import pricing

    real_plan = pricing.plan_for
    # A known window, so the agent applies compaction (unknown models skip it).
    monkeypatch.setattr(pricing, "plan_for", lambda *a, **k: dataclasses.replace(real_plan(*a, **k), context_window=64_000))
    send, session, client, state, folder = chat
    send("one")
    send("two")
    r = client.post("/commands/compact", json={"thread_id": state["thread"]})
    assert r.status_code == 200 and r.json()["compacted"] is True
    Echo.seen = []
    send("three")
    asked = Echo.seen[-1]
    # "one" is folded into the compaction note, not sent as its own message.
    assert "one" not in asked
    assert asked[-1] == "three"
    assert _texts(session())[-2:] == ["three", "echo: three"]


def test_a_chat_whose_project_was_deleted_still_replies(chat):
    """A stale project id (deleted in another tab) must not crash every send."""
    _, _, client, _, _ = chat
    body = {"message": "hi", "chat_mode": True, "model": "lmstudio:x", "project_id": "does-not-exist"}
    events = {}
    with client.stream("POST", "/chat/stream", json=body) as r:
        for block in r.iter_text():
            for part in block.split("\n\n"):
                lines = dict(line.split(": ", 1) for line in part.splitlines() if ": " in line)
                if "event" in lines:
                    events[lines["event"]] = json.loads(lines["data"])
    assert "error" not in events, events.get("error")
    assert "done" in events
