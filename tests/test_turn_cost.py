"""A turn's cost is the sum of its rounds, each priced on its own input."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage

from pos import models, pricing, trace


@pytest.fixture
def tiered(monkeypatch: pytest.MonkeyPatch):
    # $1/M input below 1,000 tokens per call, $10/M at or above; output free.
    plan = pricing.Plan(
        short=models.Rates(input=1.0, cached=0.0, cache_write=0.0, output=0.0),
        long=models.Rates(input=10.0, cached=0.0, cache_write=0.0, output=0.0),
        long_threshold=1000,
        context_window=None,
        known=True,
    )
    monkeypatch.setattr(pricing, "plan_for", lambda *a, **k: plan)


def round_(input_tokens: int) -> AIMessage:
    return AIMessage(
        "",
        usage_metadata={"input_tokens": input_tokens, "output_tokens": 0, "total_tokens": input_tokens},
    )


def test_rounds_under_the_threshold_are_not_billed_as_long_context(tiered):
    payload = trace.build_trace([round_(800), round_(900)], reasoning_effort="low", model_spec="openai:x")
    # 1,700 tokens at the short rate -- not at the long rate because the sum passed 1,000.
    assert payload["usage"]["cost_usd"] == pytest.approx(1700 * 1.0 / 1_000_000)


def test_a_round_over_the_threshold_is_billed_long(tiered):
    payload = trace.build_trace([round_(800), round_(1200)], reasoning_effort="low", model_spec="openai:x")
    assert payload["usage"]["cost_usd"] == pytest.approx((800 * 1.0 + 1200 * 10.0) / 1_000_000)


def test_tool_calls_dont_change_the_turn_cost(tiered):
    from langchain_core.messages import ToolMessage

    call = AIMessage(
        "",
        tool_calls=[{"name": "ls", "args": {}, "id": "c1"}],
        usage_metadata={"input_tokens": 500, "output_tokens": 0, "total_tokens": 500},
    )
    result = ToolMessage("a.py", tool_call_id="c1")
    payload = trace.build_trace([call, result, round_(552)], reasoning_effort="low", model_spec="openai:x")
    assert payload["usage"]["cost_usd"] == pytest.approx((500 + 552) * 1.0 / 1_000_000)


def test_unreported_reasoning_tokens_are_estimated(tiered, monkeypatch):
    """13: llama.cpp sends the thinking but reasoning_tokens 0; count it instead."""
    monkeypatch.setattr(trace, "_count_text", lambda text: len(text.split()))
    thought = AIMessage(
        content=[{"type": "reasoning", "reasoning": "one two three four"}, {"type": "text", "text": "hi"}],
        usage_metadata={"input_tokens": 10, "output_tokens": 50, "total_tokens": 60},
    )
    reported = AIMessage(
        content=[{"type": "reasoning", "reasoning": "a b"}],
        usage_metadata={"input_tokens": 10, "output_tokens": 9, "total_tokens": 19,
                        "output_token_details": {"reasoning": 7}},
    )
    usage = trace.build_trace([thought, reported], reasoning_effort="", model_spec="lmstudio:x")["usage"]
    assert [r["reasoning_tokens"] for r in usage["rounds"]] == [4, 7]
    assert [r["reasoning_estimated"] for r in usage["rounds"]] == [True, False]
    assert usage["reasoning_tokens"] == 11 and usage["reasoning_estimated"] is True
    plain = trace.build_trace([round_(5)], reasoning_effort="", model_spec="lmstudio:x")["usage"]
    assert plain["reasoning_tokens"] == 0 and plain["reasoning_estimated"] is False
