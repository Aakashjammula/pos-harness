"""Claude on the user's own Claude plan, through the Claude Code they installed.

Claude Code runs unmodified, driven by Anthropic's Agent SDK, and signs in
with its own login (`claude auth login`). pos has no Claude sign-in and never
reads that login: Anthropic doesn't allow third-party apps either
(https://code.claude.com/docs/en/legal-and-compliance).

See plan_bridge.py for how its tool loop becomes a chat model.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Any

from langchain_core.messages import BaseMessage, ToolMessage

from pos import plan_bridge
from pos.plan_bridge import PlanChatModel, PlanError, Session, blocks_of

logger = logging.getLogger(__name__)

SERVER = "pos"
PREFIX = f"mcp__{SERVER}__"
LOGIN = "Run `claude auth login` in a terminal, then press Test."
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Below this a cap would cut off the thinking, which can't be turned off.
_MIN_MAX_TOKENS = 4096

# Set for every Claude Code pos starts, over the inherited environment.
_ENV = {
    # An API key (pos may have one in .env, for the Anthropic provider) would
    # be used instead of the plan, and billed. Empty counts as unset.
    "ANTHROPIC_API_KEY": "",
    "ANTHROPIC_AUTH_TOKEN": "",
    # Nor may the plan's login go to another server.
    "ANTHROPIC_BASE_URL": "",
    # Who is calling, in the User-Agent: the SDK's own setting for this.
    "CLAUDE_AGENT_SDK_CLIENT_APP": "pos-harness",
    # pos has its own instructions, memory and compaction.
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "DISABLE_AUTO_COMPACT": "1",
    # Every tool in the prompt, not behind a search step.
    "ENABLE_TOOL_SEARCH": "false",
    # A tool call may wait for the user to approve it.
    "MCP_TOOL_TIMEOUT": str(plan_bridge.PENDING_SECONDS * 1000),
    # pos already limits how long a tool result can be.
    "MAX_MCP_OUTPUT_TOKENS": "200000",
    # Nothing sent to Anthropic beyond the chat itself: no telemetry, error
    # reports, feedback, update checks or feature flags, and no extra Haiku
    # call that names each session. Set one by one as well, in case the
    # umbrella setting ever stops covering one.
    # https://code.claude.com/docs/en/data-usage
    # https://code.claude.com/docs/en/env-vars
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_FEEDBACK_COMMAND": "1",
}


def executable() -> str | None:
    """The user's Claude Code: POS_CLAUDE_PATH, else `claude` on PATH."""
    override = os.environ.get("POS_CLAUDE_PATH", "").strip()
    return shutil.which(override or "claude")


def sdk_installed() -> bool:
    import importlib.util

    return importlib.util.find_spec("claude_agent_sdk") is not None


def setup_error() -> str | None:
    """What is missing before this can be used, or None."""
    if not sdk_installed():
        return "The Claude Agent SDK isn't installed. Run `uv sync`, or install pos with its `claude` extra."
    if executable() is None:
        return "Claude Code isn't installed. Install it (https://code.claude.com/docs), then: " + LOGIN
    return None


# -- login and models ----------------------------------------------------

_cache_lock = threading.Lock()
_cache: tuple[float, list[dict[str, Any]], str | None] | None = None
_OK_SECONDS = 10 * 60
_ERROR_SECONDS = 15


def login_error() -> str | None:
    """Why Claude Code can't use a plan, or None when it is signed in to one."""
    path = executable()
    if path is None:
        return setup_error()
    try:
        done = subprocess.run(
            [path, "auth", "status"], capture_output=True, text=True, timeout=20,
            env={**os.environ, **_ENV}, cwd=plan_bridge.work_dir(), stdin=subprocess.DEVNULL,
        )
        status = json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return "Could not check Claude Code's login. Run `claude update`, then press Test."
    if not status.get("loggedIn"):
        return "Claude Code isn't signed in. " + LOGIN
    # Signed in some other way (a Console account, a cloud provider) works in
    # Claude Code too, but is billed per token -- not what this provider says.
    if status.get("authMethod") not in ("claude.ai", "oauth_token"):
        return f"Claude Code is signed in with {status.get('authMethod') or 'an API account'}, not a Claude plan. " + LOGIN
    return None


def models(refresh: bool = False) -> tuple[list[dict[str, Any]], str | None]:
    """The models Claude Code offers this account, and an error if it can't."""
    global _cache
    with _cache_lock:
        if _cache and not refresh and time.monotonic() < _cache[0]:
            return _cache[1], _cache[2]
        found: list[dict[str, Any]] = []
        error = setup_error() or login_error()
        if error is None:
            try:
                found = plan_bridge.run(_list_models(), 45)
            except Exception as e:  # noqa: BLE001 -- shown as the provider's status
                logger.warning("could not list Claude Code's models", exc_info=True)
                error = f"Claude Code didn't start ({e}). Try `claude update`."
        _cache = (time.monotonic() + (_OK_SECONDS if found else _ERROR_SECONDS), found, error)
        return found, error


async def _list_models() -> list[dict[str, Any]]:
    from claude_agent_sdk import ClaudeSDKClient

    async with ClaudeSDKClient(_options(model=None)) as client:
        info = await client.get_server_info() or {}
    out = []
    for m in info.get("models") or []:
        # "default" is one of the others again.
        if m.get("value") and m["value"] != "default":
            out.append({
                "id": m["value"],
                "resolved": m.get("resolvedModel") or m["value"],
                "label": m.get("displayName") or "",
                "detail": m.get("description") or "",
                "efforts": [e for e in m.get("supportedEffortLevels") or [] if e in EFFORTS],
            })
    return out


def resolved(name: str) -> dict[str, Any]:
    """What is known of a model without starting anything: from the last list."""
    for m in (_cache[1] if _cache else []):
        if m["id"] == name:
            return m
    return {"id": name, "resolved": name, "efforts": list(EFFORTS)}


# -- sessions ------------------------------------------------------------


def _options(model: str | None, **more: Any) -> Any:
    from claude_agent_sdk import ClaudeAgentOptions

    env = {**_ENV, **more.pop("env", {})}
    return ClaudeAgentOptions(
        cli_path=executable(),
        cwd=plan_bridge.work_dir(),
        model=model,
        # None of Claude Code's own tools, settings, hooks, skills or servers.
        tools=[],
        setting_sources=[],
        strict_mcp_config=True,
        # pos's tools run without asking here: pos asks before running them.
        allowed_tools=[f"{PREFIX}*"],
        permission_mode="dontAsk",
        include_partial_messages=True,
        verbatim_prompts=True,
        thinking={"type": "adaptive", "display": "summarized"},
        # Chats are pos's to keep; nothing goes into Claude Code's history.
        extra_args={"no-session-persistence": None},
        max_buffer_size=64 * 1024 * 1024,
        stderr=lambda line: logger.debug("claude: %s", line),
        env=env,
        **more,
    )


def _user_content(new: list[BaseMessage], history: list[BaseMessage]) -> list[dict[str, Any]]:
    blocks: list[dict[str, str]] = []
    if history:
        note = (
            "The conversation so far, which you took part in. Answer the message after it."
            if new
            else "The conversation so far, which you took part in. Carry on from where it ends."
        )
        blocks += [{"text": f"<conversation_so_far>\n{note}"}, *plan_bridge.transcript(history), {"text": "</conversation_so_far>"}]
    for m in new:
        blocks += blocks_of(m.content)
    return [_api_block(b) for b in blocks] or [{"type": "text", "text": "Continue."}]


def _api_block(b: dict[str, str]) -> dict[str, Any]:
    if "image" in b:
        return {"type": "image", "source": {"type": "base64", "media_type": b["mime"], "data": b["image"]}}
    return {"type": "text", "text": b["text"]}


def _usage(raw: dict[str, Any]) -> dict[str, Any]:
    read, made = raw.get("cache_read_input_tokens") or 0, raw.get("cache_creation_input_tokens") or 0
    given, wrote = (raw.get("input_tokens") or 0) + read + made, raw.get("output_tokens") or 0
    return {
        "input_tokens": given,
        "output_tokens": wrote,
        "total_tokens": given + wrote,
        "input_token_details": {"cache_read": read, "cache_creation": made},
        "output_token_details": {"reasoning": (raw.get("output_tokens_details") or {}).get("thinking_tokens") or 0},
    }


class ClaudeSession(Session):
    def __init__(self, model: str, effort: str | None, max_tokens: int | None, system: str, tools: list[dict]) -> None:
        super().__init__()
        self._model, self._effort, self._max_tokens = model, effort, max_tokens
        self._system, self._tools = system, tools
        self._task: Any = None
        self._inbox: asyncio.Queue[list[dict[str, Any]]] = asyncio.Queue()
        self._results: dict[str, asyncio.Future] = {}
        self._last_usage: dict[str, Any] | None = None
        self._stop_reason: str | None = None

    # called from pos's threads

    def start(self, history: list[BaseMessage], new: list[BaseMessage]) -> None:
        self._inbox.put_nowait(_user_content(new, history))
        self._task = asyncio.run_coroutine_threadsafe(self._run(), plan_bridge.loop())

    def send(self, new: list[BaseMessage]) -> None:
        plan_bridge.loop().call_soon_threadsafe(self._inbox.put_nowait, _user_content(new, []))

    def resolve(self, results: list[ToolMessage]) -> None:
        for m in results:
            content = [
                {"type": "image", "data": b["image"], "mimeType": b["mime"]} if "image" in b else {"type": "text", "text": b["text"]}
                for b in blocks_of(m.content)
            ] or [{"type": "text", "text": "(no output)"}]
            result = {"content": content, "isError": m.status == "error"}
            plan_bridge.loop().call_soon_threadsafe(self._settle, m.tool_call_id, result)

    def close(self) -> None:
        if self._task is not None:
            self._task.cancel()

    # on the bridge's loop

    def _future(self, call_id: str) -> asyncio.Future:
        return self._results.setdefault(call_id, asyncio.get_running_loop().create_future())

    def _settle(self, call_id: str, result: dict[str, Any]) -> None:
        future = self._future(call_id)
        if not future.done():
            future.set_result(result)

    async def _handle(self, call_id: str) -> dict[str, Any]:
        try:
            return await self._future(call_id)
        finally:
            self._results.pop(call_id, None)

    def _tool_server(self) -> Any:
        """pos's tools as an MCP server. Not the SDK's own helper: that one
        doesn't say which call a handler is for, and answers a call with
        wrong arguments itself, when pos is about to run (or refuse) it."""
        from mcp.server.lowlevel import Server
        from mcp.types import CallToolResult, Tool

        server: Any = Server(SERVER)
        tools = [
            Tool(
                name=t["name"],
                description=t.get("description") or t["name"],
                inputSchema={"type": "object", "properties": {}, **(t.get("parameters") or {})},
            )
            for t in self._tools
        ]

        async def list_tools() -> list[Tool]:
            return tools

        async def call_tool(_name: str, _args: dict[str, Any]) -> CallToolResult:
            call_id = getattr(server.request_context.meta, "claudecode/toolUseId", None)
            if not call_id:
                self.events.put(("error", "This Claude Code is too old for pos. Run `claude update`."))
                raise PlanError("no tool call id")
            return CallToolResult.model_validate(await self._handle(call_id))

        server.list_tools()(list_tools)
        server.call_tool(validate_input=False)(call_tool)
        return server

    async def _run(self) -> None:
        from claude_agent_sdk import ClaudeSDKClient

        prompt_file = None
        try:
            more: dict[str, Any] = {}
            if self._tools:
                more["mcp_servers"] = {SERVER: {"type": "sdk", "name": SERVER, "instance": self._tool_server()}}
            if self._effort:
                more["effort"] = self._effort
            if self._max_tokens:
                more["env"] = {"CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max(self._max_tokens, _MIN_MAX_TOKENS))}
            # By file: a command line can't hold a prompt over 128 KB.
            prompt_file = _write_prompt(self._system or "You are a helpful assistant.")
            async with ClaudeSDKClient(_options(self._model, system_prompt={"type": "file", "path": prompt_file}, **more)) as client:
                sender = asyncio.create_task(self._send_all(client))
                try:
                    async for message in client.receive_messages():
                        self._on_message(message)
                except asyncio.CancelledError:
                    # Else it goes on with the reply, spending the plan, for
                    # the seconds the SDK gives it to end by itself.
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.interrupt(), 2)
                    raise
                finally:
                    sender.cancel()
            self.events.put(("error", "Claude Code stopped unexpectedly. Try again."))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 -- raised again in the chat by PlanChatModel
            logger.warning("Claude Code session failed", exc_info=True)
            self.events.put(("error", f"Claude Code failed: {e}"))
        finally:
            for future in self._results.values():
                future.cancel()
            if prompt_file:
                with contextlib.suppress(OSError):
                    os.unlink(prompt_file)

    async def _send_all(self, client: Any) -> None:
        while True:
            content = await self._inbox.get()

            async def one(content: Any = content) -> Any:
                yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}

            await client.query(one())

    def _on_message(self, message: Any) -> None:
        from claude_agent_sdk import AssistantMessage, ResultMessage, StreamEvent, ToolUseBlock

        if isinstance(message, StreamEvent):
            event = message.event
            kind = event.get("type")
            if kind == "message_start":
                self.reported_model = (event.get("message") or {}).get("model") or self.reported_model
            elif kind == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    self.events.put(("text", delta["text"]))
                elif delta.get("type") == "thinking_delta" and delta.get("thinking"):
                    self.events.put(("thinking", delta["thinking"]))
            elif kind == "message_delta":
                self._last_usage = _usage(event.get("usage") or {})
                self._stop_reason = (event.get("delta") or {}).get("stop_reason")
            elif kind == "message_stop" and self._stop_reason == "tool_use":
                self.events.put(("pause", self._last_usage))
        elif isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, ToolUseBlock):
                    self.events.put(("tool", block.id, block.name.removeprefix(PREFIX), block.input))
        elif isinstance(message, ResultMessage):
            if message.is_error or message.subtype != "success":
                self.events.put(("error", _explain(message)))
            else:
                self.events.put(("end", self._last_usage))


def _explain(message: Any) -> str:
    text = (message.result or "; ".join(getattr(message, "errors", None) or []) or message.subtype or "").strip()
    if "login" in text.lower() or "authenticat" in text.lower():
        return f"Claude: {text} {LOGIN}"
    return f"Claude: {text}"


def _write_prompt(text: str) -> str:
    import tempfile

    fd, path = tempfile.mkstemp(prefix="prompt-", suffix=".md", dir=plan_bridge.work_dir().parent)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class ChatClaudePlan(PlanChatModel):
    @property
    def _llm_type(self) -> str:
        return "claude-plan"

    def new_session(self, system: str, tools: list[dict[str, Any]]) -> Session:
        # Checked for every program started (it takes 50 ms): a login that is
        # no longer a plan's would be billed.
        if error := setup_error() or login_error():
            raise PlanError(error)
        return ClaudeSession(self.model, self.effort, self.max_tokens, system, tools)


def chat_model(name: str, *, reasoning_effort: str | None = None, max_tokens: int | None = None, **_: Any) -> ChatClaudePlan:
    """The model for config.build_model. Effort "none"/"off" becomes the
    lowest: these models can't stop thinking."""
    effort = reasoning_effort if reasoning_effort in EFFORTS else ("low" if reasoning_effort else None)
    return ChatClaudePlan(model=name, effort=effort, max_tokens=max_tokens)
