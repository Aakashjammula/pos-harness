"""Runs the agent's shell commands inside a bubblewrap sandbox.

The agent's `execute` tool runs whatever the model writes. Without a
sandbox, a prompt injection (a web page, a file in the project) could have
it read ~/.ssh, the server's API keys from /proc, or delete files anywhere.
Inside the sandbox a command sees:

- the system read-only, and the open folder read-write -- nothing else
  writable;
- the home folder (all of /home) hidden, except toolchain folders
  (read-only) so `uv`, `node`, `cargo` and friends still run, and pos's
  skills and Python, read-only, so a skill's scripts run;
- `.env` files and other secrets in the folder blanked out, the folder's
  git hooks and config read-only, and pos's own data folder hidden;
- its own process list, so other processes' environments can't be read;
- the network its level allows (POS_SANDBOX): none (`strict`, the
  default), some of this machine's ports (`local`), package registries
  too (`packages`), or everything (`network`). `local` and `packages`
  go through an allowlisting proxy (netproxy.py). `off` turns the sandbox
  off: every command then asks for approval, as on Windows.

This is the mechanism Claude Code uses on Linux. Needs `bwrap` (the
`bubblewrap` package); without it commands run unsandboxed and a warning
is logged once.
"""

from __future__ import annotations

import dataclasses
import re
import functools
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from pos import lazy

lazy.import_deepagents()  # first: see there

from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import EditResult, ExecuteResponse, WriteResult
from deepagents.backends.utils import perform_string_replacement

from pos import config, netproxy, procs, winshell
from pos.guards import SECRET_DIRS, is_secret_dir, is_secret_path

logger = logging.getLogger(__name__)

# Home sub-folders that hold toolchains, mounted read-only when present.
_HOME_TOOLCHAINS = (
    ".local/bin", ".local/share/uv", ".local/lib", ".cargo", ".rustup", ".nvm", ".bun",
    ".npm-global", ".pyenv", ".deno", ".volta", "go", ".sdkman",
)
# Folders not worth walking when looking for secret files to blank out.
_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", "target"}
_MAX_DEPTH = 4
# Where the proxy's folder (socket and relay script) appears in the sandbox,
# and the port the relay listens on, on the sandbox's own loopback.
_NET_DIR = "/tmp/.pos-net"
RELAY_PORT = 41_080
# Levels that reach the network through the proxy.
PROXIED = ("local", "packages")


@dataclasses.dataclass(frozen=True)
class SandboxStatus:
    """Whether shell commands can be sandboxed here, and if not, why."""

    ok: bool
    reason: str
    # POS_SANDBOX, and what commands can reach at it, for the UI.
    level: str = "strict"
    network: str = "none"


@functools.cache
def status() -> SandboxStatus:
    """Checks once whether bubblewrap actually works on this machine.

    Installed isn't enough: some systems (Ubuntu 24.04's AppArmor rules,
    containers) forbid the user namespaces it needs, and every command
    would then fail. So this runs a real, empty sandbox.
    """
    st = _probe()
    level = config.SANDBOX_LEVEL if st.ok else "off"
    return dataclasses.replace(st, level=level, network=network_summary(level))


def _probe() -> SandboxStatus:
    if config.SANDBOX_LEVEL == "off":
        return SandboxStatus(False, "the sandbox is turned off (POS_SANDBOX=off)")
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


def _secrets(root: Path, absolute: bool = False) -> tuple[list[Path], list[Path]]:
    """Secret files and secret folders under `root`, a few levels deep.
    `absolute` matches names against the whole path, so a folder like
    ~/.config catches gh/hosts.yml."""
    files: list[Path] = []
    dirs: list[Path] = []
    base = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).parts) - base
        rel = Path(dirpath).as_posix() if absolute else Path(dirpath).relative_to(root).as_posix()
        secret = {d for d in dirnames if d in _SECRET_DIRS or is_secret_dir(f"{Path(dirpath).as_posix()}/{d}")}
        dirs.extend(Path(dirpath) / d for d in dirnames if d in secret)
        dirnames[:] = [d for d in dirnames if d not in _SKIP and d not in secret and depth < _MAX_DEPTH]
        files.extend(Path(dirpath) / f for f in filenames if is_secret_path(f"{rel}/{f}"))
    # Saved voice recordings by real path: a name match misses them when
    # ~/.config is a symlink, or lies at any depth below the open folder.
    from pos.voice import recordings

    try:
        private = Path(recordings.RECORDINGS_DIR).resolve()
        real_root = root.resolve()
    except (OSError, RuntimeError):
        return files, dirs
    if private.is_dir() and private.is_relative_to(real_root):
        hidden = root / private.relative_to(real_root)
        if hidden not in dirs:
            dirs.append(hidden)
    return files, dirs


def network_summary(level: str, extra: tuple[str, ...] | None = None,
                    ports: frozenset[int] | None = None) -> str:
    """What shell commands can reach at `level`, in a few words."""
    if level not in PROXIED:
        return {"network": "full", "off": "full (no sandbox)"}.get(level, "none")
    extra = netproxy.clean_domains(config.SANDBOX_DOMAINS if extra is None else extra)
    ports = host_ports() if ports is None else ports
    machine = (f"{netproxy.HOST_ALIAS} (this machine) on port{'s' if len(ports) > 1 else ''} "
               + ", ".join(map(str, sorted(ports)))) if ports else ""
    names = (("PyPI", "npm", "crates.io", "GitHub") if level == "packages" else ()) + extra
    reach = [*names, machine] if machine else list(names)
    return "only " + ", ".join(reach) if reach else "nothing outside the sandbox"


def prompt_note(level: str) -> str:
    """The shell network for the system prompt, in one short clause; empty
    for the levels the prompt already words (strict, network, off)."""
    if level not in PROXIED:
        return ""
    return (f"its network reaches {network_summary(level)} ({level} level; localhost is the sandbox's own); "
            "other hosts are blocked, so for those tell the user the exact command to run themselves")


def _pos_port() -> int | None:
    # Set by `pos --port`; uvicorn run directly (Docker) serves on 8000.
    raw = os.environ.get("POS_PORT", "8000")
    return int(raw) if raw.isdigit() else None


# The port `npm run dev` serves the UI on (frontend/vite.config.ts); it
# passes API calls to pos, so it is closed too when pos runs from source.
_DEV_UI_PORT = 3000


def closed_ports() -> frozenset[int]:
    """This machine's ports a sandboxed command may never reach: pos's own
    server, and its dev UI when pos runs from a source checkout."""
    ports = {p for p in (_pos_port(),) if p}
    if (Path(__file__).resolve().parents[2] / "frontend" / "vite.config.ts").is_file():
        ports.add(_DEV_UI_PORT)
    return frozenset(ports)


_LMSTUDIO_PORT = 1234
_warned: set[str] = set()
_warned_lock = threading.Lock()


def _warn_once(key: str, message: str, *args: Any) -> None:
    with _warned_lock:
        if key in _warned:
            return
        _warned.add(key)
    logger.warning(message, *args)


def host_ports(raw: str | None = None, lmstudio_url: str | None = None) -> frozenset[int]:
    """This machine's ports open to `local` and `packages`: POS_SANDBOX_PORTS
    (`none` for none), or by default LM Studio's -- 1234 and the port of a
    loopback LMSTUDIO_BASE_URL. pos's own ports are never among them."""
    from urllib.parse import urlsplit

    raw = config.SANDBOX_PORTS if raw is None else raw
    ports: set[int] = set()
    if raw is None or not raw.strip():
        ports.add(_LMSTUDIO_PORT)
        url = urlsplit(config.LMSTUDIO_BASE_URL if lmstudio_url is None else lmstudio_url or "")
        try:
            if url.hostname in netproxy.LOCALHOSTS and url.port:
                ports.add(url.port)
        except ValueError:
            pass
    elif raw.strip().lower() != "none":
        for entry in raw.split(","):
            entry = entry.strip()
            if entry.isdigit() and 1 <= int(entry) <= 65535:
                ports.add(int(entry))
            elif entry:
                _warn_once(f"port:{entry}", "POS_SANDBOX_PORTS: %r is not a port; ignored.", entry)
    for port in ports & closed_ports():
        _warn_once(f"closed:{port}", "POS_SANDBOX_PORTS: %s is pos's own port and stays closed.", port)
    return frozenset(ports - closed_ports())


def proxy_for(level: str) -> netproxy.SandboxProxy | None:
    """The proxy for `level`, started on first use; None when the level
    has none. pos's own port stays closed: the API is not for commands."""
    allow = netproxy.allowlist_for(level, config.SANDBOX_DOMAINS, host_ports(), closed_ports())
    return netproxy.shared(allow, level) if allow else None


# Folder names that make a folder run things later, outside the sandbox.
_RUNS_LATER = {"bin", "sbin", "autostart", "systemd", "environment.d"}


def _protected() -> list[Path]:
    """Folders POS_SANDBOX_WRITE may not open, nor any folder inside or
    above them: toolchains (bound read-only), pos's Python and code, pos's
    data, and folders whose contents run at login."""
    from pos import db

    home = Path.home().resolve()
    places = [home / sub for sub in _HOME_TOOLCHAINS]
    places += [home / ".config" / "systemd", home / ".config" / "autostart", home / ".local" / "share" / "applications"]
    places += [Path(sys.prefix), Path(sys.base_prefix), Path(__file__).parent, Path(db.DB_DIR)]
    return [p.resolve() for p in places]


def check_write_dir(raw: str) -> tuple[Path | None, str]:
    """A POS_SANDBOX_WRITE entry as a folder to bind writable, or why not."""
    path = Path(os.path.expanduser(raw.strip()))
    if not path.is_absolute():
        return None, "not an absolute path"
    path = path.resolve()
    home = Path.home().resolve()
    if path == Path("/") or path == home or path in home.parents:
        return None, "that would open the whole home folder or system"
    if is_secret_path(str(path)):
        return None, "it is a credentials folder or inside one"
    if _RUNS_LATER & {part.lower() for part in path.parts}:
        return None, "programs in it run outside the sandbox later"
    for place in _protected():
        if path == place or place in path.parents or path in place.parents:
            return None, f"it overlaps {place}, which pos keeps read-only or hidden"
    if not path.is_dir():
        return None, "no such folder"
    return path, ""


def write_dirs(raw: tuple[str, ...] | None = None) -> list[str]:
    """POS_SANDBOX_WRITE's folders that pass check_write_dir. Each refused
    one is logged once."""
    kept = []
    for entry in config.SANDBOX_WRITE if raw is None else raw:
        path, why = check_write_dir(entry)
        if path is not None:
            kept.append(str(path))
        else:
            _warn_once(f"write:{entry}", "POS_SANDBOX_WRITE: %s is not made writable: %s.", entry, why)
    return kept


_WRITE_TTL = 30.0
_write_cache: dict[Path, tuple[float, list[str]]] = {}
_write_cache_lock = threading.Lock()


def _write_protection(path: Path) -> list[str]:
    """Blanks the secrets in an extra writable folder and protects the git
    repositories at its top (its own, and those just inside it). Walking a
    big cache folder takes a while, so the answer is kept a short time."""
    now = time.monotonic()
    with _write_cache_lock:
        hit = _write_cache.get(path)
        if hit and now - hit[0] < _WRITE_TTL:
            return hit[1]
    args: list[str] = []
    files, dirs = _secrets(path, absolute=True)
    for secret in files:
        args += ["--ro-bind", "/dev/null", str(secret)]
    for secret in dirs:
        args += ["--tmpfs", str(secret)]
    try:
        repos = [path, *(p for p in path.iterdir() if p.is_dir() and not p.is_symlink())]
    except OSError:
        repos = [path]
    for repo in repos:
        args += _git_protection(repo)
    with _write_cache_lock:
        _write_cache[path] = (now, args)
    return args


def _python_binds() -> list[str]:
    """What the relay needs of pos's own Python when it lives in the hidden
    home folder and not in a toolchain folder that is shown anyway: just
    the interpreter, its standard library and libpython -- never a whole
    folder like ~/.local."""
    home = Path.home().resolve()
    exe = Path(os.path.realpath(sys.executable))
    stdlib = Path(os.__file__).resolve().parent
    base = Path(sys.base_prefix).resolve()
    shown = [home / sub for sub in _HOME_TOOLCHAINS]
    args: list[str] = []
    for path in (exe, stdlib, *base.glob("lib/libpython*.so*")):
        if home not in path.parents or any(s == path or s in path.parents for s in shown):
            continue
        if path in (home, home / ".local") or path.parent == home:
            _warn_once("python-bind", "Sandbox: not binding %s for the network relay; it is too broad.", path)
            continue
        if path.exists():
            args += ["--ro-bind", str(path), str(path)]
    return args


def _proxy_args(proxy_dir: str) -> list[str]:
    """Binds the proxy's folder in and points the proxy variables at the relay."""
    url = f"http://127.0.0.1:{RELAY_PORT}"
    args = ["--ro-bind", proxy_dir, _NET_DIR]
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        args += ["--setenv", name, url]
    # localhost stays the sandbox's own, so a server a command starts can be
    # reached as usual; this machine is host.pos.internal, via the proxy.
    for name in ("NO_PROXY", "no_proxy"):
        args += ["--setenv", name, "localhost,127.0.0.1,::1"]
    return args + _python_binds()


def relay_command(command: str) -> list[str]:
    """`command`, run inside the sandbox behind the relay."""
    return [os.path.realpath(sys.executable), "-I", f"{_NET_DIR}/{netproxy.SandboxProxy.RELAY}",
            f"{_NET_DIR}/{netproxy.SandboxProxy.SOCKET}", str(RELAY_PORT), "/bin/sh", "-c", command]


def bwrap_args(
    folder: str,
    level: str = "strict",
    read_only: list[str] | None = None,
    *,
    write: list[str] | None = None,
    proxy_dir: str | None = None,
    tmp: str | None = None,
    folder_writable: bool = True,
) -> list[str]:
    """The bubblewrap command line that confines a shell command to `folder`.

    Args:
        folder: The open folder, the only writable place.
        level: The sandbox level (POS_SANDBOX). Only `network` shares the
            machine's network; the others have just their own loopback.
        read_only: Further folders commands may read -- the app's skills,
            whose scripts a skill tells the model to run. Mounted after the
            home folder is hidden, which would otherwise cover them again.
        write: Further folders commands may write (POS_SANDBOX_WRITE, as
            write_dirs checked them).
        proxy_dir: The proxy's folder, for `local` and `packages`.
        tmp: The chat's own folder to mount at /tmp, so files there last
            from one command to the next; None for a fresh, empty /tmp.
        folder_writable: False mounts the open folder read-only, with no
            extra writable folders (a read-only scheduled task); /tmp stays
            writable.
    """
    network = level == "network"
    root = Path(folder).resolve()
    home = Path.home().resolve()
    args = [
        "bwrap",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        *(["--bind", tmp, "/tmp"] if tmp else ["--tmpfs", "/tmp"]),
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
    # the open folder *is* home or home is "/". Under /home, all of /home:
    # other users' folders and whatever else lives there (shared projects,
    # docker data) are no business of a command either.
    if home not in (Path("/"), root):
        args += ["--tmpfs", str(home.parent if home.parent == Path("/home") else home)]
        for sub in _HOME_TOOLCHAINS:
            path = home / sub
            if path.is_dir():
                args += ["--ro-bind", str(path), str(path)]
    bind = "--bind" if folder_writable else "--ro-bind"
    args += [bind, str(root), str(root)]
    extra_write = [Path(w) for w in write or []] if folder_writable else []
    for path in extra_write:
        args += ["--bind", str(path), str(path)]
    if proxy_dir:
        args += _proxy_args(proxy_dir)
    # pos's own data (chats, OAuth tokens and clients, connector API keys,
    # the API token) is hidden wherever it is -- inside the open folder too;
    # mounted after the folder so it wins. Opening the data folder itself
    # (or one inside it) brings just that folder back.
    from pos import db

    data = Path(db.DB_DIR).resolve()
    if data.is_dir():
        args += ["--tmpfs", str(data)]
        if data == root or data in root.parents:
            args += [bind, str(root), str(root)]
    # Read-only extras after the folder, so they stay read-only even when the
    # folder contains them (working on pos itself).
    for extra in read_only or []:
        path = Path(extra).resolve()
        if path.is_dir():
            args += ["--ro-bind", str(path), str(path)]
    if folder_writable:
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
    for path in extra_write:
        args += _write_protection(path)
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
        level: str | None = None,
        read_only: list[str] | None = None,
        write: list[str] | None = None,
        stop: threading.Event | None = None,
        tmp_dir: str | None = None,
        folder_writable: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        # The sandbox level; network=True is the older way to say "network".
        self.level = level or ("network" if network else "strict")
        self.writable = list(write or [])
        self.read_only = list(read_only or [])
        # The reply's stop switch: set, it kills the command that is running.
        self.stop = stop
        # The chat's /tmp (see bwrap_args), and whether commands may change the folder.
        self.tmp_dir = tmp_dir
        self.folder_writable = folder_writable

    def execute(self, command: str, *, timeout: int | None = None) -> Any:
        if not command or not isinstance(command, str):
            return ExecuteResponse(output="Error: Command must be a non-empty string.", exit_code=1, truncated=False)
        st = status()
        if st.ok:
            proxy = proxy_for(self.level) if self.level in PROXIED else None
            args = bwrap_args(str(self.cwd), self.level, self.read_only, write=self.writable,
                              proxy_dir=str(proxy.dir) if proxy else None, tmp=self._tmp(),
                              folder_writable=self.folder_writable)
            inner = relay_command(command) if proxy else ["/bin/sh", "-c", command]
            return self._run(shlex.join([*args, *inner]), timeout=timeout)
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

    def _tmp(self) -> str | None:
        """The chat's /tmp folder, made if need be; None (a fresh tmpfs) if it can't be."""
        if not self.tmp_dir:
            return None
        tmp = Path(self.tmp_dir)
        try:
            tmp.mkdir(parents=True, exist_ok=True)
            # The proxy's folder is mounted at /tmp/.pos-net: never onto
            # something an earlier command left there.
            net = tmp / Path(_NET_DIR).name
            if net.is_symlink() or net.is_file():
                net.unlink()
            elif net.is_dir() and any(net.iterdir()):
                shutil.rmtree(net)
            os.utime(tmp)  # last used, for prune_tmp
        except OSError:
            return None
        return str(tmp)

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


# -- the chats' /tmp ----------------------------------------------------------

TMP_KEEP_DAYS = 7


def tmp_root() -> Path:
    """Where each chat's /tmp folder lives: in pos's data, hidden from commands."""
    from pos import db

    return Path(db.DB_DIR) / "shell-tmp"


def chat_tmp(thread_id: str | None) -> Path | None:
    """The folder mounted at /tmp for a chat's commands, or None."""
    if not thread_id:
        return None
    name = re.sub(r"[^A-Za-z0-9_-]", "_", thread_id)[:80]
    return tmp_root() / name


def remove_tmp(thread_id: str | None) -> None:
    """Deletes a chat's /tmp folder (the chat was deleted)."""
    tmp = chat_tmp(thread_id)
    if tmp is not None:
        shutil.rmtree(tmp, ignore_errors=True)


def prune_tmp(days: int = TMP_KEEP_DAYS) -> None:
    """Deletes the /tmp folders no command has used for `days` days."""
    root = tmp_root()
    if not root.is_dir():
        return
    cutoff = time.time() - days * 86400
    for tmp in root.iterdir():
        try:
            if tmp.is_dir() and not tmp.is_symlink() and tmp.stat().st_mtime < cutoff:
                shutil.rmtree(tmp, ignore_errors=True)
        except OSError:
            continue
