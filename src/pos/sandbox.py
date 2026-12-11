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
import tempfile
import threading
from pathlib import Path
from typing import Any

from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import EditResult, ExecuteResponse, WriteResult
from deepagents.backends.utils import perform_string_replacement

from pos import config, procs, winshell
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
    from pos import providers as providers_mod

    try:
        pfile = providers_mod.providers_path().resolve()
    except (OSError, RuntimeError):
        pfile = None
    if (
        pfile is not None
        and pfile.is_file()
        and (pfile == root or root in pfile.parents)
        and pfile not in {s.resolve() for s in secret_files}
    ):
        args += ["--ro-bind", "/dev/null", str(pfile)]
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
    """A LocalShellBackend whose commands run inside bubblewrap, end when
    the user presses Stop, and whose file writes are all-or-nothing."""

    def __init__(
        self,
        *args: Any,
        network: bool = False,
        read_only: list[str] | None = None,
        stop: threading.Event | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.network = network
        self.read_only = list(read_only or [])
        # The reply's stop switch: set, it kills the command that is running.
        self.stop = stop

    def execute(self, command: str, *, timeout: int | None = None) -> Any:
        if not command or not isinstance(command, str):
            return ExecuteResponse(output="Error: Command must be a non-empty string.", exit_code=1, truncated=False)
        st = status()
        if st.ok:
            wrapped = shlex.join([*bwrap_args(str(self.cwd), self.network, self.read_only), "/bin/sh", "-c", command])
            return self._run(wrapped, timeout=timeout)
        if config.REQUIRE_SANDBOX:
            return ExecuteResponse(
                output=f"Refused: shell commands are not sandboxed here ({st.reason}), "
                "and POS_REQUIRE_SANDBOX is set.",
                exit_code=1,
                truncated=False,
            )
        # Reached only after the user approved this exact command (the
        # approval card always asks when there is no sandbox).
        return self._run(winshell.argv(command) if winshell.IS_WINDOWS else command, timeout=timeout)

    def _run(self, args: list[str] | str, *, timeout: int | None = None) -> ExecuteResponse:
        """Runs it and reports in LocalShellBackend's output shape, so
        nothing downstream changes. On Windows, in the shell winshell picks
        rather than `cmd.exe`, decoding output as UTF-8."""
        effective = timeout if timeout is not None else self._default_timeout
        if effective <= 0:
            raise ValueError(f"timeout must be positive, got {effective}")
        stopped = False
        try:
            code, out, err = procs.run(args, cwd=str(self.cwd), env=self._env, timeout=effective, stop=self.stop)
        except procs.Stopped as e:
            stopped, code, out, err = True, 130, e.out, e.err
        except subprocess.TimeoutExpired:
            return ExecuteResponse(
                output=f"Error: Command timed out after {effective} seconds. For long-running commands, "
                "re-run using the timeout parameter.",
                exit_code=124,
                truncated=False,
            )
        except OSError as e:
            return ExecuteResponse(output=f"Error executing command ({type(e).__name__}): {e}", exit_code=1, truncated=False)
        if winshell.IS_WINDOWS and isinstance(args, list) and "-EncodedCommand" in args:
            err = winshell.decode_clixml(err)
        parts = [out] if out else []
        if err:
            parts.extend(f"[stderr] {line}" for line in err.strip().split("\n"))
        output = "\n".join(parts) if parts else "<no output>"
        truncated = len(output) > self._max_output_bytes
        if truncated:
            output = output[: self._max_output_bytes] + f"\n\n... Output truncated at {self._max_output_bytes} bytes."
        if stopped:
            # Said plainly, so the next turn doesn't assume it finished.
            output = (
                f"{output.rstrip()}\n\nStopped: the user pressed Stop, and this command and everything "
                "it started were killed before it finished."
            )
        elif code != 0:
            output = f"{output.rstrip()}\n\nExit code: {code}"
        return ExecuteResponse(output=output, exit_code=code, truncated=truncated)

    # All-or-nothing writes: the new content goes to a temporary file beside
    # the target, which then replaces it in one step. A crash mid-write
    # leaves the old file whole, never half of the new one.

    def write(self, file_path: str, content: str) -> WriteResult:
        try:
            path = self._resolve_path(file_path)
        except (OSError, RuntimeError) as e:
            return WriteResult(error=f"Error writing file '{file_path}': {e}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _replace_atomically(path, content)
            return WriteResult(path=file_path)
        except (OSError, UnicodeEncodeError) as e:
            return WriteResult(error=f"Error writing file '{file_path}': {e}")

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:  # noqa: FBT001, FBT002
        try:
            path = self._resolve_path(file_path)
        except (OSError, RuntimeError) as e:
            return EditResult(error=f"Error editing file '{file_path}': {e}")
        try:
            if not path.is_file() or path.is_symlink():
                return EditResult(error=f"Error: File '{file_path}' not found")
            content = path.read_text(encoding="utf-8")
            # As deepagents does: the text-mode read turned \r\n into \n.
            old_string = old_string.replace("\r\n", "\n").replace("\r", "\n")
            new_string = new_string.replace("\r\n", "\n").replace("\r", "\n")
            result = perform_string_replacement(content, old_string, new_string, replace_all)
            if isinstance(result, str):
                return EditResult(error=result)
            new_content, occurrences = result
            _replace_atomically(path, new_content)
            return EditResult(path=file_path, occurrences=int(occurrences))
        except (OSError, UnicodeDecodeError, UnicodeEncodeError) as e:
            return EditResult(error=f"Error editing file '{file_path}': {e}")


def _replace_atomically(path: Path, content: str) -> None:
    """Writes `content` to `path` through a temporary file in the same folder.

    A symlink at `path` is replaced, never written through. The file keeps
    its permissions. If Windows won't let it be replaced (another program
    holds it open), it is written in place instead.
    """
    try:
        mode = path.stat().st_mode & 0o7777 if path.exists() and not path.is_symlink() else 0o644
    except OSError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".pos-tmp")
    try:
        # newline="" so LF stays LF on Windows, as deepagents writes it.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        try:
            os.replace(tmp, path)
        except PermissionError:
            if not winshell.IS_WINDOWS:
                raise
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(content)
    finally:
        # Cleanup must never replace the real error: the temp file may have
        # taken a read-only mode above, and Windows won't delete a read-only
        # file, so make it writable first and ignore what still fails.
        if os.path.exists(tmp):
            try:
                os.chmod(tmp, 0o600)
                os.unlink(tmp)
            except OSError:
                pass
