"""Spoken command and backchannel recognition for voice mode."""

from __future__ import annotations

import re

from pos.voice.live import config

_PUNCT_RE = re.compile(r"[^\w\s'-]+")
_SPACE_RE = re.compile(r"\s+")

_EXACT_COMMANDS: dict[str, str] = {
    "stop listening": "stop_listening",
    "stop": "stop",
    "cancel": "stop",
    "yes": "yes",
    "yeah": "yes",
    "approve": "yes",
    "go ahead": "yes",
    "no": "no",
    "deny": "no",
    "don't": "no",
    "dont": "no",
}

_BACKCHANNELS: frozenset[str] = frozenset(
    {
        "mm-hm",
        "mm hm",
        "mmhm",
        "mhm",
        "uh-huh",
        "uh huh",
        "uhhuh",
        "yeah",
        "okay",
        "ok",
        "right",
        "sure",
    }
)


def normalize(text: str) -> str:
    """Lowercase, strip punctuation (keeping intra-word apostrophes/hyphens), collapse spaces."""
    cleaned = _PUNCT_RE.sub(" ", text.lower())
    # Drop stray leading/trailing hyphens or apostrophes on tokens.
    tokens = [tok.strip("-'") for tok in _SPACE_RE.split(cleaned.strip()) if tok.strip("-'")]
    return " ".join(tokens)


def words(text: str) -> list[str]:
    norm = normalize(text)
    return norm.split() if norm else []


def match(text: str) -> str | None:
    """Match a short spoken command (whole utterance, <= COMMAND_MAX_WORDS words)."""
    norm = normalize(text)
    if not norm:
        return None
    toks = norm.split()
    if len(toks) > config.COMMAND_MAX_WORDS:
        return None
    if norm in _EXACT_COMMANDS:
        return _EXACT_COMMANDS[norm]
    return None


def is_backchannel(text: str) -> bool:
    """True when the whole utterance is a short listener acknowledgement."""
    norm = normalize(text)
    if not norm:
        return False
    return norm in _BACKCHANNELS
