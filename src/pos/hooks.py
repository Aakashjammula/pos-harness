"""Lifecycle hooks engine for pos-harness.

Runs user-configured shell commands on agent lifecycle events:
- PreToolUse: before a tool executes (exit 2 blocks execution)
- PostToolUse: after a tool executes (stdout is appended as feedback)
- SessionStart: when a session/thread starts
- Stop: when a turn/session stops

Configs are loaded from:
1. Global: ~/.config/pos/hooks.json (overridable via POS_HOOKS_FILE env var)
2. Project: <folder>/.pos/hooks.json (ONLY when trusted=True)
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

logger = logging.getLogger(__name__)

SUPPORTED_EVENTS: tuple[str, ...] = ("PreToolUse", "PostToolUse", "SessionStart", "Stop")
DEFAULT_TIMEOUT = 15
MIN_TIMEOUT = 1
MAX_TIMEOUT = 60
MAX_FEEDBACK_CHARS = 2000

_REGEX_ONLY_CHARS = frozenset({"|", "^", "$", "(", ")", "+", "\\", ".", "{", "}"})


@dataclass(frozen=True)
class HookEntry:
    """A single normalized hook definition."""

    command: str
    matcher: str = ""
    timeout: int = DEFAULT_TIMEOUT
    source: str = "global"


@dataclass
class HookOutcome:
    """Aggregate result of running all matching hooks for an event."""

    blocked: bool = False
    reason: str = ""
    feedback: str = ""
    ran: int = 0


def global_hooks_path() -> Path:
    """Return the path to the global hooks configuration file."""
    override = os.environ.get("POS_HOOKS_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "pos" / "hooks.json"


def project_hooks_path(folder: str | None) -> Path | None:
    """Return the path to the project-local hooks configuration file, if a folder is set."""
    if not folder:
        return None
    return Path(folder) / ".pos" / "hooks.json"


def _clamp_timeout(raw: Any) -> int:
    """Parse and clamp hook timeout to [MIN_TIMEOUT, MAX_TIMEOUT] seconds."""
    if raw is None or isinstance(raw, bool):
        return DEFAULT_TIMEOUT
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    return max(MIN_TIMEOUT, min(MAX_TIMEOUT, value))


def _load_hooks_file(path: Path, source: str) -> dict[str, list[HookEntry]]:
    """Load and validate hooks from a single JSON file."""
    result: dict[str, list[HookEntry]] = {event: [] for event in SUPPORTED_EVENTS}
    if not path.is_file():
        return result

    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to load hooks config %s: %s", path, exc)
        return result

    if not isinstance(data, dict):
        logger.warning("Ignoring hooks config %s: top-level JSON must be an object", path)
        return result

    # Support optional {"hooks": {"PreToolUse": [...]}} wrapper as well as top-level event keys.
    if (
        isinstance(data.get("hooks"), dict)
        and not any(event in data for event in SUPPORTED_EVENTS)
    ):
        data = data["hooks"]

    for event in SUPPORTED_EVENTS:
        entries = data.get(event)
        if entries is None:
            continue
        if not isinstance(entries, list):
            logger.warning("Ignoring hooks.%s in %s: expected a list", event, path)
            continue
        for item in entries:
            if not isinstance(item, dict):
                logger.warning("Ignoring non-object hook entry in %s (%s)", path, event)
                continue
            command = item.get("command")
            if not isinstance(command, str) or not command.strip():
                logger.warning("Ignoring hook entry without command in %s (%s)", path, event)
                continue
            matcher_raw = item.get("matcher", "")
            matcher = matcher_raw if isinstance(matcher_raw, str) else ""
            timeout = _clamp_timeout(item.get("timeout"))
            result[event].append(
                HookEntry(
                    command=command,
                    matcher=matcher,
                    timeout=timeout,
                    source=source,
                )
            )
    return result


def _load_all_hooks(
    folder: str | None = None,
    trusted: bool = False,
) -> dict[str, list[HookEntry]]:
    """Load merged hooks from global config and (when trusted) project config."""
    merged: dict[str, list[HookEntry]] = {event: [] for event in SUPPORTED_EVENTS}

    global_hooks = _load_hooks_file(global_hooks_path(), source="global")
    for event in SUPPORTED_EVENTS:
        merged[event].extend(global_hooks[event])

    if trusted and folder:
        proj_path = project_hooks_path(folder)
        if proj_path is not None:
            proj_hooks = _load_hooks_file(proj_path, source="project")
            for event in SUPPORTED_EVENTS:
                merged[event].extend(proj_hooks[event])

    return merged


def _matches(matcher: str, tool_name: str) -> bool:
    """Match a hook's matcher (empty, glob, or regex) against a tool name."""
    if not matcher or matcher == "*":
        return True
    if matcher == tool_name:
        return True

    # Pure glob patterns (e.g., "write_*", "*_file", "mcp__*") without regex operators.
    if ("*" in matcher or "?" in matcher) and not any(ch in _REGEX_ONLY_CHARS for ch in matcher):
        return fnmatch.fnmatchcase(tool_name, matcher)

    try:
        return re.search(matcher, tool_name) is not None
    except re.error:
        return fnmatch.fnmatchcase(tool_name, matcher)


def _truncate_feedback(parts: list[str]) -> str:
    text = "\n".join(parts)
    if len(text) > MAX_FEEDBACK_CHARS:
        return text[:MAX_FEEDBACK_CHARS]
    return text


def run_hooks(
    event: str,
    payload: dict[str, Any],
    *,
    folder: str | None = None,
    trusted: bool = False,
) -> HookOutcome:
    """Run all matching hooks for `event` sequentially and return a HookOutcome.

    Exit code 0: allow; collect non-empty stdout as feedback (capped at 2000 chars).
    Exit code 2: block immediately with stderr/stdout reason; stop further hooks.
    Other exit codes or timeouts: log warning and continue without crashing.
    """
    if event not in SUPPORTED_EVENTS:
        logger.warning("Ignoring unsupported hook event: %s", event)
        return HookOutcome()

    hooks = _load_all_hooks(folder=folder, trusted=trusted).get(event, [])
    if not hooks:
        return HookOutcome()

    tool_name = str(payload.get("tool", "") or "")
    matching = [h for h in hooks if _matches(h.matcher, tool_name)]
    if not matching:
        return HookOutcome()

    payload_json = json.dumps(payload, default=str)
    feedback_parts: list[str] = []
    ran = 0

    for hook in matching:
        try:
            proc = subprocess.run(
                hook.command,
                shell=True,
                input=payload_json,
                text=True,
                capture_output=True,
                timeout=hook.timeout,
                cwd=folder or None,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "Hook timed out after %ss for event %s (%s): %s",
                hook.timeout,
                event,
                hook.source,
                hook.command,
            )
            continue
        except OSError as exc:
            logger.warning(
                "Hook failed to start for event %s (%s): %s",
                event,
                hook.source,
                exc,
            )
            continue

        ran += 1
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()

        if proc.returncode == 0:
            if stdout:
                feedback_parts.append(stdout)
        elif proc.returncode == 2:
            reason = stderr or stdout or "Blocked by hook"
            return HookOutcome(
                blocked=True,
                reason=reason,
                feedback=_truncate_feedback(feedback_parts),
                ran=ran,
            )
        else:
            detail = stderr or stdout
            logger.warning(
                "Hook exited with code %s for event %s (%s, cmd=%r)%s",
                proc.returncode,
                event,
                hook.source,
                hook.command,
                f": {detail[:300]}" if detail else "",
            )

    return HookOutcome(
        blocked=False,
        reason="",
        feedback=_truncate_feedback(feedback_parts),
        ran=ran,
    )


def list_hooks(folder: str | None = None, trusted: bool = False) -> dict[str, Any]:
    """Return loaded hooks and source file metadata for diagnostics and Settings UI."""
    g_path = global_hooks_path()
    p_path = project_hooks_path(folder)
    loaded = _load_all_hooks(folder=folder, trusted=trusted)
    return {
        "global_file": str(g_path),
        "global_exists": g_path.is_file(),
        "project_file": str(p_path) if p_path is not None else None,
        "project_exists": bool(p_path is not None and p_path.is_file()),
        "project_loaded": bool(trusted and p_path is not None and p_path.is_file()),
        "trusted": bool(trusted),
        "events": {
            event: [
                {
                    "matcher": entry.matcher,
                    "command": entry.command,
                    "timeout": entry.timeout,
                    "source": entry.source,
                }
                for entry in loaded[event]
            ]
            for event in SUPPORTED_EVENTS
        },
    }


def _result_text(result: Any) -> str:
    """Extract a plain-text representation of a tool result for PostToolUse payloads."""
    if isinstance(result, ToolMessage):
        content = result.content
        if isinstance(content, str):
            return content
        return json.dumps(content, default=str)
    return str(result)


def _append_feedback(result: Any, feedback: str) -> Any:
    """Append hook feedback to a ToolMessage result."""
    if not feedback or not isinstance(result, ToolMessage):
        return result
    suffix = f"\n\n[hook feedback]\n{feedback}"
    if isinstance(result.content, str):
        return result.model_copy(update={"content": f"{result.content}{suffix}"})
    if isinstance(result.content, list):
        return result.model_copy(
            update={"content": [*result.content, {"type": "text", "text": suffix}]}
        )
    return result


class HooksMiddleware(AgentMiddleware):
    """Runs PreToolUse and PostToolUse lifecycle hooks around each tool call.

    Args:
        folder: The open workspace folder (also used as hook cwd and to locate
            `<folder>/.pos/hooks.json` when `trusted=True`).
        trusted: Whether the open folder is trusted to execute project-local hooks.
        thread_id: Optional chat thread id included in hook payloads.
    """

    def __init__(
        self,
        folder: str | None = None,
        trusted: bool = False,
        *,
        thread_id: str | None = None,
    ) -> None:
        super().__init__()
        self.folder = folder
        self.trusted = trusted
        self.thread_id = thread_id

    def _pre_payload(self, request: Any) -> dict[str, Any]:
        call = request.tool_call
        return {
            "event": "PreToolUse",
            "tool": call.get("name") or "",
            "args": call.get("args") or {},
            "tool_call_id": call.get("id", ""),
            "folder": self.folder,
            "thread_id": self.thread_id,
        }

    def _post_payload(self, request: Any, result: Any) -> dict[str, Any]:
        call = request.tool_call
        return {
            "event": "PostToolUse",
            "tool": call.get("name") or "",
            "args": call.get("args") or {},
            "tool_call_id": call.get("id", ""),
            "folder": self.folder,
            "thread_id": self.thread_id,
            "result": _result_text(result),
        }

    @staticmethod
    def _blocked_message(request: Any, reason: str) -> ToolMessage:
        call = request.tool_call
        return ToolMessage(
            content=reason,
            tool_call_id=call.get("id", ""),
            name=call.get("name"),
            status="error",
        )

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        pre = run_hooks(
            "PreToolUse",
            self._pre_payload(request),
            folder=self.folder,
            trusted=self.trusted,
        )
        if pre.blocked:
            return self._blocked_message(request, pre.reason)

        result = handler(request)

        post = run_hooks(
            "PostToolUse",
            self._post_payload(request, result),
            folder=self.folder,
            trusted=self.trusted,
        )
        return _append_feedback(result, post.feedback) if post.feedback else result

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        pre = await asyncio.to_thread(
            run_hooks,
            "PreToolUse",
            self._pre_payload(request),
            folder=self.folder,
            trusted=self.trusted,
        )
        if pre.blocked:
            return self._blocked_message(request, pre.reason)

        result = await handler(request)

        post = await asyncio.to_thread(
            run_hooks,
            "PostToolUse",
            self._post_payload(request, result),
            folder=self.folder,
            trusted=self.trusted,
        )
        return _append_feedback(result, post.feedback) if post.feedback else result
