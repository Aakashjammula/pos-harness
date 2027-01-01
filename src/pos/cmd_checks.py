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
import itertools
import os
import re
import shlex
from pathlib import Path

from pos import guards, shell_split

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
    "rg": ("--pre", "--hostname-bin"),
    "tree": ("-o",),
}
# Options that follow symbolic links met while walking a folder: a link inside
# the folder that points outside would be read through.
_FOLLOWING_OPTIONS = {
    "find": ("-L", "-follow"),
    "grep": ("-R", "--dereference-recursive"),
    "egrep": ("-R", "--dereference-recursive"),
    "fgrep": ("-R", "--dereference-recursive"),
    "rg": ("-L", "--follow"),
    "tree": ("-l",),
    "du": ("-L", "--dereference"),
}
# git options before the subcommand that take no value and only change output
# or pathspec reading. Any other (--namespace X, --attr-source X, -C dir, -c
# key=value...) is not read-only: one taking a value would also make the next
# word look like the subcommand.
_GIT_PLAIN_GLOBALS = frozenset({
    "--no-pager", "-p", "--paginate", "-P", "--no-replace-objects", "--literal-pathspecs", "--glob-pathspecs",
    "--noglob-pathspecs", "--icase-pathspecs", "--no-optional-locks", "--no-advice",
})
# How many glob matches are looked at; more than that and the line asks.
GLOB_LIMIT = 500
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
    """What an argument could name as a path: itself, the value of `--opt=value`, or a value attached
    to a short option. Which letters of `-fpasswd_link` or `-ft.git` are flags isn't known without
    knowing the program, so every tail after the first letter counts (`passwd_link`, `t.git`,
    `.git`...): a wrong guess only costs a question."""
    if arg.startswith("--"):
        return [arg.split("=", 1)[1]] if "=" in arg else []
    if arg.startswith("-") and len(arg) > 1:
        return [arg[k:] for k in range(2, len(arg))]
    return [arg]


def glob_matches(pattern: str, base: str | Path) -> list[str] | None:
    """What an unquoted glob names, from `base`; None when there are too many to check (ask then)."""
    full = os.path.join(str(base), os.path.expanduser(pattern))
    matches = list(itertools.islice(glob.iglob(full, recursive="**" in pattern), GLOB_LIMIT + 1))
    return None if len(matches) > GLOB_LIMIT else matches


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
        if words[i] not in _GIT_PLAIN_GLOBALS:
            return False  # -c runs programs, -C runs another repository's hooks, --namespace X moves the subcommand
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


def _is_secret_target(value: str, dirs: list[Path], cwd: Path | None) -> bool:
    """Whether `value` (as written, or where a symlink leads) names a secret file or credentials folder."""
    if not value:
        return False
    if guards.is_secret_path(value):
        return True
    raw = os.path.expanduser(value)
    base = cwd or (dirs[0] if dirs else Path("."))
    p = Path(raw) if os.path.isabs(raw) else base / raw
    try:
        resolved = Path(os.path.realpath(p))
    except (OSError, ValueError):
        return False
    return guards.is_secret_path(str(resolved)) or guards.in_private_pos_dir(resolved)


_INPUT_REDIR = re.compile(r"(?<![<>])<\s*(?!<|&)(?:'([^']+)'|\"([^\"]+)\"|([^\s;&|<>()]+))")


_REDIR = re.compile(r"(?<!<)(?:<|&?>>?\|?)\s*(?![<>&(])(?:'([^']+)'|\"([^\"]+)\"|([^\s;&|<>()]+))")


def redirections(line: str) -> list[str]:
    """File targets of every redirection in `line`, in and out."""
    return [next(g for g in m.groups() if g is not None) for m in _REDIR.finditer(line)]


def input_redirections(line: str) -> list[str]:
    """File targets of `< file` shell input redirections in `line`."""
    return [next(g for g in m.groups() if g is not None) for m in _INPUT_REDIR.finditer(line)]


# Programs that say things about a file, never what is in it.
_NAMES_ONLY = frozenset({"ls", "test", "[", "stat", "basename", "dirname", "realpath", "readlink", "echo", "printf", "touch"})
_GIT_NAMES_ONLY = frozenset({"status", "check-ignore", "ls-files", "rm"})
# Programs whose first plain word is what to look for, not a file.
_PATTERN_FIRST = frozenset({"grep", "egrep", "fgrep", "rg", "sed", "awk", "gawk", "mawk", "nawk", "jq"})
_NO_VALUE = re.compile(r"-[rnRiIlLwvocHshEFPqzaxu]+|--(recursive|line-number|ignore-case|files-with-matches|count|"
                       r"word-regexp|invert-match|hidden|no-ignore|quiet|only-matching|raw-output|null-input)")
_RUNS_ANOTHER = frozenset({"env", "command", "builtin", "exec", "eval", "nohup", "nice", "ionice", "timeout", "stdbuf",
                           "setsid", "sudo", "doas", "xargs", "find", "watch", "flock", "time", "sh", "bash", "zsh", "dash"})
_INTERPRETER = re.compile(r"python[\d.]*|node|nodejs|bun|deno|perl|ruby|php|[gmn]?awk")


def names_only(prog: str, args: list[str]) -> bool:
    """Whether the program shows nothing of what is in the files it names."""
    if prog == "find":
        return not any(a.startswith(("-exec", "-ok")) for a in args)
    if prog == "git":
        return bool(args) and args[0] in _GIT_NAMES_ONLY
    return prog in _NAMES_ONLY


def file_words(prog: str, args: list[str]) -> list[str]:
    """`args` without the text a search looks for (`grep .env README.md` reads only the README)."""
    if prog not in _PATTERN_FIRST or any(re.match(r"-\w*[ef]|--(regexp|file|expression|from-file)", a) for a in args):
        return args
    for i, a in enumerate(args):
        if not a.startswith("-"):
            return args[:i] + args[i + 1:]
        if not _NO_VALUE.fullmatch(a):
            break  # the next word may be this option's value
    return args


def programs(line: str, _depth: int = 0) -> list[tuple[str, list[str], bool]]:
    """Each program `line` runs, as (name, arguments, has unquoted globs), with those that
    `env`, `timeout`, `xargs` or `sh -c '...'` start for it."""
    out: list[tuple[str, list[str], bool]] = []
    for command in shell_split.split(line).commands:
        try:
            words = shlex.split(command, posix=True)
        except ValueError:
            continue
        while words and (_ASSIGNMENT.fullmatch(words[0]) or words[0] in ("if", "then", "else", "do", "while", "until", "!", "{")):
            words = words[1:]
        if not words:
            continue
        globbed = _unquoted_glob(command)
        prog = os.path.basename(words[0])
        out.append((prog, words[1:], globbed))
        if prog in _RUNS_ANOTHER:
            first = next((i + 1 for i, w in enumerate(words) if w.startswith(("-exec", "-ok"))), len(words)) if prog == "find" else 1
            for i in range(first, min(len(words), 40)):
                if re.search(r"\s", words[i]):
                    if _depth < 4:
                        out += programs(words[i], _depth + 1)
                elif not words[i].startswith("-"):
                    out.append((os.path.basename(words[i]), words[i + 1:], globbed))
    return out


# Exclusion flags whose value is a pattern to skip (not a file to read).
# Note: flags like --exclude-from or --ignore-file READ a file, so they are NOT listed here.
_EXCLUDE_FLAGS = frozenset({
    "--exclude", "--exclude-dir", "--ignore", "--ignore-glob", "--ignore-pattern",
})


def _without_exclude_flags(args: list[str]) -> list[str]:
    """Drop exclusion-pattern flags and their values so `--exclude=.env` or
    `--exclude '.env'` is not mistaken for reading `.env`."""
    out: list[str] = []
    skip_next = False
    for a in args:
        if skip_next:
            skip_next = False
            continue
        if a in _EXCLUDE_FLAGS:
            skip_next = True
            continue
        if "=" in a and a.split("=", 1)[0] in _EXCLUDE_FLAGS:
            continue
        out.append(a)
    return out


def named_paths(prog: str, args: list[str]) -> list[str]:
    """What the arguments could name as files, git's `HEAD:path` and `:(top)path` included."""
    out: list[str] = []
    for a in file_words(prog, _without_exclude_flags(args)):
        for value in path_values(a):
            out.append(value)
            if prog == "git" and ":" in value:
                parts = value.split(":")  # HEAD:path, :0:path, :(top)path
                out += [re.sub(r"^(\([^)]*\)|[/!^]+)", "", ":".join(parts[i:])) for i in range(1, len(parts))]
            elif prog in ("dd", "curl") and "=" in value:
                out.append(value.split("=", 1)[1].lstrip("@"))
    return [v for v in out if v]


def folders_of(line: str, dirs: list[Path], start: Path | None) -> list[Path | None]:
    """Where the commands of `line` could run; the start alone when its `cd`s can't be followed."""
    return list(possible_cwds(shell_split.split(line).commands, dirs, start) or [start])


def reads_secret(line: str, dirs: list[str | Path] | None = None, cwd: str | Path | None = None) -> bool:
    """Whether `line` names a file that holds secrets, in a way that could show or change what is in it."""
    if not line.strip():
        return False
    folders = [Path(d) for d in (dirs or [])]
    here = Path(cwd) if cwd else (folders[0] if folders else None)
    places = folders_of(line, folders, here)

    def secret(value: str, globbed: bool) -> bool:
        if any(_is_secret_target(value, folders, c) for c in places):
            return True
        if globbed and any(ch in value for ch in "*?["):
            for c in places:
                matches = glob_matches(value, c or ".")
                if matches is None or any(_is_secret_target(m, folders, c) for m in matches):
                    return True
        return False

    if any(secret(target, True) for target in redirections(line)):
        return True
    found = programs(line)
    piped_on = any(prog == "xargs" for prog, _, _ in found)  # names found are then read
    for prog, args, globbed in found:
        if names_only(prog, args) and not piped_on:
            continue
        if any(secret(v, globbed) for v in named_paths(prog, args)):
            return True
        if prog in _RUNS_ANOTHER or _INTERPRETER.fullmatch(prog):  # python -c "open('.env')"
            pieces = [p for a in args if re.search(r"[\s('\"]", a) for p in re.split(r"[\s'\"`()<>=,;|&{}]+", a)]
            if any(secret(p, False) for p in pieces if p):
                return True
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
    for opt in _WRITING_OPTIONS.get(prog, ()) + _FOLLOWING_OPTIONS.get(prog, ()):
        if any(_names_option(a, opt) for a in args):
            return False
    if prog == "ls" and any(_names_option(a, o) for a in args for o in ("-L", "--dereference")) \
            and any(_names_option(a, o) for a in args for o in ("-R", "--recursive")):
        return False  # ls -RL lists what links lead to
    if prog == "diff" and any(_names_option(a, o) for a in args for o in ("-r", "--recursive")) \
            and "--no-dereference" not in args:
        return False  # diff -r follows links met on the way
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
        shows = not names_only(prog, args)
        if shows and any(_is_secret_target(v, dirs, cwd) for v in named_paths(prog, args)):
            return False
        for a in args:
            for value in path_values(a):
                if value and not _inside(value, dirs, cwd):
                    return False  # outside, or a symlink inside the folder that points outside
                if glob_args and any(ch in value for ch in "*?["):
                    matches = glob_matches(value, cwd or (dirs[0] if dirs else "."))
                    if matches is None:
                        return False
                    for match in matches:
                        if not _inside(match, dirs, cwd) or shows and _is_secret_target(match, dirs, cwd):
                            return False  # the glob reaches outside or into a secret file
    return True


_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=.*")
# Most places a line could be working in before it stops being worth following.
_MAX_CWDS = 16


def possible_cwds(commands: list[str], dirs: list[Path], start: Path | None) -> list[Path] | None:
    """Every folder the commands of one line could run in, following its `cd`s; None when one can't
    be followed (`cd -`, `cd -P x`, `cd a*`, `cd $X`, pushd, a target outside `dirs`).

    Each `cd` is taken from every place reached before it, and the start stays possible: a `cd` in
    `( ... )` doesn't last, and in `cd a || cd ..` either one may be the one that ran."""
    cwds: list[Path] = [Path(os.path.realpath(start))] if start else []
    for command in commands:
        try:
            words = shlex.split(command)
        except ValueError:
            return None
        while words and _ASSIGNMENT.fullmatch(words[0]):
            words = words[1:]
        first = os.path.basename(words[0]) if words else ""
        if first in ("pushd", "popd"):
            return None
        if first != "cd":
            continue
        if (len(words) > 2 or has_expansion(command) or _unquoted_glob(command)
                or (len(words) == 2 and (words[1].startswith("-") or any(ch in words[1] for ch in "*?[")))):
            return None  # cd -, cd -P, cd a b, cd lin*: where it ends up isn't plain
        target = words[1] if len(words) == 2 else "~"
        for here in list(cwds) or [None]:
            if not _inside(target, dirs, here):
                return None
            raw = os.path.expanduser(target)
            new = Path(os.path.realpath(raw if os.path.isabs(raw) else (here or Path(".")) / raw))
            if new not in cwds:
                cwds.append(new)
        if len(cwds) > _MAX_CWDS:
            return None
    return cwds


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
    cwds = possible_cwds(parsed.commands, folders, here)
    if cwds is None:
        return False
    has_cd = len(cwds) > 1
    has_git = False
    for command in parsed.commands:
        try:
            first = os.path.basename(shlex.split(command)[0]) if command.strip() else ""
        except (ValueError, IndexError):
            return False
        if first == "cd":
            continue  # checked by possible_cwds
        has_git = has_git or first == "git"
        # A path is checked from every folder the command could run in.
        if not all(_command_read_only(command, folders, c) for c in (cwds or [None])):
            return False
    return not (has_cd and has_git)  # git in another folder runs that folder's hooks


_RM = re.compile(r"(?:^|[\s;&|(`{])(?:sudo\s+)?(?:[^\s;&|(`{]*/)?\\*(rm|rmdir)\s+([^;&|\n`)]*)")


def _is_top(path: str) -> bool:
    """Whether `path` is the top of a drive: `/`, and on Windows also `\\` and `C:\\`."""
    return bool(path) and os.path.dirname(path) == path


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
    for text, m in [(v, m) for v in variants for m in _RM.finditer(v)]:
        recursive = bool(re.search(r"(^|\s)-\w*[rR]|--recursive", m.group(2)))
        if recursive and text[m.end():m.end() + 1] == "`" and text[:m.end()].count("`") % 2 == 0:
            return "`"  # rm -rf `pwd`: a target only the shell knows
        try:
            targets = [t for t in shlex.split(m.group(2), posix=True) if not t.startswith("-")]
        except ValueError:
            targets = m.group(2).split()
        for raw in targets:
            if re.fullmatch(r"\\+", raw):
                return raw
            if re.match(r'^"?\$(\{?\w+\}?)"?/\*?$', raw) or re.match(r'^"?\$\{?[\w@*]+\}?"?/\*', raw):
                if ":?" not in raw:
                    return raw  # empty variable: a removal from the root
            if raw.startswith("$(") and recursive:
                return raw
            if raw == "~-" or raw.startswith("~-/"):
                return raw  # the previous folder: unknown here
            expanded = raw.replace("${HOME}", home_dir).replace("$HOME", home_dir)
            if folders and (expanded == "~+" or expanded.startswith("~+/")):
                expanded = folders[0] + expanded[2:]  # ~+ is $PWD
            if folders:
                expanded = re.sub(r"\$\{?PWD\}?(?=/|$)", lambda _: folders[0], expanded)
            if expanded == "~" or expanded.startswith("~/"):
                expanded = home_dir + expanded[1:]
            stripped = re.sub(r"\$\([^)]*\)$", "", expanded)
            # dir/*, dir/**, /*, and a bare * or .* (everything in the folder)
            g = re.fullmatch(r"(.*?)(/(\*+|\.\*))+", stripped) or re.fullmatch(r"()(\*+|\.\*)", stripped)
            glob_parent = (g.group(1) or ("/" if stripped.startswith("/") else ".")) if g else None
            target = os.path.normpath(glob_parent if glob_parent is not None else stripped) if stripped else ""
            if not target:
                continue
            if not os.path.isabs(target) and not target.startswith(os.sep):  # Windows: \usr has no drive
                if not folders:
                    continue
                target = os.path.normpath(os.path.join(folders[0], target))  # rm -rf . / .. / ./*
            if _is_top(target) or _is_top(os.path.dirname(target)) or target == home_dir or target in parents:
                return raw
    return ""
