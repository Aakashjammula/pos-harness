"""Hands-free voice mode listening pipeline (VAD, turn detection, live STT)."""

from __future__ import annotations

from pathlib import Path

MODELS_DIR = Path.home() / ".config" / "pos" / "models" / "voice"
