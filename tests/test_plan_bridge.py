"""The Claude and ChatGPT plan providers: how an agent program's tool loop
becomes a chat model. No program and no network: a scripted session stands in."""

from __future__ import annotations

from dataclasses import replace
import json
import types

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from pos import claude_plan, codex_plan, config, guards, models as models_mod, plan_bridge, pricing, providers

TOOLS = [{"type": "function", "function": {"name": "weather", "description": "w", "parameters": {"type": "object", "properties": {}}}}]


class Scripted(plan_bridge.Session):
    def __init__(self, replies):
        super().__init__()
        self.replies = list(replies)
        self.log = []
        self.closed = False

    def _play(self):
        for event in self.replies.pop(0):
            self.events.put(event)

    def start(self, history, new):
        self.log.append(("start", len(history), [m.content for m in new]))
        self._play()

    def send(self, new):
        self.log.append(("send", [m.content for m in new]))
        self._play()

    def resolve(self, results):
        self.log.append(("resolve", [m.tool_call_id for m in results]))
        self._play()

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _clean_pool():
    plan_bridge.pool.clear()
    yield
    plan_bridge.pool.clear()


def _model(*scripts):
    made = []

    class Fake(plan_bridge.PlanChatModel):
        def new_session(self, system, tools):
            made.append(Scripted(scripts[len(made)]))
            return made[-1]

    return Fake(model="m").bind_tools(TOOLS), made


CALLS = [("tool", "a", "weather", {"city": "Paris"}), ("tool", "b", "weather", {"city": "Rome"}), ("pause", None)]
DONE = [("text", "Sun"), ("text", "ny"), ("end", {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7})]


def test_tool_calls_come_back_and_results_go_to_the_waiting_session():
    model, made = _model([CALLS, DONE, DONE])
    talk = [SystemMessage("s"), HumanMessage("weather?")]
    reply = model.invoke(talk)
    assert [(c["id"], c["name"], c["args"]) for c in reply.tool_calls] == [
        ("a", "weather", {"city": "Paris"}), ("b", "weather", {"city": "Rome"})]
    talk += [reply, ToolMessage("21C", tool_call_id="a"), ToolMessage("25C", tool_call_id="b")]
    final = model.invoke(talk)
    assert final.text == "Sunny" and final.usage_metadata["input_tokens"] == 5
    # The next question goes to the same session, only the new message.
    model.invoke([*talk, final, HumanMessage("thanks")])
    assert len(made) == 1
    assert made[0].log == [("start", 0, ["weather?"]), ("resolve", ["a", "b"]), ("send", ["thanks"])]


@pytest.mark.parametrize("change", ["system", "edited", "partial", "message_after_results"])
def test_a_conversation_the_session_has_not_seen_starts_a_new_one(change):
    model, made = _model([CALLS], [DONE])
    system, first = SystemMessage("s"), HumanMessage("weather?")
    reply = model.invoke([system, first])
    results = [ToolMessage("21C", tool_call_id="a"), ToolMessage("25C", tool_call_id="b")]
    if change == "system":
        system = SystemMessage("other")
    elif change == "edited":
        first = HumanMessage("weather now?")
    elif change == "partial":
        results = results[:1]
    else:
        results.append(HumanMessage("never mind"))
    model.invoke([system, first, reply, *results])
    assert len(made) == 2 and made[1].log[0][0] == "start"


def test_stopping_mid_reply_ends_the_program():
    model, made = _model([[("text", "one"), ("text", "two"), ("end", None)]])
    stream = model.stream([HumanMessage("count")])
    next(stream)
    stream.close()
    assert made[0].closed and not plan_bridge.pool._waiting


def test_an_error_is_raised_and_ends_the_program():
    model, made = _model([[("error", "Claude: limit reached")]])
    with pytest.raises(plan_bridge.PlanError, match="limit reached"):
        model.invoke([HumanMessage("hi")])
    assert made[0].closed


def test_the_pool_drops_idle_sessions_before_ones_running_a_tool():
    pool = plan_bridge._Pool()
    waiting = [Scripted([]) for _ in range(plan_bridge.MAX_WAITING + 1)]
    waiting[0].pending = {"a"}
    for s in waiting:
        pool.park(s)
    assert [s.closed for s in waiting] == [False, True] + [False] * (plan_bridge.MAX_WAITING - 1)
    waiting[2].expires = 0
    pool.sweep()
    assert waiting[2].closed
    pool.clear()


def test_thinking_is_streamed_but_kept_out_of_the_reply_text():
    model, _ = _model([[("thinking", "hmm"), *DONE]])
    reply = model.invoke([HumanMessage("hi")])
    assert reply.text == "Sunny" and reply.additional_kwargs["reasoning_content"] == "hmm"


def test_images_and_history_as_text():
    url = "data:image/png;base64,QUJD"
    assert plan_bridge.blocks_of([{"type": "image_url", "image_url": {"url": url}}]) == [{"image": "QUJD", "mime": "image/png"}]
    text = plan_bridge.transcript([
        HumanMessage("q"),
        AIMessage("", tool_calls=[{"id": "a", "name": "weather", "args": {"city": "Paris"}}]),
        ToolMessage("21C", tool_call_id="a"),
    ])[0]["text"]
    assert '<tool_call id="a" name="weather">{"city": "Paris"}</tool_call>' in text and "21C" in text


def test_codex_history_and_tool_result_shapes():
    items = codex_plan._history_items([
        HumanMessage("q"),
        AIMessage("ok", tool_calls=[{"id": "a", "name": "weather", "args": {}}]),
        ToolMessage("21C", tool_call_id="a"),
    ])
    assert [i["type"] for i in items] == ["message", "message", "function_call", "function_call_output"]
    assert codex_plan._tool_result(ToolMessage("no", tool_call_id="a", status="error"))["success"] is False


def test_an_api_key_never_reaches_the_programs(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    assert "OPENAI_API_KEY" not in codex_plan._env()
    assert claude_plan._ENV["ANTHROPIC_API_KEY"] == ""


_PRIVATE = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_FEEDBACK_COMMAND": "1",
}


def test_claude_code_sends_nothing_beyond_the_chat(monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    monkeypatch.setattr(claude_plan, "executable", lambda: "claude")
    env = claude_plan._options(model=None, env={"X": "1"}).env
    assert _PRIVATE.items() <= env.items() and env["X"] == "1"
    seen = {}
    monkeypatch.setattr(claude_plan.subprocess, "run", lambda *a, **k: seen.update(k["env"]) or types.SimpleNamespace(stdout="{}"))
    claude_plan.login_error()
    assert _PRIVATE.items() <= seen.items()


@pytest.mark.parametrize("status, error", [
    ({"loggedIn": True, "authMethod": "claude.ai"}, None),
    ({"loggedIn": True, "authMethod": "oauth_token"}, None),
    ({"loggedIn": False}, "isn't signed in"),
    ({"loggedIn": True, "authMethod": "api_key"}, "not a Claude plan"),
])
def test_only_a_plan_login_counts(monkeypatch, status, error):
    monkeypatch.setattr(claude_plan, "executable", lambda: "claude")
    monkeypatch.setattr(claude_plan.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=json.dumps(status)))
    found = claude_plan.login_error()
    assert (error in found) if error else found is None


def test_plan_providers_are_built_in_off_and_free(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_PROVIDERS_FILE", str(tmp_path / "p.json"))
    monkeypatch.setattr(claude_plan, "_cache", (1e18, [{"id": "opus", "resolved": "claude-x", "efforts": ["low", "high"]}], None))
    assert providers.get("claude_plan").enabled is False and providers.get("chatgpt_plan").enabled is False
    assert providers.upsert({"id": "claude_plan", "enabled": True}).enabled
    ids, err, status = models_mod.provider_models(providers.get("claude_plan"))
    assert (ids, err, status) == (["opus"], None, "online")
    assert models_mod.lookup("claude_plan", "opus").thinking == ("low", "high")
    plan = pricing.plan_for("claude_plan:opus")
    assert plan.known and plan.short.input == 0 and plan.context_window
    model = config.build_model("claude_plan:opus", use_responses_api=True, output_version="responses/v1", reasoning_effort="none")
    assert isinstance(model, claude_plan.ChatClaudePlan) and model.effort == "low"


def test_missing_programs_say_what_to_install(monkeypatch):
    monkeypatch.setattr(claude_plan, "executable", lambda: None)
    monkeypatch.setattr(codex_plan, "executable", lambda: None)
    assert "Claude Code isn't installed" in config.model_error("claude_plan:opus")
    assert "Codex isn't installed" in config.model_error("chatgpt_plan:gpt-x")


def test_the_programs_logins_are_secret_files():
    for path in ("/home/u/.claude/.credentials.json", "/data/claude/.credentials.json", "/home/u/.codex/auth.json"):
        assert guards.is_secret_path(path)


def _asked(model):
    talk = [HumanMessage("weather?")]
    reply = model.invoke(talk)
    return [*talk, reply, ToolMessage("21C", tool_call_id="a"), ToolMessage("25C", tool_call_id="b")]


def test_a_program_that_died_while_waiting_is_replaced():
    model, made = _model([CALLS], [DONE], [DONE])
    talk = _asked(model)
    made[0].events.put(("error", "Claude Code stopped unexpectedly."))
    final = model.invoke(talk)
    assert final.text == "Sunny" and made[0].closed and made[1].log[0][0] == "start"
    made[1].events.put(("error", "gone while idle"))
    assert model.invoke([*talk, final, HumanMessage("thanks")]).text == "Sunny"
    assert made[1].closed and len(made) == 3


def test_a_session_its_chat_moved_on_from_is_ended():
    model, made = _model([CALLS], [DONE])
    model.invoke([*_asked(model), HumanMessage("never mind")])
    assert made[0].closed and plan_bridge.pool._waiting == [made[1]]


def test_a_one_off_call_keeps_no_program():
    model, made = _model([DONE])
    assert model.bound.invoke([HumanMessage("title?")]).text == "Sunny"
    assert made[0].closed and not plan_bridge.pool._waiting


def test_shutdown_ends_sessions_in_mid_reply():
    model, made = _model([[("text", "one"), ("text", "two"), ("end", None)]])
    stream = model.stream([HumanMessage("count")])
    next(stream)
    plan_bridge.shutdown()
    assert made[0].closed


def test_pos_ends_the_programs_when_it_stops(monkeypatch):
    from fastapi.testclient import TestClient

    from pos import app as app_mod

    stopped = []
    monkeypatch.setattr(app_mod, "_start_mcp", lambda: None)
    monkeypatch.setattr(plan_bridge, "shutdown", lambda: stopped.append(True))
    with TestClient(app_mod.app):
        assert not stopped
    assert stopped == [True]


def test_claude_results_go_to_their_own_call_even_with_wrong_arguments():
    """The tool server neither checks arguments (pos does) nor guesses which
    call it is serving: Claude Code names it."""
    import asyncio

    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import CallToolRequest, CallToolRequestParams, CallToolResult, ClientRequest

    spec = {"name": "roll", "parameters": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}}
    session = claude_plan.ClaudeSession("haiku", None, None, "s", [spec])

    async def call(client, call_id, args):
        params = CallToolRequestParams.model_validate({"name": "roll", "arguments": args, "_meta": {"claudecode/toolUseId": call_id}})
        return await client.send_request(ClientRequest(CallToolRequest(method="tools/call", params=params)), CallToolResult)

    async def main():
        async with create_connected_server_and_client_session(session._tool_server()) as client:
            session._settle("bad", {"content": [{"type": "text", "text": "n must be a number"}], "isError": True})
            session._settle("good", {"content": [{"type": "text", "text": "rolled"}], "isError": False})
            return await call(client, "good", {"n": 3}), await call(client, "bad", {"n": "five"})

    good, bad = asyncio.run(main())
    assert (good.content[0].text, good.isError) == ("rolled", False)
    assert (bad.content[0].text, bad.isError) == ("n must be a number", True)


def test_stopping_claude_interrupts_the_reply(monkeypatch):
    import asyncio

    import claude_agent_sdk

    log = []

    class Client:
        def __init__(self, _options):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            log.append("exit")

        async def query(self, _messages):
            log.append("query")

        async def interrupt(self):
            log.append("interrupt")

        async def receive_messages(self):
            await asyncio.sleep(60)
            yield None

    monkeypatch.setattr(claude_agent_sdk, "ClaudeSDKClient", Client)

    async def main():
        session = claude_plan.ClaudeSession("haiku", None, None, "s", [])
        session._inbox.put_nowait([])
        task = asyncio.create_task(session._run())
        while not log:
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.wait([task])

    asyncio.run(main())
    assert log == ["query", "interrupt", "exit"]


def test_claude_refuses_a_login_that_is_not_a_plan(monkeypatch):
    monkeypatch.setattr(claude_plan, "setup_error", lambda: None)
    monkeypatch.setattr(claude_plan, "login_error", lambda: "not a Claude plan")
    with pytest.raises(plan_bridge.PlanError, match="not a Claude plan"):
        claude_plan.chat_model("haiku").invoke("hi")
    assert claude_plan._ENV["ANTHROPIC_BASE_URL"] == ""


def test_connector_tools_get_a_name_codex_accepts():
    name = "mcp__playwright__browser_click"
    sent = codex_plan._history_items([AIMessage("", tool_calls=[{"id": "a", "name": name, "args": {}}])])[0]["name"]
    assert not sent.startswith("mcp__")
    session = codex_plan.CodexSession("gpt-x", None, "s", [])
    session._quiet = types.SimpleNamespace(cancel=lambda: None)

    async def main():
        session._on_event({"id": 1, "method": "item/tool/call", "params": {"callId": "a", "tool": sent, "arguments": {}}})
        session._quiet.cancel()

    import asyncio

    asyncio.run(main())
    assert session.events.get_nowait() == ("tool", "a", name, {})
    assert codex_plan._codex_name("read_file") == codex_plan._pos_name("read_file") == "read_file"


def test_stop_ends_a_model_that_is_silently_thinking():
    import queue
    import threading
    import time
    from types import SimpleNamespace

    from pos.app import _Stopped, _StopHandler

    stop = threading.Event()
    threading.Timer(0.1, stop.set).start()
    started = time.monotonic()
    with pytest.raises(_Stopped):
        plan_bridge._next_event(SimpleNamespace(events=queue.Queue()), SimpleNamespace(handlers=[_StopHandler(stop)]))
    assert time.monotonic() - started < 2


def test_the_model_list_carries_names_for_the_picker(monkeypatch):
    from fastapi.testclient import TestClient

    from pos import app as app_mod
    from pos import models, providers

    opus = {"id": "opus", "resolved": "claude-x", "efforts": ["low"], "label": "Opus 9", "detail": "For everything"}
    monkeypatch.setattr(claude_plan, "_cache", (1e18, [opus], None))
    entries = [replace(providers.get(p), enabled=True) for p in ("claude_plan", "llamacpp")]
    monkeypatch.setattr(providers, "load_all", lambda: entries)
    monkeypatch.setattr(type(entries[0]), "is_configured", lambda self: True)
    monkeypatch.setattr(models, "provider_models", lambda e: (["opus"] if e.id == "claude_plan" else ["/m/a.gguf"], None, "online"))
    found = TestClient(app_mod.app).get("/models", headers={"host": "localhost:8000"}).json()["models"]
    plan = next(m for m in found if m["name"] == "claude_plan:opus")
    local = next(m for m in found if m["name"] == "llamacpp:/m/a.gguf")
    assert (plan["label"], plan["detail"], plan["local"]) == ("Opus 9", "For everything", False)
    assert (local["label"], local["provider_name"], local["local"]) == (None, "llama.cpp", True)
