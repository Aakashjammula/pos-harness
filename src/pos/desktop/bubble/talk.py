"""The bubble's conversation with pos.

One chat at a time. `Talk` sends messages to POST /chat/stream, turns the
events that come back into a small state for the window to draw, and carries
the window's clicks (send, stop, approve, new chat) to pos.
"""

from __future__ import annotations

import http.client
import json
import logging
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from pos.desktop.bubble import labels

logger = logging.getLogger(__name__)

COOKIE = "pos_token"  # http_headers.COOKIE; importing it would load FastAPI
_LOST = "Lost the connection to pos."


class PosError(Exception):
    """pos refused a request, or can't be reached."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def events(lines: Iterator[bytes]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Server-sent events as (name, data). A malformed one is skipped."""
    name, data = "", []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line:
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            continue
        if name and data:
            try:
                parsed = json.loads("\n".join(data))
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                yield name, parsed
        name, data = "", []


class Pos:
    """pos's API, signed in the way the web page is: the token cookie, and an
    Origin that matches the address."""

    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self._host = urlsplit(self.url).netloc
        self.headers = {"Cookie": f"{COOKIE}={token}", "Origin": self.url, "Content-Type": "application/json"}

    def _send(self, method: str, path: str, body: dict | None, timeout: float | None) -> tuple[Any, Any]:
        conn = http.client.HTTPConnection(self._host, timeout=10)
        try:
            conn.connect()
            conn.sock.settimeout(timeout)
            conn.request(method, path, None if body is None else json.dumps(body).encode(), self.headers)
            res = conn.getresponse()
            if res.status == 200:
                return conn, res
            raw = res.read(4096)
        except OSError as e:
            conn.close()
            raise PosError("pos isn't answering. Is it still running?") from e
        conn.close()
        try:
            detail = json.loads(raw).get("detail")
        except (ValueError, AttributeError):
            detail = None
        raise PosError(detail if isinstance(detail, str) else f"pos refused the request (HTTP {res.status}).", res.status)

    def call(self, method: str, path: str, body: dict | None = None) -> Any:
        conn, res = self._send(method, path, body, 15)
        try:
            return json.loads(res.read())
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise PosError(_LOST) from e
        finally:
            conn.close()

    def stream(self, body: dict) -> Iterator[tuple[str, dict[str, Any]]]:
        # No read timeout: a local model can think for minutes between events.
        conn, res = self._send("POST", "/chat/stream", body, None)
        try:
            yield from events(iter(res.readline, b""))
        except (OSError, http.client.HTTPException) as e:
            raise PosError(_LOST) from e
        finally:
            conn.close()


class Talk:
    """What the bubble shows, and what its buttons do."""

    def __init__(self, pos: Pos, store: Path | None = None, model: str | None = None,
                 permission_mode: str = "auto", notice: str = "") -> None:
        self.pos = pos
        self.model = model
        self.permission_mode = permission_mode
        self._store = store
        self._saved = self._load()
        self._changed = threading.Condition()
        self._thread: str | None = self._saved.get("thread_id")
        self._run = 0  # which reply is being read; events of an older one are dropped
        self._asked_stop = False
        self._approvals = 0
        self._raw = ""  # the reply so far, Markdown and all
        self.closed = False
        self._state: dict[str, Any] = {
            "v": 1,
            "busy": False,
            "stopping": False,
            "line": "",
            "asked": "",
            "reply": "",
            "error": "",
            "notice": notice,
            "approval": None,
            "voice": "off",
            "heard": "",
            "mic": False,
            "open": 0,  # goes up each time pos asks the bubble to open
            "right": self._saved.get("right", 24),
            "bottom": self._saved.get("bottom", 72),
        }

    # -- the state ---------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        try:
            saved = json.loads(self._store.read_text(encoding="utf-8")) if self._store else {}
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            return {}
        kinds = {"thread_id": str, "right": int, "bottom": int}
        return {k: saved[k] for k, kind in kinds.items() if type(saved.get(k)) is kind}

    def _save(self, **changes: Any) -> None:
        self._saved.update(changes)
        if self._store:
            try:
                self._store.write_text(json.dumps(self._saved), encoding="utf-8")
            except OSError as e:
                logger.warning("Could not save the bubble's place: %s", e)

    def update(self, **changes: Any) -> None:
        with self._changed:
            self._state.update(changes)
            self._state["v"] += 1
            self._changed.notify_all()

    def state(self, after: int = 0, wait: float = 0) -> dict[str, Any]:
        """The state, once it is newer than `after` or `wait` seconds passed."""
        with self._changed:
            self._changed.wait_for(lambda: self._state["v"] > after or self.closed, wait)
            return {**self._state, "closed": self.closed}

    def close(self) -> None:
        with self._changed:
            self.closed = True
            self._changed.notify_all()

    # -- the buttons ---------------------------------------------------------------

    def send(self, text: str) -> bool:
        """Sends a message; False when one can't be sent now."""
        text = text.strip()
        with self._changed:
            if not text or self._state["busy"] or self._state["approval"]:
                return False
            run = self._begin(asked=labels.one_line(text, 200))
        self._start(run, {"message": text})
        return True

    def answer(self, approval_id: int, decision: str) -> bool:
        """Approve (once, or "always": for the rest of this chat) or Reject,
        for exactly the request the user was shown."""
        with self._changed:
            waiting = self._state["approval"]
            if decision not in ("approve", "always", "reject") or self._state["busy"] or not waiting or waiting["id"] != approval_id:
                return False
            if decision == "always" and not waiting["always"]:
                return False
            run = self._begin()
        self._start(run, {"resume": {"decision": "approve", "always": True} if decision == "always" else {"decision": decision}})
        return True

    def stop(self) -> None:
        with self._changed:
            if not self._state["busy"]:
                return
            self._asked_stop = True
            thread = self._thread
        self.update(stopping=True, line="Stopping…")
        if thread:  # else sent once pos names the chat
            threading.Thread(target=self._ask_stop, args=(thread,), daemon=True).start()

    def new_chat(self) -> None:
        self.stop()
        with self._changed:
            self._run += 1  # whatever the old chat still says is not shown
            self._thread = None
        self._save(thread_id=None)
        self.update(busy=False, stopping=False, line="", asked="", reply="", error="", notice="", approval=None)

    def move(self, right: int, bottom: int) -> None:
        self._save(right=right, bottom=bottom)
        with self._changed:  # the window is already there: nothing to redraw
            self._state.update(right=right, bottom=bottom)

    def restore(self) -> None:
        """Picks the last chat up again: its last reply, and a request that
        is still waiting for an answer."""
        thread = self._thread
        if not thread:
            return
        try:
            saved = self.pos.call("GET", f"/sessions/{quote(thread, safe='')}")
        except PosError as e:
            if e.status == 404:  # deleted since
                self._thread = None
                self._save(thread_id=None)
            return
        with self._changed:
            if self._state["busy"] or self._thread != thread:
                return
        replies = [t["text"] for t in saved.get("turns") or [] if t.get("role") != "user" and t.get("text")]
        self.update(reply=labels.plain(replies[-1]) if replies else "", approval=self._approval(saved.get("pending_approval")))

    # -- one reply -------------------------------------------------------------------

    def _begin(self, **changes: Any) -> int:
        self._run += 1
        self._asked_stop = False
        self._raw = ""
        self.update(busy=True, stopping=False, line="Thinking…", reply="", error="", notice="", approval=None, **changes)
        return self._run

    def _start(self, run: int, body: dict) -> None:
        body = {
            **body,
            "permission_mode": self.permission_mode,
            "chat_mode": True,
            "desktop_mode": True,
            **({"thread_id": self._thread} if self._thread else {}),
            **({"model": self.model} if self.model else {}),
        }
        threading.Thread(target=self._read, args=(run, body), daemon=True).start()

    def _read(self, run: int, body: dict) -> None:
        ended = False
        try:
            for name, data in self.pos.stream(body):
                if name == "session":
                    self._named(run, str(data.get("id") or ""))
                if run != self._run:
                    continue  # read to the end all the same: pos is saving the reply
                ended = self._on_event(name, data) or ended
            if not ended and run == self._run:
                self.update(error=_LOST)
        except PosError as e:
            if run == self._run:
                self.update(error=str(e))
        except Exception:
            logger.exception("The bubble could not read a reply")
            if run == self._run:
                self.update(error="Something went wrong. The reply is in pos.")
        finally:
            if run == self._run:
                self.update(busy=False, stopping=False, line="")

    def _named(self, run: int, thread: str) -> None:
        with self._changed:
            current = run == self._run
            stop = not current or self._asked_stop
            if current:
                self._thread = thread
        if current:
            self._save(thread_id=thread)
        if stop:
            self._ask_stop(thread)

    def _ask_stop(self, thread: str) -> None:
        # pos answers {"stopped": false} until the reply has really started.
        run = self._run
        for _ in range(20):
            try:
                if self.pos.call("POST", "/chat/stop", {"thread_id": thread}).get("stopped"):
                    return
            except PosError as e:
                self.update(error=str(e))
                return
            with self._changed:
                if self._changed.wait_for(lambda: self.closed or (self._thread == thread and (not self._state["busy"] or self._run != run)), 0.25):
                    return

    def _on_event(self, name: str, data: dict[str, Any]) -> bool:
        """Shows one event. True for those that end a reply."""
        if name == "token":
            self._raw += str(data.get("text") or "")
            self._line("Writing…", reply=labels.plain(self._raw))
        elif name in ("reasoning", "activity_result"):
            self._line("Thinking…")
        elif name == "activity_progress":
            self._line(labels.live(str(data.get("tool") or ""), {}))
        elif name == "activity":
            self._line(labels.live(str(data.get("tool") or ""), data.get("args") or {}))
        elif name == "error":
            self.update(error=str(data.get("message") or "Something went wrong."))
            return True
        elif name == "done":
            self._done(data)
            return True
        return False

    def _line(self, line: str, **changes: Any) -> None:
        if self._asked_stop:
            line = "Stopping…"
        if changes or line != self._state["line"]:
            self.update(line=line, **changes)

    def _done(self, data: dict[str, Any]) -> None:
        notice = ""
        if data.get("finish_reason") == "stopped":
            notice = "Stopped."
        elif data.get("plan"):
            notice = "A plan is waiting for you in pos."
        text = labels.plain(str(data.get("text") or "")) or self._state["reply"]
        self.update(reply=text, notice=notice, approval=self._approval(data.get("approval")))

    def _approval(self, asked: dict | None) -> dict | None:
        if not asked:
            return None
        items = asked.get("items") or [{"tool": asked.get("tool"), "args": asked.get("args")}]
        self._approvals += 1
        return {
            "id": self._approvals,
            "items": [labels.approval_item(str(i.get("tool") or ""), i.get("args") or {}) for i in items],
            # A game takes many rounds. pos still asks each time for terminals, secrets and closing apps.
            "always": all(i.get("tool") == f"{labels.DESKTOP}desktop_do" for i in items),
        }
