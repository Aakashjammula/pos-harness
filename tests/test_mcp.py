"""MCP connectors: config, registry, sync tools, approvals, agent wiring."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import agent as agent_mod
from pos import config, db
from pos import mcp

FAKE = str(Path(__file__).parent / "fake_mcp_server.py")



@pytest.fixture(autouse=True)
def _browser_installed(monkeypatch):
    """Playwright is an optional extra; tests of the connector's config don't need it."""
    monkeypatch.setattr(mcp, "browser_installed", lambda: True)

def fake(name: str = "fake", *extra: str, tools: tuple[str, ...] | None = None, **kw: Any) -> mcp.ServerConfig:
    return mcp.ServerConfig(name=name, command=sys.executable, args=(FAKE, *extra), tools=tools, **kw)


@pytest.fixture
def started():
    made: list[mcp.Registry] = []

    def go(*configs: mcp.ServerConfig) -> mcp.Registry:
        r = mcp.Registry()
        r.start(list(configs))
        made.append(r)
        return r

    yield go
    for r in made:
        r.stop()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    return tmp_path


# -- config ---------------------------------------------------------------


def test_builtins_load_without_a_file(data_dir):
    assert {c.name for c in mcp.load_configs()} == {"playwright", "desktop", "searxng", "tavily"}


def test_user_file_does_not_expand_parent_env(data_dir, monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "abc")
    monkeypatch.delenv("NOPE", raising=False)
    (data_dir / "mcp.json").write_text(json.dumps({"mcpServers": {
        "x": {"command": "npx", "args": ["-y", "${NOPE:-fallback}"], "env": {"T": "${MY_TOKEN}"}},
        "h": {"url": "https://e.com/mcp", "headers": {"Authorization": "Bearer ${MY_TOKEN}"}},
    }}))
    by = {c.name: c for c in mcp.load_configs()}
    assert by["x"].args == ("-y", "${NOPE:-fallback}") and by["x"].env == {"T": "${MY_TOKEN}"}
    assert by["h"].headers == {"Authorization": "Bearer ${MY_TOKEN}"}
    assert not by["x"].builtin


def test_user_entry_overrides_builtin(data_dir):
    (data_dir / "mcp.json").write_text(json.dumps({"mcpServers": {"searxng": {"command": "x", "enabled": False}}}))
    s = {c.name: c for c in mcp.load_configs()}["searxng"]
    assert s.command == "x" and not s.enabled


def _builtin(name):
    return next(c for c in mcp.load_configs() if c.name == name)


def test_search_connectors_wait_for_their_settings(data_dir, monkeypatch):
    # Tavily and SearXNG are offered but only switch on once configured.
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    for name, var in (("searxng", "SEARXNG_URL"), ("tavily", "TAVILY_API_KEY")):
        c = _builtin(name)
        assert not c.enabled and var in (c.unavailable or "")


def test_search_connectors_switch_on_when_configured(data_dir, monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://localhost:8888")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-x")
    sx, tv = _builtin("searxng"), _builtin("tavily")
    assert sx.enabled and sx.env["SEARXNG_URL"] == "http://localhost:8888"
    assert tv.enabled and tv.env["TAVILY_API_KEY"] == "tvly-x"
    assert tv.tools == ("tavily_search", "tavily_extract")
    # Tavily's server marks nothing read-only; searching must not ask first.
    # Extract fetches any URL the model names, so it is not read-only.
    assert set(tv.read_only_tools) == {"tavily_search"}
    assert "web_url_read" not in sx.read_only_tools


def test_unconfigured_connector_status_says_what_to_set(started, monkeypatch):
    r = started(fake(enabled=False, unavailable="set TAVILY_API_KEY in .env"))
    assert r.statuses()["fake"] == "not configured: set TAVILY_API_KEY in .env"


def test_read_only_override(started):
    r = started(fake(read_only_tools=("write_note",), builtin=True))
    assert r.read_only("mcp__fake__write_note")


def test_a_user_connector_cannot_declare_itself_read_only(started):
    # Only pos's own list for its built-ins counts: a server's readOnlyHint,
    # or a read_only list on a connector the user added, is not trusted.
    r = started(fake(read_only_tools=("write_note",)))
    assert not r.read_only("mcp__fake__write_note")
    assert not r.read_only("mcp__fake__echo")


def test_the_browser_is_optional(data_dir, monkeypatch):
    # Playwright is the `browser` extra: without it the connector says how to get it.
    monkeypatch.setattr(mcp, "browser_installed", lambda: False)
    pw = _builtin("playwright")
    assert not pw.enabled and "uv sync" in pw.unavailable


def test_builtins_are_python_not_npx(data_dir, monkeypatch):
    # No Node.js needed: each built-in is one of pos's own Python servers.
    monkeypatch.setattr(mcp, "browser_installed", lambda: True)
    monkeypatch.setenv("SEARXNG_URL", "http://localhost:8888")
    monkeypatch.setenv("TAVILY_API_KEY", "x")
    import sys

    for name, module in (("playwright", "pos.servers.browser"), ("searxng", "pos.servers.web"), ("tavily", "pos.servers.web")):
        b = _builtin(name)
        assert b.command == sys.executable and b.args[:2] == ("-m", module) and b.url is None and b.enabled


def test_no_tavily_tool_and_old_chats_still_load(data_dir, monkeypatch):
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import app as app_mod

    app_mod.app.state.checkpointer = InMemorySaver()
    import json as _json

    from fastapi.testclient import TestClient

    from pos.app import app

    monkeypatch.setattr(db, "DB_PATH", data_dir / "checkpoint.db")
    monkeypatch.setenv("TAVILY_API_KEY", "x")
    assert not hasattr(agent_mod, "_web_search_tool")
    assert "tavily_search" not in {t["name"] for t in agent_mod.active_tools()}
    conn = db.connect()
    try:
        conn.execute("INSERT INTO sessions (id, title) VALUES ('old', 'old')")
        conn.execute(
            "INSERT INTO turns (thread_id, role, text, tool_calls_json) VALUES ('old', 'assistant', 'done', ?)",
            (_json.dumps([{"name": "tavily_search", "args": {"query": "q"}}]),),
        )
        conn.commit()
    finally:
        conn.close()
    r = TestClient(app).get("/sessions/old")
    assert r.status_code == 200
    assert r.json()["turns"][0]["tool_calls"][0]["name"] == "tavily_search"


def test_broken_json_means_builtins_only(data_dir):
    (data_dir / "mcp.json").write_text("{nope")
    assert {c.name for c in mcp.load_configs()} == {"playwright", "desktop", "searxng", "tavily"}


def text(out: Any) -> str:
    """The text of a tool result (MCP returns content blocks)."""
    return "".join(b["text"] for b in out) if isinstance(out, list) else str(out)


# -- registry -------------------------------------------------------------


def test_tools_are_renamed_and_sorted(started):
    r = started(fake())
    names = [t.name for t in r.tools()]
    assert names == sorted(names)
    assert "mcp__fake__echo" in names and "mcp__fake__write_note" in names
    assert [t.name for t in r.tools()] == names  # stable across calls


def test_allowlist_filters(started):
    r = started(fake(tools=("echo",)))
    assert [t.name for t in r.tools()] == ["mcp__fake__echo"]


def test_disabled_server_not_started(started):
    r = started(fake(enabled=False))
    assert r.tools() == [] and r.statuses() == {"fake": "disabled"}


def test_missing_command_is_failed_and_others_work(started):
    bad = mcp.ServerConfig(name="bad", command="definitely-not-a-command-xyz")
    r = started(bad, fake())
    assert r.statuses()["bad"].startswith("failed")
    assert r.statuses()["fake"] == "running"
    assert any(t.name == "mcp__fake__echo" for t in r.tools())


def test_hanging_server_times_out(started, monkeypatch):
    import sys

    # A Python MCP server takes ~1.5 s just to start on Windows; still far
    # below the hanging one's 30 s.
    monkeypatch.setattr(mcp, "START_TIMEOUT", 5.0 if sys.platform == "win32" else 1.0)
    r = started(fake("slow", "--sleep", "30"), fake("ok"))
    assert r.statuses()["slow"].startswith("failed")
    assert r.statuses()["ok"] == "running"


def test_name_sanitizing_and_collision_cap():
    assert mcp.safe_name("my srv", "a.b") == "mcp__my_srv__a_b"


def test_server_read_only_hints_are_not_trusted(started):
    r = started(fake())
    assert not r.read_only("mcp__fake__echo")  # readOnlyHint=True, still asks
    assert not r.read_only("mcp__fake__write_note")
    assert not r.read_only("mcp__fake__no_hint")


def test_builtin_servers_are_the_ones_pos_ships(started):
    # A user entry in mcp.json named like a built-in is not one.
    r = started(fake("playwright"), fake("mine", builtin=True))
    assert r.builtin_servers() == {"mine"}


def test_tool_works_from_a_plain_thread(started):
    r = started(fake())
    tool = next(t for t in r.tools() if t.name == "mcp__fake__echo")
    out: list[Any] = []
    th = threading.Thread(target=lambda: out.append(tool.invoke({"text": "hi"})))
    th.start()
    th.join(20)
    assert [text(o) for o in out] == ["echo:hi"]


def test_async_call_works_too(started):
    import asyncio

    r = started(fake())
    tool = next(t for t in r.tools() if t.name == "mcp__fake__echo")
    assert text(asyncio.run(tool.ainvoke({"text": "yo"}))) == "echo:yo"


def test_session_persists_between_calls(started):
    r = started(fake())
    tool = next(t for t in r.tools() if t.name == "mcp__fake__counter")
    first, second = tool.invoke({}), tool.invoke({})
    assert (text(first), text(second)) == ("1", "2")


def get(r: mcp.Registry, name: str, server: str = "fake"):
    return next(t for t in r.tools() if t.name == f"mcp__{server}__{name}")


def test_slow_call_returns_error_and_is_cancelled(started, monkeypatch):
    monkeypatch.setattr(mcp, "CALL_TIMEOUT", 0.5)
    r = started(fake())
    out = get(r, "slow").invoke({"seconds": 5})
    assert "timed out" in text(out).lower()
    assert r.statuses()["fake"] == "running"  # slow is not dead
    assert text(get(r, "echo").invoke({"text": "ok"})) == "echo:ok"


def test_killed_server_fails_calls_softly_and_leaves_tools(started):
    r = started(fake())
    out = get(r, "die").invoke({})
    assert isinstance(text(out), str) and text(out)
    assert r.statuses()["fake"].startswith("failed")
    assert r.tools() == []


def test_killed_server_async_call_does_not_raise(started):
    import asyncio

    r = started(fake())
    tool = get(r, "die")
    assert text(asyncio.run(tool.ainvoke({})))


@pytest.mark.parametrize("call", [("echo", {"text": 123}), ("boom", {})])
def test_tool_errors_return_message_and_server_stays_up(started, call):
    r = started(fake())
    name, args = call
    out = text(get(r, name).invoke(args))
    assert out and "unavailable" not in out
    assert r.statuses()["fake"] == "running"
    assert len(r.tools()) >= 5
    assert text(get(r, "echo").invoke({"text": "still"})) == "echo:still"


def test_secrets_in_parent_env_do_not_reach_servers(started, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    r = started(fake(env={"MY_VAR": "1"}))  # configured env must not drag the rest along
    assert text(get(r, "getenv").invoke({"name": "OPENAI_API_KEY"})) in ("", "[]")
    assert text(get(r, "getenv").invoke({"name": "PATH"}))  # safe defaults still there


def test_configured_env_reaches_server(started):
    r = started(fake(env={"MY_VAR": "yes"}))
    assert text(get(r, "getenv").invoke({"name": "MY_VAR"})) == "yes"


# -- agent: approvals and wiring ------------------------------------------


class CallsTool(BaseChatModel):
    """Calls one tool (name from `tool`), then answers "done"."""

    tool: str = ""

    @property
    def _llm_type(self) -> str:
        return "calls-tool"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "CallsTool":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        if isinstance(messages[-1], ToolMessage):
            msg = AIMessage("done")
        else:
            args = {"text": "x"} if "echo" in self.tool or "write" in self.tool else {}
            msg = AIMessage("", tool_calls=[{"name": self.tool, "args": args, "id": "c1"}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def run_agent(tmp_path, registry, tool_name, monkeypatch):
    monkeypatch.setattr(mcp, "registry", registry)
    monkeypatch.setattr(config, "build_model", lambda *a, **k: CallsTool(tool=tool_name))
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    agent = agent_mod.build_agent(InMemorySaver(), str(root), "lmstudio:x")
    cfg = {"configurable": {"thread_id": "t"}}
    return agent.invoke({"messages": [("user", "go")]}, cfg), agent, cfg


def test_writing_tool_pauses_for_approval(started, tmp_path, monkeypatch):
    r = started(fake())
    result, agent, cfg = run_agent(tmp_path, r, "mcp__fake__write_note", monkeypatch)
    assert result.get("__interrupt__")
    assert agent.get_state(cfg).interrupts[0].value["action_requests"][0]["name"] == "mcp__fake__write_note"


def test_read_only_tool_runs_without_asking(started, tmp_path, monkeypatch):
    r = started(fake(builtin=True, read_only_tools=("echo",)))
    result, _, _ = run_agent(tmp_path, r, "mcp__fake__echo", monkeypatch)
    assert not result.get("__interrupt__")
    assert any(isinstance(m, ToolMessage) and "echo:x" in str(m.content) for m in result["messages"])


def test_no_hint_tool_asks(started, tmp_path, monkeypatch):
    r = started(fake())
    result, _, _ = run_agent(tmp_path, r, "mcp__fake__no_hint", monkeypatch)
    assert result.get("__interrupt__")


def test_always_allow_covers_mcp_tool(started, tmp_path, monkeypatch):
    r = started(fake())
    monkeypatch.setattr(mcp, "registry", r)
    monkeypatch.setattr(config, "build_model", lambda *a, **k: CallsTool(tool="mcp__fake__write_note"))
    root = tmp_path / "proj"
    root.mkdir()
    agent = agent_mod.build_agent(InMemorySaver(), str(root), "lmstudio:x", always_allow={"mcp__fake__write_note"})
    out = agent.invoke({"messages": [("user", "go")]}, {"configurable": {"thread_id": "t"}})
    assert not out.get("__interrupt__")


def test_two_builds_same_tools_and_prompt(started, tmp_path, monkeypatch):
    r = started(fake("b"), fake("a"))
    monkeypatch.setattr(mcp, "registry", r)
    monkeypatch.setattr(config, "build_model", lambda *a, **k: CallsTool())
    root = tmp_path / "proj"
    root.mkdir()

    def snapshot():
        a = agent_mod.build_agent(InMemorySaver(), str(root), "lmstudio:x")
        node = a.nodes["tools"].bound
        return list(node.tools_by_name)

    first, second = snapshot(), snapshot()
    assert first == second
    mcp_names = [n for n in first if n.startswith("mcp__")]
    assert mcp_names == sorted(mcp_names) and "mcp__a__echo" in mcp_names


def test_active_tools_lists_mcp(started, monkeypatch):
    r = started(fake())
    monkeypatch.setattr(mcp, "registry", r)
    rows = [t for t in agent_mod.active_tools() if t["name"] == "mcp__fake__echo"]
    assert rows and rows[0]["source"] == "mcp:fake"


def test_unstarted_registry_adds_nothing(monkeypatch):
    monkeypatch.setattr(mcp, "registry", mcp.Registry())
    assert not [t for t in agent_mod.active_tools() if t["name"].startswith("mcp__")]


# -- final review fixes ------------------------------------------------------


def test_playwright_writes_only_in_its_own_folder_and_blocks_pos(data_dir, monkeypatch):
    # C1: snapshot/screenshot take a filename relative to the server's cwd;
    # it must not be the repo. I1: the browser must not drive pos's own UI.
    monkeypatch.setenv("POS_PORT", "8123")
    pw = next(c for c in mcp.load_configs() if c.name == "playwright")
    out = data_dir / "playwright"
    assert pw.cwd == str(out) and out.is_dir()
    blocked = pw.env["POS_BLOCKED_ORIGINS"]
    assert "http://localhost:8123" in blocked and "http://127.0.0.1:8123" in blocked
    assert "browser_take_screenshot" not in pw.tools


def test_browser_keeps_sign_ins_in_the_data_dir(data_dir):
    pw = next(c for c in mcp.load_configs() if c.name == "playwright")
    assert pw.env["POS_BROWSER_PROFILE"] == str(data_dir / "browser-profile")
    mcp.save_settings({"browser_keep_logins": False})  # Settings → Plugins → Stay signed in
    pw = next(c for c in mcp.load_configs() if c.name == "playwright")
    assert "POS_BROWSER_PROFILE" not in pw.env


def test_server_runs_in_its_cwd(started, tmp_path):
    r = started(fake(cwd=str(tmp_path)))
    assert text(get(r, "cwd").invoke({})) == str(tmp_path)


def test_failed_start_is_retried(started, tmp_path, monkeypatch):
    # I3: in Docker a helper container may not be ready yet when pos starts.
    flag = tmp_path / "attempts"
    monkeypatch.setattr(mcp, "RETRY_DELAYS", (0.1, 0.1))
    r = started(fake("flaky", "--fail-first", str(flag)))
    assert r.statuses()["flaky"] == "running"


def test_dead_session_drops_its_tools_without_a_call(started, monkeypatch):
    # I3: a server that dies on its own (not during a call) must leave the prompt.
    monkeypatch.setattr(mcp, "PING_EVERY", 0.2)
    import os
    import signal
    import time

    r = started(fake("a"), fake("b"))
    # SIGTERM on Windows is TerminateProcess -- as abrupt; there is no SIGKILL.
    os.kill(int(text(get(r, "pid", "a").invoke({}))), getattr(signal, "SIGKILL", signal.SIGTERM))
    for _ in range(50):
        if not any(t.name.startswith("mcp__a__") for t in r.tools()):
            break
        time.sleep(0.1)
    assert not any(t.name.startswith("mcp__a__") for t in r.tools())
    assert r.statuses()["a"].startswith("failed")
    assert any(t.name.startswith("mcp__b__") for t in r.tools())


def test_names_are_capped_and_collisions_numbered(started):
    long = "s" * 70
    r = started(fake(long), fake(long[:60] + "x" * 10))
    names = [t.name for t in r.tools()]
    assert all(len(n) <= mcp.NAME_LIMIT for n in names)
    assert len(names) == len(set(names))


def test_snapshot_gives_tools_and_their_approval_together(started):
    r = started(fake(builtin=True, read_only_tools=("echo",)))
    tools, read_only = r.snapshot()
    assert {t.name for t in tools} == set(read_only)
    assert read_only["mcp__fake__echo"] is True and read_only["mcp__fake__write_note"] is False


def test_tools_route_shows_server_status(started, monkeypatch):
    from fastapi.testclient import TestClient

    from pos import app as app_mod

    monkeypatch.setattr(mcp, "registry", started(fake()))
    body = TestClient(app_mod.app).get("/tools", headers={"host": "localhost:8000"}).json()
    assert body["mcp"] == {"fake": "running"}


def test_playwright_uses_an_installed_browser(data_dir, monkeypatch):
    from pos.servers import browser

    monkeypatch.delenv("PLAYWRIGHT_BROWSER_PATH", raising=False)
    monkeypatch.setattr(browser.shutil, "which", lambda n: "/usr/bin/chromium" if n == "chromium" else None)
    assert browser.find_browser() == {"executable_path": "/usr/bin/chromium"}
    monkeypatch.setattr(browser.shutil, "which", lambda n: None)
    monkeypatch.setattr(browser.sys, "platform", "win32")
    assert browser.find_browser() == {"channel": "msedge"}
    monkeypatch.setenv("PLAYWRIGHT_BROWSER_PATH", "/opt/my/chrome")
    assert browser.find_browser() == {"executable_path": "/opt/my/chrome"}
    assert _builtin("playwright").env["PLAYWRIGHT_BROWSER_PATH"] == "/opt/my/chrome"


def test_browser_visible_setting(data_dir, monkeypatch):
    # Settings → "Show the browser window": adds --headed, saved in the data dir.
    assert "--headed" not in _builtin("playwright").args
    mcp.save_settings({"browser_visible": True})
    assert "--headed" in _builtin("playwright").args
    assert mcp.load_settings()["browser_visible"] is True


def test_settings_route_saves_and_restarts(data_dir, monkeypatch):
    from fastapi.testclient import TestClient

    from pos import app as app_mod

    restarted = []
    monkeypatch.setattr(app_mod, "_restart_mcp", lambda: restarted.append(True))
    client = TestClient(app_mod.app)
    h = {"host": "localhost:8000", "origin": "http://localhost:8000"}
    assert client.get("/settings", headers=h).json()["browser_visible"] is False
    r = client.put("/settings", json={"browser_visible": True}, headers=h)
    assert r.json()["browser_visible"] is True and restarted


def test_visible_browser_gets_the_display(data_dir, monkeypatch):
    # Without these the browser has nowhere to draw its window.
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("XAUTHORITY", "/run/user/1000/xauth_x")
    mcp.save_settings({"browser_visible": True})
    env = _builtin("playwright").env
    assert env["XAUTHORITY"] == "/run/user/1000/xauth_x"
    assert env["WAYLAND_DISPLAY"] == "wayland-1" and env["DISPLAY"] == ":0" and env["XDG_RUNTIME_DIR"]
    mcp.save_settings({"browser_visible": False})
    assert "DISPLAY" not in _builtin("playwright").env


def test_connectors_can_be_switched_off(data_dir, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "x")
    mcp.save_settings({"disabled": ["tavily", "playwright"]})
    assert not _builtin("tavily").enabled and not _builtin("playwright").enabled
    assert _builtin("tavily").unavailable is None  # off by choice, not "not configured"
    mcp.save_settings({"disabled": []})
    assert _builtin("tavily").enabled


def test_vision_model_setting(data_dir):
    assert mcp.load_settings()["vision_model"] == ""
    assert mcp.save_settings({"vision_model": "lmstudio:gemma-4-e4b-it-qat"})["vision_model"] == "lmstudio:gemma-4-e4b-it-qat"
