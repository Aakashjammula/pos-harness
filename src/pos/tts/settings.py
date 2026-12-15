"""Read-aloud settings, stored in ~/.config/pos/tts.json."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

SETTINGS_PATH = Path.home() / ".config" / "pos" / "tts.json"
DEFAULTS: dict[str, Any] = {"model": None, "quant": None, "voice": None, "speed": 1.0, "language": "en"}
SPEED_RANGE = (0.5, 2.0)
_LOCK = threading.Lock()


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in data:
            out[key] = data[key]
    if isinstance(out["quant"], str):
        out["quant"] = out["quant"].upper()
    try:
        speed = float(out["speed"])
    except (TypeError, ValueError):
        speed = 1.0
    out["speed"] = min(SPEED_RANGE[1], max(SPEED_RANGE[0], speed))
    return out


def load() -> dict[str, Any]:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return _clean(data if isinstance(data, dict) else {})


def save(patch: dict[str, Any]) -> dict[str, Any]:
    for key in ("model", "quant", "voice", "language"):
        if key in patch and patch[key] is not None and not isinstance(patch[key], str):
            raise ValueError(f"{key} must be a string or null")
    if "speed" in patch and not isinstance(patch["speed"], (int, float)):
        raise ValueError("speed must be a number")
    with _LOCK:
        merged = _clean({**load(), **{k: v for k, v in patch.items() if k in DEFAULTS}})
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return merged
