"""Tests for folderless Chat mode (scratch dir + ChatBody)."""

from __future__ import annotations

from pathlib import Path

from pos import app as app_mod
from pos import folders


def test_chat_scratch_dir_creates_isolated_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    d = folders.chat_scratch_dir("abc-123")
    p = Path(d)
    assert p.is_dir()
    assert p == (tmp_path / "chats" / "abc-123").resolve()


def test_chat_scratch_dir_sanitizes_thread_id(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    d = folders.chat_scratch_dir("../../etc/passwd")
    p = Path(d)
    assert p.is_dir()
    assert p.parent == (tmp_path / "chats").resolve()


def test_chat_body_accepts_chat_mode():
    body = app_mod.ChatBody(message="hello", folder=None, chat_mode=True)
    assert body.chat_mode is True
    assert body.folder is None
