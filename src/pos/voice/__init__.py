"""Local voice-to-text (STT) subsystem for pos."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_MODELS_JSON = Path(__file__).resolve().parent / "models.json"
MODELS_DIR = Path.home() / ".config" / "pos" / "models" / "stt"

# Backup Hugging Face repos holding copies of catalog files at
# <repo>/<model id>/<file name>, tried in order when the model's own repo
# fails. Same bytes, so the SHA-256 check still applies. Extra mirrors can be
# added with POS_VOICE_MIRRORS="user/repo,other/repo".
MIRRORS: list[str] = []


def mirror_repos() -> list[str]:
    extra = [m.strip() for m in os.environ.get("POS_VOICE_MIRRORS", "").split(",") if m.strip()]
    return [*MIRRORS, *(m for m in extra if m not in MIRRORS)]


def load_models() -> list[dict[str, Any]]:
    """Loads the curated local STT model catalog from models.json.

    Each entry is a model with several sizes (`variants`, one per
    quantization); `resolve` picks one and returns a concrete entry."""
    return json.loads(_MODELS_JSON.read_text(encoding="utf-8"))


def _find(model_id: str | None) -> dict[str, Any] | None:
    models = load_models()
    if not models:
        return None
    if not model_id:
        return models[0]
    for m in models:
        if m.get("id") == model_id or model_id in m.get("aliases", []):
            return m
    return None


def resolve(entry: dict[str, Any], quant: str | None = None) -> dict[str, Any]:
    """The catalog entry with one size chosen: adds quant, file, size_bytes,
    sha256 and vram_estimate_bytes. An unknown quant falls back to the default."""
    variants = entry.get("variants") or []
    want = (quant or entry.get("default_quant") or "").upper()
    pick = next((v for v in variants if v["quant"].upper() == want), None)
    if pick is None:
        pick = next((v for v in variants if v["quant"] == entry.get("default_quant")), variants[0] if variants else None)
    out = dict(entry)
    if pick is not None:
        out.update(
            quant=pick["quant"],
            file=pick["file"],
            size_bytes=pick["size_bytes"],
            sha256=pick["sha256"],
            vram_estimate_bytes=int(pick["size_bytes"]) + int(entry.get("vram_overhead_bytes", 0)),
        )
    return out


def default_model(quant: str | None = None) -> dict[str, Any]:
    """The default model (the catalog's first entry), at `quant` or its default size."""
    return resolve(load_models()[0], quant)


def get_model(model_id: str | None = None, quant: str | None = None) -> dict[str, Any] | None:
    """A model by id (or a former id), resolved to one size."""
    entry = _find(model_id)
    return resolve(entry, quant) if entry is not None else None
