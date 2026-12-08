"""Skills the way Claude Code does them: listed by name, loaded by a tool.

The system prompt carries one line per skill (name and description). When
a skill fits the task the model calls `skill("pdf")` and gets its
instructions, the skill's real folder (to run its scripts with `execute`)
and the list of its other files, which `skill("pdf", file=...)` reads.

Nothing is mounted into the user's folder, so `ls /` shows only their
files. Skills stay read-only: the tool only reads, and only inside the
named skill's own folder -- no `..`, no absolute paths, no links that lead
out, no secret files.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from langchain_core.tools import BaseTool, StructuredTool

from pos.guards import is_secret_path

# A skill file is instructions or a script, not a dataset. Less on a small
# context window (agent.SMALL_WINDOW), where 30,000 would be a fifth of it.
MAX_FILE_CHARS = 30_000
SMALL_MAX_FILE_CHARS = 12_000
# A description in the prompt's list: its first sentence, which says what
# the skill is for, and no more than this. The rest is in SKILL.md, which
# the tool loads. The list is re-sent with every request, so each word in it
# is paid for again and again.
_LISTED_CHARS = 90
# A sentence's end: ". " before a capital, so "e.g., Kafka" doesn't count.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'])")
# Folders not worth listing as a skill's extra files.
_SKIP = {"__pycache__", "node_modules", ".git", ".venv"}

PROMPT_HEADER = """## Skills

Skills are instructions for specific kinds of task. When one fits, call `skill(name)` first and follow what it says. They are not files in this folder. Some (pdf, docx, xlsx, pptx) come with scripts: run those rather than redoing their work by hand, and never read a binary file directly.
"""


def skill_folders(skills_dirs: Path | list[Path]) -> dict[str, Path]:
    """Each skill's folder by name; with several dirs, a later one wins
    (built-in first, then the user's own)."""
    found: dict[str, Path] = {}
    for skills_dir in [skills_dirs] if isinstance(skills_dirs, Path) else skills_dirs:
        if not skills_dir.is_dir():
            continue
        for p in sorted(skills_dir.iterdir(), key=lambda p: p.name.lower()):
            if p.is_dir() and (p / "SKILL.md").is_file():
                found[p.name] = p
    return found


_skill_dirs = skill_folders


def _extra_files(skill: Path) -> list[str]:
    """The skill's other files, relative to it, secrets left out."""
    files = []
    for path in sorted(skill.rglob("*")):
        rel = path.relative_to(skill)
        if not path.is_file() or rel.as_posix() == "SKILL.md":
            continue
        if any(part in _SKIP for part in rel.parts) or is_secret_path(rel.as_posix()):
            continue
        files.append(rel.as_posix())
    return files


def _inside(skill: Path, file: str) -> Path | None:
    """`file` within `skill`, or None if it leads anywhere else."""
    if not file or file.startswith(("/", "\\")) or is_secret_path(file):
        return None
    root = skill.resolve()
    target = (skill / file).resolve()
    if target != root and root not in target.parents:
        return None
    if is_secret_path(target.relative_to(root).as_posix()):
        return None
    return target


def _listed(description: str) -> str:
    """A description cut to its first sentence and _LISTED_CHARS, at a word."""
    description = _SENTENCE_END.split(description.strip(), maxsplit=1)[0]
    if len(description) <= _LISTED_CHARS:
        return description
    return description[:_LISTED_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def prompt_section(skills: list[dict]) -> str:
    """The prompt's list of skills: one line each, sorted, so it never moves."""
    if not skills:
        return ""
    lines = [f"- {s['name']}: {_listed(s['description'])}" for s in skills]
    return PROMPT_HEADER + "\n" + "\n".join(lines) + "\n"


def make_skill_tool(skills_dir: Path | list[Path], allowed: Callable[[], set[str]] | None = None,
                    max_chars: int = MAX_FILE_CHARS) -> BaseTool:
    """The `skill` tool over the skills in `skills_dir` that `allowed()`
    names; asked on every call, so a switch in Settings applies at once.
    A file it returns is cut at `max_chars`."""

    def skill(name: str, file: str | None = None) -> str:
        """Load a skill's instructions, or one of its files.

        Args:
            name: The skill's name, as listed under Skills.
            file: Optional. One of the skill's extra files (as listed when the skill loads), to read it.
        """
        on = allowed() if allowed else set(_skill_dirs(skills_dir))
        found = {n: p for n, p in _skill_dirs(skills_dir).items() if n in on}
        if name in _skill_dirs(skills_dir) and name not in on:
            return f"Skill {name!r} is switched off (Settings → Skills). Skills: {', '.join(found) or 'none'}."
        folder = found.get(name)
        if folder is None:
            return f"Unknown skill {name!r}. Skills: {', '.join(found) or 'none'}."
        if file:
            target = _inside(folder, file)
            if target is None:
                return f"Refused: {file} is not one of the {name} skill's files."
            if not target.is_file():
                return f"{file} not found in the {name} skill. Its files: {', '.join(_extra_files(folder)) or 'none'}."
            return target.read_text(encoding="utf-8", errors="replace")[:max_chars]
        body = (folder / "SKILL.md").read_text(encoding="utf-8", errors="replace")[:max_chars]
        extras = _extra_files(folder)
        # Forward slashes even on Windows: bash reads `\` as an escape, and
        # Python, PowerShell and cmd's programs all take `C:/...` as well.
        location = folder.resolve().as_posix()
        quote = " (quote it: it has spaces)" if " " in location else ""
        lines = [
            body.rstrip(),
            "",
            f"Skill folder: {location}",
            f"Run its scripts with `execute`, using that folder's path{quote} (read-only: write outputs into the open folder).",
        ]
        # Docs by name; scripts only counted -- SKILL.md names the ones to run,
        # and a list of every helper would be re-read on every request.
        docs = [f for f in extras if f.endswith((".md", ".txt")) and "LICENSE" not in f.upper()]
        scripts = [f for f in extras if f not in docs and "LICENSE" not in f.upper()]
        if docs:
            lines.append(f"More docs (read with skill({name!r}, file=...)): {', '.join(docs)}")
        if scripts:
            lines.append(f"{len(scripts)} scripts in the folder; run the ones SKILL.md names.")
        return "\n".join(lines)

    return StructuredTool.from_function(skill, name="skill")
