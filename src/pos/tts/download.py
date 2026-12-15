"""Downloads a TTS model's files (one size plus shared files), and Phonon
voices on demand, with voice input's resumable, verified downloader."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

from pos import tts
from pos.voice import download as dl


def _file_job(model: dict[str, Any], f: dict[str, Any], folder: Path | None = None) -> dict[str, Any]:
    """One file in the shape the voice downloader takes."""
    repo = f.get("repo") or model["repo"]
    return {
        "id": model["id"],
        "repo": repo,
        "revision": f.get("revision") if f.get("repo") else model.get("revision"),
        "file": f["path"],
        "size_bytes": int(f["size_bytes"]),
        "sha256": f.get("sha256") or "",
        # The token is only needed (and only sent) for the model's own gated repo.
        "gated": bool(model.get("gated")) and repo == model["repo"] and not f.get("url"),
        "url": f.get("url"),
        "_dir": str(folder or tts.model_dir(model)),
    }


def file_path(model: dict[str, Any], f: dict[str, Any]) -> Path:
    return tts.model_dir(model) / f["path"]


def is_installed(model: dict[str, Any]) -> bool:
    return all(dl.is_installed(_file_job(model, f)) for f in model["files"])


def installed_quants(entry: dict[str, Any]) -> list[str]:
    out = []
    for v in entry["variants"]:
        m = tts.resolve(entry, v["quant"])
        if is_installed(m):
            out.append(m["quant"])
    return out


def download_model(
    model: dict[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
    cancel: threading.Event | None = None,
) -> Iterator[dict[str, Any]]:
    """Downloads every file of `model` (one size), reporting overall progress."""
    total = int(model["size_bytes"])
    done_before = 0
    for f in model["files"]:
        job = _file_job(model, f)
        size = int(f["size_bytes"])
        for ev in dl.download_model(job, transport=transport, cancel=cancel):
            if ev["status"] == "done":
                break
            got = done_before + int(ev.get("downloaded_bytes") or 0)
            yield {
                "status": "downloading",
                "downloaded_bytes": got,
                "total_bytes": total,
                "percent": round(min(100.0, got / total * 100), 1) if total else 0.0,
                "file": f["path"],
            }
        done_before += size
    yield {"status": "done", "downloaded_bytes": total, "total_bytes": total, "percent": 100.0}


def delete_model(model: dict[str, Any]) -> bool:
    """Deletes this size's own files; shared files go when no other size is left."""
    entry = tts._find(model["id"]) or model
    others = [q for q in installed_quants(entry) if q != model["quant"]]
    own = next(v["files"] for v in entry["variants"] if v["quant"].upper() == model["quant"])
    targets = list(own) if others else list(model["files"])
    removed = False
    for f in targets:
        removed = dl.delete_model(_file_job(model, f)) or removed
    if not others:
        voices_dir = tts.model_dir(model) / "voices"
        if voices_dir.is_dir():
            for p in voices_dir.iterdir():
                p.unlink(missing_ok=True)
        _prune(tts.model_dir(model))
    return removed


def _prune(folder: Path) -> None:
    """Removes empty folders left under `folder`, then `folder` itself."""
    if not folder.is_dir():
        return
    for sub in sorted((p for p in folder.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            sub.rmdir()
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def voice_file(model: dict[str, Any], voice_id: str) -> dict[str, Any] | None:
    """The catalog entry of a downloadable voice (Phonon), if it is one."""
    for v in model.get("voices") or []:
        if v["id"] == voice_id and v.get("file"):
            return v["file"]
    return None


def ensure_voice(model: dict[str, Any], voice_id: str, *, transport: httpx.BaseTransport | None = None) -> Path | None:
    """Downloads a Phonon voice (256 KB) the first time it is used. Returns its
    path, or None for voices that come with the model."""
    f = voice_file(model, voice_id)
    if f is None:
        return None
    job = _file_job(model, f)  # repo path "voices/<id>.safetensors" lands in <model>/voices/
    for _ev in dl.download_model(job, transport=transport):
        pass
    return Path(job["_dir"]) / job["file"]
