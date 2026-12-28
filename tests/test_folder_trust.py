"""Tests for Workspace / Folder Trust (`GET/POST /fs/trust`, `GET /fs/trusted`, risk scan)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pos import app as app_mod
from pos import folders


def test_folder_trust_lifecycle_and_risk_scan(tmp_path):
    proj = tmp_path / "repo"
    proj.mkdir()
    (proj / "AGENTS.md").write_text("do stuff", encoding="utf-8")
    (proj / ".git" / "hooks").mkdir(parents=True)
    (proj / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    (proj / ".git" / "hooks" / "post-commit.sample").write_text("#!/bin/sh\n", encoding="utf-8")

    folders.remember(str(proj))
    client = TestClient(app_mod.app)

    # Untrusted by default; risks are reported (samples ignored).
    r = client.get("/fs/trust", params={"folder": str(proj)})
    assert r.status_code == 200
    body = r.json()
    assert body["trusted"] is False
    assert "AGENTS.md" in body["risks"]
    assert any(".git/hooks (pre-commit)" in item for item in body["risks"])

    # Trust it.
    r = client.post("/fs/trust", json={"folder": str(proj), "trusted": True})
    assert r.status_code == 200
    assert r.json()["trusted"] is True
    assert folders.is_trusted(str(proj)) is True

    listed = client.get("/fs/trusted").json()["folders"]
    assert any(item["folder"] == str(proj.resolve()) for item in listed)

    # Revoke trust.
    r = client.post("/fs/trust", json={"folder": str(proj), "trusted": False})
    assert r.status_code == 200
    assert r.json()["trusted"] is False
    assert folders.is_trusted(str(proj)) is False


def test_trusting_a_folder_does_not_open_it(tmp_path):
    """POST /fs/trust must not be a back door into the file panel."""
    never_opened = tmp_path / "elsewhere"
    never_opened.mkdir()
    client = TestClient(app_mod.app)

    r = client.post("/fs/trust", json={"folder": str(never_opened), "trusted": True})
    assert r.status_code == 400
    assert folders.is_trusted(str(never_opened)) is False
    assert folders.is_opened(str(never_opened)) is False


@pytest.mark.untrusted_folders
@pytest.mark.parametrize("restricted_flag", [None, False])
def test_server_restricts_untrusted_folder_whatever_the_client_sends(tmp_path, monkeypatch, restricted_flag):
    """A request that leaves out `restricted` (or says False) still runs an
    untrusted folder restricted: no repo AGENTS.md, Manual, Offline."""
    proj = tmp_path / "repo"
    proj.mkdir()
    folders.remember(str(proj))
    seen: dict = {}

    def capture(*a, **k):
        seen.update(k)
        raise RuntimeError("stop here")

    monkeypatch.setattr(app_mod.agent_mod, "build_agent", capture)
    body = {"message": "hi", "folder": str(proj), "model": "lmstudio:x", "permission_mode": "full", "sandbox_level": "network"}
    if restricted_flag is not None:
        body["restricted"] = restricted_flag
    with TestClient(app_mod.app) as client:
        with client.stream("POST", "/chat/stream", json=body) as r:
            r.read()

    assert seen["trusted"] is False
    assert seen["permission_mode"] == "default"
    assert seen["sandbox_level"] == "strict"

    # Once trusted, the same request runs as asked.
    folders.trust_folder(str(proj))
    seen.clear()
    with TestClient(app_mod.app) as client:
        with client.stream("POST", "/chat/stream", json=body) as r:
            r.read()
    assert seen["trusted"] is True
    assert seen["permission_mode"] == "bypassPermissions"  # `full` is its older name
