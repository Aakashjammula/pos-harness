"""The trace says when cache use is unknown, and how fast each round ran.

A provider that reports no cache numbers at all is not a cache miss: the
table showed "miss" for every LM Studio turn while its cache was serving
99% of the prompt. And tok/s was measured over the whole turn, tool runs
included, so it was only filled for a turn and wrong when tools ran.
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, ToolMessage

from pos import trace


def _ai(id_: str, details: dict | None, tools: bool = False) -> AIMessage:
    usage = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}
    if details is not None:
        usage["input_token_details"] = details
    calls = [{"name": "ls", "args": {}, "id": f"call-{id_}"}] if tools else []
    return AIMessage("", id=id_, usage_metadata=usage, tool_calls=calls)


def test_no_cache_numbers_means_unknown_not_miss():
    t = trace.build_trace([_ai("a", None)], reasoning_effort="low", model_spec="lmstudio:x")
    assert t["usage"]["cache_reported"] is False
    assert t["usage"]["rounds"][0]["cache_reported"] is False


def test_a_reported_zero_is_a_real_miss():
    t = trace.build_trace([_ai("a", {"cache_read": 0})], reasoning_effort="low", model_spec="lmstudio:x")
    assert t["usage"]["cache_reported"] is True
    assert t["usage"]["rounds"][0]["cache_reported"] is True
    assert t["usage"]["cache_read"] == 0


def test_each_round_gets_its_own_generating_time():
    messages = [
        _ai("r1", {"cache_read": 90}, tools=True),
        ToolMessage("files", tool_call_id="call-r1"),
        _ai("r2", {"cache_read": 95}),
    ]
    t = trace.build_trace(messages, reasoning_effort="low", model_spec="lmstudio:x", timings={"r1": 1000, "r2": 2000})
    assert [r["gen_ms"] for r in t["usage"]["rounds"]] == [1000, 2000]
    # The turn's time is the rounds' generating time only -- not the tool run between them.
    assert t["usage"]["gen_ms"] == 3000


def test_rounds_without_timing_stay_unknown():
    t = trace.build_trace([_ai("a", None)], reasoning_effort="low", model_spec="lmstudio:x")
    assert t["usage"]["rounds"][0]["gen_ms"] is None
    assert t["usage"]["gen_ms"] is None
