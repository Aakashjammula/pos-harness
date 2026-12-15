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
VALID_TURN_WAITS = {"fast", "normal", "patient"}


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
        # Hands-free voice mode settings:
        "live_model": None,
        "live_quant": None,
        "speak_replies": True,
        "turn_wait": "normal",
        "idle_minutes": 5,
        "fast_answers": True,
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
    live_model = raw.get("live_model")
    if isinstance(live_model, str) and live_model.strip():
        base["live_model"] = live_model.strip()
    elif live_model is None:
        base["live_model"] = None
    live_quant = raw.get("live_quant")
    if isinstance(live_quant, str) and live_quant.strip():
        base["live_quant"] = live_quant.strip().upper()
    elif live_quant is None:
        base["live_quant"] = None
    speak_replies = raw.get("speak_replies", base["speak_replies"])
    if isinstance(speak_replies, bool):
        base["speak_replies"] = speak_replies
    turn_wait = raw.get("turn_wait", base["turn_wait"])
    if turn_wait in VALID_TURN_WAITS:
        base["turn_wait"] = turn_wait
    else:
        base["turn_wait"] = "normal"
    idle = raw.get("idle_minutes", base["idle_minutes"])
    if isinstance(idle, (int, float)) and not isinstance(idle, bool):
        base["idle_minutes"] = max(1, min(60, int(idle)))
    fast_answers = raw.get("fast_answers", base["fast_answers"])
    if isinstance(fast_answers, bool):
        base["fast_answers"] = fast_answers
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
    if "speak_replies" in updates and not isinstance(updates["speak_replies"], bool):
        raise ValueError("speak_replies must be a boolean.")
    if "fast_answers" in updates and not isinstance(updates["fast_answers"], bool):
        raise ValueError("fast_answers must be a boolean.")
    if "idle_minutes" in updates and (
        not isinstance(updates["idle_minutes"], (int, float)) or isinstance(updates["idle_minutes"], bool)
    ):
        raise ValueError("idle_minutes must be a number between 1 and 60.")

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
