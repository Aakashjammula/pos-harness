"""Summarizing a long agent task keeps the task.

An agent task has one human message (the request) and then many tool
rounds. langchain's default trim kept only the latest 4000 tokens and then
dropped everything before the first human message -- leaving nothing, so
the summary was "Previous conversation was too long to summarize." and the
model lost its task.
"""

import dataclasses

import pytest
from langchain.agents.middleware import SummarizationMiddleware
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from pos import agent

TASK = "TASK: rename every widget in src/ to gadget and make the tests pass"


class RecordingModel(GenericFakeChatModel):
    """A fake model that keeps the prompts it was sent."""

    prompts: list = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append(messages)
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def _task_history(rounds: int, result_chars: int = 2000) -> list:
    messages: list = [HumanMessage(TASK, id="h0")]
    for i in range(rounds):
        messages.append(AIMessage("", tool_calls=[{"id": f"c{i}", "name": "read_file", "args": {"path": f"/f{i}.py"}}],
                                  id=f"a{i}"))
        messages.append(ToolMessage(f"round {i} " + "x" * result_chars, tool_call_id=f"c{i}", id=f"t{i}"))
    return messages


def _middleware(model, budget: int) -> agent.TaskKeepingSummarization:
    return agent.TaskKeepingSummarization(model, trigger=("tokens", 1000), keep=("tokens", 500),
                                          trim_tokens_to_summarize=budget)


def _model() -> RecordingModel:
    return RecordingModel(messages=iter([AIMessage("the summary")] * 5), prompts=[])


def test_langchains_own_trim_loses_a_single_request_task():
    """The bug this guards against, so the test notices if langchain fixes it."""
    stock = SummarizationMiddleware(_model(), trigger=("tokens", 1000), keep=("tokens", 500),
                                    trim_tokens_to_summarize=4000)
    assert stock._trim_messages_for_summary(_task_history(60)) == []


def test_trimmed_history_keeps_the_task_and_the_latest_rounds():
    mw = _middleware(_model(), budget=4000)
    history = _task_history(60)
    trimmed = mw._trim_messages_for_summary(history)
    assert trimmed and trimmed[0].content == TASK
    assert trimmed[-1] is history[-1]
    assert mw.token_counter(trimmed) <= 4000
    # The latest rounds, in order, with nothing from the middle invented.
    assert trimmed[1:] == history[-(len(trimmed) - 1):]


def test_summary_prompt_contains_the_task():
    model = _model()
    mw = _middleware(model, budget=4000)
    summary = mw._create_summary(_task_history(60))
    assert summary == "the summary"
    sent = str(model.prompts[-1])
    assert TASK in sent and "round 59" in sent and "round 0 " not in sent


def test_short_history_is_summarized_whole():
    mw = _middleware(_model(), budget=100_000)
    history = _task_history(5)
    assert mw._trim_messages_for_summary(history) == history


def test_oversized_last_message_and_task_are_cut_not_dropped():
    mw = _middleware(_model(), budget=1000)
    history = [HumanMessage(TASK + " " + "y" * 20_000), *_task_history(1, result_chars=50_000)[1:]]
    trimmed = mw._trim_messages_for_summary(history)
    assert trimmed[0].content.startswith(TASK)
    assert trimmed[-1].content.endswith("x" * 100)
    assert mw.token_counter(trimmed) <= 1100


def test_before_model_replaces_history_with_a_real_summary():
    model = _model()
    mw = agent.TaskKeepingSummarization(model, trigger=("tokens", 5000), keep=("tokens", 2000),
                                        trim_tokens_to_summarize=4000)
    update = mw.before_model({"messages": _task_history(60)}, None)
    summary = update["messages"][1]
    assert "the summary" in summary.content
    assert "too long to summarize" not in summary.content
    assert TASK in str(model.prompts[-1])


@pytest.mark.parametrize("window", [32_768, 200_000])
def test_agent_sizes_the_summary_input_to_the_window(tmp_path, monkeypatch: pytest.MonkeyPatch, window):
    from pos import pricing

    real_plan = pricing.plan_for
    monkeypatch.setattr(pricing, "plan_for",
                        lambda spec, reported=None: dataclasses.replace(real_plan(spec, reported), context_window=window))
    seen = {}
    real = agent.create_agent
    monkeypatch.setattr(agent, "create_agent", lambda *a, **k: seen.update(k) or real(*a, **k))
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    summary = next(m for m in seen["middleware"] if isinstance(m, SummarizationMiddleware))
    assert isinstance(summary, agent.TaskKeepingSummarization)
    assert summary.trim_tokens_to_summarize == int(window * agent.SUMMARY_INPUT)
