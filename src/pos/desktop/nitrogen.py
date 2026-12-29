"""Optional NVIDIA NitroGen local HTTP game-playing client.

Sends masked, cropped 256x256 RGB JPEG frames over plain localhost HTTP
(using stdlib `http.client` with persistent keep-alive connections and zero
extra dependencies) and maps NitroGen's predicted gamepad actions to `pos`
keyboard keys.
"""

from __future__ import annotations

import http.client
import io
import json
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from pos.desktop.atspi import DesktopError

MAX_URL = 200
FRAME_SIZE = (256, 256)
JPEG_QUALITY = 75
HTTP_TIMEOUT = 5.0

# Indices from NitroGen's BUTTON_ACTION_TOKENS used for keyboard mapping.
BTN_DPAD_DOWN = 1
BTN_DPAD_LEFT = 2
BTN_DPAD_RIGHT = 3
BTN_DPAD_UP = 4
BTN_EAST = 5
BTN_SOUTH = 18


class NitroGenError(DesktopError):
    """Protocol, URL, or transport error talking to a NitroGen HTTP server."""


def check_url(url: str) -> str:
    """Validate an http:// or https:// NitroGen URL (host required, no userinfo, <= 200 chars)."""
    if not isinstance(url, str):
        raise NitroGenError("NitroGen URL must be a string.")
    cleaned = url.strip()
    if not cleaned:
        raise NitroGenError("NitroGen URL is empty.")
    if len(cleaned) > MAX_URL:
        raise NitroGenError(f"NitroGen URL must be at most {MAX_URL} characters.")
    parts = urlsplit(cleaned)
    if parts.scheme not in ("http", "https"):
        raise NitroGenError("NitroGen URL must use http:// or https://.")
    if not parts.hostname:
        raise NitroGenError("NitroGen URL needs a hostname.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise NitroGenError("NitroGen URL must not include credentials.")
    if parts.fragment:
        raise NitroGenError("NitroGen URL must not include a fragment.")
    return cleaned


def _rows(val: Any) -> list[Sequence[float]]:
    """Normalize a 1D or 2D sequence of numeric values into a list of rows."""
    if not isinstance(val, (list, tuple)) or not val:
        return []
    first = val[0]
    if isinstance(first, (int, float)) and not isinstance(first, bool):
        return [val]
    return [row for row in val if isinstance(row, (list, tuple))]


def _num(val: Any) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0.0
    return float(val)


def pick_keys(pred: dict[str, Any], threshold: float = 0.45) -> list[str]:
    """Map the first 1-3 steps of NitroGen's prediction dict to deduplicated `pos` key names."""
    if not isinstance(pred, dict):
        return []

    j_left = _rows(pred.get("j_left"))[:3]
    buttons = _rows(pred.get("buttons"))[:3]

    left_mag = 0.0
    right_mag = 0.0
    up_mag = 0.0
    down_mag = 0.0

    for row in j_left:
        if len(row) >= 1:
            x = _num(row[0])
            if -x > left_mag:
                left_mag = -x
            if x > right_mag:
                right_mag = x
        if len(row) >= 2:
            y = _num(row[1])
            if y > up_mag:
                up_mag = y
            if -y > down_mag:
                down_mag = -y

    for row in buttons:
        n = len(row)
        if n > BTN_DPAD_LEFT:
            left_mag = max(left_mag, _num(row[BTN_DPAD_LEFT]))
        if n > BTN_DPAD_RIGHT:
            right_mag = max(right_mag, _num(row[BTN_DPAD_RIGHT]))
        if n > BTN_DPAD_UP:
            up_mag = max(up_mag, _num(row[BTN_DPAD_UP]))
        if n > BTN_SOUTH:
            up_mag = max(up_mag, _num(row[BTN_SOUTH]))
        if n > BTN_DPAD_DOWN:
            down_mag = max(down_mag, _num(row[BTN_DPAD_DOWN]))
        if n > BTN_EAST:
            down_mag = max(down_mag, _num(row[BTN_EAST]))

    keys: list[str] = []
    if left_mag > threshold and right_mag > threshold:
        if left_mag > right_mag:
            keys.append("Left")
        elif right_mag > left_mag:
            keys.append("Right")
    elif left_mag > threshold:
        keys.append("Left")
    elif right_mag > threshold:
        keys.append("Right")

    if up_mag > threshold and down_mag > threshold:
        if up_mag > down_mag:
            keys.append("Up")
        elif down_mag > up_mag:
            keys.append("Down")
    elif up_mag > threshold:
        keys.append("Up")
    elif down_mag > threshold:
        keys.append("Down")

    return keys


class NitroGenClient:
    """Persistent keep-alive HTTP client for a local NVIDIA NitroGen bridge."""

    def __init__(self, url: str, timeout: float = HTTP_TIMEOUT) -> None:
        self.url = check_url(url)
        parts = urlsplit(self.url)
        self._scheme = parts.scheme
        self._host = parts.hostname or ""
        self._port = parts.port or (443 if self._scheme == "https" else 80)
        self._base_path = parts.path.rstrip("/")
        self._timeout = timeout
        self._conn: http.client.HTTPConnection | None = None

    def _connect(self) -> http.client.HTTPConnection:
        if self._conn is None:
            cls = http.client.HTTPSConnection if self._scheme == "https" else http.client.HTTPConnection
            self._conn = cls(self._host, self._port, timeout=self._timeout)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None

    def _post(self, endpoint: str, body: bytes = b"", content_type: str = "application/octet-stream") -> dict[str, Any]:
        path = f"{self._base_path}{endpoint}"
        headers = {
            "Connection": "keep-alive",
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        }
        last_err: Exception | None = None
        for attempt in range(2):
            conn = self._connect()
            try:
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status < 200 or resp.status >= 300:
                    raise NitroGenError(f"NitroGen server returned HTTP {resp.status} for {endpoint}.")
                if not raw:
                    return {"status": "ok"}
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as e:
                    raise NitroGenError(f"Invalid JSON from NitroGen server: {e}") from None
                if not isinstance(data, dict):
                    raise NitroGenError("NitroGen server response must be a JSON object.")
                if data.get("status") not in (None, "ok"):
                    raise NitroGenError(f"NitroGen server error: {data.get('status')}")
                return data
            except NitroGenError:
                raise
            except (http.client.HTTPException, OSError, TimeoutError) as e:
                last_err = e
                self.close()
                if attempt == 0:
                    continue
        raise NitroGenError(f"Could not reach NitroGen server at {self.url}: {last_err}") from None

    def reset(self) -> None:
        """Reset NitroGen's internal episode/frame history."""
        self._post("/reset", body=b"", content_type="application/json")

    def predict(self, image: Any) -> dict[str, Any]:
        """Resize `image` to 256x256 RGB JPEG (quality 75), POST /predict, return `pred` dict."""
        rgb = image if getattr(image, "mode", None) == "RGB" else image.convert("RGB")
        if rgb.size != FRAME_SIZE:
            rgb = rgb.resize(FRAME_SIZE, 3)
        buf = io.BytesIO()
        rgb.save(buf, "JPEG", quality=JPEG_QUALITY)
        data = self._post("/predict", body=buf.getvalue(), content_type="image/jpeg")
        pred = data.get("pred")
        if not isinstance(pred, dict):
            raise NitroGenError("NitroGen /predict response missing 'pred' object.")
        return pred
