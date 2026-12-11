"""Which LM Studio models the picker offers, and in what order."""

from __future__ import annotations

import io
import json
import urllib.error

from pos import config
from pos import models as models_mod

NATIVE = {"data": [
    {"id": "frognano-4b", "type": "vlm", "state": "not-loaded"},
    {"id": "spark-x2.6-4b", "type": "llm", "state": "loaded"},
    {"id": "text-embedding-nomic", "type": "embeddings", "state": "not-loaded"},
    {"id": "lfm3-1.7b", "type": "llm", "state": "not-loaded"},
]}


def _urlopen(routes):
    def fake(request, timeout=5):
        for suffix, body in routes.items():
            if request.full_url.endswith(suffix):
                if body is None:
                    raise urllib.error.URLError("not found")
                return io.BytesIO(json.dumps(body).encode())
        raise urllib.error.URLError(request.full_url)
    return fake


def test_loaded_models_come_first_and_embeddings_are_left_out(monkeypatch):
    monkeypatch.setattr(config, "LMSTUDIO_API_KEY", None)
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen({"/api/v0/models": NATIVE}))
    ids, error = models_mod.lmstudio_models("http://localhost:1234/v1")
    assert error is None
    assert ids == ["spark-x2.6-4b", "frognano-4b", "lfm3-1.7b"]


def test_falls_back_to_the_openai_list_without_the_native_api(monkeypatch):
    monkeypatch.setattr(config, "LMSTUDIO_API_KEY", None)
    routes = {"/api/v0/models": None, "/v1/models": {"data": [{"id": "b"}, {"id": "a"}]}}
    monkeypatch.setattr(models_mod.urllib.request, "urlopen", _urlopen(routes))
    assert models_mod.lmstudio_models("http://localhost:1234/v1") == (["a", "b"], None)
