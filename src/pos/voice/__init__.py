"""Local voice-to-text (STT) subsystem for pos."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_MODELS_JSON = Path(__file__).resolve().parent / "models.json"
MODELS_DIR = Path.home() / ".config" / "pos" / "models" / "stt"


def load_models() -> list[dict[str, Any]]:
    """Loads the curated local STT model list from models.json."""
    return json.loads(_MODELS_JSON.read_text(encoding="utf-8"))


def default_model() -> dict[str, Any]:
    """Returns the default (v1) local STT model entry."""
    return load_models()[0]


def get_model(model_id: str | None = None) -> dict[str, Any] | None:
    models = load_models()
    if not model_id:
        return models[0] if models else None
    for m in models:
        if m.get("id") == model_id:
            return m
    return None
