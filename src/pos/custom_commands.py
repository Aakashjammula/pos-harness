"""File-based custom slash commands and the built-in `/review` command.

Commands are discovered as ``*.md`` files from three tiers in ascending order
of precedence (later sources override earlier ones by command name):

1. Global: ``~/.config/pos/commands/`` (overridable via ``POS_COMMANDS_DIR``)
2. Project: ``<folder>/.pos/commands/`` (when ``folder`` is provided)
3. Claude Code interop: ``<folder>/.claude/commands/`` (when ``folder`` is provided)

Built-in commands (currently ``review``) have the lowest precedence so any user
or project command file can override them.
"""

from __future__ import annotations

import os
import re
import shlex
import stat
from pathlib import Path
from typing import Any

MAX_COMMAND_BYTES = 64 * 1024
COMMAND_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
_PLACEHOLDER_RE = re.compile(r"\$(?:ARGUMENTS\b|([1-9][0-9]*)\b)")

BUILTIN_COMMANDS: dict[str, dict[str, Any]] = {
    "review": {
        "name": "review",
        "description": (
            "Review current git changes or a specified target for bugs, "
            "security issues, edge cases, and missing tests."
        ),
        "argument_hint": "[path, commit range, or focus]",
        "template": (
            "Perform a concise, prioritized code review of the repository changes.\n"
            "\n"
            "Target / focus (if specified): $ARGUMENTS\n"
            "\n"
            "1. Run `git status` and `git diff` (plus `git diff --cached` if there are staged changes). "
            "If a specific path, commit range, branch, or focus area was provided above, inspect that target directly as well.\n"
            "2. Report findings ordered by severity (Critical, High, Medium, Low), focusing on:\n"
            "   - Bugs and logic errors\n"
            "   - Security vulnerabilities and unsafe handling of untrusted input\n"
            "   - Edge cases, error handling, and concurrency or state issues\n"
            "   - Missing or inadequate tests\n"
            "3. For each finding, cite the file path and line numbers, explain the concrete impact, and suggest a targeted fix. "
            "Keep the review concise and skip style nitpicks unless they affect correctness."
        ),
        "source": "builtin",
        "builtin": True,
    },
}


def global_commands_dir() -> Path:
    """Return the global commands directory, respecting ``POS_COMMANDS_DIR``."""
    override = os.environ.get("POS_COMMANDS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "pos" / "commands"


def command_dirs(folder: str | None = None) -> list[Path]:
    """Return command directories in precedence order (lowest to highest)."""
    dirs = [global_commands_dir()]
    if folder and folder.strip():
        base = Path(folder).expanduser()
        dirs.append(base / ".pos" / "commands")
        dirs.append(base / ".claude" / "commands")
    return dirs


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse optional simple ``key: value`` YAML frontmatter between ``---`` lines."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, normalized

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break

    if end_idx is None:
        return {}, normalized

    meta: dict[str, str] = {}
    for raw_line in lines[1:end_idx]:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            meta[key] = value

    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return meta, body


def _default_description(body: str) -> str:
    """Fallback description derived from the first non-empty line of the body."""
    for line in body.splitlines():
        cleaned = line.strip().lstrip("#").strip()
        if cleaned:
            return cleaned if len(cleaned) <= 120 else cleaned[:119].rstrip() + "…"
    return ""


def _load_command_file(path: Path, root: Path) -> dict[str, Any] | None:
    """Validate and load a single ``*.md`` command file within ``root``."""
    if path.suffix.lower() != ".md":
        return None

    name = path.stem.lower()
    if not COMMAND_NAME_RE.fullmatch(name):
        return None

    try:
        resolved = path.resolve()
    except OSError:
        return None

    if resolved == root or not resolved.is_relative_to(root):
        return None

    try:
        st = resolved.stat()
    except OSError:
        return None

    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_COMMAND_BYTES:
        return None

    try:
        raw = resolved.read_bytes()
    except OSError:
        return None

    if len(raw) > MAX_COMMAND_BYTES:
        return None

    text = raw.decode("utf-8", errors="replace")
    meta, body = parse_frontmatter(text)
    description = meta.get("description") or _default_description(body)
    argument_hint = meta.get("argument-hint") or meta.get("argument_hint") or ""

    return {
        "name": name,
        "description": description,
        "argument_hint": argument_hint,
        "template": body,
        "source": str(resolved),
        "builtin": False,
    }


def discover_commands(folder: str | None = None) -> dict[str, dict[str, Any]]:
    """Discover all built-in and file-based commands for ``folder``."""
    commands: dict[str, dict[str, Any]] = {
        name: dict(entry) for name, entry in BUILTIN_COMMANDS.items()
    }

    for cmd_dir in command_dirs(folder):
        try:
            if not cmd_dir.is_dir():
                continue
            root = cmd_dir.resolve()
            entries = sorted(cmd_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue

        for entry in entries:
            loaded = _load_command_file(entry, root)
            if loaded is not None:
                commands[loaded["name"]] = loaded

    return commands


def list_commands(folder: str | None = None) -> list[dict[str, Any]]:
    """Return sorted command metadata dicts for all discovered commands."""
    discovered = discover_commands(folder)
    return [
        {
            "name": cmd["name"],
            "description": cmd["description"],
            "argument_hint": cmd["argument_hint"],
            "source": cmd["source"],
            "builtin": cmd["builtin"],
        }
        for _, cmd in sorted(discovered.items(), key=lambda item: item[0])
    ]


def _split_arguments(arguments: str) -> list[str]:
    """Split arguments with ``shlex.split``, falling back to ``.split()`` on unbalanced quotes."""
    if not arguments:
        return []
    try:
        return shlex.split(arguments)
    except ValueError:
        return arguments.split()


def expand_command(name: str, arguments: str = "", *, folder: str | None = None) -> str | None:
    """Expand a command template with ``arguments``, or return ``None`` if unknown."""
    cmd_name = name.strip().removeprefix("/").lower()
    if not COMMAND_NAME_RE.fullmatch(cmd_name):
        return None

    cmd = discover_commands(folder).get(cmd_name)
    if cmd is None:
        return None

    template = cmd["template"]
    pos_args = _split_arguments(arguments)
    has_placeholder = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal has_placeholder
        has_placeholder = True
        idx_str = match.group(1)
        if idx_str is None:
            return arguments
        idx = int(idx_str) - 1
        return pos_args[idx] if 0 <= idx < len(pos_args) else ""

    expanded = _PLACEHOLDER_RE.sub(_replace, template)
    if not has_placeholder and arguments.strip():
        expanded = f"{expanded}\n\n{arguments}" if expanded else arguments
    return expanded
