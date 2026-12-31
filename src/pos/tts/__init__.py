"""Local text-to-speech ("Read aloud"): model catalog.

Each model lists its sizes (`variants`, the files that differ) and the files
every size needs (`shared_files`). Files come from the model's Hugging Face
repo at a pinned commit, or from a fixed `url` (Kokoro's ONNX build is a
GitHub release). Downloads reuse voice input's resumable, verified downloader.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

MODELS_DIR = Path.home() / ".config" / "pos" / "models" / "tts"
_CATALOG = Path(__file__).with_name("models.json")


@functools.lru_cache(maxsize=1)
def _load_models_cached(path: Path, mtime_ns: int) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_models() -> list[dict[str, Any]]:
    return _load_models_cached(_CATALOG, _CATALOG.stat().st_mtime_ns)


def _find(model_id: str | None) -> dict[str, Any] | None:
    if not model_id:
        return None
    return next((m for m in load_models() if m["id"] == model_id), None)


def model_dir(entry: dict[str, Any]) -> Path:
    return MODELS_DIR / str(entry["id"])


def resolve(entry: dict[str, Any], quant: str | None = None) -> dict[str, Any]:
    """The model with one size chosen: `quant`, `files` (that size's files plus
    the shared ones) and `size_bytes`. An unknown size falls back to the default."""
    variants = {v["quant"].upper(): v for v in entry["variants"]}
    q = (quant or "").upper()
    if q not in variants:
        q = str(entry["default_quant"]).upper()
    files = [*variants[q]["files"], *entry.get("shared_files", [])]
    return {**entry, "quant": q, "files": files, "size_bytes": sum(int(f["size_bytes"]) for f in files)}


def default_model(quant: str | None = None) -> dict[str, Any]:
    return resolve(load_models()[0], quant)


def get_model(model_id: str | None = None, quant: str | None = None) -> dict[str, Any] | None:
    entry = _find(model_id)
    return resolve(entry, quant) if entry else None
