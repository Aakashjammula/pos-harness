"""Catalog, installation status, and verified download for listening models."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

from pos.voice import download as voice_download
from pos.voice import live as voice_live

_MODELS_JSON = Path(__file__).resolve().parent / "models.json"


def catalog() -> list[dict[str, Any]]:
    """Return the curated listening model entries."""
    return json.loads(_MODELS_JSON.read_text(encoding="utf-8"))


def get_asset(asset_id: str) -> dict[str, Any] | None:
    for item in catalog():
        if item.get("id") == asset_id:
            return item
    return None


def _as_download_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        **entry,
        "size_bytes": int(entry["size"]),
        "_dir": str(voice_live.MODELS_DIR / str(entry["id"])),
    }


def path(asset_id: str) -> Path:
    entry = get_asset(asset_id)
    if entry is None:
        raise KeyError(f"Unknown listening asset: {asset_id}")
    return voice_live.MODELS_DIR / str(entry["id"]) / str(entry["file"])


def installed() -> dict[str, bool]:
    out: dict[str, bool] = {}
    for entry in catalog():
        out[str(entry["id"])] = voice_download.is_installed(_as_download_entry(entry))
    return out


def download(
    asset_id: str,
    *,
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 60.0,
    cancel: threading.Event | None = None,
) -> Iterator[dict[str, Any]]:
    """Download one listening model into `MODELS_DIR/<id>/<file>`."""
    entry = get_asset(asset_id)
    if entry is None:
        raise KeyError(f"Unknown listening asset: {asset_id}")
    yield from voice_download.download_model(
        _as_download_entry(entry),
        base_url=base_url,
        transport=transport,
        timeout=timeout,
        cancel=cancel,
    )
