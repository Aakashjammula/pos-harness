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


# --- Claude and Gemini: the level reaches the provider's own settings ------
#
# Both used to drop `reasoning_effort` in config.build_model, so whatever
# the picker said, Claude never thought and Gemini kept its default. These
# build the real LangChain models (offline: no request is sent) and read
# back what the request would carry.


@pytest.fixture
def native_providers(tmp_path, monkeypatch):
    from pos import providers

    monkeypatch.setenv("POS_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    providers.upsert({"id": "anthropic", "name": "Anthropic", "protocol": "anthropic", "api_key": "test"})
    providers.upsert({"id": "google_genai", "name": "Gemini", "protocol": "google_genai", "api_key": "test"})


def _claude_payload(name: str, level: str | None, **kwargs) -> dict:
    from langchain_core.messages import HumanMessage

    extra = {"reasoning_effort": level} if level is not None else {}
    model = config.build_model(f"anthropic:{name}", use_responses_api=True, output_version="responses/v1",
                               **extra, **kwargs)
    payload = model._get_request_payload([HumanMessage("hi")])
    assert "reasoning_effort" not in payload and "effort" not in payload  # not Anthropic fields
    return payload


@pytest.mark.parametrize(
    ("name", "level", "thinking", "effort"),
    [
        # 4.7 and later: adaptive, depth from effort, a readable summary
        ("claude-opus-4-7", "high", {"type": "adaptive", "display": "summarized"}, "high"),
        ("claude-sonnet-5", "xhigh", {"type": "adaptive", "display": "summarized"}, "xhigh"),
        ("claude-opus-5-5", "max", {"type": "adaptive", "display": "summarized"}, "max"),
        # 4.6: adaptive too, its display already summarized by default
        ("claude-sonnet-4-6", "low", {"type": "adaptive"}, "low"),
        # off where the model can turn thinking off
        ("claude-opus-5", "off", {"type": "disabled"}, None),
        ("claude-haiku-5-5", "off", {"type": "disabled"}, None),
        # ...and where it can't (a 400), its lowest effort instead
        ("claude-opus-5-5", "off", None, "low"),
        ("claude-fable-5-2", "none", None, "low"),
        # before 4.6: a token budget
        ("claude-haiku-4-5", "medium", {"type": "enabled", "budget_tokens": 8192}, None),
        ("claude-opus-4-5-20251101", "high", {"type": "enabled", "budget_tokens": 16384}, None),
    ],
)
def test_claude_gets_its_own_thinking_settings(native_providers, name, level, thinking, effort):
    payload = _claude_payload(name, level)
    assert payload.get("thinking") == thinking
    assert (payload.get("output_config") or {}).get("effort") == effort


def test_claude_budget_fits_under_max_tokens(native_providers):
    payload = _claude_payload("claude-haiku-4-5", "high")
    assert payload["thinking"]["budget_tokens"] < payload["max_tokens"]
    # A caller's own limit wins; the budget shrinks under it...
    payload = _claude_payload("claude-haiku-4-5", "high", max_tokens=4000)
    assert payload["max_tokens"] == 4000 and payload["thinking"]["budget_tokens"] == 3999
    # ...or thinking is left out when there's no room for the 1024 minimum.
    assert "thinking" not in _claude_payload("claude-haiku-4-5", "high", max_tokens=30)


def test_claude_thinking_gets_room_on_a_model_langchain_doesnt_know(native_providers):
    """langchain-anthropic falls back to max_tokens=4096 for models newer
    than its list (Opus 5.5), which thinking alone can use up."""
    assert _claude_payload("claude-opus-5-5", "high")["max_tokens"] == 64000


def test_claude_without_a_level_is_left_to_its_default(native_providers):
    payload = _claude_payload("claude-opus-4-7", None)
    assert "thinking" not in payload and "output_config" not in payload


def test_title_call_turns_claude_thinking_off(native_providers):
    """titles.py asks for "none" with max_tokens=30."""
    payload = _claude_payload("claude-sonnet-4-6", "none", max_tokens=30)
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 30


def _gemini_thinking(name: str, level: str | None) -> dict:
    extra = {"reasoning_effort": level} if level is not None else {}
    model = config.build_model(f"google_genai:{name}", use_responses_api=True, output_version="responses/v1", **extra)
    built = model._build_thinking_config()
    return built.model_dump(exclude_none=True) if built is not None else {}


@pytest.mark.parametrize(
    ("name", "level", "expected"),
    [
        # Gemini 3+: a thinking level, and the thoughts sent back
        ("gemini-3.1-pro-preview", "high", {"thinking_level": "HIGH", "include_thoughts": True}),
        ("gemini-3-flash-preview", "minimal", {"thinking_level": "MINIMAL", "include_thoughts": True}),
        # 2.5: a token budget, 0 being off -- except Pro, which can't stop
        ("gemini-2.5-flash", "off", {"thinking_budget": 0}),
        ("gemini-2.5-pro", "none", {"thinking_budget": 128}),
        ("gemini-2.5-flash", "high", {"thinking_budget": 24576, "include_thoughts": True}),
        ("gemini-3.1-pro-preview", None, {}),
    ],
)
def test_gemini_gets_its_own_thinking_settings(native_providers, name, level, expected):
    got = _gemini_thinking(name, level)
    if "thinking_level" in got:
        got["thinking_level"] = str(getattr(got["thinking_level"], "value", got["thinking_level"])).upper()
    assert got == expected


@pytest.fixture
def native_catalogue(monkeypatch: pytest.MonkeyPatch, native_providers):
    def opts(*options):
        return {"reasoning": True, "reasoning_options": list(options), "limit": {}, "cost": {}}

    effort = lambda *v: {"type": "effort", "values": list(v)}  # noqa: E731
    data = {
        "anthropic": {"models": {
            "claude-opus-5": opts({"type": "toggle"}, effort("low", "medium", "high", "xhigh", "max")),
            "claude-opus-5-5": opts(effort("low", "medium", "high", "xhigh", "max")),
            "claude-haiku-4-5": opts({"type": "toggle"}, {"type": "budget_tokens", "min": 1024}),
        }},
        "google": {"models": {
            "gemini-4-neon": opts(effort("low", "medium", "high", "xhigh")),
            "gemini-2.5-flash": opts({"type": "toggle"}, {"type": "budget_tokens", "min": 0, "max": 24576}),
            "gemini-2.5-pro": opts({"type": "budget_tokens", "min": 128, "max": 32768}),
        }},
    }
    monkeypatch.setattr(models_mod, "catalogue", lambda **k: data)


@pytest.mark.parametrize(
    ("provider", "name", "levels", "default"),
    [
        ("anthropic", "claude-opus-5", ("off", "low", "medium", "high", "xhigh", "max"), "medium"),
        ("anthropic", "claude-opus-5-5", ("low", "medium", "high", "xhigh", "max"), "medium"),  # can't turn off
        ("anthropic", "claude-haiku-4-5", ("off", "low", "medium", "high"), "off"),  # budget only
        ("google_genai", "gemini-4-neon", ("low", "medium", "high"), "medium"),  # no xhigh in this SDK
        ("google_genai", "gemini-2.5-flash", ("off", "low", "medium", "high"), "medium"),
        ("google_genai", "gemini-2.5-pro", ("low", "medium", "high"), "medium"),
    ],
)
def test_claude_and_gemini_picker_levels(native_catalogue, provider, name, levels, default):
    info = models_mod.lookup(provider, name)
    assert info.thinking == levels
    assert info.thinking_default == default


def test_lmstudio_effort_levels_pass_through():
    """gpt-oss in LM Studio lists low/medium/high: sent as they are."""
    info = models_mod.ModelInfo(name="openai/gpt-oss-20b", thinking=("low", "medium", "high"))
    assert models_mod.effort_to_send("lmstudio", info, "high") == "high"


def test_cloud_openai_compatible_sends_only_listed_levels():
    """OpenRouter, Groq, xAI... get `reasoning_effort` only when models.dev
    lists that level for the model -- never a word the provider would 400 on."""
    info = models_mod.ModelInfo(name="x-ai/grok-4.7", thinking=("low", "medium", "high", "xhigh"))
    assert models_mod.effort_to_send("openrouter", info, "xhigh") == "xhigh"
    assert models_mod.effort_to_send("openrouter", info, "off") is None
    assert models_mod.effort_to_send("openrouter", models_mod.ModelInfo(name="m"), "high") is None
