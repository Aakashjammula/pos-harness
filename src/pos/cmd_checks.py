"""What Claude Code works out from a shell command before deciding on it.

- `is_read_only(line, dirs)`: the built-in read-only commands (`ls`, `cat`,
  `grep`, `find`, `git status`...) that run without asking in every mode, on
  paths in the working folders.
- `critical_removal(line, dirs)`: an `rm`/`rmdir` whose target is the
  filesystem root, a top-level folder, the home folder, or a working folder
  or one of its parents. No allow rule and no mode approves these.

Both read text, as Claude Code's checks do: when a command can't be read to
the end, it is not read-only, and the caller asks.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
from pathlib import Path

from pos import shell_split

MAX_LENGTH = 10_000

# Programs that only read, on any arguments (paths are checked separately).
_READERS = frozenset({
    "ls", "find", "cat", "echo", "printf", "pwd", "head", "tail", "grep", "egrep", "fgrep", "rg", "wc", "diff", "stat",
    "du", "df", "cd", "tree", "basename", "dirname", "realpath", "readlink", "nl", "cut", "uniq", "tr",
    "true", "false", "test", "[", "type", "date", "whoami", "id", "uname", "hostname", "cmp", "comm",
    "md5sum", "sha1sum", "sha256sum", "file", "which", "ps", "sort", "jq", "column", "fold",
    "rev", "tac", "seq", "sleep", "expr", "pgrep", "lsof", "free", "uptime", "nproc", "getconf", "locale",
})
# Read-only git subcommands.
_GIT_READERS = frozenset({
    "status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "blame", "describe", "shortlog",
    "grep", "cat-file", "rev-list", "merge-base", "name-rev", "show-ref", "for-each-ref", "whatchanged",
    "count-objects", "check-ignore", "var", "version",
})
# Options that make an otherwise read-only program write, run or open things.
_WRITING_OPTIONS = {
    "find": ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls",
             "-files0-from"),
    "sort": ("-o", "--output", "--compress-program", "--files0-from"),
    "file": ("-m", "--magic-file", "-f", "--files-from", "-C", "--compile"),
    "wc": ("--files0-from",),
    "du": ("--files0-from", "-X", "--exclude-from"),
    "which": ("-i", "--read-alias", "--read-functions"),
    "rg": ("--pre",),
    "tree": ("-o",),
}
# Programs where an unquoted glob could expand into an option such as -delete.
_GLOB_SENSITIVE = frozenset({"find", "sort", "sed", "git", "rg"})
_SPECIAL_VARS = re.compile(r"(^|[\s;&|(])(export\s+|unset\s+|for\s+)?(PATH|IFS|LD_PRELOAD|LD_LIBRARY_PATH|PS4|BASH_ENV|ENV)\b(=|\s|;|$)")


def has_expansion(command: str) -> bool:
    """The shell would substitute something before running `command`: a variable or `$(...)`/backticks
    (unquoted or in double quotes), a brace list `{a,b}`/`{1..3}`, or `~-`/`~+`/`~user`. What a path
    then names isn't known until the shell runs it."""
    out: list[str] = []
    quote = ""
    escaped = False
    for i, ch in enumerate(command):
        if escaped:
            escaped = False
            out.append("x")
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            continue
        if quote == "'":
            quote = "" if ch == "'" else quote
            out.append("x")
            continue
        if quote == '"':
            if ch == '"':
                quote = ""
            elif ch == "`" or (ch == "$" and re.match(r"[\w{(@*#?!$]", command[i + 1:i + 2])):
                return True
            out.append("x")
            continue
        if ch in "'\"":
            quote = ch
            continue
        out.append(ch)
    text = "".join(out)
    return bool(re.search(r"`|\$[\w{(@*#?!$]|\{[^}\s]*(,|\.\.)[^}\s]*\}|(^|[\s=:])~[^/\s;&|)]", text))


def path_values(arg: str) -> list[str]:
    """What an argument could name as a path: itself, the value of `--opt=value`, or a path attached
    to a short option (`-f/etc/x`, `-ft/etc`)."""
    if arg.startswith("--"):
        return [arg.split("=", 1)[1]] if "=" in arg else []
    if arg.startswith("-") and len(arg) > 1:
        m = re.search(r"[/~]|\.\.", arg[2:])
        return [arg[2 + m.start():]] if m else []
    return [arg]


def _unquoted_glob(command: str) -> bool:
    quote = ""
    escaped = False
    for ch in command:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            continue
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "*?[":
            return True
    return False


def _inside(path: str, dirs: list[Path], cwd: Path | None) -> bool:
    if not dirs:
        return True
    raw = os.path.expanduser(path)
    p = Path(raw) if os.path.isabs(raw) else (cwd or dirs[0]) / raw
    try:
        # realpath: a symlink inside the folder that points outside is outside
        resolved = Path(os.path.realpath(p))
    except (OSError, ValueError):
        return False
    for d in dirs:
        try:
            resolved.relative_to(Path(os.path.realpath(d)))
            return True
        except ValueError:
            continue
    return False


def _names_option(arg: str, opt: str) -> bool:
    """`arg` sets `opt`: exactly, with `=value`, attached to a short option (`-ofile`), or as an
    unambiguous-looking abbreviation of a long one (`--compress=sh`; GNU and git accept those)."""
    if arg == opt or arg.startswith(opt + "="):
        return True
    if len(opt) == 2 and opt[0] == "-" and opt[1] != "-":
        return arg.startswith("-") and not arg.startswith("--") and opt[1] in arg[1:]  # also bundled: -ro
    name = arg.split("=", 1)[0]
    return opt.startswith("--") and name.startswith("--") and len(name) >= 3 and opt.startswith(name)


def _git_read_only(words: list[str]) -> bool:
    i = 1
    while i < len(words) and words[i].startswith("-"):
        if words[i].startswith(("-c", "-C", "--exec-path", "--git-dir", "--work-tree", "--config-env")):
            return False  # -c runs programs; another repository runs its hooks
        i += 1
    if i >= len(words):
        return False
    sub, rest = words[i], words[i + 1:]
    if any(a.startswith(("--output", "--ext-diff", "--textconv"))
           or any(_names_option(a, o) for o in ("-o", "-O", "--open-files-in-pager", "--output", "--ext-diff",
                                                "--textconv"))
           for a in rest):
        return False  # -O/--open-files-in-pager runs a program on the matches
    if sub in _GIT_READERS:
        return True
    if sub == "branch":
        return all(a in ("-a", "-r", "-v", "-vv", "--list", "--all", "--remotes", "--show-current") for a in rest)
    if sub == "remote":
        return not rest or rest in (["-v"], ["--verbose"]) or rest[:1] == ["get-url"]
    if sub == "tag":
        return not rest or rest[0] in ("-l", "--list")
    if sub == "config":
        return bool(rest) and rest[0] in ("--get", "--get-all", "--list", "-l", "--get-regexp")
    if sub in ("stash",):
        return rest[:1] in (["list"], ["show"])
    if sub == "reflog":
        return not rest or rest[0] == "show"
    return False


def _command_read_only(command: str, dirs: list[Path], cwd: Path | None) -> bool:
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        return False
    if words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
        return False  # setting variables for the command: not a plain read
    if not words:
        return True
    prog = os.path.basename(words[0])
    args = words[1:]
    if prog in _GLOB_SENSITIVE and _unquoted_glob(command):
        return False
    if prog == "git":
        if not _git_read_only(words):
            return False
    elif prog not in _READERS:
        return False
    for opt in _WRITING_OPTIONS.get(prog, ()):
        if any(_names_option(a, opt) for a in args):
            return False
    if prog == "ps":
        bsd = [a for a in args if not a.startswith("-")]
        if any("e" in a for a in bsd) or (bsd and any(a == "-e" for a in args)):
            return False  # BSD `e` prints every process's environment
    if prog == "uniq" and len([a for a in args if not a.startswith("-") or a == "-"]) > 1:
        return False  # uniq IN OUT writes OUT
    # Paths outside the working folders ask (most programs; echo prints, sleep waits).
    if prog not in ("echo", "printf", "seq", "sleep", "expr", "true", "false"):
        if has_expansion(command):
            return False
        glob_args = _unquoted_glob(command)
        for a in args:
            for value in path_values(a):
                if value and not _inside(value, dirs, cwd):
                    return False  # outside, or a symlink inside the folder that points outside
                if glob_args and any(ch in value for ch in "*?["):
                    base = str(cwd or (dirs[0] if dirs else "."))
                    for match in glob.glob(os.path.join(base, os.path.expanduser(value)))[:500]:
                        if not _inside(match, dirs, cwd):
                            return False  # the glob reaches outside, e.g. through a symlink
    return True


def is_read_only(line: str, dirs: list[str | Path] | None = None, cwd: str | Path | None = None) -> bool:
    """Whether a shell line only reads, inside `dirs` (the working folders)."""
    if not line.strip() or len(line) > MAX_LENGTH:
        return False
    if _SPECIAL_VARS.search(line):
        return False
    folders = [Path(d) for d in (dirs or [])]
    here = Path(cwd) if cwd else (folders[0] if folders else None)
    parsed = shell_split.split(line)
    if not parsed.plain or not parsed.commands:
        return False
    has_cd = False
    has_git = False
    for command in parsed.commands:
        try:
            first = os.path.basename(shlex.split(command)[0]) if command.strip() else ""
        except (ValueError, IndexError):
            return False
        if first == "cd":
            try:
                cd_words = shlex.split(command)
            except ValueError:
                return False
            if len(cd_words) > 2 or has_expansion(command) or (len(cd_words) == 2 and cd_words[1].startswith("-")):
                return False  # cd -, cd -P, cd a b: where it ends up isn't plain
            target = cd_words[1] if len(cd_words) == 2 else "~"
            if not _inside(target, folders, here):
                return False
            if os.path.normpath(target) not in (".", ""):
                has_cd = True
            raw = os.path.expanduser(target)
            here = Path(os.path.realpath(raw if os.path.isabs(raw) else (here or Path(".")) / raw))
            continue
        has_git = has_git or first == "git"
        if not _command_read_only(command, folders, here):
            return False
    return not (has_cd and has_git)  # git in another folder runs that folder's hooks


_RM = re.compile(r"(?:^|[\s;&|(`{])(?:sudo\s+)?(?:[^\s;&|(`{]*/)?\\*(rm|rmdir)\s+([^;&|\n`)]*)")


def critical_removal(line: str, dirs: list[str | Path] | None = None, home: str | None = None) -> str:
    """The critical path an `rm`/`rmdir` in `line` would remove, or ""."""
    home_dir = os.path.normpath(home or os.path.expanduser("~"))
    folders = [os.path.normpath(str(d)) for d in (dirs or [])]
    parents: set[str] = set()
    for d in folders:
        p = d
        while True:
            parents.add(p)
            up = os.path.dirname(p)
            if up == p:
                break
            p = up
    unquoted = line.replace('"', "").replace("'", "")  # "rm" -rf / and r''m -rf / are rm too
    plain = unquoted.replace("\\", "")  # and so is r\m
    variants = dict.fromkeys((line, unquoted, plain))
    for m in [m for v in variants for m in _RM.finditer(v)]:
        try:
            targets = [t for t in shlex.split(m.group(2), posix=True) if not t.startswith("-")]
        except ValueError:
            targets = m.group(2).split()
        recursive = bool(re.search(r"(^|\s)-\w*[rR]|--recursive", m.group(2)))
        for raw in targets:
            if re.fullmatch(r"\\+", raw):
                return raw
            if re.match(r'^"?\$(\{?\w+\}?)"?/\*?$', raw) or re.match(r'^"?\$\{?[\w@*]+\}?"?/\*', raw):
                if ":?" not in raw:
                    return raw  # empty variable: a removal from the root
            if raw.startswith("$(") and recursive:
                return raw
            expanded = raw.replace("${HOME}", home_dir).replace("$HOME", home_dir)
            if expanded == "~" or expanded.startswith("~/"):
                expanded = home_dir + expanded[1:]
            stripped = re.sub(r"\$\([^)]*\)$", "", expanded)
            g = re.fullmatch(r"(.*?)(/\*+)+", stripped)  # dir/*, dir/**, /*
            glob_parent = (g.group(1) or "/") if g else None
            target = os.path.normpath(glob_parent if glob_parent is not None else stripped) if stripped else ""
            if not target:
                continue
            if not os.path.isabs(target):
                if not folders:
                    continue
                target = os.path.normpath(os.path.join(folders[0], target))  # rm -rf . / .. / ./*
            if target == "/" or os.path.dirname(target) == "/" or target == home_dir or target in parents:
                return raw
    return ""
