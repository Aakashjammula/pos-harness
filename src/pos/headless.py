"""Headless / scriptable CLI runner for pos-harness.

Runs a single prompt (optionally combined with piped stdin) through the full
pos agent without starting the web server, writing output in `text`, `json`,
or `stream-json` (NDJSON) format.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from pos import agent as agent_mod
from pos import config, db, errors, folders, modes, perm_rules, sandbox, settings_files

OUTPUT_FORMATS = ("text", "json", "stream-json")
PERMISSION_MODES = (*agent_mod.PERMISSION_MODES, "read_only")
_HEADLESS_REJECT_MSG = (
    "No interactive user is present to approve this action in headless mode; "
    "describe what you would do instead or use a non-interactive alternative."
)
_MAX_INTERRUPT_ROUNDS = 10


def _combine_prompt(prompt: str | None, stdin_text: str | None) -> str:
    """Combines an explicit prompt and optional piped stdin text cleanly."""
    p = (prompt or "").strip()
    s = (stdin_text or "").strip()
    if p and s:
        return f"{p}\n\n{s}"
    return p or s


def _extract_ai_text(message: AIMessage) -> str:
    """Extracts plain text from an AIMessage across string and block content."""
    text = getattr(message, "text", None)
    if isinstance(text, str):
        return text
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return ""


def _emit_ndjson(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _emit_result(
    output_format: str,
    result: dict[str, Any],
    *,
    started_stream: bool = False,
) -> None:
    """Writes the final output for the chosen format."""
    if output_format == "json":
        print(json.dumps(result, ensure_ascii=False), flush=True)
    elif output_format == "stream-json":
        done_event: dict[str, Any] = {
            "type": "done",
            "thread_id": result["thread_id"],
            "text": result["text"],
            "model": result["model"],
            "tool_calls": result["tool_calls"],
            "exit_code": result["exit_code"],
        }
        if "error" in result:
            done_event["error"] = result["error"]
        if not started_stream:
            _emit_ndjson(
                {
                    "type": "start",
                    "thread_id": result["thread_id"],
                    "model": result["model"],
                }
            )
        _emit_ndjson(done_event)
    else:
        if result["exit_code"] == 0:
            if result["text"]:
                print(result["text"], flush=True)
        elif result.get("error"):
            print(f"Error: {result['error']}", file=sys.stderr, flush=True)


def _error_result(
    *,
    thread_id: str,
    model_spec: str,
    message: str,
    output_format: str,
    tool_calls: list[dict[str, Any]] | None = None,
    started_stream: bool = False,
) -> tuple[int, dict[str, Any]]:
    result: dict[str, Any] = {
        "thread_id": thread_id,
        "text": "",
        "model": model_spec,
        "tool_calls": list(tool_calls or []),
        "exit_code": 1,
        "error": message,
    }
    _emit_result(output_format, result, started_stream=started_stream)
    return 1, result


def run_headless(
    prompt: str,
    *,
    folder: str | None = None,
    model: str | None = None,
    permission_mode: str | None = None,
    sandbox_level: str | None = None,
    output_format: str = "text",
    max_turns: int = 25,
    resume: str | None = None,
    stdin_text: str | None = None,
    checkpointer: Any = None,
    connectors: bool = True,
    trusted: bool | None = None,
) -> tuple[int, dict[str, Any]]:
    """Runs one headless turn through the pos agent and prints formatted output.

    Args:
        prompt: The user prompt. May be empty when `stdin_text` is provided.
        folder: Working project folder. Defaults to `os.getcwd()`.
        model: Model spec (e.g. `openai:gpt-5`, `lmstudio:qwen3`). Defaults to
            `config.MODEL_NAME`.
        permission_mode: One of Claude Code's modes (modes.py), `manual`/`full`,
            or `read_only`. None: `permissions.defaultMode` from the settings
            files, else `default` (Manual) -- as `claude -p`, where an action
            that would ask is refused.
        sandbox_level: Optional sandbox override: `on` or `off` (the older
            `strict`, `local`, `packages`, `network` still work, as `on`
            with some hosts open). None leaves it to POS_SANDBOX and the
            settings files' `sandbox.enabled` -- off by default, as in
            Claude Code.
        output_format: One of `text`, `json`, `stream-json`.
        max_turns: Soft turn budget converted to LangGraph `recursion_limit`.
        resume: Existing `thread_id` to continue from the checkpointer.
        connectors: Start pos's connectors (web search, browser, mcp.json)
            for this run, as the server does at startup. Without them a
            headless run had no web or browser tools at all.
        stdin_text: Optional piped stdin content combined with `prompt`.
        checkpointer: Optional LangGraph checkpointer (primarily for tests).
            When omitted, opens `SqliteSaver` at `db.DB_PATH`.

    Returns:
        `(exit_code, result_dict)` where `exit_code` is `0` on success and `1`
        on validation, configuration, or runtime errors.
    """
    thread_id = resume or str(uuid.uuid4())
    model_spec = (model if model is not None else config.MODEL_NAME or "").strip()

    if output_format not in OUTPUT_FORMATS:
        msg = f"Invalid output_format {output_format!r}. Expected one of: {', '.join(OUTPUT_FORMATS)}."
        return _error_result(
            thread_id=thread_id,
            model_spec=model_spec,
            message=msg,
            output_format="text",
        )

    combined_prompt = _combine_prompt(prompt, stdin_text)
    if not combined_prompt:
        return _error_result(
            thread_id=thread_id,
            model_spec=model_spec,
            message="Prompt is empty. Provide a prompt argument or pipe input via stdin.",
            output_format=output_format,
        )

    folder_path = Path(folder).expanduser().resolve() if folder else Path(os.getcwd()).resolve()
    is_trusted = folders.is_trusted(str(folder_path)) if trusted is None else bool(trusted)

    if permission_mode is None:
        chosen = settings_files.load(folder_path, trusted=is_trusted).default_mode
        permission_mode = modes.normalize(chosen, modes.HEADLESS_DEFAULT) if chosen else modes.HEADLESS_DEFAULT
    if permission_mode not in PERMISSION_MODES:
        msg = f"Invalid permission_mode {permission_mode!r}. Expected one of: {', '.join(PERMISSION_MODES)}."
        return _error_result(
            thread_id=thread_id,
            model_spec=model_spec,
            message=msg,
            output_format=output_format,
        )

    if sandbox_level is not None:
        sandbox_level = sandbox_level.strip().lower()
    if sandbox_level is not None and sandbox_level not in config.SANDBOX_LEVELS:
        msg = f"Invalid sandbox_level {sandbox_level!r}. Expected one of: {', '.join(config.SANDBOX_LEVELS)}."
        return _error_result(
            thread_id=thread_id,
            model_spec=model_spec,
            message=msg,
            output_format=output_format,
        )

    if not folder_path.is_dir():
        return _error_result(
            thread_id=thread_id,
            model_spec=model_spec,
            message=f"Not a directory: {folder_path}",
            output_format=output_format,
        )

    cfg_error = config.model_error(model_spec)
    if cfg_error:
        return _error_result(
            thread_id=thread_id,
            model_spec=model_spec,
            message=cfg_error,
            output_format=output_format,
        )

    tool_calls: list[dict[str, Any]] = []
    started_stream = False

    with contextlib.ExitStack() as stack:
        if checkpointer is None:
            db.DB_DIR.mkdir(parents=True, exist_ok=True)
            cp = stack.enter_context(SqliteSaver.from_conn_string(str(db.DB_PATH)))
        else:
            cp = checkpointer

        if connectors and _start_connectors():
            stack.callback(_stop_connectors)

        try:
            compiled = agent_mod.build_agent(
                cp,
                root_dir=str(folder_path),
                model_name=model_spec,
                permission_mode=permission_mode,
                thread_id=thread_id,
                sandbox_level=sandbox_level,
                headless=True,
                trusted=is_trusted,
                extra_instructions=agent_mod.HEADLESS_NOTE,
            )
        except Exception as exc:  # noqa: BLE001 -- config/model build failure
            return _error_result(
                thread_id=thread_id,
                model_spec=model_spec,
                message=errors.explain(exc, model_spec),
                output_format=output_format,
            )

        recursion_limit = max(10, int(max_turns) * 4)
        base_cfg: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
        run_cfg: dict[str, Any] = {**base_cfg, "recursion_limit": recursion_limit}

        try:
            prior_state = compiled.get_state(base_cfg)
            prior_messages = (prior_state.values or {}).get("messages", []) if prior_state else []
        except Exception:  # noqa: BLE001 -- fresh checkpointer without state
            prior_messages = []

        prior_msg_ids = {getattr(m, "id", None) for m in prior_messages if getattr(m, "id", None)}
        seen_call_keys: set[str] = set()
        for idx, m in enumerate(prior_messages):
            if isinstance(m, AIMessage):
                for c_idx, call in enumerate(m.tool_calls or []):
                    seen_call_keys.add(call.get("id") or f"prior-{idx}-{c_idx}")

        if output_format == "stream-json":
            _emit_ndjson(
                {
                    "type": "start",
                    "thread_id": thread_id,
                    "model": model_spec,
                    "folder": str(folder_path),
                }
            )
            started_stream = True

        agent_input: Any = {"messages": [{"role": "user", "content": combined_prompt}]}
        final_messages: list[Any] = list(prior_messages)
        rounds = 0

        try:
            while True:
                for state in compiled.stream(agent_input, config=run_cfg, stream_mode="values"):
                    messages = state.get("messages") or []
                    final_messages = messages
                    for m_idx, msg in enumerate(messages):
                        if not isinstance(msg, AIMessage):
                            continue
                        if getattr(msg, "id", None) in prior_msg_ids:
                            continue
                        for c_idx, call in enumerate(msg.tool_calls or []):
                            call_key = call.get("id") or f"msg-{m_idx}-{c_idx}"
                            if call_key in seen_call_keys:
                                continue
                            seen_call_keys.add(call_key)
                            record = {
                                "id": call.get("id") or call_key,
                                "name": call.get("name") or "",
                                "args": call.get("args") or {},
                            }
                            tool_calls.append(record)
                            if output_format == "stream-json":
                                _emit_ndjson({"type": "tool", **record})

                # In headless mode nobody can answer a HumanInTheLoop interrupt.
                # Reject pending action requests so the model can finish cleanly.
                post_state = compiled.get_state(base_cfg)
                interrupts = getattr(post_state, "interrupts", None) or ()
                if not interrupts or rounds >= _MAX_INTERRUPT_ROUNDS:
                    break
                waiting = interrupts[0].value
                if isinstance(waiting, dict) and waiting.get("action_requests"):
                    pending = waiting["action_requests"]
                    sandbox_cfg = sandbox.config_for(
                        str(folder_path),
                        trusted=is_trusted,
                        mode=permission_mode,
                        chat_level=sandbox_level,
                    )
                    decisions = []
                    for a in pending:
                        if isinstance(a, dict):
                            _, reason = agent_mod.permission_decision(
                                a.get("name", ""),
                                a.get("args") or {},
                                set(),
                                permission_mode,
                                str(folder_path),
                                trusted=is_trusted,
                                sandbox_cfg=sandbox_cfg,
                            )
                            msg = agent_mod.headless_reject_message(a, reason=reason)
                        else:
                            msg = _HEADLESS_REJECT_MSG
                        decisions.append({"type": "reject", "message": msg})
                    agent_input = Command(resume={"decisions": decisions})
                    rounds += 1
                    continue
                break
        except Exception as exc:  # noqa: BLE001 -- runtime/provider failure
            return _error_result(
                thread_id=thread_id,
                model_spec=model_spec,
                message=errors.explain(exc, model_spec),
                output_format=output_format,
                tool_calls=tool_calls,
                started_stream=started_stream,
            )

    # Collect assistant text produced during this run.
    new_messages = final_messages[len(prior_messages) :]
    assistant_parts: list[str] = []
    for msg in new_messages:
        if isinstance(msg, AIMessage):
            text = _extract_ai_text(msg).strip()
            if text:
                assistant_parts.append(text)
    final_text = "\n\n".join(assistant_parts)

    result: dict[str, Any] = {
        "thread_id": thread_id,
        "text": final_text,
        "model": model_spec,
        "tool_calls": tool_calls,
        "exit_code": 0,
    }
    _emit_result(output_format, result, started_stream=started_stream)
    return 0, result


def _start_connectors() -> bool:
    """Starts the connectors (web search, browser, mcp.json) unless they run already.

    True when this call started them, so the caller stops them at the end. A
    connector that fails to start is skipped, as in the server.
    """
    from pos import mcp

    if mcp.registry.tools():
        return False
    try:
        mcp.registry.start(mcp.load_configs())
    except Exception:  # noqa: BLE001 -- the run goes on without connectors
        logging.getLogger(__name__).warning("connectors failed to start", exc_info=True)
        return False
    return True


def _stop_connectors() -> None:
    from pos import mcp

    try:
        mcp.registry.stop()
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).debug("connector shutdown", exc_info=True)


def build_parser() -> argparse.ArgumentParser:
    """Builds the argument parser for headless execution."""
    parser = argparse.ArgumentParser(
        prog="pos -p",
        description="Run a single prompt headlessly through the pos agent.",
    )
    parser.add_argument("prompt", nargs="?", default="", help="Prompt to run (or pipe via stdin)")
    parser.add_argument("-C", "--folder", default=None, help="Project folder (default: current directory)")
    parser.add_argument("-m", "--model", default=None, help="Model spec (e.g. openai:gpt-5, lmstudio:qwen3)")
    parser.add_argument(
        "--permission-mode",
        "--mode",
        dest="permission_mode",
        choices=PERMISSION_MODES,
        default=None,
        help="Permission mode, as in Claude Code (default: permissions.defaultMode, else default)",
    )
    parser.add_argument("--allowedTools", "--allowed-tools", dest="allowed_tools", nargs="+", action="extend",
                        default=[], help='Rules that run without asking, e.g. "Bash(git log *)" Edit')
    parser.add_argument("--disallowedTools", "--disallowed-tools", dest="disallowed_tools", nargs="+",
                        action="extend", default=[], help='Rules that are refused, e.g. "Bash(git push *)"')
    parser.add_argument("--dangerously-skip-permissions", dest="skip_permissions", action="store_true",
                        help="Same as --permission-mode bypassPermissions")
    parser.add_argument(
        "--sandbox-level",
        choices=config.SANDBOX_LEVELS,
        default=None,
        help="Shell sandbox: on or off (default: POS_SANDBOX, then sandbox.enabled in settings, else off); "
        "strict/local/packages/network are older names for on",
    )
    parser.add_argument(
        "--output-format",
        choices=OUTPUT_FORMATS,
        default="text",
        help="Output format: text, json, or stream-json (default: text)",
    )
    parser.add_argument("--max-turns", type=int, default=25, help="Maximum agent turns (default: 25)")
    parser.add_argument("--resume", default=None, help="Existing thread_id to resume")
    return parser


def main_from_args(args: argparse.Namespace) -> int:
    """Entry point from parsed CLI arguments.

    Reads piped `sys.stdin` when `not sys.stdin.isatty()`, validates that a
    prompt or stdin text is present, calls `run_headless`, and returns its
    exit code.
    """
    raw_prompt = getattr(args, "prompt", "")
    if isinstance(raw_prompt, (list, tuple)):
        prompt = " ".join(str(p) for p in raw_prompt)
    else:
        prompt = str(raw_prompt or "")

    stdin_text: str | None = None
    if sys.stdin is not None and not sys.stdin.isatty():
        stdin_text = sys.stdin.read()

    output_format = getattr(args, "output_format", None) or "text"
    if not _combine_prompt(prompt, stdin_text):
        print(
            "Error: prompt is empty. Provide a prompt argument or pipe input via stdin.",
            file=sys.stderr,
            flush=True,
        )
        return 1

    perm_rules.set_session_rules(list(getattr(args, "allowed_tools", None) or []),
                                 list(getattr(args, "disallowed_tools", None) or []))
    max_turns_raw = getattr(args, "max_turns", 25)
    max_turns = 25 if max_turns_raw is None else int(max_turns_raw)

    exit_code, _ = run_headless(
        prompt,
        folder=getattr(args, "folder", None),
        model=getattr(args, "model", None),
        permission_mode="bypassPermissions" if getattr(args, "skip_permissions", False)
        else getattr(args, "permission_mode", None),
        sandbox_level=getattr(args, "sandbox_level", None),
        output_format=output_format,
        max_turns=max_turns,
        resume=getattr(args, "resume", None),
        stdin_text=stdin_text,
    )
    return exit_code


def main(argv: list[str] | None = None) -> None:
    """Standalone CLI entry point (`python -m pos.headless`)."""
    args = build_parser().parse_args(argv)
    raise SystemExit(main_from_args(args))


if __name__ == "__main__":
    main()
