"""Builds the trace payload for one turn: usage, cost, model, and tool
calls, in the shape sent as the `done` SSE event and stored per turn.

Verified against a real tool-calling turn (see the backend design
discussion): a turn can span multiple AIMessages (one per tool-call
round), each carrying its own `usage_metadata` -- so cost is summed
across every new message in the turn, not read off just the last one.

Per-tool cost follows the OpenTelemetry GenAI convention: tokens belong
to model calls, never to tools. A tool has no token count of its own --
what it costs you is the growth it causes in the *next* round's input.
So a tool's cost here is a delta between two provider-reported numbers,
not something re-counted client-side.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain.messages import AIMessage, ToolMessage

from pos import config, pricing

logger = logging.getLogger(__name__)

_counter_model: Any | None = None


def _count_tokens(message: ToolMessage) -> int:
    """Counts one tool result's tokens, for splitting a shared delta.

    Uses the model's own encoding via `get_num_tokens_from_messages`,
    which runs locally (no API call) and accounts for the role and
    tool_call_id overhead that a bare tokenizer would miss. Falls back to
    a character estimate if the model can't be built -- this only ever
    decides the *ratio* within a round, never a total.

    Args:
        message: The tool result to measure.

    Returns:
        A token count, at least 1 so a round of empty results still
        splits evenly rather than dividing by zero.
    """
    global _counter_model
    try:
        if _counter_model is None:
            _counter_model = config.build_model(config.MODEL_NAME)
        return max(1, _counter_model.get_num_tokens_from_messages([message]))
    except Exception:  # noqa: BLE001 -- counting must never break a reply
        logger.debug("token counter unavailable; falling back to a character estimate")
        return max(1, len(str(message.content)) // 4)


def _count_text(text: str) -> int:
    """Counts a piece of text's tokens, as _count_tokens does a message's."""
    global _counter_model
    try:
        if _counter_model is None:
            _counter_model = config.build_model(config.MODEL_NAME)
        return _counter_model.get_num_tokens(text)
    except Exception:  # noqa: BLE001 -- counting must never break a reply
        return max(1, len(text) // 4)


def _split_delta(delta: int, results: list[ToolMessage | None]) -> list[int]:
    """Divides one round's growth between the tools that caused it.

    Args:
        delta: The real, provider-reported growth to divide up.
        results: Each tool call's result, in order. A missing result is
            weighted as 1.

    Returns:
        One count per tool, summing to exactly `delta` -- the remainder
        goes to the last tool so the parts always tie back to the total.
    """
    if len(results) == 1:
        return [delta]
    weights = [_count_tokens(r) if r is not None else 1 for r in results]
    total = sum(weights)
    shares = [delta * w // total for w in weights]
    shares[-1] += delta - sum(shares)
    return shares


def build_trace(
    new_messages: list[Any],
    reasoning_effort: str,
    model_spec: str | None = None,
    timings: dict[str, int] | None = None,
) -> dict:
    """Builds the trace payload for the messages a single turn produced.

    Args:
        new_messages: The messages this turn added -- i.e. the tail of
            `stream.output["messages"]` beyond however many messages the
            thread had before this call. Includes every tool-call round,
            not just the final answer.
        reasoning_effort: The `reasoning_effort` value this turn was
            called with.
        model_spec: The model as configured, e.g. "openai:gpt-5". Prices
            differ between providers, so the rates come from this rather
            than from the model id the reply reported.
        timings: Milliseconds each round spent generating (first streamed
            piece to last), by message id -- what tok/s is measured over.
            Rounds missing from it get `gen_ms` None.

    Returns:
        A dict with `model`, `finish_reason`, `reasoning_effort`, `usage`
        (token counts, cache counts, `cost_usd`, and a per-round
        breakdown), and `tool_calls` (each tagged with its round and what
        it cost).
    """
    ai_messages = [m for m in new_messages if isinstance(m, AIMessage)]
    tool_messages = {m.tool_call_id: m for m in new_messages if isinstance(m, ToolMessage)}

    input_tokens = output_tokens = total_tokens = 0
    cache_read = cache_creation = reasoning_tokens = 0
    reasoning_estimated = False
    # Priced per round: a long-context tier applies to one request's input,
    # so summing a turn's rounds first billed a 5-round turn of small
    # prompts as if it were one huge prompt.
    turn_cost = 0.0
    unpriced = 0  # rounds whose model has no known price
    # Prices are per provider, so they follow the configured spec, not the
    # model id the reply reported -- the same model costs differently on
    # Azure and on OpenAI.
    spec = model_spec or config.MODEL_NAME
    timings = timings or {}
    # Whether the provider said anything about its cache. LM Studio's Chat
    # Completions reports nothing, and "nothing" must read as unknown -- not
    # as a miss, which a reported 0 is.
    cache_reported = False
    rounds: list[dict] = []
    for index, msg in enumerate(ai_messages):
        usage = msg.usage_metadata or {}
        details = usage.get("input_token_details") or {}
        out_details = usage.get("output_token_details") or {}

        round_input = usage.get("input_tokens") or 0
        input_tokens += round_input
        output_tokens += usage.get("output_tokens") or 0
        total_tokens += usage.get("total_tokens") or 0
        cache_read += details.get("cache_read") or 0
        cache_creation += details.get("cache_creation") or 0
        # Reasoning tokens are a *breakdown of* output_tokens, not an extra
        # charge on top: the model thinks, we're billed for it at the output
        # rate, and the thinking itself is stripped from the reply. So this
        # is recorded for visibility only -- cost_usd below must not add it.
        reasoning = "".join(
            block.get("reasoning") or "" for block in msg.content_blocks if block.get("type") == "reasoning"
        )
        round_reasoning = out_details.get("reasoning") or 0
        # llama.cpp's server sends the thinking but no count of it: counted
        # here instead, and marked as an estimate.
        round_estimated = not round_reasoning and bool(reasoning.strip())
        if round_estimated:
            # Never more than the round's whole output, which includes it.
            estimate, output = _count_text(reasoning), usage.get("output_tokens") or 0
            round_reasoning = min(estimate, output) if output else estimate
        reasoning_estimated = reasoning_estimated or round_estimated
        reasoning_tokens += round_reasoning
        round_reported = "cache_read" in details
        cache_reported = cache_reported or round_reported
        round_cost = pricing.call_cost(
            spec,
            round_input,
            usage.get("output_tokens") or 0,
            details.get("cache_read") or 0,
            details.get("cache_creation") or 0,
            reported=msg.response_metadata.get("model_name"),
        )
        if round_cost is None:
            unpriced += 1
        else:
            turn_cost += round_cost

        # How much bigger this round's prompt was than the last one's. On the
        # first round there is nothing to compare against: its input is the
        # thread as it already stood, not growth.
        previous = rounds[-1]["input_tokens"] if rounds else None
        rounds.append({
            "index": index,
            "input_tokens": round_input,
            "output_tokens": usage.get("output_tokens") or 0,
            "reasoning_tokens": round_reasoning,
            "reasoning_estimated": round_estimated,
            "cache_read": details.get("cache_read") or 0,
            "cache_creation": details.get("cache_creation") or 0,
            "cache_reported": round_reported,
            "gen_ms": timings.get(msg.id) if msg.id else None,
            "delta": None if previous is None else round_input - previous,
            "tool_calls": len(msg.tool_calls),
            # What the model said in this round, before its tool calls ran.
            # The transcript keeps one blob of text per turn, so this is the
            # only place the commentary between tool batches survives.
            "text": msg.text or "",
            # What it thought first, for models that report it (LM Studio's
            # reasoning_content). A round can be all thinking and no text --
            # this is then the only record of why the reply came back empty.
            "reasoning": reasoning,
        })

    final = ai_messages[-1] if ai_messages else None
    model = final.response_metadata.get("model_name") if final else None
    # The Responses API reports `status` ("completed", "incomplete") where
    # Chat Completions reported `finish_reason`. Read both so the field keeps
    # meaning something whichever API answered.
    finish_reason = (
        final.response_metadata.get("finish_reason") or final.response_metadata.get("status")
        if final
        else None
    )

    # `input_tokens` above is the sum over every round, which is what the turn
    # cost -- but it is not how big the conversation is. Each round resends the
    # whole thread, so the *last* round's input is the context as it now
    # stands. A turn with 11 rounds bills ~121k while the thread is ~17k.
    context_tokens = (final.usage_metadata or {}).get("input_tokens") or 0 if final else 0

    # A round's tool calls are paid for by the *next* round, which is the one
    # that has to carry their results. One tool in a round gets the whole
    # delta exactly; several share it, split by result size.
    tool_calls = []
    for index, msg in enumerate(ai_messages):
        if not msg.tool_calls:
            continue
        results = [tool_messages.get(call["id"]) for call in msg.tool_calls]
        next_delta = rounds[index + 1]["delta"] if index + 1 < len(rounds) else None
        if next_delta is None:
            costs: list[int | None] = [None] * len(msg.tool_calls)
        else:
            costs = list(_split_delta(next_delta, results))
        for call, result_msg, cost in zip(msg.tool_calls, results, costs, strict=True):
            tool_calls.append({
                "name": call["name"],
                "args": call["args"],
                "result": result_msg.content if result_msg else None,
                "round": index,
                "cost_tokens": cost,
                # True when the round made several calls, so this number is a
                # share of a real delta rather than the delta itself.
                "cost_estimated": len(msg.tool_calls) > 1,
                # The tool reported a failure: counted on the usage page.
                "error": getattr(result_msg, "status", None) == "error",
            })

    return {
        "model": model,
        "finish_reason": finish_reason,
        "reasoning_effort": reasoning_effort,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "cache_read": cache_read,
            "cache_creation": cache_creation,
            "reasoning_tokens": reasoning_tokens,
            # True when some of it was counted here, not reported by the server.
            "reasoning_estimated": reasoning_estimated,
            "context_tokens": context_tokens,
            # None when no round could be priced; `cost_known` is False when
            # any couldn't -- the UI says "unknown" or "partial", not $0.
            "cost_usd": None if ai_messages and unpriced == len(ai_messages) else turn_cost,
            "cost_known": unpriced == 0,
            "cache_reported": cache_reported,
            # The rounds' generating time, summed: tok/s for the whole turn
            # without the tool runs between rounds. None when no round was timed.
            "gen_ms": sum(r["gen_ms"] for r in rounds if r["gen_ms"] is not None)
            if any(r["gen_ms"] is not None for r in rounds)
            else None,
            # The model's own limit, to compare `context_tokens` against.
            # `model` here is the versioned id the reply reported; the
            # catalogue lookup strips the date to find it.
            "context_window": pricing.plan_for(spec, model).context_window,
            "rounds": rounds,
        },
        "tool_calls": tool_calls,
    }
