"""GPT models on the user's own ChatGPT plan, through the Codex they installed.

Codex runs unmodified as `codex app-server`, the interface OpenAI documents
for building it into other programs, and signs in with its own login
(`codex login`). pos has no ChatGPT sign-in and never reads that login.

pos's tools go in as "dynamic tools", which OpenAI still marks experimental:
a Codex update may change them. See plan_bridge.py for how its tool loop
becomes a chat model.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.metadata
import json
import logging
import os
import shutil
import threading
import time
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from pos import plan_bridge
from pos.plan_bridge import PlanChatModel, PlanError, Session, blocks_of

logger = logging.getLogger(__name__)

LOGIN = "Run `codex login` in a terminal, then press Test."
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
# Codex doesn't say when a reply that calls tools is over -- its usage report
# only comes once they have run. No further event for this long means it is.
_QUIET_SECONDS = 0.4
_LINE_LIMIT = 64 * 1024 * 1024

# Codex's own tools and prompts, off: pos has its own, behind its permissions.
# `isolatedDynamicTools` (below) covers most of it on a current Codex.
_SETTINGS = (
    'web_search="disabled"',
    "agents.enabled=false",
    "skills.include_instructions=false",
    "include_environment_context=false",
    "include_permissions_instructions=false",
    "project_doc_max_bytes=0",
    "check_for_update_on_startup=false",
    # pos already limits how long a tool result can be.
    "tool_output_token_limit=200000",
    *(
        f"features.{name}=false"
        for name in ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "goals", "memories", "view_image",
                     "image_generation", "sleep_tool", "tool_suggest", "browser_use", "computer_use")
    ),
)


def executable() -> str | None:
    """The user's Codex: POS_CODEX_PATH, else `codex` on PATH."""
    override = os.environ.get("POS_CODEX_PATH", "").strip()
    return shutil.which(override or "codex")


def setup_error() -> str | None:
    """What is missing before this can be used, or None."""
    if executable() is None:
        return "Codex isn't installed. Install it (https://developers.openai.com/codex/cli), then: " + LOGIN
    return None


def _env() -> dict[str, str]:
    # An API key would be billed instead of the plan.
    return {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")}


class _Server:
    """One `codex app-server`: JSON messages, a line each, over its pipes."""

    def __init__(self, on_event: Any = None) -> None:
        self._on_event = on_event or (lambda _m: None)
        self._process: asyncio.subprocess.Process | None = None
        self._replies: dict[int, asyncio.Future] = {}
        self._next = 0
        self._reader: asyncio.Task | None = None

    async def __aenter__(self) -> _Server:
        settings = [x for s in (*_SETTINGS, *_extra_settings()) for x in ("-c", s)]
        self._process = await asyncio.create_subprocess_exec(
            executable() or "codex", "app-server", *settings,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env=_env(), cwd=plan_bridge.work_dir(), limit=_LINE_LIMIT,
        )
        self._reader = asyncio.create_task(self._read())
        try:
            await self.request("initialize", {
                "clientInfo": {"name": "pos_harness", "title": "pos", "version": _version()},
                "capabilities": {"experimentalApi": True},
            })
            await self.write({"method": "initialized", "params": {}})
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self._reader:
            self._reader.cancel()
        if self._process and self._process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._process.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._process.wait(), 5)

    async def write(self, message: dict[str, Any]) -> None:
        assert self._process and self._process.stdin
        self._process.stdin.write((json.dumps(message) + "\n").encode())
        await self._process.stdin.drain()

    async def request(self, method: str, params: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
        self._next += 1
        future = asyncio.get_running_loop().create_future()
        self._replies[self._next] = future
        await self.write({"id": self._next, "method": method, "params": params})
        reply = await asyncio.wait_for(future, timeout)
        if error := reply.get("error"):
            raise PlanError(f"Codex: {error.get('message') or error}")
        return reply.get("result") or {}

    async def _read(self) -> None:
        assert self._process and self._process.stdout
        try:
            async for line in self._process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if "method" not in message:
                    future = self._replies.pop(message.get("id"), None)
                    if future and not future.done():
                        future.set_result(message)
                else:
                    self._on_event(message)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- reported below as a stopped program
            logger.warning("reading from codex failed", exc_info=True)
        for future in self._replies.values():
            if not future.done():
                future.set_exception(PlanError("Codex stopped unexpectedly. Try `codex update`."))
        self._on_event({"method": "pos/closed"})


def _extra_settings() -> tuple[str, ...]:
    """More `-c` settings; tests point Codex at a fake model server here."""
    return ()


def _version() -> str:
    try:
        return importlib.metadata.version("pos-harness")
    except importlib.metadata.PackageNotFoundError:
        return "0"


# -- login and models ----------------------------------------------------

_cache_lock = threading.Lock()
_cache: tuple[float, list[dict[str, Any]], str | None] | None = None
_OK_SECONDS = 10 * 60
_ERROR_SECONDS = 15


def models(refresh: bool = False) -> tuple[list[dict[str, Any]], str | None]:
    """The models Codex offers this account, and an error if it can't."""
    global _cache
    with _cache_lock:
        if _cache and not refresh and time.monotonic() < _cache[0]:
            return _cache[1], _cache[2]
        found: list[dict[str, Any]] = []
        error = setup_error()
        if error is None:
            try:
                found, error = plan_bridge.run(_list_models(), 45)
            except Exception as e:  # noqa: BLE001 -- shown as the provider's status
                logger.warning("could not list Codex's models", exc_info=True)
                error = f"Codex didn't start ({e}). Try `codex update`."
        _cache = (time.monotonic() + (_OK_SECONDS if found else _ERROR_SECONDS), found, error)
        return found, error


async def _list_models() -> tuple[list[dict[str, Any]], str | None]:
    async with _Server() as server:
        account = (await server.request("account/read", {"refreshToken": False})).get("account")
        if not account:
            return [], "Codex isn't signed in. " + LOGIN
        if account.get("type") != "chatgpt":
            return [], _not_a_plan(account)
        listed = (await server.request("model/list", {"limit": 100})).get("data") or []
    return [
        {
            "id": m["id"],
            "label": m.get("displayName") or "",
            "detail": m.get("description") or "",
            "efforts": [
                e["reasoningEffort"] for e in m.get("supportedReasoningEfforts") or [] if e.get("reasoningEffort") in EFFORTS
            ],
            "default_effort": m.get("defaultReasoningEffort"),
            "vision": "image" in (m.get("inputModalities") or ["image"]),
        }
        for m in listed
        if m.get("id") and not m.get("hidden")
    ], None


def _not_a_plan(account: dict[str, Any]) -> str:
    return f"Codex is signed in with {account.get('type')}, not a ChatGPT plan. {LOGIN}"


def known(name: str) -> dict[str, Any]:
    """What is known of a model without starting anything: from the last list."""
    for m in (_cache[1] if _cache else []):
        if m["id"] == name:
            return m
    return {"id": name, "efforts": ["low", "medium", "high"], "default_effort": "medium", "vision": True}


# -- sessions ------------------------------------------------------------


# Codex keeps names that start like this for its own connectors, and refuses
# the whole request over one. pos's connectors use the same form.
_RESERVED, _RENAMED = "mcp__", "pos_mcp__"


def _codex_name(name: str) -> str:
    return _RENAMED + name.removeprefix(_RESERVED) if name.startswith(_RESERVED) else name


def _pos_name(name: str) -> str:
    return _RESERVED + name.removeprefix(_RENAMED) if name.startswith(_RENAMED) else name


def _history_items(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    """Earlier messages as the Responses API items Codex takes for history."""
    items: list[dict[str, Any]] = []
    for m in messages:
        if isinstance(m, ToolMessage):
            items.append({"type": "function_call_output", "call_id": m.tool_call_id, "output": plan_bridge.text_of(m)})
            continue
        if isinstance(m, AIMessage):
            if text := plan_bridge.text_of(m):
                items.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
            items += [
                {"type": "function_call", "call_id": c["id"], "name": _codex_name(c["name"]), "arguments": json.dumps(c["args"])}
                for c in m.tool_calls
            ]
            continue
        content = [
            {"type": "input_image", "image_url": _data_url(b)} if "image" in b else {"type": "input_text", "text": b["text"]}
            for b in blocks_of(m.content)
        ]
        items.append({"type": "message", "role": "user", "content": content})
    return items


def _data_url(b: dict[str, str]) -> str:
    return f"data:{b['mime']};base64,{b['image']}"


def _input(new: list[BaseMessage]) -> list[dict[str, Any]]:
    return [
        {"type": "image", "url": _data_url(b)} if "image" in b else {"type": "text", "text": b["text"]}
        for m in new
        for b in blocks_of(m.content)
    ] or [{"type": "text", "text": "Continue."}]


def _usage(last: dict[str, Any]) -> dict[str, Any]:
    given, wrote = last.get("inputTokens") or 0, last.get("outputTokens") or 0
    return {
        "input_tokens": given,
        "output_tokens": wrote,
        "total_tokens": given + wrote,
        "input_token_details": {
            "cache_read": last.get("cachedInputTokens") or 0,
            "cache_creation": last.get("cacheWriteInputTokens") or 0,
        },
        "output_token_details": {"reasoning": last.get("reasoningOutputTokens") or 0},
    }


class CodexSession(Session):
    def __init__(self, model: str, effort: str | None, system: str, tools: list[dict]) -> None:
        super().__init__()
        self._model, self._effort, self._system, self._tools = model, effort, system, tools
        self._task: Any = None
        self._inbox: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._requests: dict[str, Any] = {}  # tool call id -> the request to answer
        self._quiet: asyncio.TimerHandle | None = None
        self._last_usage: dict[str, Any] | None = None
        self._error: str | None = None
        self._streamed: set[str] = set()  # messages whose text came as deltas
        self.reported_model = model

    # called from pos's threads

    def start(self, history: list[BaseMessage], new: list[BaseMessage]) -> None:
        self._inbox.put_nowait(("turn", _input(new)))
        self._task = asyncio.run_coroutine_threadsafe(self._run(_history_items(history)), plan_bridge.loop())

    def send(self, new: list[BaseMessage]) -> None:
        plan_bridge.loop().call_soon_threadsafe(self._inbox.put_nowait, ("turn", _input(new)))

    def resolve(self, results: list[ToolMessage]) -> None:
        plan_bridge.loop().call_soon_threadsafe(self._inbox.put_nowait, ("results", results))

    def close(self) -> None:
        if self._task is not None:
            self._task.cancel()

    # on the bridge's loop

    async def _run(self, history: list[dict[str, Any]]) -> None:
        try:
            async with _Server(self._on_event) as server:
                account = (await server.request("account/read", {"refreshToken": False})).get("account")
                if account and account.get("type") != "chatgpt":  # billed per token
                    raise PlanError(_not_a_plan(account))
                started = await server.request("thread/start", {
                    "model": self._model,
                    "ephemeral": True,  # chats are pos's to keep
                    "isolatedDynamicTools": True,
                    "cwd": str(plan_bridge.work_dir()),
                    "sandbox": "read-only",
                    "approvalPolicy": "never",
                    "environments": [],
                    "baseInstructions": self._system or "You are a helpful assistant.",
                    # Isolated threads want this one stated too, even empty.
                    "developerInstructions": "",
                    "serviceName": "pos_harness",
                    "dynamicTools": [
                        {
                            "type": "function",
                            "name": _codex_name(t["name"]),
                            "description": t.get("description") or t["name"],
                            "inputSchema": {"type": "object", "properties": {}, **(t.get("parameters") or {})},
                        }
                        for t in self._tools
                    ],
                })
                thread = started["thread"]["id"]
                if history:
                    await server.request("thread/inject_items", {"threadId": thread, "items": history})
                while True:
                    kind, value = await self._inbox.get()
                    if kind == "turn":
                        turn = {"threadId": thread, "input": value, "summary": "auto"}
                        if self._effort:
                            turn["effort"] = self._effort
                        await server.request("turn/start", turn)
                        continue
                    for m in value:
                        await server.write({"id": self._requests.pop(m.tool_call_id), "result": _tool_result(m)})
        except asyncio.CancelledError:
            raise
        except PlanError as e:
            self.events.put(("error", str(e)))
        except Exception as e:  # noqa: BLE001 -- raised again in the chat by PlanChatModel
            logger.warning("Codex session failed", exc_info=True)
            self.events.put(("error", f"Codex failed: {e}"))
        finally:
            if self._quiet:
                self._quiet.cancel()

    def _pause(self) -> None:
        self._quiet = None
        self.events.put(("pause", None))

    def _on_event(self, message: dict[str, Any]) -> None:
        method, params = message["method"], message.get("params") or {}
        if self._quiet:  # still going: wait for the quiet again
            self._quiet.cancel()
            self._quiet = asyncio.get_running_loop().call_later(_QUIET_SECONDS, self._pause)
        if method == "item/tool/call":
            self._requests[params["callId"]] = message["id"]
            self.events.put(("tool", params["callId"], _pos_name(params["tool"]), params.get("arguments") or {}))
            if not self._quiet:
                self._quiet = asyncio.get_running_loop().call_later(_QUIET_SECONDS, self._pause)
        elif method == "item/agentMessage/delta":
            self._streamed.add(params.get("itemId", ""))
            self.events.put(("text", params.get("delta") or ""))
        elif method == "item/completed" and (params.get("item") or {}).get("type") == "agentMessage":
            item = params["item"]
            if item.get("id") not in self._streamed and item.get("text"):
                self.events.put(("text", item["text"]))
        elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
            self.events.put(("thinking", params.get("delta") or ""))
        elif method == "item/reasoning/summaryPartAdded":
            self.events.put(("thinking", "\n\n"))
        elif method == "thread/tokenUsage/updated":
            self._last_usage = _usage((params.get("tokenUsage") or {}).get("last") or {})
        elif method == "model/rerouted":
            self.reported_model = params.get("toModel") or self.reported_model
        elif method == "error" and not params.get("willRetry"):
            self._error = (params.get("error") or {}).get("message")
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("status") == "completed":
                self.events.put(("end", self._last_usage))
            else:
                error = (turn.get("error") or {}).get("message") or self._error or "the reply was interrupted"
                self.events.put(("error", f"Codex: {error}"))
        elif method == "pos/closed":
            self.events.put(("error", "Codex stopped unexpectedly. Try again."))


def _tool_result(m: ToolMessage) -> dict[str, Any]:
    items = [
        {"type": "inputImage", "imageUrl": _data_url(b)} if "image" in b else {"type": "inputText", "text": b["text"]}
        for b in blocks_of(m.content)
    ]
    return {"contentItems": items or [{"type": "inputText", "text": "(no output)"}], "success": m.status != "error"}


class ChatCodexPlan(PlanChatModel):
    @property
    def _llm_type(self) -> str:
        return "chatgpt-plan"

    def new_session(self, system: str, tools: list[dict[str, Any]]) -> Session:
        if error := setup_error():
            raise PlanError(error)
        return CodexSession(self.model, self.effort, system, tools)


def chat_model(name: str, *, reasoning_effort: str | None = None, max_tokens: int | None = None, **_: Any) -> ChatCodexPlan:
    """The model for config.build_model. Codex has no output limit to set."""
    effort = reasoning_effort if reasoning_effort in EFFORTS else ("low" if reasoning_effort else None)
    return ChatCodexPlan(model=name, effort=effort)
