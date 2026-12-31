"""Counts every model call a turn makes, and what each one cost.

The trace (trace.py) reads usage off the AIMessages a turn left in the chat,
which misses every call whose reply was not kept there:

- the summary SummarizationMiddleware writes when a long chat is compacted
  -- one call over the whole history, often the biggest of the turn;
- the first, empty reply EmptyReplyMiddleware throws away before asking
  again;
- a round cut short by Stop or an error, which never reaches the chat.

The provider bills all of them. This is a LangChain callback handler, so it
sees each call as it ends, whoever made it, and is the turn's one source of
truth for tokens and cost; the trace keeps its per-round view of the chat.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
from collections.abc import Callable
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages.utils import count_tokens_approximately

from pos import pricing

logger = logging.getLogger(__name__)

# What a call was for, as shown in a turn's breakdown.
CHAT = "chat"  # a round of the conversation
COMPACTION = "compaction"  # summarizing a long chat to fit the window
RETRY = "retry"  # EmptyReplyMiddleware asking again after an empty reply
TITLE = "title"  # naming a new chat (see app._add_title_usage)
EXPLORE = "explore"  # the explore_codebase subagent's own rounds (subagent.py)
AUTO_MODE = "auto_mode"  # safety classifier checks (auto_mode.py)

# Run metadata naming a call's kind outright, for callers whose calls look
# like chat rounds from here: the explorer's are ordinary tool-calling
# requests, told apart only by who made them.
KIND_KEY = "pos_usage_kind"

# About this many characters to a token, for a stopped call's partial reply.
_CHARS_PER_TOKEN = 4


@dataclasses.dataclass
class Call:
    """One model call's usage and price.

    Attributes:
        kind: CHAT, COMPACTION, RETRY, TITLE or EXPLORE.
        cost_usd: None when the model has no known price.
        estimated: True when the provider reported no usage (a call stopped
            or failed mid-way) and the tokens were counted here instead.
    """

    kind: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
    estimated: bool = False
    model: str | None = None

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def usage_of(response: Any) -> tuple[dict | None, str | None]:
    """A finished call's `usage_metadata`, and the model id it reported.

    Read from the generated message, where LangChain puts it, else from the
    result's `llm_output` in OpenAI's own words. (None, ...) when neither
    has any.
    """
    usage: dict | None = None
    model: str | None = None
    for generations in getattr(response, "generations", None) or []:
        for gen in generations:
            message = getattr(gen, "message", None)
            found = getattr(message, "usage_metadata", None)
            model = model or (getattr(message, "response_metadata", None) or {}).get("model_name")
            if found:
                usage = _add(usage, found)
    output = getattr(response, "llm_output", None) or {}
    model = model or output.get("model_name")
    if usage is None and (raw := output.get("token_usage")):
        usage = {
            "input_tokens": raw.get("prompt_tokens") or 0,
            "output_tokens": raw.get("completion_tokens") or 0,
            "input_token_details": {"cache_read": (raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0},
        }
        reasoning_tokens = (raw.get("completion_tokens_details") or {}).get("reasoning_tokens")
        if reasoning_tokens is not None:
            usage["output_token_details"] = {"reasoning": reasoning_tokens}
    return usage, model


def _add(a: dict | None, b: dict) -> dict:
    if a is None:
        return dict(b)
    out = dict(a)
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        out[key] = (a.get(key) or 0) + (b.get(key) or 0)
    for key in ("input_token_details", "output_token_details"):
        merged = dict(a.get(key) or {})
        for k, v in (b.get(key) or {}).items():
            merged[k] = (merged.get(k) or 0) + (v or 0)
        out[key] = merged
    return out


def priced(kind: str, spec: str, usage: dict, reported: str | None = None, *, estimated: bool = False) -> Call:
    """A Call from one `usage_metadata`, priced at `spec`'s rates."""
    details = usage.get("input_token_details") or {}
    out_details = usage.get("output_token_details") or {}
    call = Call(
        kind=kind,
        input_tokens=usage.get("input_tokens") or 0,
        output_tokens=usage.get("output_tokens") or 0,
        cache_read=details.get("cache_read") or 0,
        cache_creation=details.get("cache_creation") or 0,
        reasoning_tokens=out_details.get("reasoning") or 0,
        estimated=estimated,
        model=reported,
    )
    call.cost_usd = pricing.call_cost(
        spec, call.input_tokens, call.output_tokens, call.cache_read, call.cache_creation, reported
    )
    return call


def _is_retry(messages: list) -> bool:
    """Whether this request is EmptyReplyMiddleware's second try."""
    from pos.agent import _ANSWER_NUDGE  # here, not at import: agent imports a great deal

    last = messages[-1] if messages else None
    return getattr(last, "type", None) == "human" and getattr(last, "content", None) == _ANSWER_NUDGE


class UsageMeter(BaseCallbackHandler):
    """Records every model call made while it is in a run's callbacks.

    Put it after app._StopHandler: that one raises from
    `on_chat_model_start` once Stop is pressed, and a call it refuses to
    start must not be counted here as one that started.

    Args:
        spec: The turn's model as configured, whose rates price each call.
        on_call: Called with each Call as it is recorded -- an unattended
            run's spending limit counts from this.
    """

    def __init__(self, spec: str, on_call: Callable[[Call], None] | None = None) -> None:
        self.spec = spec
        self.on_call = on_call
        self.calls: list[Call] = []
        self._lock = threading.Lock()
        # Calls started and not yet ended: their kind, request and how much
        # reply has streamed (characters), by run id.
        self._open: dict[UUID, dict[str, Any]] = {}

    # -- callbacks -------------------------------------------------------

    def on_chat_model_start(
        self, serialized: Any, messages: list[list[Any]], *, run_id: UUID, metadata: dict | None = None, **_: Any
    ) -> None:
        request = messages[0] if messages else []
        if (metadata or {}).get(KIND_KEY) == EXPLORE:
            kind = EXPLORE
        elif (metadata or {}).get("lc_source") == "summarization":
            kind = COMPACTION
        elif _is_retry(request):
            kind = RETRY
        else:
            kind = CHAT
        with self._lock:
            self._open[run_id] = {"kind": kind, "messages": messages, "chars": 0}

    def on_llm_new_token(self, token: Any, *, run_id: UUID, chunk: Any = None, **_: Any) -> None:
        text = token if isinstance(token, str) else getattr(getattr(chunk, "message", None), "text", "")
        with self._lock:
            if run_id in self._open and isinstance(text, str):
                self._open[run_id]["chars"] += len(text)

    def on_llm_end(self, response: Any, *, run_id: UUID, **_: Any) -> None:
        with self._lock:
            started = self._open.pop(run_id, None)
        usage, model = usage_of(response)
        # A finished call that reports nothing (some local servers) is
        # counted as a call with no tokens, as the trace always did. OpenAI
        # and Azure always report.
        self._record(priced((started or {}).get("kind", CHAT), self.spec, usage or {}, model))

    def on_llm_error(self, error: BaseException, *, run_id: UUID, response: Any = None, **_: Any) -> None:
        with self._lock:
            started = self._open.pop(run_id, None)
        usage, model = usage_of(response)
        if usage is not None:
            self._record(priced((started or {}).get("kind", CHAT), self.spec, usage, model))
        elif started is not None:
            # Stopped or failed: the provider read the whole request either
            # way and bills it, and whatever streamed before the end.
            self._record(self._estimate(started), model)

    # -- results ---------------------------------------------------------

    def finish(self) -> None:
        """Counts calls that started and never reported an end (the run was
        torn down mid-call), as estimated."""
        with self._lock:
            left, self._open = list(self._open.values()), {}
        for started in left:
            self._record(self._estimate(started))

    def summary(self) -> dict[str, Any]:
        """The turn's totals and a breakdown by kind, as stored in usage_json.

        `cost_usd` is the sum over priced calls, None when none could be
        priced; `cost_known` is False when any call couldn't be.
        """
        with self._lock:
            calls = list(self.calls)
        return summarize(calls)

    # -- helpers ---------------------------------------------------------

    def _estimate(self, started: dict[str, Any] | None, model: str | None = None) -> dict[str, Any]:
        started = started or {"kind": CHAT, "messages": [], "chars": 0}
        try:
            prompt = sum(count_tokens_approximately(m) for m in started["messages"])
        except Exception:  # noqa: BLE001 -- an estimate must never break a reply
            prompt = 0
        return {"kind": started["kind"], "usage": {
            "input_tokens": prompt,
            "output_tokens": -(-started["chars"] // _CHARS_PER_TOKEN),
        }}

    def _record(self, call: Call | dict[str, Any], model: str | None = None) -> None:
        if isinstance(call, dict):
            call = priced(call["kind"], self.spec, call["usage"], model, estimated=True)
        with self._lock:
            self.calls.append(call)
        if self.on_call is not None:
            try:
                self.on_call(call)
            except Exception:  # noqa: BLE001 -- a listener's bug must not end the run
                logger.exception("usage listener failed")


def summarize(calls: list[Call]) -> dict[str, Any]:
    """Totals and a per-kind breakdown for some calls (see UsageMeter.summary)."""
    totals = {"input_tokens": 0, "output_tokens": 0, "cache_read": 0, "cache_creation": 0, "reasoning_tokens": 0}
    cost = 0.0
    unpriced = 0
    breakdown: dict[str, dict[str, Any]] = {}
    for call in calls:
        for key in totals:
            totals[key] += getattr(call, key)
        part = breakdown.setdefault(
            call.kind,
            {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "cost_known": True, "estimated": False},
        )
        part["calls"] += 1
        part["input_tokens"] += call.input_tokens
        part["output_tokens"] += call.output_tokens
        part["estimated"] = part["estimated"] or call.estimated
        if call.cost_usd is None:
            unpriced += 1
            part["cost_known"] = False
        else:
            cost += call.cost_usd
            part["cost_usd"] += call.cost_usd
    for part in breakdown.values():
        if not part["cost_known"] and part["cost_usd"] == 0.0:
            part["cost_usd"] = None
    return {
        **totals,
        "total_tokens": totals["input_tokens"] + totals["output_tokens"],
        "cost_usd": None if calls and unpriced == len(calls) else cost,
        "cost_known": unpriced == 0,
        "estimated": any(c.estimated for c in calls),
        "calls": len(calls),
        "breakdown": breakdown,
    }
