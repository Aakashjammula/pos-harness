"""Tests for slash-command routes (`/commands/doctor`, `/commands/memory`, `/commands/compact`)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.sqlite import SqliteSaver

from pos import agent, compaction, db, folders, routes_commands


def _make_client(checkpointer=None) -> TestClient:
    app = FastAPI()
    app.include_router(routes_commands.router)
    if checkpointer is not None:
        app.state.checkpointer = checkpointer
    return TestClient(app)


def test_doctor_without_and_with_folder(tmp_path):
    # Ensure DB file exists so database.size_bytes > 0 is tested cleanly
    db.connect().close()
    client = _make_client()

    r = client.get("/commands/doctor")
    assert r.status_code == 200
    body = r.json()
    assert body["model"] == "lmstudio:test-model"
    assert isinstance(body["providers"], list)
    assert all(p["enabled"] is True for p in body["providers"])
    assert {"id", "name", "configured", "local", "enabled"} <= set(body["providers"][0].keys())
    assert isinstance(body["sandbox"]["available"], bool)
    assert body["folder"] is None
    assert body["mcp"]["total"] >= body["mcp"]["enabled"] >= 0
    assert isinstance(body["skills"]["count"], int)
    assert isinstance(body["skills"]["dirs"], list)
    assert body["database"]["path"] == str(db.DB_PATH)
    assert body["database"]["size_bytes"] > 0

    # With a folder containing risks
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "AGENTS.md").write_text("rules", encoding="utf-8")

    r2 = client.get("/commands/doctor", params={"folder": str(proj), "model": "openai:gpt-5"})
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["model"] == "openai:gpt-5"
    assert body2["folder"]["path"] == str(proj)
    assert body2["folder"]["exists"] is True
    assert body2["folder"]["trusted"] is False
    assert "AGENTS.md" in body2["folder"]["risks"]

    folders.remember(str(proj))
    folders.trust_folder(str(proj))
    r3 = client.get("/commands/doctor", params={"folder": str(proj)})
    assert r3.status_code == 200
    assert r3.json()["folder"]["trusted"] is True


def test_memory_global_project_and_unopened_forbidden(tmp_path, monkeypatch):
    global_dir = tmp_path / "global-memory"
    monkeypatch.setattr(agent, "MEMORY_DIR", global_dir)

    proj = tmp_path / "opened-project"
    proj.mkdir()
    unopened = tmp_path / "unopened-project"
    unopened.mkdir()

    client = _make_client()

    # Unopened folder is not allowed
    r = client.get("/commands/memory", params={"folder": str(unopened)})
    assert r.status_code == 200
    data = r.json()
    assert data["project_allowed"] is False
    assert data["project_path"] is None
    assert data["global_content"] == ""

    # Saving to unopened project returns 403
    r_forbid = client.post(
        "/commands/memory",
        json={"scope": "project", "folder": str(unopened), "content": "secret"},
    )
    assert r_forbid.status_code == 403

    # Save global memory
    r_global = client.post(
        "/commands/memory",
        json={"scope": "global", "content": "# Global Rules\nBe concise.\n"},
    )
    assert r_global.status_code == 200
    g_body = r_global.json()
    assert g_body["saved"] is True
    assert g_body["bytes"] == len("# Global Rules\nBe concise.\n".encode("utf-8"))
    assert (global_dir / "AGENTS.md").read_text(encoding="utf-8") == "# Global Rules\nBe concise.\n"

    # Open project folder and save project memory
    folders.remember(str(proj))
    r_get = client.get("/commands/memory", params={"folder": str(proj)})
    assert r_get.status_code == 200
    assert r_get.json()["project_allowed"] is True
    assert r_get.json()["global_content"] == "# Global Rules\nBe concise.\n"
    assert r_get.json()["project_content"] == ""

    r_proj = client.post(
        "/commands/memory",
        json={"scope": "project", "folder": str(proj), "content": "# Project\nUse pytest.\n"},
    )
    assert r_proj.status_code == 200
    assert r_proj.json()["saved"] is True
    assert (proj / "AGENTS.md").read_text(encoding="utf-8") == "# Project\nUse pytest.\n"

    # Re-read verifies both
    r_final = client.get("/commands/memory", params={"folder": str(proj)})
    assert r_final.status_code == 200
    assert r_final.json()["project_content"] == "# Project\nUse pytest.\n"


def test_compact_thread_lifecycle(tmp_path):
    # No checkpointer -> 404
    client_no_cp = _make_client(checkpointer=None)
    assert client_no_cp.post("/commands/compact", json={"thread_id": "missing"}).status_code == 404

    with SqliteSaver.from_conn_string(":memory:") as saver:
        client = _make_client(checkpointer=saver)

        # Missing thread -> 404
        assert client.post("/commands/compact", json={"thread_id": "unknown"}).status_code == 404

        # Short thread (< 4 messages) -> compacted: False
        short_cfg = {"configurable": {"thread_id": "short-thread", "checkpoint_ns": ""}}
        short_cp = empty_checkpoint()
        short_cp["channel_values"] = {
            "messages": [
                HumanMessage("Hi", id="s1"),
                AIMessage("Hello!", id="s2"),
            ]
        }
        saver.put(short_cfg, short_cp, {"source": "input", "step": 1, "parents": {}}, {})

        r_short = client.post("/commands/compact", json={"thread_id": "short-thread"})
        assert r_short.status_code == 200
        assert r_short.json() == {"compacted": False, "reason": "Chat is already short."}

        # Longer thread (>= 4 messages) -> compacted: True
        long_cfg = {"configurable": {"thread_id": "long-thread", "checkpoint_ns": ""}}
        long_cp = empty_checkpoint()
        long_cp["channel_values"] = {
            "messages": [
                HumanMessage("Build a REST API for invoices.", id="m1"),
                AIMessage("Sure, I created routes and models. " + ("implementation details " * 300), id="m2"),
                HumanMessage("Now add pagination and filtering.", id="m3"),
                AIMessage("Added pagination and filtering to GET /invoices. " + ("more output " * 300), id="m4"),
                HumanMessage("Run the tests.", id="m5"),
                AIMessage("All 12 tests pass.", id="m6"),
            ]
        }
        saver.put(long_cfg, long_cp, {"source": "input", "step": 3, "parents": {}}, {})

        r_compact = client.post(
            "/commands/compact",
            json={"thread_id": "long-thread", "focus": "keep invoice pagination details"},
        )
        assert r_compact.status_code == 200
        res = r_compact.json()
        assert res["compacted"] is True
        assert res["messages_compacted"] == 4
        assert res["tokens_before"] > res["tokens_after"]
        assert res["saved_tokens"] == res["tokens_before"] - res["tokens_after"]

        # Verify event stored in checkpoint
        tup = saver.get_tuple({"configurable": {"thread_id": "long-thread"}})
        assert tup is not None
        event = tup.checkpoint["channel_values"].get(compaction.EVENT_KEY)
        assert event is not None
        assert event["cutoff_id"] == "m5"
        assert "Focus: keep invoice pagination details" in event["note"]


def test_compact_keeps_tool_call_with_its_result_and_writes_a_new_checkpoint():
    with SqliteSaver.from_conn_string(":memory:") as saver:
        client = _make_client(checkpointer=saver)
        cfg = {"configurable": {"thread_id": "tools", "checkpoint_ns": ""}}
        cp = empty_checkpoint()
        cp["channel_values"] = {
            "messages": [
                HumanMessage("Look at the repo.", id="u1"),
                AIMessage("Done. " + ("details " * 300), id="a1"),
                HumanMessage("Read main.py.", id="u2"),
                AIMessage("", id="a2", tool_calls=[{"id": "c1", "name": "read_file", "args": {"file_path": "main.py"}}]),
                ToolMessage("print('hi')", tool_call_id="c1", id="t1"),
                AIMessage("It prints hi.", id="a3"),
            ]
        }
        old = saver.put(cfg, cp, {"source": "loop", "step": 4, "parents": {}}, {})
        old_id = old["configurable"]["checkpoint_id"]

        r = client.post("/commands/compact", json={"thread_id": "tools"})
        assert r.status_code == 200 and r.json()["compacted"] is True

        tup = saver.get_tuple({"configurable": {"thread_id": "tools"}})
        # The kept tail starts at the call, not at its orphaned result.
        assert tup.checkpoint["channel_values"][compaction.EVENT_KEY]["cutoff_id"] == "a2"
        # A new checkpoint, child of the compacted one, which is left as it was.
        assert tup.config["configurable"]["checkpoint_id"] != old_id
        assert tup.parent_config["configurable"]["checkpoint_id"] == old_id
        before = saver.get_tuple({"configurable": {"thread_id": "tools", "checkpoint_ns": "", "checkpoint_id": old_id}})
        assert compaction.EVENT_KEY not in before.checkpoint["channel_values"]


def test_permissions_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_PERMISSIONS_FILE", str(tmp_path / "permissions.json"))
    client = _make_client()

    # Empty state returns valid schema (regression for ResponseValidationError)
    r0 = client.get("/commands/permissions")
    assert r0.status_code == 200
    assert r0.json() == {"global": [], "project": [], "project_allow_active": False}

    # Add a global rule
    r_add = client.post("/commands/permissions", json={"rule": "Allow(Bash(pytest *))", "scope": "global"})
    assert r_add.status_code == 200
    assert r_add.json() == {"saved": True, "rule": "Allow(execute(pytest *))"}

    # List reflects saved rule
    r1 = client.get("/commands/permissions")
    assert r1.status_code == 200
    assert r1.json() == {
        "global": ["Allow(execute(pytest *))"],
        "project": [],
        "project_allow_active": False,
    }

    # Delete removes the rule
    r_del = client.request("DELETE", "/commands/permissions", json={"rule": "Allow(Bash(pytest *))", "scope": "global"})
    assert r_del.status_code == 200
    assert r_del.json() == {"removed": True}
    assert client.get("/commands/permissions").json()["global"] == []

