"""Runs one reply's desktop steps in the order the model wrote them.

A model may ask for several presses in one reply, and those calls run at the
same time: "1" then "2" could arrive as 21. Here each waits for the one
before it, and once a step fails the rest of that reply is dropped, since
they were planned for a screen that isn't there.

Also tracks stuck loops (Freefall Recover-style): two consecutive identical
no-progress actions mark that action dead so a third attempt is blocked
immediately, and 4-step A-B-A-B oscillation cycles attach a warning.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from collections.abc import Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage

from pos.desktop import guard

WAIT = 150.0  # seconds; longer than one connector call may take (mcp.CALL_TIMEOUT)
_MUTATING_SUFFIXES = ("_click", "_type", "_do", "_open")
_DESKTOP_DO = f"{guard.PREFIX}desktop_do"
_NO_PROGRESS_MARKERS = ("Nothing on the screen changed.", "No visible change.", "Error:")
_DEAD_MSG = (
    "Error: blocked repeated action that had no effect twice. "
    "Try a different control, scroll, or use desktop_screen."
)
_OSCILLATION_WARN = (
    "Warning: oscillating between the same two actions (A-B-A-B). "
    "Stop repeating this cycle and try a different approach or use desktop_screen."
)

ActionSig = tuple[str, tuple[str, ...]]


class DesktopOrderMiddleware(AgentMiddleware):
    """Must be outermost: a call that another middleware refuses still counts as done."""

    def __init__(
        self,
        stop: threading.Event | None = None,
        stream_exec: Any = None,
    ) -> None:
        super().__init__()
        self._stop = stop  # the chat's Stop button
        self._stream_exec = stream_exec
        self._lock = threading.Lock()
        self._done: dict[str, threading.Event] = {}
        self._failed: set[str] = set()
        self._history: deque[tuple[ActionSig, bool]] = deque(maxlen=12)
        self._dead: set[ActionSig] = set()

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

    def _check_dead(self, request: Any, sig: ActionSig | None) -> ToolMessage | None:
        if sig is None:
            return None
        with self._lock:
            if sig not in self._dead:
                return None
        call = request.tool_call
        return ToolMessage(content=_DEAD_MSG, tool_call_id=call["id"], name=call["name"], status="error")

    def _record(self, sig: ActionSig | None, result: Any) -> Any:
        if sig is None or result is None:
            return result
        text = _result_text(result)
        if text.startswith("Stopped by the user"):
            return result
        no_prog = _no_progress(result, text)
        oscillating = False
        with self._lock:
            if not no_prog:
                self._dead.clear()
            self._history.append((sig, no_prog))
            if no_prog and len(self._history) >= 2 and self._history[-2] == (sig, True):
                self._dead.add(sig)
            if len(self._history) >= 4:
                s0, s1, s2, s3 = (entry[0] for entry in list(self._history)[-4:])
                if s0 == s2 and s1 == s3 and s0 != s1:
                    oscillating = True
        if oscillating:
            return _append_warning(result, _OSCILLATION_WARN)
        return result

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

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        if not request.tool_call["name"].startswith(guard.PREFIX):
            return handler(request)
        sig = _action_sig(request.tool_call)
        result = None
        try:
            result = self._wait(request)
            if result is not None:
                return result
            result = self._check_dead(request, sig)
            if result is not None:
                return result
            request, result = self._consume_stream(request)
            if result is None:
                result = handler(request)
            result = self._record(sig, result)
            return result
        finally:
            self._finish(request.tool_call["id"], result)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        if not request.tool_call["name"].startswith(guard.PREFIX):
            return await handler(request)
        sig = _action_sig(request.tool_call)
        result = None
        try:
            result = await asyncio.to_thread(self._wait, request)
            if result is not None:
                return result
            result = self._check_dead(request, sig)
            if result is not None:
                return result
            request, result = await asyncio.to_thread(self._consume_stream, request)
            if result is None:
                result = await handler(request)
            result = self._record(sig, result)
            return result
        finally:
            self._finish(request.tool_call["id"], result)


def _action_sig(call: dict[str, Any]) -> ActionSig | None:
    name = str(call.get("name") or "")
    if not name.endswith(_MUTATING_SUFFIXES):
        return None
    args = call.get("args") or {}
    if name.endswith("_do"):
        steps = str(args.get("steps") or "").strip()
        if not steps or steps.lower() == "help" or steps == "__settle_only__":
            return None
        return (name, (str(args.get("app") or "").strip(), steps))
    if name.endswith("_click"):
        return (name, (str(args.get("app") or "").strip(), str(args.get("element") or "").strip(), str(args.get("ref") or "").strip()))
    if name.endswith("_type"):
        return (
            name,
            (
                str(args.get("app") or "").strip(),
                str(args.get("element") or "").strip(),
                str(args.get("ref") or "").strip(),
                str(args.get("text") or ""),
            ),
        )
    if name.endswith("_open"):
        return (name, (str(args.get("app") or "").strip(), str(args.get("url") or "").strip()))
    return None


def _went_wrong(result: Any) -> bool:
    if not isinstance(result, ToolMessage):
        return False
    return result.status == "error" or str(result.text).startswith(("Error:", "Stopped by the user"))


def _result_text(result: Any) -> str:
    content = getattr(result, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(b.get("text") or "") if isinstance(b, dict) and b.get("type") == "text"
            else (b if isinstance(b, str) else "")
            for b in content
        ]
        return "\n".join(filter(None, parts))
    return str(content or "")


def _no_progress(result: Any, text: str) -> bool:
    if _went_wrong(result):
        return True
    return any(marker in text for marker in _NO_PROGRESS_MARKERS)


def _append_warning(result: Any, warning: str) -> Any:
    if not isinstance(result, ToolMessage):
        return result
    content = result.content
    if isinstance(content, str):
        new_content: Any = f"{content}\n{warning}" if content else warning
    elif isinstance(content, list):
        new_content = [*content, {"type": "text", "text": warning}]
    else:
        new_content = f"{content}\n{warning}"
    return ToolMessage(
        content=new_content,
        tool_call_id=result.tool_call_id,
        name=result.name,
        status=result.status,
    )
