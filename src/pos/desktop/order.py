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
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from pos.desktop import guard

WAIT = 150.0  # seconds; longer than one connector call may take (mcp.CALL_TIMEOUT)
_MUTATING_SUFFIXES = ("_click", "_type", "_do", "_open")
_DESKTOP_DO = f"{guard.PREFIX}desktop_do"


class DesktopOrderMiddleware(AgentMiddleware):
    """Must be outermost: a call that another middleware refuses still counts as done."""

    def __init__(
        self,
        stop: threading.Event | None = None,
        stream_exec: Any = None,
        decider: Any = None,
    ) -> None:
        super().__init__()
        self._stop = stop  # the chat's Stop button
        self._stream_exec = stream_exec
        self._decider = decider
        self._pending_check: Any = None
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

    @staticmethod
    def _is_last_desktop_call(request: Any) -> bool:
        messages = (request.state or {}).get("messages", [])
        reply = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if not reply or not reply.tool_calls:
            return True
        desktop_ids = [c["id"] for c in reply.tool_calls if c["name"].startswith(guard.PREFIX)]
        return not desktop_ids or desktop_ids[-1] == request.tool_call["id"]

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

    def _consume_stream(self, request: Any) -> tuple[Any, ToolMessage | None]:
        """Reconciles desktop_do steps that already executed mid-stream."""
        if self._stream_exec is None or request.tool_call["name"] != _DESKTOP_DO:
            return request, None
        call = request.tool_call
        args = call.get("args") or {}
        remaining, err, done_count = self._stream_exec.consume(
            call["id"], str(args.get("app") or ""), str(args.get("steps") or "")
        )
        if err:
            return request, ToolMessage(content=err, tool_call_id=call["id"], name=call["name"], status="error")
        if done_count > 0:
            new_steps = remaining if remaining.strip() else "__settle_only__"
            new_args = {**args, "steps": new_steps}
            if hasattr(request, "override"):
                request = request.override(tool_call={**call, "args": new_args})
            else:
                call["args"] = new_args
        return request, None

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

    def _maybe_start_decider(self, request: Any, result: Any) -> None:
        if self._decider is None or result is None or _went_wrong(result):
            return
        if self._stop is not None and self._stop.is_set():
            return
        if not request.tool_call["name"].endswith(_MUTATING_SUFFIXES):
            return
        if not self._is_last_desktop_call(request):
            return
        messages = (request.state or {}).get("messages", [])
        goal = _latest_goal(messages)
        action = _action_summary(request)
        result_text, image_block = _extract_result(result)
        with self._lock:
            self._pending_check = self._decider.start_check(goal, action, result_text, image_block)

    def _pop_pending(self) -> Any:
        with self._lock:
            pending = self._pending_check
            self._pending_check = None
            return pending

    def _resolve_verdict(self, pending: Any) -> Any:
        timeout = getattr(self._decider, "timeout", 4.0)
        try:
            return pending.result(timeout=timeout)
        except Exception:  # noqa: BLE001 -- timeout or failure falls back to main planner
            return None

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        if not request.tool_call["name"].startswith(guard.PREFIX):
            return handler(request)
        result = None
        try:
            result = self._wait(request)
            if result is None:
                request, result = self._consume_stream(request)
            if result is None:
                result = handler(request)
            self._maybe_start_decider(request, result)
            return result
        finally:
            self._finish(request.tool_call["id"], result)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        if not request.tool_call["name"].startswith(guard.PREFIX):
            return await handler(request)
        result = None
        try:
            result = await asyncio.to_thread(self._wait, request)
            if result is None:
                request, result = await asyncio.to_thread(self._consume_stream, request)
            if result is None:
                result = await handler(request)
            self._maybe_start_decider(request, result)
            return result
        finally:
            self._finish(request.tool_call["id"], result)

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        pending = self._pop_pending()
        if pending is not None and not (self._stop is not None and self._stop.is_set()):
            verdict = self._resolve_verdict(pending)
            if verdict is not None and getattr(verdict, "done", False) is True and getattr(verdict, "reply", ""):
                return AIMessage(content=verdict.reply)
        return handler(request)

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        pending = self._pop_pending()
        if pending is not None and not (self._stop is not None and self._stop.is_set()):
            verdict = await asyncio.to_thread(self._resolve_verdict, pending)
            if verdict is not None and getattr(verdict, "done", False) is True and getattr(verdict, "reply", ""):
                return AIMessage(content=verdict.reply)
        return await handler(request)


def _went_wrong(result: Any) -> bool:
    if not isinstance(result, ToolMessage):
        return False
    return result.status == "error" or str(result.text).startswith(("Error:", "Stopped by the user"))


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(b.get("text") or "") if isinstance(b, dict) and b.get("type") == "text"
            else (b if isinstance(b, str) else "")
            for b in content
        ]
        return "\n".join(filter(None, parts))
    return ""


def _latest_goal(messages: list[Any]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            text = _content_text(msg.content).strip()
            if text:
                return text
    return ""


def _action_summary(request: Any) -> str:
    call = request.tool_call
    name = call.get("name", "")
    args = call.get("args") or {}
    parts = [f"{k}={v!r}" for k, v in args.items()]
    return f"{name}({', '.join(parts)})"


def _extract_result(result: Any) -> tuple[str, dict[str, Any] | None]:
    content = getattr(result, "content", "")
    if isinstance(content, str):
        return content, None
    if isinstance(content, list):
        texts: list[str] = []
        image_block: dict[str, Any] | None = None
        for block in content:
            if isinstance(block, dict) and block.get("type") in ("image", "image_url", "input_image"):
                image_block = block
            elif isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                texts.append(block)
        return "\n".join(filter(None, texts)), image_block
    return str(content or ""), None
