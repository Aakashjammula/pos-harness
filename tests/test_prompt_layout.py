"""The prompt keeps everything that varies at the end, so caches survive."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import agent, config


class Recorder(BaseChatModel):
    """Answers "ok" and keeps every prompt it was sent."""

    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "recorder"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Recorder":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        Recorder.seen.append(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage("ok"))])


def system_text(folder) -> str:
    Recorder.seen = []
    graph = agent.build_agent(InMemorySaver(), root_dir=str(folder), model_name="lmstudio:x")
    graph.invoke({"messages": [{"role": "user", "content": "hi"}]}, {"configurable": {"thread_id": "t"}})
    first = Recorder.seen[0][0]
    return first.text if hasattr(first, "text") else str(first.content)


@pytest.fixture(autouse=True)
def fake_model(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Recorder())


def test_folder_is_the_last_thing_in_the_system_prompt(tmp_path):
    text = system_text(tmp_path)
    folder = tmp_path.resolve().as_posix()
    assert text.rstrip().endswith("put them at `/`.")
    assert text.index(folder) > text.index("Skills")


def test_system_prompt_is_identical_up_to_the_folder_across_folders(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    ta, tb = system_text(a), system_text(b)
    head_a = ta[: ta.index("## This folder")]
    head_b = tb[: tb.index("## This folder")]
    assert head_a == head_b
    assert a.resolve().as_posix() not in head_a


def test_tool_output_is_capped_for_a_small_context_window(tmp_path, monkeypatch: pytest.MonkeyPatch):
    seen = {}
    real_fs, real_shell = agent.FilesystemMiddleware, agent.SandboxedShellBackend

    def fs(*a, **k):
        seen["fs"] = k
        return real_fs(*a, **k)

    def shell(*a, **k):
        seen["shell"] = k
        return real_shell(*a, **k)

    monkeypatch.setattr(agent, "FilesystemMiddleware", fs)
    monkeypatch.setattr(agent, "SandboxedShellBackend", shell)
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    assert seen["fs"]["tool_token_limit_before_evict"] == 6000
    assert seen["shell"]["max_output_bytes"] == 30_000


def test_guard_runs_right_after_path_rewriting(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from pos.guards import GuardMiddleware

    seen = {}
    real = agent.create_agent
    monkeypatch.setattr(agent, "create_agent", lambda *a, **k: seen.update(k) or real(*a, **k))
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    kinds = [type(m) for m in seen["middleware"]]
    assert kinds.index(GuardMiddleware) == kinds.index(agent.RealPathMiddleware) + 1


def test_long_chats_are_summarized_before_the_window_fills(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from pos import pricing

    from pos.models import Rates

    free = Rates(input=0, cached=0, cache_write=0, output=0)
    plan = pricing.Plan(short=free, long=free, long_threshold=None, context_window=2000, known=True)
    monkeypatch.setattr(pricing, "plan_for", lambda *a, **k: plan)
    graph = agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    cfg = {"configurable": {"thread_id": "long"}}
    Recorder.seen = []
    for i in range(6):
        graph.invoke({"messages": [{"role": "user", "content": f"note {i}: " + "word " * 300}]}, cfg)
    prompts = [" ".join(str(m.content) for m in call) for call in Recorder.seen]
    assert any("Context Extraction Assistant" in p for p in prompts)  # a summary was made
    last = Recorder.seen[-1]
    notes = [m for m in last if m.type == "human" and str(m.content).startswith("note ")]
    assert len(notes) < 6  # older notes were replaced by the summary
