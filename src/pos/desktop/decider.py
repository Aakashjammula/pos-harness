"""Parallel tiny decider for desktop steps (Freefall SplitDecider-style).

After a mutating desktop tool completes, an optional small fast model checks
in a single zero-history call whether the user's goal is already unmistakably
finished. When it is, DesktopOrderMiddleware short-circuits the next big-model
verification round and returns the 1-sentence confirmation directly. Any error,
timeout, or ambiguity safely falls back to the main planner.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from pos import config

logger = logging.getLogger(__name__)

_SYSTEM = (
    "You verify whether a desktop task is already finished based ONLY on the latest tool result and screenshot. "
    "Be conservative: reply done=true ONLY when the user's goal is unmistakably complete. "
    'Return JSON only: {"done": true/false, "reply": "one short sentence"}'
)

_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)

# Providers that accept `reasoning_effort="none"` (or translate it in config.build_model).
_REASONING_EFFORT_PROVIDERS = frozenset({
    "openai",
    "azure_openai",
    "lmstudio",
    "llamacpp",
    "anthropic",
    "google_genai",
    "claude_plan",
    "chatgpt_plan",
})

_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="desktop-decider")


@dataclass(frozen=True)
class DeciderResult:
    done: bool
    reply: str


def _parse_verdict(raw: Any) -> DeciderResult:
    """Strictly parses a model reply into a DeciderResult.

    Requires JSON with `done` equal to boolean `True` and a non-empty string
    `reply`. Anything else safely returns `DeciderResult(False, "")`.
    """
    if isinstance(raw, DeciderResult):
        return raw if (raw.done is True and isinstance(raw.reply, str) and raw.reply.strip()) else DeciderResult(False, "")
    text = raw if isinstance(raw, str) else getattr(raw, "text", None)
    if not isinstance(text, str):
        content = getattr(raw, "content", None)
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
        else:
            return DeciderResult(False, "")
    cleaned = text.strip()
    match = _FENCE_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()
    try:
        data = json.loads(cleaned)
    except ValueError:
        return DeciderResult(False, "")
    if not isinstance(data, dict):
        return DeciderResult(False, "")
    done = data.get("done")
    reply = data.get("reply")
    if done is True and isinstance(reply, str) and reply.strip():
        return DeciderResult(True, reply.strip())
    return DeciderResult(False, "")


class FastDecider:
    """Zero-history fast verifier that checks whether a desktop goal is done."""

    def __init__(
        self,
        model_spec: str,
        invoke: Callable[[list[Any]], Any] | None = None,
        timeout: float = 4.0,
    ) -> None:
        self.model_spec = (model_spec or "").strip()
        self.timeout = timeout
        self._invoke = invoke
        self._model: Any = None
        self._lock = threading.Lock()

    def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                provider, _ = config.split_model(self.model_spec)
                kwargs: dict[str, Any] = {"max_tokens": 120}
                if provider in _REASONING_EFFORT_PROVIDERS:
                    kwargs["reasoning_effort"] = "none"
                self._model = config.build_model(self.model_spec, **kwargs)
        return self._model

    @staticmethod
    def _messages(
        goal: str,
        action: str,
        result_text: str,
        image_block: dict[str, Any] | None,
    ) -> list[Any]:
        prompt_text = (
            f"User goal:\n{goal[:600]}\n\n"
            f"Action taken:\n{action[:400]}\n\n"
            f"Latest tool result:\n{result_text[:1200]}"
        )
        content: Any = [{"type": "text", "text": prompt_text}, image_block] if image_block is not None else prompt_text
        return [SystemMessage(content=_SYSTEM), HumanMessage(content=content)]

    def check(
        self,
        goal: str,
        action: str,
        result_text: str,
        image_block: dict[str, Any] | None = None,
    ) -> DeciderResult:
        """Runs one zero-history check; any failure safely returns done=False."""
        try:
            messages = self._messages(goal, action, result_text, image_block)
            raw = self._invoke(messages) if self._invoke is not None else self._get_model().invoke(messages)
            return _parse_verdict(raw)
        except Exception:  # noqa: BLE001 -- any failure falls back to the main planner
            logger.debug("fast decider failed for %s", self.model_spec, exc_info=True)
            return DeciderResult(False, "")

    def start_check(
        self,
        goal: str,
        action: str,
        result_text: str,
        image_block: dict[str, Any] | None = None,
    ) -> concurrent.futures.Future[DeciderResult]:
        """Runs `check` on a background thread so it overlaps LangGraph bookkeeping."""
        return _EXECUTOR.submit(self.check, goal, action, result_text, image_block)
