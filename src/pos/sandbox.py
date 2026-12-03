"""Runs the agent's shell commands inside a bubblewrap sandbox.

The agent's `execute` tool runs whatever the model writes. Without a
sandbox, a prompt injection (a web page, a file in the project) could have
it read ~/.ssh, the server's API keys from /proc, or delete files anywhere.
Inside the sandbox a command sees:

- the system read-only, and the open folder read-write -- nothing else
  writable;
- the home folder hidden, except toolchain folders (read-only) so `uv`,
  `node`, `cargo` and friends still run;
- `.env` files and other secrets in the folder blanked out, the folder's
  git hooks and config read-only, and pos's own data folder hidden;
- its own process list, so other processes' environments can't be read;
- no network, unless the server was started with POS_SHELL_NETWORK=1.

This is the mechanism Claude Code uses on Linux. Needs `bwrap` (the
`bubblewrap` package); without it commands run unsandboxed and a warning
is logged once.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse

from pos import config, winshell
from pos.guards import SECRET_DIRS, is_secret_path

logger = logging.getLogger(__name__)

# Home sub-folders that hold toolchains, mounted read-only when present.
_HOME_TOOLCHAINS = (
    ".local/bin", ".local/share/uv", ".local/lib", ".cargo", ".rustup", ".nvm", ".bun",
    ".npm-global", ".pyenv", ".deno", ".volta", "go", ".sdkman",
)
# Folders not worth walking when looking for secret files to blank out.
_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", "target"}
_MAX_DEPTH = 4


@dataclasses.dataclass(frozen=True)
class SandboxStatus:
    """Whether shell commands can be sandboxed here, and if not, why."""

    ok: bool
    reason: str


@functools.cache
def status() -> SandboxStatus:
    """Checks once whether bubblewrap actually works on this machine.

    Installed isn't enough: some systems (Ubuntu 24.04's AppArmor rules,
    containers) forbid the user namespaces it needs, and every command
    would then fail. So this runs a real, empty sandbox.
    """
    if not sys.platform.startswith("linux"):
        hint = " (on Windows, run pos with `docker compose up` for it)" if sys.platform == "win32" else ""
        return SandboxStatus(False, f"shell sandboxing is only available on Linux{hint}; "
                             "every command asks for approval instead")
    if shutil.which("bwrap") is None:
        return SandboxStatus(False, "bubblewrap is not installed (install the `bubblewrap` package)")
    try:
        probe = subprocess.run(
            ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--unshare-net", "true"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return SandboxStatus(False, f"bubblewrap could not start: {e}")
    if probe.returncode != 0:
        detail = probe.stderr.strip().splitlines()[-1] if probe.stderr.strip() else f"exit {probe.returncode}"
        return SandboxStatus(False, f"bubblewrap is installed but blocked on this system: {detail}")
    return SandboxStatus(True, "")


# Folders that hold credentials as a whole; hidden behind an empty tmpfs.
# The same list the file tools and the UI use (guards.py).
_SECRET_DIRS = SECRET_DIRS


def _secrets(root: Path) -> tuple[list[Path], list[Path]]:
    """Secret files and secret folders under `root`, a few levels deep."""
    files: list[Path] = []
    dirs: list[Path] = []
    base = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).parts) - base
        dirs.extend(Path(dirpath) / d for d in dirnames if d in _SECRET_DIRS)
        dirnames[:] = [d for d in dirnames if d not in _SKIP and d not in _SECRET_DIRS and depth < _MAX_DEPTH]
        rel = Path(dirpath).relative_to(root).as_posix()
        files.extend(Path(dirpath) / f for f in filenames if is_secret_path(f"{rel}/{f}"))
    return files, dirs


def bwrap_args(folder: str, network: bool, read_only: list[str] | None = None) -> list[str]:
    """The bubblewrap command line that confines a shell command to `folder`.

    Args:
        folder: The open folder, the only writable place.
        network: Whether commands may use the network.
        read_only: Further folders commands may read -- the app's skills,
            whose scripts a skill tells the model to run. Mounted after the
            home folder is hidden, which would otherwise cover them again.
    """
    root = Path(folder).resolve()
    home = Path.home().resolve()
    args = [
        "bwrap",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        # Host sockets live here: Docker, D-Bus, ssh-agent, gpg-agent. Any of
        # them is a way out of the sandbox, network or not.
        "--tmpfs", "/run",
        "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
        "--die-with-parent",
        "--new-session",
    ]
    if not network:
        args.append("--unshare-net")
    else:
        # /etc/resolv.conf often points into /run, hidden above.
        resolve = Path("/run/systemd/resolve")
        if resolve.is_dir():
            args += ["--ro-bind", str(resolve), str(resolve)]
    if Path("/var/run").is_dir() and not Path("/var/run").is_symlink():
        args += ["--tmpfs", "/var/run"]
    # Hide the home folder (keys, browser profiles, other projects) unless
    # the open folder *is* home or home is "/".
    if home not in (Path("/"), root):
        args += ["--tmpfs", str(home)]
        for sub in _HOME_TOOLCHAINS:
            path = home / sub
            if path.is_dir():
                args += ["--ro-bind", str(path), str(path)]
    args += ["--bind", str(root), str(root)]
    # pos's own data (chats, OAuth tokens and clients, connector API keys,
    # the API token) is hidden wherever it is -- inside the open folder too;
    # mounted after the folder so it wins. Opening the data folder itself
    # (or one inside it) brings just that folder back.
    from pos import db

    data = Path(db.DB_DIR).resolve()
    if data.is_dir():
        args += ["--tmpfs", str(data)]
        if data == root or data in root.parents:
            args += ["--bind", str(root), str(root)]
    # Read-only extras after the folder, so they stay read-only even when the
    # folder contains them (working on pos itself).
    for extra in read_only or []:
        path = Path(extra).resolve()
        if path.is_dir():
            args += ["--ro-bind", str(path), str(path)]
    args += _git_protection(root)
    secret_files, secret_dirs = _secrets(root)
    for secret in secret_files:
        args += ["--ro-bind", "/dev/null", str(secret)]
    for secret in secret_dirs:
        args += ["--tmpfs", str(secret)]
    cargo_credentials = home / ".cargo" / "credentials.toml"
    if cargo_credentials.is_file():
        args += ["--ro-bind", "/dev/null", str(cargo_credentials)]
    args += ["--chdir", str(root)]
    return args


def _git_protection(root: Path) -> list[str]:
    """Keeps the folder's git hooks and config out of a command's reach.

    Both run later, outside the sandbox, in the user's own git: a hook on
    the next commit, `core.fsmonitor` or `core.pager` on the next `git
    status`. They are mounted read-only; `.git` itself is bound onto itself
    so that it is a mount point and can't be renamed away and replaced by a
    copy with new hooks. Everything else in `.git` stays writable, so
    `git commit` still works.
    """
    git = root / ".git"
    if git.is_symlink():
        return ["--ro-bind", str(git), str(git)]
    if git.is_file():  # a worktree's or submodule's pointer to its gitdir
        return ["--ro-bind", str(git), str(git)]
    if not git.is_dir():
        return []
    hooks = git / "hooks"
    try:
        hooks.mkdir(exist_ok=True)  # else a command could create it
    except OSError:
        pass
    args = ["--bind", str(git), str(git)]
    for part in (hooks, git / "config"):
        if part.exists() and not part.is_symlink():
            args += ["--ro-bind", str(part), str(part)]
    return args


class SandboxedShellBackend(LocalShellBackend):
    """A LocalShellBackend whose commands run inside bubblewrap."""

    def __init__(self, *args: Any, network: bool = False, read_only: list[str] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.network = network
        self.read_only = list(read_only or [])

    def execute(self, command: str, *, timeout: int | None = None) -> Any:
        st = status()
        if not st.ok:
            if config.REQUIRE_SANDBOX:
                return ExecuteResponse(
                    output=f"Refused: shell commands are not sandboxed here ({st.reason}), "
                    "and POS_REQUIRE_SANDBOX is set.",
                    exit_code=1,
                    truncated=False,
                )
            # Reached only after the user approved this exact command (the
            # approval card always asks when there is no sandbox).
            if winshell.IS_WINDOWS:
                return self._execute_windows(command, timeout=timeout)
            return super().execute(command, timeout=timeout)
        wrapped = shlex.join([*bwrap_args(str(self.cwd), self.network, self.read_only), "/bin/sh", "-c", command])
        return super().execute(wrapped, timeout=timeout)

    def _execute_windows(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        """LocalShellBackend.execute, in the shell winshell picks rather than
        `cmd.exe`, decoding output as UTF-8 and killing the whole process
        tree on a timeout. Same output shape, so nothing downstream changes."""
        if not command or not isinstance(command, str):
            return ExecuteResponse(output="Error: Command must be a non-empty string.", exit_code=1, truncated=False)
        effective = timeout if timeout is not None else self._default_timeout
        if effective <= 0:
            raise ValueError(f"timeout must be positive, got {effective}")
        try:
            code, out, err = winshell.run(command, cwd=str(self.cwd), env=self._env, timeout=effective)
        except subprocess.TimeoutExpired:
            return ExecuteResponse(
                output=f"Error: Command timed out after {effective} seconds. For long-running commands, "
                "re-run using the timeout parameter.",
                exit_code=124,
                truncated=False,
            )
        except OSError as e:
            return ExecuteResponse(output=f"Error executing command ({type(e).__name__}): {e}", exit_code=1, truncated=False)
        parts = [out] if out else []
        if err:
            parts.extend(f"[stderr] {line}" for line in err.strip().split("\n"))
        output = "\n".join(parts) if parts else "<no output>"
        truncated = len(output) > self._max_output_bytes
        if truncated:
            output = output[: self._max_output_bytes] + f"\n\n... Output truncated at {self._max_output_bytes} bytes."
        if code != 0:
            output = f"{output.rstrip()}\n\nExit code: {code}"
        return ExecuteResponse(output=output, exit_code=code, truncated=truncated)
