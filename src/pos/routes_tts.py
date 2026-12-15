"""Read aloud (local TTS): settings, models, downloads, and the audio socket.

WebSocket /tts/stream, one utterance per connection:
  client -> {"type": "start", "model"?, "quant"?, "voice"?, "speed"?}
            {"type": "text", "text": "..."}   (one or more)
            {"type": "end"}                    (speak what was sent)
            {"type": "cancel"}                 (any time)
  server -> {"type": "meta", "sample_rate": N, "model": id, "voice": v}
            binary frames: 16-bit little-endian mono PCM at sample_rate
            {"type": "done"} | {"type": "error", "error": "..."}
Today the whole message is sent before "end" (the 🔊 button). Live reading
will send a reply's text as it streams, through the same messages.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from pos import tts
from pos.http_headers import websocket_allowed
from pos.tts import download as tts_download
from pos.tts import runtime as tts_runtime
from pos.tts import settings as tts_settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/tts", tags=["tts"])

INSTALL_COMMAND = "uv sync --group tts"
MAX_TEXT_CHARS = 50_000  # a very long reply; beyond this the request is refused
_DOWNLOADING: set[str] = set()
_DOWNLOADING_LOCK = threading.Lock()


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _selected(model_id: str | None = None, quant: str | None = None) -> dict[str, Any]:
    cfg = tts_settings.load()
    if model_id:
        model = tts.get_model(model_id, quant)
        if model is None:
            raise HTTPException(status_code=404, detail="Unknown read-aloud model.")
        return model
    return tts.get_model(cfg.get("model"), cfg.get("quant")) or tts.default_model(cfg.get("quant"))


def _public(model: dict[str, Any]) -> dict[str, Any]:
    entry = tts._find(model["id"]) or model
    installed = set(tts_download.installed_quants(entry))
    return {
        "id": entry["id"],
        "label": entry["label"],
        "engine": entry["engine"],
        "languages": entry["languages"],
        "license": entry["license"],
        "license_custom": entry.get("license_custom", False),
        "gated": entry.get("gated", False),
        "repo": entry["repo"],
        "streaming": entry.get("streaming", False),
        "speed_control": entry.get("speed_control", True),
        "notes": entry.get("notes", ""),
        "default_quant": entry["default_quant"],
        "default_voice": entry.get("default_voice"),
        "sample_rate": entry["sample_rate"],
        "variants": [
            {"quant": v["quant"], "size_bytes": tts.resolve(entry, v["quant"])["size_bytes"],
             "installed": v["quant"].upper() in installed}
            for v in entry["variants"]
        ],
    }


@router.get("/status")
async def tts_status():
    model = _selected()
    engine = tts_runtime.get_engine(model["engine"])
    return {
        "installed": await asyncio.to_thread(engine.available),
        "install_command": INSTALL_COMMAND,
        "model": {**_public(model), "quant": model["quant"],
                  "ready": await asyncio.to_thread(tts_download.is_installed, model)},
        "settings": tts_settings.load(),
    }


@router.get("/models")
async def tts_models():
    return await asyncio.to_thread(lambda: [_public(tts.resolve(m)) for m in tts.load_models()])


@router.get("/voices")
async def tts_voices(model_id: str | None = Query(default=None)):
    model = _selected(model_id)
    engine = tts_runtime.get_engine(model["engine"])
    voices = await asyncio.to_thread(engine.voices, model) if tts_download.is_installed(model) else model.get("voices") or []
    return {"model_id": model["id"], "default_voice": model.get("default_voice"),
            "voices": [{k: v for k, v in voice.items() if k != "file"} for voice in voices]}


@router.get("/settings")
async def get_tts_settings():
    return tts_settings.load()


class TtsSettingsPayload(BaseModel):
    model: str | None = None
    quant: str | None = None
    voice: str | None = None
    speed: float | None = None
    language: str | None = None


@router.put("/settings")
async def put_tts_settings(payload: TtsSettingsPayload):
    patch = payload.model_dump(exclude_unset=True)
    if patch.get("model") and tts._find(patch["model"]) is None:
        raise HTTPException(status_code=400, detail="Unknown read-aloud model.")
    try:
        return tts_settings.save(patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/model/download")
async def download_tts_model(model_id: str | None = Query(default=None), quant: str | None = Query(default=None)):
    model = _selected(model_id, quant)
    key = f"{model['id']}:{model['quant']}"
    with _DOWNLOADING_LOCK:
        if key in _DOWNLOADING:
            raise HTTPException(status_code=409, detail="This model is already downloading.")
    cancel = threading.Event()

    async def _stream():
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
                for progress in tts_download.download_model(model, cancel=cancel):
                    ev = "done" if progress.get("status") == "done" else "progress"
                    loop.call_soon_threadsafe(queue.put_nowait, (ev, progress))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status": "error", "error": str(exc)}))
            finally:
                with _DOWNLOADING_LOCK:
                    _DOWNLOADING.discard(key)
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(queue.put_nowait, None)

        task = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield _sse(*item)
        finally:
            cancel.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(task)

    return StreamingResponse(_stream(), media_type="text/event-stream")


@router.delete("/model")
async def delete_tts_model(model_id: str | None = Query(default=None), quant: str | None = Query(default=None)):
    model = _selected(model_id, quant)
    with _DOWNLOADING_LOCK:
        if f"{model['id']}:{model['quant']}" in _DOWNLOADING:
            raise HTTPException(status_code=409, detail="This size is downloading. Cancel the download first.")
    engine = tts_runtime.get_engine(model["engine"])

    def _do() -> bool:
        with engine.lock:
            engine.unload()
            return tts_download.delete_model(model)

    removed = await asyncio.to_thread(_do)
    return {"deleted": removed, "model_id": model["id"], "quant": model["quant"]}


async def _send_error(ws: WebSocket, message: str) -> None:
    with contextlib.suppress(Exception):
        await ws.send_json({"type": "error", "error": message})


@router.websocket("/stream")
async def tts_stream(ws: WebSocket):
    if not websocket_allowed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    cancel = threading.Event()
    try:
        start = await ws.receive_json()
        if start.get("type") != "start":
            await _send_error(ws, "Expected a start message.")
            return
        cfg = tts_settings.load()
        try:
            model = _selected(start.get("model"), start.get("quant") or (None if start.get("model") else cfg.get("quant")))
        except HTTPException as exc:
            await _send_error(ws, str(exc.detail))
            return
        voice = start.get("voice") or (cfg.get("voice") if cfg.get("model") in (None, model["id"]) else None)
        speed = float(start.get("speed") or cfg.get("speed") or 1.0)
        model = {**model, "_lang": cfg.get("language") or "en"}

        parts: list[str] = []
        size = 0
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "text":
                part = str(msg.get("text") or "")
                size += len(part)
                if size > MAX_TEXT_CHARS:
                    await _send_error(ws, "That message is too long to read aloud.")
                    return
                parts.append(part)
            elif kind == "end":
                break
            elif kind == "cancel":
                return
        await ws.send_json({"type": "meta", "sample_rate": model["sample_rate"], "model": model["id"],
                            "voice": voice or model.get("default_voice")})

        queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue(maxsize=64)
        loop = asyncio.get_running_loop()

        def _put(item: bytes | Exception | None) -> None:
            # Blocks the worker when the client reads slowly (backpressure).
            with contextlib.suppress(RuntimeError):
                asyncio.run_coroutine_threadsafe(queue.put(item), loop).result()

        def _worker() -> None:
            try:
                for chunk in tts_runtime.speak(model, "".join(parts), voice, speed, cancel):
                    if cancel.is_set():
                        break
                    _put(tts_runtime.to_pcm16(chunk))
            except Exception as exc:
                log.exception("Read aloud failed")
                _put(exc)
            finally:
                _put(None)

        async def _watch_cancel() -> None:
            # A "cancel" message, or the client going away, stops synthesis.
            try:
                while True:
                    msg = await ws.receive_json()
                    if msg.get("type") == "cancel":
                        break
            except Exception:
                pass
            cancel.set()

        watcher = asyncio.create_task(_watch_cancel())
        task = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    await _send_error(ws, str(item) or "Read aloud failed.")
                    return
                if not cancel.is_set():
                    await ws.send_bytes(item)
            if not cancel.is_set():
                await ws.send_json({"type": "done"})
        finally:
            cancel.set()
            watcher.cancel()
            # Drain so a worker blocked on a full queue can finish.
            while not task.done():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                await asyncio.sleep(0.01)
    except WebSocketDisconnect:
        cancel.set()
    except (ValueError, json.JSONDecodeError):
        await _send_error(ws, "Bad message.")
    finally:
        cancel.set()
        with contextlib.suppress(Exception):
            await ws.close()
