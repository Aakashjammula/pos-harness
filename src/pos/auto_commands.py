"""Which uses of git and the package managers auto mode runs without its safety check.

These programs do ordinary work (`git commit`, `npm test`) and work the check
exists for: running code nobody has seen (`npx x`), publishing (`npm publish`),
throwing work away (`git checkout -f`). One thing has many spellings, so this
lists the uses known to be fine; every other one goes to the classifier. A
wrong "check" costs a model call, a wrong "fine" could cost the user's work.

Dependencies the project declares (`npm ci`, `pip install -r requirements.txt`)
are fine, as in the classifier's own rules. What a script or a Makefile does
can't be seen from here.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

from pos import cmd_checks

_REMOTE = re.compile(r"(^|[=@+])(npm:|jsr:|data:|https?:|git\+|ssh:|file:)|://", re.I)
# Script and Makefile targets that reach outside the folder.
_OUTWARD = re.compile(r"(^|[-_:.])(deploy|publish|release|upload|push|ship|login)($|[-_:.])", re.I)
_USUAL_SCRIPTS = frozenset({"build", "dev", "lint", "format", "typecheck", "start", "test", "check", "preview",
                            "coverage", "e2e", "stop"})
_ANY_HELP = frozenset({"--version", "-V", "-v", "--help", "-h", "help", "version"})


def _only(args: list[str], options: set[str] | frozenset[str]) -> bool:
    """Every option among `args` is one of `options` (`--depth=` there covers `--depth=1`)."""
    return all(a in options or ("=" in a and a.split("=", 1)[0] + "=" in options)
               for a in args if a.startswith("-") and a != "-")


def _plain(args: list[str]) -> list[str]:
    return [a for a in args if not a.startswith("-") or a == "-"]


def _exists(word: str, places: list[Path]) -> bool:
    return any(os.path.lexists(os.path.join(p, word)) for p in places)


# -- git ------------------------------------------------------------------------

_FETCH = frozenset({"--all", "--prune", "-p", "--tags", "-t", "-q", "--quiet", "-v", "--verbose", "--rebase", "-r",
                    "--no-rebase", "--ff-only", "--ff", "--no-ff", "--depth=", "--unshallow", "--no-edit",
                    "--autostash", "--dry-run"})
_BRANCH = frozenset({"-v", "-vv", "-a", "-r", "--all", "--remotes", "--list", "-l", "--show-current", "--contains",
                     "--merged", "--no-merged", "--sort=", "--format=", "-t", "--track", "-u", "--set-upstream-to=",
                     "-d", "--delete"})  # -d keeps a branch that isn't merged
_COMMIT_LONG = frozenset({"--message", "--message=", "--all", "--file", "--file=", "--signoff", "--allow-empty",
                          "--quiet", "--verbose", "--author=", "--date=", "--only", "--include", "--trailer",
                          "--trailer=", "--cleanup="})


def _commit_ok(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            break
        if a.startswith("--"):
            if a not in _COMMIT_LONG and a.split("=", 1)[0] + "=" not in _COMMIT_LONG:
                return False  # --amend, --no-verify, and their abbreviations
            i += a in ("--message", "--file", "--trailer")
        elif a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], 1):
                if ch in "mF":  # the rest, or the next word, is its value
                    i += k == len(a) - 1
                    break
                if ch not in "aqsvoi":
                    return False  # -n skips the hooks
    return True


def _git(args: list[str], places: list[Path]) -> bool:
    if not args:
        return True
    if args[0].startswith("-"):
        return args[0] in _ANY_HELP
    if cmd_checks._git_read_only(["git", *args]):
        return True
    sub, rest = args[0], args[1:]
    words = _plain(rest)
    if sub == "commit":
        return _commit_ok(rest)
    if sub in ("add", "init", "format-patch"):
        return True
    if sub == "stash":
        return not rest or rest[0].startswith("-") or rest[0] in ("push", "save", "list", "show", "pop", "apply")
    if sub == "branch":
        return _only(rest, _BRANCH)
    if sub == "tag":
        return _only(rest, {"-a", "-m", "-s", "-am", "-l", "--list", "--annotate", "--message", "--message=", "--sort="})
    if sub == "checkout":
        if rest[:1] == ["-b"]:
            return _only(rest[1:], {"-q", "-t", "--track"}) and len(words) in (1, 2)
        # A file's name here throws its changes away.
        return _only(rest, {"-q", "--quiet"}) and len(words) == 1 and not _exists(words[0], places) \
            and not re.search(r"[*?\[]|^:", words[0])
    if sub == "switch":
        return _only(rest, {"-c", "--create", "-q", "--quiet", "--detach", "-d", "-t", "--track"})
    if sub in ("fetch", "pull"):
        return _only(rest, _FETCH) and all(re.fullmatch(r"\w[\w./-]*", w) for w in words) \
            and not (words and _exists(words[0], places))
    if sub == "merge":
        return _only(rest, {"--no-ff", "--ff-only", "--ff", "--no-commit", "--no-edit", "--squash", "-m", "-q", "--quiet"})
    if sub in ("cherry-pick", "revert"):
        return _only(rest, {"-n", "--no-commit", "--no-edit", "-x", "-m", "--continue"})
    if sub == "mv":
        return _only(rest, {"-v", "-k", "-n"})
    if sub == "rm":
        return _only(rest, {"-r", "--cached", "-q", "--quiet", "-n"})  # without -f it keeps changed files
    if sub == "reset":  # only taking files out of the next commit
        return _only(rest, {"-q", "--quiet", "--mixed", "--"}) and (not words or words[0] == "HEAD" or _exists(words[0], places))
    if sub == "worktree":
        return rest[:1] == ["list"] or rest[:1] == ["add"] and _only(rest, {"-b", "--detach"})
    if sub == "submodule":
        return rest in ([], ["status"])
    return False


# -- JavaScript -------------------------------------------------------------------

_JS_INSTALL = frozenset({
    "--no-audit", "--no-fund", "--legacy-peer-deps", "--prefer-offline", "--offline", "--ignore-scripts", "--silent",
    "-s", "--quiet", "-q", "--production", "--prod", "-P", "--omit=", "--include=", "--no-save", "--frozen-lockfile",
    "--no-frozen-lockfile", "--immutable", "--no-progress", "--verbose", "--loglevel=", "--no-optional", "-r",
    "--recursive", "--package-lock-only", "--force", "-f"})
_NPM_READS = frozenset({"ls", "list", "la", "ll", "outdated", "view", "info", "show", "why", "explain", "prefix",
                        "root", "bin", "pack", "fund", "doctor", "ping", "search"})


def _scripts(places: list[Path]) -> set[str]:
    found: set[str] = set()
    for place in places:
        try:
            data = json.loads((Path(place) / "package.json").read_text(encoding="utf-8"))
            found |= set(data.get("scripts") or {})
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return found


def _local_bin(args: list[str], places: list[Path]) -> bool:
    """`npx tsc` with tsc already in the project's node_modules downloads nothing."""
    return bool(args) and bool(re.fullmatch(r"[\w.-]+", args[0])) and _exists(f"node_modules/.bin/{args[0]}", places)


def _npx(args: list[str], places: list[Path]) -> bool:
    return _local_bin(args, places) or args in (["--version"], ["--help"])


def _js(program: str) -> Callable[[list[str], list[Path]], bool]:
    def fine(args: list[str], places: list[Path]) -> bool:
        while args and args[0] in ("-s", "--silent", "-r", "--recursive"):
            args = args[1:]
        if not args:
            return True
        sub, rest = args[0], args[1:]
        if sub.startswith("-") or sub in ("help", "version"):
            return sub in _ANY_HELP and not rest
        if sub in ("run", "run-script"):
            return not _REMOTE.search(" ".join(rest[:2])) and not (_plain(rest) and _OUTWARD.search(_plain(rest)[0]))
        if _OUTWARD.search(sub):
            return False
        if sub in ("install", "ci", "clean-install", "install-test") or sub == "i":
            return not _plain(rest) and _only(rest, _JS_INSTALL)
        if sub == "audit":
            return "fix" not in rest and "--fix" not in rest
        if sub in ("test", "start", "stop", "restart") or sub in _NPM_READS:
            return True
        if sub == "exec" and program != "npm":
            return _local_bin(rest, places)
        if program == "npm":
            return sub in ("t", "tst")
        if program == "bun" and re.search(r"\.[cm]?[jt]sx?$", sub):
            return not _REMOTE.search(sub)
        return sub in _USUAL_SCRIPTS or sub in _scripts(places) and sub not in (
            "add", "dlx", "x", "create", "link", "config", "global", "up", "upgrade", "update", "remove", "patch", "init")
    return fine


def _deno(args: list[str], places: list[Path]) -> bool:
    if any(_REMOTE.search(a) for a in args):
        return False
    return not args or args[0] in _ANY_HELP or args[0] in ("run", "test", "bench", "check", "fmt", "lint", "info", "doc") \
        or args[0] == "task" and not any(_OUTWARD.search(a) for a in args[1:]) \
        or bool(re.search(r"\.[cm]?[jt]sx?$", args[0]))


def _node(args: list[str], places: list[Path]) -> bool:
    return not any(_REMOTE.search(a) for a in args if a.startswith("-") or re.match(r"(data|https?):", a, re.I))


# -- Python ------------------------------------------------------------------------

_PIP_FLAGS = frozenset({"-U", "--upgrade", "-q", "--quiet", "-v", "--verbose", "--no-deps", "--no-cache-dir",
                        "--disable-pip-version-check", "--no-build-isolation", "--no-input", "--dry-run", "--system"})


def _is_local(value: str) -> bool:
    return bool(re.fullmatch(r"\.(/[^:]*)?(\[[\w,.-]+\])?", value))


def _pip(args: list[str], places: list[Path]) -> bool:
    if not args:
        return True
    sub, rest = args[0], args[1:]
    if sub in _ANY_HELP or sub in ("list", "show", "freeze", "check", "inspect", "tree"):
        return True
    if sub != "install":
        return False
    named = False
    i = 0
    while i < len(rest):
        a = rest[i]
        i += 1
        if a in ("-r", "--requirement", "-c", "--constraint", "-e", "--editable"):
            value = rest[i] if i < len(rest) else ""
            i += 1
        elif m := re.fullmatch(r"(-[rc]|--(?:requirement|constraint|editable)=)(.+)", a):
            a, value = m[1], m[2]
        elif a in _PIP_FLAGS:
            continue
        elif _is_local(a):
            named = True
            continue
        else:
            return False  # a package by name, or an option such as another index
        if not value or ("e" in a[:3] and a[:3] in ("-e", "--e") and not _is_local(value)) or "://" in value:
            return False
        named = named or not a.startswith(("-c", "--constraint"))
    return named


def _python(args: list[str], places: list[Path]) -> bool:
    for i, a in enumerate(args):
        if not a.startswith("-") or a == "-":
            return True  # a script of the project
        if a.startswith("--"):
            continue
        if "m" in a[1:]:
            tail = a[a.index("m", 1) + 1:]
            module, rest = (tail, args[i + 1:]) if tail else (args[i + 1] if i + 1 < len(args) else "", args[i + 2:])
            if module == "pip":
                return _pip(rest, places)
            return module not in ("twine", "pipx", "uv", "poetry", "hatch", "flit", "pdm", "ensurepip")
        if a in ("-W", "-X"):
            return True if i + 2 >= len(args) else _python(args[i + 2:], places)
    return True


_UV_RUN = frozenset({"-q", "--quiet", "-v", "--verbose", "--no-sync", "--frozen", "--locked", "--all-extras",
                     "--all-groups", "--dev", "--no-dev", "--isolated", "--exact", "--offline", "--active", "--all-packages"})
_UV_RUN_VALUE = frozenset({"--extra", "--group", "--no-group", "--package", "-p", "--python"})


def _uv(args: list[str], places: list[Path]) -> bool:
    if not args:
        return True
    sub, rest = args[0], args[1:]
    if sub == "pip":
        return _pip(rest, places)
    if sub == "run":
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            if rest[i] == "--":
                i += 1
                break
            if rest[i] in ("-m", "--module"):
                return _python(["-m", *rest[i + 1:]], places)
            if rest[i] in _UV_RUN_VALUE:
                i += 2
            elif rest[i] in _UV_RUN:
                i += 1
            else:
                return False  # --with brings in a package, --index another place to get them
        inner = rest[i:]
        return bool(inner) and not _REMOTE.search(inner[0]) and fine(inner, places)
    if sub == "python":
        return rest[:1] in (["list"], ["find"])
    if any(re.match(r"(--(default-)?index|--extra-index-url|--find-links|--upgrade-package|-i$|-f)", a) for a in rest):
        return False
    return sub in _ANY_HELP or sub in ("sync", "lock", "tree", "venv", "format", "build", "init")


# -- the others ----------------------------------------------------------------------

def _cargo(args: list[str], places: list[Path]) -> bool:
    if args and args[0].startswith("+"):
        args = args[1:]
    if any(a.startswith("--config") for a in args):
        return False
    return not args or args[0] in _ANY_HELP or args[0] in (
        "build", "b", "check", "c", "test", "t", "run", "r", "clippy", "fmt", "doc", "d", "bench", "tree", "metadata",
        "fetch", "clean", "generate-lockfile", "nextest", "search", "locate-project", "fix", "new", "init")


def _go(args: list[str], places: list[Path]) -> bool:
    if not args:
        return True
    sub, rest = args[0], args[1:]
    if any(re.match(r"--?(exec|toolexec)\b", a) for a in rest):
        return False
    if sub == "run":
        return not any("@" in a for a in rest)
    if sub == "env":
        return not any(a in ("-w", "-u") for a in rest)
    return sub in _ANY_HELP or sub in ("build", "test", "vet", "fmt", "list", "generate", "doc", "clean", "tool", "work") \
        or sub == "mod" and rest[:1] in (["tidy"], ["download"], ["verify"], ["graph"], ["why"], ["init"])


def _make(args: list[str], places: list[Path]) -> bool:
    return not any(_OUTWARD.search(a) or a in ("install", "uninstall") for a in _plain(args) if "=" not in a)


_PROGRAMS: dict[str, Callable[[list[str], list[Path]], bool]] = {
    "git": _git, "npm": _js("npm"), "pnpm": _js("pnpm"), "yarn": _js("yarn"), "bun": _js("bun"), "npx": _npx,
    "bunx": _npx, "pnpx": _npx, "uvx": lambda a, p: False, "pipx": lambda a, p: False, "pip": _pip, "pip3": _pip,
    "uv": _uv, "cargo": _cargo, "go": _go, "deno": _deno, "node": _node, "make": _make,
}


def fine(words: list[str], places: list[Path]) -> bool:
    """Whether a command (its words, program first), run in one of `places`, is a use known to be fine.
    A program this module doesn't know is; the caller decides on those."""
    if not words:
        return True
    program = os.path.basename(words[0])
    if program == "xargs":  # what it runs starts at one of its words, and gets more words at its end
        return all(fine([*words[i:], "x"], places) for i in range(1, len(words)))
    if re.fullmatch(r"python[\d.]*", program):
        return _python(words[1:], places)
    judge = _PROGRAMS.get(program)
    return judge is None or judge(words[1:], places)
