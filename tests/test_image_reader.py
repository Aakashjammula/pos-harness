"""Images for models that can't see: off (a note), OCR, or a vision model's description."""

import base64

from langchain_core.messages import ToolMessage

from pos import image_reader
from pos.agent import NoImagesMiddleware

PNG = b"\x89PNG\r\n\x1a\nfake bytes"


class Req:
    tool_call = {"args": {"file_path": "/chart.png"}}


def _tool_result():
    return ToolMessage(content=[{"type": "text", "text": "read ok"},
                                {"type": "image", "base64": base64.b64encode(PNG).decode(), "mime_type": "image/png"}],
                       tool_call_id="t1")


def test_off_is_the_default_and_gives_a_note():
    assert image_reader.reader_from({}) is None
    assert image_reader.reader_from({"image_reader": "off", "vision_model": "x:y"}) is None
    out = NoImagesMiddleware(vision=False)._strip(Req(), _tool_result())
    assert isinstance(out.content, str) and "can't view images" in out.content and "read ok" in out.content


def test_vision_needs_a_model_and_ocr_falls_back_to_tesseract():
    assert image_reader.reader_from({"image_reader": "vision"}) is None
    label, fn = image_reader.reader_from({"image_reader": "ocr"})
    assert "Tesseract" in label and fn is image_reader._tesseract
    label, _ = image_reader.reader_from({"image_reader": "ocr", "ocr_model": "ollama:paddleocr-vl"})
    assert "paddleocr-vl" in label
    label, _ = image_reader.reader_from({"image_reader": "vision", "vision_model": "ollama:qwen-vl"})
    assert label.startswith("description by ollama:qwen-vl")


def test_a_reader_replaces_the_image_with_its_text_once_per_image():
    calls = []

    def fake(data, mime):
        calls.append((data, mime))
        return "Sales by month: March highest (40k)"

    mw = NoImagesMiddleware(vision=False, reader=("description by test", fake))
    out = mw._strip(Req(), _tool_result())
    assert "March highest" in out.content and "read ok" in out.content and "/chart.png" in out.content
    mw._strip(Req(), _tool_result())
    assert calls == [(PNG, "image/png")]  # cached by bytes


def test_a_failing_reader_tells_the_model_and_vision_models_are_untouched():
    def broken(data, mime):
        raise RuntimeError("server down")

    out = NoImagesMiddleware(vision=False, reader=("text read by x", broken))._strip(Req(), _tool_result())
    assert "Reading it failed" in out.content
    res = _tool_result()
    assert NoImagesMiddleware(vision=True, reader=("x", broken))._strip(Req(), res) is res


def test_tesseract_reads_real_text_when_installed():
    import io

    import pytest

    if not image_reader.tesseract_available():
        pytest.skip("tesseract not installed")
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (600, 120), "white")
    try:
        font = ImageFont.load_default(size=40)
    except TypeError:
        font = ImageFont.load_default()
    ImageDraw.Draw(img).text((20, 30), "Invoice total 1397", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    out = image_reader.read_image(image_reader.reader_from({"image_reader": "ocr"}), buf.getvalue(), "image/png", "scan.png")
    assert "1397" in out and "Tesseract" in out


def test_awrap_tool_call_runs_strip_in_worker_thread():
    import asyncio
    import threading

    image_reader._CACHE.clear()
    seen_threads: list[int] = []

    def fake(data, mime):
        seen_threads.append(threading.get_ident())
        return "async text"

    mw = NoImagesMiddleware(vision=False, reader=("description by async test", fake))
    main_tid = threading.get_ident()

    async def handler(request):
        return _tool_result()

    out = asyncio.run(mw.awrap_tool_call(Req(), handler))
    assert "async text" in out.content
    assert seen_threads and seen_threads[0] != main_tid


def test_image_reader_cache_is_bounded_lru():
    image_reader._CACHE.clear()
    calls = 0

    def fake(data, mime):
        nonlocal calls
        calls += 1
        return f"img-{data.decode()}"

    reader = ("lru-test", fake)
    limit = image_reader._MAX_CACHE
    for i in range(limit + 10):
        image_reader.read_image(reader, f"{i}".encode(), "image/png", f"{i}.png")
    assert len(image_reader._CACHE) == limit
    # Most recent entry is still cached; oldest entry was evicted.
    before = calls
    image_reader.read_image(reader, f"{limit + 9}".encode(), "image/png", "latest.png")
    assert calls == before
    image_reader.read_image(reader, b"0", "image/png", "oldest.png")
    assert calls == before + 1
