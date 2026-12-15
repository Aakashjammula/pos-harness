"""Turns a chat message (markdown) into text worth reading aloud, in pieces.

Code, tables, images and raw URLs are not read; links read as their text;
markdown marks are dropped. Text is then cut into sentences (long ones at
commas) so speech can start after the first piece and engines that don't
stream get short inputs.
"""

from __future__ import annotations

import re

_FENCE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.S | re.M)
_INLINE_CODE = re.compile(r"`[^`\n]+`")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"\bhttps?://\S+|\bwww\.\S+")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.M)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_QUOTE = re.compile(r"^\s{0,3}>\s?", re.M)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.M)
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.M)
_EMPHASIS = re.compile(r"(\*\*|__|\*|_|~~)(?=\S)(.+?)(?<=\S)\1")
_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")

MAX_PIECE = 220  # characters; longer sentences are cut at commas or spaces


def speakable(markdown: str) -> str:
    """Plain prose from a chat message."""
    text = _FENCE.sub("\n", markdown)  # code isn't read aloud
    text = _IMAGE.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("link", text)
    text = _INLINE_CODE.sub(lambda m: m.group(0).strip("`") if len(m.group(0)) <= 30 else "code", text)
    text = _HTML.sub(" ", text)
    text = _TABLE_ROW.sub(" ", text)
    text = _RULE.sub(" ", text)
    text = _HEADING.sub("", text)
    text = _QUOTE.sub("", text)
    # A list item or heading without its own full stop still ends a phrase.
    lines = []
    for line in text.splitlines():
        stripped = _BULLET.sub("", line).strip()
        if stripped and stripped[-1] not in ".!?:;,…":
            stripped += "."
        lines.append(stripped)
    text = "\n".join(lines)
    for _ in range(2):  # nested **_x_**
        text = _EMPHASIS.sub(r"\2", text)
    return re.sub(r"\s+", " ", text).strip()


def _split_long(sentence: str) -> list[str]:
    if len(sentence) <= MAX_PIECE:
        return [sentence]
    out: list[str] = []
    rest = sentence
    while len(rest) > MAX_PIECE:
        cut = rest.rfind(", ", 0, MAX_PIECE)
        if cut < MAX_PIECE // 3:
            cut = rest.rfind(" ", 0, MAX_PIECE)
        if cut <= 0:
            cut = MAX_PIECE
        out.append(rest[: cut + 1].strip())
        rest = rest[cut + 1 :].strip()
    if rest:
        out.append(rest)
    return out


def pieces(text: str) -> list[str]:
    """Sentences (long ones split) of already speakable text."""
    out: list[str] = []
    for sentence in _SENTENCE_END.split(text.strip()):
        sentence = sentence.strip()
        if sentence:
            out.extend(_split_long(sentence))
    return out


class SentenceBuffer:
    """For live reading: collects streamed text and hands back whole
    sentences as they complete; `flush()` returns the rest at the end."""

    def __init__(self) -> None:
        self._buf = ""

    def push(self, delta: str) -> list[str]:
        self._buf += delta
        parts = pieces(self._buf)
        if len(parts) <= 1:
            return []
        self._buf = parts[-1]
        return parts[:-1]

    def flush(self) -> list[str]:
        rest, self._buf = self._buf.strip(), ""
        return pieces(rest) if rest else []
