"""Tests for the headless / scriptable CLI runner (src/pos/headless.py)."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import config, headless

_REAL_START_CONNECTORS = headless._start_connectors


class ScriptedModel(BaseChatModel):
    """Fake chat model that records calls and returns scripted AIMessages."""

    replies: list[AIMessage]
    seen_messages: list[list[BaseMessage]] = []
    call_index: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ScriptedModel":
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        idx = min(self.call_index, len(self.replies) - 1)
        self.call_index += 1
        return ChatResult(generations=[ChatGeneration(message=self.replies[idx])])


@pytest.fixture(autouse=True)
def _no_real_connectors(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests don't start the real connector processes (browser, search)."""
    monkeypatch.setattr(headless, "_start_connectors", lambda: False)


def _install_model(monkeypatch: pytest.MonkeyPatch, *replies: AIMessage) -> ScriptedModel:
    model = ScriptedModel(replies=list(replies), seen_messages=[])
    monkeypatch.setattr(config, "build_model", lambda *args, **kwargs: model)
    return model


def test_run_headless_text_format(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    _install_model(monkeypatch, AIMessage(content="Hello from headless!"))
    cp = InMemorySaver()

    code, result = headless.run_headless(
        "Say hello",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        output_format="text",
        checkpointer=cp,
    )

    out = capsys.readouterr().out
    assert code == 0
    assert result["exit_code"] == 0
    assert result["text"] == "Hello from headless!"
    assert result["model"] == "lmstudio:test-model"
    assert result["tool_calls"] == []
    assert result["thread_id"]
    assert out.strip() == "Hello from headless!"


def test_run_headless_json_format_with_tool_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    (tmp_path / "hello.txt").write_text("world", encoding="utf-8")
    _install_model(
        monkeypatch,
        AIMessage(
            content="",
            tool_calls=[{"id": "call_ls_1", "name": "ls", "args": {"path": "/"}}],
        ),
        AIMessage(content="Found hello.txt."),
    )
    cp = InMemorySaver()

    code, result = headless.run_headless(
        "List files",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        output_format="json",
        checkpointer=cp,
    )

    out = capsys.readouterr().out.strip()
    payload = json.loads(out)
    assert code == 0
    assert payload == result
    assert set(payload.keys()) == {"thread_id", "text", "model", "tool_calls", "exit_code"}
    assert payload["exit_code"] == 0
    assert payload["text"] == "Found hello.txt."
    assert payload["model"] == "lmstudio:test-model"
    assert len(payload["tool_calls"]) == 1
    assert payload["tool_calls"][0]["name"] == "ls"
    assert payload["tool_calls"][0]["args"] == {"path": "/"}


def test_run_headless_stream_json_format(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    (tmp_path / "note.md").write_text("hi", encoding="utf-8")
    _install_model(
        monkeypatch,
        AIMessage(
            content="",
            tool_calls=[{"id": "call_ls_2", "name": "ls", "args": {"path": "/"}}],
        ),
        AIMessage(content="Done listing."),
    )
    cp = InMemorySaver()

    code, result = headless.run_headless(
        "List files",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        output_format="stream-json",
        checkpointer=cp,
    )

    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert code == 0
    assert result["exit_code"] == 0
    assert len(lines) == 3
    assert lines[0]["type"] == "start"
    assert lines[0]["thread_id"] == result["thread_id"]
    assert lines[0]["model"] == "lmstudio:test-model"
    assert lines[1]["type"] == "tool"
    assert lines[1]["name"] == "ls"
    assert lines[1]["args"] == {"path": "/"}
    assert lines[2]["type"] == "done"
    assert lines[2]["thread_id"] == result["thread_id"]
    assert lines[2]["text"] == "Done listing."
    assert lines[2]["exit_code"] == 0


def test_run_headless_combines_stdin_and_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    model = _install_model(monkeypatch, AIMessage(content="Summarized."))
    cp = InMemorySaver()

    code, result = headless.run_headless(
        "Summarize this:",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        stdin_text="alpha\nbeta",
        checkpointer=cp,
    )

    capsys.readouterr()
    assert code == 0
    assert result["text"] == "Summarized."
    human_msgs = [m for m in model.seen_messages[0] if isinstance(m, HumanMessage)]
    assert human_msgs
    assert human_msgs[-1].content == "Summarize this:\n\nalpha\nbeta"


def test_run_headless_resume_reuses_thread_and_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    model1 = _install_model(monkeypatch, AIMessage(content="Remembered: blue."))
    cp = InMemorySaver()

    code1, res1 = headless.run_headless(
        "My favorite color is blue.",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        checkpointer=cp,
    )
    assert code1 == 0
    thread_id = res1["thread_id"]

    model2 = _install_model(monkeypatch, AIMessage(content="Your favorite color is blue."))
    code2, res2 = headless.run_headless(
        "What is my favorite color?",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        resume=thread_id,
        checkpointer=cp,
    )

    capsys.readouterr()
    assert code2 == 0
    assert res2["thread_id"] == thread_id
    assert res2["text"] == "Your favorite color is blue."
    # Second invocation received the prior conversation turn from the checkpointer.
    contents = [m.content for m in model2.seen_messages[0] if isinstance(m, (HumanMessage, AIMessage))]
    assert "My favorite color is blue." in contents
    assert "Remembered: blue." in contents
    assert "What is my favorite color?" in contents
    assert len(model1.seen_messages) == 1


def test_run_headless_misconfigured_model_returns_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    code, result = headless.run_headless(
        "Hello",
        folder=str(tmp_path),
        model="unknown_provider:some-model",
        output_format="json",
        checkpointer=InMemorySaver(),
    )

    out = capsys.readouterr().out.strip()
    payload = json.loads(out)
    assert code == 1
    assert result["exit_code"] == 1
    assert payload["exit_code"] == 1
    assert "error" in payload and payload["error"]


def test_run_headless_empty_model_returns_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr(config, "MODEL_NAME", "")
    code, result = headless.run_headless(
        "Hello",
        folder=str(tmp_path),
        model="",
        output_format="text",
        checkpointer=InMemorySaver(),
    )

    err = capsys.readouterr().err
    assert code == 1
    assert result["exit_code"] == 1
    assert "No model configured" in err


def test_run_headless_invalid_folder_returns_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    missing = tmp_path / "does-not-exist"
    code, result = headless.run_headless(
        "Hello",
        folder=str(missing),
        model="lmstudio:test-model",
        checkpointer=InMemorySaver(),
    )

    err = capsys.readouterr().err
    assert code == 1
    assert result["exit_code"] == 1
    assert "Not a directory" in err


def test_run_headless_default_sqlite_checkpointer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    # conftest.py redirects db.DB_DIR / db.DB_PATH to a throwaway tmp folder.
    _install_model(monkeypatch, AIMessage(content="Saved in sqlite."))

    code, result = headless.run_headless(
        "Persist me",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        output_format="text",
    )

    assert code == 0
    assert result["text"] == "Saved in sqlite."
    assert capsys.readouterr().out.strip() == "Saved in sqlite."


def test_main_from_args_reads_piped_stdin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    model = _install_model(monkeypatch, AIMessage(content="Processed stdin."))

    class PipedStdin(io.StringIO):
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("sys.stdin", PipedStdin("piped body"))
    args = argparse.Namespace(
        prompt="Explain:",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        permission_mode="auto",
        sandbox_level=None,
        output_format="text",
        max_turns=5,
        resume=None,
    )

    code = headless.main_from_args(args)
    out = capsys.readouterr().out.strip()
    assert code == 0
    assert out == "Processed stdin."
    human_msgs = [m for m in model.seen_messages[0] if isinstance(m, HumanMessage)]
    assert human_msgs[-1].content == "Explain:\n\npiped body"


def test_main_from_args_rejects_empty_prompt_and_tty_stdin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    class TtyStdin(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", TtyStdin(""))
    args = argparse.Namespace(
        prompt="",
        folder=str(tmp_path),
        model="lmstudio:test-model",
        permission_mode="auto",
        sandbox_level=None,
        output_format="text",
        max_turns=5,
        resume=None,
    )

    code = headless.main_from_args(args)
    err = capsys.readouterr().err
    assert code == 1
    assert "empty" in err.lower()



def test_headless_runs_start_and_stop_the_connectors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Connectors started only in the server, so `pos -p` had no web search or browser tools."""
    from pos import mcp

    events: list[str] = []
    monkeypatch.setattr(headless, "_start_connectors", _REAL_START_CONNECTORS)
    monkeypatch.setattr(mcp.registry, "tools", lambda: [])
    monkeypatch.setattr(mcp, "load_configs", lambda: [])
    monkeypatch.setattr(mcp.registry, "start", lambda configs: events.append("start"))
    monkeypatch.setattr(mcp.registry, "stop", lambda: events.append("stop"))
    _install_model(monkeypatch, AIMessage(content="ok"), AIMessage(content="ok"))
    code, _ = headless.run_headless("hi", folder=str(tmp_path), model="lmstudio:m", checkpointer=InMemorySaver())
    assert code == 0 and events == ["start", "stop"]
    events.clear()
    headless.run_headless("hi", folder=str(tmp_path), model="lmstudio:m", checkpointer=InMemorySaver(), connectors=False)
    assert events == []


def test_run_headless_respects_folder_trust(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Untrusted folders must not be blindly trusted in headless mode."""
    from pos import folders

    proj = tmp_path / "untrusted_repo"
    proj.mkdir()
    seen: dict[str, Any] = {}
    orig_build = headless.agent_mod.build_agent

    def spy_build(*args, **kwargs):
        seen.update(kwargs)
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(headless.agent_mod, "build_agent", spy_build)
    _install_model(monkeypatch, AIMessage(content="ok"))

    code, _ = headless.run_headless("hi", folder=str(proj), model="lmstudio:m", checkpointer=InMemorySaver())
    assert code == 0
    assert seen["trusted"] is False

    # Once the folder is trusted, run_headless passes trusted=True.
    folders.remember(str(proj))
    folders.trust_folder(str(proj))
    seen.clear()
    _install_model(monkeypatch, AIMessage(content="ok"))
    code, _ = headless.run_headless("hi", folder=str(proj), model="lmstudio:m", checkpointer=InMemorySaver())
    assert code == 0
    assert seen["trusted"] is True
