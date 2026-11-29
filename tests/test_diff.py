"""Files changed: per turn and per feature (pos's snapshots), or current (the user's git)."""

from __future__ import annotations

import os
import subprocess

import pytest
from fastapi.testclient import TestClient

from pos import app as app_mod
from pos import features, folders, snapshots

H = {"host": "localhost:8000", "origin": "http://localhost:8000"}


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_text("one\ntwo\n")
    folders.remember(str(root))
    return root


def _stats(rows):
    return {r.path: (r.added, r.removed, r.status) for r in rows}


def test_turn_diff_counts_lines(proj):
    before = snapshots.take(proj, "t1")
    (proj / "a.py").write_text("one\nTWO\nthree\n")
    (proj / "b.py").write_text("new\n")
    assert _stats(snapshots.diff_stat(proj, "t1", before, None)) == {"a.py": (2, 1, "M"), "b.py": (1, 0, "A")}


def test_feature_diff_spans_snapshots(proj):
    start = snapshots.take(proj, "t2")
    (proj / "a.py").unlink()
    end = snapshots.take(proj, "t2")
    (proj / "later.py").write_text("x\n")  # after the feature ended
    assert _stats(snapshots.diff_stat(proj, "t2", start, end)) == {"a.py": (0, 2, "D")}


def test_diff_file_returns_unified_text(proj):
    before = snapshots.take(proj, "t3")
    (proj / "a.py").write_text("one\nTWO\n")
    text = snapshots.diff_file(proj, "t3", before, None, "a.py")
    assert "-two" in text and "+TWO" in text


def test_current_diff_outside_git_repo_has_note(proj):
    client = TestClient(app_mod.app)
    body = client.get("/diff", params={"folder": str(proj), "source": "current"}, headers=H).json()
    assert body["files"] == [] and "not a git repository" in body["note"]


def test_current_diff_uses_the_users_git_without_running_its_tools(proj):
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=proj, check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "init")
    marker = proj.parent / "ran"
    git("config", "diff.external", f"sh -c 'touch {marker}'")
    git("config", "core.fsmonitor", f"sh -c 'touch {marker}'")
    (proj / "a.py").write_text("one\n")
    (proj / "new.py").write_text("n\n")
    client = TestClient(app_mod.app)
    files = client.get("/diff", params={"folder": str(proj), "source": "current"}, headers=H).json()["files"]
    assert {f["path"]: (f["added"], f["removed"], f["status"]) for f in files} == {"a.py": (0, 1, "M"), "new.py": (1, 0, "A")}
    text = client.get("/diff/file", params={"folder": str(proj), "source": "current", "path": "a.py"}, headers=H).json()["diff"]
    assert "-two" in text
    assert not marker.exists()


def test_feature_source_via_route(proj):
    f = features.create(str(proj), "t5", "Thing")
    start = snapshots.take(proj, "t5")
    features.update(f.id, status="building", start_snapshot=start)
    (proj / "c.py").write_text("c\n")
    client = TestClient(app_mod.app)
    files = client.get("/diff", params={"folder": str(proj), "source": "feature", "feature_id": f.id}, headers=H).json()["files"]
    assert [x["path"] for x in files] == ["c.py"]


@pytest.mark.parametrize("path", ["../x", "/etc/passwd"])
def test_path_outside_folder_rejected(proj, path):
    before = snapshots.take(proj, "t6")
    client = TestClient(app_mod.app)
    r = client.get("/diff/file", params={"folder": str(proj), "source": "turn", "thread_id": "t6", "snapshot": before, "path": path}, headers=H)
    assert r.status_code == 400


def test_turn_diff_leaves_the_snapshot_index_alone(proj):
    """I5: viewing changes doesn't touch the index a running snapshot uses."""
    from pos import snapshots as s

    before = s.take(proj, "t7")
    (proj / "a.py").write_text("changed\n")
    index = s._repo("t7") / "index"
    stamp = index.read_bytes()
    lock = s._repo("t7") / "index.lock"
    lock.write_text("held by a running snapshot")
    assert [r.path for r in s.diff_stat(proj, "t7", before, None)] == ["a.py"]
    assert index.read_bytes() == stamp and lock.exists()


def test_turn_diff_of_another_folders_chat_is_refused(proj, tmp_path):
    from pos import db

    other = tmp_path / "other"
    other.mkdir()
    folders.remember(str(other))
    sha = snapshots.take(other, "t8")
    conn = db.connect()
    conn.execute("INSERT INTO sessions (id, folder) VALUES (?, ?)", ("t8", str(other)))
    conn.commit()
    conn.close()
    client = TestClient(app_mod.app)
    r = client.get("/diff", params={"folder": str(proj), "source": "turn", "thread_id": "t8", "snapshot": sha}, headers=H)
    assert r.status_code == 404


def test_current_diff_of_an_unchanged_tracked_link_does_not_read_its_target(proj, tmp_path):
    """M3: an unchanged tracked file isn't shown as new, and links aren't followed."""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET\n")
    os.symlink(secret, proj / "link.txt")
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=proj, check=True, capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "init")
    client = TestClient(app_mod.app)
    text = client.get("/diff/file", params={"folder": str(proj), "source": "current", "path": "link.txt"}, headers=H).json()["diff"]
    assert "TOPSECRET" not in text and text == ""
