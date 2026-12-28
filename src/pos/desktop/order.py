"""Runs one reply's desktop steps in the order the model wrote them.

A model may ask for several presses in one reply, and those calls run at the
same time: "1" then "2" could arrive as 21. Here each waits for the one
before it, and once a step fails the rest of that reply is dropped, since
they were planned for a screen that isn't there.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage

from pos.desktop import guard

WAIT = 150.0  # seconds; longer than one connector call may take (mcp.CALL_TIMEOUT)


class DesktopOrderMiddleware(AgentMiddleware):
    """Must be outermost: a call that another middleware refuses still counts as done."""

    def __init__(self, stop: threading.Event | None = None) -> None:
        super().__init__()
        self._stop = stop  # the chat's Stop button
        self._lock = threading.Lock()
        self._done: dict[str, threading.Event] = {}
        self._failed: set[str] = set()

    def _event(self, call_id: str) -> threading.Event:
        with self._lock:
            return self._done.setdefault(call_id, threading.Event())

    @staticmethod
    def _before(request: Any) -> list[str]:
        """The desktop calls ahead of this one in the same reply that will run."""
        messages = (request.state or {}).get("messages", [])
        # Rejected calls already have an answer, and never run.
        answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
        reply = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        ids = [c["id"] for c in (reply.tool_calls if reply else []) if c["name"].startswith(guard.PREFIX)]
        mine = request.tool_call["id"]
        return [i for i in ids[: ids.index(mine)] if i not in answered] if mine in ids else []

    def _wait(self, request: Any) -> ToolMessage | None:
        """Waits for its turn; the answer to give instead when it shouldn't run."""
        before = self._before(request)
        for call_id in before:
            if not self._event(call_id).wait(WAIT) or call_id in self._failed:
                call = request.tool_call
                return ToolMessage(
                    content="Error: not done, because the step before it failed. Take a desktop_snapshot first.",
                    tool_call_id=call["id"], name=call["name"], status="error",
                )
        # Pressed between two steps, no connector call was there to notice it.
        if self._stop is not None and self._stop.is_set():
            call = request.tool_call
            return ToolMessage("Stopped by the user.", tool_call_id=call["id"], name=call["name"], status="error")
        if request.tool_call["name"].endswith("_screen") and not (request.tool_call.get("args") or {}).get("area") and before and self._moved(request, before[-1]):
            call = request.tool_call
            return ToolMessage("The picture desktop_do just returned is the newest one.", tool_call_id=call["id"], name=call["name"])
        return None

    @staticmethod
    def _moved(request: Any, call_id: str) -> bool:
        """Whether that call was a desktop_do that answers with the screen (its help doesn't)."""
        reply = next(m for m in reversed(request.state["messages"]) if isinstance(m, AIMessage))
        call = next(c for c in reply.tool_calls if c["id"] == call_id)
        return call["name"].endswith("_do") and str((call.get("args") or {}).get("steps") or "").strip().lower() != "help"

    def _finish(self, call_id: str, result: Any) -> None:
        if result is None or _went_wrong(result):
            self._failed.add(call_id)
        self._event(call_id).set()

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        if not request.tool_call["name"].startswith(guard.PREFIX):
            return handler(request)
        result = None
        try:
            result = self._wait(request) or handler(request)
            return result
        finally:
            self._finish(request.tool_call["id"], result)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        if not request.tool_call["name"].startswith(guard.PREFIX):
            return await handler(request)
        result = None
        try:
            result = await asyncio.to_thread(self._wait, request) or await handler(request)
            return result
        finally:
            self._finish(request.tool_call["id"], result)


def _went_wrong(result: Any) -> bool:
    if not isinstance(result, ToolMessage):
        return False
    return result.status == "error" or str(result.text).startswith(("Error:", "Stopped by the user"))
