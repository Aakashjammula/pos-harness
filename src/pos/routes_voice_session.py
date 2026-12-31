"""WebSocket endpoint `/voice/session` for hands-free voice mode listening."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from pos import voice
from pos.http_headers import websocket_allowed
from pos.tts import runtime as tts_runtime
from pos.voice import download as voice_download
from pos.voice import runtime as voice_runtime
from pos.voice import settings as voice_settings
from pos.voice.live import assets as live_assets
from pos.voice.live.listener import Listener
from pos.voice.live.segmenter import Segmenter
from pos.voice.live.stt import make_adapter
from pos.voice.live.turn import SmartTurn, TurnPolicy
from pos.voice.live.vad import SileroVad

log = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])

MAX_AUDIO_FRAME_BYTES = 65_536
MAX_TEXT_FRAME_BYTES = 16_384
OUT_QUEUE_MAXSIZE = 256

_WARMUP_LOCK = threading.Lock()
_WARMUP_ACTIVE = False


def make_listener(
    start_msg: dict[str, Any],
    emit: Callable[[dict[str, Any]], None],
) -> tuple[Listener, dict[str, Any]]:
    """Build a real Listener from voice settings and installed models.

    Monkeypatchable in tests to inject fake VAD / turn / STT components.
    """
    inst = live_assets.installed()
    if not (inst and all(inst.values())):
        raise RuntimeError("Install the listening models in Settings → Voice input.")

    cfg = voice_settings.load()
    model_id = start_msg.get("model") or cfg.get("live_model") or cfg.get("model")
    quant = start_msg.get("quant") or (
        None if start_msg.get("model") else (cfg.get("live_quant") or cfg.get("quant"))
    )
    model = voice.get_model(model_id, quant) or voice.default_model(quant)
    rt = voice_runtime.get_runtime(str(model.get("runtime", "transcribe_cpp")))
    if not rt.available():
        raise RuntimeError("The voice runtime is not installed. Run: uv sync --group voice")
    if not voice_download.is_installed(model):
        raise RuntimeError("Voice model is not downloaded yet. Open Settings → Voice input to download it.")

    wait = str(start_msg.get("wait") or cfg.get("turn_wait") or "normal")
    vad = SileroVad()
    segmenter = Segmenter(vad)
    policy = TurnPolicy(SmartTurn(), wait=wait)
    stt = make_adapter(model, cfg)
    listener = Listener(segmenter, policy, stt, emit)

    # Warm up STT + TTS in the background while the user starts speaking,
    # keeping server boot lazy (0 RAM when Voice Mode is off) and Turn 1 fast.
    def _warmup() -> None:
        global _WARMUP_ACTIVE
        try:
            try:
                rt.load(
                    voice_download.model_file_path(model),
                    str(cfg.get("device") or "auto"),
                    need_bytes=model.get("vram_estimate_bytes"),
                )
            except Exception as exc:
                log.debug("Background STT warmup skipped: %s", exc)
            if cfg.get("speak_replies", True):
                try:
                    tts_runtime.warmup_selected()
                except Exception as exc:
                    log.debug("Background TTS warmup skipped: %s", exc)
        finally:
            with _WARMUP_LOCK:
                _WARMUP_ACTIVE = False

    with _WARMUP_LOCK:
        start_warmup = not _WARMUP_ACTIVE
        if start_warmup:
            _WARMUP_ACTIVE = True
    if start_warmup:
        threading.Thread(target=_warmup, name="pos-voice-warmup", daemon=True).start()
    return listener, {"stt_kind": stt.kind, "model": str(model["id"])}


@router.websocket("/session")
async def voice_session(ws: WebSocket) -> None:
    if not websocket_allowed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()

    loop = asyncio.get_running_loop()
    out_q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=OUT_QUEUE_MAXSIZE)

    def _enqueue(ev: dict[str, Any] | None) -> None:
        try:
            out_q.put_nowait(ev)
        except asyncio.QueueFull:
            with contextlib.suppress(asyncio.QueueEmpty):
                out_q.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                out_q.put_nowait(ev)

    def _emit(ev: dict[str, Any]) -> None:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_enqueue, ev)

    async def _sender() -> None:
        try:
            while True:
                ev = await out_q.get()
                if ev is None:
                    break
                await ws.send_json(ev)
        except Exception:
            pass

    sender_task = asyncio.create_task(_sender())
    listener: Listener | None = None
    try:
        raw_start = await ws.receive_text()
        if len(raw_start.encode("utf-8")) > MAX_TEXT_FRAME_BYTES:
            _emit({"type": "error", "message": "Message too large."})
            return
        start = json.loads(raw_start)
        if not isinstance(start, dict) or start.get("type") != "start":
            _emit({"type": "error", "message": "Expected a start message."})
            return

        try:
            listener, meta = await asyncio.to_thread(make_listener, start, _emit)
        except Exception as exc:
            _emit({"type": "error", "message": str(exc) or "Could not start voice session."})
            return

        _emit({"type": "ready", "stt_kind": meta["stt_kind"], "model": meta["model"]})

        while True:
            msg = await ws.receive()
            msg_type = msg.get("type")
            if msg_type == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                pcm = msg["bytes"]
                if len(pcm) > MAX_AUDIO_FRAME_BYTES:
                    _emit({"type": "error", "message": "Audio frame too large."})
                    continue
                if len(pcm) % 2 != 0:
                    _emit({"type": "error", "message": "Audio frame must be 16-bit PCM (even byte length)."})
                    continue
                await asyncio.to_thread(listener.frame, pcm)
            elif msg.get("text") is not None:
                raw_text = msg["text"]
                if len(raw_text.encode("utf-8")) > MAX_TEXT_FRAME_BYTES:
                    _emit({"type": "error", "message": "Message too large."})
                    continue
                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError:
                    _emit({"type": "error", "message": "Invalid JSON message."})
                    continue
                if not isinstance(data, dict):
                    continue
                kind = data.get("type")
                if kind == "speaking":
                    listener.set_speaking(bool(data.get("on")), str(data.get("text") or ""))
                elif kind == "busy":
                    listener.set_busy(bool(data.get("on")))
                elif kind == "end":
                    break
    except WebSocketDisconnect:
        pass
    except (ValueError, json.JSONDecodeError):
        _emit({"type": "error", "message": "Invalid message."})
    finally:
        if listener is not None:
            with contextlib.suppress(BaseException):
                import anyio

                with anyio.CancelScope(shield=True):
                    await asyncio.to_thread(listener.close)
        with contextlib.suppress(RuntimeError):
            _enqueue(None)
        sender_task.cancel()
        with contextlib.suppress(BaseException):
            await sender_task
        with contextlib.suppress(Exception):
            await ws.close()
