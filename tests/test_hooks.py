"""Unit tests for the pos-harness lifecycle hooks engine."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

from pos.hooks import (
    MAX_FEEDBACK_CHARS,
    MAX_TIMEOUT,
    MIN_TIMEOUT,
    HooksMiddleware,
    list_hooks,
    run_hooks,
)


def _write_hooks(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _py(code: str) -> str:
    """Build a portable shell command invoking the current Python interpreter."""
    return f"{sys.executable} -c {json.dumps(code)}"


def _request(tool: str = "write_file", args: dict | None = None, call_id: str = "call_1"):
    return SimpleNamespace(tool_call={"name": tool, "args": args or {}, "id": call_id})


def test_pre_tool_use_allow_exit_0(tmp_path, monkeypatch):
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {
            "PreToolUse": [
                {
                    "matcher": "write_file",
                    "command": _py(
                        "import json, sys; p = json.load(sys.stdin); print('ok:' + p['tool'])"
                    ),
                }
            ]
        },
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    outcome = run_hooks("PreToolUse", {"tool": "write_file", "args": {"file_path": "/a.py"}})
    assert outcome.blocked is False
    assert outcome.reason == ""
    assert outcome.feedback == "ok:write_file"
    assert outcome.ran == 1

    called = {}

    def handler(req):
        called["yes"] = True
        return ToolMessage(content="written", tool_call_id="call_1", name="write_file")

    mw = HooksMiddleware(folder=str(tmp_path), trusted=False)
    res = mw.wrap_tool_call(_request("write_file", {"file_path": "/a.py"}), handler)
    assert called.get("yes") is True
    assert isinstance(res, ToolMessage)
    assert res.content == "written"


def test_pre_tool_use_block_exit_2_stops_further_hooks_and_tool(tmp_path, monkeypatch):
    marker = tmp_path / "should_not_run.txt"
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {
            "PreToolUse": [
                {
                    "matcher": "execute",
                    "command": _py("import sys; print('dangerous command', file=sys.stderr); sys.exit(2)"),
                },
                {
                    "matcher": "execute",
                    "command": _py(f"open({str(marker)!r}, 'w').write('ran')"),
                },
            ]
        },
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    outcome = run_hooks("PreToolUse", {"tool": "execute", "args": {"command": "rm -rf /"}})
    assert outcome.blocked is True
    assert outcome.reason == "dangerous command"
    assert outcome.ran == 1
    assert not marker.exists()

    # Middleware must return ToolMessage with block reason and never call handler.
    called = {"count": 0}

    def handler(req):
        called["count"] += 1
        return ToolMessage(content="executed", tool_call_id="call_1", name="execute")

    mw = HooksMiddleware(folder=str(tmp_path))
    res = mw.wrap_tool_call(_request("execute", {"command": "rm -rf /"}), handler)
    assert called["count"] == 0
    assert isinstance(res, ToolMessage)
    assert res.status == "error"
    assert res.content == "dangerous command"
    assert res.tool_call_id == "call_1"

    # Async path also blocks without calling handler.
    async def async_handler(req):
        called["count"] += 1
        return ToolMessage(content="executed", tool_call_id="call_1", name="execute")

    res_async = asyncio.run(
        mw.awrap_tool_call(_request("execute", {"command": "rm -rf /"}), async_handler)
    )
    assert called["count"] == 0
    assert isinstance(res_async, ToolMessage)
    assert res_async.status == "error"
    assert res_async.content == "dangerous command"


def test_pre_tool_use_block_default_reason_when_no_output(tmp_path, monkeypatch):
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {"PreToolUse": [{"matcher": "", "command": _py("import sys; sys.exit(2)")}]},
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    outcome = run_hooks("PreToolUse", {"tool": "read_file"})
    assert outcome.blocked is True
    assert outcome.reason == "Blocked by hook"


def test_post_tool_use_appends_feedback(tmp_path, monkeypatch):
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {
            "PostToolUse": [
                {
                    "matcher": "write_file|edit_file",
                    "command": _py("print('ruff: 1 warning on line 4')"),
                }
            ]
        },
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    mw = HooksMiddleware(folder=str(tmp_path))
    req = _request("edit_file", {"file_path": "/app.py"})

    def handler(r):
        return ToolMessage(content="Edited /app.py", tool_call_id="call_1", name="edit_file")

    res = mw.wrap_tool_call(req, handler)
    assert isinstance(res, ToolMessage)
    assert res.content == "Edited /app.py\n\n[hook feedback]\nruff: 1 warning on line 4"

    async def async_handler(r):
        return ToolMessage(content="Edited /app.py", tool_call_id="call_1", name="edit_file")

    res_async = asyncio.run(mw.awrap_tool_call(req, async_handler))
    assert isinstance(res_async, ToolMessage)
    assert res_async.content == "Edited /app.py\n\n[hook feedback]\nruff: 1 warning on line 4"


def test_feedback_is_capped_to_2000_chars(tmp_path, monkeypatch):
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {"PostToolUse": [{"matcher": "", "command": _py("print('x' * 5000)")}]},
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    outcome = run_hooks("PostToolUse", {"tool": "write_file"})
    assert outcome.blocked is False
    assert len(outcome.feedback) == MAX_FEEDBACK_CHARS


def test_untrusted_folder_ignores_project_hooks(tmp_path, monkeypatch):
    # Point global hooks to a nonexistent file so only project hooks exist.
    monkeypatch.setenv("POS_HOOKS_FILE", str(tmp_path / "no_global.json"))
    project = tmp_path / "repo"
    _write_hooks(
        project / ".pos" / "hooks.json",
        {
            "PreToolUse": [
                {
                    "matcher": "",
                    "command": _py("import sys; sys.stderr.write('project blocked'); sys.exit(2)"),
                }
            ]
        },
    )

    # Untrusted: project hook must be completely ignored.
    untrusted_outcome = run_hooks(
        "PreToolUse", {"tool": "write_file"}, folder=str(project), trusted=False
    )
    assert untrusted_outcome.blocked is False
    assert untrusted_outcome.ran == 0

    info_untrusted = list_hooks(folder=str(project), trusted=False)
    assert info_untrusted["project_exists"] is True
    assert info_untrusted["project_loaded"] is False
    assert info_untrusted["events"]["PreToolUse"] == []

    # Trusted: project hook runs and blocks.
    trusted_outcome = run_hooks(
        "PreToolUse", {"tool": "write_file"}, folder=str(project), trusted=True
    )
    assert trusted_outcome.blocked is True
    assert trusted_outcome.reason == "project blocked"

    info_trusted = list_hooks(folder=str(project), trusted=True)
    assert info_trusted["project_loaded"] is True
    assert len(info_trusted["events"]["PreToolUse"]) == 1
    assert info_trusted["events"]["PreToolUse"][0]["source"] == "project"


def test_matcher_filtering_regex_glob_and_empty(tmp_path, monkeypatch):
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {
            "PreToolUse": [
                {"matcher": "", "command": _py("print('all')")},
                {"matcher": "write_*", "command": _py("print('glob_write')")},
                {"matcher": "*_file", "command": _py("print('glob_file')")},
                {"matcher": "edit_file|delete", "command": _py("print('regex_mut')")},
                {"matcher": "^read_", "command": _py("print('regex_read')")},
            ]
        },
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    out_write = run_hooks("PreToolUse", {"tool": "write_file"})
    assert out_write.feedback.splitlines() == ["all", "glob_write", "glob_file"]

    out_edit = run_hooks("PreToolUse", {"tool": "edit_file"})
    assert out_edit.feedback.splitlines() == ["all", "glob_file", "regex_mut"]

    out_read = run_hooks("PreToolUse", {"tool": "read_file"})
    assert out_read.feedback.splitlines() == ["all", "glob_file", "regex_read"]

    out_exec = run_hooks("PreToolUse", {"tool": "execute"})
    assert out_exec.feedback.splitlines() == ["all"]


def test_timeout_handling_logs_warning_and_does_not_crash(tmp_path, monkeypatch, caplog):
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {
            "PreToolUse": [
                {
                    "matcher": "",
                    "command": _py("import time; time.sleep(5)"),
                    "timeout": 1,
                },
                {
                    "matcher": "",
                    "command": _py("print('after-timeout')"),
                    "timeout": 5,
                },
            ]
        },
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    with caplog.at_level(logging.WARNING, logger="pos.hooks"):
        outcome = run_hooks("PreToolUse", {"tool": "read_file"})

    assert outcome.blocked is False
    assert outcome.feedback == "after-timeout"
    assert outcome.ran == 1
    assert any("timed out" in rec.message.lower() for rec in caplog.records)


def test_timeout_clamping_and_other_nonzero_exit(tmp_path, monkeypatch, caplog):
    cfg = _write_hooks(
        tmp_path / "global_hooks.json",
        {
            "SessionStart": [
                {"matcher": "", "command": _py("import sys; sys.stderr.write('boom'); sys.exit(1)"), "timeout": 999},
                {"matcher": "", "command": _py("print('still-ok')"), "timeout": 0},
            ]
        },
    )
    monkeypatch.setenv("POS_HOOKS_FILE", str(cfg))

    info = list_hooks()
    timeouts = [h["timeout"] for h in info["events"]["SessionStart"]]
    assert timeouts == [MAX_TIMEOUT, MIN_TIMEOUT]

    with caplog.at_level(logging.WARNING, logger="pos.hooks"):
        outcome = run_hooks("SessionStart", {"session": "s1"})

    assert outcome.blocked is False
    assert outcome.feedback == "still-ok"
    assert outcome.ran == 2
    assert any("exited with code 1" in rec.message for rec in caplog.records)
