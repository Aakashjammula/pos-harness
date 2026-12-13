"""REST routes for local voice input (STT)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from pos import voice
from pos.voice import download as voice_download
from pos.voice import recordings as voice_recordings
from pos.voice import runtime as voice_runtime
from pos.voice import settings as voice_settings

router = APIRouter(prefix="/voice", tags=["voice"])

INSTALL_COMMANDS = {
    "uv": "uv sync --extra voice",
    "uv_tool": "uv tool install 'pos-harness[voice]'",
    "pip": "pip install 'pos-harness[voice]'",
}


# Model ids with a download running: a second request for the same model is
# refused instead of writing into the same `.partial` file.
_DOWNLOADING: set[str] = set()
_DOWNLOADING_LOCK = threading.Lock()


class VoiceSettingsPayload(BaseModel):
    source: str | None = None
    model: str | None = None
    quant: str | None = None
    device: str | None = None
    language: str | None = None
    mode: str | None = None
    keep_recordings: bool | None = None


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/settings")
def get_voice_settings():
    return voice_settings.load()


@router.put("/settings")
def put_voice_settings(body: VoiceSettingsPayload):
    updates = body.model_dump(exclude_unset=True)
    try:
        return voice_settings.save(updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/status")
async def get_voice_status():
    cfg = voice_settings.load()
    model = voice.get_model(cfg.get("model"), cfg.get("quant")) or voice.default_model(cfg.get("quant"))
    rt = voice_runtime.get_runtime(model.get("runtime", "transcribe_cpp"))

    def _collect() -> dict[str, Any]:
        extra_ok = rt.available()
        devices = rt.devices() if extra_ok else []
        installed = voice_download.is_installed(model)
        rec = voice_recordings.stats()
        return {
            "extra_installed": extra_ok,
            "install_commands": INSTALL_COMMANDS,
            "devices": devices,
            "model": {
                **model,
                "installed": installed,
                "path": str(voice_download.model_file_path(model)),
            },
            "recordings": rec,
        }

    return await asyncio.to_thread(_collect)


@router.get("/models")
async def list_voice_models():
    """Every model in the catalog with each size, and which sizes are downloaded."""

    def _collect() -> list[dict[str, Any]]:
        out = []
        for entry in voice.load_models():
            sizes = []
            for v in entry.get("variants", []):
                resolved = voice.resolve(entry, v["quant"])
                sizes.append({**v, "installed": voice_download.is_installed(resolved)})
            out.append({k: val for k, val in entry.items() if k != "variants"} | {"variants": sizes})
        return out

    return await asyncio.to_thread(_collect)


@router.post("/model/download")
async def download_voice_model(
    model_id: str | None = Query(default=None), quant: str | None = Query(default=None)
):
    cfg = voice_settings.load()
    model = voice.get_model(model_id or cfg.get("model"), quant or (None if model_id else cfg.get("quant")))
    if model is None:
        raise HTTPException(status_code=404, detail="Unknown voice model.")
    key = f"{model['id']}:{model.get('quant')}"
    with _DOWNLOADING_LOCK:
        busy = key in _DOWNLOADING
    if busy:
        raise HTTPException(status_code=409, detail="This model is already downloading.")
    cancel = threading.Event()

    async def _stream():
        # Claimed here, not before the response, so a client that never starts
        # reading can't leave the model marked as downloading.
        with _DOWNLOADING_LOCK:
            if key in _DOWNLOADING:
                yield _sse("error", {"status": "error", "error": "This model is already downloading."})
                return
            _DOWNLOADING.add(key)
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def _worker():
            try:
                for progress in voice_download.download_model(model, cancel=cancel):
                    ev = "done" if progress.get("status") == "done" else "progress"
                    loop.call_soon_threadsafe(queue.put_nowait, (ev, progress))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status": "error", "error": str(exc)}))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        task = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                ev, payload = item
                yield _sse(ev, payload)
        finally:
            # The client went away (setup closed) or the download ended: stop
            # the worker between chunks, then free the model for a new request.
            cancel.set()
            try:
                await task
            finally:
                with _DOWNLOADING_LOCK:
                    _DOWNLOADING.discard(key)

    return StreamingResponse(_stream(), media_type="text/event-stream")


@router.delete("/model")
async def delete_voice_model(
    model_id: str | None = Query(default=None), quant: str | None = Query(default=None)
):
    cfg = voice_settings.load()
    model = voice.get_model(model_id or cfg.get("model"), quant or (None if model_id else cfg.get("quant")))
    if model is None:
        raise HTTPException(status_code=404, detail="Unknown voice model.")

    def _do() -> bool:
        rt = voice_runtime.get_runtime(model.get("runtime", "transcribe_cpp"))
        rt.unload()
        return voice_download.delete_model(model)

    removed = await asyncio.to_thread(_do)
    return {"deleted": removed, "model_id": model["id"], "quant": model.get("quant")}


@router.post("/transcribe")
async def transcribe_voice(
    request: Request,
    file: UploadFile | None = File(default=None),
    language: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    device: str | None = Query(default=None),
    test: bool = Query(default=False),
):
    if file is not None:
        wav_bytes = await file.read()
    else:
        wav_bytes = await request.body()

    cfg = voice_settings.load()
    model = voice.get_model(cfg.get("model"), cfg.get("quant")) or voice.default_model(cfg.get("quant"))
    rt = voice_runtime.get_runtime(model.get("runtime", "transcribe_cpp"))

    if not rt.available():
        raise HTTPException(
            status_code=503,
            detail=f"Voice extra is not installed. Run: {INSTALL_COMMANDS['uv']}",
        )
    if not voice_download.is_installed(model):
        raise HTTPException(
            status_code=409,
            detail="Voice model is not downloaded yet. Open Voice setup to download it.",
        )

    eff_device = device if device in voice_settings.VALID_DEVICES else cfg["device"]
    eff_language = (language or cfg["language"] or "en").strip().lower()
    eff_mode = mode if mode in voice_settings.VALID_MODES else cfg["mode"]
    model_path = voice_download.model_file_path(model)

    def _run() -> dict[str, Any]:
        pcm, duration = voice_runtime.decode_wav_to_pcm16k(wav_bytes)
        t0 = time.perf_counter()
        resolved_device = rt.load(model_path, eff_device)
        if voice_runtime.is_silent(pcm):
            # Nothing said: don't let the model make a sentence up.
            return {
                "text": "",
                "seconds": 0.0,
                "duration_seconds": round(duration, 2),
                "device": "none",
                "silent": True,
                "peak_db": voice_runtime.level_db(voice_runtime.peak_level(pcm)),
            }
        text = rt.transcribe(pcm, language=None if eff_language == "auto" else eff_language, mode=eff_mode)
        elapsed = round(time.perf_counter() - t0, 2)

        if cfg.get("keep_recordings") and not test:
            voice_recordings.save_recording(
                wav_bytes,
                {
                    "text": text,
                    "model": model["id"],
                    "language": eff_language,
                    "mode": eff_mode,
                    "device": resolved_device,
                    "duration_seconds": round(duration, 2),
                    "transcribe_seconds": elapsed,
                },
            )
        return {
            "text": text,
            "seconds": elapsed,
            "duration_seconds": round(duration, 2),
            "device": resolved_device,
        }

    try:
        return await asyncio.to_thread(_run)
    except voice_runtime.AudioFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except voice_runtime.DeviceUnavailableError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except voice_runtime.RuntimeUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Transcription failed: {exc}") from exc


@router.delete("/recordings")
async def delete_voice_recordings():
    deleted = await asyncio.to_thread(voice_recordings.delete_all)
    return {"deleted": deleted, "recordings": voice_recordings.stats()}
