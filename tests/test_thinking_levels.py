"""Each model offers only the thinking levels it really has.

Spark in LM Studio only has thinking on or off -- "low" and "high" were
both silently treated as "on" -- while gpt-5 has four effort levels and
gpt-4.1 none. The levels come from the providers' own descriptions: LM
Studio's /api/v1/models and models.dev's reasoning_options.
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest
from fastapi.testclient import TestClient

from pos import app as app_mod
from pos import config
from pos import models as models_mod

LMSTUDIO_V1 = {
    "models": [
        {
            "type": "llm", "key": "spark-x2.6-4b", "max_context_length": 1048576,
            "loaded_instances": [{"id": "spark-x2.6-4b", "config": {"context_length": 64256}}],
            "capabilities": {"trained_for_tool_use": True, "reasoning": {"allowed_options": ["off", "on"], "default": "on"}},
        },
        {"type": "llm", "key": "plain-7b", "max_context_length": 32768, "loaded_instances": [], "capabilities": {"trained_for_tool_use": True}},
    ]
}


def _urlopen_for(routes: dict[str, object]):
    def fake(request, timeout=5):
        url = request.full_url if hasattr(request, "full_url") else request
        for suffix, body in routes.items():
            if url.endswith(suffix):
                if isinstance(body, Exception):
                    raise body
                return io.BytesIO(json.dumps(body).encode())
        raise urllib.error.URLError(f"no route for {url}")

    return fake


@pytest.fixture
def lmstudio(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")


def test_lmstudio_levels_come_from_its_v1_api(lmstudio, monkeypatch):
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen_for({"/api/v1/models": LMSTUDIO_V1}))
    info = models_mod.lmstudio_info("spark-x2.6-4b")
    assert info.thinking == ("off", "on")
    assert info.thinking_default == "on"
    assert info.context_window == 64256  # the loaded length, not the most it supports


def test_lmstudio_model_without_thinking_has_no_levels(lmstudio, monkeypatch):
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen_for({"/api/v1/models": LMSTUDIO_V1}))
    info = models_mod.lmstudio_info("plain-7b")
    assert info.thinking == ()
    assert info.context_window == 32768


def test_older_lmstudio_falls_back_to_v0(lmstudio, monkeypatch):
    v0 = {"data": [{"id": "spark-x2.6-4b", "loaded_context_length": 8192, "max_context_length": 1048576}]}
    routes = {"/api/v1/models": urllib.error.HTTPError("u", 404, "nf", {}, None), "/api/v0/models": v0}
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen_for(routes))
    info = models_mod.lmstudio_info("spark-x2.6-4b")
    assert info.context_window == 8192
    assert info.thinking == ()


@pytest.fixture
def catalogue(monkeypatch: pytest.MonkeyPatch):
    data = {"openai": {"models": {
        "gpt-5": {"reasoning": True, "reasoning_options": [{"type": "effort", "values": ["minimal", "low", "medium", "high"]}], "limit": {}, "cost": {}},
        "o3": {"reasoning": True, "reasoning_options": [{"type": "effort", "values": ["low", "medium", "high"]}], "limit": {}, "cost": {}},
        "gpt-4.1": {"reasoning": False, "limit": {}, "cost": {}},
    }}}
    monkeypatch.setattr(models_mod, "catalogue", lambda **k: data)


def test_openai_levels_come_from_models_dev(catalogue):
    gpt5 = models_mod.lookup("openai", "gpt-5")
    assert gpt5.thinking == ("minimal", "low", "medium", "high")
    assert gpt5.thinking_default == "medium"
    assert models_mod.lookup("openai", "gpt-4.1").thinking == ()


@pytest.mark.parametrize(
    ("provider", "levels", "chosen", "sent"),
    [
        ("lmstudio", ("off", "on"), "off", "none"),  # LM Studio's word for off
        ("lmstudio", ("off", "on"), "on", None),  # its default: no warning, no guess
        ("lmstudio", ("off", "on"), "high", None),  # saved from another model: default
        ("openai", ("minimal", "low", "medium", "high"), "high", "high"),
        ("openai", ("low", "medium", "high"), "minimal", None),  # not this model's
        ("openai", (), "high", None),  # not a thinking model
        ("openai", ("low", "medium", "high"), "", None),
    ],
)
def test_the_chosen_level_becomes_the_providers_value(provider, levels, chosen, sent):
    info = models_mod.ModelInfo(name="m", thinking=levels)
    assert models_mod.effort_to_send(provider, info, chosen) == sent


def test_models_endpoint_lists_each_models_levels(lmstudio, monkeypatch):
    monkeypatch.setattr(models_mod, "lmstudio_models", lambda base: (["spark-x2.6-4b"], None))
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen_for({"/api/v1/models": LMSTUDIO_V1}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(config, "azure_specs", lambda: [])
    body = TestClient(app_mod.app).get("/models", headers={"host": "localhost:8000"}).json()
    spark = next(m for m in body["models"] if m["name"] == "lmstudio:spark-x2.6-4b")
    assert spark["thinking"] == ["off", "on"]
    assert spark["thinking_default"] == "on"


def test_chat_sends_the_resolved_level(tmp_path, lmstudio, monkeypatch):
    seen: dict = {}

    def fake_build(*a, **k):
        seen.update(k)
        raise RuntimeError("stop here")

    from langgraph.checkpoint.memory import InMemorySaver

    app_mod.app.state.checkpointer = InMemorySaver()
    monkeypatch.setattr(app_mod.agent_mod, "build_agent", fake_build)
    monkeypatch.setattr(models_mod, "lookup", lambda p, n: models_mod.ModelInfo(name=n, thinking=("off", "on")))
    client = TestClient(app_mod.app)
    client.post(
        "/chat/stream",
        json={"message": "hi", "folder": str(tmp_path), "model": "lmstudio:spark-x2.6-4b", "reasoning_effort": "off"},
        headers={"host": "localhost:8000", "origin": "http://localhost:8000"},
    )
    assert seen["reasoning_effort"] == "none"


def _not_found():
    return urllib.error.HTTPError("u", 404, "nf", {}, None)


LLAMA_PROPS = {
    "default_generation_settings": {"n_ctx": 65536},
    "modalities": {"vision": False},
    "chat_template": "{% if enable_thinking %}<think>{% endif %}",
}


def test_llama_server_window_comes_from_props(lmstudio, monkeypatch):
    """7: llama-server has no LM Studio API; its /props has the loaded context."""
    routes = {"/api/v1/models": _not_found(), "/api/v0/models": _not_found(), "/props": LLAMA_PROPS}
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen_for(routes))
    info = models_mod.lmstudio_info("qwen4-35b-a3b")
    assert info.context_window == 65536
    assert info.reasoning and not info.vision


def test_llama_server_falls_back_to_trained_context(lmstudio, monkeypatch):
    models = {"data": [{"id": "qwen4-35b-a3b", "meta": {"n_ctx_train": 262144}}]}
    routes = {"/api/v1/models": _not_found(), "/api/v0/models": _not_found(), "/props": _not_found(),
              "/v1/models": models}
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen_for(routes))
    assert models_mod.lmstudio_info("qwen4-35b-a3b").context_window == 262144


def test_missing_lmstudio_api_is_not_asked_for_every_turn(lmstudio, monkeypatch):
    """qserver.log had 850 404s: one per turn per endpoint."""
    asked: list[str] = []
    fake = _urlopen_for({"/api/v1/models": _not_found(), "/api/v0/models": _not_found(), "/props": LLAMA_PROPS})

    def counting(request, timeout=5):
        asked.append(request.full_url)
        return fake(request, timeout)

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", counting)
    for _ in range(5):
        assert models_mod.lmstudio_info("qwen4-35b-a3b").context_window == 65536
    assert sum(u.endswith("/api/v1/models") for u in asked) == 1
    assert sum(u.endswith("/api/v0/models") for u in asked) == 1


def test_context_window_env_override(monkeypatch):
    import importlib

    monkeypatch.setenv("POS_CONTEXT_WINDOW", "40000")
    try:
        importlib.reload(config)
        assert config.CONTEXT_WINDOW_OVERRIDE == 40000
    finally:
        monkeypatch.delenv("POS_CONTEXT_WINDOW")
        importlib.reload(config)
