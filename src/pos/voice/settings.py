"""Persistent voice input settings stored in ~/.config/pos/voice.json."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from pos.voice import default_model

SETTINGS_PATH = Path.home() / ".config" / "pos" / "voice.json"

VALID_SOURCES = {None, "local", "browser"}
VALID_DEVICES = {"auto", "cpu", "gpu"}
VALID_MODES = {"clean", "verbatim"}


def defaults() -> dict[str, Any]:
    return {
        "source": None,
        "model": default_model()["id"],
        # Model size (quantization, e.g. "Q4_K_M"); None means the model's default.
        "quant": None,
        "device": "auto",
        "language": "en",
        "mode": "clean",
        "keep_recordings": False,
    }


def _clean(raw: dict[str, Any]) -> dict[str, Any]:
    base = defaults()
    source = raw.get("source", base["source"])
    if source in VALID_SOURCES:
        base["source"] = source
    model = raw.get("model")
    if isinstance(model, str) and model.strip():
        base["model"] = model.strip()
    quant = raw.get("quant")
    if isinstance(quant, str) and quant.strip():
        base["quant"] = quant.strip().upper()
    device = raw.get("device", base["device"])
    if device in VALID_DEVICES:
        base["device"] = device
    language = raw.get("language", base["language"])
    if isinstance(language, str) and language.strip():
        base["language"] = language.strip().lower()
    mode = raw.get("mode", base["mode"])
    if mode in VALID_MODES:
        base["mode"] = mode
    keep = raw.get("keep_recordings", base["keep_recordings"])
    if isinstance(keep, bool):
        base["keep_recordings"] = keep
    return base


def load() -> dict[str, Any]:
    """Reads voice settings from disk, falling back to defaults."""
    if not SETTINGS_PATH.is_file():
        return defaults()
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return _clean(data)
    except (OSError, json.JSONDecodeError):
        pass
    return defaults()


def save(updates: dict[str, Any]) -> dict[str, Any]:
    """Validates and merges `updates` into voice settings, writing atomically."""
    if "source" in updates and updates["source"] not in VALID_SOURCES:
        raise ValueError("source must be 'local', 'browser', or null.")
    if "device" in updates and updates["device"] not in VALID_DEVICES:
        raise ValueError("device must be 'auto', 'cpu', or 'gpu'.")
    if "mode" in updates and updates["mode"] not in VALID_MODES:
        raise ValueError("mode must be 'clean' or 'verbatim'.")
    if "quant" in updates and updates["quant"] is not None and (
        not isinstance(updates["quant"], str) or not updates["quant"].strip()
    ):
        raise ValueError("quant must be a size name such as 'Q8_0', or null.")
    if "keep_recordings" in updates and not isinstance(updates["keep_recordings"], bool):
        raise ValueError("keep_recordings must be a boolean.")
    if "language" in updates and (not isinstance(updates["language"], str) or not updates["language"].strip()):
        raise ValueError("language must be a non-empty string.")

    current = load()
    merged = _clean({**current, **updates})
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(SETTINGS_PATH.parent), prefix=".voice-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, SETTINGS_PATH)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return merged
