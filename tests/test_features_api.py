"""Plan card answers (approve / revise) and the feature routes."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import config, features
from pos import models as models_mod

H = {"host": "localhost:8000", "origin": "http://localhost:8000"}
SEEN: list = []


class PlansThenBuilds(BaseChatModel):
    """Writes the plan, submits it; after the answer, says what it heard."""

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        SEEN.append(messages)
        tools = [m for m in messages if isinstance(m, ToolMessage)]
        last = messages[-1]
        if isinstance(last, HumanMessage):
            msg = AIMessage("", tool_calls=[{"name": "submit_plan", "args": {}, "id": f"s{len(tools)}"}])
        else:
            msg = AIMessage(f"heard: {tools[-1].content[:60]}" if tools else "ok")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def events(response):
    out = []
    for block in response.text.split("\n\n"):
        event, data = None, None
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
        if event:
            out.append((event, data))
    return out


@pytest.fixture
def client(monkeypatch, tmp_path):
    SEEN.clear()
    monkeypatch.setattr(config, "build_model", lambda *a, **k: PlansThenBuilds())
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1/v1")
    app_mod.app.state.checkpointer = InMemorySaver()
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "app.py").write_text("print(1)\n")
    c = TestClient(app_mod.app)
    c.folder = str(folder)
    return c


def _chat(client, **body):
    r = client.post("/chat/stream", headers=H, json={"folder": client.folder, "model": "lmstudio:x", **body})
    evs = events(r)
    found = dict(evs)
    done = dict(found.get("done") or {})
    done["thread_id"] = (found.get("session") or {}).get("id") or body.get("thread_id")
    return done, evs


def _plan(client):
    done, _ = _chat(client, message="Add a login page", permission_mode="plan")
    return done


def test_plan_interrupt_reaches_client_as_plan_payload(client):
    done = _plan(client)
    f = features.for_thread(done["thread_id"])
    assert done["finish_reason"] == "plan"
    assert done["plan"] == {"feature_id": f.id, "title": "Add a login page"}


def test_approve_auto_sets_building_and_start_snapshot(client):
    done = _plan(client)
    after, _ = _chat(client, thread_id=done["thread_id"], permission_mode="plan",
                     resume={"plan": "approve_auto"})
    f = features.for_thread(done["thread_id"])
    assert f.status == "building" and f.start_snapshot
    assert "approved the plan" in str(SEEN[-1][-1].content)


def test_revise_keeps_planning_and_passes_feedback(client):
    done = _plan(client)
    _chat(client, thread_id=done["thread_id"], permission_mode="plan",
          resume={"plan": "revise", "feedback": "shorter"})
    assert features.for_thread(done["thread_id"]).status == "planning"
    assert "Keep planning. The user says: shorter" in str(SEEN[-1][-1].content)


def test_plan_answer_without_a_plan_waiting_is_an_error(client):
    done, _ = _chat(client, message="hi", permission_mode="manual")
    _, evs = _chat(client, thread_id=done.get("thread_id"), resume={"plan": "approve_auto"})
    assert any(e == "error" for e, _ in evs)


def test_docs_route_orders_tabs_and_tolerates_missing(client):
    done = _plan(client)
    f = features.for_thread(done["thread_id"])
    plan = features.doc_paths(f)["plan"]
    plan.parent.mkdir(parents=True)
    plan.write_text("# Plan")
    tabs = client.get(f"/features/{f.id}/docs", headers=H).json()["tabs"]
    assert [t["name"] for t in tabs] == ["Plan", "HLD", "LLD", "Changes"]
    assert tabs[0]["markdown"] == "# Plan" and tabs[1]["markdown"] == ""


def test_list_and_done_records_end_snapshot(client):
    done = _plan(client)
    f = features.for_thread(done["thread_id"])
    listed = client.get("/features", params={"folder": client.folder}, headers=H).json()["features"]
    assert [x["id"] for x in listed] == [f.id]
    r = client.post(f"/features/{f.id}/done", headers=H).json()
    assert r["status"] == "done" and r["end_snapshot"]


def test_abandon(client):
    done = _plan(client)
    f = features.for_thread(done["thread_id"])
    assert client.post(f"/features/{f.id}/abandon", headers=H).json()["status"] == "abandoned"



def test_private_toggle_round_trips(client):
    _plan(client)  # opens the folder in a chat
    put = client.put("/features/settings", headers=H, json={"folder": client.folder, "private": True}).json()
    assert put == {"private": True, "kind": "existing"}
    assert client.get("/features/settings", params={"folder": client.folder}, headers=H).json()["private"] is True
    client.put("/features/settings", headers=H, json={"folder": client.folder, "private": False})
    assert client.get("/features/settings", params={"folder": client.folder}, headers=H).json()["private"] is False


def test_features_of_a_folder_never_opened_are_refused(client, tmp_path):
    other = tmp_path / "never"
    other.mkdir()
    assert client.get("/features", params={"folder": str(other)}, headers=H).status_code == 400


def test_waiting_plan_comes_back_after_reload(client):
    done = _plan(client)
    session = client.get(f"/sessions/{done['thread_id']}", headers=H).json()
    f = features.for_thread(done["thread_id"])
    assert session["pending_plan"] == {"feature_id": f.id, "title": "Add a login page"}


class Deletes(BaseChatModel):
    """Asks to delete gone.txt once, then stops."""

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        if isinstance(messages[-1], HumanMessage):
            msg = AIMessage("", tool_calls=[{"name": "delete", "args": {"file_path": "/gone.txt"}, "id": "d1"}])
        else:
            msg = AIMessage("ok")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.mark.parametrize("new_mode", ["full", "auto"])
def test_rejecting_after_switching_mode_still_rejects(client, monkeypatch, new_mode):
    """I2: the answer to a card applies even if the picker changed meanwhile."""
    from pathlib import Path

    monkeypatch.setattr(config, "build_model", lambda *a, **k: Deletes())
    (Path(client.folder) / "gone.txt").write_text("keep me")
    done, _ = _chat(client, message="clean up", permission_mode="manual")
    assert done["finish_reason"] == "approval"
    _chat(client, thread_id=done["thread_id"], permission_mode=new_mode, resume={"decision": "reject"})
    assert (Path(client.folder) / "gone.txt").exists()


def test_approving_the_delete_does_delete(client, monkeypatch):
    """Control for the test above: the harness really runs the delete."""
    from pathlib import Path

    monkeypatch.setattr(config, "build_model", lambda *a, **k: Deletes())
    (Path(client.folder) / "gone.txt").write_text("bye")
    done, _ = _chat(client, message="clean up", permission_mode="manual")
    _chat(client, thread_id=done["thread_id"], permission_mode="manual", resume={"decision": "approve"})
    assert not (Path(client.folder) / "gone.txt").exists()



def test_plan_answer_is_saved_as_the_users_turn(client):
    """The build after an approval is its own exchange in the transcript."""
    done = _plan(client)
    _chat(client, thread_id=done["thread_id"], permission_mode="plan", resume={"plan": "approve_auto"})
    turns = client.get(f"/sessions/{done['thread_id']}", headers=H).json()["turns"]
    assert [(t["role"], t["text"]) for t in turns if t["role"] == "user"] == [
        ("user", "Add a login page"), ("user", "Build it (Auto)")]
