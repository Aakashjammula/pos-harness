"""Granular persistent permission rules engine.

Loads user-global rules from `~/.config/pos/permissions.json` (overridable via
the `POS_PERMISSIONS_FILE` environment variable) and per-project rules from
`<folder>/.pos/permissions.json`.

Security model:
- Project `deny` rules are ALWAYS loaded, even for untrusted folders.
- Project `allow` rules are ONLY loaded when `trusted=True`.
- `deny` ALWAYS overrides `allow` regardless of scope or rule order.
- A shell line can hold several commands (`a && b`, `$(a)`). Allow rules must
  cover every one; a deny rule for any one of them denies the line
  (shell_split.py). Rules match text: the sandbox is the real limit.
"""

from __future__ import annotations

import fnmatch
import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pos import shell_split

Action = Literal["allow", "deny"]
Decision = Literal["allow", "deny", "ask"]
Scope = Literal["global", "project"]

TOOL_ALIASES: dict[str, str] = {
    "bash": "execute",
    "shell": "execute",
    "read": "read_file",
    "edit": "edit_file",
    "write": "write_file",
}

FILE_TOOLS: frozenset[str] = frozenset({
    "read_file",
    "edit_file",
    "write_file",
    "delete",
    "ls",
    "glob",
    "grep",
})

# Tools that run a shell command line. Deny rules for `execute` cover both;
# allow rules don't carry over, as a background command keeps running.
SHELL_TOOLS: frozenset[str] = frozenset({"execute", "start_background_command"})

_LOCK = threading.RLock()


def normalize_tool(tool: str) -> str:
    """Normalize tool aliases (e.g. `Bash`/`shell` -> `execute`, `Read` -> `read_file`)."""
    cleaned = tool.strip()
    if not cleaned:
        raise ValueError("Tool name must not be empty")
    return TOOL_ALIASES.get(cleaned.lower(), cleaned)


@dataclass(frozen=True)
class PermissionRule:
    """A single parsed permission rule."""

    action: Action
    tool: str
    pattern: str | None = None
    scope: Scope = field(default="global", compare=False)

    def to_str(self) -> str:
        """Format in canonical Claude Code rule syntax, e.g. `Allow(execute(pytest *))`."""
        verb = "Allow" if self.action == "allow" else "Deny"
        if self.pattern:
            return f"{verb}({self.tool}({self.pattern}))"
        return f"{verb}({self.tool})"

    def to_dict(self) -> dict[str, Any]:
        """Serialize as a JSON-friendly dictionary."""
        return {
            "action": self.action,
            "tool": self.tool,
            "pattern": self.pattern,
            "scope": self.scope,
        }


def parse_rule(
    text: str | dict[str, Any] | PermissionRule,
    *,
    scope: Scope = "global",
) -> PermissionRule:
    """Parse a rule from Claude Code string syntax or dict format.

    Supported formats:
    - `Allow(Bash(pytest *))`
    - `Deny(Bash(rm -rf *))`
    - `Allow(edit_file(src/**))`
    - `Deny(read_file(.env*))`
    - `Allow(execute)`
    - `Deny(delete)`
    - `{"action": "allow"|"deny", "tool": "...", "pattern": "..."}`
    """
    if isinstance(text, PermissionRule):
        return PermissionRule(
            action=text.action,
            tool=normalize_tool(text.tool),
            pattern=text.pattern if text.pattern else None,
            scope=scope,
        )

    if isinstance(text, dict):
        raw_action = text.get("action")
        if not isinstance(raw_action, str) or raw_action.strip().lower() not in ("allow", "deny"):
            raise ValueError(f"Invalid rule action: {raw_action!r}")
        action: Action = "allow" if raw_action.strip().lower() == "allow" else "deny"

        raw_tool = text.get("tool")
        if not isinstance(raw_tool, str) or not raw_tool.strip():
            raise ValueError(f"Invalid rule tool: {raw_tool!r}")
        tool = normalize_tool(raw_tool)

        raw_pattern = text.get("pattern")
        if raw_pattern is None:
            pattern: str | None = None
        elif isinstance(raw_pattern, str):
            pattern = raw_pattern if raw_pattern != "" else None
        else:
            raise ValueError(f"Invalid rule pattern: {raw_pattern!r}")

        return PermissionRule(action=action, tool=tool, pattern=pattern, scope=scope)

    if not isinstance(text, str):
        raise ValueError(f"Unsupported rule type: {type(text).__name__}")

    raw = text.strip()
    if not raw or not raw.endswith(")"):
        raise ValueError(f"Invalid rule syntax: {text!r}")

    open_idx = raw.find("(")
    if open_idx <= 0:
        raise ValueError(f"Invalid rule syntax: {text!r}")

    action_str = raw[:open_idx].strip().lower()
    if action_str not in ("allow", "deny"):
        raise ValueError(f"Invalid rule action in {text!r}: expected 'Allow' or 'Deny'")
    action = "allow" if action_str == "allow" else "deny"

    inner = raw[open_idx + 1 : -1].strip()
    if not inner:
        raise ValueError(f"Missing tool name in rule: {text!r}")

    tool_open = inner.find("(")
    if tool_open == -1:
        if ")" in inner:
            raise ValueError(f"Unbalanced parentheses in rule: {text!r}")
        tool = normalize_tool(inner)
        return PermissionRule(action=action, tool=tool, pattern=None, scope=scope)

    if not inner.endswith(")"):
        raise ValueError(f"Invalid nested tool pattern in rule: {text!r}")

    tool_part = inner[:tool_open].strip()
    if not tool_part:
        raise ValueError(f"Missing tool name in rule: {text!r}")
    tool = normalize_tool(tool_part)

    pattern_part = inner[tool_open + 1 : -1]
    pattern = pattern_part if pattern_part != "" else None
    return PermissionRule(action=action, tool=tool, pattern=pattern, scope=scope)


def global_permissions_path() -> Path:
    """Return the path to the global permissions JSON file."""
    override = os.environ.get("POS_PERMISSIONS_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "pos" / "permissions.json"


def project_permissions_path(folder: str | Path) -> Path:
    """Return the path to a project's `.pos/permissions.json` file."""
    return Path(folder) / ".pos" / "permissions.json"


def _parse_split_entry(entry: Any, action: Action, scope: Scope) -> PermissionRule | None:
    """Parse an entry from a `{"allow": [...], "deny": [...]}` section."""
    if isinstance(entry, dict):
        merged = dict(entry)
        merged.setdefault("action", action)
        try:
            return parse_rule(merged, scope=scope)
        except ValueError:
            return None
    if isinstance(entry, str):
        stripped = entry.strip()
        if not stripped:
            return None
        lowered = stripped.lower()
        if lowered.startswith(("allow(", "deny(")):
            try:
                return parse_rule(stripped, scope=scope)
            except ValueError:
                return None
        verb = "Allow" if action == "allow" else "Deny"
        try:
            return parse_rule(f"{verb}({stripped})", scope=scope)
        except ValueError:
            return None
    return None


def _load_file(path: Path, scope: Scope) -> list[PermissionRule]:
    """Load rules from a JSON file; returns an empty list if missing or malformed."""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    rules: list[PermissionRule] = []
    if isinstance(data, list):
        for item in data:
            try:
                rules.append(parse_rule(item, scope=scope))
            except ValueError:
                continue
        return rules

    if not isinstance(data, dict):
        return []

    raw_rules = data.get("rules")
    if isinstance(raw_rules, list):
        for item in raw_rules:
            try:
                rules.append(parse_rule(item, scope=scope))
            except ValueError:
                continue

    for action_key in ("allow", "deny"):
        bucket = data.get(action_key)
        if isinstance(bucket, list):
            action: Action = "allow" if action_key == "allow" else "deny"
            for item in bucket:
                parsed = _parse_split_entry(item, action, scope)
                if parsed is not None:
                    rules.append(parsed)

    return rules


def _save_file_atomic(path: Path, rules: list[PermissionRule]) -> None:
    """Atomically write rules to `path` using a temporary file and `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"rules": [r.to_str() for r in rules]}
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            json.dump(payload, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _resolve_scope_path(scope: Scope, folder: str | None) -> Path:
    if scope == "global":
        return global_permissions_path()
    if scope == "project":
        if not folder:
            raise ValueError("`folder` is required when scope='project'")
        return project_permissions_path(folder)
    raise ValueError(f"Invalid scope: {scope!r} (expected 'global' or 'project')")


def list_rules(folder: str | None = None, trusted: bool = False) -> list[PermissionRule]:
    """Return effective rules from global config and (optionally) project config.

    Project `deny` rules are ALWAYS included.
    Project `allow` rules are ONLY included when `trusted=True`.
    """
    with _LOCK:
        rules = _load_file(global_permissions_path(), scope="global")
        if folder:
            project_rules = _load_file(project_permissions_path(folder), scope="project")
            for rule in project_rules:
                if rule.action == "deny" or trusted:
                    rules.append(rule)
        return rules


def add_rule(
    rule_str: str | dict[str, Any] | PermissionRule,
    scope: Scope = "global",
    folder: str | None = None,
) -> PermissionRule:
    """Add a permission rule to the global or project permissions file."""
    path = _resolve_scope_path(scope, folder)
    rule = parse_rule(rule_str, scope=scope)
    with _LOCK:
        existing = _load_file(path, scope=scope)
        if rule not in existing:
            existing.append(rule)
            _save_file_atomic(path, existing)
    return rule


def remove_rule(
    rule_str: str | dict[str, Any] | PermissionRule,
    scope: Scope = "global",
    folder: str | None = None,
) -> bool:
    """Remove a matching permission rule from the global or project file.

    Returns `True` if at least one matching rule was removed, `False` otherwise.
    """
    path = _resolve_scope_path(scope, folder)
    target = parse_rule(rule_str, scope=scope)
    with _LOCK:
        existing = _load_file(path, scope=scope)
        kept = [r for r in existing if r != target]
        if len(kept) == len(existing):
            return False
        _save_file_atomic(path, kept)
        return True


def _normalize_file_target(raw: str) -> str:
    """Normalize a file path argument without leading `/` or `./`."""
    normalized = raw.replace("\\", "/").lstrip("/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _extract_target(tool_name: str, args: dict[str, Any] | None) -> str:
    """Extract the match target string from tool arguments."""
    if not args:
        return ""
    if tool_name in SHELL_TOOLS:
        return str(args.get("command") or "")
    if tool_name in FILE_TOOLS:
        raw = str(args.get("file_path") or args.get("path") or "")
        return _normalize_file_target(raw)
    if tool_name.startswith("mcp__desktop__"):  # rules per app: mcp__desktop__desktop_click(kcalc)
        return str(args.get("app") or "").strip().lower()
    return ""


def _rule_matches(rule: PermissionRule, tool_name: str, target: str) -> bool:
    if rule.tool != tool_name and rule.tool != "*":
        return False
    if not rule.pattern:
        return True
    pattern = rule.pattern
    if tool_name in FILE_TOOLS and pattern.startswith("/"):
        pattern = _normalize_file_target(pattern)
    return fnmatch.fnmatchcase(target, pattern)


def _command_matches(command: str, pattern: str) -> bool:
    if fnmatch.fnmatchcase(command, pattern):
        return True
    # As in Claude Code, `pytest *` covers a bare `pytest` as well.
    return pattern.endswith(" *") and pattern.count("*") == 1 and command == pattern[:-2]


def _evaluate_shell(tool: str, line: str, rules: list[PermissionRule]) -> Decision:
    """evaluate() for a shell command line."""
    spellings: set[str] | None = None
    for rule in rules:
        if rule.action != "deny" or rule.tool not in (tool, "execute", "*"):
            continue
        if not rule.pattern:
            return "deny"
        if spellings is None:
            spellings = shell_split.spellings(line)
        if any(_command_matches(s, rule.pattern) for s in spellings):
            return "deny"

    allows = [r for r in rules if r.action == "allow" and r.tool in (tool, "*")]
    # A rule for everything, or for exactly this line.
    if any(not r.pattern or not r.pattern.strip("*") or r.pattern == line.strip() for r in allows):
        return "allow"
    if not allows:
        return "ask"
    parsed = shell_split.split(line)
    if parsed.plain and parsed.commands and all(
        any(_command_matches(command, r.pattern or "") for r in allows) for command in parsed.commands
    ):
        return "allow"
    return "ask"


def evaluate(
    tool_name: str,
    args: dict[str, Any] | None,
    *,
    folder: str | None = None,
    trusted: bool = False,
) -> Decision:
    """Evaluate a tool call against all effective permission rules.

    Returns:
        - `"deny"` if ANY matching rule denies the call (deny ALWAYS wins).
        - `"allow"` if at least one matching rule allows the call and none deny it.
        - `"ask"` if no rule matches.
    """
    normalized_tool = normalize_tool(tool_name)
    target = _extract_target(normalized_tool, args)
    rules = list_rules(folder=folder, trusted=trusted)
    if normalized_tool in SHELL_TOOLS:
        return _evaluate_shell(normalized_tool, target, rules)

    allowed = False
    for rule in rules:
        if _rule_matches(rule, normalized_tool, target):
            if rule.action == "deny":
                return "deny"
            allowed = True

    return "allow" if allowed else "ask"
