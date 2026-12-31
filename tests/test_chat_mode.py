"""Tests for folderless Chat mode (scratch dir + ChatBody)."""

from __future__ import annotations

from pathlib import Path

from pos import app as app_mod
from pos import folders


def test_chat_scratch_dir_creates_isolated_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    d = folders.chat_scratch_dir("abc-123")
    p = Path(d)
    assert p.is_dir()
    assert p == (tmp_path / "chats" / "abc-123").resolve()


def test_chat_scratch_dir_sanitizes_thread_id(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    d = folders.chat_scratch_dir("../../etc/passwd")
    p = Path(d)
    assert p.is_dir()
    assert p.parent == (tmp_path / "chats").resolve()


def test_chat_body_accepts_chat_mode():
    body = app_mod.ChatBody(message="hello", folder=None, chat_mode=True)
    assert body.chat_mode is True
    assert body.folder is None


def test_chat_mode_agent_is_read_only_and_uses_static_folder_prompt(tmp_path, monkeypatch):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent, config

    seen_prompts: list[str] = []

    class Recorder(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "recorder"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            first = messages[0]
            seen_prompts.append(first.text if hasattr(first, "text") else str(first.content))
            return ChatResult(generations=[ChatGeneration(message=AIMessage("ok"))])

    monkeypatch.setattr(config, "build_model", lambda *a, **k: Recorder())

    captured = {}
    real_create = agent.create_agent

    def spy_create(model, *, tools=None, middleware=None, **kwargs):
        captured["tools"] = [getattr(t, "name", "") for t in (tools or [])]
        captured["fs_tools"] = [
            t.name
            for m in (middleware or [])
            if isinstance(m, agent._FilesystemMiddleware)
            for t in m.tools
        ]
        return real_create(model, tools=tools, middleware=middleware, **kwargs)

    monkeypatch.setattr(agent, "create_agent", spy_create)

    d1, d2 = tmp_path / "chats" / "uuid-1", tmp_path / "chats" / "uuid-2"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)
    g1 = agent.build_agent(InMemorySaver(), root_dir=str(d1), model_name="lmstudio:x", thread_id="uuid-1", chat_mode=True)
    g1.invoke({"messages": [{"role": "user", "content": "hi"}]}, {"configurable": {"thread_id": "uuid-1"}})
    assert captured["fs_tools"] == ["read_file"]
    for forbidden in ("explore_codebase", "start_background_command", "check_background_command", "stop_background_command"):
        assert forbidden not in captured["tools"]

    g2 = agent.build_agent(InMemorySaver(), root_dir=str(d2), model_name="lmstudio:x", thread_id="uuid-2", chat_mode=True)
    g2.invoke({"messages": [{"role": "user", "content": "hi"}]}, {"configurable": {"thread_id": "uuid-2"}})

    assert "Your scratch folder is `/`." in seen_prompts[0]
    assert "uuid-1" not in seen_prompts[0]
    assert seen_prompts[0] == seen_prompts[1]


def test_chat_and_desktop_permission_clamping(monkeypatch):
    from fastapi.testclient import TestClient
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import config, models as models_mod

    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setattr(models_mod, "lookup", lambda p, n: models_mod.ModelInfo(name=n, vision=False))
    app_mod.app.state.checkpointer = InMemorySaver()

    seen: list[dict] = []

    def spy_build(*args, **kwargs):
        seen.append(kwargs)
        raise RuntimeError("stop")

    monkeypatch.setattr(app_mod.agent_mod, "build_agent", spy_build)
    client = TestClient(app_mod.app)

    # Pure Chat mode clamps everything outside ("default", "auto") to "default".
    for req_mode, expected in [
        ("default", "default"),
        ("auto", "auto"),
        ("bypassPermissions", "default"),
        ("full", "default"),
        ("acceptEdits", "default"),
        ("plan", "default"),
        ("dontAsk", "default"),
    ]:
        seen.clear()
        client.post("/chat/stream", json={"message": "hi", "chat_mode": True, "permission_mode": req_mode, "model": "lmstudio:x"})
        assert seen[0]["chat_mode"] is True
        assert seen[0]["permission_mode"] == expected

    # Desktop mode downgrades bypassPermissions / full to auto.
    for req_mode, expected in [("bypassPermissions", "auto"), ("full", "auto"), ("default", "default")]:
        seen.clear()
        client.post("/chat/stream", json={"message": "hi", "chat_mode": True, "desktop_mode": True, "permission_mode": req_mode, "model": "lmstudio:x"})
        assert seen[0]["permission_mode"] == expected
