"""Mid-stream execution for safe completed lines of `mcp__desktop__desktop_do`.

While the model is still streaming the JSON arguments of a `desktop_do` tool
call, completed safe lines of `steps` are dispatched immediately in order on a
single background worker thread via `desktop_step`, instead of waiting for the
entire tool call to finish. Risky lines, `watch`, `aim`, `help`, `if ...`,
terminals, secrets, and messenger `Enter` halt mid-stream execution so the
normal tool call and approval gate handle the rest.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from pos.desktop import guard
from pos.desktop.wording import tidy

DO_TOOL = f"{guard.PREFIX}desktop_do"
_HALT_VERBS = frozenset({"watch", "aim", "help", "if"})
_CONSUME_TIMEOUT = 30.0

_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
}


def _parse_json_string(raw: str, start: int) -> tuple[str, bool, int]:
    """Parses a JSON string starting at `raw[start] == '"'`, even if still open.

    Returns `(decoded_text, is_closed, next_index)`. Stops cleanly before an
    incomplete trailing escape sequence so partial chunks are never corrupted.
    """
    n = len(raw)
    i = start + 1
    out: list[str] = []
    while i < n:
        ch = raw[i]
        if ch == '"':
            return "".join(out), True, i + 1
        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = raw[i + 1]
            if nxt in _ESCAPES:
                out.append(_ESCAPES[nxt])
                i += 2
            elif nxt == "u":
                if i + 6 > n:
                    break
                hex_part = raw[i + 2 : i + 6]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i += 6
                except ValueError:
                    out.append("\\u")
                    i += 2
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out), False, i


def _skip_ws(raw: str, i: int) -> int:
    n = len(raw)
    while i < n and raw[i] in " \t\r\n":
        i += 1
    return i


def _skip_value(raw: str, start: int) -> tuple[bool, int]:
    """Skips a non-string JSON value (number, bool, null, object, array).

    Returns `(complete, next_index)`.
    """
    n = len(raw)
    i = start
    if i >= n:
        return False, i
    ch = raw[i]
    if ch in "{[":
        depth = 0
        while i < n:
            c = raw[i]
            if c == '"':
                _, closed, i = _parse_json_string(raw, i)
                if not closed:
                    return False, i
                continue
            if c in "{[":
                depth += 1
            elif c in "}]":
                depth -= 1
                if depth == 0:
                    return True, i + 1
            i += 1
        return False, i
    while i < n and raw[i] not in ",} \t\r\n":
        i += 1
    return i < n, i


def extract_partial_do_args(raw_json: str) -> tuple[str | None, str | None, bool]:
    """Extracts `(app, steps, steps_closed)` from a partial JSON object string.

    - `app` is returned only once its JSON string is closed with `"`.
    - `steps` is returned even while its JSON string is still open/streaming.
    - `steps_closed` is True once the closing `"` of `steps` has arrived.
    """
    n = len(raw_json)
    i = _skip_ws(raw_json, 0)
    if i >= n or raw_json[i] != "{":
        return None, None, False
    i += 1

    app: str | None = None
    steps: str | None = None
    steps_closed = False

    while i < n:
        i = _skip_ws(raw_json, i)
        if i >= n or raw_json[i] == "}":
            break
        if raw_json[i] == ",":
            i += 1
            continue
        if raw_json[i] != '"':
            break
        key, key_closed, i = _parse_json_string(raw_json, i)
        if not key_closed:
            break
        i = _skip_ws(raw_json, i)
        if i >= n or raw_json[i] != ":":
            break
        i = _skip_ws(raw_json, i + 1)
        if i >= n:
            break
        if raw_json[i] == '"':
            val, val_closed, i = _parse_json_string(raw_json, i)
            if key == "app" and val_closed:
                app = val
            elif key == "steps":
                steps = val
                steps_closed = val_closed
            if not val_closed:
                break
        else:
            complete, i = _skip_value(raw_json, i)
            if not complete:
                break
    return app, steps, steps_closed


def _is_safe_line(app: str, line: str) -> bool:
    """Whether a single completed step line is safe to execute mid-stream."""
    if not app or not app.strip() or guard.is_blocked(app):
        return False
    raw_verb = line.strip().partition(" ")[0].lower()
    if raw_verb in _HALT_VERBS:
        return False
    cleaned = tidy(line)
    if not cleaned:
        return False
    verb = cleaned.partition(" ")[0].lower()
    if verb in _HALT_VERBS:
        return False
    args = {"app": app, "steps": line}
    if guard.needs_yes(DO_TOOL, args) or guard.is_risky(DO_TOOL, args):
        return False
    return True


@dataclass
class _CallState:
    fed: int = 0
    enqueued: int = 0
    finished: int = 0
    done: int = 0
    halted: bool = False
    error: str | None = None


class StreamExecutor:
    """Executes safe completed lines of streaming `desktop_do` calls in order."""

    def __init__(self, dispatch: Callable[[str, str], str], stop: threading.Event | None = None) -> None:
        self._dispatch = dispatch
        self._stop = stop
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._calls: dict[str, _CallState] = {}
        self._queue: queue.Queue[tuple[str, str, str] | None] = queue.Queue()
        self._closed = False
        self._worker = threading.Thread(target=self._run, name="desktop-stream-exec", daemon=True)
        self._worker.start()

    def feed(self, call_id: str, tool: str, raw_json: str) -> None:
        """Processes a partial JSON argument delta for a streaming tool call."""
        if not call_id or tool != DO_TOOL or not raw_json:
            return
        if self._stop is not None and self._stop.is_set():
            return

        app, steps, steps_closed = extract_partial_do_args(raw_json)
        if not app or steps is None:
            return

        parts = steps.split("\n")
        completed = parts if steps_closed else parts[:-1]
        non_empty = [ln for ln in completed if ln.strip()]
        if not non_empty:
            return

        with self._lock:
            if self._closed or (self._stop is not None and self._stop.is_set()):
                return
            state = self._calls.setdefault(call_id, _CallState())
            if state.halted:
                return
            for line in non_empty[state.fed :]:
                if not _is_safe_line(app, line):
                    state.halted = True
                    break
                state.fed += 1
                state.enqueued += 1
                self._queue.put((call_id, app, line))

    def consume(self, call_id: str, app: str, full_steps: str) -> tuple[str | None, str | None, int]:
        """Waits for early-executed steps of `call_id` and returns what remains.

        Returns `(remaining_steps, early_error, early_done_count)`.
        """
        with self._cond:
            state = self._calls.get(call_id)
            if state is None or state.enqueued == 0:
                if state is not None:
                    state.halted = True
                return full_steps, None, 0
            state.halted = True
            deadline = time.monotonic() + _CONSUME_TIMEOUT
            while state.finished < state.enqueued:
                remaining_time = deadline - time.monotonic()
                if remaining_time <= 0:
                    break
                self._cond.wait(timeout=remaining_time)
            self._calls.pop(call_id, None)
            finished, enqueued, done, error = state.finished, state.enqueued, state.done, state.error

        if finished < enqueued:
            return None, "Error: Timed out waiting for streamed desktop step.", done
        if error is not None:
            return None, error, done
        if done == 0:
            return full_steps, None, 0

        raw_lines = full_steps.splitlines() if "\n" in full_steps else full_steps.replace("\\n", "\n").splitlines()
        non_empty = [ln for ln in raw_lines if ln.strip()]
        remaining = "\n".join(non_empty[done:])
        return remaining, None, done

    def close(self) -> None:
        """Shuts down the background worker thread cleanly."""
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._cond.notify_all()
        self._queue.put(None)
        if self._worker.is_alive() and threading.current_thread() is not self._worker:
            self._worker.join(timeout=5.0)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            call_id, app, line = item
            with self._lock:
                state = self._calls.get(call_id)
                if state is None or state.error is not None or self._closed:
                    if state is not None:
                        state.finished += 1
                        self._cond.notify_all()
                    continue
                if self._stop is not None and self._stop.is_set():
                    state.error = "Stopped."
                    state.halted = True
                    state.finished += 1
                    self._cond.notify_all()
                    continue

            try:
                result = self._dispatch(app, line)
            except Exception as e:  # noqa: BLE001 -- reported back to consume()
                result = f"Error: {e}"

            text = str(result) if result is not None else ""
            with self._lock:
                state = self._calls.get(call_id)
                if state is not None:
                    if text.startswith(("Error:", "Stopped")):
                        state.error = text
                        state.halted = True
                    else:
                        state.done += 1
                    state.finished += 1
                    self._cond.notify_all()
