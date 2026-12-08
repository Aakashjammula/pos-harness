"""Skills can be switched off; only skills that are on reach the prompt."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pos import agent, mcp
from pos import skills as skills_mod


def _skill(root: Path, name: str, extra: str = "") -> None:
    (root / name).mkdir()
    (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: the {name} skill\n{extra}---\n\nBody of {name}.\n")


@pytest.fixture
def skills_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _skill(tmp_path, "a", "source: https://github.com/x/y/a\n")
    _skill(tmp_path, "b", "default: off\n")
    monkeypatch.setattr(agent, "SKILLS_DIR", tmp_path)
    return tmp_path


def _by_name() -> dict[str, dict]:
    return {s["name"]: s for s in agent.available_skills()}


def test_default_off_skill_is_listed_but_disabled(skills_dir):
    s = _by_name()
    assert s["b"]["enabled"] is False and s["b"]["default_on"] is False
    assert s["a"]["enabled"] is True and s["a"]["default_on"] is True
    assert s["a"]["source"] == "https://github.com/x/y/a"


def test_override_turns_skill_on_and_off(skills_dir):
    mcp.save_settings({"skills": {"a": False, "b": True}})
    s = _by_name()
    assert s["a"]["enabled"] is False and s["b"]["enabled"] is True


def test_prompt_section_only_has_enabled(skills_dir):
    text = skills_mod.prompt_section(agent.enabled_skills())
    assert "- a:" in text and "- b:" not in text


def test_skill_tool_refuses_disabled(skills_dir):
    tool = skills_mod.make_skill_tool(skills_dir, lambda: {"b"})
    assert tool.invoke({"name": "a"}).startswith("Skill 'a' is switched off")
    assert "Body of b." in tool.invoke({"name": "b"})


def test_unknown_override_is_ignored(skills_dir):
    mcp.save_settings({"skills": {"gone": True}})
    assert set(_by_name()) == {"a", "b"}


def test_put_settings_accepts_skills(skills_dir):
    from pos.app import app

    client = TestClient(app)
    assert client.put("/settings", json={"skills": {"a": False}}).status_code == 200
    assert client.get("/settings").json()["skills"] == {"a": False}


def test_skill_switches_merge_so_quick_toggles_all_stick(skills_dir):
    mcp.save_settings({"skills": {"a": False}})
    mcp.save_settings({"skills": {"b": True}})  # sent before the first reply came back
    assert mcp.load_settings()["skills"] == {"a": False, "b": True}


def test_how_to_work_skills_are_off_until_switched_on(skills_dir):
    _skill(skills_dir, "brainstorming")
    _skill(skills_dir, "writing-plans")
    mcp.save_settings({"skills": {"writing-plans": True}})  # the user's choice wins
    s = _by_name()
    assert s["brainstorming"]["default_on"] is False and s["brainstorming"]["enabled"] is False
    assert s["writing-plans"]["enabled"] is True


def test_listed_descriptions_are_short_and_skills_say_how_to_use_them():
    long = {"name": "x", "description": "word " * 60}
    text = skills_mod.prompt_section([long, {"name": "y", "description": "short one"}])
    line = next(l for l in text.splitlines() if l.startswith("- x:"))
    assert len(line) <= len("- x: ") + 90 and line.endswith("…")
    assert "- y: short one" in text
    # Only the first sentence: it says what the skill is for.
    two = skills_mod.prompt_section([{"name": "z", "description": "Make charts (e.g., bars). Use when asked for a plot."}])
    assert "- z: Make charts (e.g., bars).\n" in two
    assert "call `skill(name)`" in text and "scripts" in text


def test_a_skills_file_is_cut_at_the_given_size(skills_dir):
    (skills_dir / "a" / "SKILL.md").write_text("x" * 20_000)
    tool = skills_mod.make_skill_tool(skills_dir, max_chars=12_000)
    assert tool.invoke({"name": "a"}).startswith("x" * 12_000 + "\n\nSkill folder:")
