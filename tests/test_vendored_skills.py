"""The curated skills from superpowers and Anthropic: licensed, sourced, and
rewritten for pos (no Claude Code–only tools left in them)."""

from __future__ import annotations

import re

import pytest

from pos import agent

ON = ["test-driven-development", "verification-before-completion", "writing-plans", "brainstorming",
      "mcp-builder", "webapp-testing", "skill-creator", "code-review", "architecture"]
OFF = ["data-analysis", "statistical-analysis", "data-visualization", "sql-queries",
       "variance-analysis", "reconciliation", "financial-statements", "task-management"]
FORBIDDEN = re.compile(r"TodoWrite|WebFetch|Task tool|subagent|Skill tool|CLAUDE\.md|~~[a-z][a-z ]*\*{0,2} (?:is|are) connected|Connect ~~|(?<![\w/.])/[a-z][a-z-]+ (?:command|skill)\b|claude -p|claude code", re.I)


@pytest.mark.parametrize("name", ON + OFF)
def test_vendored_skill_is_clean(name):
    folder = agent.SKILLS_DIR / name
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    front = agent._frontmatter(text)
    assert front.get("name") == name
    assert front.get("description")
    assert front.get("source", "").startswith("https://github.com/")
    assert any(p.name.startswith("LICENSE") for p in folder.iterdir())
    assert (front.get("default") == "off") == (name in OFF)
    for path in folder.rglob("*.md"):
        hits = FORBIDDEN.findall(path.read_text(encoding="utf-8"))
        assert not hits, f"{path.relative_to(folder)}: {hits}"


def test_new_skills_add_little_to_the_prompt():
    """Every skill that is on costs prompt space in every chat."""
    on = [s for s in agent.available_skills() if s["name"] in ON]
    assert sum(len(s["description"]) for s in on) < 2500
