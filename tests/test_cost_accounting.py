"""Every model call a turn makes is counted and priced -- compaction, retries
and stopped rounds included -- and a price nobody knows reads "unknown",
never $0."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import SummarizationMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import config, db, meter, models, pricing, stats, trace
from pos import usage as usage_mod

# $1/M input, $0.10/M cached, $1.25/M cache write, $10/M output.
RATES = models.Rates(input=1.0, cached=0.1, cache_write=1.25, output=10.0)


@pytest.fixture
def priced(monkeypatch: pytest.MonkeyPatch):
    """Every model costs RATES, except ones named "unpriced"."""
    known = pricing.Plan(short=RATES, long=RATES, long_threshold=None, context_window=None, known=True)
    unknown = pricing.Plan(
        short=pricing._UNKNOWN, long=pricing._UNKNOWN, long_threshold=None, context_window=None, known=False
    )
    monkeypatch.setattr(pricing, "plan_for", lambda spec, reported=None: unknown if "unpriced" in spec else known)


def usage(inp: int, out: int, read: int = 0) -> dict:
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
            "input_token_details": {"cache_read": read}}


class Scripted(BaseChatModel):
    """Answers with the next of its replies, each carrying usage."""

    replies: ClassVar[list] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        reply = Scripted.replies.pop(0) if Scripted.replies else AIMessage("done", usage_metadata=usage(10, 1))
        return ChatResult(generations=[ChatGeneration(message=reply)])


# -- the meter --------------------------------------------------------------------


def test_meter_prices_each_call(priced):
    Scripted.replies = [AIMessage("a", usage_metadata=usage(1000, 100, read=400))]
    m = meter.UsageMeter("openai:x")
    Scripted().invoke("hi", config={"callbacks": [m]})
    s = m.summary()
    # 600 fresh at $1 + 400 cached at $0.10 + 100 out at $10, per million.
    assert s["cost_usd"] == pytest.approx((600 * 1.0 + 400 * 0.1 + 100 * 10.0) / 1e6)
    assert s["cost_known"] is True and s["calls"] == 1
    assert s["breakdown"]["chat"]["calls"] == 1


def test_meter_counts_compaction_separately(priced):
    """SummarizationMiddleware's summary call is billed: it shows up under
    "compaction", which the chat itself never records."""
    big = "word " * 400
    Scripted.replies = [
        AIMessage("Summary of it all.", usage_metadata=usage(5000, 200)),  # the summary
        AIMessage("the answer", usage_metadata=usage(800, 50)),  # the reply
    ]
    model = Scripted()
    graph = create_agent(
        model,
        middleware=[SummarizationMiddleware(model, trigger=("messages", 4), keep=("messages", 1))],
        checkpointer=InMemorySaver(),
    )
    history = [HumanMessage(big), AIMessage(big), HumanMessage(big), AIMessage(big), HumanMessage("and now?")]
    m = meter.UsageMeter("openai:x")
    out = graph.invoke({"messages": history}, {"configurable": {"thread_id": "t"}, "callbacks": [m]})
    s = m.summary()
    assert s["breakdown"]["compaction"]["calls"] == 1
    assert s["breakdown"]["compaction"]["input_tokens"] == 5000
    assert s["input_tokens"] == 5800
    # The chat only kept the reply: the trace alone would miss the summary.
    kept = trace.build_trace([out["messages"][-1]], reasoning_effort="", model_spec="openai:x")
    assert kept["usage"]["input_tokens"] == 800


def test_meter_counts_the_empty_reply_and_its_retry(priced, tmp_path, monkeypatch):
    from pos import agent

    Scripted.replies = [AIMessage("", usage_metadata=usage(3000, 300)), AIMessage("hi!", usage_metadata=usage(3010, 5))]
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Scripted())
    graph = agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x")
    m = meter.UsageMeter("openai:x")
    graph.invoke({"messages": [{"role": "user", "content": "hi"}]}, {"configurable": {"thread_id": "t"}, "callbacks": [m]})
    s = m.summary()
    assert s["calls"] == 2 and s["input_tokens"] == 6010
    assert s["breakdown"]["retry"]["calls"] == 1


def test_a_failed_call_with_no_usage_counts_its_input(priced):
    class Fails(Scripted):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise RuntimeError("connection dropped")

    m = meter.UsageMeter("openai:x")
    with pytest.raises(RuntimeError):
        Fails().invoke([HumanMessage("x " * 2000)], config={"callbacks": [m]})
    s = m.summary()
    assert s["calls"] == 1 and s["estimated"] is True
    assert s["input_tokens"] > 1000  # roughly the request's size
    assert s["cost_usd"] > 0


def test_a_call_never_ended_is_counted_by_finish(priced):
    import uuid

    m = meter.UsageMeter("openai:x")
    m.on_chat_model_start({}, [[HumanMessage("y " * 800)]], run_id=uuid.uuid4())
    m.finish()
    s = m.summary()
    assert s["calls"] == 1 and s["estimated"] and s["input_tokens"] > 0


def test_unknown_price_is_unknown_not_zero(priced):
    Scripted.replies = [AIMessage("a", usage_metadata=usage(1000, 10))]
    m = meter.UsageMeter("openai:unpriced")
    Scripted().invoke("hi", config={"callbacks": [m]})
    s = m.summary()
    assert s["cost_usd"] is None and s["cost_known"] is False
    t = trace.build_trace([AIMessage("a", usage_metadata=usage(1000, 10))], reasoning_effort="", model_spec="openai:unpriced")
    assert t["usage"]["cost_usd"] is None and t["usage"]["cost_known"] is False


# -- the app: stored turns -------------------------------------------------------


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, priced):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", lambda *a, **k: Scripted())
    monkeypatch.setattr(app_mod.titles, "generate", lambda text, spec: (None, None, spec))  # only the replies' calls
    app_mod.app.state.checkpointer = InMemorySaver()
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


def run_chat(folder: Path, thread_id: str, text: str = "hi", model: str = "lmstudio:x") -> list[str]:
    async def scenario():
        response = await app_mod.chat_stream(
            app_mod.ChatBody(message=text, folder=str(folder), thread_id=thread_id, model=model)
        )
        return [chunk async for chunk in response.body_iterator]

    return asyncio.run(scenario())


def stored_usage(thread_id: str) -> dict:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT usage_json FROM turns WHERE thread_id = ? AND role = 'assistant' ORDER BY id DESC", (thread_id,)
        ).fetchone()
    return json.loads(row["usage_json"])


def test_a_turn_stores_every_call_with_a_breakdown(chat):
    Scripted.replies = [AIMessage("", usage_metadata=usage(2000, 100)), AIMessage("ok", usage_metadata=usage(2050, 20))]
    chunks = run_chat(chat, "t1")
    done = json.loads(next(c for c in chunks if c.startswith("event: done")).split("data: ", 1)[1])
    u = stored_usage("t1")
    assert u == done["usage"]
    # Both calls -- the discarded empty one too -- but one round in the chat.
    assert u["input_tokens"] == 4050 and u["calls"] == 2
    assert len(u["rounds"]) == 1
    assert u["cost_usd"] == pytest.approx((4050 * 1.0 + 120 * 10.0) / 1e6)
    assert u["breakdown"]["retry"]["calls"] == 1 and u["cost_known"] is True


def test_a_stopped_round_still_counts_its_input(chat, monkeypatch):
    class StopsMidway(Scripted):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=AIMessage("x"))])

        def _stream(self, messages, stop=None, run_manager=None, **kwargs):
            for i in range(50):
                if i == 2:
                    app_mod._RUNS["t2"].stop.set()  # the user presses Stop
                chunk = ChatGenerationChunk(message=AIMessageChunk(content="word "))
                if run_manager:
                    run_manager.on_llm_new_token("word ", chunk=chunk)
                yield chunk
                time.sleep(0.01)

    monkeypatch.setattr(config, "build_model", lambda *a, **k: StopsMidway())
    run_chat(chat, "t2", text="please write " * 300)
    u = stored_usage("t2")
    assert u["estimated"] is True
    assert u["input_tokens"] > 300  # the request was read and billed
    assert u["cost_usd"] > 0


def test_title_is_priced_with_the_title_model(monkeypatch):
    monkeypatch.setattr(config, "TITLE_MODEL", "openai:unpriced-title")
    asked: list[str] = []
    real = pricing.call_cost

    def spy(spec, *a, **k):
        asked.append(spec)
        return real(spec, *a, **k)

    monkeypatch.setattr(pricing, "call_cost", spy)
    turn = {"input_tokens": 10, "output_tokens": 1, "cost_usd": 0.5, "cost_known": True}
    merged = app_mod._add_title_usage(turn, usage(100, 5), config.TITLE_MODEL)
    assert asked == ["openai:unpriced-title"]
    assert merged["input_tokens"] == 110
    assert merged["cost_usd"] == 0.5 and merged["cost_known"] is False  # the title's price is unknown
    assert merged["breakdown"]["title"]["cost_usd"] is None


# -- prices: overrides, cache rates ---------------------------------------------


def test_overrides_apply_only_to_azure(monkeypatch):
    monkeypatch.setattr(config, "PRICE_SHORT_OVERRIDE", {"input": 9.0, "cached": None, "cache_write": None, "output": None})
    openai = pricing._plan("openai:gpt-5")
    azure = pricing._plan("azure_openai:gpt-5")
    catalogue = models.lookup("openai", "gpt-5").short
    assert openai.short == catalogue
    # Azure: input overridden, the rest filled in from the catalogue.
    gpt5 = models.lookup("azure_openai", "gpt-5").short
    assert azure.short.input == 9.0 and azure.short.output == gpt5.output and azure.known


def test_overrides_alone_price_an_unknown_deployment(monkeypatch):
    monkeypatch.setattr(config, "PRICE_SHORT_OVERRIDE", {"input": 2.0, "cached": None, "cache_write": None, "output": 8.0})
    plan = pricing._plan("azure_openai:prod-chat")
    assert plan.known and plan.short == models.Rates(input=2.0, cached=2.0, cache_write=2.0, output=8.0)
    monkeypatch.setattr(config, "PRICE_SHORT_OVERRIDE", {"input": 2.0, "cached": None, "cache_write": None, "output": None})
    assert not pricing._plan("azure_openai:prod-chat").known  # no output price: not a price


def test_missing_cache_prices_fall_back_to_the_input_rate():
    rates = models._rates({"input": 2.0, "output": 8.0})
    assert rates.cached == 2.0 and rates.cache_write == 2.0
    assert models._rates({"input": 2.0, "output": 8.0, "cache_read": 0.2}).cached == 0.2


# -- stored and summed -------------------------------------------------------------


def test_usage_page_counts_unpriced_and_compaction():
    with db.connect() as conn:
        for u in (
            {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11, "cost_usd": 0.25, "cost_known": True,
             "breakdown": {"compaction": {"cost_usd": 0.2}}},
            {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11, "cost_usd": None, "cost_known": False},
            {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11, "cost_usd": 0.1},  # an old turn
        ):
            conn.execute("INSERT INTO turns (thread_id, role, text, usage_json) VALUES ('s', 'assistant', '', ?)",
                         (json.dumps(u),))
        conn.execute("INSERT INTO sessions (id, title) VALUES ('s', 'x')")
        stats.refresh(conn, "s")
    totals = usage_mod.summary()["totals"]
    assert totals["cost"] == pytest.approx(0.35)
    assert totals["unpriced"] == 1 and totals["cost_by_kind"]["compaction"] == pytest.approx(0.2)


def test_deleted_chats_keep_their_unpriced_count():
    with db.connect() as conn:
        conn.execute("INSERT INTO sessions (id, title) VALUES ('s', 'x')")
        conn.execute("INSERT INTO turns (thread_id, role, text, usage_json) VALUES ('s', 'assistant', '', ?)",
                     (json.dumps({"input_tokens": 5, "cost_usd": None, "cost_known": False}),))
    db.delete_session("s")
    assert usage_mod.summary()["totals"]["unpriced"] == 1


def test_an_old_ledger_gets_the_unpriced_column(tmp_path, monkeypatch):
    path = tmp_path / "old" / "checkpoint.db"
    path.parent.mkdir()
    old = sqlite3.connect(path)
    old.executescript("""CREATE TABLE usage_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, model TEXT,
        turns INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
        total_tokens INTEGER NOT NULL DEFAULT 0, cache_read INTEGER NOT NULL DEFAULT 0,
        cache_creation INTEGER NOT NULL DEFAULT 0, cost REAL NOT NULL DEFAULT 0);
        INSERT INTO usage_ledger (day, model, turns, cost) VALUES ('2026-01-01', 'm', 3, 1.5);""")
    old.commit()
    old.close()
    monkeypatch.setattr(db, "DB_DIR", path.parent)
    monkeypatch.setattr(db, "DB_PATH", path)
    with db.connect() as conn:
        row = conn.execute("SELECT turns, cost, unpriced_turns FROM usage_ledger").fetchone()
    assert tuple(row) == (3, 1.5, 0)
    assert usage_mod.summary()["totals"]["cost"] == 1.5
