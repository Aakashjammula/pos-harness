"""How the agent's shell commands run on Windows.

deepagents runs a command with `subprocess.run(command, shell=True)`, which
on Windows means `cmd.exe`. Models -- small local ones most of all -- write
bash: `ls -la`, `cat`, `rm -rf`, `&&`, `$(...)`. In `cmd` those fail, often
with nothing useful to read. So on Windows pos picks the best shell it can
find, in this order:

1. Git Bash (from Git for Windows): real bash, so the commands models write
   work, and skills' instructions read the same as on Linux.
2. PowerShell (`pwsh` 7, else Windows PowerShell 5.1): `ls`, `cat`, `cp`,
   `mv`, `rm` exist as aliases, though Unix flags don't.
3. `cmd.exe`, as before.

`POS_SHELL` overrides the choice: `bash`, `powershell`, `cmd`, or the path
to a shell's executable.

It also fixes what plain `subprocess.run` gets wrong on Windows: output is
decoded as UTF-8 (not the ANSI code page, which garbles or drops anything
non-ASCII), and a command that times out is killed with its whole process
tree -- otherwise a child (a dev server, soffice.bin) keeps the output pipe
open and the call never returns.
"""

from __future__ import annotations

import base64
import dataclasses
import functools
import html
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"


@dataclasses.dataclass(frozen=True)
class Shell:
    """A shell to run commands with: its kind and executable."""

    kind: str  # "bash", "powershell" or "cmd"
    path: str


def _program_dirs() -> list[Path]:
    names = ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")
    dirs = [Path(os.environ[n]) for n in names if os.environ.get(n)]
    if os.environ.get("LOCALAPPDATA"):
        dirs.append(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    return dirs


def git_bash() -> str | None:
    """Git for Windows' bash.exe, or None.

    Never `C:\\Windows\\System32\\bash.exe`: that is WSL's launcher, which runs
    the command in a Linux VM with different paths and no Windows PATH.
    """
    candidates: list[Path] = []
    git = shutil.which("git")
    if git:
        # git.exe lives in <Git>\cmd, <Git>\bin or <Git>\mingw64\bin.
        for parent in Path(git).resolve().parents[:3]:
            candidates.append(parent / "bin" / "bash.exe")
    candidates += [d / "Git" / "bin" / "bash.exe" for d in _program_dirs()]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def powershell() -> str | None:
    """PowerShell 7 (`pwsh`) if installed, else Windows PowerShell 5.1."""
    found = shutil.which("pwsh") or shutil.which("powershell")
    if found:
        return found
    builtin = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(builtin) if builtin.is_file() else None


def _cmd() -> Shell:
    return Shell("cmd", os.environ.get("COMSPEC") or "cmd.exe")


def _from_path(path: str) -> Shell:
    name = Path(path).stem.lower()
    if name in ("bash", "sh"):
        return Shell("bash", path)
    if name in ("pwsh", "powershell"):
        return Shell("powershell", path)
    return Shell("cmd", path)


@functools.cache
def shell() -> Shell:
    """The shell the agent's commands run in on Windows (see module doc)."""
    choice = os.environ.get("POS_SHELL", "").strip().strip('"')
    if choice:
        lowered = choice.lower()
        if lowered in ("bash", "git-bash", "gitbash"):
            found = git_bash()
            if found:
                return Shell("bash", found)
        elif lowered in ("powershell", "pwsh"):
            found = powershell()
            if found:
                return Shell("powershell", found)
        elif lowered == "cmd":
            return _cmd()
        elif Path(choice).is_file():
            return _from_path(choice)
    found = git_bash()
    if found:
        return Shell("bash", found)
    found = powershell()
    if found:
        return Shell("powershell", found)
    return _cmd()


# A Windows venv has `python.exe` but no `python3.exe`, and a bare
# `python3` lands on the Microsoft Store stub, which prints nothing and
# fails. Models (and docs) say `python3` all the time.
_BASH_PRELUDE = 'python3() { python "$@"; }; pip3() { pip "$@"; }\n'
_POWERSHELL_PRELUDE = (
    "$ProgressPreference = 'SilentlyContinue'\n"
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n"
    "$OutputEncoding = [Text.Encoding]::UTF8\n"
    "function python3 { python @args }\n"
    "function pip3 { pip @args }\n"
)
# Without this, PowerShell's exit code says only whether the last statement
# failed (0 or 1), not what a program that failed returned.
_POWERSHELL_EPILOGUE = "\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }\nexit $LASTEXITCODE"


def argv(command: str, sh: Shell | None = None) -> list[str] | str:
    """What to hand Popen to run `command` in `sh`: a list, or for `cmd` the
    string itself (run with shell=True, as before)."""
    sh = sh or shell()
    if sh.kind == "bash":
        return [sh.path, "-c", _BASH_PRELUDE + command]
    if sh.kind == "powershell":
        # Encoded, so no quote in the command can be mangled on its way
        # through the Windows command line.
        script = _POWERSHELL_PRELUDE + command + _POWERSHELL_EPILOGUE
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return [sh.path, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
    return command


def shell_env() -> dict[str, str]:
    """Variables the chosen shell needs on top of the usual ones."""
    env = {
        # Skill scripts print and write text: UTF-8, not the ANSI code page.
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    if shell().kind == "bash":
        # Git Bash rewrites arguments that look like paths before a program
        # sees them: `/report.pdf` becomes `C:/Program Files/Git/report.pdf`
        # and `taskkill /F` becomes `taskkill F:/`. Models pass both.
        env["MSYS_NO_PATHCONV"] = "1"
        env["MSYS2_ARG_CONV_EXCL"] = "*"
        env["CHERE_INVOKING"] = "1"  # stay in the folder, never cd to HOME
    return env


_CLIXML_STRING = re.compile(r'<S S="(?:error|warning|verbose|debug|information)">(.*?)</S>', re.S | re.I)
_CLIXML_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")


def decode_clixml(text: str) -> str:
    """PowerShell's stderr, as text.

    Run with -EncodedCommand and redirected output, PowerShell writes its
    error stream as serialized objects (`#< CLIXML <Objs>...`) rather than
    the message a person -- or a model -- can read.
    """
    if "#< CLIXML" not in text:
        return text
    parts = []
    for chunk in text.split("#< CLIXML"):
        strings = _CLIXML_STRING.findall(chunk)
        if not strings:
            parts.append(chunk.strip())
            continue
        decoded = "".join(_CLIXML_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), html.unescape(s)) for s in strings)
        parts.append(decoded.replace("\r\n", "\n"))
    return "\n".join(p for p in parts if p).rstrip() + "\n"


def kill_tree(pid: int) -> None:
    """Kills a process and everything it started."""
    taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
    try:
        subprocess.run([str(taskkill), "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run(command: str, *, cwd: str, env: dict[str, str], timeout: float) -> tuple[int, str, str]:
    """Runs `command` in the Windows shell. Returns (exit code, stdout, stderr).

    Raises:
        subprocess.TimeoutExpired: After killing the command's process tree.
    """
    args = argv(command)
    proc = subprocess.Popen(  # noqa: S602 -- running the model's command is the point
        args,
        shell=isinstance(args, str),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise
    err = err or ""
    if isinstance(args, list) and "-EncodedCommand" in args:
        err = decode_clixml(err)
    return proc.returncode, out or "", err


def prompt_line(sh: Shell | None = None) -> str:
    """The system prompt's one line about the shell."""
    sh = sh or shell()
    python = "Run Python as `python` (pos's own, with the skills' libraries)."
    if sh.kind == "bash":
        return (
            "The shell is Git Bash on Windows: bash syntax, and `ls`, `cp`, `mv`, `rm`, `cat`, `grep` work. "
            "Real paths are Windows paths; write them with forward slashes (`C:/Users/...`). " + python
        )
    if sh.kind == "powershell":
        return (
            "The shell is PowerShell on Windows, not bash: `ls`, `cat`, `cp`, `mv`, `rm` exist but Unix flags "
            "(`ls -la`, `rm -rf`) fail; use `Remove-Item -Recurse`, `Get-ChildItem -Force`. Chain commands with `;`, "
            "set variables with `$env:NAME = 'x'`. " + python
        )
    return (
        "The shell is Windows `cmd.exe`, not bash: `dir`, `copy`, `move`, `del`, `type`. "
        "`cp`, `mv` and `rm` will fail, sometimes silently. When a command is awkward in "
        "`cmd`, run Python instead. " + python
    )
