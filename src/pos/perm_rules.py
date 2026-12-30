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
import posixpath
import re
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pos import shell_split

Action = Literal["allow", "ask", "deny"]
Decision = Literal["allow", "deny", "ask"]
Scope = Literal["global", "project", "user", "local", "cli"]
_ACTIONS = ("allow", "ask", "deny")

TOOL_ALIASES: dict[str, str] = {
    "bash": "execute",
    "shell": "execute",
    "read": "read_file",
    "edit": "edit_file",
    "write": "write_file",
    "multiedit": "edit_file",
    "notebookedit": "edit_file",
}

# Claude Code's tool names that stand for groups of pos tools.
WEBFETCH = "WebFetch"
WEBSEARCH = "WebSearch"
_CLAUDE_GROUPS = {"webfetch": WEBFETCH, "websearch": WEBSEARCH}
# Tools that fetch a URL the model chooses, and the argument holding it.
FETCH_ARGS = {"browser_navigate": "url", "web_url_read": "url", "tavily_extract": "urls", "desktop_open": "url"}
SEARCH_TOOLS = frozenset({"searxng_web_search", "tavily_search", "web_search"})
# What a rule on Claude Code's Read and Edit tools also covers here.
_READ_FAMILY = frozenset({"read_file", "ls", "glob", "grep"})
_EDIT_FAMILY = frozenset({"edit_file", "write_file"})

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
    low = cleaned.lower()
    return _CLAUDE_GROUPS.get(low) or TOOL_ALIASES.get(low, cleaned)


@dataclass(frozen=True)
class PermissionRule:
    """A single parsed permission rule."""

    action: Action
    tool: str
    pattern: str | None = None
    scope: Scope = field(default="global", compare=False)
    # "claude": written as in Claude Code's settings (`*` stays inside one
    # path segment, `**` crosses them); "pos": the older pos files (`*` crosses).
    syntax: str = field(default="pos", compare=False)

    def to_str(self) -> str:
        """Format as a pos rule, e.g. `Allow(execute(pytest *))`."""
        verb = self.action.capitalize()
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
        if not isinstance(raw_action, str) or raw_action.strip().lower() not in _ACTIONS:
            raise ValueError(f"Invalid rule action: {raw_action!r}")
        action: Action = raw_action.strip().lower()  # type: ignore[assignment]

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
    if action_str not in _ACTIONS:
        raise ValueError(f"Invalid rule action in {text!r}: expected 'Allow', 'Ask' or 'Deny'")
    action = action_str  # type: ignore[assignment]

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
        if lowered.startswith(("allow(", "ask(", "deny(")):
            try:
                return parse_rule(stripped, scope=scope)
            except ValueError:
                return None
        verb = action.capitalize()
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

    for action_key in _ACTIONS:
        bucket = data.get(action_key)
        if isinstance(bucket, list):
            action: Action = action_key  # type: ignore[assignment]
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
                if rule.action != "allow" or trusted:
                    rules.append(rule)
        rules += settings_rules(folder, trusted)
        return rules


# Rules given for this process on the command line (`--allowedTools`,
# `--disallowedTools`), as Claude Code's flags.
_SESSION: dict[str, list[str]] = {"allow": [], "deny": []}


def set_session_rules(allow: list[str] | None = None, deny: list[str] | None = None) -> None:
    """Rules from the command line, for every agent this process builds."""
    _SESSION["allow"] = _split_tool_list(allow or [])
    _SESSION["deny"] = _split_tool_list(deny or [])


def _split_tool_list(items: list[str]) -> list[str]:
    """`--allowedTools "Bash(git *) Edit"` holds several rules, split on spaces or
    commas outside parentheses."""
    out: list[str] = []
    for item in items:
        depth, buf = 0, ""
        for ch in item:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            if ch in " ," and depth == 0:
                if buf.strip():
                    out.append(buf.strip())
                buf = ""
            else:
                buf += ch
        if buf.strip():
            out.append(buf.strip())
    return out


def settings_rules(folder: str | None, trusted: bool) -> list[PermissionRule]:
    """Rules from the files Claude Code reads (settings_files.py) and the command line."""
    from pos import settings_files

    s = settings_files.load(folder, trusted=trusted, cli_allow=_SESSION["allow"], cli_deny=_SESSION["deny"])
    out: list[PermissionRule] = []
    for rule, action, source in s.sources:
        scope: Scope = "cli" if source.startswith("--") else "user"
        parsed = _parse_split_entry(rule, action, scope)  # type: ignore[arg-type]
        if parsed is not None:
            out.append(PermissionRule(parsed.action, parsed.tool, parsed.pattern, scope=scope, syntax="claude"))
    return out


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
    if not normalized:
        return ""
    norm = posixpath.normpath(normalized)
    return "" if norm == "." else norm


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


def fetch_urls(tool_name: str, args: dict[str, Any] | None) -> list[str] | None:
    """The URLs a fetching tool will request, or None if `tool_name` isn't one."""
    if not tool_name.startswith("mcp__"):
        return None
    arg = FETCH_ARGS.get(tool_name.split("__", 2)[-1])
    if arg is None:
        return None
    value = (args or {}).get(arg)
    if tool_name.endswith("desktop_open") and not value:
        return None  # an app, not a page
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value] if isinstance(value, (list, tuple)) else []


def url_host(url: str) -> str:
    from urllib.parse import urlsplit

    try:
        return (urlsplit(url.strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_search_tool(tool_name: str) -> bool:
    return tool_name.startswith("mcp__") and tool_name.split("__", 2)[-1] in SEARCH_TOOLS


def domain_matches(pattern: str, host: str) -> bool:
    """`WebFetch(domain:...)` matching, as Claude Code: `*` alone is every host,
    a leading `*.` any subdomain (not the domain itself), any other `*` one label."""
    pat = pattern.strip().lower().rstrip(".")
    host = host.lower().rstrip(".")
    if not host:
        return False
    if pat == "*":
        return True
    if pat.startswith("*."):
        return host.endswith(pat[1:])
    pl, hl = pat.split("."), host.split(".")
    return len(pl) == len(hl) and all(fnmatch.fnmatchcase(h, p) for p, h in zip(pl, hl))


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Claude Code's path globs: `**` crosses folders, `*` and `?` stay in one."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    # A plain folder name covers what is inside it; `dir/*` covers one level.
    last = pattern.rsplit("/", 1)[-1]
    return re.compile(out if "*" in last or "?" in last else out + "(?:/.*)?")


def _rule_forms(path: str, action: str) -> list[str]:
    """How an absolute path may be written in a rule. On Windows `C:\\x` is also
    `/c/x`, and for a deny or ask rule `/x`, which names no drive."""
    drive, rest = os.path.splitdrive(path)
    forms = [path.replace(os.sep, "/")]
    if drive:
        rest = rest.replace(os.sep, "/")
        forms += [f"/{drive[0].lower()}{rest}"] if drive.endswith(":") else []
        forms += [rest] if action != "allow" else []
    return forms


def path_matches(pattern: str, rel: str, folder: str | None, action: str = "deny") -> bool:
    """Whether a Read/Edit rule's path covers `rel` (a path inside `folder`).

    `//x` is an absolute path, `~/x` is in the home folder, `/x` and `./x` are
    from the folder's top, and a pattern with no `/` matches at any depth (as
    in .gitignore).

    Through a symlink, as Claude Code: an allow rule must cover both the path
    asked for and the file it leads to; a deny or ask rule covers either."""
    raw = rel.replace("\\", "/")
    is_abs_host = raw.startswith("/") or raw == "~" or raw.startswith("~/") or os.path.isabs(raw)
    norm_rel = _normalize_file_target(raw)
    host = os.path.normpath(os.path.expanduser(raw)) if is_abs_host else None
    # The path asked for, as an absolute path: in the folder, or (for an absolute path) on the host.
    asked = [os.path.normpath(os.path.join(folder or "/", norm_rel))] + ([host] if host else [])
    # Where it leads: absolute, and also spelled through the folder's own name.
    led: list[str] = []
    if folder:
        bases = list(dict.fromkeys((os.path.normpath(folder), os.path.realpath(folder))))
        for real in dict.fromkeys(os.path.realpath(p) for p in asked):
            led.append(real)
            if real == bases[-1] or real.startswith(bases[-1] + os.sep):
                led.append(os.path.normpath(os.path.join(bases[0], os.path.relpath(real, bases[-1]))))

    def relative(paths: list[str]) -> list[str]:
        out = []
        for path in paths:
            for base in dict.fromkeys((os.path.normpath(folder), os.path.realpath(folder))) if folder else ():
                if path.startswith(base + os.sep):
                    out.append(os.path.relpath(path, base).replace(os.sep, "/"))
        return out

    if pattern.startswith("//") or pattern.startswith("~/") or pattern == "~":
        base = os.path.expanduser(pattern[1:] if pattern.startswith("//") else pattern)
        regex = _glob_regex(base.replace(os.sep, "/"))
        asked_forms = [f for p in asked for f in _rule_forms(p, action)]
        led_forms = [f for p in led for f in _rule_forms(p, action)]
    else:
        if pattern.startswith("./"):
            pattern = pattern[2:]
        elif pattern.startswith("/"):
            pattern = pattern[1:]
        elif "/" not in pattern.rstrip("/"):
            pattern = "**/" + pattern
        regex = _glob_regex(pattern.rstrip("/") or "**")
        asked_forms = [norm_rel] + relative([host] if host else []) + relative(
            [os.path.realpath(host)] if host else [])
        led_forms = relative(led)
    hit_asked = any(regex.fullmatch(f) for f in asked_forms)
    hit_led = any(regex.fullmatch(f) for f in led_forms)
    if action == "allow" and folder:
        return hit_asked and hit_led
    return hit_asked or hit_led


def _tool_covers(rule_tool: str, tool_name: str, action: str) -> bool:
    if rule_tool == tool_name:
        return True
    if rule_tool == "read_file":
        return tool_name in _READ_FAMILY
    if rule_tool == "edit_file":
        return tool_name in _EDIT_FAMILY or (action != "allow" and tool_name == "delete")
    if rule_tool == WEBFETCH:
        return fetch_urls(tool_name, {"url": "x", "urls": ["x"]}) is not None
    if rule_tool == WEBSEARCH:
        return is_search_tool(tool_name)
    if "*" in rule_tool:
        if action == "allow":
            # Allow globs need a fixed server, as Claude Code: mcp__github__get_*.
            m = re.match(r"mcp__([^*_][^*]*?)__", rule_tool)
            if not m:
                return False
        return fnmatch.fnmatchcase(tool_name, rule_tool)
    if rule_tool.startswith("mcp__") and rule_tool.count("__") == 1:
        return tool_name.startswith(rule_tool + "__")  # a whole server: mcp__github
    return False


def _claude_command_matches(command: str, pattern: str) -> bool:
    """A Bash rule as Claude Code reads it: `*` is any text, `:*` at the end
    is ` *`, and a lone trailing ` *` also covers the bare command."""
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    if re.fullmatch(regex, command, re.S):
        return True
    return pattern.endswith(" *") and pattern.count("*") == 1 and command == pattern[:-2]


def _rule_matches(rule: PermissionRule, tool_name: str, target: str, args: dict[str, Any] | None = None,
                  folder: str | None = None) -> bool:
    if rule.tool != "*" and not _tool_covers(rule.tool, tool_name, rule.action):
        return False
    if rule.tool == "*" and rule.action == "allow" and rule.syntax == "claude":
        return False  # Claude Code skips an unanchored allow-everything glob
    if not rule.pattern:
        return True
    pattern = rule.pattern
    if rule.tool == WEBFETCH:
        if not pattern.lower().startswith("domain:"):
            return False
        urls = fetch_urls(tool_name, args) or []
        return bool(urls) and all(domain_matches(pattern[7:], url_host(u)) for u in urls)
    if tool_name in FILE_TOOLS or tool_name == "delete":
        if rule.syntax == "claude":
            raw = str((args or {}).get("file_path") or (args or {}).get("path") or "")
            return path_matches(pattern, raw or target, folder, rule.action)
        if pattern.startswith("/"):
            pattern = _normalize_file_target(pattern)
    return fnmatch.fnmatchcase(target, pattern)


def _command_matches(command: str, pattern: str, syntax: str = "pos") -> bool:
    if syntax == "claude":
        return _claude_command_matches(command, pattern)
    if fnmatch.fnmatchcase(command, pattern):
        return True
    # As in Claude Code, `pytest *` covers a bare `pytest` as well.
    return pattern.endswith(" *") and pattern.count("*") == 1 and command == pattern[:-2]


def _shell_restricts(tool: str, line: str, rules: list[PermissionRule], action: str) -> bool:
    """Whether a deny or ask rule matches any command in the line."""
    spellings: set[str] | None = None
    for rule in rules:
        if rule.action != action or rule.tool not in (tool, "execute", "*"):
            continue
        if not rule.pattern:
            return True
        if spellings is None:
            spellings = shell_split.spellings(line)
        if any(_command_matches(s, rule.pattern, rule.syntax) for s in spellings):
            return True
    return False


# Common shell commands that read file contents: `Deny(Read(...))` / `Ask(Read(...))`
# rules also apply when these commands (or `< file` redirections) name a matching path.
_SHELL_READ_CMDS: frozenset[str] = frozenset({
    "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "less", "more", "nl", "cut", "sort", "uniq", "wc",
    "sed", "awk", "gawk", "mawk", "nawk", "jq", "diff", "cmp", "comm", "tac", "rev", "fold", "column",
    "base64", "xxd", "od", "hexdump", "strings", "file", "stat", "md5sum", "sha1sum", "sha256sum", "source", ".", "dd",
})


# git subcommands that show what is in the files they name.
_GIT_SHOWS = frozenset({"show", "diff", "log", "blame", "annotate", "grep", "cat-file", "whatchanged", "archive"})


def _shell_read_rule_match(line: str, rules: list[PermissionRule], folder: str | None, action: str) -> bool:
    """Whether a `Read(...)` deny/ask rule matches a file read by a common shell command or `< file`."""
    from pos import cmd_checks

    read_rules = [r for r in rules if r.action == action and r.tool == "read_file" and r.pattern]
    if not read_rules:
        return False
    root = Path(folder) if folder else None
    places = cmd_checks.folders_of(line, [root] if root else [], root)

    def one(path: str) -> bool:
        # A folder stands for what is in it: grep -r x secrets/
        spellings = [path, os.path.join(path, "_")] if os.path.isdir(path) else [path]
        for spelled in spellings:
            if root is not None:
                for base in (os.path.normpath(root), os.path.realpath(root)):
                    if spelled.startswith(base + os.sep):
                        spelled = os.path.relpath(spelled, base)
                        break
            if any(_rule_matches(r, "read_file", _normalize_file_target(spelled), {"file_path": spelled}, folder)
                   for r in read_rules):
                return True
        return False

    def hits(value: str, globbed: bool) -> bool:
        for place in {*places, root}:  # git's HEAD:path starts at the top
            full = os.path.normpath(os.path.join(place or ".", os.path.expanduser(value)))
            if one(full):
                return True
            if globbed and any(ch in value for ch in "*?["):
                matches = cmd_checks.glob_matches(value, place or ".")
                if matches is None or any(one(os.path.normpath(m)) for m in matches):
                    return True
        return False

    if any(hits(target, True) for target in cmd_checks.input_redirections(line)):
        return True
    for prog, args, globbed in cmd_checks.programs(line):
        if prog == "git":
            if not args or args[0] not in _GIT_SHOWS:
                continue
            args = args[1:]
        elif prog in ("cp", "mv"):
            args = args[:-1]  # the last one is written
        elif prog not in _SHELL_READ_CMDS:
            continue
        if any(hits(v, globbed) for v in cmd_checks.named_paths(prog, args)):
            return True
    return False


def _decide_shell(tool: str, line: str, rules: list[PermissionRule], folder: str | None = None) -> Decision | None:
    """decide() for a shell command line: deny, then ask, then allow."""
    if _shell_restricts(tool, line, rules, "deny") or _shell_read_rule_match(line, rules, folder, "deny"):
        return "deny"
    if _shell_restricts(tool, line, rules, "ask") or _shell_read_rule_match(line, rules, folder, "ask"):
        return "ask"
    allows = [r for r in rules if r.action == "allow" and r.tool in (tool, "*")
              and not (r.tool == "*" and r.syntax == "claude")]
    # A rule for everything, or for exactly this line.
    if any(not r.pattern or not r.pattern.strip("*") or r.pattern == line.strip() for r in allows):
        return "allow"
    if not allows:
        return None
    parsed = shell_split.split(line)
    if parsed.plain and parsed.commands and all(
        any(_command_matches(command, r.pattern or "", r.syntax) for r in allows) for command in parsed.commands
    ):
        return "allow"
    return None


def _evaluate_shell(tool: str, line: str, rules: list[PermissionRule]) -> Decision:
    return _decide_shell(tool, line, rules) or "ask"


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
    return decide(tool_name, args, folder=folder, trusted=trusted) or "ask"


def decide(
    tool_name: str,
    args: dict[str, Any] | None,
    *,
    folder: str | None = None,
    trusted: bool = False,
) -> Decision | None:
    """The rules' verdict on a call, as Claude Code orders them: any matching
    `deny` wins, then any `ask`, then any `allow`; None when no rule matches."""
    normalized_tool = normalize_tool(tool_name)
    target = _extract_target(normalized_tool, args)
    rules = list_rules(folder=folder, trusted=trusted)
    if normalized_tool in SHELL_TOOLS:
        return _decide_shell(normalized_tool, target, rules, folder)
    found: set[str] = set()
    for rule in rules:
        if _rule_matches(rule, normalized_tool, target, args, folder):
            found.add(rule.action)
    for action in ("deny", "ask", "allow"):
        if action in found:
            return action  # type: ignore[return-value]
    return None


def allowed_domains(folder: str | None = None, trusted: bool = False) -> tuple[list[str], list[str]]:
    """The hosts `WebFetch(domain:...)` rules allow and deny: Claude Code adds
    them to the sandbox's network lists."""
    allow: list[str] = []
    deny: list[str] = []
    for rule in list_rules(folder=folder, trusted=trusted):
        if rule.tool == WEBFETCH and rule.pattern and rule.pattern.lower().startswith("domain:"):
            (deny if rule.action == "deny" else allow if rule.action == "allow" else []).append(rule.pattern[7:].strip())
    return allow, deny
