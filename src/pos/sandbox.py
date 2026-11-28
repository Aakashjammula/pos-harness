"""Runs the agent's shell commands inside a bubblewrap sandbox.

The agent's `execute` tool runs whatever the model writes. Without a
sandbox, a prompt injection (a web page, a file in the project) could have
it read ~/.ssh, the server's API keys from /proc, or delete files anywhere.
Inside the sandbox a command sees:

- the system read-only, and the open folder read-write -- nothing else
  writable;
- the home folder hidden, except toolchain folders (read-only) so `uv`,
  `node`, `cargo` and friends still run;
- `.env` files in the folder blanked out;
- its own process list, so other processes' environments can't be read;
- no network, unless the server was started with POS_SHELL_NETWORK=1.

This is the mechanism Claude Code uses on Linux. Needs `bwrap` (the
`bubblewrap` package); without it commands run unsandboxed and a warning
is logged once.
"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
from pathlib import Path
from typing import Any

from deepagents.backends import LocalShellBackend

from pos.guards import is_secret_name

logger = logging.getLogger(__name__)

# Home sub-folders that hold toolchains, mounted read-only when present.
_HOME_TOOLCHAINS = (
    ".local/bin", ".local/share/uv", ".local/lib", ".cargo", ".rustup", ".nvm", ".bun",
    ".npm-global", ".pyenv", ".deno", ".volta", "go", ".sdkman",
)
# Folders not worth walking when looking for secret files to blank out.
_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", "target"}
_MAX_DEPTH = 4
_warned = False


# Folders that hold credentials as a whole; hidden behind an empty tmpfs.
_SECRET_DIRS = {".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure"}


def _secrets(root: Path) -> tuple[list[Path], list[Path]]:
    """Secret files and secret folders under `root`, a few levels deep."""
    files: list[Path] = []
    dirs: list[Path] = []
    base = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).parts) - base
        dirs.extend(Path(dirpath) / d for d in dirnames if d in _SECRET_DIRS)
        dirnames[:] = [d for d in dirnames if d not in _SKIP and d not in _SECRET_DIRS and depth < _MAX_DEPTH]
        files.extend(Path(dirpath) / f for f in filenames if is_secret_name(f))
    return files, dirs


def bwrap_args(folder: str, network: bool) -> list[str]:
    """The bubblewrap command line that confines a shell command to `folder`."""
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


class SandboxedShellBackend(LocalShellBackend):
    """A LocalShellBackend whose commands run inside bubblewrap."""

    def __init__(self, *args: Any, network: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.network = network

    def execute(self, command: str, *, timeout: int | None = None) -> Any:
        global _warned
        if shutil.which("bwrap") is None:
            if not _warned:
                logger.warning("bubblewrap (bwrap) not found: shell commands run unsandboxed.")
                _warned = True
            return super().execute(command, timeout=timeout)
        wrapped = shlex.join([*bwrap_args(str(self.cwd), self.network), "/bin/sh", "-c", command])
        return super().execute(wrapped, timeout=timeout)
