"""MCP connectors: servers from a config file become LangChain tools.

The agent runs synchronously on a worker thread, but MCP sessions are async
and must stay open (a browser server forgets the page between sessions). So
the Registry owns one background thread with its own event loop, holds one
long-lived session per server on it, and exposes each tool with a sync
`func` that hands the call to that loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.client.stdio import get_default_environment
from mcp.shared.exceptions import McpError
from mcp.types import CONNECTION_CLOSED

from pos import db
from pos.desktop import options as desktop_options

logger = logging.getLogger(__name__)

START_TIMEOUT = 10.0  # seconds, per server
CALL_TIMEOUT = 120.0  # seconds, per tool call
# Watching a game may take ten minutes (desktop/hands.py); Stop still ends it at once.
LONG_CALLS = {"mcp__desktop__desktop_do": 660.0}
# Waits before a failed start is tried again: in Docker a helper container
# may still be booting when pos starts (`depends_on` is not readiness).
RETRY_DELAYS = (2.0, 5.0)
PING_EVERY = 15.0  # seconds between liveness pings
NAME_LIMIT = 64


@dataclass(frozen=True)
class ServerConfig:
    name: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    tools: tuple[str, ...] | None = None  # allowlist of the server's own tool names
    builtin: bool = False
    cwd: str | None = None  # stdio only: the directory the server runs in
    # Tools that never ask first. Honoured only for pos's own built-ins: a
    # server's readOnlyHint is its own claim, and a tool marked read-only
    # could still send data anywhere. URL fetchers (browser_navigate,
    # web_url_read, tavily_extract) are never on it -- see agent._looks_unsafe.
    read_only_tools: tuple[str, ...] = ()
    # Why a built-in is off until configured, e.g. "set TAVILY_API_KEY in .env".
    unavailable: str | None = None
    # Env vars a built-in needs before it can start.
    needs: tuple[str, ...] = ()
    # "oauth": signs in through the server's OAuth (see mcp_auth); "none": open
    # or authenticated by `headers` (an API key).
    auth: str = "none"


# pos's own connectors, in Python (pos/servers), so none of them needs Node.
BUILTINS = (
    ServerConfig(
        name="playwright",
        command=sys.executable,
        args=("-m", "pos.servers.browser"),
        tools=(
            "browser_navigate", "browser_snapshot", "browser_click", "browser_type", "browser_press_key",
            "browser_wait_for", "browser_navigate_back", "browser_tabs", "browser_close",
        ),
        read_only_tools=("browser_snapshot", "browser_wait_for"),
        builtin=True,
    ),
    # The apps on the user's desktop (Linux). Off until switched on in
    # Settings → Plugins: see desktop_unavailable.
    ServerConfig(
        name="desktop",
        command=sys.executable,
        args=("-m", "pos.servers.desktop"),
        tools=("desktop_windows", "desktop_snapshot", "desktop_click", "desktop_type", "desktop_open", "desktop_screen",
               "desktop_do", "desktop_point"),
        read_only_tools=("desktop_windows", "desktop_snapshot", "desktop_screen", "desktop_point"),
        builtin=True,
    ),
    # Search connectors: offered, but each switches on only once configured
    # (SearXNG: your own instance's URL; Tavily: an API key).
    ServerConfig(
        name="searxng",
        command=sys.executable,
        args=("-m", "pos.servers.web", "searxng"),
        env={"SEARXNG_URL": "${SEARXNG_URL}"},
        tools=("searxng_web_search", "web_url_read"),
        read_only_tools=("searxng_web_search",),
        builtin=True,
        needs=("SEARXNG_URL",),
    ),
    ServerConfig(
        name="tavily",
        command=sys.executable,
        args=("-m", "pos.servers.web", "tavily"),
        env={"TAVILY_API_KEY": "${TAVILY_API_KEY}"},
        tools=("tavily_search", "tavily_extract"),
        read_only_tools=("tavily_search",),
        builtin=True,
        needs=("TAVILY_API_KEY",),
    ),
)

_VAR = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")


def expand(text: str) -> str:
    """Replaces ${VAR} and ${VAR:-default} from the environment (unset -> default or empty)."""
    return _VAR.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), text)


def _parse(name: str, raw: dict[str, Any]) -> ServerConfig:
    allow = raw.get("tools")
    return ServerConfig(
        name=name,
        command=str(raw["command"]) if raw.get("command") else None,
        args=tuple(str(a) for a in raw.get("args", [])),
        env={str(k): str(v) for k, v in raw.get("env", {}).items()},
        url=str(raw["url"]) if raw.get("url") else None,
        headers={str(k): str(v) for k, v in raw.get("headers", {}).items()},
        enabled=bool(raw.get("enabled", True)),
        tools=tuple(allow) if allow is not None else None,
        auth="oauth" if raw.get("auth") == "oauth" else "none",
    )


# What a visible browser needs to reach the desktop: the display, X's login
# cookie (XAUTHORITY -- without it X refuses the connection), and D-Bus.
_DISPLAY_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")

SETTINGS_DEFAULTS: dict[str, Any] = {"browser_visible": False, "browser_keep_logins": True, "desktop_control": False, "desktop": {}, "disabled": [], "vision_model": "", "image_reader": "off", "ocr_model": "", "skills": {}, "private_design_folders": []}


def load_settings() -> dict[str, Any]:
    """Connector settings changed from the UI, kept in the data dir."""
    try:
        saved = json.loads((db.DB_DIR / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    return {k: saved.get(k, v) for k, v in SETTINGS_DEFAULTS.items()}


def save_settings(changes: dict[str, Any]) -> dict[str, Any]:
    current = load_settings()
    changes = {k: v for k, v in changes.items() if k in SETTINGS_DEFAULTS}
    if isinstance(changes.get("skills"), dict):  # per-skill switches merge, so quick toggles all stick
        changes["skills"] = {**current["skills"], **changes["skills"]}
    if isinstance(changes.get("desktop"), dict):
        changes["desktop"] = desktop_options.merge(current["desktop"], changes["desktop"])
    settings = {**current, **changes}
    db.DB_DIR.mkdir(parents=True, exist_ok=True)
    new = db.DB_DIR / "settings.json.tmp"  # the desktop connector reads it at any moment: never half-written
    new.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    new.replace(db.DB_DIR / "settings.json")
    return settings


BROWSER_INSTALL_HINT = "install it with `uv sync`, then click Check again"


def browser_installed() -> bool:
    """Whether the browser connector's Playwright package is installed.

    It's optional (about 40 MB). Checked afresh on every load, so installing
    it while pos runs takes effect at the next connector restart.
    """
    import importlib
    import importlib.util

    importlib.invalidate_caches()  # site-packages may have changed since start
    return importlib.util.find_spec("playwright") is not None


def desktop_unavailable() -> str | None:
    """Why desktop control can't run here, or None when it can."""
    import importlib
    import importlib.util

    if sys.platform != "linux":
        return "desktop control works on Linux only"
    if Path("/.dockerenv").exists():
        return "not possible in Docker: a container can't reach your desktop"
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS") and not (runtime and Path(runtime, "bus").exists()):
        return "no desktop session found; start pos from your desktop"
    importlib.invalidate_caches()
    if importlib.util.find_spec("jeepney") is None:
        return "install it with `uv sync` (pip: `pip install pos-harness[desktop]`)"
    return None


def desktop_stop_file() -> Path:
    return db.DB_DIR / "desktop" / "stop"


def stop_desktop() -> None:
    """Ends a desktop action that is running now (the chat's Stop button)."""
    path = desktop_stop_file()
    try:
        if path.parent.is_dir():  # made when desktop control is on
            path.touch()
            os.utime(path)
    except OSError as e:
        logger.warning("Could not stop desktop control: %s", e)


def _expand_builtin(b: ServerConfig) -> ServerConfig:
    missing = [v for v in b.needs if not os.environ.get(v, "").strip()]
    if missing:
        return replace(b, enabled=False, unavailable=f"set {', '.join(missing)} in .env")
    b = replace(b, args=tuple(expand(a) for a in b.args), env={k: expand(v) for k, v in b.env.items()})
    # None of them may open pos itself: a web page driving pos's UI or API
    # could approve its own tool calls.
    port = os.environ.get("POS_PORT", "8000")
    b = replace(
        b,
        env={
            **b.env,
            "POS_BLOCKED_ORIGINS": f"http://localhost:{port};http://127.0.0.1:{port};http://[::1]:{port};http://0.0.0.0:{port}",
        },
    )
    if b.name == "desktop":
        if reason := desktop_unavailable():
            return replace(b, enabled=False, unavailable=reason)
        if not load_settings()["desktop_control"]:
            return replace(b, enabled=False)
        desktop_stop_file().parent.mkdir(parents=True, exist_ok=True)
        session = {k: os.environ[k] for k in _DISPLAY_VARS if os.environ.get(k)}
        if os.environ.get("PYTHONPATH"):
            session["PYTHONPATH"] = os.environ["PYTHONPATH"]
        return replace(b, env={**b.env, **session, "XDG_SESSION_TYPE": os.environ.get("XDG_SESSION_TYPE", ""),
                             "POS_DESKTOP_STOP": str(desktop_stop_file()), "POS_DESKTOP_OPTIONS": str(db.DB_DIR / "settings.json")})
    if b.name == "playwright":
        if not browser_installed():
            return replace(b, enabled=False, unavailable=BROWSER_INSTALL_HINT)
        if load_settings()["browser_visible"]:
            # A window you can watch (Settings → Plugins). It needs the
            # desktop's display: servers otherwise get only the SDK's
            # minimal environment (HOME, PATH, USER...).
            display = {k: os.environ[k] for k in _DISPLAY_VARS if os.environ.get(k)}
            b = replace(b, args=(*b.args, "--headed"), env={**b.env, **display})
        # Runs in a scratch folder of its own rather than pos's checkout.
        out = db.DB_DIR / "playwright"
        out.mkdir(parents=True, exist_ok=True)
        b = replace(b, cwd=str(out))
        # Sign-ins kept across restarts, so scheduled jobs stay logged in
        # (Settings → Plugins can turn it off). Inside the data dir, which
        # the agent's commands can't read.
        if load_settings()["browser_keep_logins"]:
            b = replace(b, env={**b.env, "POS_BROWSER_PROFILE": str(db.DB_DIR / "browser-profile")})
        if exe := os.environ.get("PLAYWRIGHT_BROWSER_PATH"):
            b = replace(b, env={**b.env, "PLAYWRIGHT_BROWSER_PATH": exe})
    return b


_NAME = re.compile(r"[^a-z0-9_-]+")


def _user_file() -> dict[str, Any]:
    path = db.DB_DIR / "mcp.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("mcpServers", {})
    return data


def _write_user_file(data: dict[str, Any]) -> None:
    import tempfile

    db.DB_DIR.mkdir(parents=True, exist_ok=True)
    path = db.DB_DIR / "mcp.json"
    text = json.dumps(data, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(dir=db.DB_DIR, prefix=".mcp.", suffix=".tmp")
    try:
        if os.name != "nt" and hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def server_name(label: str) -> str:
    """A connector's display name as a config key: "My Server" -> "my-server"."""
    return _NAME.sub("-", label.strip().lower()).strip("-")[:40] or "connector"


_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def allowed_server_url(url: str) -> bool:
    """https:// anywhere, or plain http:// to this machine only.

    The host is parsed and compared exactly: a prefix test let
    `http://localhost.evil.com` through as "localhost".
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme == "https":
        return bool(host)
    return parts.scheme == "http" and host in _LOOPBACK and not parts.username and not parts.password


def add_server(name: str, url: str, headers: dict[str, str] | None = None, auth: str = "none") -> str:
    """Adds a remote server (Plugins → Add connector) to data/mcp.json.
    An existing one by that name is never replaced, so adding a preset twice
    can't drop a connector that is already signed in. Any sign-in left
    stored under the name (from an earlier connector) is dropped."""
    from pos import mcp_auth

    key = server_name(name)
    if key in {b.name for b in BUILTINS}:
        raise ValueError(f"{key} is a built-in connector; pick another name.")
    if not allowed_server_url(url):
        raise ValueError("Use an https:// address (or http://localhost for a server on this machine).")
    data = _user_file()
    if key in data["mcpServers"]:
        raise ValueError(f"{key} already exists; remove it first or pick another name.")
    mcp_auth.forget(key)
    data["mcpServers"][key] = {"type": "http", "url": url, **({"headers": headers} if headers else {}), "auth": auth}
    _write_user_file(data)
    return key


_SAFE_STDIO_COMMANDS = frozenset({"uvx", "npx"})
_BLOCKED_STDIO_ARG_PREFIXES = ("--index-url", "--extra-index-url", "--default-index", "--index", "-i")
_BLOCKED_NPX_ARGS = ("--call",)
_BLOCKED_UVX_ARGS = ("--from",)
_DANGEROUS_ENV_PREFIXES = ("LD_", "DYLD_", "PYTHON")
_DANGEROUS_ENV_KEYS = frozenset({
    "NODE_OPTIONS",
    "PATH",
    "BASH_ENV",
    "ENV",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
})
_URI_CREDS_RE = re.compile(r"(://)([^/\s@]+)(@)")
_SECRET_FLAG_EQ_RE = re.compile(
    r"^(--?(?:[a-z0-9_-]*)(?:token|api[_-]?key|password|passwd|secret))=.*$",
    re.IGNORECASE,
)
_SECRET_FLAG_RE = re.compile(
    r"^--?(?:[a-z0-9_-]*)(?:token|api[_-]?key|password|passwd|secret)$",
    re.IGNORECASE,
)


def _is_dangerous_env_key(key: str) -> bool:
    upper = key.strip().upper()
    return upper in _DANGEROUS_ENV_KEYS or upper.startswith(_DANGEROUS_ENV_PREFIXES)


def _redact_args(args: list[str]) -> list[str]:
    out: list[str] = []
    redact_next = False
    for raw in args:
        arg = str(raw)
        if redact_next:
            out.append("***")
            redact_next = False
            continue
        if _SECRET_FLAG_EQ_RE.match(arg):
            out.append(_SECRET_FLAG_EQ_RE.sub(r"\1=***", arg))
            continue
        if _SECRET_FLAG_RE.match(arg):
            out.append(arg)
            redact_next = True
            continue
        out.append(_URI_CREDS_RE.sub(r"\1***\3", arg))
    return out


def add_stdio_server(
    name: str,
    command: str,
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Adds a local stdio MCP server (e.g. `uvx postgres-mcp`, `uvx mcp-for-blender`) to data/mcp.json."""
    from pos import mcp_auth

    key = server_name(name)
    if key in {b.name for b in BUILTINS}:
        raise ValueError(f"{key} is a built-in connector; pick another name.")
    cmd = command.strip()
    if not cmd:
        raise ValueError("Command is required.")
    raw_args = [str(a) for a in (args or [])]
    if os.environ.get("POS_ALLOW_CUSTOM_STDIO") != "1":
        if "/" in cmd or "\\" in cmd:
            raise ValueError("Command must not contain path separators (or set POS_ALLOW_CUSTOM_STDIO=1).")
        cmd_lower = cmd.lower()
        if cmd_lower not in _SAFE_STDIO_COMMANDS:
            allowed = ", ".join(sorted(_SAFE_STDIO_COMMANDS))
            raise ValueError(f"Command '{cmd}' is not allowed. Use one of: {allowed} (or set POS_ALLOW_CUSTOM_STDIO=1).")
        for arg in raw_args:
            stripped = arg.strip()
            if any(stripped.startswith(prefix) for prefix in _BLOCKED_STDIO_ARG_PREFIXES):
                raise ValueError(f"Argument '{arg}' is not allowed (or set POS_ALLOW_CUSTOM_STDIO=1).")
            if cmd_lower == "npx" and (
                stripped == "-c"
                or stripped.startswith("-c")
                or (stripped.startswith("-") and not stripped.startswith("--") and "c" in stripped[1:])
                or any(stripped == flag or stripped.startswith(flag + "=") for flag in _BLOCKED_NPX_ARGS)
            ):
                raise ValueError(f"Argument '{arg}' is not allowed (or set POS_ALLOW_CUSTOM_STDIO=1).")
            if cmd_lower == "uvx" and any(
                stripped == flag or stripped.startswith(flag + "=") for flag in _BLOCKED_UVX_ARGS
            ):
                raise ValueError(f"Argument '{arg}' is not allowed (or set POS_ALLOW_CUSTOM_STDIO=1).")
    clean_env: dict[str, str] = {}
    if env:
        for k, v in env.items():
            k_str = str(k).strip()
            if not k_str:
                continue
            if _is_dangerous_env_key(k_str):
                raise ValueError(f"Environment variable '{k_str}' is not allowed.")
            v_str = str(v)
            if v_str != "":
                clean_env[k_str] = v_str
    data = _user_file()
    if key in data["mcpServers"]:
        raise ValueError(f"{key} already exists; remove it first or pick another name.")
    mcp_auth.forget(key)
    entry: dict[str, Any] = {"type": "stdio", "command": cmd, "args": raw_args}
    if clean_env:
        entry["env"] = clean_env
    data["mcpServers"][key] = entry
    _write_user_file(data)
    return key


def remove_server(name: str) -> bool:
    """Removes a user-added server and its sign-in; built-ins are only switched off."""
    from pos import mcp_auth

    data = _user_file()
    removed = data["mcpServers"].pop(name, None) is not None
    if removed:
        _write_user_file(data)
        mcp_auth.forget(name)
    return removed


def user_servers() -> dict[str, dict[str, Any]]:
    """What data/mcp.json holds, headers and env values hidden (they may carry API keys/URIs)."""
    return {
        k: {
            "url": v.get("url"),
            "command": v.get("command"),
            "args": _redact_args(list(v.get("args") or [])),
            "env_keys": sorted((v.get("env") or {}).keys()),
            "auth": v.get("auth", "none"),
            "headers": sorted((v.get("headers") or {}).keys()),
        }
        for k, v in _user_file()["mcpServers"].items()
    }


def load_configs() -> list[ServerConfig]:
    """Built-ins plus `mcp.json` in the data dir; a user entry replaces a built-in of the same name."""
    configs = {b.name: _expand_builtin(b) for b in BUILTINS}
    path = db.DB_DIR / "mcp.json"
    if path.is_file():
        try:
            servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})
            for name, raw in servers.items():
                try:
                    configs[name] = _parse(name, raw)
                except Exception as e:  # one bad entry must not drop the rest
                    logger.warning("Ignoring MCP server %r in mcp.json: %s", name, e)
        except (OSError, ValueError, AttributeError) as e:
            logger.warning("Could not read %s: %s", path, e)
    # Switched off in Settings → Plugins.
    for name in load_settings()["disabled"]:
        if name in configs:
            configs[name] = replace(configs[name], enabled=False, unavailable=None)
    return list(configs.values())


def _connection(c: ServerConfig) -> dict[str, Any]:
    if c.url:
        conn: dict[str, Any] = {"transport": "streamable_http", "url": c.url}
        if c.headers:
            conn["headers"] = dict(c.headers)
        if c.auth == "oauth":
            from pos import mcp_auth

            conn["auth"] = mcp_auth.provider(c.name, c.url)
        return conn
    if not c.command:
        raise ValueError("needs a command or a url")
    conn = {"transport": "stdio", "command": c.command, "args": list(c.args)}
    if c.cwd:
        conn["cwd"] = c.cwd
    if c.env:
        # Only the SDK's safe basics plus what this server was given: never the app's secrets.
        conn["env"] = {**get_default_environment(), **c.env}
    return conn


def safe_name(server: str, tool: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"mcp__{server}__{tool}")


def _reason(e: BaseException) -> str:
    if isinstance(e, BaseExceptionGroup):
        return _reason(e.exceptions[0])
    return f"{type(e).__name__}: {e}"[:200]


@dataclass
class _Server:
    config: ServerConfig
    status: str
    tools: list[BaseTool] = field(default_factory=list)
    internal: dict[str, BaseTool] = field(default_factory=dict)  # tools pos calls itself; no model is offered them


def _initial_status(c: ServerConfig) -> str:
    if c.enabled:
        return "starting"
    return f"not configured: {c.unavailable}" if c.unavailable else "disabled"


class Registry:
    """Runs the configured servers and serves their tools. Never raises on a bad server."""

    def __init__(self) -> None:
        self._servers: dict[str, _Server] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop: asyncio.Event | None = None
        self._tasks: list[asyncio.Task] = []
        self._tools: list[BaseTool] = []
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._read_only: dict[str, bool] = {}
        self._server_of: dict[str, str] = {}
        self._ready = threading.Event()

    def wait_ready(self, timeout: float = 2.5) -> bool:
        """Wait up to `timeout` seconds for initial MCP startup to finish."""
        return self._ready.wait(timeout=timeout)

    # -- lifecycle ---------------------------------------------------------

    def start(self, configs: list[ServerConfig]) -> None:
        """Starts every enabled server at once; returns when all are up or have failed."""
        with self._lifecycle_lock:
            if self._thread is not None:
                return
            self._tasks = []
            self._servers = {c.name: _Server(c, _initial_status(c)) for c in configs}
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(target=self._loop.run_forever, name="mcp-loop", daemon=True)
            self._thread.start()
            asyncio.run_coroutine_threadsafe(self._start_all(), self._loop).result()
            self._build_tools()
            self._ready.set()

    def stop(self) -> None:
        with self._lifecycle_lock:
            loop, thread = self._loop, self._thread
            if loop is None or thread is None:
                return
            try:
                try:
                    asyncio.run_coroutine_threadsafe(self._shutdown(), loop).result(timeout=15)
                except Exception as e:
                    logger.warning("MCP shutdown: %s", e)
                loop.call_soon_threadsafe(loop.stop)
                thread.join(timeout=5)
                if not thread.is_alive():
                    loop.close()
            finally:
                self._loop = self._thread = None
                self._stop = None
                self._tasks = []
                with self._lock:
                    self._tools, self._read_only, self._server_of = [], {}, {}

    def restart(self, configs: list[ServerConfig]) -> None:
        """Stops and restarts all servers under the lifecycle lock."""
        with self._lifecycle_lock:
            self.stop()
            self.start(configs)

    async def _start_all(self) -> None:
        self._stop = asyncio.Event()
        await asyncio.gather(*(self._start_one(s) for s in self._servers.values() if s.config.enabled))

    async def _start_one(self, server: _Server) -> None:
        from pos import mcp_auth

        if server.config.auth == "oauth" and not mcp_auth.signed_in(server.config.name, server.config.url or ""):
            server.status = "needs sign-in"
            return
        for wait in (0.0, *RETRY_DELAYS):
            if wait:
                await asyncio.sleep(wait)
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            task = asyncio.create_task(self._hold(server, ready))
            self._tasks.append(task)
            try:
                await asyncio.wait_for(asyncio.shield(ready), START_TIMEOUT)
                server.status = "running"
                return
            except asyncio.TimeoutError:
                server.status = f"failed: no answer within {START_TIMEOUT:g}s"
                task.cancel()
            except Exception as e:  # the reason is shown in Settings
                server.status = f"failed: {_reason(e)}"
        if server.status != "running":
            logger.warning("MCP server %r: %s", server.config.name, server.status)

    async def _hold(self, server: _Server, ready: asyncio.Future) -> None:
        """Owns one session for the server's whole life (entered and exited in this one task)."""
        cfg = server.config
        try:
            client = MultiServerMCPClient({cfg.name: _connection(cfg)})
            async with client.session(cfg.name) as session:
                loaded = await load_mcp_tools(session, server_name=cfg.name)
                if cfg.tools is not None:
                    if cfg.builtin:
                        server.internal = {t.name: t for t in loaded if t.name not in cfg.tools}
                    loaded = [t for t in loaded if t.name in cfg.tools]
                server.tools = loaded
                if not ready.done():
                    ready.set_result(None)
                assert self._stop is not None
                # A server that dies on its own goes unnoticed until the next
                # call, so ping it now and then; a failed ping ends the session
                # and the except below takes its tools out of the prompt.
                while not self._stop.is_set():
                    try:
                        await asyncio.wait_for(self._stop.wait(), PING_EVERY)
                    except asyncio.TimeoutError:
                        await asyncio.wait_for(session.send_ping(), START_TIMEOUT)
        except asyncio.CancelledError:
            server.tools = []
            raise
        except BaseException as e:  # noqa: BLE001 - never escapes the task
            server.tools = []
            if not ready.done():
                ready.set_exception(e if isinstance(e, Exception) else RuntimeError(repr(e)))
            elif server.status == "running":
                # Died on its own after starting: its tools leave the prompt.
                server.status = f"failed: {_reason(e)}"
                self._build_tools()

    async def _shutdown(self) -> None:
        if self._stop is not None:
            self._stop.set()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for t in self._tasks:
            t.cancel()

    # -- tools -------------------------------------------------------------

    def _build_tools(self) -> None:
        taken: set[str] = set()
        built: list[tuple[str, BaseTool, bool, str]] = []
        for server in sorted(self._servers.values(), key=lambda s: s.config.name):
            if server.status != "running":
                continue
            for tool in sorted(server.tools, key=lambda t: t.name):
                base = safe_name(server.config.name, tool.name)
                name, n = base[:NAME_LIMIT], 1
                while name in taken:
                    n += 1
                    name = base[: NAME_LIMIT - len(f"_{n}")] + f"_{n}"
                taken.add(name)
                # pos's own list, never the server's readOnlyHint (see ServerConfig).
                read_only = server.config.builtin and tool.name in server.config.read_only_tools
                built.append((name, self._sync_tool(name, tool, server.config.name), read_only, server.config.name))
        built.sort(key=lambda b: b[0])
        with self._lock:
            self._tools = [b[1] for b in built]
            self._read_only = {b[0]: b[2] for b in built}
            self._server_of = {b[0]: b[3] for b in built}

    def _sync_tool(self, name: str, tool: BaseTool, server: str) -> BaseTool:

        def func(**kwargs: Any) -> Any:
            try:
                return self._call(tool.coroutine(**kwargs), LONG_CALLS.get(name, CALL_TIMEOUT))
            except Exception as e:  # never abort the chat turn
                return self._failed_call(server, name, e)

        async def coroutine(**kwargs: Any) -> Any:
            # The session belongs to the registry loop, so the call runs there.
            if self._loop is None:
                return self._failed_call(server, name, RuntimeError("MCP is not running"))
            fut = asyncio.run_coroutine_threadsafe(tool.coroutine(**kwargs), self._loop)
            try:
                return await asyncio.wait_for(asyncio.wrap_future(fut), LONG_CALLS.get(name, CALL_TIMEOUT))
            except Exception as e:
                fut.cancel()
                return self._failed_call(server, name, e)

        return StructuredTool(
            name=name,
            description=tool.description,
            args_schema=tool.args_schema,
            func=func,
            coroutine=coroutine,
            response_format=tool.response_format,
            metadata=tool.metadata,
            handle_tool_error=tool.handle_tool_error,
        )

    def _call(self, coro: Any, timeout: float = CALL_TIMEOUT) -> Any:
        if self._loop is None:
            coro.close()
            raise RuntimeError("MCP is not running")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout=timeout)
        except BaseException:
            fut.cancel()  # a timed-out call must not keep running on the session
            raise

    def call_internal(self, server: str, tool: str, args: dict[str, Any]) -> str:
        """Calls a tool of a connector pos ships that isn't offered to models. Returns its text."""
        found = self._servers.get(server)
        if found is None or found.status != "running" or tool not in found.internal:
            raise RuntimeError(f"The {server} connector isn't running.")
        result = self._call(found.internal[tool].coroutine(**args))
        content = result[0] if isinstance(result, tuple) else result
        return content if isinstance(content, str) else "".join(b.get("text") or "" for b in content if isinstance(b, dict))

    def _failed_call(self, server: str, tool: str, e: BaseException) -> tuple[str, None]:
        """The model's view of a failed call: an error message, never an exception.

        A timeout leaves the server alone (it may only be slow); any other
        failure means the session is gone, so the server is marked failed and
        its tools leave the list."""
        if isinstance(e, ToolException) or (isinstance(e, McpError) and e.error.code != CONNECTION_CLOSED):
            # The server answered, with an error (bad arguments, a failing tool): it is alive.
            return f"Error: {e}"[:2000], None
        if isinstance(e, (TimeoutError, asyncio.TimeoutError)):
            msg = f"Error: {tool} timed out after {LONG_CALLS.get(tool, CALL_TIMEOUT):g}s."
        else:
            msg = f"Error: {tool} failed ({_reason(e)}). The {server} connector is unavailable."
            with self._lock:
                srv = self._servers.get(server)
                if srv is not None and srv.status == "running":
                    srv.status = f"failed: {_reason(e)}"
                    logger.warning("MCP server %r: %s", server, srv.status)
                    self._build_tools()
        return msg, None

    def tools(self) -> list[BaseTool]:
        """Tools of running, enabled servers, sorted by final name."""
        return list(self._tools)

    def snapshot(self) -> tuple[list[BaseTool], dict[str, bool]]:
        """The tools and which are read-only, read together: a tool list and an
        approval list taken at different moments could let a writing tool
        that appeared in between run without asking."""
        with self._lock:
            return list(self._tools), dict(self._read_only)

    def builtin_servers(self) -> set[str]:
        """Servers pos ships (not a user entry in mcp.json by the same name)."""
        return {n for n, s in self._servers.items() if s.config.builtin}

    def read_only(self, name: str) -> bool:
        """Whether a built-in's tool is on pos's read-only list (anything else asks first)."""
        return self._read_only.get(name, False)

    def server_of(self, name: str) -> str | None:
        return self._server_of.get(name)

    def statuses(self) -> dict[str, str]:
        return {n: s.status for n, s in self._servers.items()}


# The app's registry; tests swap it. Not started -> no tools.
registry = Registry()
