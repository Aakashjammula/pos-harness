"""A personal skills folder (outside the repo) that overrides built-in skills by name."""

from __future__ import annotations

from pathlib import Path

import pytest

from pos import agent
from pos import skills as skills_mod


def _skill(root: Path, name: str, body: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {body}\n---\n\n{body} body\n")


@pytest.fixture
def two_dirs(tmp_path, monkeypatch):
    builtin, personal = tmp_path / "builtin", tmp_path / "personal"
    _skill(builtin, "pdf", "built-in pdf")
    _skill(builtin, "docx", "built-in docx")
    _skill(personal, "pdf", "my own pdf")
    _skill(personal, "notes", "my notes skill")
    monkeypatch.setattr(agent, "SKILLS_DIR", builtin)
    monkeypatch.setattr(agent, "USER_SKILLS_DIR", personal)
    return builtin, personal


def test_personal_skill_overrides_builtin_by_name(two_dirs):
    found = {s["name"]: s["description"] for s in agent.available_skills()}
    assert found == {"pdf": "my own pdf", "docx": "built-in docx", "notes": "my notes skill"}


def test_skill_tool_loads_the_personal_version(two_dirs):
    tool = skills_mod.make_skill_tool(agent.skill_dirs())
    assert "my own pdf body" in tool.invoke({"name": "pdf"})
    assert "built-in docx body" in tool.invoke({"name": "docx"})
    assert "my notes skill body" in tool.invoke({"name": "notes"})


def test_personal_folder_is_readable_in_the_sandbox(two_dirs):
    _, personal = two_dirs
    assert str(personal) in agent.sandbox_read_only_dirs()


def test_missing_personal_folder_is_fine(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "USER_SKILLS_DIR", tmp_path / "nope")
    agent.available_skills()  # no error
    assert str(tmp_path / "nope") not in agent.sandbox_read_only_dirs()
