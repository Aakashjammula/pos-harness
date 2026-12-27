"""Finds the separate commands inside one shell command line.

Permission rules name one command (`git push *`), but a line can hold many:
`cd a && git push`, `echo $(git push)`, `sh -c 'git push'`. An allow rule
must cover every one of them, and a deny rule must catch any of them.

This reads the text; it is not a shell. What a script or an alias runs, or a
command built while running (`git $(echo push)`), can't be seen, so rules
are a convenience and the sandbox is the limit. When unsure it says so (`plain` is False), and the caller asks.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field

# Redirections that write nothing: 2>&1, >/dev/null, &>/dev/null.
_HARMLESS = re.compile(r"(?:\d*>>?|&>>?)\s*(?:/dev/null|&\d)(?=[\s;|&)]|$)")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
# Words that stand before a command without being one.
_KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"})
# Programs that run the command given in their arguments.
_WRAPPERS = frozenset({
    "env", "command", "builtin", "exec", "eval", "nohup", "nice", "ionice", "timeout", "stdbuf", "setsid",
    "sudo", "doas", "xargs", "find", "watch", "flock", "sh", "bash", "zsh", "dash",
})
# Options that stand between a program and its subcommand and take the next
# word as their value: `git -C dir push` is a `git push`. Any other option
# there is taken to stand alone.
_VALUE_OPTIONS = {
    "git": {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--attr-source", "--super-prefix"},
    "gh": {"-R", "--repo", "--hostname"},
    "docker": {"-H", "--host", "-c", "--context", "-l", "--log-level", "--config", "--tlscacert", "--tlscert", "--tlskey"},
    "kubectl": {"-n", "--namespace", "--context", "--cluster", "--kubeconfig", "--user", "-s", "--server", "--token", "--as"},
    "npm": {"--prefix", "-C", "-w", "--workspace", "--registry", "--userconfig", "--cache"},
    "pnpm": {"-C", "--dir", "-F", "--filter"},
    "yarn": {"--cwd"},
    "cargo": {"-C", "--config", "--color", "-Z"},
    "uv": {"--directory", "--project", "--config-file", "--cache-dir", "--color"},
    "systemctl": {"-H", "--host", "-M", "--machine"},
}
_VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_MAX_WORDS = 40
_MAX_DEPTH = 4


@dataclass
class Parsed:
    commands: list[str] = field(default_factory=list)
    # False when the line does more than run these commands (substitutions,
    # writing to files) or could not be read to the end.
    plain: bool = True


def split(line: str) -> Parsed:
    """Every command in `line`, those inside $(...), `...` and (...) too."""
    out = Parsed()
    buf: list[str] = []
    quote = ""
    # What to return to when a ( or ` closes: (closer, quote, buf).
    stack: list[tuple[str, str, list[str]]] = []

    def flush() -> None:
        text = "".join(buf).strip()
        if text:
            out.commands.append(text)
        buf.clear()

    def enter(closer: str) -> None:
        nonlocal buf, quote
        stack.append((closer, quote, buf))
        buf, quote = [], ""

    def leave() -> None:
        nonlocal buf, quote
        flush()
        _, quote, buf = stack.pop()

    i, n = 0, len(line)
    while i < n:
        c, two = line[i], line[i:i + 2]
        if quote == "'":
            buf.append(c)
            quote = "" if c == "'" else quote
            i += 1
        elif c == "\\":
            if two != "\\\n":  # else a line carried on
                buf.append(two)
            i += 2
        elif c == "`":
            out.plain = False
            if stack and stack[-1][0] == "`":
                leave()
            else:
                buf.append("$()")
                enter("`")
            i += 1
        elif two == "$(" or (not quote and two in ("<(", ">(")):
            out.plain = False
            buf.append("$()")
            enter(")")
            i += 2
        elif quote:  # inside "..."
            buf.append(c)
            quote = "" if c == '"' else quote
            i += 1
        elif c in "'\"":
            if c == "'" and buf and buf[-1] == "$":  # $'...' has escapes of its own
                out.plain = False
            buf.append(c)
            quote = c
            i += 1
        elif c == "#" and (not buf or buf[-1].isspace()):
            while i < n and line[i] != "\n":
                i += 1
        elif (c in ">&" or (c.isdigit() and (not buf or buf[-1].isspace()))) and (m := _HARMLESS.match(line, i)):
            buf.append(" ")
            i = m.end()
        elif c in "<>" or two == "&>":
            out.plain = False
            while i < n and line[i] in "<>&|":
                buf.append(line[i])
                i += 1
        elif c == "(":
            flush()
            enter(")")
            i += 1
        elif c == ")":
            if stack and stack[-1][0] == ")":
                leave()
            else:  # a `case` pattern, or a mistake
                out.plain = False
                flush()
            i += 1
        elif c in ";&|\n":
            flush()
            i += 1
        else:
            buf.append(c)
            i += 1
    if quote or stack:
        out.plain = False
    while stack:
        leave()
    flush()
    return out


def _words(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _subcommand(words: list[str]) -> list[str] | None:
    """`words` without the options before its subcommand; None if it has none."""
    program = words[0]
    takes_value = _VALUE_OPTIONS.get(program, set())
    aliases: dict[str, str] = {}
    i = 1
    while i < len(words) and words[i].startswith("-") and words[i] != "--":
        if words[i] in takes_value and i + 1 < len(words):
            # git -c alias.p=push p
            if program == "git" and words[i] == "-c" and (m := re.match(r"alias\.([^=]+)=(.*)", words[i + 1], re.S)):
                aliases[m[1]] = m[2]
            i += 1
        i += 1
    if i == 1 or i >= len(words):
        return None
    if (alias := aliases.get(words[i])) is not None:
        inner = alias[1:].split() if alias.startswith("!") else [program, *alias.split()]
        return [*inner, *words[i + 1:]]
    return [program, *words[i:]]


def _fill_in(line: str, commands: list[str]) -> str:
    """`line` with the variables it sets itself replaced (`X=push; git $X`)."""
    known: dict[str, str] = {}
    for command in commands:
        for word in _words(command):
            if word in ("export", "local", "readonly", "declare"):
                continue
            if not _ASSIGNMENT.match(word):
                break
            name, value = word.split("=", 1)
            known[name.rstrip("+")] = value
    return _VARIABLE.sub(lambda m: known.get(m[1] or m[2], m[0]), line) if known else line


def spellings(line: str, _depth: int = 0) -> set[str]:
    """Every way a deny rule may name something `line` runs: each command as
    written, without its quotes, and without what stands in front of it
    (`FOO=1 sudo /usr/bin/git push` is also `git push`)."""
    found = {line.strip()}
    commands = split(line).commands
    if _depth < _MAX_DEPTH and (filled := _fill_in(line, commands)) != line and len(filled) < 100_000:
        found |= spellings(filled, _depth + 1)
    for command in commands:
        found.add(command)
        words = _words(command)
        while words and (words[0] in _KEYWORDS or _ASSIGNMENT.match(words[0])):
            words = words[1:]
        if not words:
            continue
        starts = [0]
        if os.path.basename(words[0]) in _WRAPPERS:
            # Where its own options end isn't known, so try every word.
            starts = list(range(min(len(words), _MAX_WORDS)))
            if _depth < _MAX_DEPTH:
                for word in words[1:_MAX_WORDS]:  # sh -c 'git push'
                    if re.search(r"\s", word):
                        found |= spellings(word, _depth + 1)
        for start in starts:
            rest = words[start:]
            found.add(" ".join(rest))
            rest[0] = os.path.basename(rest[0])
            found.add(" ".join(rest))
            if shorter := _subcommand(rest):
                found.add(" ".join(shorter))
    return found
