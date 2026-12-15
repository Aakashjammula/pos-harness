"""Optional storage of user voice recordings for future fine-tuning.

Saved under ~/.config/pos/voice-recordings/ as <timestamp>.wav + <timestamp>.json.
That folder is in `pos.guards.SECRET_DIR_PATHS`, so agent
file tools and the shell sandbox cannot read it.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RECORDINGS_DIR = Path.home() / ".config" / "pos" / "voice-recordings"


def _write_private(path: Path, data: bytes) -> None:
    """Writes `path` readable only by this user (0600), whatever the umask."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def save_recording(wav_bytes: bytes, meta: dict[str, Any]) -> Path:
    """Writes a WAV clip and its JSON metadata sidecar; returns the WAV path."""
    # Private to this user: clips and transcripts are what was said.
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(RECORDINGS_DIR, 0o700)  # an existing folder from before
    except OSError:
        pass
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S") + f"_{uuid.uuid4().hex[:6]}"
    wav_path = RECORDINGS_DIR / f"{stamp}.wav"
    json_path = RECORDINGS_DIR / f"{stamp}.json"
    _write_private(wav_path, wav_bytes)
    payload = {
        "created_at": now.isoformat(),
        **meta,
    }
    _write_private(json_path, (json.dumps(payload, indent=2) + "\n").encode("utf-8"))
    return wav_path


def stats() -> dict[str, Any]:
    """Returns folder path, clip count (.wav files), and total size in bytes."""
    folder = str(RECORDINGS_DIR)
    if not RECORDINGS_DIR.is_dir():
        return {"folder": folder, "count": 0, "size_bytes": 0}
    count = 0
    total = 0
    try:
        for p in RECORDINGS_DIR.iterdir():
            if not p.is_file():
                continue
            try:
                total += p.stat().st_size
            except OSError:
                pass
            if p.suffix.lower() == ".wav":
                count += 1
    except OSError:
        pass
    return {"folder": folder, "count": count, "size_bytes": total}


def delete_all() -> int:
    """Deletes all saved recordings and metadata sidecars; returns wav count deleted."""
    if not RECORDINGS_DIR.is_dir():
        return 0
    deleted_wavs = 0
    for p in list(RECORDINGS_DIR.iterdir()):
        if not p.is_file():
            continue
        if p.suffix.lower() not in (".wav", ".json"):
            continue
        try:
            is_wav = p.suffix.lower() == ".wav"
            p.unlink()
            if is_wav:
                deleted_wavs += 1
        except OSError:
            pass
    return deleted_wavs
