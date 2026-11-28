"""LM Studio's server can require an API token; pos sends it when set."""

from __future__ import annotations

import io
import json

from pos import config
from pos import models as models_mod


def test_chat_model_sends_the_key(monkeypatch):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "LMSTUDIO_API_KEY", "sk-lm-test")
    model = config.build_model("lmstudio:spark")
    assert model.openai_api_key.get_secret_value() == "sk-lm-test"


def test_model_listing_and_info_send_the_key(monkeypatch):
    monkeypatch.setattr(config, "LMSTUDIO_BASE_URL", "http://localhost:1234/v1")
    monkeypatch.setattr(config, "LMSTUDIO_API_KEY", "sk-lm-test")
    seen = []

    def fake(request, timeout=5):
        seen.append(request.get_header("Authorization"))
        return io.BytesIO(json.dumps({"data": [], "models": []}).encode())

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake)
    models_mod.lmstudio_models("http://localhost:1234/v1")
    models_mod.lmstudio_info("spark")
    assert seen and all(h == "Bearer sk-lm-test" for h in seen)
