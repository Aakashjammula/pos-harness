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
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from pos.desktop import quick
from pos.desktop.bubble import labels
from pos.desktop.kept import Kept, KeptError

logger = logging.getLogger(__name__)

COOKIE = "pos_token"  # http_headers.COOKIE; importing it would load FastAPI
_AGAIN_SECONDS = 20.0  # how long "again" means the last quick command
_NUMBERS_SECONDS = 30.0  # how long they stay on the screen
_SPEAK_TTL = 5.0  # seconds to cache desktop.speak setting
_LOST = "Lost the connection to pos."
_MAX_STEPS = 30  # of one task, shown in the list
_MAX_THOUGHT = 220  # the end of what the model is thinking
_MAX_SESSIONS = 15  # recent sessions shown in the switcher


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
        yield from self._events("POST", "/chat/stream", body)

    def follow(self, thread: str) -> Iterator[tuple[str, dict[str, Any]]]:
        """A reply the page asked for, from its start."""
        yield from self._events("GET", f"/chat/follow?thread_id={quote(thread, safe='')}", None)

    def _events(self, method: str, path: str, body: dict | None) -> Iterator[tuple[str, dict[str, Any]]]:
        # No read timeout: a local model can think for minutes between events.
        conn, res = self._send(method, path, body, None)
        try:
            yield from events(iter(res.readline, b""))
        except (OSError, http.client.HTTPException) as e:
            raise PosError(_LOST) from e
        finally:
            conn.close()


class Talk:
    """What the bubble shows, and what its buttons do."""

    def __init__(self, pos: Pos, store: Path | None = None, model: str | None = None,
                 permission_mode: str = "auto", notice: str = "", say: Callable[[str], Any] | None = None,
                 hush: Callable[[], Any] | None = None) -> None:
        self.stop_keys = ""  # the keyboard shortcut that stops pos, where there is one
        self._say, self._hush = say or (lambda _text: None), hush or (lambda: None)
        self.pos = pos
        self.model = model
        self.permission_mode = permission_mode
        self._store = store
        self._saved = self._load()
        self._changed = threading.Condition()
        self._thread: str | None = self._saved.get("thread_id")
        self._run = 0  # which reply is being read; events of an older one are dropped
        self._asked_stop = False
        self._next = ""  # said while pos was working: sent once it has stopped
        self._quick = ("", 0.0)  # the last quick command, and when
        self._numbers = -_NUMBERS_SECONDS  # when numbers were last put on the buttons
        self.kept = Kept(store.parent / "desktop" if store else None)
        self._approvals = 0
        self._raw = ""  # the reply so far, Markdown and all
        self._thought = ""
        self._speak_cache: tuple[bool, float] = (False, -_SPEAK_TTL)
        self.closed = False
        self._state: dict[str, Any] = {
            "v": 1,
            "busy": False,
            "stopping": False,
            "line": "",
            "asked": "",
            "reply": "",
            "steps": [],  # what was done for this message: {id, text, state: run, ok, bad or "", note}
            "turns": [],  # full conversation history: {role: "user" | "assistant", text: str, steps: list[dict]}
            "session_title": "",
            "sessions": [],  # recent sessions: {id: str, title: str}
            "thread_id": self._thread or "",
            "model": model or "",
            "permission_mode": permission_mode,
            "live_voice": False,
            "queued": "",
            "pos_url": getattr(pos, "url", "") or "",
            "thought": "",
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
        """Sends a message; False when one can't be sent now. While pos is
        working, it changes the task: pos stops what it does, then reads it."""
        text = text.strip()
        self._hush()
        if quick.is_stop(text) and not self._state["approval"]:
            self.stop()
            return True
        with self._changed:
            if not text or self._state["approval"]:
                return False
            if self._state["busy"]:
                self._next = f"{self._next}\n{text}".strip()
                queued = self._next
                steer = True
            else:
                queued = ""
                steer = False
        if steer:
            self.update(queued=queued)
            self._halt("Changing course…")
            return True
        with self._changed:
            if self._state["busy"] or self._state["approval"]:
                return False
            run = self._begin(asked=labels.one_line(text, 200), steps=[], _user_text=text)
        try:
            if (said := self._help() if quick.is_help(text) else self.kept.answer(text)) is not None:
                with self._changed:
                    turns = [*self._state["turns"], {"role": "assistant", "text": said, "steps": []}]
                self.update(busy=False, line="", notice=said, turns=turns)
                return True
            parts = self.kept.routine(text)
        except KeptError as e:
            self.update(busy=False, line="", error=str(e))
            return True
        last, when = self._quick
        again = quick.AGAIN.fullmatch(quick.plain(text)) and time.monotonic() - when < _AGAIN_SECONDS
        commands = parts or [last if again else text]
        if all(map(self._needs_no_model, commands)):
            threading.Thread(target=self._do_quick, args=(run, commands), daemon=True).start()
        elif parts:
            self._start(run, {"message": "Do these in order:\n" + "\n".join(f"{i}. {p}" for i, p in enumerate(parts, 1))})
        else:
            self._start(run, {"message": text})
        return True

    def _help(self) -> str:
        return f"{self.stop_keys} stops pos from anywhere. {quick.HELP}" if self.stop_keys else quick.HELP

    def _needs_no_model(self, command: str) -> bool:
        found = quick.match(command)
        return bool(found) and (found["action"] != "number" or time.monotonic() - self._numbers < _NUMBERS_SECONDS)

    def _do_quick(self, run: int, commands: list[str]) -> None:
        """Commands that need no model. One that fails is not passed on: part of it may be done."""
        shown: dict[str, str] = {}
        try:
            for i, command in enumerate(commands):
                if i:  # an app that was just opened needs a moment
                    time.sleep(2.5 if commands[i - 1].lower().startswith(("open", "start", "launch")) else 0.4)
                if self._asked_stop or run != self._run:
                    shown = {"notice": "Stopped."}
                    break
                said = str(self.pos.call("POST", "/bubble/quick", {"text": command}).get("said") or "")
                if said.startswith("Error: "):
                    shown = {"error": said.removeprefix("Error: ")}
                    break
                action = quick.match(command)["action"]
                self._numbers = time.monotonic() if action == "show numbers" else -_NUMBERS_SECONDS
                shown = {"notice": said}
                if not str(action).endswith(("number", "numbers")):
                    self._quick = (command, time.monotonic())
        except PosError as e:
            shown = {"error": str(e)}
        with self._changed:
            if run != self._run:
                return
            text, self._next = self._next, ""
            turns = self._state["turns"]
            if shown.get("notice"):
                turns = [*turns, {"role": "assistant", "text": shown["notice"], "steps": []}]
        self.update(busy=False, stopping=False, line="", queued="", turns=turns, **shown)
        if text:
            self.send(text)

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
            self._next = ""  # Stop means stop
            had_queued = bool(self._state["queued"])
        if had_queued:
            self.update(queued="")
        self._hush()
        self._halt("Stopping…")

    def stop_all(self) -> None:
        """The keyboard shortcut: whatever pos is doing, in the bubble or on its page."""
        self.stop()
        try:
            self.pos.call("POST", "/chat/stop-all", {})
        except PosError as e:
            self.update(error=str(e))

    def _read_out(self, text: str) -> None:
        now = time.monotonic()
        cached_on, fetched_at = self._speak_cache
        if now - fetched_at < _SPEAK_TTL:
            on = cached_on
        else:
            try:
                on = bool((self.pos.call("GET", "/settings").get("desktop") or {}).get("speak"))
            except (PosError, AttributeError):
                return
            self._speak_cache = (on, now)
        if on:
            self._say(text)

    def set_live_voice(self, on: bool) -> None:
        self.update(live_voice=bool(on))

    def _halt(self, line: str) -> None:
        with self._changed:
            if not self._state["busy"]:
                return
            again = self._asked_stop
            self._asked_stop = True
            thread = self._thread
        self.update(stopping=True, line=line)
        if again:
            return  # already on its way
        if thread:  # else sent once pos names the chat
            threading.Thread(target=self._ask_stop, args=(thread,), daemon=True).start()

    def new_chat(self) -> None:
        self.stop()
        with self._changed:
            self._run += 1  # whatever the old chat still says is not shown
            self._thread = None
            self._next = ""
        self._save(thread_id=None)
        self.update(
            busy=False, stopping=False, line="", asked="", reply="", steps=[], turns=[],
            session_title="", thread_id="", queued="", thought="", error="", notice="", approval=None,
        )

    def list_sessions(self) -> list[dict[str, str]]:
        """Fetches recent sessions from pos and updates the bubble's session list."""
        try:
            raw = self.pos.call("GET", "/sessions")
        except PosError:
            return self._state["sessions"]
        if not isinstance(raw, list):
            return self._state["sessions"]
        sessions: list[dict[str, str]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("id") and item.get("desktop"):
                sessions.append({"id": str(item["id"]), "title": str(item.get("title") or "Untitled")})
                if len(sessions) >= _MAX_SESSIONS:
                    break
        changes: dict[str, Any] = {"sessions": sessions}
        with self._changed:
            thread = self._thread
            current_title = self._state["session_title"]
        if thread and not current_title:
            matched = next((s["title"] for s in sessions if s["id"] == thread), "")
            if matched:
                changes["session_title"] = matched
        self.update(**changes)
        return sessions

    def switch_session(self, thread_id: str) -> None:
        """Stops the current run and loads another saved session."""
        if not thread_id:
            return
        self.stop()
        with self._changed:
            self._run += 1
            self._thread = thread_id
            self._next = ""
            title = next((s["title"] for s in self._state["sessions"] if s["id"] == thread_id), "")
        self._save(thread_id=thread_id)
        self.update(
            busy=False, stopping=False, line="", asked="", reply="", steps=[], turns=[],
            session_title=title, thread_id=thread_id, queued="", thought="", error="", notice="", approval=None,
        )
        self.restore()

    def follow(self, thread_id: str) -> None:
        """Shows the task just given on pos's page, as it is done."""
        with self._changed:
            if self._state["busy"] and self._thread == thread_id:
                return  # already showing it
        if self._thread == thread_id:
            self.restore(running=True)
        else:
            self.switch_session(thread_id)
        with self._changed:
            if self._state["busy"] or self._thread != thread_id:
                return
            run = self._begin()
        threading.Thread(target=self._read, args=(run, None), daemon=True).start()

    def move(self, right: int, bottom: int) -> None:
        self._save(right=right, bottom=bottom)
        with self._changed:  # the window is already there: nothing to redraw
            self._state.update(right=right, bottom=bottom)

    def restore(self, running: bool = False) -> None:
        """Picks the last chat up again: all its turns, its last reply, and a
        request that is still waiting for an answer (`running`: it has just
        been given one)."""
        thread = self._thread
        if not thread:
            return
        try:
            saved = self.pos.call("GET", f"/sessions/{quote(thread, safe='')}")
        except PosError as e:
            if e.status == 404:  # deleted since
                self._thread = None
                self._save(thread_id=None)
                self.update(thread_id="")
            return
        with self._changed:
            if self._state["busy"] or self._thread != thread:
                return
            known_title = next((s["title"] for s in self._state["sessions"] if s["id"] == thread), "")
        turns: list[dict[str, Any]] = []
        for t in saved.get("turns") or []:
            if not isinstance(t, dict):
                continue
            role = "user" if t.get("role") == "user" else "assistant"
            text = labels.plain(str(t.get("text") or ""))
            steps: list[dict[str, str]] = []
            if isinstance(t.get("steps"), list):
                steps = [s for s in t["steps"] if isinstance(s, dict)]
            elif isinstance(t.get("tool_calls"), list):
                for tc in t["tool_calls"]:
                    if isinstance(tc, dict):
                        tool_name = str(tc.get("name") or tc.get("tool") or "")
                        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                        if tool_name:
                            steps.append({"id": str(tc.get("id") or ""), "text": labels.step(tool_name, args), "state": "ok", "note": ""})
            if text or steps:
                turns.append({"role": role, "text": text, "steps": steps})
        user_turns = [t for t in turns if t["role"] == "user" and t["text"]]
        assistant_turns = [t for t in turns if t["role"] != "user" and t["text"]]
        title = str(saved.get("title") or "") or known_title or (labels.one_line(user_turns[0]["text"], 60) if user_turns else "")
        self.update(
            turns=turns,
            session_title=title,
            thread_id=thread,
            asked=labels.one_line(user_turns[-1]["text"], 200) if user_turns else "",
            reply=assistant_turns[-1]["text"] if assistant_turns else "",
            approval=None if running or saved.get("running") else self._approval(saved.get("pending_approval")),
        )

    # -- one reply -------------------------------------------------------------------

    def _begin(self, _user_text: str | None = None, **changes: Any) -> int:
        self._run += 1
        self._asked_stop = False
        self._raw = self._thought = ""
        user_msg = _user_text if _user_text is not None else changes.get("asked")
        if user_msg:
            changes["turns"] = [*self._state["turns"], {"role": "user", "text": str(user_msg), "steps": []}]
            if not self._state["session_title"]:
                changes.setdefault("session_title", labels.one_line(str(user_msg), 60))
        self.update(busy=True, stopping=False, line="Thinking…", reply="", thought="", error="", notice="", approval=None, queued="", **changes)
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

    def _read(self, run: int, body: dict | None) -> None:
        """Shows one reply: to `body`, or (None) the one the chat is giving now."""
        ended = False
        try:
            for name, data in self.pos.stream(body) if body is not None else self.pos.follow(self._thread or ""):
                if name == "session":
                    self._named(run, str(data.get("id") or ""))
                if run != self._run:
                    continue  # read to the end all the same: pos is saving the reply
                ended = self._on_event(name, data) or ended
                if ended:
                    break  # after it comes only the chat's name
            if not ended and run == self._run:
                self.update(error=_LOST)
        except PosError as e:
            if run == self._run:
                if body is None and e.status == 409:  # it was over before we looked
                    self.update(busy=False)
                    self.restore()
                else:
                    self.update(error=str(e))
        except Exception:
            logger.exception("The bubble could not read a reply")
            if run == self._run:
                self.update(error="Something went wrong. The reply is in pos.")
        finally:
            if run == self._run:
                with self._changed:
                    text, self._next = self._next, ""
                    waiting = self._state["approval"]
                steps = self._state["steps"] if waiting else [{**s, "state": ""} if s["state"] == "run" else s for s in self._state["steps"]]
                self.update(busy=False, stopping=False, line="", steps=steps, thought="", queued="")
                if text and waiting:
                    self.update(notice=f"Not sent: {labels.one_line(text, 80)}. Answer this first, then say it again.")
                elif text:
                    self.send(text)

    def _named(self, run: int, thread: str) -> None:
        with self._changed:
            current = run == self._run
            stop = not current or self._asked_stop
            if current:
                self._thread = thread
        if current:
            self._save(thread_id=thread)
            self.update(thread_id=thread)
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
        elif name == "reasoning":
            self._thought = (self._thought + str(data.get("text") or ""))[-2000:]
            self._line("Thinking…", thought=labels.tail(self._thought, _MAX_THOUGHT))
        elif name == "activity_result":
            self._line("Thinking…", steps=self._ended(str(data.get("id") or ""), str(data.get("result") or "")))
        elif name == "activity_progress":
            self._line(labels.live(str(data.get("tool") or ""), {}))
        elif name == "activity":
            tool, args = str(data.get("tool") or ""), data.get("args") or {}
            new = {"id": str(data.get("id") or ""), "text": labels.step(tool, args), "state": "run", "note": ""}
            # One that waited for a yes is announced again when it runs.
            before = [s for s in self._state["steps"] if not new["id"] or s["id"] != new["id"]]
            self._thought = ""
            self._line(labels.live(tool, args), steps=[*before, new][-_MAX_STEPS:], thought="")
        elif name == "title" and data.get("title"):
            self.update(session_title=str(data["title"]))
        elif name == "error":
            self.update(error=str(data.get("message") or "Something went wrong."))
            return True
        elif name == "done":
            self._done(data)
            return True
        return False

    def _ended(self, call: str, result: str) -> list[dict[str, str]]:
        """The list with one step ticked off, or marked as failed with the reason."""
        bad = result.lower().startswith(("error", "user rejected"))
        done = {"state": "bad" if bad else "ok", "note": labels.one_line(result, 160) if bad else ""}
        return [{**s, **done} if s["id"] == call else s for s in self._state["steps"]]

    def _line(self, line: str, **changes: Any) -> None:
        if self._asked_stop:
            line = "Changing course…" if self._next else "Stopping…"
        if changes or line != self._state["line"]:
            self.update(line=line, **changes)

    def _done(self, data: dict[str, Any]) -> None:
        notice = ""
        if data.get("finish_reason") == "stopped":
            notice = "Stopped."
        elif data.get("plan"):
            notice = "A plan is waiting for you in pos."
        text = labels.plain(str(data.get("text") or "")) or self._state["reply"]
        approval = self._approval(data.get("approval"))
        changes: dict[str, Any] = {"reply": text, "notice": notice, "approval": approval}
        if not approval:
            steps = [{**s, "state": ""} if s["state"] == "run" else s for s in self._state["steps"]]
            if text or steps:
                changes["turns"] = [*self._state["turns"], {"role": "assistant", "text": text, "steps": steps}]
        self.update(**changes)
        if text and not notice and not data.get("approval"):
            threading.Thread(target=self._read_out, args=(text,), daemon=True).start()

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
