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
    assert ids == ["llamacpp", "lmstudio", "ollama", "openai", "azure_openai"]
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
    assert len(res.json()["providers"]) == 5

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
