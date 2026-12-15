"""Thresholds and audio constants for hands-free voice mode."""

from __future__ import annotations

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 320 samples (640 bytes PCM16)
VAD_WINDOW_SAMPLES = 512  # 32 ms @ 16 kHz (Silero VAD)

SPEECH_START_MS = 250
PIECE_SILENCE_MS = 300
PAD_MS = 200
PIECE_CAP_S = 20
TURN_INPUT_S = 8
TURN_WAIT_S: dict[str, float] = {
    "fast": 1.2,
    "normal": 2.5,
    "patient": 4.0,
}

VAD_START_THRESHOLD = 0.5
VAD_END_THRESHOLD = 0.35
TURN_THRESHOLD = 0.5

BARGE_MIN_MS = 400
BARGE_MIN_WORDS = 2
COMMAND_MAX_WORDS = 3

IDLE_END_S = 300
WORKING_FILLER_S = 6
SPOKEN_MAX_CHARS = 400
