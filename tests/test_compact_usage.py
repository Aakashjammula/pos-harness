"""/compact asks the model for its notes, and what that costs is counted:
on the usage page, once, and still once the chat is deleted. Also
local models are never priced."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.sqlite import SqliteSaver

from pos import compaction, config, db, models, pricing, routes_commands
from pos import usage as usage_mod

RATES = models.Rates(input=1.0, cached=1.0, cache_write=1.0, output=10.0)
PRICED = pricing.Plan(short=RATES, long=RATES, long_threshold=None, context_window=64_000, known=True)


class NotesModel(BaseChatModel):
    """Answers with fixed notes and usage, keeping every prompt it was sent."""

    prompts: list = []
    fail: bool = False
    delay: float = 0.0

    @property
    def _llm_type(self) -> str:
        return "notes"

    def _reply(self, messages):
        NotesModel.prompts.append(messages[-1].content)
        if self.fail:
            raise RuntimeError("provider down")
        message = AIMessage(
            "## Done\n- built the invoice API",
            usage_metadata={"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100},
            response_metadata={"model_name": "notes-model"},
        )
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._reply(messages)

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.delay:
            await asyncio.sleep(self.delay)
        return self._reply(messages)


@pytest.fixture
def compact(monkeypatch):
    """A long chat "t" (with a sessions row) and a client for /commands/compact,
    the chat's model replaced by NotesModel at known prices."""
    NotesModel.prompts = []
    built = {}

    def build(spec, **kwargs):
        built["spec"], built["kwargs"] = spec, kwargs
        return NotesModel(**built.get("options", {}))

    monkeypatch.setattr(config, "build_model", build)
    monkeypatch.setattr(pricing, "plan_for", lambda *a, **k: PRICED)
    with SqliteSaver.from_conn_string(":memory:") as saver:
        cp = empty_checkpoint()
        cp["channel_values"] = {
            "messages": [
                HumanMessage("Build a REST API for invoices.", id="m1"),
                AIMessage("Created routes and models. " + "details " * 200, id="m2"),
                HumanMessage("Add pagination.", id="m3"),
                AIMessage("Added pagination. " + "more " * 200, id="m4"),
                HumanMessage("Run the tests.", id="m5"),
                AIMessage("All pass.", id="m6"),
            ]
        }
        saver.put({"configurable": {"thread_id": "t", "checkpoint_ns": ""}}, cp, {"source": "input", "step": 3, "parents": {}}, {})
        with db.connect() as conn:
            conn.execute("INSERT INTO sessions (id, title) VALUES ('t', 'invoices')")
        app = FastAPI()
        app.include_router(routes_commands.router)
        app.state.checkpointer = saver
        yield TestClient(app), saver, built


def _note(saver) -> dict:
    return saver.get_tuple({"configurable": {"thread_id": "t"}}).checkpoint["channel_values"][compaction.EVENT_KEY]


def test_the_model_writes_the_notes_with_the_focus_in_its_prompt(compact):
    client, saver, built = compact
    r = client.post("/commands/compact", json={"thread_id": "t", "focus": "invoice pagination", "model": "lmstudio:chat-model"})
    assert r.status_code == 200 and r.json()["compacted"] is True and r.json()["summarized"] is True
    assert built["spec"] == "lmstudio:chat-model"  # the chat's model, not the default
    (prompt,) = NotesModel.prompts
    # In the request, as an instruction about what to keep -- not just pasted on top.
    assert 'what matters most to them: "invoice pagination"' in prompt
    assert prompt.index("invoice pagination") < prompt.index("Write exactly these four sections")
    assert "Build a REST API for invoices." in prompt  # the compacted part is what it reads
    note = _note(saver)
    assert "built the invoice API" in note["notes"] and "Automatic notes" not in note["notes"]


def test_without_a_focus_the_prompt_has_no_focus_rule(compact):
    client, _, _ = compact
    assert client.post("/commands/compact", json={"thread_id": "t"}).json()["summarized"] is True
    assert "matters most" not in NotesModel.prompts[0]


@pytest.mark.parametrize("options", [{"fail": True}, {"delay": 5.0}], ids=["error", "timeout"])
def test_a_failed_or_slow_model_falls_back_to_automatic_notes(compact, monkeypatch, options):
    client, saver, built = compact
    built["options"] = options
    monkeypatch.setattr(compaction, "COMPACT_TIMEOUT", 0.2)
    r = client.post("/commands/compact", json={"thread_id": "t", "focus": "pagination"})
    assert r.status_code == 200 and r.json()["compacted"] is True and r.json()["summarized"] is False
    notes = _note(saver)["notes"]
    assert notes.startswith("Focus: pagination") and "Automatic notes" in notes


def test_compact_usage_is_counted_once_and_survives_deletion(compact):
    client, _, _ = compact
    client.post("/commands/compact", json={"thread_id": "t", "focus": "x"})
    cost = (1000 * 1.0 + 100 * 10.0) / 1e6

    with db.connect() as conn:
        rows = conn.execute("SELECT kind, model, usage_json FROM chat_usage WHERE thread_id = 't'").fetchall()
    assert [(r["kind"], r["model"]) for r in rows] == [("compaction", "notes-model")]
    assert json.loads(rows[0]["usage_json"])["breakdown"]["compaction"]["calls"] == 1

    before = usage_mod.summary()
    assert before["totals"]["cost"] == pytest.approx(cost)
    assert before["totals"]["cost_by_kind"]["compaction"] == pytest.approx(cost)
    assert before["totals"]["input"] == 1000 and before["totals"]["output"] == 100
    assert before["messages"] == 0  # a /compact is not a message
    assert before["by_model"][0]["model"] == "notes-model"

    assert db.delete_session("t")
    after = usage_mod.summary()
    # The same money, now from the deleted chat's stats: neither lost nor counted twice.
    for key in ("cost", "input", "output", "total"):
        assert after["totals"][key] == pytest.approx(before["totals"][key]), key
    assert after["messages"] == 0 and after["sessions"]["deleted"] == 1 and after["sessions"]["active"] == 0
    assert after["totals"]["cost_by_kind"]["compaction"] == pytest.approx(cost)
    assert after["legacy"] is None
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_usage").fetchone()[0] == 0


def test_no_model_call_records_no_usage(compact, monkeypatch):
    client, _, _ = compact
    monkeypatch.setattr(config, "model_error", lambda spec: "needs a key")
    assert client.post("/commands/compact", json={"thread_id": "t"}).json()["summarized"] is False
    assert NotesModel.prompts == []
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_usage").fetchone()[0] == 0


# -- prices --------------------------------------------------------------------


def test_a_local_model_is_free_whatever_the_lookup_says(monkeypatch):
    """The guard behind a bogus $52 on a local turn: a local model's call
    costs 0 even if a lookup or override ever hands it a price."""
    monkeypatch.setattr(models, "lookup", lambda provider, name: models.ModelInfo(name=name, short=RATES, long=RATES))
    monkeypatch.setattr(config, "PRICE_SHORT_OVERRIDE", {"input": 9.0, "cached": None, "cache_write": None, "output": 9.0})
    assert pricing.call_cost("lmstudio:spark-x2.6-4b", 17733, 63, 0, 0) == 0.0
    # A cloud model looked up the same way is still priced.
    assert pricing.call_cost("openai:some-model", 1_000_000, 0, 0, 0) == pytest.approx(1.0)
