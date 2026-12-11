"""Tests for the sequential read-only explore subagent tool."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage

from pos.subagent import (
    MAX_LIST_ENTRIES,
    MAX_SEARCH_MATCHES,
    MAX_SNIPPET_LINES,
    make_explore_tool,
    make_read_only_tools,
)


def _tool_map(root: Path) -> dict[str, Any]:
    return {t.name: t for t in make_read_only_tools(root)}


class _FakeExploreModel:
    """Minimal chat-model double supporting bind_tools, invoke, and ainvoke."""

    def __init__(self, responses: list[AIMessage] | None = None, *, raise_on_invoke: Exception | None = None) -> None:
        self._responses = list(responses or [])
        self._raise = raise_on_invoke
        self.bound_tools: list[Any] = []
        self.calls: list[list[Any]] = []

    def bind_tools(self, tools: list[Any]) -> _FakeExploreModel:
        self.bound_tools = list(tools)
        return self

    def invoke(self, messages: list[Any], config: Any = None) -> AIMessage:
        self.calls.append(list(messages))
        if self._raise is not None:
            raise self._raise
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return self._responses[idx]

    async def ainvoke(self, messages: list[Any], config: Any = None) -> AIMessage:
        return self.invoke(messages, config)


def test_path_traversal_rejected(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "hello.txt").write_text("hi\n", encoding="utf-8")

    outside = tmp_path / "outside.txt"
    outside.write_text("top secret\n", encoding="utf-8")

    # Symlink inside workspace pointing outside
    escape_link = workspace / "escape.txt"
    escape_link.symlink_to(outside)

    tools = _tool_map(workspace)

    # Relative traversal
    assert "Refused" in tools["read_snippet"].invoke({"path": "../etc/passwd"})
    assert "Refused" in tools["read_snippet"].invoke({"path": "../outside.txt"})
    assert "Refused" in tools["list_files"].invoke({"path": ".."})

    # Absolute paths outside root_dir
    assert "Refused" in tools["read_snippet"].invoke({"path": "/etc/passwd"})
    assert "Refused" in tools["read_snippet"].invoke({"path": str(outside)})
    assert "Refused" in tools["list_files"].invoke({"path": str(tmp_path)})

    # Symlink escape
    assert "Refused" in tools["read_snippet"].invoke({"path": "escape.txt"})

    # Top-level explore_codebase path traversal check (model should never even be called)
    model = _FakeExploreModel([AIMessage(content="should not run")])
    explore = make_explore_tool(model, workspace)
    result = explore.invoke({"question": "read passwd", "path": "../etc/passwd"})
    assert "Refused" in result
    assert len(model.calls) == 0


def test_list_files_ignores_dirs_and_caps(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")

    tools = _tool_map(tmp_path)
    out = tools["list_files"].invoke({"path": "."})
    lines = out.splitlines()
    assert "src/" in lines
    assert "README.md" in lines
    for forbidden in (".git/", ".venv/", "node_modules/", "__pycache__/", ".env"):
        assert forbidden not in lines

    # Cap at MAX_LIST_ENTRIES (80)
    many = tmp_path / "many"
    many.mkdir()
    for i in range(MAX_LIST_ENTRIES + 15):
        (many / f"file_{i:03d}.txt").write_text("x\n", encoding="utf-8")
    capped = tools["list_files"].invoke({"path": "many"})
    assert f"truncated at {MAX_LIST_ENTRIES} entries" in capped
    assert len(capped.splitlines()) == MAX_LIST_ENTRIES + 1


def test_search_text_ignores_dirs_binary_and_caps(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("NEEDLE in git\n", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "mod.py").write_text("NEEDLE in venv\n", encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01NEEDLE\x00\x02")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("line1\ndef find_me():\n    return 'NEEDLE'\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("NEEDLE in txt\n", encoding="utf-8")

    tools = _tool_map(tmp_path)
    out = tools["search_text"].invoke({"query": "NEEDLE"})
    assert "src/app.py:3:" in out
    assert "notes.txt:1:" in out
    assert ".git" not in out
    assert ".venv" not in out
    assert "bin.dat" not in out

    # Glob filtering
    py_only = tools["search_text"].invoke({"query": "NEEDLE", "glob": "*.py"})
    assert "src/app.py:3:" in py_only
    assert "notes.txt" not in py_only

    # Cap at MAX_SEARCH_MATCHES (30)
    big = tmp_path / "big.txt"
    big.write_text("".join(f"MATCH_CAP line {i}\n" for i in range(MAX_SEARCH_MATCHES + 10)), encoding="utf-8")
    capped = tools["search_text"].invoke({"query": "MATCH_CAP"})
    assert f"truncated at {MAX_SEARCH_MATCHES} matches" in capped
    assert len(capped.splitlines()) == MAX_SEARCH_MATCHES + 1


def test_read_snippet_bounds_and_accuracy(tmp_path: Path) -> None:
    sample = tmp_path / "long.py"
    sample.write_text("".join(f"line_{i}\n" for i in range(1, 251)), encoding="utf-8")

    tools = _tool_map(tmp_path)
    out = tools["read_snippet"].invoke({"path": "long.py", "start_line": 10, "end_line": 12})
    assert "long.py (lines 10-12 of 250):" in out
    assert "10: line_10" in out
    assert "12: line_12" in out
    assert "13: line_13" not in out

    # Max 150 lines enforcement
    clamped = tools["read_snippet"].invoke({"path": "long.py", "start_line": 1, "end_line": 250})
    assert f"long.py (lines 1-{MAX_SNIPPET_LINES} of 250):" in clamped
    assert f"{MAX_SNIPPET_LINES}: line_{MAX_SNIPPET_LINES}" in clamped
    assert f"{MAX_SNIPPET_LINES + 1}: line_{MAX_SNIPPET_LINES + 1}" not in clamped


def test_explore_tool_runs_tool_calls_and_returns_summary(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "math_util.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )

    model = _FakeExploreModel([
        AIMessage(
            content="",
            tool_calls=[{"id": "c1", "name": "search_text", "args": {"query": "def add", "glob": "*.py"}}],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {"id": "c2", "name": "read_snippet", "args": {"path": "src/math_util.py", "start_line": 1, "end_line": 10}}
            ],
        ),
        AIMessage(content="`add` is defined in `src/math_util.py:1-2` and returns `a + b`."),
    ])

    explore = make_explore_tool(model, tmp_path, max_steps=6, max_result_chars=500)
    assert explore.name == "explore_codebase"

    result = explore.invoke({"question": "Where is add defined?"})
    assert "src/math_util.py:1-2" in result
    assert len(model.calls) == 3

    # Verify strictly the 3 read-only tools were bound
    assert {t.name for t in model.bound_tools} == {"list_files", "search_text", "read_snippet"}

    # Verify tool messages were fed back to the model
    final_messages = model.calls[-1]
    tool_msgs = [m for m in final_messages if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 2
    assert "src/math_util.py:1: def add" in str(tool_msgs[0].content)
    assert "2:     return a + b" in str(tool_msgs[1].content)


def test_explore_tool_async_and_truncation(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("X = 42\n", encoding="utf-8")
    long_answer = "A" * 500
    model = _FakeExploreModel([
        AIMessage(content="", tool_calls=[{"id": "c1", "name": "list_files", "args": {"path": "."}}]),
        AIMessage(content=long_answer),
    ])

    explore = make_explore_tool(model, tmp_path, max_steps=4, max_result_chars=120)
    result = asyncio.run(explore.ainvoke({"question": "What is in this repo?"}))
    assert len(result) <= 120
    assert "[truncated]" in result
    assert len(model.calls) == 2


def test_explore_tool_max_steps_stops_runaway_loop(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("pass\n", encoding="utf-8")
    looping_reply = AIMessage(
        content="",
        tool_calls=[{"id": "loop", "name": "list_files", "args": {"path": "."}}],
    )
    model = _FakeExploreModel([looping_reply])

    explore = make_explore_tool(model, tmp_path, max_steps=3)
    result = explore.invoke({"question": "Loop forever"})
    assert len(model.calls) == 3
    assert "max_steps=3" in result


def test_explore_tool_handles_model_error_gracefully(tmp_path: Path) -> None:
    model = _FakeExploreModel(raise_on_invoke=RuntimeError("backend unavailable"))
    explore = make_explore_tool(model, tmp_path)
    result = explore.invoke({"question": "What happens on error?"})
    assert "Explore failed" in result
    assert "backend unavailable" in result


def test_explore_stops_when_the_user_presses_stop(tmp_path: Path) -> None:
    import threading

    stop = threading.Event()
    model = _FakeExploreModel([AIMessage("", tool_calls=[{"id": "1", "name": "list_files", "args": {}}])])
    tool = make_explore_tool(model, tmp_path, stop=stop)
    stop.set()
    assert "stopped" in tool.invoke({"question": "x"}).lower()
    assert "stopped" in asyncio.run(tool.ainvoke({"question": "x"})).lower()
    assert model.calls == []  # no model call after Stop


def test_search_text_stops_after_the_file_cap(tmp_path: Path, monkeypatch) -> None:
    from pos import subagent

    for i in range(10):
        (tmp_path / f"f{i}.txt").write_text("nothing here\n")
    monkeypatch.setattr(subagent, "MAX_SEARCH_FILES", 3)
    out = _tool_map(tmp_path)["search_text"].invoke({"query": "needle"})
    assert out.startswith("No matches found.")
    assert "stopped after 3 files" in out


class _ToolCallingFake(FakeMessagesListChatModel):
    """A real chat model (so callbacks fire) that accepts bind_tools."""

    def bind_tools(self, tools: list[Any], **_: Any) -> Any:
        return self


def _explore_reply(tokens_in: int, tokens_out: int) -> AIMessage:
    return AIMessage(
        content="It lives in a.py:1.",
        usage_metadata={"input_tokens": tokens_in, "output_tokens": tokens_out, "total_tokens": tokens_in + tokens_out},
    )


def test_explore_calls_metered_as_explore_not_chat(tmp_path: Path) -> None:
    """The explorer's rounds reach the run's meter under their own kind, so
    the Usage page can show them; the turn's totals still include them."""
    from langchain_core.runnables import RunnableLambda

    from pos import meter
    from pos.subagent import make_explore_tool

    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    model = _ToolCallingFake(responses=[_explore_reply(100, 20)])
    tool = make_explore_tool(model, tmp_path)
    m = meter.UsageMeter("openai:x")

    # As in a turn: the tool runs inside a run whose callbacks hold the meter.
    RunnableLambda(lambda q: tool.invoke({"question": q})).invoke("where?", config={"callbacks": [m]})

    summary = m.summary()
    assert set(summary["breakdown"]) == {meter.EXPLORE}
    assert summary["breakdown"][meter.EXPLORE]["input_tokens"] == 100
    assert summary["input_tokens"] == 100 and summary["output_tokens"] == 20


def test_explore_async_calls_metered_as_explore(tmp_path: Path) -> None:
    from langchain_core.runnables import RunnableLambda

    from pos import meter
    from pos.subagent import make_explore_tool

    model = _ToolCallingFake(responses=[_explore_reply(50, 5)])
    tool = make_explore_tool(model, tmp_path)
    m = meter.UsageMeter("openai:x")

    async def run(q: str) -> str:
        return await tool.ainvoke({"question": q})

    asyncio.run(RunnableLambda(run).ainvoke("where?", config={"callbacks": [m]}))

    assert set(m.summary()["breakdown"]) == {meter.EXPLORE}
