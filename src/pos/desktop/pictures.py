"""Keeps only the newest views of the screen in what the model is sent.

A picture is worth over a thousand tokens, a long list of controls as much,
and only the last ones are true. The chat itself keeps them all. They go
several at a time, so the start of the request stays the same in between
and needn't be read again.

A model with a small window gets fewer and smaller pictures. Places are
shares of the screen, so the size changes nothing else, and close-ups are
there for what is too small to read.
"""

from __future__ import annotations

import base64
import io
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

from pos.desktop import guard

KEEP, BATCH = 2, 4
SMALL_KEEP, SMALL_BATCH = 1, 2
SMALL_EDGE = 960  # pixels: just over half the tokens of the usual 1280
LONG_LIST = 1200  # characters; a shorter one isn't worth taking out
_GONE = {"type": "text", "text": "[An older picture of the screen was here.]"}
_GONE_LIST = "[An older list of this app was here. Take a new desktop_snapshot if you need it.]"


def _is_picture(block: Any) -> bool:
    return isinstance(block, dict) and block.get("type") in ("image", "image_url", "input_image")


@lru_cache(maxsize=8)
def _smaller(data: str) -> str:
    from PIL import Image

    picture = Image.open(io.BytesIO(base64.b64decode(data)))
    if max(picture.size) <= SMALL_EDGE:
        return data
    picture.thumbnail((SMALL_EDGE, SMALL_EDGE))
    out = io.BytesIO()
    picture.convert("RGB").save(out, "JPEG", quality=75)
    return base64.b64encode(out.getvalue()).decode()


def _shrunk(block: Any) -> Any:
    if not _is_picture(block) or not isinstance(block.get("base64"), str):
        return block
    try:
        return {**block, "base64": _smaller(block["base64"]), "mime_type": "image/jpeg"}
    except (OSError, ValueError):
        return block


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text") or "" for b in content if isinstance(b, dict)) if isinstance(content, list) else ""


def _outdated(places: list[int], keep: int, batch: int) -> set[int]:
    return set(places[: max(0, len(places) - keep) // batch * batch])


def without_old(messages: list[Any], small: bool = False) -> list[Any]:
    keep, batch = (SMALL_KEEP, SMALL_BATCH) if small else (KEEP, BATCH)
    ours = [(i, m) for i, m in enumerate(messages) if isinstance(m, ToolMessage) and (m.name or "").startswith(guard.PREFIX)]
    shown = [i for i, m in ours if isinstance(m.content, list) and any(map(_is_picture, m.content))]
    lists = [i for i, m in ours if (m.name or "").endswith("_snapshot") and len(_text(m.content)) > LONG_LIST]
    old, old_lists = _outdated(shown, keep, batch), _outdated(lists, keep, batch)
    if not old and not old_lists and not (small and shown):
        return messages
    out = list(messages)
    for i in old:
        out[i] = messages[i].model_copy(update={"content": [_GONE if _is_picture(b) else b for b in messages[i].content]})
    for i in old_lists:
        out[i] = messages[i].model_copy(update={"content": _GONE_LIST})
    if small:
        for i in set(shown) - old:
            out[i] = messages[i].model_copy(update={"content": [_shrunk(b) for b in messages[i].content]})
    return out


class OldPicturesMiddleware(AgentMiddleware):
    def __init__(self, small: bool = False) -> None:
        super().__init__()
        self._small = small

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return handler(request.override(messages=without_old(request.messages, self._small)))

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return await handler(request.override(messages=without_old(request.messages, self._small)))
