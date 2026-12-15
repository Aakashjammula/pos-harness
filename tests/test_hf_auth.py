"""Hugging Face login: token discovery, checking, storage, and gated downloads."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from pos import hf_auth, voice
from pos.app import app
from pos.voice import download as voice_download


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hf_auth, "TOKEN_PATH", tmp_path / "pos" / "hf-token")
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path / "models")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf-home"))
    monkeypatch.delenv("HF_TOKEN_PATH", raising=False)
    monkeypatch.delenv("POS_VOICE_MIRRORS", raising=False)


def _whoami_transport(valid: str = "hf_good", name: str = "alice") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "huggingface.co"
        if request.headers.get("Authorization") == f"Bearer {valid}":
            return httpx.Response(200, json={"name": name, "fullname": "Alice"})
        return httpx.Response(401, json={"error": "Invalid credentials"})

    return httpx.MockTransport(handler)


def test_token_sources_in_order(tmp_path, monkeypatch):
    assert hf_auth.find_token() == (None, None)

    cli = tmp_path / "hf-home" / "token"
    cli.parent.mkdir(parents=True)
    cli.write_text("hf_cli\n")
    assert hf_auth.find_token() == ("hf_cli", "hf-cli")

    monkeypatch.setenv("HF_TOKEN", "hf_env")
    assert hf_auth.find_token() == ("hf_env", "env")

    hf_auth.TOKEN_PATH.parent.mkdir(parents=True)
    hf_auth.TOKEN_PATH.write_text("hf_pos\n")
    assert hf_auth.find_token() == ("hf_pos", "pos")


def test_save_token_checks_it_and_keeps_it_private():
    with pytest.raises(hf_auth.HfAuthError, match="did not accept"):
        hf_auth.save_token("hf_bad", transport=_whoami_transport())
    assert not hf_auth.TOKEN_PATH.exists()

    who = hf_auth.save_token("  hf_good ", transport=_whoami_transport())
    assert who["name"] == "alice"
    assert hf_auth.TOKEN_PATH.read_text().strip() == "hf_good"
    assert (hf_auth.TOKEN_PATH.stat().st_mode & 0o777) == 0o600

    assert hf_auth.forget_token() is True
    assert hf_auth.forget_token() is False


def test_token_is_only_offered_to_huggingface(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_env")
    assert hf_auth.auth_header_for("https://huggingface.co/o/r/resolve/x/f") == {"Authorization": "Bearer hf_env"}
    assert hf_auth.auth_header_for("https://evil.example/o/r") == {}
    assert hf_auth.auth_header_for("https://cdn-lfs.huggingface.co/x") == {}


def _gated_model(data: bytes) -> dict:
    return {
        "id": "gated-tts", "repo": "org/gated", "revision": "abc", "file": "m.gguf", "gated": True,
        "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
    }


def test_gated_download_sends_the_token(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_env")
    data = b"x" * 1000
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, content=data, headers={"Content-Length": str(len(data))})

    events = list(voice_download.download_model(_gated_model(data), transport=httpx.MockTransport(handler)))
    assert events[-1]["status"] == "done"
    assert seen == ["Bearer hf_env"]

    # An open model never gets the token.
    seen.clear()
    open_model = {**_gated_model(data), "id": "open", "gated": False}
    list(voice_download.download_model(open_model, transport=httpx.MockTransport(handler)))
    assert seen == [None]


def test_refused_gated_download_explains_what_to_do(monkeypatch):
    data = b"x" * 10
    deny = httpx.MockTransport(lambda r: httpx.Response(401))
    with pytest.raises(voice_download.DownloadError, match="needs a Hugging Face login"):
        list(voice_download.download_model(_gated_model(data), transport=deny))

    monkeypatch.setenv("HF_TOKEN", "hf_env")
    forbid = httpx.MockTransport(lambda r: httpx.Response(403))
    with pytest.raises(voice_download.DownloadError, match="accept the model's terms"):
        list(voice_download.download_model(_gated_model(data), transport=forbid))


def test_login_routes(monkeypatch):
    real_whoami = hf_auth.whoami
    monkeypatch.setattr(hf_auth, "whoami", lambda token, **kw: real_whoami(token, transport=_whoami_transport()))
    client = TestClient(app)

    assert client.get("/hf/status").json()["logged_in"] is False
    r = client.post("/hf/login", json={"token": "hf_bad"})
    assert r.status_code == 400 and "did not accept" in r.json()["detail"]

    r = client.post("/hf/login", json={"token": "hf_good"})
    assert r.status_code == 200 and r.json()["name"] == "alice"
    st = client.get("/hf/status").json()
    assert st == {"logged_in": True, "source": "pos", "name": "alice", "error": None}

    out = client.post("/hf/logout").json()
    assert out["removed"] is True and out["logged_in"] is False


def test_login_routes_require_auth():
    stranger = TestClient(app)
    stranger.cookies.clear()
    assert stranger.get("/hf/status").status_code == 401
    assert stranger.post("/hf/login", json={"token": "x"}).status_code == 401
    assert stranger.post("/hf/logout").status_code == 401
