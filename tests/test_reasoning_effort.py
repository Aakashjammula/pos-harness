"""The reasoning level the user picks reaches LM Studio."""

from __future__ import annotations

import pytest

from pos import config


def test_lmstudio_model_keeps_reasoning_effort(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    model = config.build_model("lmstudio:spark-x2.6-4b", reasoning_effort="low")
    assert model.reasoning_effort == "low"


def test_build_agent_passes_reasoning_effort_to_the_model(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent

    seen: dict = {}
    real = config.build_model

    def spy(spec, **kwargs):
        seen.update(kwargs)
        return real(spec, **kwargs)

    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "build_model", spy)
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:spark-x2.6-4b", reasoning_effort="none")
    assert seen["reasoning_effort"] == "none"


def test_openai_requests_carry_the_chat_as_cache_key(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(config, "AVAILABLE_PROVIDERS", {*config.AVAILABLE_PROVIDERS, "openai"}, raising=False)
    built = {}
    real = config.build_model

    def spy(spec, **kwargs):
        built["model"] = real(spec, **kwargs)
        return built["model"]

    monkeypatch.setattr(config, "build_model", spy)
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="openai:gpt-5", cache_key="thread-1")
    payload = built["model"]._get_request_payload([HumanMessage("hi")])
    assert payload["prompt_cache_key"] == "thread-1"


def test_new_chats_share_the_cache_key_of_their_folder_and_model(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Keyed by chat, every new chat started with a cold cache; chats that
    begin with the same prompt now share one key."""
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(config, "AVAILABLE_PROVIDERS", {*config.AVAILABLE_PROVIDERS, "openai"}, raising=False)
    real = config.build_model
    built = []
    monkeypatch.setattr(config, "build_model", lambda spec, **k: built.append(real(spec, **k)) or built[-1])
    other = tmp_path / "other"
    other.mkdir()

    def key(**kwargs):
        agent.build_agent(InMemorySaver(), **{"root_dir": str(tmp_path), "model_name": "openai:gpt-5", **kwargs})
        return built[-1]._get_request_payload([HumanMessage("hi")])["prompt_cache_key"]

    first = key(thread_id="a")
    assert first == key(thread_id="b")
    assert first != key(thread_id="a", root_dir=str(other))
    assert first != key(thread_id="a", model_name="openai:gpt-5-mini")
    assert first != key(thread_id="a", permission_mode="plan")
    assert str(tmp_path) not in first and len(first) < 64


def test_lmstudio_requests_have_no_cache_key(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent

    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    built = {}
    real = config.build_model
    monkeypatch.setattr(config, "build_model", lambda spec, **k: built.setdefault("m", real(spec, **k)))
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="lmstudio:x", cache_key="thread-1")
    assert "prompt_cache_key" not in built["m"]._get_request_payload([HumanMessage("hi")])


def test_azure_requests_carry_the_chat_as_cache_key(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Azure goes through the same Responses API, which takes the field."""
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from pos import agent

    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "test")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.invalid")
    monkeypatch.setenv("OPENAI_API_VERSION", "2025-04-01-preview")
    built = {}
    real = config.build_model
    monkeypatch.setattr(config, "build_model", lambda spec, **k: built.setdefault("m", real(spec, **k)))
    agent.build_agent(InMemorySaver(), root_dir=str(tmp_path), model_name="azure_openai:dep", cache_key="thread-1")
    assert built["m"]._get_request_payload([HumanMessage("hi")])["prompt_cache_key"] == "thread-1"


def test_lmstudio_caps_output_and_calls_one_tool_at_a_time(monkeypatch: pytest.MonkeyPatch):
    from langchain_core.messages import HumanMessage

    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    payload = config.build_model("lmstudio:x")._get_request_payload([HumanMessage("hi")])
    assert payload["max_output_tokens"] == 8192 and payload["parallel_tool_calls"] is False
    # A caller's own limit wins (titles ask for a few tokens).
    titles = config.build_model("lmstudio:x", max_tokens=30)._get_request_payload([HumanMessage("hi")])
    assert titles["max_output_tokens"] == 30
