"""REST routes for local voice input (STT)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from pos import voice
from pos.voice import download as voice_download
from pos.voice import recordings as voice_recordings
from pos.voice import runtime as voice_runtime
from pos.voice import settings as voice_settings
from pos.voice.live import assets as live_assets

log = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])

INSTALL_COMMANDS = {
    "uv": "uv sync --group voice",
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
    live_model: str | None = None
    live_quant: str | None = None
    speak_replies: bool | None = None
    turn_wait: str | None = None
    idle_minutes: int | None = None
    fast_answers: bool | None = None


class LiveDownloadPayload(BaseModel):
    id: str


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _too_large(limit: int) -> HTTPException:
    return HTTPException(status_code=413, detail=f"Audio clip is too large (max {limit // (1024 * 1024)} MB).")


async def _read_capped(request: Request, limit: int) -> bytes:
    """The uploaded clip: a raw WAV body, or the `file` part of a multipart
    form. The body is read here, capped, rather than through a `File`
    parameter, which FastAPI would parse (spooling any size to disk) before
    this handler runs."""
    slack = 64 * 1024  # multipart boundaries and part headers
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit + slack:
        raise _too_large(limit)
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit + slack:
            raise _too_large(limit)
        chunks.append(chunk)
    body = b"".join(chunks)

    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        sent = False

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        form = await Request(request.scope, receive).form()
        try:
            part = form.get("file")
            if part is None or isinstance(part, str):
                raise HTTPException(status_code=400, detail="Missing audio: send the clip as the 'file' field.")
            body = await part.read()
        finally:
            await form.close()

    if len(body) > limit:
        raise _too_large(limit)
    return body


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
        # Decide under the lock, but never yield while holding it: a yield
        # suspends here, and anything else taking the lock on the event loop
        # would block the whole server.
        with _DOWNLOADING_LOCK:
            claimed = key not in _DOWNLOADING
            if claimed:
                _DOWNLOADING.add(key)
        if not claimed:
            yield _sse("error", {"status": "error", "error": "This model is already downloading."})
            return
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
                # Freed here, by the thread that writes the .partial, once it
                # has stopped: a new download can't start while this one still
                # has a chunk in flight.
                with _DOWNLOADING_LOCK:
                    _DOWNLOADING.discard(key)
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, None)
                except RuntimeError:
                    pass  # the event loop has closed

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
            # the worker between chunks. Shielded, so a cancelled request still
            # lets the worker finish its current chunk; the worker frees the key.
            cancel.set()
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                pass

    return StreamingResponse(_stream(), media_type="text/event-stream")


@router.delete("/model")
async def delete_voice_model(
    model_id: str | None = Query(default=None), quant: str | None = Query(default=None)
):
    cfg = voice_settings.load()
    model = voice.get_model(model_id or cfg.get("model"), quant or (None if model_id else cfg.get("quant")))
    if model is None:
        raise HTTPException(status_code=404, detail="Unknown voice model.")

    with _DOWNLOADING_LOCK:
        busy = f"{model['id']}:{model.get('quant')}" in _DOWNLOADING
    if busy:
        raise HTTPException(status_code=409, detail="This size is downloading. Cancel the download first.")

    def _do() -> bool:
        rt = voice_runtime.get_runtime(model.get("runtime", "transcribe_cpp"))
        rt.unload_if(voice_download.model_file_path(model))
        return voice_download.delete_model(model)

    removed = await asyncio.to_thread(_do)
    return {"deleted": removed, "model_id": model["id"], "quant": model.get("quant")}


@router.post("/transcribe")
async def transcribe_voice(
    request: Request,
    language: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    device: str | None = Query(default=None),
    test: bool = Query(default=False),
):
    wav_bytes = await _read_capped(request, voice_runtime.MAX_WAV_BYTES)

    cfg = voice_settings.load()
    model = voice.get_model(cfg.get("model"), cfg.get("quant")) or voice.default_model(cfg.get("quant"))
    rt = voice_runtime.get_runtime(model.get("runtime", "transcribe_cpp"))

    if not rt.available():
        raise HTTPException(
            status_code=503,
            detail=f"The voice runtime is not installed. Run: {INSTALL_COMMANDS['uv']}",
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
        if voice_runtime.is_silent(pcm):
            # Nothing said: don't let the model make a sentence up, and don't
            # load a model for it either.
            return {
                "text": "",
                "seconds": 0.0,
                "duration_seconds": round(duration, 2),
                "device": "none",
                "silent": True,
                "peak_db": voice_runtime.level_db(voice_runtime.peak_level(pcm)),
            }
        text, resolved_device, seconds = rt.run(
            model_path,
            eff_device,
            pcm,
            None if eff_language == "auto" else eff_language,
            eff_mode,
            need_bytes=model.get("vram_estimate_bytes"),
        )
        elapsed = round(seconds, 2)  # transcription only; loading the model is not counted

        if cfg.get("keep_recordings") and not test:
            # Keeping a copy is extra: a failure to save (disk full, no
            # permission) must not throw away text that was transcribed.
            try:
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
            except OSError as exc:
                log.warning("Could not save the voice recording: %s", exc)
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


@router.get("/live/status")
async def get_voice_live_status():
    def _collect() -> dict[str, Any]:
        models = live_assets.catalog()
        inst = live_assets.installed()
        return {
            "models": models,
            "installed": inst,
            "ready": bool(inst) and all(inst.values()),
        }

    return await asyncio.to_thread(_collect)


@router.post("/live/download")
async def download_voice_live_asset(body: LiveDownloadPayload):
    entry = live_assets.get_asset(body.id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown listening model.")
    key = f"live:{entry['id']}"
    with _DOWNLOADING_LOCK:
        busy = key in _DOWNLOADING
    if busy:
        raise HTTPException(status_code=409, detail="This listening model is already downloading.")
    cancel = threading.Event()

    async def _stream():
        with _DOWNLOADING_LOCK:
            claimed = key not in _DOWNLOADING
            if claimed:
                _DOWNLOADING.add(key)
        if not claimed:
            yield _sse("error", {"status": "error", "error": "This listening model is already downloading."})
            return
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def _worker():
            try:
                for progress in live_assets.download(entry["id"], cancel=cancel):
                    ev = "done" if progress.get("status") == "done" else "progress"
                    loop.call_soon_threadsafe(queue.put_nowait, (ev, progress))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status": "error", "error": str(exc)}))
            finally:
                with _DOWNLOADING_LOCK:
                    _DOWNLOADING.discard(key)
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, None)
                except RuntimeError:
                    pass

        task = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                ev, payload = item
                yield _sse(ev, payload)
        finally:
            cancel.set()
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                pass

    return StreamingResponse(_stream(), media_type="text/event-stream")
