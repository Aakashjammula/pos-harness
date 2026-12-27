"""Keeps only the newest pictures of the screen in what the model is sent.

Each is worth over a thousand tokens and only the last ones are true. The
chat itself keeps them all. They go several at a time, so the start of the
request stays the same in between and a local model needn't re-read it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

from pos.desktop import guard

KEEP, BATCH = 2, 4
_GONE = {"type": "text", "text": "[An older picture of the screen was here.]"}


def _is_picture(block: Any) -> bool:
    return isinstance(block, dict) and block.get("type") in ("image", "image_url", "input_image")


def without_old(messages: list[Any]) -> list[Any]:
    shown = [i for i, m in enumerate(messages) if isinstance(m, ToolMessage) and (m.name or "").startswith(guard.PREFIX)
             and isinstance(m.content, list) and any(map(_is_picture, m.content))]
    old = set(shown[: max(0, len(shown) - KEEP) // BATCH * BATCH])
    return [m.model_copy(update={"content": [_GONE if _is_picture(b) else b for b in m.content]}) if i in old else m
            for i, m in enumerate(messages)] if old else messages


class OldPicturesMiddleware(AgentMiddleware):
    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return handler(request.override(messages=without_old(request.messages)))

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return await handler(request.override(messages=without_old(request.messages)))
