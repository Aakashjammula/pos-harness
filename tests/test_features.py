"""Features: an approved plan plus the docs and snapshots that go with it."""

from __future__ import annotations

from pathlib import Path

from pos import db, features, mcp


def _folder(tmp_path: Path, *files: str) -> str:
    root = tmp_path / "proj"
    root.mkdir()
    for f in files:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("x")
    return str(root)


def test_create_assigns_dated_unique_slug(tmp_path):
    folder = _folder(tmp_path, "app.py")
    a = features.create(folder, "t1", "Login page")
    b = features.create(folder, "t2", "Login page")
    assert a.slug.endswith("-login-page") and a.slug[:4].isdigit()
    assert b.slug == a.slug + "-2"
    assert a.status == "planning"


def test_new_vs_existing_project(tmp_path):
    new = _folder(tmp_path, "README.md", "docs/notes.md", ".gitignore")
    assert features.is_new_project(new)
    existing = tmp_path / "other"
    existing.mkdir()
    (existing / "app.py").write_text("print(1)")
    assert not features.is_new_project(str(existing))


def test_doc_paths_existing_has_changes_new_does_not(tmp_path):
    existing = features.create(_folder(tmp_path, "app.py"), "t", "Add login")
    assert set(features.doc_paths(existing)) == {"plan", "hld", "lld", "changes"}
    other = tmp_path / "empty"
    other.mkdir()
    new = features.create(str(other), "t2", "Start app")
    assert new.project_kind == "new"
    assert set(features.doc_paths(new)) == {"plan", "hld", "lld"}
    paths = features.doc_paths(existing)
    assert paths["hld"] == Path(existing.folder) / "docs/design/hld.md"
    assert paths["plan"] == Path(existing.folder) / "docs/features" / existing.slug / "plan.md"


def test_planning_writable_excludes_living_docs_for_existing(tmp_path):
    f = features.create(_folder(tmp_path, "app.py"), "t", "Add login")
    p = features.doc_paths(f)
    assert features.planning_writable(f) == {p["plan"], p["changes"]}
    other = tmp_path / "empty"
    other.mkdir()
    n = features.create(str(other), "t2", "Start")
    q = features.doc_paths(n)
    assert features.planning_writable(n) == {q["plan"], q["hld"], q["lld"]}


def test_private_mode_puts_docs_in_data_dir(tmp_path):
    folder = _folder(tmp_path, "app.py")
    mcp.save_settings({"private_design_folders": [folder]})
    before = sorted(p.name for p in Path(folder).rglob("*"))
    f = features.create(folder, "t", "Secret thing")
    root = features.design_root(folder)
    assert Path(db.DB_DIR) / "designs" in root.parents
    assert all(root in p.parents for p in features.doc_paths(f).values())
    assert sorted(p.name for p in Path(folder).rglob("*")) == before


def test_for_thread_returns_open_feature_only(tmp_path):
    folder = _folder(tmp_path, "app.py")
    f = features.create(folder, "t", "One")
    assert features.for_thread("t").id == f.id
    features.update(f.id, status="done")
    assert features.for_thread("t") is None
    assert [x.id for x in features.list_for(folder)] == [f.id]
