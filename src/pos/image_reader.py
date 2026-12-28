"""What a model that can't see gets in place of an image.

Settings → General → "Images for models that can't see" (`image_reader`):

- "off" (default): a note that the image isn't shown, as before.
- "ocr": the text in the image. Tesseract when no `ocr_model` is set (a
  small program, CPU only, reads characters and nothing else); otherwise that
  model with a transcribe-only prompt, for an OCR-tuned vision model such as
  PaddleOCR-VL served locally.
- "vision": a description of the image from `vision_model` (any model that
  can see; the same setting the chat offers when an image is attached).

Used for images a tool returns (read_file on a picture) and for images
attached to a chat message. Results are cached by the image's bytes, so the
same picture is read once.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import shutil
import subprocess
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

MODES = ("off", "ocr", "vision")
OCR_PROMPT = "Transcribe all text in this image exactly, keeping its reading order and line breaks. Output only the text."
VISION_PROMPT = (
    "Describe this image for someone who can't see it and needs to work with it: what it is, its layout, every "
    "piece of text in it (verbatim), and any numbers, charts, tables or UI elements with their values. Be factual "
    "and complete; don't guess at what isn't visible."
)
MAX_CHARS = 8000
_MAX_CACHE = 128
_CACHE: OrderedDict[str, str] = OrderedDict()
_CACHE_LOCK = threading.Lock()

Reader = Callable[[bytes, str], str]


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def _tesseract(data: bytes, mime: str) -> str:
    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("Tesseract isn't installed (e.g. `sudo pacman -S tesseract tesseract-data-eng`).")
    p = subprocess.run([exe, "stdin", "stdout"], input=data, capture_output=True, timeout=120, check=False)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode(errors="replace").strip()[-300:] or "tesseract failed")
    return p.stdout.decode(errors="replace").strip()


def _ask_model(spec: str, prompt: str) -> Reader:
    def read(data: bytes, mime: str) -> str:
        from langchain_core.messages import HumanMessage

        from pos import config

        model = config.build_model(spec, max_tokens=2048)
        msg = HumanMessage(content=[
            {"type": "text", "text": prompt},
            {"type": "image", "base64": base64.b64encode(data).decode(), "mime_type": mime or "image/png"},
        ])
        reply = model.invoke([msg])
        return (reply.text if hasattr(reply, "text") else str(reply.content)).strip()

    return read


def reader_from(settings: dict[str, Any]) -> tuple[str, Reader] | None:
    """The image reader the settings ask for, and a label for it; None when off or not set up."""
    mode = settings.get("image_reader") or "off"
    if mode == "ocr":
        spec = (settings.get("ocr_model") or "").strip()
        if spec:
            return f"text read by {spec}", _ask_model(spec, OCR_PROMPT)
        return "text read by OCR (Tesseract)", _tesseract
    if mode == "vision":
        spec = (settings.get("vision_model") or "").strip()
        if spec:
            return f"description by {spec}", _ask_model(spec, VISION_PROMPT)
    return None


def read_image(reader: tuple[str, Reader], data: bytes, mime: str, name: str) -> str:
    """The text a non-vision model gets for one image; says so when reading fails."""
    label, fn = reader
    key = hashlib.sha256(label.encode() + data).hexdigest()
    with _CACHE_LOCK:
        text = _CACHE.get(key)
        if text is not None:
            _CACHE.move_to_end(key)
    if text is None:
        try:
            raw = fn(data, mime)
        except Exception as e:  # noqa: BLE001 -- the model gets told, the turn goes on
            log.warning("image reader failed for %s: %s", name, e)
            return f"[{name}: an image. Reading it failed ({e}), so its content isn't available.]"
        text = raw[:MAX_CHARS] + (" …[cut]" if len(raw) > MAX_CHARS else "")
        with _CACHE_LOCK:
            _CACHE[key] = text
            _CACHE.move_to_end(key)
            while len(_CACHE) > _MAX_CACHE:
                _CACHE.popitem(last=False)
    if not text:
        return f"[{name}: an image; {label} found nothing.]"
    return f"[{name}: an image the current model can't view; {label}:]\n{text}"
