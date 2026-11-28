"""A round that ends with only thinking -- no answer, no tool call -- is
asked once more for the answer, instead of leaving the user with nothing.
Small local models (Spark, Qwen 3.5 9B) do this on long prompts."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import agent, config


class ThinksFirst(BaseChatModel):
    """Answers with nothing the first time, then "the answer"."""

    calls: list = []

    @property
    def _llm_type(self) -> str:
        return "thinks-first"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ThinksFirst":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        ThinksFirst.calls.append(messages)
        text = "" if len(ThinksFirst.calls) == 1 else "the answer"
        return ChatResult(generations=[ChatGeneration(message=AIMessage(text))])


def test_empty_reply_is_retried_once(tmp_path, monkeypatch):
    ThinksFirst.calls = []
    monkeypatch.setattr(config, "build_model", lambda *a, **k: ThinksFirst())
    graph = agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    out = graph.invoke({"messages": [{"role": "user", "content": "hi"}]}, {"configurable": {"thread_id": "t"}})
    assert out["messages"][-1].text == "the answer"
    assert len(ThinksFirst.calls) == 2
    # The nudge is only for that one request, never saved in the chat.
    assert not any("reply to the user now" in str(m.content) for m in out["messages"])


def test_never_loops(tmp_path, monkeypatch):
    class AlwaysEmpty(ThinksFirst):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            ThinksFirst.calls.append(messages)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(""))])

    ThinksFirst.calls = []
    monkeypatch.setattr(config, "build_model", lambda *a, **k: AlwaysEmpty())
    graph = agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    graph.invoke({"messages": [{"role": "user", "content": "hi"}]}, {"configurable": {"thread_id": "t"}})
    assert len(ThinksFirst.calls) == 2
