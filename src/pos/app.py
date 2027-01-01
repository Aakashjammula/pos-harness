"""The FastAPI app: the endpoints the frontend needs.

  POST /chat/stream    Send a message, stream the reply back as
                       server-sent events: `session {id}`, `token {text}`,
                       `reasoning {text}` (the model's thinking, if it
                       reports any),
                       `title {title}` (once, after the first reply),
                       `activity {id, tool, args}` once a call is complete,
                       `activity_progress {id, tool, path, chars}` while
                       its arguments stream in,
                       `activity_result {id, result}`,
                       `done {text, model, finish_reason,
                       reasoning_effort, usage, tool_calls}`,
                       `error {message}`.
  GET  /chat/follow    A running reply again, for a second window (the bubble).
  GET  /chat/state     Whether a chat is answering, and its newest turn.
  POST /chat/stop-all  Stop every reply that is running (`pos stop`).
  POST /chat/stop      Stop a reply mid-way. The stream then ends with its
                       usual `done`, `finish_reason` "stopped".
  GET  /sessions       List past sessions, newest first.
  GET  /sessions/{id}  One session's stored turns.
  DEL  /sessions/{id}  Delete a session, its turns, and its memory. What
                       it cost is kept, without the conversation.
  DEL  /usage/deleted  Forget what deleted chats cost.
  POST /fs/pick        Opens the native OS folder dialog, blocks until
                       closed, returns the chosen path (or none).
  GET  /fs/tree        One folder's entries, for the file panel.
  GET  /fs/file        One file's text, for the viewer.
  GET  /fs/search      Files and folders matching a name, for @-mentions.
  GET  /fs/preview/{key}/{path}
                       A file served as itself, sandboxed -- for running
                       an HTML page the agent wrote.

Single local user: no auth, no per-user isolation.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import dataclasses
import importlib
import inspect
import json
import logging
import mimetypes
import os
import re
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from langchain.messages import AIMessage, ToolMessage
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.stream.run_stream import GraphRunStream
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, model_validator

from pos import modes
from pos import agent as agent_mod
from pos import bg_procs
from pos import claude_plan
from pos import codex_plan
from pos import config
from pos import branches
from pos import db
from pos import errors
from pos import files
from pos import folders
from pos import hooks
from pos import http_headers
from pos import image_reader
from pos import mcp
from pos import meter as meter_mod
from pos import models as models_mod
from pos import plan_bridge
from pos import pricing
from pos import projects as projects_mod
from pos import prompt
from pos import routes_bubble
from pos import routes_commands
from pos import routes_files
from pos import routes_diff
from pos import routes_features
from pos import routes_mcp
from pos import routes_projects
from pos import routes_providers
from pos import routes_schedules
from pos import routes_search
from pos import routes_system
from pos import routes_voice
from pos import routes_voice_session
from pos import routes_hf
from pos import routes_tts
from pos.voice import settings as voice_settings
from pos import providers as providers_mod
from pos import sandbox
from pos import schedules
from pos import stats
from pos import features, snapshots
from pos import titles
from pos import trace as trace_mod
from pos import usage
from pos.desktop import guard as desktop_guard
from pos.desktop.stream_exec import StreamExecutor


# Enough of a tool's output to recognise it mid-stream; the full result is
# in the turn's stored trace.
TOOL_PREVIEW_CHARS = 300
# Between two rounds' text in the saved reply: what the UI puts there live.
_PARAGRAPH = "\n\n"

# While a tool call's arguments stream in (a whole file, for write_file),
# report its size at most this often -- enough to show it is moving.
PROGRESS_EVERY_CHARS = 1024

# The path, from a tool call's arguments while they are still half-written.
_PARTIAL_PATH = re.compile(r'"(?:file_path|path)"\s*:\s*"((?:[^"\\]|\\.)*)"')


class ResumeBody(BaseModel):
    """The user's answer to an approval request (see `approval` in `done`),
    or to a plan (see `plan` in `done`)."""

    # A misspelt field must be an error, never a silent yes.
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"] | None = None
    # Stop asking about this tool for the rest of the chat.
    always: bool = False
    # An answer to the plan card instead: build it (in Auto or Manual), or keep planning.
    plan: Literal["approve_auto", "approve_manual", "revise"] | None = None
    feedback: str = Field(default="", max_length=8000)

    @model_validator(mode="after")
    def _one_answer(self) -> ResumeBody:
        if (self.decision is None) == (self.plan is None):
            raise ValueError("answer with either `decision` or `plan`")
        return self


def _plan_waiting(value: Any) -> dict | None:
    """The plan an interrupt asks about ({"type": "plan", "feature_id"}), or None."""
    return value if isinstance(value, dict) and value.get("type") == "plan" else None


class ImageIn(BaseModel):
    """An image attached to a message, sent to the model as an image block."""

    name: str = "image"
    mime: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    data: str = Field(max_length=14_000_000)  # base64, about 10 MB of image


class AttachmentIn(BaseModel):
    """Metadata for a file already saved in `data/uploads/<thread_id>/`."""

    filename: str
    name: str
    mime: str = "application/octet-stream"
    kind: Literal["image", "file"] = "file"
    url: str
    path: str | None = None


class AttachmentUploadBody(BaseModel):
    """Request body for POST /attachments/upload."""

    thread_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    mime: str = "application/octet-stream"
    data: str = Field(max_length=28_000_000)  # base64, ~20 MB


class ChatBody(BaseModel):
    """Request body for POST /chat/stream.

    Either a new `message`, or `resume` with the user's answer to the
    approval the last reply stopped at.
    """

    message: str = ""
    resume: ResumeBody | None = None
    thread_id: str | None = None
    folder: str | None = None
    reasoning_effort: str = ""  # a level from /models; "" = the model's own default
    model: str | None = None
    images: list[ImageIn] = Field(default_factory=list, max_length=8)
    attachments: list[AttachmentIn] = Field(default_factory=list, max_length=16)
    # Claude Code's modes (modes.py); `manual` and `full` are the older names
    # for `default` and `bypassPermissions`.
    permission_mode: Literal["default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions",
                             "manual", "full"] = "default"
    # The chat's sandbox, picked in the composer: "on" or "off" (the older
    # strict/local/packages/network levels still work, as `on` with some
    # hosts open). None keeps the chat's saved one, else pos's default
    # (POS_SANDBOX, then `sandbox.enabled` in the settings files: off).
    sandbox_level: Literal["on", "off", "strict", "local", "packages", "network"] | None = None
    # A new version of that earlier message of yours (Edit, or Retry with
    # the same text): the chat goes back to just before it (branches.py).
    edit_of: int | None = None
    # General Chat mode (like Claude Chat): no project folder required; runs
    # in an isolated scratch directory under POS_DATA_DIR/chats/<thread_id>.
    chat_mode: bool = False
    # Desktop mode: a chat that only uses the apps on the screen (with chat_mode).
    desktop_mode: bool = False
    # Untrusted workspace mode: skip repo AGENTS.md, enforce Manual + Offline.
    restricted: bool = False
    # Optional Chat Mode project id (injects project instructions & knowledge files).
    project_id: str | None = None
    # True when this turn came from hands-free voice mode.
    voice: bool = False
    # Optional client-measured voice mode timings (e.g. speech_end_to_send_ms).
    voice_timing: dict[str, Any] | None = None


class StopBody(BaseModel):
    """Request body for POST /chat/stop."""

    thread_id: str


class _Feed:
    """What a running reply has said so far, for a second window (the
    bubble) to read from the start and then along with the first."""

    def __init__(self) -> None:
        self.said: list[str] = []
        self.ended = False
        self._more = asyncio.Event()

    def add(self, chunk: str | None) -> None:
        """On the event loop only; None ends it."""
        if chunk is None:
            self.ended = True
        else:
            self.said.append(chunk)
        self._more.set()
        self._more = asyncio.Event()

    async def read(self) -> AsyncIterator[str]:
        at = 0
        while True:
            while at < len(self.said):
                at += 1
                yield self.said[at - 1]
            if self.ended:
                return
            await self._more.wait()


@dataclasses.dataclass
class _Run:
    """A reply still being generated.

    Attributes:
        stop: Set to ask it to stop; checked between stream events.
        worker: The thread running it, as a future -- done once the graph
            has stopped and its state is saved.
    """

    stop: threading.Event
    worker: asyncio.Future
    # Saves the turn once the worker ends -- a task of its own, so it
    # finishes even when the browser that asked for the reply has left.
    finished: asyncio.Task | None = None
    feed: _Feed = dataclasses.field(default_factory=_Feed)
    # Windows showing it: the one that asked, and those following along.
    # The last one to leave stops it.
    watchers: int = 1

    def left(self) -> None:
        self.watchers -= 1
        if self.watchers <= 0 and not self.worker.done():
            self.stop.set()


class _Stopped(Exception):
    """Raised inside a run to cut it short."""


class _StopHandler(BaseCallbackHandler):
    """Ends the model call or tool in flight once stop is asked for.

    `stream.abort()` alone is not enough: it waits for the node already
    running, and a model call keeps generating -- measured at ~9 s to the
    end of a story, with LM Studio busy all the while. Raising from the
    token callback ends the HTTP stream itself, which is what makes the
    server stop generating. `raise_error` is what lets the exception out;
    callback errors are otherwise logged and swallowed.
    """

    raise_error = True

    def __init__(self, stop: threading.Event) -> None:
        self.stop = stop

    def _check(self, *_args: Any, **_kwargs: Any) -> None:
        if self.stop.is_set():
            raise _Stopped

    on_llm_new_token = _check
    on_chat_model_start = _check  # no new round once stopped
    on_tool_start = _check  # nor a tool that hasn't started yet
    on_wait = _check  # a plan's model is silent while it thinks (plan_bridge)


def _caused_by_stop(error: BaseException | None) -> bool:
    """Whether `error` is, or wraps, a _Stopped raised by _StopHandler."""
    while error is not None:
        if isinstance(error, _Stopped):
            return True
        error = error.__cause__ or error.__context__
    return False


# Replies in flight, by thread id. Single user, one process: a dict will do.
_RUNS: dict[str, _Run] = {}
# One lock per chat around "wait for the previous run, start the next", so
# two requests for one chat can't both see it idle and both start.
_LOCKS: dict[str, asyncio.Lock] = {}
# Strong references to background save tasks (asyncio keeps only weak ones).
_BACKGROUND: set[asyncio.Task] = set()


async def _wait_for_run(run: _Run) -> None:
    """Stops a run and waits until it has stopped and saved its turn."""
    run.stop.set()
    await run.worker
    if run.finished is not None:
        await asyncio.shield(run.finished)


def _stream_turn(
    stream: GraphRunStream,
    stop: threading.Event,
    seen_results: set[str],
    out: dict[str, Any],
    stream_exec: StreamExecutor | None = None,
) -> Iterator[str]:
    """Turns one run's stream into server-sent events, until done or stopped.

    Runs on a worker thread (see chat_stream): iterating the stream is what
    drives the graph, model calls and tools included, and doing that on the
    event loop froze the whole server -- a stop request could not even be
    read until the reply was over.

    Args:
        stream: The run, from `agent.stream_events(version="v3")`.
        stop: Checked at every event; once set, this returns early and the
            caller aborts the run.
        seen_results: Tool-call ids whose results were already sent.
        out: Collects the answer text under "text", the current round's
            under "round" (lost from the graph if it is cut short), and
            "stopped" when this
            returned early -- a stop asked for just as the run finished by
            itself didn't cut anything short -- and "timings", each round's
            generating milliseconds by message id.

    Yields:
        Formatted SSE strings.
    """
    seen_calls: set[str] = set()
    # Each tool call's arguments so far, and how much of them was last
    # reported, by call id -- see _tool_progress.
    drafts: dict[str, dict] = {}
    # Two projections, merged in arrival order. Tool *calls* show up in
    # `messages`, but their *results* only ever appear in the state, so
    # listening to messages alone means the UI learns what a tool returned
    # when the turn is already over.
    for projection, item in stream.interleave("messages", "values"):
        if stop.is_set():
            out["stopped"] = "yes"
            return
        if projection == "values":
            # Every round as it reaches the state, for the trace: a summary
            # later in the turn drops the early ones from the state.
            produced = out.setdefault("produced", {})
            for message in item.get("messages") or []:
                if isinstance(message, (AIMessage, ToolMessage)) and (key := _message_key(message)):
                    produced[key] = message
            # The whole state each time, so dedupe by call id.
            for message in item.get("messages") or []:
                if not isinstance(message, ToolMessage) or message.tool_call_id in seen_results:
                    continue
                seen_results.add(message.tool_call_id)
                yield _sse(
                    "activity_result",
                    {"id": message.tool_call_id, "result": str(message.content)[:TOOL_PREVIEW_CHARS]},
                )
            continue

        message = item
        # The assistant's own rounds only. Other nodes' messages (a
        # middleware's state update, such as a summary it inserted) are
        # not the assistant talking and must not join the reply.
        if getattr(message, "node", None) not in (None, "model"):
            for _ in message:  # drained, so the stream moves on
                pass
            continue
        out["round"] = ""
        text_before = out["text"]
        # When this round's first and last pieces arrived -- thinking, text
        # or tool-call arguments, all of them output tokens. The time between
        # is what tok/s is measured over; the wait before the first piece is
        # the prompt being read, and the tool run after the last isn't the
        # model's at all.
        first_piece: float | None = None
        last_piece: float | None = None
        # The raw events, in the order they arrive, so thinking and answer
        # both stream live. Reading the `.text` or `.reasoning` projection
        # instead would pull the message to its end before the other gets a
        # turn -- and reading `.tool_calls` first, as this loop used to,
        # buffered the whole round's text until the round was over.
        for event in message:
            if stop.is_set():
                out["stopped"] = "yes"
                return
            if event.get("event") == "content-block-delta":
                last_piece = time.monotonic()
                first_piece = first_piece or last_piece
                # Time to the first token of any kind -- thinking and tool
                # calls too, not just answer text (which may never come).
                out.setdefault("first_token_at", last_piece)
            progress = _tool_progress(event, drafts)
            if stream_exec is not None and event.get("event") == "content-block-delta":
                delta = event.get("delta") or {}
                fields = delta.get("fields") if delta.get("type") == "block-delta" else None
                if isinstance(fields, dict) and fields.get("type") == "tool_call_chunk":
                    cid = fields.get("id")
                    if cid and cid in drafts:
                        draft = drafts[cid]
                        if draft.get("tool"):
                            stream_exec.feed(cid, draft["tool"], draft["args"])
            if progress is not None:
                yield _sse("activity_progress", progress)
                continue
            kind, piece = _delta_of(event)
            if kind == "text":
                # A round's text after an earlier round's starts its own
                # paragraph, as the UI shows it live; otherwise the saved
                # reply glues them ("...`a - b`.Added ...").
                # Streamed too, so the live text matches the saved one.
                if piece and not out["round"] and out["text"] and not out["text"].endswith(_PARAGRAPH):
                    out["text"] += _PARAGRAPH
                    yield _sse("token", {"text": _PARAGRAPH})
                out["text"] += piece
                out["round"] += piece
                yield _sse("token", {"text": piece})
            elif kind == "reasoning":
                yield _sse("reasoning", {"text": piece})
        try:
            output = message.output
        except Exception:  # noqa: BLE001 -- see below
            # A model call that failed and was asked again (a cut-off tool
            # call, agent.ToolJsonRetryMiddleware): its text isn't part of
            # the reply. Had the run itself failed, the stream raises next.
            out["text"], out["round"] = text_before, ""
            continue
        # Announced from the finished message, whose calls carry their whole
        # arguments. The streamed chunks don't: announcing on the first one,
        # as this used to, sent args of "{" and the UI showed "{" as the path.
        if first_piece is not None and output.id:
            out.setdefault("timings", {})[output.id] = round((last_piece - first_piece) * 1000)
        for call in output.tool_calls:
            call_id = call.get("id")
            if call_id and call_id not in seen_calls:
                seen_calls.add(call_id)
                yield _sse("activity", {"id": call_id, "tool": call.get("name"), "args": call.get("args") or {}})


def _message_key(message: Any) -> tuple[str, str] | None:
    """A message's identity across state updates (a tool result may have no id)."""
    if isinstance(message, ToolMessage):
        return ("tool", message.tool_call_id) if message.tool_call_id else None
    return ("msg", message.id) if message.id else None


def _turn_messages(produced: dict | None, kept: list[Any], prior: list[Any]) -> list[Any]:
    """This turn's messages for its trace: those still in the state (`kept`,
    which wins for any message changed since it streamed), after any that a
    summary took out of it mid-turn -- else their rounds' usage was lost (13
    rounds stored for ~170 tool calls)."""
    prior_keys = {_message_key(m) for m in prior}
    kept_keys = {_message_key(m) for m in kept}
    lost = [m for key, m in (produced or {}).items() if key not in prior_keys and key not in kept_keys]
    return lost + kept


def _sse(event: str, data: dict) -> str:
    """Formats one server-sent event."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _tool_progress(event: dict, drafts: dict[str, dict]) -> dict | None:
    """How far a tool call's arguments have streamed, if this event says.

    A model writing a file streams the whole file as the call's arguments,
    which can take a minute with nothing else to show -- it looks stuck.
    This turns those chunks into an occasional size report.

    Args:
        event: One raw event from a v3 message stream.
        drafts: Per call id, the arguments so far and the size last
            reported. Updated in place.

    Returns:
        `{id, tool, path, chars}` when there is something new to report --
        the path just became readable, or PROGRESS_EVERY_CHARS more arrived;
        None for every other event, and for chunks between reports.
    """
    if event.get("event") != "content-block-delta":
        return None
    delta = event.get("delta") or {}
    fields = delta.get("fields") if delta.get("type") == "block-delta" else None
    if not isinstance(fields, dict) or fields.get("type") != "tool_call_chunk":
        return None
    call_id = fields.get("id")
    if not call_id:
        return None

    draft = drafts.setdefault(call_id, {"args": "", "reported": -1, "path": None, "tool": None})
    draft["tool"] = fields.get("name") or draft["tool"]
    piece = fields.get("args") or ""
    # LM Studio sends the arguments so far on every chunk; other servers
    # send only the new part. Handle both.
    draft["args"] = piece if piece.startswith(draft["args"]) else draft["args"] + piece

    path = draft["path"]
    if path is None and (match := _PARTIAL_PATH.search(draft["args"])):
        try:  # it is a JSON string: undo its escapes
            path = json.loads(f'"{match.group(1)}"')
        except ValueError:
            path = match.group(1)
        draft["path"] = path
    chars = len(draft["args"])
    if path == draft.get("reported_path") and chars - draft["reported"] < PROGRESS_EVERY_CHARS:
        return None
    draft["reported"], draft["reported_path"] = chars, path
    return {"id": call_id, "tool": draft["tool"], "path": path, "chars": chars}


def _delta_of(event: dict) -> tuple[str | None, str]:
    """The streamed text in one raw message event, and which kind it is.

    Args:
        event: One event from iterating a v3 message stream.

    Returns:
        ("text", piece), ("reasoning", piece), or (None, "") for every other
        event -- tool-call chunks, block starts and finishes, usage.
    """
    if event.get("event") != "content-block-delta":
        return None, ""
    delta = event.get("delta")
    if not isinstance(delta, dict):
        # The older shape carries the block itself rather than a delta.
        block = event.get("content_block") or {}
        delta = {"type": f"{block.get('type')}-delta", **block}
    if delta.get("type") == "text-delta":
        return "text", delta.get("text") or ""
    if delta.get("type") == "reasoning-delta":
        return "reasoning", delta.get("reasoning") or ""
    return None, ""


async def _name_chat(thread_id: str, shown: str, text: str, spec: str,
                     after: asyncio.Task | None = None) -> tuple[str | None, dict | None, str]:
    """Has a model name the chat (titles.generate), once `after` -- its first
    reply -- is over. A name the user gave it meanwhile stays. Never raises."""
    if after is not None:
        await asyncio.wait([after])
    title, usage, used = await asyncio.to_thread(titles.generate, text, spec)
    try:
        if title and not await asyncio.to_thread(_replace_title, thread_id, shown, title):
            title = None
    except sqlite3.Error:
        logger.exception("Could not save the name of %s", thread_id)
        title = None
    return title, usage, used


def _still_to_name(conn: sqlite3.Connection, thread_id: str) -> str:
    """What to name a chat by that began with only a greeting and is still
    called titles.PLACEHOLDER, now that the user said more; "" for any other
    chat -- one a model or the user has named already."""
    row = conn.execute("SELECT title FROM sessions WHERE id = ?", (thread_id,)).fetchone()
    if row is None or row["title"] != titles.PLACEHOLDER:
        return ""
    turns = [(t["role"], t["text"]) for t in branches.path(conn, thread_id)]
    first = next((t for role, t in turns if role == "user" and t.strip()), "")
    return (titles.to_name(turns) or "") if titles.is_greeting(first) else ""


def _replace_title(thread_id: str, old: str | None, new: str) -> bool:
    """Puts `new` in place of `old`, unless the chat isn't called that any more."""
    with db.connect() as conn:
        return conn.execute("UPDATE sessions SET title = ? WHERE id = ? AND title IS ?", (new, thread_id, old)).rowcount > 0


async def _count_naming(thread_id: str, naming: asyncio.Task) -> None:
    _title, usage, spec = await naming
    if usage:
        await asyncio.to_thread(_record_naming, thread_id, usage, spec)


def _record_naming(thread_id: str, usage: dict, spec: str) -> None:
    call = meter_mod.priced(meter_mod.TITLE, spec, usage, usage.get("model_name"))
    db.record_chat_usage(thread_id, meter_mod.TITLE, usage.get("model_name") or config.split_model(spec)[1],
                         meter_mod.summarize([call]))


def _add_title_usage(usage: dict, title_usage: dict, spec: str) -> dict:
    """Folds the title call's tokens into a turn's usage.

    Args:
        usage: The turn's usage, as built by trace.build_trace.
        title_usage: `usage_metadata` from the title call.
        spec: The model that named the chat, whose rates price the
            extra tokens -- not the chat's model's.

    Returns:
        A new usage dict, with the call under `breakdown["title"]`.
        `context_tokens` is left alone -- titling is a separate
        conversation and does not make this thread any bigger.
    """
    call = meter_mod.priced(meter_mod.TITLE, spec, title_usage, title_usage.get("model_name"))
    # Which model it ran on, so the usage page counts it there and not
    # under the chat's model (stats._title_model).
    title_model = title_usage.get("model_name") or (config.split_model(spec)[1] if spec else None)

    merged = dict(usage)
    merged["input_tokens"] = (usage.get("input_tokens") or 0) + call.input_tokens
    merged["output_tokens"] = (usage.get("output_tokens") or 0) + call.output_tokens
    merged["total_tokens"] = merged["input_tokens"] + merged["output_tokens"]
    merged["cache_read"] = (usage.get("cache_read") or 0) + call.cache_read
    merged["cache_creation"] = (usage.get("cache_creation") or 0) + call.cache_creation
    turn_known = usage.get("cost_known", True) and usage.get("cost_usd") is not None
    if call.cost_usd is None:
        merged["cost_known"] = False
    else:
        merged["cost_usd"] = (usage.get("cost_usd") or 0.0) + call.cost_usd
        merged["cost_known"] = turn_known
    breakdown = dict(usage.get("breakdown") or {})
    breakdown[meter_mod.TITLE] = {**meter_mod.summarize([call])["breakdown"][meter_mod.TITLE], "model": title_model}
    merged["breakdown"] = breakdown
    return merged


def _start_mcp() -> None:
    try:
        mcp.registry.start(mcp.load_configs())
    except Exception:
        logger.exception("MCP connectors failed to start")


def _load_provider_sdks() -> None:
    """Imports the SDKs of the Claude and Gemini providers that are set up.

    They are left out of the start (see lazy.import_deepagents) because most
    runs use a local model; loading one takes seconds, which someone who does
    use it should not wait for on their first message.
    """
    try:
        wanted = {e.protocol for e in providers_mod.load_all() if e.enabled and e.is_configured()}
        for protocol, package in (("anthropic", "langchain_anthropic"), ("google_genai", "langchain_google_genai")):
            if protocol in wanted:
                importlib.import_module(package)
    except Exception:
        logger.exception("A provider's SDK could not be loaded")


def _restart_mcp() -> None:
    """Restarts the connectors so a changed setting takes effect."""
    try:
        mcp.registry.restart(mcp.load_configs())
    except Exception:
        logger.exception("MCP connectors failed to restart")


def _sqlite_shutdown_maintenance() -> None:
    try:
        with db.connect() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA optimize")
    except Exception:  # noqa: BLE001 -- best-effort shutdown maintenance
        pass


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Opens the checkpointer once, for the server's lifetime.

    The agent itself is built fresh per request (see chat_stream) so each
    request's filesystem tool can point at that request's own folder --
    building it is cheap (no I/O), unlike the checkpointer's connection.
    """
    db.connect().close()  # ensure the app's own tables exist before serving
    # The browser needs the API token (http_headers); the first page load
    # gets it, any other browser needs this link.
    logger.info("Open pos in another browser with %s", http_headers.startup_link(port=os.environ.get("POS_PORT", "8000")))
    st = await asyncio.to_thread(sandbox.status)
    if st.ok:
        logger.info("Shell sandbox: on (%s), network: %s.", st.level, st.network)
    elif st.enabled:
        logger.warning(
            "The shell sandbox is on but can't run: %s. %s",
            st.reason,
            "Commands are refused (POS_REQUIRE_SANDBOX)." if config.REQUIRE_SANDBOX else "Commands run unsandboxed.",
        )
    else:
        logger.info("Shell sandbox: off by default, as in Claude Code (%s).",
                    "a chat can turn it on" if st.available else st.reason)
    # Chats' shell /tmp folders nothing has used for a week.
    await asyncio.to_thread(sandbox.prune_tmp)
    with SqliteSaver.from_conn_string(str(db.DB_PATH)) as checkpointer:
        app.state.checkpointer = checkpointer
        # Servers start in the background so a slow or hanging one never
        # delays the app; their tools join chats once they are up.
        starting = asyncio.create_task(asyncio.to_thread(_start_mcp))
        app.state.mcp_starting = starting
        loading = asyncio.create_task(asyncio.to_thread(_load_provider_sdks))
        # The timer for scheduled tasks: needs the checkpointer, so it starts
        # here and stops before the checkpointer closes.
        await schedules.scheduler.start()
        try:
            yield
        finally:
            await asyncio.to_thread(routes_bubble.shutdown)
            await schedules.scheduler.stop()
            await starting
            await loading
            await asyncio.to_thread(bg_procs.manager.stop_all)
            await asyncio.to_thread(mcp.registry.stop)
            await asyncio.to_thread(plan_bridge.shutdown)
            app.state.checkpointer = None  # closed from here on
    await asyncio.to_thread(_sqlite_shutdown_maintenance)


logger = logging.getLogger(__name__)

app = FastAPI(lifespan=lifespan)

# The built UI. `npm run build:app` in frontend/ writes Vite's build
# export here and it is committed, so running this server is the whole app:
# no Node, nothing to build, one port.
STATIC_DIR = Path(__file__).resolve().parent / "static"

http_headers.add_host_guard(app, STATIC_DIR)
http_headers.add_security_headers(app)
app.include_router(routes_files.router)
app.include_router(routes_mcp.router)
app.include_router(routes_features.router)
app.include_router(routes_diff.router)
app.include_router(routes_providers.router)
app.include_router(routes_schedules.router)
app.include_router(routes_commands.router)
app.include_router(routes_projects.router)
app.include_router(routes_search.router)
app.include_router(routes_system.router)
app.include_router(routes_voice.router)
app.include_router(routes_voice_session.router)
app.include_router(routes_hf.router)
app.include_router(routes_tts.router)
app.include_router(routes_bubble.router)

# Path operations are matched first; these files only answer what no route
# claimed, and `fallback` hands unknown paths to index.html for the client
# router. check_dir=False so a checkout with no build still starts and
# serves the API.
app.frontend("/", directory=str(STATIC_DIR), fallback="index.html", check_dir=False)


@app.post("/chat/stream")
async def chat_stream(body: ChatBody):
    """Streams one reply as server-sent events."""
    text = body.message.strip()
    if not text and not body.images and not body.attachments and body.resume is None:
        raise HTTPException(status_code=422, detail="message is empty")
    if body.resume is not None and body.thread_id is None:
        raise HTTPException(status_code=422, detail="resume needs the chat's thread_id")
    if body.edit_of is not None and (body.thread_id is None or body.resume is not None):
        raise HTTPException(status_code=422, detail="edit_of needs the chat's thread_id, and no resume")
    return StreamingResponse(run_turn(body), media_type="text/event-stream")


@dataclasses.dataclass
class Unattended:
    """How a turn runs with nobody watching: a scheduled task (schedules.py).

    Attributes:
        mode: The permission mode, kept for every resume.
        allow_browser: Whether the browser connector's tools are offered.
        decisions: The answers to the approval the last run stopped at, one
            per waiting call, each {"type": "approve"} or {"type": "reject",
            "message": ...}.
    """

    mode: str
    allow_browser: bool = False
    decisions: list[dict] | None = None
    # The spending limit, in tokens (input + output, every model call),
    # counted across all of a run's rounds. Reaching it stops the run as
    # the Stop button does; `over_limit` then says why.
    token_limit: int | None = None
    used_tokens: int = 0
    over_limit: bool = False
    # What those calls cost -- the same calls the chat's turns record (see
    # meter.py), stopped and failed ones included. `cost_known` is False
    # once any call had no known price.
    cost_usd: float = 0.0
    cost_known: bool = True
    # Called after each model call, so the run's row is up to date even if
    # pos stops before the run ends (the daily limit counts it).
    on_usage: Any = None


def _limit_listener(unattended: Unattended, stop: threading.Event):
    """Counts each model call for an unattended run, and asks the run to
    stop once its limit is reached (_StopHandler does the stopping: no new
    model call or tool starts after that)."""

    def on_call(call: meter_mod.Call) -> None:
        u = unattended
        u.used_tokens += call.tokens
        if call.cost_usd is None:
            u.cost_known = False
        else:
            u.cost_usd += call.cost_usd
        if u.token_limit is not None and u.used_tokens >= u.token_limit:
            u.over_limit = True
            stop.set()
        if u.on_usage is not None:
            u.on_usage(u)

    return on_call


def _metered(usage: dict, measured: dict) -> dict:
    """A turn's usage with the meter's totals in place of the trace's.

    The trace only sees replies that reached the chat; the meter sees every
    call (compaction, retries, stopped rounds). Its totals win; the trace's
    rounds, context size and cache flags stay as they are. A meter that saw
    nothing (no call started) leaves the trace's figures alone.
    """
    if not measured.get("calls"):
        return usage
    out = dict(usage)
    trace_reasoning = out.get("reasoning_tokens") or 0
    for key in ("input_tokens", "output_tokens", "total_tokens", "cache_read", "cache_creation",
                "reasoning_tokens", "cost_usd", "cost_known", "estimated", "breakdown"):
        out[key] = measured[key]
    if not out.get("reasoning_tokens") and trace_reasoning:
        out["reasoning_tokens"] = trace_reasoning
    out["calls"] = measured["calls"]
    return out


def _turn_event(conn: Any, thread_id: str, turn_id: int) -> dict:
    """The `turn` event: the user's message as stored, and whether Edit and
    Retry will work on it (branches.edit_refusal) -- so the button shows
    only when the server will take the edit."""
    row = branches.turn(conn, thread_id, turn_id)
    return {"id": turn_id, "versions": branches.versions(conn, row), "can_edit": branches.can_fork(row)}


def _stored_turn_event(thread_id: str, turn_id: int) -> dict | None:
    """_turn_event, or None when the turn is gone (the chat was deleted meanwhile)."""
    conn = db.connect()
    try:
        if branches.turn(conn, thread_id, turn_id) is None:
            return None
        return _turn_event(conn, thread_id, turn_id)
    finally:
        conn.close()


def _folder_trusted(folder: str | None) -> bool:
    """Whether a Code-mode run may treat `folder` as trusted (its own seam, so
    tests can trust their temp folders without touching the trust store)."""
    return folders.is_trusted(folder)


async def run_turn(body: ChatBody, unattended: Unattended | None = None) -> AsyncIterator[str]:
    """Runs one turn of a chat and yields it as server-sent events (_run_turn).

    As the turn ends (just before done or error), the user's message is
    announced again: a new chat's first message only gets the checkpoint an edit
    starts from when its reply has run, so it can be edited only then --
    and never, if the reply was refused before it started.
    """
    turn_id: int | None = None
    thread_id: str | None = None
    # aclosing: a browser that leaves closes this generator, and that must
    # reach the inner one at once -- its `finally` is what stops the run.
    async with aclosing(_run_turn(body, unattended)) as events:
        async for chunk in events:
            # Just before the end (done or error), which stays the last word:
            # by then the turn is saved with what an edit needs.
            if turn_id is not None and thread_id and chunk.startswith(("event: done\n", "event: error\n")):
                stored = await asyncio.to_thread(_stored_turn_event, thread_id, turn_id)
                if stored is not None:
                    yield _sse("turn", stored)
                turn_id = None
            yield chunk
            if chunk.startswith("event: session\n"):
                thread_id = json.loads(chunk.split("data: ", 1)[1])["id"]
            elif chunk.startswith("event: turn\n"):
                turn_id = json.loads(chunk.split("data: ", 1)[1])["id"]


async def _run_turn(body: ChatBody, unattended: Unattended | None = None) -> AsyncIterator[str]:
    """Runs one turn of a chat and yields it as server-sent events.

    The core of POST /chat/stream, shared with scheduled tasks so they take
    the very same path -- snapshots, branches, cost, trace -- without a
    browser. `body` is assumed valid (chat_stream checks it).
    """
    text = body.message.strip()
    thread_id = body.thread_id or str(uuid.uuid4())
    is_chat_mode = bool(body.chat_mode and not body.folder)
    root_dir: str | None = None
    if not is_chat_mode:
        root_dir = body.folder
        # The agent can write, delete and run commands, so it only ever runs
        # in the folder the user chose. A missing folder is refused -- never
        # swapped for a default, which once meant the whole home folder.
        try:
            folders.require_folder(body.folder)
        except folders.FolderError as e:
            yield _sse("error", {"message": e.message, "code": e.code})
            return

    yield _sse("session", {"id": thread_id})

    # No point calling a provider we know isn't set up; say what to fix
    # rather than letting the SDK fail obscurely. Checked per model,
    # since POS_MODELS may name one whose keys are absent.
    unusable = config.model_error(body.model or config.MODEL_NAME)
    if unusable:
        yield _sse("error", {"message": unusable})
        return

    # Never removed from _LOCKS: a waiter woken by release must find the
    # same lock a newer request gets, or both could start.
    lock = _LOCKS.setdefault(thread_id, asyncio.Lock())
    await lock.acquire()
    locked = True
    conn = None
    stream_exec: StreamExecutor | None = None
    feed = _Feed()
    naming: asyncio.Task | None = None  # a model finding the chat's name
    try:
        conn = db.connect()
        # One run per thread at a time. A reply still finishing (its
        # browser may have left) is stopped and saved first, so two runs
        # never write one thread.
        previous = _RUNS.get(thread_id)
        if previous is not None:
            await _wait_for_run(previous)

        stored = conn.execute("SELECT folder FROM sessions WHERE id = ?", (thread_id,)).fetchone()
        new_session = stored is None and body.resume is None
        provisional = ""
        if new_session:
            # Its first message, until a model has named it (below). Only a
            # greeting: a plain placeholder, until a later message says more.
            provisional = titles.PLACEHOLDER if titles.is_greeting(text) else titles.from_message(text)
            conn.execute(
                "INSERT INTO sessions (id, folder, title, sandbox_level, desktop) VALUES (?, ?, ?, ?, ?)",
                (thread_id, None if is_chat_mode else body.folder, provisional, body.sandbox_level,
                 int(is_chat_mode and body.desktop_mode)),
            )
            stats.refresh(conn, thread_id)
            conn.commit()
            if not is_chat_mode and body.folder:
                await asyncio.to_thread(
                    hooks.run_hooks,
                    "SessionStart",
                    {"event": "SessionStart", "thread_id": thread_id, "folder": body.folder},
                    folder=body.folder,
                    trusted=not body.restricted,
                )
        elif stored is not None:
            if (stored["folder"] is None) != is_chat_mode:
                if stored["folder"] is None:
                    yield _sse("error", {"message": "This is a general chat with no project folder. Start a new Code chat to work in a folder."})
                else:
                    yield _sse("error", {"message": f"This chat belongs to folder {stored['folder']}. Start a new Chat to run without a folder."})
                return
            # A chat stays in the folder it was made in: its snapshots, undo
            # and history all point there. A message naming another folder
            # (one picked after the chat began) is refused, never run there.
            if stored["folder"] and not _same_folder(stored["folder"], body.folder):
                yield _sse("error", {"message": f"This chat belongs to another folder ({stored['folder']}). Start a new chat to work in {body.folder}."})
                return
            if is_chat_mode and body.desktop_mode:  # one from before chats were marked
                conn.execute("UPDATE sessions SET desktop = 1 WHERE id = ?", (thread_id,))
            if body.sandbox_level:
                conn.execute("UPDATE sessions SET sandbox_level = ? WHERE id = ?", (body.sandbox_level, thread_id))
                conn.commit()
        if is_chat_mode:
            root_dir = folders.chat_scratch_dir(thread_id)
        level_row = conn.execute("SELECT sandbox_level FROM sessions WHERE id = ?", (thread_id,)).fetchone()
        chat_level = body.sandbox_level or (level_row["sandbox_level"] if level_row else None)
        # Where in the chat's tree this run goes: after the branch on show,
        # or -- an edit or retry -- beside the message it replaces.
        head_row = branches.head(conn, thread_id)
        parent_id = head_row["id"] if head_row else None
        # A user turn at the head is a message whose reply never started (a
        # check below refused it): go on from where that message began, not
        # from the newest checkpoint, which may be another branch's.
        fork_from = branches.resume_point(conn, head_row)
        if body.edit_of is not None:
            old = branches.turn(conn, thread_id, body.edit_of)
            refusal = branches.edit_refusal(old) if old is not None else "That message isn't in this chat."
            if refusal:
                yield _sse("error", {"message": refusal})
                return
            # The files are put back in the folder this chat was made in,
            # never one the request names: restoring a snapshot overwrites
            # the folder's files.
            stored = conn.execute("SELECT folder FROM sessions WHERE id = ?", (thread_id,)).fetchone()
            chat_folder = stored["folder"] if stored else None
            if is_chat_mode and chat_folder is None:
                parent_id, fork_from = old["parent_id"], old["base_checkpoint"]
            else:
                if not _same_folder(chat_folder, body.folder):
                    yield _sse("error", {"message": f"This chat belongs to another folder ({chat_folder}). Open that folder to edit its messages."})
                    return
                try:
                    folders.require_folder(chat_folder)
                except folders.FolderError as e:
                    yield _sse("error", {"message": e.message, "code": e.code})
                    return
                parent_id, fork_from = old["parent_id"], old["base_checkpoint"]
                # The files go back too, as the conversation does -- after
                # saving how this branch left them, so switching back to it
                # brings them back.
                try:
                    if head_row is not None:
                        left = await asyncio.to_thread(snapshots.take, chat_folder, thread_id)
                        conn.execute("UPDATE turns SET end_snapshot = ? WHERE id = ?", (left, head_row["id"]))
                        conn.commit()
                    before = branches.snapshot_before(conn, old)
                    if before:
                        await asyncio.to_thread(snapshots.restore, chat_folder, thread_id, before)
                except snapshots.SnapshotError as e:
                    logger.warning("Files not put back for the edit in %s: %s", thread_id, e)
        user_turn_id: int | None = None
        # Where an edit or retry of the new user turn starts again from,
        # stored with it now (refined once the run reads its state), so a
        # check below that refuses the message doesn't leave it without one.
        base_now = fork_from
        if base_now is None and ((body.resume is not None and body.resume.plan) or text or body.images):
            checkpointer = getattr(app.state, "checkpointer", None)
            newest = (
                await asyncio.to_thread(checkpointer.get_tuple, {"configurable": {"thread_id": thread_id}})
                if checkpointer is not None
                else None
            )
            base_now = newest.config["configurable"].get("checkpoint_id") if newest else None
        if body.resume is not None and body.resume.plan:
            # The plan card's answer is the user's turn: the build (or
            # the revision) after it is its own exchange in the chat.
            answer = {"approve_auto": "Build it (Auto)", "approve_manual": "Build it (ask each step)"}.get(
                body.resume.plan, f"Keep planning: {body.resume.feedback}".strip())
            user_turn_id = parent_id = branches.add(conn, thread_id, "user", answer, parent_id, base_checkpoint=base_now)
            conn.commit()
        if text or body.images or body.attachments:
            saved_attachments: list[dict[str, Any]] = []
            for a in body.attachments:
                try:
                    saved_attachments.append(_validate_thread_attachment(thread_id, a))
                except ValueError as e:
                    yield _sse("error", {"message": str(e)})
                    return
            for im in body.images:
                try:
                    saved = _save_thread_attachment(thread_id, im.name or "image.png", im.mime, im.data)
                    saved_attachments.append(saved)
                except ValueError as e:
                    logger.warning("Could not save image attachment for %s: %s", thread_id, e)
            shown = text if (text or saved_attachments) else "\n".join(f"[image: {im.name}]" for im in body.images)
            user_turn_id = parent_id = branches.add(
                conn,
                thread_id,
                "user",
                shown,
                parent_id,
                base_checkpoint=base_now,
                attachments_json=json.dumps(saved_attachments) if saved_attachments else None,
            )
            conn.commit()
        if user_turn_id is not None:
            yield _sse("turn", _turn_event(conn, thread_id, user_turn_id))

        name_spec = body.model or config.MODEL_NAME
        # What the chat is named by, and the name that it replaces.
        name_by, unnamed = (text, provisional) if new_session and provisional != titles.PLACEHOLDER else ("", "")
        if not new_session and text and not titles.is_greeting(text):
            name_by, unnamed = _still_to_name(conn, thread_id), titles.PLACEHOLDER

        def name_it(after: asyncio.Task | None = None) -> None:
            nonlocal naming
            naming = asyncio.create_task(_name_chat(thread_id, unnamed, name_by, name_spec, after))
            _BACKGROUND.add(naming)
            naming.add_done_callback(_BACKGROUND.discard)

            def tell(task: asyncio.Task) -> None:
                if not feed.ended and task.result()[0]:
                    feed.add(_sse("title", {"title": task.result()[0], "usage": None}))

            naming.add_done_callback(tell)

        name_after = bool(name_by) and titles.is_local(config.TITLE_MODEL or name_spec)
        if name_by and not name_after:
            name_it()

        # Checked again here: waiting on a previous run can take seconds,
        # and a folder deleted meanwhile would be half-recreated by the
        # agent's first file write. (A deletion during the run itself
        # still can't send the agent anywhere else.)
        if not is_chat_mode:
            try:
                folders.require_folder(body.folder)
            except folders.FolderError as e:
                yield _sse("error", {"message": e.message, "code": e.code})
                return
        model_spec = body.model or config.MODEL_NAME
        # Once per turn: for LM Studio it is a request to the server.
        model_info = await asyncio.to_thread(models_mod.lookup, *config.split_model(model_spec))
        # A model that can't see gets the images as text when Settings → General says how to read them.
        image_texts: list[str] | None = None
        if body.images and not model_info.vision:
            reader = image_reader.reader_from(mcp.load_settings())
            if reader is None:
                yield _sse("error", {"message": f"{model_spec} can't see images. Pick a vision model (e.g. Qwen 3.5 4B) "
                                     "to send images, or have them read as text in Settings → General."})
                return
            image_texts = [
                await asyncio.to_thread(image_reader.read_image, reader, base64.b64decode(im.data), im.mime, im.name or "image")
                for im in body.images
            ]
        # Approving a plan picks the mode the build runs in.
        permission_mode = modes.normalize(body.permission_mode)
        if unattended is not None:
            permission_mode = unattended.mode
        elif body.resume is not None and body.resume.plan in ("approve_auto", "approve_manual"):
            permission_mode = "auto" if body.resume.plan == "approve_auto" else "default"
        # An approval card is waiting. The run resumes by re-checking which
        # of the model's calls need asking -- under a mode switched meanwhile
        # the answer could differ, and the user's answer would be dropped (a
        # rejected delete would run). So those calls get the same answer as
        # before; every later call is checked under the chat's own mode. (It
        # used to be "manual" for the whole resumed run: after one approval,
        # every harmless command asked again.)
        recheck = None
        if unattended is None and thread_id and body.edit_of is None:
            recheck = await asyncio.to_thread(_pending_calls, thread_id)
        # Trust is decided here, not by the client: a request that leaves
        # `restricted` out (an older tab, a trust check still loading, a
        # script) must not run an untrusted folder as trusted. Scheduled
        # runs keep what the user set up when creating them.
        restricted = (
            not is_chat_mode
            and unattended is None
            and (body.restricted or not await asyncio.to_thread(_folder_trusted, body.folder))
        )
        if restricted:
            # An untrusted folder runs in Manual: its files can't be what decides.
            if permission_mode in ("auto", "bypassPermissions", "acceptEdits"):
                permission_mode = "default"
            # An untrusted folder's commands always run sandboxed (no host
            # added: its settings can't open any).
            chat_level = "on"
        if is_chat_mode and not body.desktop_mode:
            # Pure Chat mode only allows Manual ("default") or Auto ("auto").
            if permission_mode not in ("default", "auto"):
                permission_mode = "default"
        if body.desktop_mode and permission_mode == "bypassPermissions":
            # Desktop mode never runs with bypassPermissions (matches routes_bubble.py).
            permission_mode = "auto"
        project_ctx = ""
        if is_chat_mode:
            try:
                if body.project_id:
                    await asyncio.to_thread(projects_mod.assign_session, thread_id, body.project_id)
                proj = await asyncio.to_thread(
                    lambda: projects_mod.get_project(body.project_id) if body.project_id else projects_mod.get_session_project(thread_id)
                )
                if proj:
                    project_ctx = await asyncio.to_thread(projects_mod.build_project_context, proj["id"])
            except (LookupError, ValueError):
                # The project was deleted (maybe in another tab) or the id is
                # bad: the chat goes on without it instead of failing on
                # every message.
                with suppress(LookupError, ValueError):
                    await asyncio.to_thread(projects_mod.assign_session, thread_id, None)
                project_ctx = ""
        # "Always allow in this chat", saved so it survives a restart.
        always_allowed = await asyncio.to_thread(db.allowed_tools, thread_id)
        always_allowed |= desktop_guard.allowed_from_the_start(permission_mode, body.desktop_mode and unattended is None, os.environ)
        # Before the agent: its shell commands watch this too, so Stop
        # kills one that is running instead of waiting for it.
        stop = threading.Event()
        if body.desktop_mode and unattended is None and (desktop_guard.PREFIX + "desktop_do") in always_allowed:
            stream_exec = StreamExecutor(
                lambda app_name, line: mcp.registry.call_internal(
                    "desktop", "desktop_step", {"app": app_name, "step": line}
                ),
                stop=stop,
            )
        voice_extra = project_ctx
        if body.voice:
            voice_extra = f"{project_ctx}\n\n{prompt.VOICE_PROMPT}" if project_ctx else prompt.VOICE_PROMPT
        provider_name = config.split_model(model_spec)[0]
        if body.reasoning_effort:
            send_effort = models_mod.effort_to_send(provider_name, model_info, body.reasoning_effort)
        elif body.voice and voice_settings.load().get("fast_answers", True):
            send_effort = models_mod.lowest_effort(provider_name, model_info)
        else:
            send_effort = None
        build_kwargs: dict[str, Any] = {}
        if stream_exec is not None:
            params = inspect.signature(agent_mod.build_agent).parameters
            if "stream_exec" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
                build_kwargs["stream_exec"] = stream_exec
        try:
            # If initial MCP startup is still in flight right after boot, wait
            # briefly so Turn 1 gets the same stable tool list as Turn 2.
            mcp_starting = getattr(app.state, "mcp_starting", None)
            if mcp_starting is not None and not mcp_starting.done():
                await asyncio.to_thread(mcp.registry.wait_ready, 2.5)
            # Off the event loop, like every other slow step here: a
            # blocked loop can't even read a /chat/stop request.
            agent = await asyncio.to_thread(
                agent_mod.build_agent,
                app.state.checkpointer,
                root_dir=root_dir,
                model_name=body.model,
                # The chat, for plan mode's docs; the prompt-cache key is
                # left to build_agent, which shares it between chats.
                thread_id=thread_id,
                always_allow=always_allowed,
                permission_mode=permission_mode,
                recheck=recheck,
                vision=model_info.vision,
                stop=stop,
                # A chat can set up scheduled tasks (always with a yes); a
                # scheduled run can't start more of itself.
                extra_tools=(
                    [schedules.make_schedule_tool(root_dir, model_spec, body.reasoning_effort)]
                    if unattended is None and permission_mode != "plan"
                    else None
                ),
                allow_browser=unattended.allow_browser if unattended is not None else True,
                allow_desktop=unattended is None,  # never with nobody watching
                chat_mode=is_chat_mode,
                desktop_mode=body.desktop_mode and unattended is None,
                sandbox_level=chat_level,
                trusted=not restricted,
                extra_instructions=voice_extra,
                # Only a level this model has, in its provider's words; a
                # model without thinking, or a level saved under another
                # model, gets nothing and so its own default.
                reasoning_effort=send_effort,
                **build_kwargs,
            )
        except Exception as e:  # noqa: BLE001 -- a bad key fails here, before any call
            yield _sse("error", {"message": errors.explain(e, model_spec)})
            return
        cfg = {"configurable": {"thread_id": thread_id}}
        # The run starts from the branch on show. Named only when that
        # isn't the newest checkpoint: LangGraph forks from a named one,
        # and otherwise carries on from the newest -- maybe another branch.
        latest = await asyncio.to_thread(app.state.checkpointer.get_tuple, cfg)
        latest_id = latest.config["configurable"].get("checkpoint_id") if latest else None
        run_cfg = (
            {"configurable": {"thread_id": thread_id, "checkpoint_id": fork_from}}
            if fork_from and fork_from != latest_id
            else cfg
        )
        # Messages the thread already had, so we can tell which ones
        # THIS call adds (see the backend design discussion: a fresh
        # thread's state is `{}`, not a "messages": [] key).
        state = await asyncio.to_thread(agent.get_state, run_cfg)
        if user_turn_id is not None:
            # Where an edit or retry of this message starts again from.
            base = (getattr(state, "config", None) or {}).get("configurable", {}).get("checkpoint_id")
            await asyncio.to_thread(_set_turn, user_turn_id, base_checkpoint=base)
        prior_messages = state.values.get("messages", [])
        prior_ids = {m.id for m in prior_messages}
        waiting = state.interrupts[0].value if state.interrupts else None
        if body.edit_of is not None:
            waiting = None  # an edit starts afresh; what the old branch waited on stays there
        plan_waiting = _plan_waiting(waiting)
        pending = [] if plan_waiting or not waiting else waiting["action_requests"]
        # Whether this run answers an approval card with no (a Reject, or a
        # new message sent instead): kept with the reply, for the usage page.
        rejected = False
        if body.resume is not None and body.resume.plan and not plan_waiting:
            yield _sse("error", {"message": "No plan in this chat is waiting for an answer."})
            return
        if body.resume is not None and not body.resume.plan and not pending:
            yield _sse("error", {"message": "Nothing in this chat is waiting for approval."})
            return

        # @-mentions become real paths for the tools, with small files
        # attached. The transcript keeps what was typed (stored above).
        if body.resume is not None and body.resume.plan:
            if body.resume.plan != "revise":
                start: str | None = None
                try:
                    start = await asyncio.to_thread(snapshots.take, root_dir, thread_id)
                except snapshots.SnapshotError as e:
                    logger.warning("No snapshot for %s: %s", thread_id, e)
                await asyncio.to_thread(features.update, plan_waiting["feature_id"], status="building", start_snapshot=start)
            agent_input = Command(resume={"plan": body.resume.plan, "feedback": body.resume.feedback})
        elif plan_waiting:
            # A new message while a plan waits: it is what to change.
            agent_input = Command(resume={"plan": "revise", "feedback": text})
        elif body.resume is not None:
            if body.resume.decision == "approve":
                # A site the user let the agent fetch from: Auto mode may
                # fetch from it again in this chat (agent._URL_TOOLS).
                for action in pending:
                    for host in agent_mod.approved_hosts(action["name"], action.get("args") or {}):
                        await asyncio.to_thread(db.allow_tool, thread_id, f"host:{host}")
                        always_allowed.add(f"host:{host}")
            if body.resume.always and body.resume.decision == "approve":
                for name in {a["name"] for a in pending}:
                    # Never for an unsandboxed shell: each command is shown.
                    if name == "execute" and not sandbox.status().ok:
                        continue
                    if name in agent_mod.ALWAYS_ASK:  # asks every time, by design
                        continue
                    await asyncio.to_thread(db.allow_tool, thread_id, name)
                    always_allowed.add(name)
            decisions = [{"type": body.resume.decision}] * len(pending)
            if unattended is not None and unattended.decisions is not None:
                decisions = unattended.decisions
            rejected = any(d.get("type") == "reject" for d in decisions)
            agent_input: Any = Command(resume={"decisions": decisions})
        elif pending:
            # A new message while an approval waits: decline what was
            # waiting, passing the message on as the user's reason.
            rejected = True
            agent_input = Command(resume={"decisions": [{"type": "reject", "message": text}] * len(pending)})
        else:
            agent_text = await asyncio.to_thread(files.expand_mentions, root_dir, text) if root_dir else text
            if image_texts is not None:
                agent_input = {"messages": [{"role": "user", "content": "\n\n".join([agent_text, *image_texts])}]}
            elif body.images:
                # LangChain's standard blocks: the text, then each image.
                agent_input = {"messages": [{"role": "user", "content": [
                    {"type": "text", "text": agent_text},
                    *({"type": "image", "base64": im.data, "mime_type": im.mime} for im in body.images),
                ]}]}
            else:
                agent_input = {"messages": [{"role": "user", "content": agent_text}]}
        # The folder as it was before this turn, so the turn can be undone.
        # Best effort: a folder git can't snapshot just has no undo.
        # Not for an approval answer: that continues the turn whose
        # snapshot was already taken.
        snapshot: str | None = None
        if body.resume is None:
            try:
                snapshot = await asyncio.to_thread(snapshots.take, root_dir, thread_id)
            except snapshots.SnapshotError as e:
                logger.warning("No snapshot for %s: %s", thread_id, e)
        # Every model call of the run, priced -- the turn's tokens and cost.
        meter = meter_mod.UsageMeter(
            model_spec, on_call=_limit_listener(unattended, stop) if unattended is not None else None
        )
        try:
            stream = agent.stream_events(
                agent_input,
                version="v3",
                # The meter after the stop handler: a call that handler
                # refuses to start never started (see UsageMeter).
                config={**run_cfg, "callbacks": [_StopHandler(stop), meter]},
            )
        except Exception as e:  # noqa: BLE001 -- reported as an error event
            yield _sse("error", {"message": errors.explain(e, model_spec)})
            return

        # The worker thread runs the stream and hands each event to a
        # feed, so the event loop stays free -- for /chat/stop above all.
        loop = asyncio.get_running_loop()
        out = {"text": "", "round": ""}
        # Results already in the thread belong to earlier turns; without
        # this every turn re-announced the last one's tool results.
        seen_results = {m.tool_call_id for m in prior_messages if isinstance(m, ToolMessage)}
        failure: list[BaseException] = []

        def produce() -> None:
            try:
                for chunk in _stream_turn(stream, stop, seen_results, out, stream_exec=stream_exec):
                    loop.call_soon_threadsafe(feed.add, chunk)
            except Exception as e:  # noqa: BLE001 -- reported as an error event
                if _caused_by_stop(e):
                    out["stopped"] = "yes"
                else:
                    failure.append(e)
            finally:
                # abort() must run on the thread that iterates the stream;
                # it closes the graph, cancelling the in-flight model call.
                if out.get("stopped"):
                    stream.abort()
                if stream_exec is not None:
                    stream_exec.close()
                loop.call_soon_threadsafe(feed.add, None)

        async def finish() -> dict:
            """Waits for the run, then saves the turn. Independent of the
            browser: a reply cut short by a reload or a closed tab is still
            stored, with its usage, as the checkpoint already holds it.
            Never raises: a failure comes back as {"error": ...}, so it
            can't surface in whichever request waits on this run next."""
            try:
                return await save_turn()
            except Exception as e:  # noqa: BLE001 -- reported, not raised
                logger.exception("Saving the turn for %s failed", thread_id)
                return {"error": errors.explain(e, model_spec)}

        async def save_turn() -> dict:
            await run.worker
            # A call the run was torn down in the middle of is still billed.
            meter.finish()
            # A failed run is still stored, as an "error" reply: the branch
            # must move past it to the checkpoints it did write (a tool it
            # ran after an approval), or the next message would start from
            # before them and the answered approval card would come back.
            error = errors.explain(failure[0], model_spec) if failure else None
            stopped = bool(out.get("stopped")) and not error
            # Whether the run wrote a checkpoint of its own. If not (stopped
            # or failed at once), the newest one is still whatever it was
            # before -- maybe another branch's -- so read, and add to, the
            # point this run started from instead.
            newest = await asyncio.to_thread(app.state.checkpointer.get_tuple, cfg)
            wrote = newest is not None and newest.config["configurable"].get("checkpoint_id") != latest_id
            here = cfg if wrote else run_cfg
            if stopped and out.get("round"):
                # The round that was cut off never reached the checkpoint, so
                # the model would not know what it had said -- ask "what was
                # that about?" and it starts again from scratch. Keep the
                # partial reply in the thread, as Claude Code and Codex do.
                # Marked as cut off, so the model doesn't take it as finished
                # and carry on as if it had said all it meant to.
                partial = out["round"].rstrip() + "\n\n[The user stopped this reply here.]"
                await asyncio.to_thread(
                    agent.update_state, here, {"messages": [AIMessage(content=partial)]}, as_node="model"
                )
                here = cfg  # that write is now the newest checkpoint
            # From the checkpoint, which holds every finished step -- also
            # for a run that was stopped or paused for approval.
            after = await asyncio.to_thread(agent.get_state, here)
            # By id, not position: summarization replaces earlier messages,
            # so the list can be shorter than before this turn.
            payload = trace_mod.build_trace(
                _turn_messages(
                    out.get("produced"),
                    [m for m in after.values.get("messages", []) if m.id not in prior_ids],
                    prior_messages,
                ),
                reasoning_effort=body.reasoning_effort.lower(),
                model_spec=model_spec,
                timings=out.get("timings"),
            )
            payload["usage"] = _metered(payload["usage"], meter.summary())
            payload["text"] = out["text"]
            # How long the browser waited for the model's first token (of
            # thinking, a tool call or text), and for all of it. On a local
            # model the first number shows whether the prompt cache was hit
            # (~0.2 s) or the prompt re-read (seconds).
            first = out.get("first_token_at")
            payload["usage"]["ttft_ms"] = round((first - started) * 1000) if first else None
            payload["usage"]["total_ms"] = round((time.monotonic() - started) * 1000)
            if body.voice_timing and isinstance(body.voice_timing.get("speech_end_to_send_ms"), (int, float)):
                payload["usage"]["voice_turn_ms"] = round(float(body.voice_timing["speech_end_to_send_ms"]))
            payload["usage"]["snapshot"] = snapshot
            if rejected:
                payload["usage"]["rejected_approval"] = True
            if stopped:
                payload["finish_reason"] = "stopped"
            # A failed run's reply is just "error": whatever card the state
            # it started from showed is the GET /sessions reload's to bring back.
            if error:
                payload["finish_reason"] = "error"
            plan_asked = _plan_waiting(after.interrupts[0].value) if after.interrupts and not error else None
            if plan_asked:
                feature = await asyncio.to_thread(features.get, plan_asked["feature_id"])
                payload["finish_reason"] = "plan"
                payload["plan"] = {"feature_id": plan_asked["feature_id"], "title": feature.title if feature else ""}
            elif after.interrupts and not error:
                asked = after.interrupts[0].value["action_requests"]
                payload["finish_reason"] = "approval"
                payload["approval"] = {
                    "tool": asked[0]["name"],
                    "args": asked[0]["args"],
                    "count": len(asked),
                    # Every call the one answer covers, so the user sees all.
                    "items": [{"tool": a["name"], "args": a["args"]} for a in asked],
                }
            save = db.connect()
            try:
                end = (getattr(after, "config", None) or {}).get("configurable", {}).get("checkpoint_id")
                reply_turn["id"] = branches.add(
                    save,
                    thread_id,
                    "assistant",
                    payload["text"],
                    parent_id,
                    model=payload["model"],
                    finish_reason=payload["finish_reason"],
                    reasoning_effort=payload["reasoning_effort"],
                    usage_json=json.dumps(payload["usage"]),
                    tool_calls_json=json.dumps(payload["tool_calls"]),
                    end_checkpoint=end,
                )
                if user_turn_id is not None and not (getattr(state, "config", None) or {}).get("configurable", {}).get("checkpoint_id"):
                    # A new chat started from nothing: its first message
                    # forks from the thread's very first checkpoint.
                    first = list(app.state.checkpointer.list(cfg))
                    if first:
                        save.execute(
                            "UPDATE turns SET base_checkpoint = ? WHERE id = ?",
                            (first[-1].config["configurable"]["checkpoint_id"], user_turn_id),
                        )
                stats.refresh(save, thread_id)
                save.commit()
            finally:
                save.close()
            # Stored, but still reported to the browser as the error it was.
            return {"error": error} if error else payload

        started = time.monotonic()
        # The reply's turn id, once saved: the title's usage goes on exactly
        # that turn, whatever was written to the chat since.
        reply_turn: dict[str, int] = {}
        run = _Run(stop=stop, worker=loop.run_in_executor(None, produce), feed=feed)
        run.finished = loop.create_task(finish())
        _BACKGROUND.add(run.finished)
        _RUNS[thread_id] = run

        def forget(task: asyncio.Task) -> None:
            _BACKGROUND.discard(task)
            if _RUNS.get(thread_id) is run:
                _RUNS.pop(thread_id, None)

        run.finished.add_done_callback(forget)
        if name_after:
            # The one model there is: naming the chat beside its reply would
            # slow the reply down.
            name_it(run.finished)
        # The run is registered; the next request for this chat may now
        # take the lock and will wait for this run through _RUNS.
        lock.release()
        locked = False

        try:
            async for chunk in feed.read():
                yield chunk
        finally:
            # The browser went away mid-reply (closed tab, new chat):
            # unless the bubble shows it too, nobody is listening, so stop
            # generating. `finish` still saves what was produced.
            run.left()
        result = await asyncio.shield(run.finished)
        if "error" in result:
            yield _sse("error", {"message": result["error"]})
            return
        payload = result
        yield _sse("done", payload)

        if naming is not None:
            title, title_usage, title_spec = await asyncio.shield(naming)
            # Naming is a real billed request. Its tokens are folded into
            # the first reply and sent along for the UI to add -- otherwise
            # the app's totals sit one call below the provider's on every
            # new chat. By that turn's id: the chat's lock is released by
            # now, and the newest turn may already be the next message's.
            merged = None
            if title_usage and reply_turn.get("id") is not None:
                merged = _add_title_usage(payload["usage"], title_usage, title_spec)
                naming = None  # counted
                conn.execute(
                    "UPDATE turns SET usage_json = ? WHERE id = ? AND thread_id = ?",
                    (json.dumps(merged), reply_turn["id"], thread_id),
                )
                stats.refresh(conn, thread_id)
                conn.commit()
            yield _sse("title", {"title": title, "usage": merged})
        elif new_session:
            yield _sse("title", {"title": provisional, "usage": None})  # so the sidebar looks again
    finally:
        if naming is not None:
            # No reply to count it with, or nobody waited for it.
            counting = asyncio.create_task(_count_naming(thread_id, naming))
            _BACKGROUND.add(counting)
            counting.add_done_callback(_BACKGROUND.discard)
        if stream_exec is not None:
            stream_exec.close()
        if conn is not None:
            # A message refused before its reply ran is a turn too; the
            # reply's own save refreshed already, and refreshing is
            # idempotent. Never raises over the turn's real outcome.
            try:
                stats.refresh(conn, thread_id)
                conn.commit()
            except sqlite3.Error:
                logger.exception("Usage stats not updated for %s", thread_id)
            conn.close()
        if not is_chat_mode and body.folder:
            await asyncio.to_thread(
                hooks.run_hooks,
                "Stop",
                {"event": "Stop", "thread_id": thread_id, "folder": body.folder},
                folder=body.folder,
                trusted=not body.restricted,
            )
        if locked:  # an early return before the run was registered
            lock.release()



@app.post("/chat/stop")
async def chat_stop(body: StopBody):
    """Stops a reply mid-way.

    Only asks: the run stops at its next event, aborting the model call in
    flight, and its stream then ends with `done` as usual. A shell command
    that is running is killed, with everything it started (procs.py).
    """
    run = _RUNS.get(body.thread_id)
    if run is None or run.worker.done():
        return {"stopped": False}
    run.stop.set()
    mcp.stop_desktop()  # a connector call in progress doesn't see run.stop
    return {"stopped": True}


async def _current_run(thread_id: str) -> _Run | None:
    """The chat's running reply, waiting for one that is just starting."""
    # Held from the moment a message arrives until its run is in _RUNS.
    while (lock := _LOCKS.get(thread_id)) is not None and lock.locked():
        await asyncio.sleep(0.05)
    run = _RUNS.get(thread_id)
    return None if run is None or run.feed.ended else run


@app.get("/chat/follow")
async def chat_follow(thread_id: str):
    """A reply another window asked for: all it has said, then the rest as it
    comes, in the events of /chat/stream. 409 when the chat has none running."""
    run = await _current_run(thread_id)
    if run is None:
        raise HTTPException(status_code=409, detail="Nothing is running in this chat.")

    async def events() -> AsyncIterator[str]:
        run.watchers += 1
        try:
            yield _sse("session", {"id": thread_id})
            async for chunk in run.feed.read():
                yield chunk
        finally:
            run.left()
        result = await asyncio.shield(run.finished)
        yield _sse("error", {"message": result["error"]}) if "error" in result else _sse("done", result)

    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/chat/state")
async def chat_state(thread_id: str):
    """Whether a chat is answering, and its newest turn: how the page notices
    what was done in the bubble."""
    lock = _LOCKS.get(thread_id)
    row = await asyncio.to_thread(_head_turn, thread_id)
    return {"running": thread_id in _RUNS or bool(lock and lock.locked()), "head": row}


def _head_turn(thread_id: str) -> int | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT head_turn_id FROM sessions WHERE id = ?", (thread_id,)).fetchone()
    finally:
        conn.close()
    return row["head_turn_id"] if row else None


@app.post("/chat/stop-all")
async def chat_stop_all():
    """Stops every reply that is running: one command to put on a key (`pos stop`)."""
    runs = [r for r in list(_RUNS.values()) if not r.worker.done()]
    for run in runs:
        run.stop.set()
    mcp.stop_desktop()
    return {"stopped": len(runs)}


@app.get("/sessions")
def list_sessions(folder: str | None = None):
    """Lists past sessions, newest first."""
    conn = db.connect()
    try:
        if folder is not None:
            rows = conn.execute(
                "SELECT id, folder, title, created_at, schedule_id, unread, desktop FROM sessions WHERE folder = ? ORDER BY created_at DESC",
                (folder,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, folder, title, created_at, schedule_id, unread, desktop FROM sessions ORDER BY created_at DESC"
            ).fetchall()
        # Whether each chat can still run: a folder deleted or moved since
        # leaves the chat readable but read-only until it's recreated.
        return [
            {**dict(r), "unread": bool(r["unread"]), "desktop": bool(r["desktop"]), "folder_exists": folders.folder_exists(r["folder"])}
            for r in rows
        ]
    finally:
        conn.close()


def _set_turn(turn_id: int, **cols: Any) -> None:
    conn = db.connect()
    try:
        conn.execute(f"UPDATE turns SET {', '.join(f'{k} = ?' for k in cols)} WHERE id = ?", (*cols.values(), turn_id))  # noqa: S608 -- names are ours
        conn.commit()
    finally:
        conn.close()


def _head_state(session_id: str) -> Any:
    """The saved agent state at the end of the branch on show -- not the
    newest checkpoint, which may belong to another version of the chat."""
    conn = db.connect()
    try:
        top = branches.head(conn, session_id)
        # A user turn at the head (its reply refused before it ran) shows
        # the state it would have started from, not the newest checkpoint.
        point = branches.resume_point(conn, top)
    finally:
        conn.close()
    configurable: dict[str, Any] = {"thread_id": session_id}
    if point:
        configurable["checkpoint_id"] = point
    return app.state.checkpointer.get_tuple({"configurable": configurable})


def _same_folder(a: str | None, b: str | None) -> bool:
    """Whether two folder paths name the same folder (case and separators
    aside on Windows)."""
    if not a or not b:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(p))  # noqa: E731
    return norm(a) == norm(b)


def _pending_approval(session_id: str) -> dict | None:
    """The approval a chat is paused at, from its saved state, or None --
    so the card comes back after a reload or a restart."""
    saved = _head_state(session_id)
    for _task, channel, value in (saved.pending_writes or []) if saved else []:
        if channel == "__interrupt__":
            interrupts = value if isinstance(value, (list, tuple)) else [value]
            for interrupt in interrupts:
                requests = (getattr(interrupt, "value", None) or {}).get("action_requests") or []
                if requests:
                    return {
                        "tool": requests[0]["name"],
                        "args": requests[0]["args"],
                        "count": len(requests),
                        "items": [{"tool": a["name"], "args": a["args"]} for a in requests],
                    }
    return None


def _pending_calls(session_id: str) -> dict[str, bool] | None:
    """For a chat paused at an approval: each tool call of the model's
    message it stopped at, by id, and whether that call was one asked about
    (matched by name and arguments, in order). None when nothing waits."""
    pending = _pending_approval(session_id)
    saved = _head_state(session_id) if pending else None
    if not saved:
        return None
    messages = (saved.checkpoint.get("channel_values") or {}).get("messages") or []
    last = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    if last is None or not last.tool_calls:
        return None
    asked = [(i["tool"], i["args"]) for i in pending["items"]]
    calls: dict[str, bool] = {}
    for call in last.tool_calls:
        key = (call.get("name"), call.get("args"))
        calls[call.get("id") or ""] = key in asked
        if key in asked:
            asked.remove(key)
    return calls


def _pending_plan(session_id: str) -> dict | None:
    """The plan a chat is waiting on an answer for, or None (see _pending_approval)."""
    saved = _head_state(session_id)
    for _task, channel, value in (saved.pending_writes or []) if saved else []:
        if channel == "__interrupt__":
            for interrupt in value if isinstance(value, (list, tuple)) else [value]:
                plan = _plan_waiting(getattr(interrupt, "value", None))
                if plan:
                    feature = features.get(plan["feature_id"])
                    return {"feature_id": plan["feature_id"], "title": feature.title if feature else ""}
    return None


@app.get("/sessions/{session_id}")
def get_session(session_id: str):
    """One session's stored turns, oldest first."""
    conn = db.connect()
    try:
        session = conn.execute("SELECT id, sandbox_level, desktop FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        turns = []
        for r in branches.path(conn, session_id):
            turn = {
                k: r[k]
                for k in (
                    "id",
                    "role",
                    "text",
                    "model",
                    "finish_reason",
                    "reasoning_effort",
                    "usage_json",
                    "tool_calls_json",
                    "attachments_json",
                    "created_at",
                )
            }
            if r["role"] == "user":
                turn["versions"] = branches.versions(conn, r)
                turn["can_edit"] = branches.can_fork(r)
            # .pop() always runs here (unlike inside a ternary, where the
            # untaken branch -- and its pop -- never executes, leaking the
            # raw *_json fields into turns with no usage/tool_calls).
            usage_json = turn.pop("usage_json")
            tool_calls_json = turn.pop("tool_calls_json")
            attachments_json = turn.pop("attachments_json")
            turn["usage"] = json.loads(usage_json) if usage_json else None
            turn["tool_calls"] = json.loads(tool_calls_json) if tool_calls_json else None
            turn["attachments"] = json.loads(attachments_json) if attachments_json else []
            turns.append(turn)
        return {"turns": turns, "pending_approval": _pending_approval(session_id), "pending_plan": _pending_plan(session_id),
                "sandbox_level": session["sandbox_level"], "desktop": bool(session["desktop"]), "running": session_id in _RUNS}
    finally:
        conn.close()


@app.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    """Deletes a session: its metadata, its turns, and its memory.

    All three have to go together. Leaving the checkpoint behind would mean
    a new chat that reused the id would silently inherit the old
    conversation, and leaving the turns behind would keep it in the usage
    totals. Permanent -- there's no undo and no backup.
    """
    # A reply still running would save its turn after the delete and leave
    # an orphan behind: stop it and let it finish saving first.
    # Under the chat's lock, so a request about to start can't recreate it.
    lock = _LOCKS.setdefault(session_id, asyncio.Lock())
    async with lock:
        run = _RUNS.get(session_id)
        if run is not None:
            await _wait_for_run(run)
        if not await asyncio.to_thread(db.delete_session, session_id):
            raise HTTPException(status_code=404, detail="session not found")
        await asyncio.to_thread(app.state.checkpointer.delete_thread, session_id)
        await asyncio.to_thread(snapshots.delete, session_id)
        await asyncio.to_thread(folders.delete_chat_scratch_dir, session_id)
        await asyncio.to_thread(folders.delete_thread_uploads, session_id)
        await asyncio.to_thread(sandbox.remove_tmp, session_id)
        await asyncio.to_thread(bg_procs.manager.stop_thread, session_id)
    if _LOCKS.get(session_id) is lock and not lock.locked():
        _LOCKS.pop(session_id, None)
    return {"deleted": session_id}


_IMAGE_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024  # 20 MB
_UNSAFE_INLINE_MIMES = {"text/html", "application/xhtml+xml", "image/svg+xml", "text/xml", "application/xml"}


def _safe_attachment_name(raw_name: str, mime: str) -> str:
    from pos import guards

    base = Path(raw_name.replace("\\", "/")).name.strip() or "attachment"
    if guards.is_secret_name(base):
        raise ValueError(f"Refusing to save secret file name: {base}")
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "attachment"
    if "." not in clean and mime in _IMAGE_EXT:
        clean += _IMAGE_EXT[mime]
    return clean[:120]


def _save_thread_attachment(thread_id: str, raw_name: str, mime: str, b64_data: str) -> dict[str, Any]:
    """Saves an uploaded image or document to `data/uploads/<thread_id>/`."""
    try:
        raw = base64.b64decode(b64_data, validate=True)
    except (ValueError, TypeError) as e:
        raise ValueError("Invalid base64 attachment data.") from e
    if len(raw) > _MAX_ATTACHMENT_BYTES:
        raise ValueError("Attachment exceeds the 20 MB limit.")

    safe_name = _safe_attachment_name(raw_name, mime)
    filename = f"{uuid.uuid4().hex[:8]}-{safe_name}"
    uploads_dir = folders.thread_uploads_dir(thread_id)
    target = (uploads_dir / filename).resolve()
    if not target.is_relative_to(uploads_dir):
        raise ValueError("Invalid attachment filename.")

    fd, tmp_name = tempfile.mkstemp(dir=uploads_dir, prefix=".tmp-")
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    guessed = mime or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
    kind = "image" if guessed.startswith("image/") and guessed != "image/svg+xml" else "file"
    return {
        "thread_id": thread_id,
        "filename": filename,
        "name": Path(raw_name.replace("\\", "/")).name or safe_name,
        "mime": guessed,
        "kind": kind,
        "url": f"/sessions/{thread_id}/attachments/{filename}",
        "path": str(target),
    }


def _validate_thread_attachment(thread_id: str, a: AttachmentIn) -> dict[str, Any]:
    """Validates a client-referenced attachment against `data/uploads/<thread_id>/`
    and reconstructs `url` and `path` server-side."""
    fn = a.filename
    if not fn or "/" in fn or "\\" in fn or fn in (".", ".."):
        raise ValueError(f"Invalid attachment filename: {fn!r}")
    uploads_dir = folders._thread_uploads_path(thread_id).resolve()
    raw_target = uploads_dir / fn
    if raw_target.is_symlink():
        raise ValueError("Attachment cannot be a symlink.")
    target = raw_target.resolve()
    if not target.is_relative_to(uploads_dir) or not target.is_file():
        raise ValueError(f"Attachment not found: {fn!r}")
    return {
        "filename": fn,
        "name": a.name,
        "mime": a.mime,
        "kind": a.kind,
        "url": f"/sessions/{thread_id}/attachments/{fn}",
        "path": str(target),
    }


@app.post("/attachments/upload")
async def upload_thread_attachment(body: AttachmentUploadBody):
    """Saves a PDF, document, or image into `data/uploads/<thread_id>/`."""
    thread_id = (body.thread_id or "").strip() or str(uuid.uuid4())
    try:
        saved = await asyncio.to_thread(_save_thread_attachment, thread_id, body.name, body.mime, body.data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return saved


@app.get("/sessions/{thread_id}/attachments/{filename}")
def get_thread_attachment(thread_id: str, filename: str):
    """Serves a saved attachment from `data/uploads/<thread_id>/`."""
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid filename.")
    uploads_dir = folders._thread_uploads_path(thread_id).resolve()
    raw_target = uploads_dir / filename
    if raw_target.is_symlink():
        raise HTTPException(status_code=404, detail="Attachment not found.")
    target = raw_target.resolve()
    if not target.is_relative_to(uploads_dir) or not target.is_file():
        raise HTTPException(status_code=404, detail="Attachment not found.")
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    headers = {"X-Content-Type-Options": "nosniff"}
    if media_type in _UNSAFE_INLINE_MIMES:
        headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
    return FileResponse(target, media_type=media_type, headers=headers)


@app.post("/sessions/{session_id}/read")
def mark_session_read(session_id: str):
    """Clears a scheduled run's unread dot: the user has opened its chat."""
    conn = db.connect()
    try:
        conn.execute("UPDATE sessions SET unread = 0 WHERE id = ?", (session_id,))
        conn.commit()
    finally:
        conn.close()
    return {"read": session_id}


class RestoreBody(BaseModel):
    """Request body for POST /sessions/{id}/restore."""

    snapshot: str


@app.post("/sessions/{session_id}/restore")
async def restore_snapshot(session_id: str, body: RestoreBody):
    """Undoes a turn: puts the chat's folder back as it was before it.

    Only the chat's own stored folder, and only while no reply is running
    (a running agent would keep writing into what is being restored).
    """
    # Under the chat's lock: a new message waits until the folder is back.
    async with _LOCKS.setdefault(session_id, asyncio.Lock()):
        run = _RUNS.get(session_id)
        if run is not None and not (run.finished or run.worker).done():
            raise HTTPException(status_code=409, detail="Stop the reply before undoing.")
        conn = db.connect()
        try:
            row = conn.execute("SELECT folder FROM sessions WHERE id = ?", (session_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise HTTPException(status_code=404, detail="session not found")
        if not folders.folder_exists(row["folder"]):
            raise HTTPException(status_code=409, detail="This chat's folder no longer exists.")
        try:
            await asyncio.to_thread(snapshots.restore, row["folder"], session_id, body.snapshot)
        except snapshots.SnapshotError as e:
            raise HTTPException(status_code=409, detail=f"Couldn't undo: {e}") from e
    return {"restored": body.snapshot}


class SwitchBody(BaseModel):
    """Request body for POST /sessions/{id}/switch."""

    turn_id: int


@app.post("/sessions/{session_id}/switch")
async def switch_version(session_id: str, body: SwitchBody):
    """Shows another version of one of your messages (the ◀ n/N ▶ arrows).

    The chat then continues from that version's branch, and the folder goes
    back to how that branch left it -- once it has been left at least once
    (each switch and edit saves the folder for the branch it leaves).
    """
    async with _LOCKS.setdefault(session_id, asyncio.Lock()):
        run = _RUNS.get(session_id)
        if run is not None and not (run.finished or run.worker).done():
            raise HTTPException(status_code=409, detail="Stop the reply before switching versions.")
        conn = db.connect()
        try:
            target = branches.turn(conn, session_id, body.turn_id)
            session = conn.execute("SELECT folder FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if target is None or target["role"] != "user" or session is None:
                raise HTTPException(status_code=404, detail="message not found")
            current = branches.head(conn, session_id)
            new_head = branches.turn(conn, session_id, branches.deepest(conn, session_id, target["id"]))
            restored = False
            if folders.folder_exists(session["folder"]) and current is not None and current["id"] != new_head["id"]:
                try:
                    left = await asyncio.to_thread(snapshots.take, session["folder"], session_id)
                    conn.execute("UPDATE turns SET end_snapshot = ? WHERE id = ?", (left, current["id"]))
                    if new_head["end_snapshot"]:
                        await asyncio.to_thread(snapshots.restore, session["folder"], session_id, new_head["end_snapshot"])
                        restored = True
                except snapshots.SnapshotError as e:
                    logger.warning("Files not switched for %s: %s", session_id, e)
            branches.set_head(conn, session_id, new_head["id"])
            conn.commit()
        finally:
            conn.close()
    return {**get_session(session_id), "files_restored": restored}


class RenameBody(BaseModel):
    """Request body for PATCH /sessions/{id}."""

    title: str


@app.patch("/sessions/{session_id}")
def rename_session(session_id: str, body: RenameBody):
    """Renames a chat. Titles are trimmed, 1-100 characters."""
    title = " ".join(body.title.split())
    if not title or len(title) > 100:
        raise HTTPException(status_code=422, detail="A title needs 1-100 characters.")
    conn = db.connect()
    try:
        cur = conn.execute("UPDATE sessions SET title = ? WHERE id = ?", (title, session_id))
        conn.commit()
    finally:
        conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="session not found")
    return {"id": session_id, "title": title}


class NameBody(BaseModel):
    model: str | None = None  # the page's pick; None: the chat's last one


@app.post("/sessions/{session_id}/name")
async def name_session(session_id: str, body: NameBody):
    """Has a model name a chat again, from what was said in it so far."""
    def read() -> tuple[str | None, list[Any]] | None:
        conn = db.connect()
        try:
            row = conn.execute("SELECT title FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return (row["title"], [dict(t) for t in branches.path(conn, session_id)]) if row else None
        finally:
            conn.close()

    found = await asyncio.to_thread(read)
    if found is None:
        raise HTTPException(status_code=404, detail="session not found")
    shown, turns = found
    first = next((i for i, t in enumerate(turns) if t["role"] == "user" and t["text"].strip()), None)
    if first is None:
        raise HTTPException(status_code=409, detail="There is nothing in this chat to name it by.")
    spec = body.model or next((t["model"] for t in reversed(turns) if t["model"]), None) or config.MODEL_NAME
    if problem := config.model_error(config.TITLE_MODEL or spec):
        raise HTTPException(status_code=409, detail=problem)
    # Past any greetings it began with, unless that is all there is.
    text = titles.to_name([(t["role"], t["text"]) for t in turns]) or titles.conversation(
        turns[first]["text"], [(t["role"], t["text"]) for t in turns[first + 1:]])
    title, usage, used = await asyncio.to_thread(titles.generate, text, spec)
    if usage:
        await asyncio.to_thread(_record_naming, session_id, usage, used)
    if not title:
        raise HTTPException(status_code=502, detail="The model didn't come up with a name. Try again, or type one.")
    if not await asyncio.to_thread(_replace_title, session_id, shown, title):
        raise HTTPException(status_code=409, detail="The chat was renamed meanwhile.")
    return {"id": session_id, "title": title}


@app.post("/sessions/{session_id}/recreate-folder")
def recreate_session_folder(session_id: str):
    """Recreates a chat's folder, empty, so the chat can run again.

    Only ever the path stored for this chat: the request carries no path,
    so this can't be used to make folders anywhere else.
    """
    conn = db.connect()
    try:
        row = conn.execute("SELECT folder FROM sessions WHERE id = ?", (session_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="session not found")
    folder = row["folder"]
    if not folder or not Path(folder).is_absolute():
        raise HTTPException(status_code=409, detail="This chat has no folder to recreate.")
    path = Path(folder)
    # is_symlink() too: a dangling link isn't "existing", but mkdir can't replace it.
    if (path.exists() or path.is_symlink()) and not path.is_dir():
        raise HTTPException(status_code=409, detail="A file now sits where this chat's folder was.")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(status_code=409, detail=f"Couldn't recreate the folder: {e.strerror or e}") from e
    return {"folder": folder}


@app.get("/usage")
def get_usage(range: str = "all", tz: str | None = None):  # noqa: A002 -- matches the query param's name
    """Aggregated usage stats for the settings dashboard, and where the
    prices behind its costs came from (models.source).

    `tz` is the browser's IANA time zone, so days and the peak hour are the
    user's; left out, they are UTC's (see usage.summary).
    """
    return {**usage.summary(range, tz), "prices": models_mod.source()}


@app.get("/usage/export")
def export_sessions(tz: str | None = None):
    """Exports stored sessions, turns, and session_stats as a JSON file for
    offline evaluation or inspection, streamed directly from SQLite cursors."""
    from datetime import UTC, datetime

    def _maybe_json(raw: str | None) -> Any:
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw

    exported_at = datetime.now(UTC).isoformat()
    summary_data = usage.summary("all", tz)

    def _stream() -> Iterator[str]:
        yield '{"exported_at":'
        yield json.dumps(exported_at)
        yield ',"summary":'
        yield json.dumps(summary_data)
        yield ',"session_stats":['
        conn = db.connect()
        try:
            first_stat = True
            for r in conn.execute("SELECT * FROM session_stats ORDER BY updated_at DESC"):
                row = dict(r)
                for col in ("tools_json", "finish_json", "cost_kinds_json", "models_json", "activity_json"):
                    if col in row:
                        row[col] = _maybe_json(row[col])
                if not first_stat:
                    yield ","
                first_stat = False
                yield json.dumps(row)

            yield '],"sessions":['
            first_session = True
            for s in conn.execute(
                "SELECT id, folder, title, created_at, schedule_id, sandbox_level FROM sessions ORDER BY created_at DESC"
            ):
                if not first_session:
                    yield ","
                first_session = False
                s_dict = dict(s)
                sid = s_dict["id"]
                yield json.dumps(s_dict)[:-1]
                yield ',"turns":['
                first_turn = True
                for t in conn.execute(
                    "SELECT id, thread_id, parent_id, role, text, model, finish_reason, reasoning_effort, "
                    "usage_json, tool_calls_json, created_at FROM turns WHERE thread_id = ? ORDER BY id ASC",
                    (sid,),
                ):
                    item = dict(t)
                    item["usage"] = _maybe_json(item.pop("usage_json", None))
                    item["tool_calls"] = _maybe_json(item.pop("tool_calls_json", None))
                    if not first_turn:
                        yield ","
                    first_turn = False
                    yield json.dumps(item)
                yield '],"chat_usage":['
                first_cu = True
                for c in conn.execute(
                    "SELECT id, thread_id, kind, model, usage_json, created_at FROM chat_usage "
                    "WHERE thread_id = ? ORDER BY id ASC",
                    (sid,),
                ):
                    item = dict(c)
                    item["usage"] = _maybe_json(item.pop("usage_json", None))
                    if not first_cu:
                        yield ","
                    first_cu = False
                    yield json.dumps(item)
                yield "]}"
            yield "]}"
        finally:
            conn.close()

    return StreamingResponse(
        _stream(),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="pos-sessions-export.json"',
            "Cache-Control": "no-store",
        },
    )


@app.delete("/usage/deleted")
def clear_deleted_usage():
    """Forgets what deleted chats used: their session_stats rows and the
    older usage ledger.

    Without this the deleted-chat totals only ever grow, with no way to
    start counting again. Chats that still exist are untouched.
    """
    return {"cleared": db.forget_deleted_usage()}


class SettingsBody(BaseModel):
    browser_visible: bool | None = None
    browser_keep_logins: bool | None = None  # the browser keeps cookies across restarts
    desktop_control: bool | None = None  # the agent may use the apps on this desktop
    desktop: dict[str, Any] | None = None  # how it may: desktop/options.py
    disabled: list[str] | None = None  # connectors switched off
    vision_model: str | None = None  # offered when a model that can't see gets an image
    image_reader: Literal["off", "ocr", "vision"] | None = None  # what a model that can't see gets for an image
    ocr_model: str | None = None  # "" = Tesseract; else an OCR-tuned vision model
    skills: dict[str, bool] | None = None  # skills switched on/off, by name
    private_design_folders: list[str] | None = None  # plan docs kept in pos's data folder


@app.get("/settings")
def get_settings():
    """Settings changed from the UI (Settings → Plugins)."""
    return mcp.load_settings()


@app.post("/mcp/reload")
async def reload_connectors():
    """Restarts the connectors and re-checks what's installed -- after
    `uv sync`, without restarting pos."""
    await asyncio.to_thread(_restart_mcp)
    return {"mcp": mcp.registry.statuses()}


@app.put("/settings")
async def put_settings(body: SettingsBody):
    """Saves settings; connectors restart in the background to pick them up."""
    changes = body.model_dump(exclude_none=True)
    saved = mcp.save_settings(changes)
    if changes.keys() & {"browser_visible", "browser_keep_logins", "desktop_control", "disabled"}:  # only these change the connectors
        task = asyncio.create_task(asyncio.to_thread(_restart_mcp))
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)
    return saved


def sandbox_info() -> dict[str, Any]:
    """The shell sandbox as GET /tools reports it."""
    st = sandbox.status()
    usable = st.ok or st.available
    return {
        "ok": usable,
        "available": usable,
        "level": "on" if st.enabled else "off",
        "reason": "" if usable else st.reason,
        # The default's older level label and what it reaches, for display.
        "detail": st.level,
        "network": st.network,
        "required": config.REQUIRE_SANDBOX,
    }


@app.get("/tools")
def list_tools():
    """What the agent can currently do, for the settings UI."""
    return {
        "tools": agent_mod.active_tools(),
        "skills": agent_mod.available_skills(),
        "model": config.MODEL_NAME,
        # For the composer's on/off switch: `ok`/`available` say whether
        # bubblewrap works here (the switch is usable), `level` is pos's
        # default ("on" or "off"), `reason` why it can't run.
        "sandbox": sandbox_info(),
        # Each connector's state ("running", "failed: <why>", "disabled").
        "mcp": mcp.registry.statuses(),
    }


@app.get("/models")
def list_models():
    """The models the UI can offer, with what each costs and holds.

    Azure cannot list a resource's deployments with an API key alone, so
    the names come from POS_MODELS in `.env`, each optionally prefixed with
    its provider. Everything else -- context window, per-token rates,
    whether it reasons -- is looked up.
    """
    # Aggregate models across every enabled provider (local + cloud).
    # Offline local servers (e.g. LM Studio not started yet) are quietly
    # skipped as long as at least one other provider has models.
    specs: list[str] = []
    loading_errors: list[str] = []
    other_errors: list[str] = []
    offline_locals: list[str] = []

    enabled_entries = [e for e in providers_mod.load_all() if e.enabled and e.is_configured()]
    if len(enabled_entries) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(enabled_entries))) as pool:
            probed = list(zip(enabled_entries, pool.map(models_mod.provider_models, enabled_entries)))
    elif enabled_entries:
        probed = [(enabled_entries[0], models_mod.provider_models(enabled_entries[0]))]
    else:
        probed = []

    providers_by_id = {e.id: e for e in enabled_entries}
    for entry, (ids, err, status) in probed:
        for model_id in ids:
            spec = f"{entry.id}:{model_id}"
            if spec not in specs:
                specs.append(spec)
        # Preserve any models named explicitly in POS_MODELS for this provider
        # (skip for offline local servers so we don't offer unreachable models).
        if not entry.local or status == "online":
            for s in config.MODEL_SPECS:
                if config.split_model(s)[0] == entry.id and s not in specs:
                    specs.append(s)
        if status == "loading" and err:
            loading_errors.append(err)
        elif status == "offline" and entry.local:
            offline_locals.append(f"{entry.name} ({entry.resolved_base_url()})")
        elif err:
            other_errors.append(err)

    # Also honor any azure_specs() from .env if azure wasn't enabled in providers.json.
    for s in config.azure_specs():
        if s not in specs:
            specs.append(s)

    out = []
    for spec in specs:
        provider, name = config.split_model(spec)
        info = models_mod.lookup(provider, name)
        prov = providers_by_id.get(provider) or providers_mod.get(provider)
        if provider == "lmstudio" or (prov is not None and prov.local):
            plan = pricing.Plan(
                short=pricing._FREE,
                long=pricing._FREE,
                long_threshold=info.long_threshold,
                context_window=config.CONTEXT_WINDOW_OVERRIDE or info.context_window,
                known=True,
            )
        else:
            plan = pricing.plan_for(spec)
        # The plan providers name their models; other ids the page makes readable.
        words = claude_plan.resolved(name) if provider == "claude_plan" else codex_plan.known(name) if provider == "chatgpt_plan" else {}
        out.append({
            "name": spec,
            "provider": provider,
            "provider_name": prov.name if prov is not None else provider,
            "local": bool(prov is not None and prov.local),
            "label": words.get("label") or None,
            "detail": words.get("detail") or None,
            "error": config.model_error(spec),
            "context_window": plan.context_window,
            "max_output": info.max_output,
            "reasoning": info.reasoning,
            "vision": info.vision,
            "thinking": list(info.thinking),
            "thinking_default": info.thinking_default,
            "known": plan.known,
            # The catalogue entry it is priced as, when .env maps it
            # (`prod-chat=gpt-5` in POS_MODELS).
            "priced_as": config.catalogue_name(provider, name) if provider != "lmstudio" else name,
            "rates": {
                "short": dataclasses.asdict(plan.short),
                "long": dataclasses.asdict(plan.long),
                "long_threshold": plan.long_threshold,
            },
        })

    default = config.MODEL_NAME if config.MODEL_NAME and any(m["name"] == config.MODEL_NAME for m in out) else (
        out[0]["name"] if out else config.MODEL_NAME
    )

    config_error = None
    if not out:
        if loading_errors:
            config_error = loading_errors[0]
        elif other_errors:
            config_error = other_errors[0]
        elif offline_locals:
            checked = ", ".join(offline_locals)
            config_error = f"No local model server is running (checked {checked}). Start one and refresh, or configure a provider in Settings → Providers."
        else:
            config_error = config.CONFIG_ERROR or (
                "No models available. Start LM Studio or llama.cpp, or add a provider in Settings → Providers."
            )

    return {
        "provider": config.split_model(default)[0] if default else config.PROVIDER,
        "default": default,
        "models": out,
        "config_error": config_error,
        "prices": models_mod.source(),
    }


@app.get("/system-prompt")
def get_system_prompt():
    """The agent's system prompt, read-only, for the settings UI.

    Only the part we write: the file and skills middleware append their
    own instructions at request time, which is why this is shorter than
    what the model actually receives.
    """
    return {"prompt": prompt.SYSTEM_PROMPT}
