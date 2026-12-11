"""Tests for Workspace / Folder Trust (`GET/POST /fs/trust`, `GET /fs/trusted`, risk scan)."""

from __future__ import annotations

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
