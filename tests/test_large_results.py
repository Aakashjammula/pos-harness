"""Large tool results are kept with the chat, not written into the user's folder."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver

from pos import agent, config, mcp


class Calls(BaseChatModel):
    """Calls `big`, then `ls /`, then answers."""

    @property
    def _llm_type(self) -> str:
        return "calls"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Calls":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        done = sum(isinstance(m, ToolMessage) for m in messages)
        script = [
            {"name": "mcp__x__big", "args": {}, "id": "c1"},
            {"name": "ls", "args": {"path": "/"}, "id": "c2"},
            {"name": "read_file", "args": {"file_path": "/.pos/large_tool_results/c1", "limit": 3}, "id": "c3"},
        ]
        msg = AIMessage("", tool_calls=[script[done]]) if done < len(script) else AIMessage("done")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_large_result_stays_out_of_the_folder(tmp_path, monkeypatch):
    from pos import sandbox

    # No sandbox: results stay in the chat's state (/.pos/).
    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(False, "no bwrap"))
    big = StructuredTool.from_function(lambda: "word " * 40_000, name="mcp__x__big", description="Big output.")
    monkeypatch.setattr(mcp.registry, "snapshot", lambda: ([big], {"mcp__x__big": True}))
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Calls())
    (tmp_path / "app.py").write_text("x = 1\n")
    graph = agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    out = graph.invoke({"messages": [{"role": "user", "content": "go"}]}, {"configurable": {"thread_id": "t"}})
    results = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert "large_tool_results" in str(results[0].content)  # it was offloaded...
    assert sorted(p.name for p in tmp_path.iterdir()) == ["app.py"]  # ...but not into the folder
    listing = str(results[1].content)
    assert "app.py" in listing and "large_tool_results" not in listing and ".pos" not in listing
    assert "word" in str(results[2].content)  # the model can still read it back


class CallsTmp(Calls):
    """As Calls, reading the result back from the shell-visible /tmp."""

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        done = sum(isinstance(m, ToolMessage) for m in messages)
        script = [
            {"name": "mcp__x__big", "args": {}, "id": "c1"},
            {"name": "read_file", "args": {"file_path": "/tmp/large_tool_results/c1", "offset": 0, "limit": 5}, "id": "c2"},
        ]
        msg = AIMessage("", tool_calls=[script[done]]) if done < len(script) else AIMessage("done")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_large_result_goes_where_the_shell_can_read_it(tmp_path, monkeypatch):
    """With the sandbox on, a long result is saved in the chat's /tmp -- the
    same file a command sees at /tmp/large_tool_results/... -- and one-line
    JSON is broken into lines, so it can be read in parts or parsed."""
    import json

    from pos import sandbox

    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(True, ""))
    monkeypatch.setattr(sandbox, "tmp_root", lambda: tmp_path / "tmps")
    rows = [{"id": i, "note": "expense " * 20, "paid": f"{i}.00"} for i in range(800)]
    big = StructuredTool.from_function(
        lambda: json.dumps({"expenses": rows}), name="mcp__x__big", description="Big output."
    )
    monkeypatch.setattr(mcp.registry, "snapshot", lambda: ([big], {"mcp__x__big": True}))
    monkeypatch.setattr(config, "build_model", lambda *a, **k: CallsTmp())
    project = tmp_path / "project"
    project.mkdir()
    graph = agent.build_agent(InMemorySaver(), root_dir=str(project), model_name="lmstudio:x", thread_id="chat-1")
    out = graph.invoke({"messages": [{"role": "user", "content": "go"}]}, {"configurable": {"thread_id": "chat-1"}})
    results = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert "/tmp/large_tool_results/c1" in str(results[0].content)
    saved = sandbox.chat_tmp("chat-1") / "large_tool_results" / "c1"
    assert saved.is_file()  # on disk, where the shell's /tmp is
    assert json.loads(saved.read_text())["expenses"][799]["paid"] == "799.00"  # whole and parseable
    assert saved.read_text().count("\n") > 800  # in lines, not one
    assert '"expenses"' in str(results[1].content)  # read_file pages it
    assert list(project.iterdir()) == []


def test_readable_json_leaves_short_and_non_json_results_alone():
    short = ToolMessage('{"a": 1}', tool_call_id="x")
    assert agent._readable_json(short) is short
    text = ToolMessage("word " * 1000, tool_call_id="x")
    assert agent._readable_json(text) is text
    blocks = ToolMessage([{"type": "text", "text": '{"k": "' + "v" * 3000 + '"}'}], tool_call_id="x")
    assert "\n" in agent._readable_json(blocks).content[0]["text"]
