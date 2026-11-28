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
