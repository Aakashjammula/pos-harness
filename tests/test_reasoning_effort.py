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
