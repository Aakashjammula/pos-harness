"""Optional Dexter-1 (dexter-server, protocol 106) real-time pointer client.

Streams masked screen frames over a local WebSocket to a Dexter-1 server,
receives continuous pointer action chunks, classifies them into discrete `pos`
0..1000 grid steps, and dispatches every step back through `Hands._one` so all
window, private-app, bubble, costly-control and user-mouse guards stay active.
"""

from __future__ import annotations

import io
import math
import os
import struct
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pos.desktop.atspi import DesktopError

PROTOCOL_VERSION = 106
DEFAULT_FRAME_SIZE = (512, 512)
JPEG_QUALITY = 50
DRAG_THRESHOLD = 0.02  # normalized distance separating a click from a drag
MAX_UNPACK_DEPTH = 64
DEXTER_KEY_ENV = "POS_DEXTER_KEY"

try:
    import msgpack as _msgpack  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - standard in .venv
    _msgpack = None


class DexterError(DesktopError):
    """Protocol, URL, or transport error talking to a Dexter-1 server."""


# -- Pure-Python msgpack codec (fallback when `msgpack` is not installed) -----


def _pack_into(obj: Any, out: bytearray) -> None:
    if obj is None:
        out.append(0xC0)
    elif isinstance(obj, bool):
        out.append(0xC3 if obj else 0xC2)
    elif isinstance(obj, int):
        if 0 <= obj <= 0x7F:
            out.append(obj)
        elif -32 <= obj < 0:
            out.append(obj & 0xFF)
        elif 0 <= obj <= 0xFF:
            out.extend(struct.pack(">BB", 0xCC, obj))
        elif 0 <= obj <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xCD, obj))
        elif 0 <= obj <= 0xFFFFFFFF:
            out.extend(struct.pack(">BI", 0xCE, obj))
        elif 0 <= obj <= 0xFFFFFFFFFFFFFFFF:
            out.extend(struct.pack(">BQ", 0xCF, obj))
        elif -128 <= obj < 0:
            out.extend(struct.pack(">Bb", 0xD0, obj))
        elif -32768 <= obj < 0:
            out.extend(struct.pack(">Bh", 0xD1, obj))
        elif -2147483648 <= obj < 0:
            out.extend(struct.pack(">Bi", 0xD2, obj))
        elif -9223372036854775808 <= obj < 0:
            out.extend(struct.pack(">Bq", 0xD3, obj))
        else:
            raise ValueError(f"Integer out of msgpack range: {obj}")
    elif isinstance(obj, float):
        out.extend(struct.pack(">Bd", 0xCB, obj))
    elif isinstance(obj, str):
        raw = obj.encode("utf-8")
        n = len(raw)
        if n <= 31:
            out.append(0xA0 | n)
        elif n <= 0xFF:
            out.extend(struct.pack(">BB", 0xD9, n))
        elif n <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xDA, n))
        elif n <= 0xFFFFFFFF:
            out.extend(struct.pack(">BI", 0xDB, n))
        else:
            raise ValueError("String too large for msgpack")
        out.extend(raw)
    elif isinstance(obj, (bytes, bytearray, memoryview)):
        raw = bytes(obj)
        n = len(raw)
        if n <= 0xFF:
            out.extend(struct.pack(">BB", 0xC4, n))
        elif n <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xC5, n))
        elif n <= 0xFFFFFFFF:
            out.extend(struct.pack(">BI", 0xC6, n))
        else:
            raise ValueError("Binary payload too large for msgpack")
        out.extend(raw)
    elif isinstance(obj, (list, tuple)):
        n = len(obj)
        if n <= 15:
            out.append(0x90 | n)
        elif n <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xDC, n))
        elif n <= 0xFFFFFFFF:
            out.extend(struct.pack(">BI", 0xDD, n))
        else:
            raise ValueError("Array too large for msgpack")
        for item in obj:
            _pack_into(item, out)
    elif isinstance(obj, dict):
        n = len(obj)
        if n <= 15:
            out.append(0x80 | n)
        elif n <= 0xFFFF:
            out.extend(struct.pack(">BH", 0xDE, n))
        elif n <= 0xFFFFFFFF:
            out.extend(struct.pack(">BI", 0xDF, n))
        else:
            raise ValueError("Map too large for msgpack")
        for k, v in obj.items():
            _pack_into(k, out)
            _pack_into(v, out)
    else:
        raise TypeError(f"Unsupported msgpack type: {type(obj).__name__}")


def _py_packb(obj: Any) -> bytes:
    buf = bytearray()
    _pack_into(obj, buf)
    return bytes(buf)


def _need(buf: memoryview, pos: int, count: int) -> int:
    end = pos + count
    if end > len(buf):
        raise ValueError("Truncated msgpack payload")
    return end


def _unpack_at(buf: memoryview, pos: int, depth: int) -> tuple[Any, int]:
    if depth > MAX_UNPACK_DEPTH:
        raise ValueError("Msgpack nesting too deep")
    if pos >= len(buf):
        raise ValueError("Unexpected end of msgpack payload")
    b = buf[pos]
    pos += 1
    if b <= 0x7F:
        return b, pos
    if b >= 0xE0:
        return b - 256, pos
    if 0xA0 <= b <= 0xBF:
        n = b & 0x1F
        end = _need(buf, pos, n)
        return bytes(buf[pos:end]).decode("utf-8"), end
    if 0x90 <= b <= 0x9F:
        n = b & 0x0F
        items = []
        for _ in range(n):
            v, pos = _unpack_at(buf, pos, depth + 1)
            items.append(v)
        return items, pos
    if 0x80 <= b <= 0x8F:
        n = b & 0x0F
        mapping: dict[Any, Any] = {}
        for _ in range(n):
            k, pos = _unpack_at(buf, pos, depth + 1)
            v, pos = _unpack_at(buf, pos, depth + 1)
            mapping[k] = v
        return mapping, pos
    if b == 0xC0:
        return None, pos
    if b == 0xC2:
        return False, pos
    if b == 0xC3:
        return True, pos
    if b in (0xC4, 0xC5, 0xC6):
        fmt, size = {0xC4: (">B", 1), 0xC5: (">H", 2), 0xC6: (">I", 4)}[b]
        end = _need(buf, pos, size)
        (n,) = struct.unpack(fmt, buf[pos:end])
        pos = end
        end = _need(buf, pos, n)
        return bytes(buf[pos:end]), end
    if b == 0xCA:
        end = _need(buf, pos, 4)
        return struct.unpack(">f", buf[pos:end])[0], end
    if b == 0xCB:
        end = _need(buf, pos, 8)
        return struct.unpack(">d", buf[pos:end])[0], end
    if b in (0xCC, 0xCD, 0xCE, 0xCF, 0xD0, 0xD1, 0xD2, 0xD3):
        fmt, size = {
            0xCC: (">B", 1), 0xCD: (">H", 2), 0xCE: (">I", 4), 0xCF: (">Q", 8),
            0xD0: (">b", 1), 0xD1: (">h", 2), 0xD2: (">i", 4), 0xD3: (">q", 8),
        }[b]
        end = _need(buf, pos, size)
        return struct.unpack(fmt, buf[pos:end])[0], end
    if b in (0xD9, 0xDA, 0xDB):
        fmt, size = {0xD9: (">B", 1), 0xDA: (">H", 2), 0xDB: (">I", 4)}[b]
        end = _need(buf, pos, size)
        (n,) = struct.unpack(fmt, buf[pos:end])
        pos = end
        end = _need(buf, pos, n)
        return bytes(buf[pos:end]).decode("utf-8"), end
    if b in (0xDC, 0xDD):
        fmt, size = (">H", 2) if b == 0xDC else (">I", 4)
        end = _need(buf, pos, size)
        (n,) = struct.unpack(fmt, buf[pos:end])
        pos = end
        items = []
        for _ in range(n):
            v, pos = _unpack_at(buf, pos, depth + 1)
            items.append(v)
        return items, pos
    if b in (0xDE, 0xDF):
        fmt, size = (">H", 2) if b == 0xDE else (">I", 4)
        end = _need(buf, pos, size)
        (n,) = struct.unpack(fmt, buf[pos:end])
        pos = end
        mapping = {}
        for _ in range(n):
            k, pos = _unpack_at(buf, pos, depth + 1)
            v, pos = _unpack_at(buf, pos, depth + 1)
            mapping[k] = v
        return mapping, pos
    raise ValueError(f"Unsupported msgpack format byte: 0x{b:02x}")


def _py_unpackb(data: bytes | bytearray | memoryview) -> Any:
    view = memoryview(data)
    if not view:
        raise ValueError("Empty msgpack payload")
    val, pos = _unpack_at(view, 0, 0)
    if pos != len(view):
        raise ValueError("Trailing bytes after msgpack payload")
    return val


def packb(obj: Any) -> bytes:
    if _msgpack is not None:
        return _msgpack.packb(obj, use_bin_type=True)
    return _py_packb(obj)


def unpackb(data: bytes) -> Any:
    if _msgpack is not None:
        return _msgpack.unpackb(data, raw=False)
    return _py_unpackb(data)


# -- URL validation -----------------------------------------------------------


def check_url(url: str) -> str:
    """Validate a Dexter-1 WebSocket URL (ws:// or wss://, host, strict /ws, no userinfo)."""
    cleaned = url.strip()
    if not cleaned:
        raise DexterError("Dexter URL is empty.")
    parts = urlsplit(cleaned)
    if parts.scheme not in ("ws", "wss"):
        raise DexterError("Dexter URL must use ws:// or wss://.")
    if not parts.hostname:
        raise DexterError("Dexter URL needs a hostname.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise DexterError("Dexter URL must not include credentials.")
    if parts.path != "/ws":
        raise DexterError("Dexter URL path must be /ws.")
    if parts.fragment:
        raise DexterError("Dexter URL must not include a fragment.")
    return cleaned


# -- Protocol 106 data types & wire codec -------------------------------------


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


@dataclass(frozen=True)
class ServerConfig:
    protocol_version: int
    control_hz: float
    frame_size: tuple[int, int] = DEFAULT_FRAME_SIZE
    button_threshold: float = 0.5
    scroll_threshold: float = 0.5
    scroll_gain: float = 1.0
    model_id: str = ""


@dataclass(frozen=True)
class Actions:
    session_id: str
    frame_id: int
    rows: tuple[tuple[float, float, float, float, float], ...]
    step_status: str | None = None


@dataclass(frozen=True)
class DexterResult:
    status: str
    steps: int
    presses: int
    scrolls: int
    frames: int
    elapsed: float


def pack_config(package_version: str = "pos") -> bytes:
    return packb({
        "type": "config",
        "protocol_version": PROTOCOL_VERSION,
        "package_version": package_version,
    })


def pack_view(display: Rect, wanted: Rect) -> bytes:
    return packb({
        "type": "view",
        "display": display.to_dict(),
        "wanted": wanted.to_dict(),
    })


def pack_warmup(jpeg: bytes) -> bytes:
    return packb({"type": "warmup", "jpeg": jpeg})


def pack_session(kind: str, sid: str) -> bytes:
    if kind not in ("session_begin", "session_end"):
        raise DexterError(f"Invalid session message kind: {kind!r}")
    return packb({"type": kind, "session_id": sid})


def pack_instruction(sid: str, text: str, frame_id: int) -> bytes:
    return packb({
        "type": "instruction",
        "session_id": sid,
        "instruction": text,
        "frame_id": int(frame_id),
    })


def pack_obs(sid: str, jpeg: bytes, state: Sequence[float], frame_id: int, t: float, request: bool) -> bytes:
    return packb({
        "type": "obs",
        "session_id": sid,
        "jpeg": jpeg,
        "state": [float(v) for v in state],
        "frame_id": int(frame_id),
        "t": float(t),
        "request": bool(request),
    })


def _num(val: Any, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise DexterError(f"Dexter field {name!r} must be a finite number.")
    return float(val)


def _int(val: Any, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise DexterError(f"Dexter field {name!r} must be an integer.")
    return val


def _str(val: Any, name: str) -> str:
    if not isinstance(val, str):
        raise DexterError(f"Dexter field {name!r} must be a string.")
    return val


def _rect(val: Any, name: str) -> Rect:
    if not isinstance(val, dict):
        raise DexterError(f"Dexter field {name!r} must be a rect dict.")
    x = _int(val.get("x"), f"{name}.x")
    y = _int(val.get("y"), f"{name}.y")
    w = _int(val.get("w"), f"{name}.w")
    h = _int(val.get("h"), f"{name}.h")
    if w <= 0 or h <= 0:
        raise DexterError(f"Dexter rect {name!r} must have positive width and height.")
    return Rect(x, y, w, h)


def decode(data: bytes) -> tuple[str, Any]:
    """Decode and strictly validate a Dexter-1 protocol 106 server message."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DexterError("Dexter message must be binary msgpack.")
    try:
        msg = unpackb(bytes(data))
    except (ValueError, TypeError, UnicodeDecodeError) as e:
        raise DexterError(f"Malformed Dexter msgpack payload: {e}") from None
    if not isinstance(msg, dict):
        raise DexterError("Dexter message must be a map.")
    kind = msg.get("type")
    if not isinstance(kind, str):
        raise DexterError("Dexter message missing string 'type'.")

    if kind == "server_config":
        proto = _int(msg.get("protocol_version"), "protocol_version")
        if proto != PROTOCOL_VERSION:
            raise DexterError(f"Unsupported Dexter protocol version {proto} (expected {PROTOCOL_VERSION}).")
        hz = _num(msg.get("control_hz"), "control_hz")
        if hz <= 0:
            raise DexterError("Dexter control_hz must be positive.")
        if "frame_size" in msg:
            fs = msg["frame_size"]
            if not isinstance(fs, (list, tuple)) or len(fs) != 2:
                raise DexterError("Dexter frame_size must be a [w, h] pair.")
            fw, fh = _int(fs[0], "frame_size[0]"), _int(fs[1], "frame_size[1]")
        elif "frame_width" in msg and "frame_height" in msg:
            fw, fh = _int(msg["frame_width"], "frame_width"), _int(msg["frame_height"], "frame_height")
        else:
            fw, fh = DEFAULT_FRAME_SIZE
        if fw <= 0 or fh <= 0:
            raise DexterError("Dexter frame_size dimensions must be positive.")
        btn = _num(msg.get("button_threshold", 0.5), "button_threshold")
        scr = _num(msg.get("scroll_threshold", 0.5), "scroll_threshold")
        gain = _num(msg.get("scroll_gain", 1.0), "scroll_gain")
        model_id = _str(msg.get("model_id", ""), "model_id")
        return kind, ServerConfig(proto, hz, (fw, fh), btn, scr, gain, model_id)

    if kind == "view_set":
        return kind, _rect(msg.get("capture"), "capture")

    if kind == "view_refused":
        return kind, _str(msg.get("reason", "view refused"), "reason")

    if kind == "warmup_done":
        return kind, None

    if kind in ("session_ready", "session_ended"):
        return kind, _str(msg.get("session_id"), "session_id")

    if kind == "obs_ack":
        sid = _str(msg.get("session_id"), "session_id")
        fid = _int(msg.get("frame_id"), "frame_id")
        return kind, (sid, fid)

    if kind == "actions":
        sid = _str(msg.get("session_id"), "session_id")
        fid = _int(msg.get("frame_id", 0), "frame_id")
        raw_rows = msg.get("rows")
        if not isinstance(raw_rows, list):
            raise DexterError("Dexter actions 'rows' must be a list.")
        rows: list[tuple[float, float, float, float, float]] = []
        for idx, row in enumerate(raw_rows):
            if not isinstance(row, (list, tuple)) or len(row) != 5:
                raise DexterError(f"Dexter actions row {idx} must have 5 numbers.")
            rows.append((
                _num(row[0], f"rows[{idx}][0]"),
                _num(row[1], f"rows[{idx}][1]"),
                _num(row[2], f"rows[{idx}][2]"),
                _num(row[3], f"rows[{idx}][3]"),
                _num(row[4], f"rows[{idx}][4]"),
            ))
        status = msg.get("step_status")
        if status is not None and not isinstance(status, str):
            raise DexterError("Dexter actions 'step_status' must be a string or null.")
        return kind, Actions(sid, fid, tuple(rows), status)

    if kind == "keepalive":
        return kind, None

    raise DexterError(f"Unknown Dexter message type: {kind!r}")


# -- Gesture classifier & coordinate lane -------------------------------------


def classify(
    rows: Sequence[Sequence[float]],
    held: tuple[float, float] | None = None,
    button_threshold: float = 0.5,
    scroll_threshold: float = 0.5,
    scroll_gain: float = 1.0,
) -> tuple[list[tuple[Any, ...]], tuple[float, float] | None]:
    """Classify Dexter (x, y, left, right, scroll) rows into discrete pointer gestures.

    Returns (gestures, new_held) where `new_held` is the normalized (x, y) where
    the left button was pressed if it remains held at the end of `rows`.
    """
    gestures: list[tuple[Any, ...]] = []
    left_start = held
    right_down = False
    scroll_sum = 0.0
    scroll_at: tuple[float, float] | None = None

    def flush_scroll() -> None:
        nonlocal scroll_sum, scroll_at
        if scroll_at is not None and abs(scroll_sum) >= scroll_threshold:
            direction = "up" if scroll_sum > 0 else "down"
            notches = min(30, max(1, round(abs(scroll_sum) * scroll_gain)))
            gestures.append(("scroll", direction, notches, scroll_at[0], scroll_at[1]))
        scroll_sum = 0.0
        scroll_at = None

    for row in rows:
        x, y, left, right, scroll = (float(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]))
        is_left = left >= button_threshold
        is_right = right >= button_threshold

        if abs(scroll) >= scroll_threshold:
            if scroll_sum and (scroll > 0) != (scroll_sum > 0):
                flush_scroll()
            scroll_sum += scroll
            scroll_at = (x, y)
        elif scroll_at is not None:
            flush_scroll()

        if is_left and left_start is None:
            flush_scroll()
            left_start = (x, y)
        elif not is_left and left_start is not None:
            flush_scroll()
            sx, sy = left_start
            left_start = None
            if math.hypot(x - sx, y - sy) >= DRAG_THRESHOLD:
                gestures.append(("drag", sx, sy, x, y))
            elif (
                gestures
                and gestures[-1][0] == "click"
                and math.hypot(x - gestures[-1][1], y - gestures[-1][2]) < DRAG_THRESHOLD
            ):
                gestures[-1] = ("double", x, y)
            else:
                gestures.append(("click", x, y))

        if is_right and not right_down:
            flush_scroll()
            gestures.append(("right", x, y))
        right_down = is_right

    flush_scroll()

    if not gestures and rows and left_start is None:
        last = rows[-1]
        gestures.append(("move", float(last[0]), float(last[1])))

    return gestures, left_start


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def _draw_cursor(image: Any, cursor_norm: tuple[float, float]) -> Any:
    """Draw a small high-contrast pointer arrow at `cursor_norm` on a copy of `image`."""
    from PIL import ImageDraw

    out = image.copy()
    w, h = out.size
    cx = min(w - 1, max(0, round(_clamp01(cursor_norm[0]) * (w - 1))))
    cy = min(h - 1, max(0, round(_clamp01(cursor_norm[1]) * (h - 1))))
    s = max(6, min(14, min(w, h) // 40))
    pts = [(cx, cy), (cx, cy + s), (cx + round(s * 0.35), cy + round(s * 0.72)), (cx + round(s * 0.72), cy + round(s * 0.72))]
    draw = ImageDraw.Draw(out)
    draw.polygon(pts, fill=(255, 255, 255), outline=(0, 0, 0))
    return out


class Lane:
    """Maps Dexter capture coordinates and frames to/from `pos` 0..1000 grid space."""

    def __init__(self, capture: Rect, frame_size: tuple[int, int], display: Rect | None = None) -> None:
        self.capture = capture
        self.frame_size = frame_size
        self.display = display or Rect(0, 0, 1000, 1000)

    def to_grid(self, x: float, y: float) -> tuple[int, int]:
        """Convert normalized [0, 1] Dexter coordinates in `capture` to `pos` 0..1000 ints."""
        cx = self.capture.x + _clamp01(x) * self.capture.w
        cy = self.capture.y + _clamp01(y) * self.capture.h
        gx = round((cx - self.display.x) / self.display.w * 1000)
        gy = round((cy - self.display.y) / self.display.h * 1000)
        return min(1000, max(0, gx)), min(1000, max(0, gy))

    def to_step(self, gesture: tuple[Any, ...]) -> str:
        """Convert a classified gesture tuple into a `pos` step string."""
        kind = gesture[0]
        if kind in ("move", "click", "double", "right"):
            gx, gy = self.to_grid(gesture[1], gesture[2])
            return f"{kind} {gx} {gy}"
        if kind == "drag":
            x1, y1 = self.to_grid(gesture[1], gesture[2])
            x2, y2 = self.to_grid(gesture[3], gesture[4])
            return f"drag {x1} {y1} {x2} {y2}"
        if kind == "scroll":
            direction, notches, x, y = gesture[1], int(gesture[2]), gesture[3], gesture[4]
            gx, gy = self.to_grid(x, y)
            return f"scroll {direction} {notches} {gx} {gy}"
        raise DexterError(f"Unsupported gesture kind: {kind!r}")

    def prepare_frame(self, image: Any, cursor_norm: tuple[float, float] = (0.5, 0.5)) -> bytes:
        """Crop `image` to `capture`, resize to `frame_size`, draw virtual cursor, encode JPEG."""
        w, h = image.size
        left = round((self.capture.x - self.display.x) / self.display.w * w)
        top = round((self.capture.y - self.display.y) / self.display.h * h)
        right = round((self.capture.x + self.capture.w - self.display.x) / self.display.w * w)
        bottom = round((self.capture.y + self.capture.h - self.display.y) / self.display.h * h)
        left, top = max(0, min(w - 1, left)), max(0, min(h - 1, top))
        right, bottom = max(left + 1, min(w, right)), max(top + 1, min(h, bottom))
        cropped = image.crop((left, top, right, bottom))
        if cropped.size != self.frame_size:
            cropped = cropped.resize(self.frame_size, 3)
        drawn = _draw_cursor(cropped, cursor_norm)
        buf = io.BytesIO()
        drawn.save(buf, "JPEG", quality=JPEG_QUALITY)
        return buf.getvalue()


# -- Streaming WebSocket client -----------------------------------------------


class DexterClient:
    """Synchronous WebSocket client for Dexter-1 (protocol 106)."""

    def __init__(
        self,
        url: str,
        *,
        connect: Callable[..., Any] | None = None,
        api_key: str | None = None,
        package_version: str = "pos",
    ) -> None:
        self.url = check_url(url)
        self._connect = connect
        self._api_key = os.environ.get(DEXTER_KEY_ENV, "").strip() if api_key is None else api_key.strip()
        self._package_version = package_version

    def _open(self) -> Any:
        connect = self._connect
        if connect is None:
            from websockets.sync.client import connect as ws_connect

            connect = ws_connect
        kwargs: dict[str, Any] = {"open_timeout": 5.0}
        if self._api_key:
            kwargs["additional_headers"] = {"Authorization": f"Bearer {self._api_key}"}
        try:
            return connect(self.url, **kwargs)
        except Exception as e:  # noqa: BLE001
            raise DexterError(f"Could not connect to Dexter server at {self.url}: {e}") from None

    def _expect(self, ws: Any, expected: str, timeout: float = 5.0) -> Any:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DexterError(f"Timed out waiting for Dexter {expected!r}.")
            raw = ws.recv(timeout=remaining)
            kind, payload = decode(raw)
            if kind == "keepalive":
                continue
            if kind == "view_refused" and expected == "view_set":
                raise DexterError(f"Dexter refused view: {payload}")
            if kind != expected:
                raise DexterError(f"Unexpected Dexter message {kind!r} (expected {expected!r}).")
            return payload

    def run(
        self,
        instruction: str,
        get_frame: Callable[[], tuple[int, Any]],
        dispatch: Callable[[str], None],
        check: Callable[[], None],
        max_seconds: float = 20.0,
        max_presses: int = 3,
        max_scrolls: int = 10,
    ) -> DexterResult:
        started = time.monotonic()
        check()
        ws = self._open()
        sid = uuid.uuid4().hex[:16]
        session_started = False
        try:
            ws.send(pack_config(self._package_version))
            cfg: ServerConfig = self._expect(ws, "server_config")

            check()
            frame_id, img = get_frame()
            display = Rect(0, 0, 1000, 1000)
            ws.send(pack_view(display, display))
            capture: Rect = self._expect(ws, "view_set")
            lane = Lane(capture, cfg.frame_size, display=display)

            cursor = (0.5, 0.5)
            ws.send(pack_warmup(lane.prepare_frame(img, cursor)))
            self._expect(ws, "warmup_done", timeout=15.0)

            ws.send(pack_session("session_begin", sid))
            self._expect(ws, "session_ready")
            session_started = True

            ws.send(pack_instruction(sid, instruction, frame_id))

            period = 1.0 / max(1.0, min(cfg.control_hz, 30.0))
            deadline = started + max_seconds
            held: tuple[float, float] | None = None
            steps_done = presses = scrolls = frames_sent = 0
            status = "timeout"

            while (now := time.monotonic()) < deadline:
                check()
                frame_id, img = get_frame()
                jpeg = lane.prepare_frame(img, cursor)
                state = (cursor[0], cursor[1], 1.0 if held is not None else 0.0, 0.0, 0.0)
                ws.send(pack_obs(sid, jpeg, state, frame_id, now - started, True))
                frames_sent += 1

                tick_end = min(deadline, time.monotonic() + period)
                finished = False
                while (rem := tick_end - time.monotonic()) > 0:
                    check()
                    try:
                        raw = ws.recv(timeout=min(rem, 0.05))
                    except TimeoutError:
                        continue
                    kind, payload = decode(raw)
                    if kind in ("keepalive", "obs_ack"):
                        continue
                    if kind == "session_ended":
                        status = "ended"
                        finished = True
                        break
                    if kind != "actions":
                        continue

                    act: Actions = payload
                    gestures, held = classify(
                        act.rows,
                        held,
                        cfg.button_threshold,
                        cfg.scroll_threshold,
                        cfg.scroll_gain,
                    )
                    if act.rows:
                        cursor = (_clamp01(act.rows[-1][0]), _clamp01(act.rows[-1][1]))

                    for gesture in gestures:
                        check()
                        gkind = gesture[0]
                        if gkind in ("click", "double", "right", "drag") and presses >= max_presses:
                            status = "limit"
                            finished = True
                            break
                        if gkind == "scroll" and scrolls >= max_scrolls:
                            status = "limit"
                            finished = True
                            break
                        dispatch(lane.to_step(gesture))
                        steps_done += 1
                        if gkind in ("click", "double", "right", "drag"):
                            presses += 1
                        elif gkind == "scroll":
                            scrolls += 1

                    if act.step_status in ("complete", "impossible"):
                        status = act.step_status
                        finished = True
                    elif not finished and (presses >= max_presses or scrolls >= max_scrolls):
                        status = "limit"
                        finished = True
                    if finished:
                        break
                if finished:
                    break

            return DexterResult(
                status=status,
                steps=steps_done,
                presses=presses,
                scrolls=scrolls,
                frames=frames_sent,
                elapsed=time.monotonic() - started,
            )
        finally:
            if session_started:
                try:
                    ws.send(pack_session("session_end", sid))
                except Exception:  # noqa: BLE001
                    pass
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
