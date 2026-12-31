"""Tests for multi-provider registry, discovery, llama.cpp metadata, and REST API."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest
from fastapi.testclient import TestClient

from pos import app as app_mod
from pos import config, models as models_mod, providers


@pytest.fixture
def isolated_providers(tmp_path, monkeypatch):
    pfile = tmp_path / "providers.json"
    monkeypatch.setenv("POS_PROVIDERS_FILE", str(pfile))
    for var in ("LMSTUDIO_BASE_URL", "LMSTUDIO_API_KEY", "LLAMACPP_BASE_URL", "OLLAMA_BASE_URL",
                "OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "POS_MODEL", "POS_MODELS"):
        monkeypatch.delenv(var, raising=False)
    return pfile


def test_builtin_defaults_include_llamacpp_and_lmstudio(isolated_providers):
    items = providers.load_all()
    ids = [p.id for p in items]
    assert ids == ["llamacpp", "lmstudio", "ollama", "openai", "azure_openai", "claude_plan", "chatgpt_plan"]
    by_id = {p.id: p for p in items}
    assert by_id["llamacpp"].enabled is True
    assert by_id["lmstudio"].enabled is True
    assert by_id["ollama"].enabled is False
    assert by_id["openai"].enabled is False
    assert by_id["azure_openai"].enabled is False


def test_upsert_and_delete_custom_provider(isolated_providers):
    saved = providers.upsert({
        "id": "openrouter",
        "name": "OpenRouter",
        "protocol": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "sk-or-1234567890",
        "wire_api": "chat_completions",
        "local": False,
        "enabled": True,
    })
    assert saved.id == "openrouter"
    assert saved.builtin is False
    pub = saved.to_public_dict()
    assert pub["has_api_key"] is True
    assert "sk-or-1234567890" not in json.dumps(pub)

    # Updating without api_key preserves the existing secret.
    patched = providers.upsert({"id": "openrouter", "enabled": False})
    assert patched.enabled is False
    assert patched.resolved_api_key() == "sk-or-1234567890"

    assert providers.delete("openrouter") is True
    assert providers.get("openrouter") is None

    # Built-ins cannot be deleted.
    with pytest.raises(ValueError):
        providers.delete("lmstudio")


def test_split_model_recognizes_custom_and_llamacpp_providers(isolated_providers):
    assert config.split_model("llamacpp:qwen4-35b-a3b") == ("llamacpp", "qwen4-35b-a3b")
    providers.upsert({"id": "vllm", "name": "vLLM", "base_url": "http://127.0.0.1:8001/v1"})
    assert config.split_model("vllm:my-model") == ("vllm", "my-model")


def test_llamacpp_metadata_reads_n_ctx_and_vision(isolated_providers, monkeypatch):
    payload = {
        "data": [{
            "id": "qwen4-35b-a3b",
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
            "meta": {"n_ctx": 65536},
        }]
    }
    monkeypatch.setattr(
        models_mod.urllib.request,
        "urlopen",
        lambda req, timeout=5: io.BytesIO(json.dumps(payload).encode()),
    )
    info = models_mod.lookup("llamacpp", "qwen4-35b-a3b")
    assert info.context_window == 65536
    assert info.vision is True
    assert info.short is not None and info.short.input == 0.0


def test_provider_models_handles_503_loading_and_offline(isolated_providers, monkeypatch):
    llama = providers.get("llamacpp")
    assert llama is not None

    def raise_503(req, timeout=5):
        raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", raise_503)
    ids, err, status = models_mod.provider_models(llama)
    assert ids == []
    assert status == "loading"
    assert err and "503" in err

    def raise_offline(req, timeout=5):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", raise_offline)
    ids, err, status = models_mod.provider_models(llama)
    assert ids == []
    assert status == "offline"


def test_models_endpoint_skips_offline_lmstudio_when_llamacpp_is_up(isolated_providers, monkeypatch):
    def fake_urlopen(req, timeout=5):
        if ":8080/v1/models" in req.full_url:
            return io.BytesIO(json.dumps({"data": [{"id": "qwen4-35b-a3b", "meta": {"n_ctx": 65536}}]}).encode())
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(config, "MODEL_NAME", "")
    monkeypatch.setattr(config, "MODEL_SPECS", [])
    client = TestClient(app_mod.app)
    res = client.get("/models")
    assert res.status_code == 200
    body = res.json()
    assert body["config_error"] is None
    assert [m["name"] for m in body["models"]] == ["llamacpp:qwen4-35b-a3b"]
    assert body["models"][0]["context_window"] == 65536
    assert body["default"] == "llamacpp:qwen4-35b-a3b"


def test_providers_rest_api_crud(isolated_providers, monkeypatch):
    monkeypatch.setattr(
        models_mod.urllib.request,
        "urlopen",
        lambda req, timeout=5: (_ for _ in ()).throw(urllib.error.URLError("offline")),
    )
    client = TestClient(app_mod.app)
    res = client.get("/providers?check=false")
    assert res.status_code == 200
    assert len(res.json()["providers"]) == 7

    res = client.post("/providers", json={
        "id": "groq",
        "name": "Groq",
        "protocol": "openai_compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key": "gsk_secret_1234",
        "wire_api": "chat_completions",
    })
    assert res.status_code == 200
    assert res.json()["provider"]["id"] == "groq"
    assert res.json()["provider"]["has_api_key"] is True

    res = client.patch("/providers/groq", json={"enabled": False})
    assert res.status_code == 200
    assert res.json()["provider"]["enabled"] is False

    res = client.delete("/providers/groq")
    assert res.status_code == 200
    assert res.json()["deleted"] == "groq"


def test_upsert_clears_api_key_when_base_url_host_changes(isolated_providers):
    providers.upsert({
        "id": "custom",
        "name": "Custom",
        "base_url": "https://api.first.example/v1",
        "api_key": "sk-secret-1",
    })
    # Same host, different path: key preserved.
    same = providers.upsert({"id": "custom", "base_url": "https://api.first.example/v2"})
    assert same.resolved_api_key() == "sk-secret-1"
    # Different host without new api_key: key cleared.
    changed = providers.upsert({"id": "custom", "base_url": "https://api.other.example/v1"})
    assert changed.resolved_api_key() == ""


def test_llamacpp_falls_back_to_props_for_context_vision_and_reasoning(isolated_providers, monkeypatch):
    models_mod._MISSING.clear()
    props = {
        "default_generation_settings": {"n_ctx": 32768},
        "modalities": {"vision": True},
        "chat_template": "{% if enable_thinking %}<think>{% endif %}",
    }

    def fake_urlopen(req, timeout=5):
        if req.full_url.endswith("/props"):
            return io.BytesIO(json.dumps(props).encode())
        return io.BytesIO(json.dumps({"data": [{"id": "qwen-local"}]}).encode())

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    info = models_mod.lookup("llamacpp", "qwen-local")
    assert info.context_window == 32768
    assert info.vision is True
    assert info.reasoning is True


def test_lmstudio_providers_json_overrides_static_config(isolated_providers, monkeypatch):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://127.0.0.1:9/v1")
    providers.upsert({
        "id": "lmstudio",
        "name": "LM Studio",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:5678/v1",
        "api_key": "sk-custom-lm",
        "wire_api": "responses",
        "local": True,
    })
    model = config.build_model("lmstudio:spark")
    assert str(model.openai_api_base).rstrip("/") == "http://127.0.0.1:5678/v1"
    assert model.openai_api_key.get_secret_value() == "sk-custom-lm"

    seen: list[tuple[str, str | None]] = []

    def fake_urlopen(req, timeout=5):
        seen.append((req.full_url, req.get_header("Authorization")))
        return io.BytesIO(json.dumps({"models": []}).encode())

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    models_mod.lmstudio_info("spark")
    assert seen and seen[0][0].startswith("http://127.0.0.1:5678/")
    assert seen[0][1] == "Bearer sk-custom-lm"


def test_upsert_preserves_existing_protocol_and_wire_api(isolated_providers):
    openai = providers.upsert({"id": "openai", "enabled": True})
    assert openai.protocol == "openai"
    assert openai.wire_api == "responses"
    assert openai.enabled is True

    lm = providers.upsert({"id": "lmstudio", "enabled": False})
    assert lm.protocol == "openai_compatible"
    assert lm.wire_api == "responses"
    assert lm.enabled is False


def test_llama_server_info_does_not_send_lmstudio_api_key(isolated_providers, monkeypatch):
    models_mod._MISSING.clear()
    monkeypatch.setenv("LMSTUDIO_API_KEY", "sk-lmstudio-secret")
    monkeypatch.setattr(config, "LMSTUDIO_API_KEY", "sk-lmstudio-secret")

    seen_headers: list[tuple[str, str | None]] = []

    def fake_urlopen(req, timeout=5):
        seen_headers.append((req.full_url, req.get_header("Authorization")))
        if req.full_url.endswith("/props"):
            return io.BytesIO(json.dumps({"default_generation_settings": {"n_ctx": 16384}}).encode())
        return io.BytesIO(json.dumps({"data": [{"id": "local-model"}]}).encode())

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    info = models_mod.lookup("llamacpp", "local-model")
    assert info.context_window == 16384
    assert seen_headers
    assert all(auth is None for _, auth in seen_headers)


def test_no_cross_origin_auth_redirect():
    handler = models_mod._NoCrossOriginAuthRedirect()
    req = models_mod.urllib.request.Request(
        "https://api.example.com/v1/models",
        headers={"Authorization": "Bearer secret", "x-api-key": "secret-key", "User-Agent": "pos-harness"},
    )
    # Cross-origin redirect strips Authorization and x-api-key.
    redirected = handler.redirect_request(req, None, 302, "Found", {}, "https://other.example.com/v1/models")
    assert redirected is not None
    assert redirected.get_header("Authorization") is None
    assert redirected.get_header("X-api-key") is None

    # Link-local redirect is blocked.
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/")

    # Scheme downgrade (https -> http non-loopback) is blocked.
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://api.example.com/v1/models")


def test_provider_aliases_include_together_fireworks_moonshot():
    assert models_mod._PROVIDER_ALIASES["together"] == "togetherai"
    assert models_mod._PROVIDER_ALIASES["fireworks"] == "fireworks-ai"
    assert models_mod._PROVIDER_ALIASES["moonshot"] == "moonshotai"


def test_context_window_override_applies_to_local_providers(isolated_providers, monkeypatch):
    from pos import pricing

    monkeypatch.setattr(config, "CONTEXT_WINDOW_OVERRIDE", 48000)
    monkeypatch.setattr(
        models_mod,
        "lookup",
        lambda provider, name: models_mod.ModelInfo(name=name, short=models_mod._FREE, long=models_mod._FREE),
    )
    plan = pricing.plan_for("ollama:llama3.2")
    assert plan.context_window == 48000
    assert plan.known is True
    assert plan.short.input == 0.0


def test_ollama_api_show_detects_context_vision_and_thinking(isolated_providers, monkeypatch):
    models_mod._MISSING.clear()
    seen: list[tuple[str, str, bytes | None]] = []

    def fake_urlopen(req, timeout=5):
        seen.append((req.get_method(), req.full_url, req.data))
        if req.full_url.endswith("/v1/models"):
            return io.BytesIO(json.dumps({"data": [{"id": "qwen3-vl:8b"}]}).encode())
        if req.full_url.endswith("/api/show"):
            return io.BytesIO(json.dumps({
                "model_info": {"qwen3vl.context_length": 131072},
                "capabilities": ["completion", "vision", "tools", "thinking"],
            }).encode())
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    info = models_mod.lookup("ollama", "qwen3-vl:8b")
    assert info.context_window == 131072
    assert info.vision is True
    assert info.reasoning is True
    assert info.thinking == ("off", "on")
    assert info.thinking_default == "on"
    show_calls = [(m, u, d) for m, u, d in seen if u.endswith("/api/show")]
    assert len(show_calls) == 1
    assert show_calls[0][0] == "POST"
    assert json.loads(show_calls[0][2].decode("utf-8")) == {"name": "qwen3-vl:8b"}


def test_local_openai_info_does_not_refetch_v1_models_in_llama_fallback(isolated_providers, monkeypatch):
    models_mod._MISSING.clear()
    urls: list[str] = []

    def fake_urlopen(req, timeout=5):
        urls.append(req.full_url)
        if req.full_url.endswith("/v1/models"):
            return io.BytesIO(json.dumps({"data": [{"id": "local-qwen", "meta": {"n_ctx_train": 65536}}]}).encode())
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    info = models_mod.lookup("llamacpp", "local-qwen")
    assert info.context_window == 65536
    assert sum(u.endswith("/v1/models") for u in urls) == 1


def test_lmstudio_v0_fallback_detects_vlm_vision(isolated_providers, monkeypatch):
    models_mod._MISSING.clear()
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://127.0.0.1:1234/v1")

    def fake_urlopen(req, timeout=5):
        if req.full_url.endswith("/api/v1/models"):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        if req.full_url.endswith("/api/v0/models"):
            return io.BytesIO(json.dumps({
                "data": [{"id": "qwen-vl", "type": "vlm", "loaded_context_length": 32768}],
            }).encode())
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    info = models_mod.lmstudio_info("qwen-vl")
    assert info.context_window == 32768
    assert info.vision is True


def test_titles_reasoning_effort_gating_and_model_name(isolated_providers, monkeypatch):
    from types import SimpleNamespace
    from pos import titles

    providers.upsert({
        "id": "openrouter",
        "name": "OpenRouter",
        "protocol": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "sk-or-test",
    })

    seen_kwargs: list[dict] = []

    class FakeModel:
        def invoke(self, _msgs):
            return SimpleNamespace(
                text="Short chat title",
                usage_metadata={"input_tokens": 10, "output_tokens": 3},
                response_metadata={"model_name": "gpt-4o-mini-2024-07-18"},
            )

    def fake_build(spec, **kwargs):
        seen_kwargs.append(dict(kwargs))
        return FakeModel()

    monkeypatch.setattr(config, "build_model", fake_build)

    # Arbitrary openai_compatible gateway: must NOT pass reasoning_effort.
    monkeypatch.setattr(config, "TITLE_MODEL", "openrouter:meta-llama/llama-3.3-70b")
    title, usage, used = titles.generate("hello", "lmstudio:x")
    assert used == "openrouter:meta-llama/llama-3.3-70b"
    assert title == "Short chat title"
    assert usage == {"input_tokens": 10, "output_tokens": 3, "model_name": "gpt-4o-mini-2024-07-18"}
    assert "reasoning_effort" not in seen_kwargs[-1]

    # A model that thinks: as little as it can, with room for it.
    monkeypatch.setattr(config, "TITLE_MODEL", "openai:gpt-5-nano")
    titles.generate("hello", "lmstudio:x")
    assert seen_kwargs[-1]["reasoning_effort"] == "minimal" and seen_kwargs[-1]["max_tokens"] >= 500

    # One that doesn't: OpenAI refuses the setting there.
    monkeypatch.setattr(config, "TITLE_MODEL", "openai:gpt-4o-mini")
    titles.generate("hello", "lmstudio:x")
    assert "reasoning_effort" not in seen_kwargs[-1]


def test_meter_usage_of_extracts_reasoning_tokens_from_llm_output():
    from types import SimpleNamespace
    from pos import meter

    resp = SimpleNamespace(
        generations=[],
        llm_output={
            "model_name": "o3-mini",
            "token_usage": {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "prompt_tokens_details": {"cached_tokens": 20},
                "completion_tokens_details": {"reasoning_tokens": 30},
            },
        },
    )
    usage, model = meter.usage_of(resp)
    assert model == "o3-mini"
    assert usage is not None
    assert usage["output_token_details"]["reasoning"] == 30
    call = meter.priced(meter.CHAT, "openai:o3-mini", usage, model)
    assert call.reasoning_tokens == 30


