"""Chat models that run on a subscription, through the vendor's own program.

Claude Code and Codex are agents: given a prompt they loop over model calls
and tools until done. pos needs the opposite -- a chat model that hands each
tool call back, so pos's own permissions, sandbox and Stop apply. The bridge:

- the program (a `Session`) is given pos's tools and none of its own;
- when the model calls one, the program waits for the result while
  `PlanChatModel` ends its reply with that tool call, like any chat model;
- pos runs the tool and calls the model again; the result goes to the waiting
  program, which carries on where it was, with its prompt cache warm.

So a session outlives one model call. Between calls it waits in `_Pool`,
found again by the conversation it has seen: the next request must be that
conversation plus the pending results or a new message. Anything else (an
edit, a compaction, a restart of pos) starts a fresh session that is given
the history.

pos never sees a login: the user signs in with the vendor's own program,
which keeps and sends its own credentials. See claude_plan.py, codex_plan.py.
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import logging
import queue
import threading
import time
import weakref
from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel, generate_from_stream
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

logger = logging.getLogger(__name__)

# Sessions kept waiting. Each is a process of a few hundred MB.
MAX_WAITING = 4
# How long one waits: for the user's next message, or for a tool to finish
# (which includes the user answering an approval card).
IDLE_SECONDS = 10 * 60
PENDING_SECONDS = 60 * 60
STOP_CHECK_SECONDS = 0.2
# No event at all for this long means the program hung. Long: a model can
# think for minutes, and the program retries failed requests by itself.
SILENCE_SECONDS = 15 * 60


class PlanError(RuntimeError):
    """A failure worth showing as it is: it says what to do."""


# -- the event loop the programs live on ---------------------------------

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def loop() -> asyncio.AbstractEventLoop:
    """One event loop, on a thread of its own, for every session. pos calls
    models from worker threads, and a session outlives any one of them."""
    global _loop
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="pos-plan-bridge", daemon=True).start()
        return _loop


def run(coro: Any, timeout: float) -> Any:
    """Runs `coro` on the bridge's loop and waits for it."""
    future = asyncio.run_coroutine_threadsafe(coro, loop())
    try:
        return future.result(timeout)
    except TimeoutError:
        future.cancel()
        raise


def work_dir() -> Path:
    """An empty folder for the programs to start in, so they find no project
    instructions of their own; pos's prompt already names the open folder."""
    from pos import db

    path = db.DB_DIR / "plan-cwd"
    path.mkdir(parents=True, exist_ok=True)
    return path


# -- content -------------------------------------------------------------


def blocks_of(content: Any) -> list[dict[str, str]]:
    """A message's content as {"text"} and {"image" (base64), "mime"} blocks."""
    if isinstance(content, str):
        return [{"text": content}] if content else []
    out: list[dict[str, str]] = []
    for part in content or []:
        if isinstance(part, str):
            out.append({"text": part})
            continue
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind in ("text", "input_text", "output_text") and part.get("text"):
            out.append({"text": part["text"]})
        elif kind in ("image", "image_url", "input_image"):
            image = _image(part)
            out.append(image or {"text": "[image]"})
    return out


def _image(part: dict[str, Any]) -> dict[str, str] | None:
    data = part.get("base64") or part.get("data")
    mime = part.get("mime_type") or part.get("media_type")
    if source := part.get("source"):  # Anthropic's shape
        data, mime = source.get("data"), source.get("media_type")
    url = part.get("image_url") or part.get("url")
    if isinstance(url, dict):
        url = url.get("url")
    if isinstance(url, str) and url.startswith("data:") and "," in url:
        head, data = url.split(",", 1)
        mime = head[5:].split(";")[0]
    return {"image": data, "mime": mime or "image/png"} if data else None


def text_of(message: BaseMessage) -> str:
    return "\n".join(b.get("text") or "[image]" for b in blocks_of(message.content))


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def fingerprint(message: BaseMessage) -> str:
    """What makes a message the same one the session saw. Not its id or
    thinking: those change on the way through the checkpointer."""
    if isinstance(message, AIMessage):
        calls = [[c.get("id"), c.get("name"), c.get("args")] for c in message.tool_calls]
        return _digest(["ai", "".join(b.get("text", "") for b in blocks_of(message.content)).strip(), calls])
    if isinstance(message, ToolMessage):
        return _digest(["tool", message.tool_call_id, blocks_of(message.content)])
    return _digest([message.type, blocks_of(message.content)])


def transcript(messages: Sequence[BaseMessage]) -> list[dict[str, str]]:
    """Earlier messages as one text, for a program that can't be given them
    as real history. Images are kept; everything else becomes text."""
    lines: list[str] = []
    images: list[dict[str, str]] = []
    for m in messages:
        images += [b for b in blocks_of(m.content) if "image" in b]
        if isinstance(m, ToolMessage):
            lines.append(f"<tool_result id={json.dumps(m.tool_call_id)}>\n{text_of(m)}\n</tool_result>")
            continue
        role = "assistant" if isinstance(m, AIMessage) else "user"
        body = [text_of(m)] if text_of(m) else []
        for call in getattr(m, "tool_calls", None) or []:
            body.append(
                f"<tool_call id={json.dumps(call.get('id'))} name={json.dumps(call.get('name'))}>"
                f"{json.dumps(call.get('args'), default=str)}</tool_call>"
            )
        lines.append(f"<{role}>\n" + "\n".join(body) + f"\n</{role}>")
    return [{"text": "\n".join(lines)}, *images]


def split_history(messages: Sequence[BaseMessage]) -> tuple[list[BaseMessage], list[BaseMessage]]:
    """(what came before, the user's new messages at the end)."""
    cut = len(messages)
    while cut and isinstance(messages[cut - 1], HumanMessage):
        cut -= 1
    return list(messages[:cut]), list(messages[cut:])


# -- sessions ------------------------------------------------------------


class Session(ABC):
    """One running conversation in the vendor's program.

    Subclasses put these on `events`, from any thread:
        ("text", str), ("thinking", str), ("tool", id, name, args),
        ("pause", usage | None)  -- the reply ended with tool calls,
        ("end", usage | None)    -- the reply is finished,
        ("error", message).
    """

    def __init__(self) -> None:
        self.events: queue.Queue[tuple] = queue.Queue()
        self.key = ""
        self.seen: list[str] = []  # fingerprints of the conversation so far
        self.pending: set[str] = set()  # tool calls waiting for a result
        self.reported_model: str | None = None
        self.expires = 0.0

    def failed(self) -> bool:
        """Whether the program has died, or given up, while it waited."""
        with self.events.mutex:
            return any(event[0] == "error" for event in self.events.queue)

    @abstractmethod
    def start(self, history: list[BaseMessage], new: list[BaseMessage]) -> None:
        """Starts the program on a conversation."""

    @abstractmethod
    def send(self, new: list[BaseMessage]) -> None:
        """Sends the user's next message."""

    @abstractmethod
    def resolve(self, results: list[ToolMessage]) -> None:
        """Gives the waiting tool calls their results."""

    @abstractmethod
    def close(self) -> None:
        """Ends the program. Safe to call twice, and must not block."""


class _Pool:
    """Sessions waiting for the next call of their conversation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: list[Session] = []
        self._timer: threading.Timer | None = None

    def claim(self, key: str, prints: list[str], messages: list[BaseMessage]) -> tuple[Session, list[BaseMessage]] | None:
        """The session that can carry on this conversation, and what is new to it.

        One the conversation has moved on from (Stop during a tool, a reply
        by another model in between) can never be used again: it is ended,
        so it doesn't keep a place for an hour."""
        self.sweep()
        found: tuple[Session, list[BaseMessage]] | None = None
        passed: list[Session] = []
        with self._lock:
            for session in sorted(self._waiting, key=lambda s: -len(s.seen)):
                n = len(session.seen)
                if n >= len(prints) or prints[:n] != session.seen:
                    continue
                if session.key != key and not session.pending:
                    continue
                rest = messages[n:]
                if session.pending:
                    ids = {m.tool_call_id for m in rest if isinstance(m, ToolMessage)}
                    # Only results: a message after them (Stop, then a new
                    # question) would be answered one reply late.
                    fits = ids == session.pending and len(ids) == len(rest)
                else:
                    fits = all(isinstance(m, HumanMessage) for m in rest)
                self._waiting.remove(session)
                if fits and session.key == key and not session.failed():
                    found = session, rest
                    break
                passed.append(session)
        for s in passed:
            s.close()
        return found

    def park(self, session: Session) -> None:
        session.expires = time.monotonic() + (PENDING_SECONDS if session.pending else IDLE_SECONDS)
        with self._lock:
            self._waiting.append(session)
            # Idle ones go first: one with a tool running is mid-reply.
            over = max(0, len(self._waiting) - MAX_WAITING)
            extra = sorted(self._waiting, key=lambda s: (bool(s.pending), s.expires))[:over]
            for s in extra:
                self._waiting.remove(s)
            if self._timer is None:
                self._timer = threading.Timer(60, self._tick)
                self._timer.daemon = True
                self._timer.start()
        for s in extra:
            s.close()

    def _tick(self) -> None:
        self.sweep()
        with self._lock:
            self._timer = None
            if self._waiting:
                self._timer = threading.Timer(60, self._tick)
                self._timer.daemon = True
                self._timer.start()

    def sweep(self) -> None:
        now = time.monotonic()
        with self._lock:
            old = [s for s in self._waiting if s.expires <= now]
            self._waiting = [s for s in self._waiting if s.expires > now]
        for s in old:
            s.close()

    def clear(self) -> None:
        with self._lock:
            old, self._waiting = self._waiting, []
        for s in old:
            s.close()


pool = _Pool()


# Every session made and not yet garbage: one in mid-reply isn't in the pool.
_sessions: weakref.WeakSet[Session] = weakref.WeakSet()
_sessions_lock = threading.Lock()
# How long the programs get to end by themselves when pos stops.
_SHUTDOWN_SECONDS = 8


def shutdown() -> None:
    """Ends every program and waits until they are gone (pos is stopping)."""
    pool.clear()
    with _sessions_lock:
        live = list(_sessions)
    for s in live:
        s.close()
    if _loop is None:
        return

    async def ended() -> None:
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        if tasks:
            await asyncio.wait(tasks, timeout=_SHUTDOWN_SECONDS)

    try:
        run(ended(), _SHUTDOWN_SECONDS + 2)
    except Exception:  # noqa: BLE001 -- pos is stopping either way
        logger.debug("plan bridge: programs still running at shutdown", exc_info=True)


atexit.register(shutdown)


# -- the chat model ------------------------------------------------------


def _next_event(session: Session, run_manager: Any) -> tuple:
    """What the program says next. A Stop meanwhile is raised by the callbacks' `on_wait`."""
    deadline = time.monotonic() + SILENCE_SECONDS
    waits = [h.on_wait for h in getattr(run_manager, "handlers", ()) if hasattr(h, "on_wait")]
    while (left := deadline - time.monotonic()) > 0:
        try:
            return session.events.get(timeout=min(left, STOP_CHECK_SECONDS))
        except queue.Empty:
            for wait in waits:
                wait()
    raise PlanError("No answer for 15 minutes; the request was given up. Try again.")


class PlanChatModel(BaseChatModel):
    """A LangChain chat model over a `Session`."""

    model: str
    effort: str | None = None
    max_tokens: int | None = None

    @property
    def _llm_type(self) -> str:
        return "pos-plan"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model": self.model, "effort": self.effort}

    def new_session(self, system: str, tools: list[dict[str, Any]]) -> Session:
        raise NotImplementedError

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: Any = None, **kwargs: Any) -> Any:
        # tool_choice has no counterpart in either program; pos never forces one.
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def get_num_tokens(self, text: str) -> int:
        return max(1, len(text) // 4)

    def get_num_tokens_from_messages(self, messages: list[BaseMessage], tools: Any = None) -> int:
        # The default loads a GPT-2 tokenizer; an estimate is all pos needs.
        return count_tokens_approximately(messages)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return generate_from_stream(self._stream(messages, stop=stop, run_manager=run_manager, **kwargs))

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        *,
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        system = "\n\n".join(text_of(m) for m in messages if isinstance(m, SystemMessage))
        talk = [m for m in messages if not isinstance(m, SystemMessage)]
        specs = [t["function"] for t in tools or []]
        key = _digest([type(self).__name__, self.model, self.effort, self.max_tokens, system, specs])
        prints = [fingerprint(m) for m in talk]

        claimed = pool.claim(key, prints, talk)
        if claimed:
            session, rest = claimed
        else:
            session, rest = self.new_session(system, specs), []
            session.key = key
            with _sessions_lock:
                _sessions.add(session)
        text: list[str] = []
        calls: list[dict[str, Any]] = []
        finished = False
        try:
            if not claimed:
                logger.debug("plan bridge: new session, %d messages of history", len(talk))
                session.start(*split_history(talk))
            elif session.pending:
                session.pending = set()
                session.resolve([m for m in rest if isinstance(m, ToolMessage)])
            else:
                session.send(rest)

            while not finished:
                event = _next_event(session, run_manager)
                kind = event[0]
                if kind == "text":
                    text.append(event[1])
                    chunk = AIMessageChunk(content=event[1])
                elif kind == "thinking":
                    chunk = AIMessageChunk(content="", additional_kwargs={"reasoning_content": event[1]})
                elif kind == "tool":
                    _, call_id, name, args = event
                    session.pending.add(call_id)
                    chunk = AIMessageChunk(content="", tool_call_chunks=[{
                        "type": "tool_call_chunk", "id": call_id, "name": name,
                        "args": json.dumps(args), "index": len(calls),
                    }])
                    calls.append({"id": call_id, "name": name, "args": args})
                elif kind in ("pause", "end"):
                    finished = True
                    usage = event[1] or self._estimate(messages, text, calls)
                    chunk = AIMessageChunk(
                        content="",
                        usage_metadata=usage,
                        response_metadata={
                            "model_name": session.reported_model or self.model,
                            "finish_reason": "tool_calls" if kind == "pause" else "stop",
                        },
                        chunk_position="last",
                    )
                else:
                    raise PlanError(event[1])
                out = ChatGenerationChunk(message=chunk)
                if finished:
                    # Parked before the last chunk goes out: the caller may
                    # never come back for more once it has that one.
                    reply = AIMessage(content="".join(text), tool_calls=calls)
                    session.seen = [*prints, fingerprint(reply)]
                    if specs:
                        pool.park(session)
                    else:
                        # A one-off (a title, a summary): nothing follows, and
                        # waiting would push a chat's session out of the pool.
                        session.close()
                if run_manager:
                    run_manager.on_llm_new_token(event[1] if kind == "text" else "", chunk=out)
                yield out
        finally:
            # Stopped or failed part-way: the program is mid-reply, and no
            # later request could match what it has seen.
            if not finished:
                session.close()

    @staticmethod
    def _estimate(messages: list[BaseMessage], text: list[str], calls: list[dict[str, Any]]) -> dict[str, Any]:
        """Tokens for a reply whose usage the program hasn't reported."""
        read = count_tokens_approximately(messages)
        wrote = max(1, (len("".join(text)) + len(json.dumps(calls, default=str))) // 4)
        return {"input_tokens": read, "output_tokens": wrote, "total_tokens": read + wrote}
