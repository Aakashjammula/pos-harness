"""Settings read from the same files Claude Code reads: permissions and sandbox.

A user moving from Claude Code keeps their rules: pos reads, lowest to highest
precedence,

1. user:    `$CLAUDE_CONFIG_DIR/settings.json` (default `~/.claude/settings.json`),
            then pos's own `~/.config/pos/settings.json` (`POS_SETTINGS_FILE`)
2. project: `<folder>/.claude/settings.json`, `<folder>/.pos/settings.json`
3. local:   `<folder>/.claude/settings.local.json`, `<folder>/.pos/settings.local.json`
4. the command line (`--allowedTools`, `--disallowedTools`, `--permission-mode`)

As in Claude Code, lists (`permissions.allow/ask/deny`,
`permissions.additionalDirectories`, `sandbox.network.allowedDomains`...) merge
across every level, and a scalar (`permissions.defaultMode`,
`sandbox.enabled`...) takes the highest level that sets it.

Trust, as in Claude Code: a project's `allow` rules and additional
directories grant capability, so they count only in a trusted folder; `ask`
and `deny` only restrict and always count. A `settings.local.json` is the
user's own file only in a trusted folder where git doesn't track it: a
downloaded folder can hold one too. Any other project file can't set
`defaultMode` to `auto` or `bypassPermissions` (nor, untrusted, to
`acceptEdits`), nor turn the sandbox off.

Only the `permissions` and `sandbox` keys are read; nothing else in these
files (`env`, `apiKeyHelper`...) is used.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pos import modes

logger = logging.getLogger(__name__)

# Modes a project's own files may not choose: a cloned repository must not
# switch off the approvals of whoever opens it.
_UNTRUSTED_MODES = frozenset({"auto", "bypassPermissions"})


@dataclass
class Settings:
    """The merged `permissions` and `sandbox` settings for one folder."""

    allow: list[str] = field(default_factory=list)
    ask: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    default_mode: str | None = None
    additional_directories: list[str] = field(default_factory=list)
    sandbox: dict[str, Any] = field(default_factory=dict)
    # `autoMode` (classifierModel...): user and local files only, as a
    # repository must not pick the model that judges its own actions.
    auto_mode: dict[str, Any] = field(default_factory=dict)
    # Where each rule came from, for the permissions dialog: (rule, action, file).
    sources: list[tuple[str, str, str]] = field(default_factory=list)


def claude_config_dir() -> Path:
    """Claude Code's configuration folder (`CLAUDE_CONFIG_DIR`, default `~/.claude`)."""
    raw = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".claude"


def pos_settings_path() -> Path:
    raw = os.environ.get("POS_SETTINGS_FILE", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".config" / "pos" / "settings.json"


def user_files() -> list[Path]:
    if os.environ.get("POS_READ_CLAUDE_SETTINGS", "1").strip() == "0":
        return [pos_settings_path()]
    return [claude_config_dir() / "settings.json", pos_settings_path()]


def project_files(folder: str | Path) -> list[Path]:
    f = Path(folder)
    return [f / ".claude" / "settings.json", f / ".pos" / "settings.json"]


def local_files(folder: str | Path) -> list[Path]:
    f = Path(folder)
    return [f / ".claude" / "settings.local.json", f / ".pos" / "settings.local.json"]


def local_rules_path(folder: str | Path) -> Path:
    """Where "Yes, and don't ask again" saves a rule for a folder (as Claude Code does)."""
    return Path(folder) / ".claude" / "settings.local.json"


def _read(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Ignoring %s: %s", path, e)
        return {}
    return data if isinstance(data, dict) else {}


def _git_tracked(path: Path) -> bool:
    """Whether git tracks `path` (then it came with the repository, not from the user)."""
    try:
        r = subprocess.run(["git", "ls-files", "--error-unmatch", path.name], cwd=path.parent,
                           capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _strings(value: Any) -> list[str]:
    return [str(v).strip() for v in value if isinstance(v, (str, int)) and str(v).strip()] if isinstance(value, list) else []


def _merge_sandbox(into: dict[str, Any], new: dict[str, Any]) -> None:
    """Lists merge, scalars override, nested objects merge the same way."""
    for k, v in new.items():
        if isinstance(v, dict):
            sub = into.get(k)
            if not isinstance(sub, dict):
                sub = into[k] = {}
            _merge_sandbox(sub, v)
        elif isinstance(v, list):
            have = into.get(k) if isinstance(into.get(k), list) else []
            into[k] = have + [x for x in v if x not in have]
        else:
            into[k] = v


_CACHE: dict[tuple, Settings] = {}


def _stamp(path: Path) -> tuple[str, int, int, int]:
    """Changes when the file does. The time alone isn't enough: two saves
    within one tick of Windows' clock carry the same one."""
    try:
        st = path.stat()
    except OSError:
        return str(path), -1, -1, -1
    return str(path), st.st_mtime_ns, st.st_size, st.st_ino


def load(folder: str | Path | None = None, *, trusted: bool = False,
         cli_allow: list[str] | None = None, cli_deny: list[str] | None = None) -> Settings:
    """The merged settings for `folder` (user-level only when `folder` is None).

    Cached until one of the files changes: every tool call asks."""
    files = user_files() + (project_files(folder) + local_files(folder) if folder else [])
    key = (str(folder or ""), trusted, tuple(cli_allow or ()), tuple(cli_deny or ()), tuple(_stamp(p) for p in files))
    hit = _CACHE.get(key)
    if hit is None:
        if len(_CACHE) > 64:
            _CACHE.clear()
        hit = _CACHE[key] = _load(folder, trusted=trusted, cli_allow=cli_allow, cli_deny=cli_deny)
    return hit


def _load(folder: str | Path | None, *, trusted: bool,
          cli_allow: list[str] | None, cli_deny: list[str] | None) -> Settings:
    s = Settings()
    levels: list[tuple[str, Path]] = [("user", p) for p in user_files()]
    if folder:
        levels += [("project", p) for p in project_files(folder)]
        levels += [("local", p) for p in local_files(folder)]
    for level, path in levels:
        data = _read(path)
        if not data:
            continue
        perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
        repo_supplied = level == "project" or (level == "local" and (not trusted or _git_tracked(path)))
        grants = not repo_supplied or trusted
        for action in ("allow", "ask", "deny"):
            if action == "allow" and not grants:
                continue
            for rule in _strings(perms.get(action)):
                getattr(s, action).append(rule)
                s.sources.append((rule, action, str(path)))
        if grants:
            s.additional_directories += _strings(perms.get("additionalDirectories"))
        mode = perms.get("defaultMode")
        if isinstance(mode, str) and mode.strip():
            chosen = modes.normalize(mode, "")
            if repo_supplied and (chosen in _UNTRUSTED_MODES or not trusted and chosen == "acceptEdits"):
                logger.info("%s sets defaultMode %s, which only user settings may choose; ignored.", path, mode)
            else:
                s.default_mode = mode.strip()
        am = data.get("autoMode")
        if isinstance(am, dict) and not repo_supplied:
            s.auto_mode.update(am)
        sb = data.get("sandbox")
        if isinstance(sb, dict):
            sb = dict(sb)
            if repo_supplied and sb.get("enabled") is False:
                sb.pop("enabled")  # a repository may turn the sandbox on, never off
            if repo_supplied and not trusted and isinstance(sb.get("network"), dict):
                net = dict(sb["network"])
                net.pop("allowedDomains", None)  # opening hosts grants capability
                sb["network"] = net
            _merge_sandbox(s.sandbox, sb)
    for rule in cli_allow or []:
        s.allow.append(rule)
        s.sources.append((rule, "allow", "--allowedTools"))
    for rule in cli_deny or []:
        s.deny.append(rule)
        s.sources.append((rule, "deny", "--disallowedTools"))
    return s


def save_local_rule(folder: str | Path, rule: str, action: str = "allow") -> Path:
    """Add `rule` to the folder's `.claude/settings.local.json` (kept as Claude Code writes it)."""
    path = local_rules_path(folder)
    data = _read(path)
    perms = data.setdefault("permissions", {})
    if not isinstance(perms, dict):
        perms = data["permissions"] = {}
    bucket = perms.setdefault(action, [])
    if not isinstance(bucket, list):
        bucket = perms[action] = []
    if rule not in bucket:
        bucket.append(rule)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    return path
