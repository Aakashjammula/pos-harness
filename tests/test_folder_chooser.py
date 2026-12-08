"""The folder chooser: browsing for a folder where there is no OS dialog."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pos import config, folders
from pos.app import app


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base = tmp_path / "root"
    for name in ("beta", "Alpha", "alpha2", ".hidden", "node_modules", ".git", "Alpha/inner"):
        (base / name).mkdir(parents=True)
    (base / "file.txt").write_text("not a folder")
    (tmp_path / "outside").mkdir()
    monkeypatch.setattr(config, "DEFAULT_ROOT_DIR", str(base))
    return base.resolve()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def test_lists_the_root_by_default(root: Path, client: TestClient):
    r = client.get("/fs/folders")
    assert r.status_code == 200
    body = r.json()
    assert body["root"] == body["path"] == str(root)
    assert body["parent"] is None
    # Sorted ignoring case; no dot folders, no heavy ones, no files.
    assert [f["name"] for f in body["folders"]] == ["Alpha", "alpha2", "beta"]
    assert body["folders"][0]["path"] == str(root / "Alpha")


def test_lists_a_subfolder_with_its_parent(root: Path, client: TestClient):
    body = client.get("/fs/folders", params={"path": str(root / "Alpha")}).json()
    assert body["path"] == str(root / "Alpha")
    assert body["parent"] == str(root)
    assert [f["name"] for f in body["folders"]] == ["inner"]


@pytest.mark.parametrize("where", ["dotdot", "outside", "drive"])
def test_refuses_folders_outside_the_root(root: Path, client: TestClient, where: str):
    path = {
        "dotdot": str(root / ".." / "outside"),
        "outside": str(root.parent / "outside"),
        "drive": str(Path(root.anchor)),
    }[where]
    assert client.get("/fs/folders", params={"path": path}).status_code == 403
    assert client.post("/fs/choose", json={"path": path}).status_code == 403


def test_refuses_a_link_out_of_the_root(root: Path, client: TestClient):
    import os

    os.symlink(root.parent / "outside", root / "link", target_is_directory=True)
    assert "link" not in [f["name"] for f in client.get("/fs/folders").json()["folders"]]
    assert client.post("/fs/choose", json={"path": str(root / "link")}).status_code == 403


def test_choose_opens_the_folder(root: Path, client: TestClient):
    target = root / "beta"
    assert not folders.is_opened(str(target))
    r = client.post("/fs/choose", json={"path": str(target)})
    assert r.status_code == 200
    assert r.json() == {"path": str(target)}
    assert folders.is_opened(str(target))


def test_choose_refuses_a_file_or_a_missing_folder(root: Path, client: TestClient):
    assert client.post("/fs/choose", json={"path": str(root / "file.txt")}).status_code == 404
    assert client.post("/fs/choose", json={"path": str(root / "nope")}).status_code == 404
