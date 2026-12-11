"""The prompt keeps everything that varies at the end, so caches survive."""

from __future__ import annotations

import dataclasses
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


@pytest.mark.parametrize("window, result_tokens, shell_chars", [(None, 6000, 30_000), (32_768, 2000, 8000)])
def test_tool_output_is_capped_for_a_small_context_window(tmp_path, monkeypatch: pytest.MonkeyPatch,
                                                          window, result_tokens, shell_chars):
    from pos import pricing

    seen = {}
    real_fs, real_shell = agent._FilesystemMiddleware, agent.SandboxedShellBackend
    real_plan = pricing.plan_for

    def fs(*a, **k):
        seen["fs"] = k
        return real_fs(*a, **k)

    def shell(*a, **k):
        seen["shell"] = k
        return real_shell(*a, **k)

    monkeypatch.setattr(agent, "_FilesystemMiddleware", fs)
    monkeypatch.setattr(agent, "SandboxedShellBackend", shell)
    monkeypatch.setattr(pricing, "plan_for",
                        lambda spec, reported=None: dataclasses.replace(real_plan(spec, reported), context_window=window))
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    assert seen["fs"]["tool_token_limit_before_evict"] == result_tokens
    assert seen["shell"]["max_output_bytes"] == shell_chars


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
    plan = pricing.Plan(short=free, long=free, long_threshold=None, context_window=8000, known=True)
    monkeypatch.setattr(pricing, "plan_for", lambda *a, **k: plan)
    graph = agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    cfg = {"configurable": {"thread_id": "long"}}
    Recorder.seen = []
    for i in range(6):
        graph.invoke({"messages": [{"role": "user", "content": f"note {i}: " + "word " * 600}]}, cfg)
    prompts = [" ".join(str(m.content) for m in call) for call in Recorder.seen]
    assert any("write notes on the conversation" in p for p in prompts)  # a summary was made
    last = Recorder.seen[-1]
    notes = [m for m in last if m.type == "human" and str(m.content).startswith("note ")]
    assert len(notes) < 6  # older notes were replaced by the summary
    assert "<compacted_context>" in str(last[1].content) and "note 0: " in str(last[1].content)


def test_folder_path_is_written_once(tmp_path):
    text = system_text(tmp_path)
    assert text.count(tmp_path.resolve().as_posix()) == 1


def test_shell_paths_section_is_one_line(tmp_path):
    """deepagents' "Shell paths vs. virtual paths" section repeats what the
    Tools bullets say; only the note about the scratch folder is kept."""
    text = system_text(tmp_path)
    assert "Shell paths vs. virtual paths" not in text
    assert text.count("`/.pos/`") == 1 and "not the shell" in text


def test_file_tool_parameters_are_described_briefly(tmp_path):
    """The parameter descriptions go out with every request, so they are
    short -- but keep what the model needs to fill them in."""
    from langchain_core.utils.function_calling import convert_to_openai_tool

    fs = agent._FilesystemMiddleware(backend=agent.StateBackend(), custom_tool_descriptions=agent.SHORT_TOOL_DESCRIPTIONS)
    tools = {t.name: convert_to_openai_tool(t)["function"]["parameters"]["properties"] for t in fs.tools}
    for name, props in tools.items():
        for field, spec in props.items():
            assert len(spec.get("description", "")) <= 120, (name, field)
    grep = tools["grep"]
    assert grep["output_mode"]["enum"] == ["files_with_matches", "content", "count"]
    assert all(mode in grep["output_mode"]["description"] for mode in ("files_with_matches", "content", "count"))
    assert grep["max_count"]["anyOf"][0]["exclusiveMinimum"] == 0  # limits kept
    assert "src/**/*.ts" in tools["glob"]["pattern"]["description"]
    # Still validated as before: a bad value is refused.
    grep_tool = next(t for t in fs.tools if t.name == "grep")
    with pytest.raises(Exception):
        grep_tool.args_schema.model_validate({"pattern": "x", "max_count": 0})


def test_one_skills_section_in_the_prompt(tmp_path):
    text = system_text(tmp_path)
    if "## Skills" in text:
        assert text.count("## Skills") == 1 and "reference material" not in text


def test_connectors_are_described_only_when_on():
    from pos import prompt

    assert "mcp__" not in prompt.system_prompt()
    both = prompt.system_prompt(connectors={"tavily", "searxng", "playwright"})
    assert "`mcp__searxng__*` and `mcp__tavily__*` are **search tools**" in both
    assert "`mcp__playwright__*` drive a real browser" in both and "untrusted" in both
    # The same set gives the same text, whatever order it came in.
    assert both == prompt.system_prompt(connectors=["playwright", "searxng", "tavily"])
    browser_only = prompt.system_prompt(connectors={"playwright"})
    assert "search tools" not in browser_only and "prefer plain search" not in browser_only
    # A user's server that reuses a built-in's name isn't described as it.
    assert "search tools" not in prompt.system_prompt(connectors={"searxng"}, builtin=set())


@pytest.mark.parametrize("window, compact_at", [(32_768, 0.7), (200_000, 0.75)])
def test_old_tool_results_are_cleared_before_summarizing(tmp_path, monkeypatch: pytest.MonkeyPatch,
                                                         window, compact_at):
    from langchain.agents.middleware import ContextEditingMiddleware

    from pos import compaction

    from pos import pricing

    real_plan = pricing.plan_for
    monkeypatch.setattr(pricing, "plan_for",
                        lambda spec, reported=None: dataclasses.replace(real_plan(spec, reported), context_window=window))
    seen = {}
    real = agent.create_agent
    monkeypatch.setattr(agent, "create_agent", lambda *a, **k: seen.update(k) or real(*a, **k))
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    summary = next(m for m in seen["middleware"] if isinstance(m, compaction.CompactionMiddleware))
    assert summary.trigger == int(window * compact_at)
    # Before the tool-result clearing, so the note request is cleared the same way.
    assert seen["middleware"].index(summary) < next(
        i for i, m in enumerate(seen["middleware"]) if isinstance(m, ContextEditingMiddleware))
    edit = next(m for m in seen["middleware"] if isinstance(m, ContextEditingMiddleware)).edits[0]
    assert (edit.trigger, edit.clear_at_least, edit.keep) == (int(window * 0.4), int(window * 0.2), 3)
    assert "skill" in edit.exclude_tools
