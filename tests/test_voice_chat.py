"""Tests for voice mode chat flag: VOICE_PROMPT and lowest reasoning effort."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import config
from pos import models as models_mod
from pos import prompt

H = {"host": "localhost:8000", "origin": "http://localhost:8000"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    app_mod.app.state.checkpointer = InMemorySaver()
    return TestClient(app_mod.app)


def _capture_build_agent(monkeypatch, thinking: tuple[str, ...] = ("low", "medium", "high")) -> dict:
    seen: dict = {}

    class Graph:
        def get_state(self, cfg):
            class S:
                values: dict = {}
                interrupts: tuple = ()

            return S()

        def stream_events(self, agent_input, **kw):
            raise RuntimeError("stop here")

    def _fake_build_agent(*args, **kwargs):
        seen["kwargs"] = kwargs
        return Graph()

    monkeypatch.setattr(app_mod.agent_mod, "build_agent", _fake_build_agent)
    monkeypatch.setattr(
        models_mod,
        "lookup",
        lambda p, n: models_mod.ModelInfo(name=n, thinking=thinking),
    )
    return seen


def test_voice_adds_prompt(client, tmp_path, monkeypatch):
    seen_voice = _capture_build_agent(monkeypatch)
    client.post(
        "/chat/stream",
        headers=H,
        json={"message": "hello", "folder": str(tmp_path), "model": "lmstudio:gpt-oss", "voice": True},
    )
    assert "talking to you by voice" in (seen_voice["kwargs"].get("extra_instructions") or "")
    assert prompt.VOICE_PROMPT in (seen_voice["kwargs"].get("extra_instructions") or "")

    seen_text = _capture_build_agent(monkeypatch)
    client.post(
        "/chat/stream",
        headers=H,
        json={"message": "hello", "folder": str(tmp_path), "model": "lmstudio:gpt-oss", "voice": False},
    )
    assert "talking to you by voice" not in (seen_text["kwargs"].get("extra_instructions") or "")


def test_voice_uses_lowest_effort(client, tmp_path, monkeypatch):
    seen = _capture_build_agent(monkeypatch, thinking=("low", "medium", "high"))
    client.post(
        "/chat/stream",
        headers=H,
        json={"message": "hello", "folder": str(tmp_path), "model": "lmstudio:gpt-oss", "voice": True},
    )
    assert seen["kwargs"].get("reasoning_effort") == "low"


def test_voice_keeps_explicit_effort(client, tmp_path, monkeypatch):
    seen = _capture_build_agent(monkeypatch, thinking=("low", "medium", "high"))
    client.post(
        "/chat/stream",
        headers=H,
        json={
            "message": "hello",
            "folder": str(tmp_path),
            "model": "lmstudio:gpt-oss",
            "voice": True,
            "reasoning_effort": "high",
        },
    )
    assert seen["kwargs"].get("reasoning_effort") == "high"


def test_lowest_effort_none_without_levels():
    info = models_mod.ModelInfo(name="plain-model", thinking=())
    assert models_mod.lowest_effort("openai", info) is None
    info_levels = models_mod.ModelInfo(name="reasoner", thinking=("low", "medium", "high"))
    assert models_mod.lowest_effort("openai", info_levels) == "low"


def test_voice_resume_keeps_voice_prompt_and_lowest_effort(client, tmp_path, monkeypatch):
    seen = _capture_build_agent(monkeypatch, thinking=("low", "medium", "high"))
    client.post(
        "/chat/stream",
        headers=H,
        json={
            "message": "",
            "thread_id": "t-voice-resume",
            "resume": {"decision": "approve", "always": False},
            "folder": str(tmp_path),
            "model": "lmstudio:gpt-oss",
            "voice": True,
        },
    )
    assert prompt.VOICE_PROMPT in (seen["kwargs"].get("extra_instructions") or "")
    assert seen["kwargs"].get("reasoning_effort") == "low"
