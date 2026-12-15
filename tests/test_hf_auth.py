"""Hugging Face login: token discovery, checking, storage, and gated downloads."""

from __future__ import annotations

import hashlib
import json
import sys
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
    monkeypatch.setattr(hf_auth, "LOGIN_PATH", tmp_path / "pos" / "hf-login.json")
    monkeypatch.setattr(hf_auth, "EXTERNAL_OFF_PATH", tmp_path / "pos" / "hf-ignore-external")
    monkeypatch.setattr(hf_auth, "_hub_get_token", lambda: None)
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path / "models")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf-home"))
    monkeypatch.delenv("HF_TOKEN_PATH", raising=False)
    monkeypatch.delenv("POS_VOICE_MIRRORS", raising=False)


def _write_login(**fields) -> None:
    hf_auth.LOGIN_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = {"refresh_token": "hf_refresh", "username": "alice", "client_id": "pos-app", **fields}
    hf_auth.LOGIN_PATH.write_text(json.dumps(data))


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
    assert hf_auth.find_token() == ("hf_pos", "pasted")

    _write_login(access_token="hf_oauth", expires_at=10**10)
    assert hf_auth.find_token() == ("hf_oauth", "oauth")


def test_save_token_checks_it_and_keeps_it_private():
    with pytest.raises(hf_auth.HfAuthError, match="did not accept"):
        hf_auth.save_token("hf_bad", transport=_whoami_transport())
    assert not hf_auth.TOKEN_PATH.exists()

    who = hf_auth.save_token("  hf_good ", transport=_whoami_transport())
    assert who["name"] == "alice"
    assert hf_auth.TOKEN_PATH.read_text().strip() == "hf_good"
    if sys.platform != "win32":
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
    assert st["logged_in"] is True and st["source"] == "pasted" and st["name"] == "alice" and st["error"] is None

    out = client.post("/hf/logout").json()
    assert out["stopped"] == "pasted" and out["logged_in"] is False


def test_login_routes_require_auth():
    stranger = TestClient(app)
    stranger.cookies.clear()
    assert stranger.get("/hf/status").status_code == 401
    assert stranger.post("/hf/login", json={"token": "x"}).status_code == 401
    assert stranger.post("/hf/logout").status_code == 401


# ── new: OAuth sign-in, refresh, CLI, off-switch, logout ──────────────────


class FakeHub:
    """A scripted huggingface.co: whoami, /oauth/device and /oauth/token."""

    def __init__(self, token_replies=(), whoami=None):
        self.token_replies = list(token_replies)
        self.whoami = whoami or {"hf_new": {"name": "alice"}}
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "huggingface.co" and request.url.scheme == "https"
        form = dict(httpx.QueryParams(request.content.decode())) if request.method == "POST" else {}
        self.calls.append((request.url.path, form))
        if request.url.path == "/api/whoami-v2":
            token = (request.headers.get("Authorization") or "").removeprefix("Bearer ")
            if token in self.whoami:
                return httpx.Response(200, json=self.whoami[token])
            return httpx.Response(401)
        if request.url.path == "/oauth/device":
            return httpx.Response(200, json={
                "device_code": "dev-secret", "user_code": "ABCD-1234",
                "verification_uri": "https://huggingface.co/oauth/device",
                "verification_uri_complete": "https://huggingface.co/oauth/device?user_code=ABCD-1234",
                "interval": 5, "expires_in": 600,
            })
        if request.url.path == "/oauth/token":
            status, body = self.token_replies.pop(0)
            return httpx.Response(status, json=body)
        return httpx.Response(404)


@pytest.fixture
def hub(monkeypatch):
    def install(fake: FakeHub) -> FakeHub:
        monkeypatch.setattr(hf_auth, "_TRANSPORT", httpx.MockTransport(fake))
        return fake

    return install


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(hf_auth, "_now", lambda: now[0])
    return now


def test_expired_signin_is_refreshed_and_saved(hub, clock):
    fake = hub(FakeHub(token_replies=[(200, {"access_token": "hf_new", "refresh_token": "hf_refresh2", "expires_in": 3600})]))
    _write_login(access_token="hf_old", expires_at=clock[0] + 60)  # inside the refresh margin

    assert hf_auth.find_token() == ("hf_new", "oauth")
    path, form = fake.calls[-1]
    assert path == "/oauth/token" and form == {"grant_type": "refresh_token", "refresh_token": "hf_refresh", "client_id": "pos-app"}
    saved = json.loads(hf_auth.LOGIN_PATH.read_text())
    assert saved["access_token"] == "hf_new" and saved["refresh_token"] == "hf_refresh2"
    assert saved["expires_at"] == clock[0] + 3600
    if sys.platform != "win32":
        assert (hf_auth.LOGIN_PATH.stat().st_mode & 0o777) == 0o600

    # Still fresh: no second refresh.
    n = len(fake.calls)
    assert hf_auth.find_token() == ("hf_new", "oauth")
    assert len(fake.calls) == n


def test_refused_refresh_reports_expired_signin(hub, clock):
    hub(FakeHub(token_replies=[(400, {"error": "invalid_grant"})]))
    _write_login(access_token="hf_old", expires_at=clock[0] - 5)
    st = hf_auth.status(check=False)
    assert st["logged_in"] is False and st["signin_expired"] is True and "expired" in st["error"]


def test_refused_refresh_is_not_retried_and_other_logins_take_over(hub, clock, tmp_path):
    fake = hub(FakeHub(token_replies=[(400, {"error": "invalid_grant"})]))
    _write_login(access_token="hf_old", expires_at=clock[0] - 5)
    cli = tmp_path / "hf-home" / "token"
    cli.parent.mkdir(parents=True)
    cli.write_text("hf_cli\n")

    assert hf_auth.find_token() == ("hf_cli", "hf-cli")
    for _ in range(5):
        hf_auth.find_token()
        hf_auth.auth_header_for("https://huggingface.co/x")
    assert [c[0] for c in fake.calls] == ["/oauth/token"]  # asked once, never again
    st = hf_auth.status(check=False)
    assert st["source"] == "hf-cli" and st["signin_expired"] is True


def test_refresh_network_failure_backs_off(clock, monkeypatch):
    calls = []

    def down(request):
        calls.append(request.url.path)
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(hf_auth, "_TRANSPORT", httpx.MockTransport(down))
    _write_login(access_token="hf_old", expires_at=clock[0] + 60)  # near expiry, still valid
    assert hf_auth.find_token() == ("hf_old", "oauth")
    assert hf_auth.find_token() == ("hf_old", "oauth")
    assert len(calls) == 1  # backing off
    clock[0] += hf_auth.REFRESH_RETRY + 1
    hf_auth.find_token()
    assert len(calls) == 2
    assert not json.loads(hf_auth.LOGIN_PATH.read_text()).get("refresh_refused")  # may still work later


def test_cancel_wins_over_a_late_approval(hub, clock, monkeypatch):
    flow = _start(FakeHub(token_replies=[(200, {"access_token": "hf_new", "refresh_token": "r", "expires_in": 3600})]),
                  hub, monkeypatch)

    real_finish = hf_auth._finish_device_flow

    def finish(f, data):
        f.cancel_event.set()  # user pressed Cancel while the approving poll was in flight
        real_finish(f, data)

    monkeypatch.setattr(hf_auth, "_finish_device_flow", finish)
    hf_auth.run_device_flow(flow, wait=lambda s: False)
    assert flow.state == "cancelled" and not hf_auth.LOGIN_PATH.exists()


def test_ignored_outside_login_is_labelled_without_reading_it(tmp_path, monkeypatch):
    cli = tmp_path / "hf-home" / "token"
    cli.parent.mkdir(parents=True)
    cli.write_text("hf_cli\n")
    hf_auth.set_external_ignored(True)
    monkeypatch.setattr(hf_auth, "_hub_get_token", lambda: pytest.fail("must not fetch or renew the CLI token"))
    st = hf_auth.status(check=False)
    assert st["logged_in"] is False and st["ignored_source"] == "hf-cli"


def _start(hub_fake, hub, monkeypatch) -> hf_auth.DeviceFlow:
    monkeypatch.setenv("POS_HF_OAUTH_CLIENT_ID", "pos-app")
    hub(hub_fake)
    return hf_auth.request_device_code()


def test_device_flow_happy_path(hub, clock, monkeypatch):
    fake = FakeHub(token_replies=[
        (400, {"error": "authorization_pending"}),
        (400, {"error": "slow_down"}),
        (200, {"access_token": "hf_new", "refresh_token": "hf_r", "expires_in": 28800}),
    ])
    hf_auth.TOKEN_PATH.parent.mkdir(parents=True)
    hf_auth.TOKEN_PATH.write_text("hf_pasted\n")
    hf_auth.set_external_ignored(True)
    flow = _start(fake, hub, monkeypatch)
    assert flow.user_code == "ABCD-1234" and "dev-secret" not in json.dumps(flow.public())
    assert fake.calls[0] == ("/oauth/device", {"client_id": "pos-app", "scope": "openid profile gated-repos"})

    waits: list[float] = []
    hf_auth.run_device_flow(flow, wait=lambda s: waits.append(s) or False)
    assert flow.state == "done"
    assert waits == [5, 5, 10]  # slow_down adds 5 seconds
    assert fake.calls[1][1] == {
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": "dev-secret", "client_id": "pos-app",
    }
    saved = json.loads(hf_auth.LOGIN_PATH.read_text())
    assert saved == {
        "access_token": "hf_new", "refresh_token": "hf_r", "expires_at": clock[0] + 28800,
        "username": "alice", "client_id": "pos-app",
    }
    if sys.platform != "win32":
        assert (hf_auth.LOGIN_PATH.stat().st_mode & 0o777) == 0o600
    # Signing in replaces the pasted token and turns outside tokens back on.
    assert not hf_auth.TOKEN_PATH.exists() and not hf_auth.external_ignored()
    st = hf_auth.status(check=False)
    assert st["name"] == "alice" and st["source"] == "oauth" and st["can_read_gated"] is True


@pytest.mark.parametrize(("reply", "state"), [
    ({"error": "access_denied"}, "denied"),
    ({"error": "expired_token"}, "expired"),
    ({"error": "invalid_client"}, "error"),
])
def test_device_flow_failures(hub, clock, monkeypatch, reply, state):
    flow = _start(FakeHub(token_replies=[(400, {"error": "authorization_pending"}), (400, reply)]), hub, monkeypatch)
    hf_auth.run_device_flow(flow, wait=lambda s: False)
    assert flow.state == state and flow.error
    assert not hf_auth.LOGIN_PATH.exists()


def test_device_flow_stops_at_deadline_and_on_cancel(hub, clock, monkeypatch):
    flow = _start(FakeHub(token_replies=[(400, {"error": "authorization_pending"})] * 200), hub, monkeypatch)

    def tick(s):
        clock[0] += s
        return False

    hf_auth.run_device_flow(flow, wait=tick)
    assert flow.state == "expired"

    flow = _start(FakeHub(), hub, monkeypatch)
    hf_auth.run_device_flow(flow, wait=lambda s: True)
    assert flow.state == "cancelled"


def test_device_flow_needs_a_client_id():
    with pytest.raises(hf_auth.HfAuthError, match="POS_HF_OAUTH_CLIENT_ID"):
        hf_auth.request_device_code()
    assert hf_auth.status(check=False)["oauth_available"] is False


def test_cli_login_is_read_through_huggingface_hub(tmp_path, monkeypatch):
    # The plain token file holds an expired token; huggingface_hub refreshes it.
    cli = tmp_path / "hf-home" / "token"
    cli.parent.mkdir(parents=True)
    cli.write_text("hf_stale\n")
    monkeypatch.setattr(hf_auth, "_hub_get_token", lambda: (lambda: "hf_refreshed"))
    assert hf_auth.find_token() == ("hf_refreshed", "hf-cli")

    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr(hf_auth, "_hub_get_token", lambda: broken)
    assert hf_auth.find_token() == ("hf_stale", "hf-cli")


def test_stop_using_outside_token(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_env")
    assert hf_auth.logout() == "env"
    assert hf_auth.find_token() == (None, None)
    assert hf_auth.auth_header_for("https://huggingface.co/o/r/resolve/x/f") == {}
    st = hf_auth.status()
    assert st["logged_in"] is False and st["ignored_source"] == "env"
    if sys.platform != "win32":
        assert (hf_auth.EXTERNAL_OFF_PATH.stat().st_mode & 0o777) == 0o600

    hf_auth.set_external_ignored(False)
    assert hf_auth.find_token() == ("hf_env", "env")


def test_logout_per_source(tmp_path, monkeypatch, clock):
    cli = tmp_path / "hf-home" / "token"
    cli.parent.mkdir(parents=True)
    cli.write_text("hf_cli\n")
    _write_login(access_token="hf_oauth", expires_at=clock[0] + 10**6)
    hf_auth.TOKEN_PATH.write_text("hf_pasted\n")

    assert hf_auth.logout() == "oauth"  # pos's own login: both files go
    assert not hf_auth.LOGIN_PATH.exists() and not hf_auth.TOKEN_PATH.exists()
    assert hf_auth.find_token() == ("hf_cli", "hf-cli")

    assert hf_auth.logout() == "hf-cli"  # the CLI's file stays; pos ignores it
    assert cli.read_text() == "hf_cli\n"
    assert hf_auth.find_token() == (None, None)
    assert hf_auth.logout() is None


def test_paste_turns_outside_tokens_back_on(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_env")
    hf_auth.set_external_ignored(True)
    hf_auth.save_token("hf_good", transport=_whoami_transport())
    assert not hf_auth.external_ignored()
    assert hf_auth.find_token() == ("hf_good", "pasted")


def test_paste_rejects_junk_without_calling_hf():
    def handler(request):
        raise AssertionError("no request expected")

    for junk in ["hf a b", "x" * 600, "   "]:
        with pytest.raises(hf_auth.HfAuthError):
            hf_auth.save_token(junk, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(("auth", "can"), [
    ({"accessToken": {"role": "read"}}, True),
    ({"accessToken": {"role": "fineGrained", "fineGrained": {"canReadGatedRepos": True}}}, True),
    ({"accessToken": {"role": "fineGrained", "fineGrained": {"canReadGatedRepos": False}}}, False),
    ({"accessToken": {"role": "fineGrained", "fineGrained": {}}}, False),
    ({"type": "oauth"}, None),
])
def test_whoami_reports_gated_permission(hub, auth, can, monkeypatch):
    hub(FakeHub(whoami={"hf_env": {"name": "alice", "auth": auth}}))
    monkeypatch.setenv("HF_TOKEN", "hf_env")
    assert hf_auth.status()["can_read_gated"] is can


def test_token_is_never_returned_by_the_api(hub, clock, monkeypatch):
    fake = hub(FakeHub(
        token_replies=[(200, {"access_token": "hf_new", "refresh_token": "hf_rsecret", "expires_in": 3600})],
        whoami={"hf_new": {"name": "alice"}, "hf_good": {"name": "alice"}},
    ))
    monkeypatch.setenv("POS_HF_OAUTH_CLIENT_ID", "pos-app")
    monkeypatch.setattr(hf_auth, "_spawn", lambda flow: hf_auth.run_device_flow(flow, wait=lambda s: False))
    client = TestClient(app)
    bodies = [client.post("/hf/login", json={"token": "hf_good"}).text, client.get("/hf/status").text]
    r = client.post("/hf/device/start")
    assert r.status_code == 200 and r.json()["user_code"] == "ABCD-1234"
    bodies.append(r.text)
    poll = client.get("/hf/device/poll", params={"id": r.json()["id"]})
    assert poll.json()["state"] == "done" and poll.json()["status"]["name"] == "alice"
    bodies += [poll.text, client.get("/hf/status").text, client.post("/hf/logout").text]
    monkeypatch.setenv("HF_TOKEN", "hf_good")
    bodies += [client.post("/hf/logout").text, client.post("/hf/use-external").text]
    assert client.get("/hf/device/poll", params={"id": "nope"}).status_code == 404
    for body in bodies:
        for secret in ("hf_good", "hf_new", "hf_rsecret", "dev-secret"):
            assert secret not in body
    assert fake.calls  # the fake hub was used


def test_new_routes_require_auth():
    stranger = TestClient(app)
    stranger.cookies.clear()
    assert stranger.post("/hf/use-external").status_code == 401
    assert stranger.post("/hf/device/start").status_code == 401
    assert stranger.get("/hf/device/poll", params={"id": "x"}).status_code == 401
    assert stranger.post("/hf/device/cancel", json={"id": "x"}).status_code == 401
