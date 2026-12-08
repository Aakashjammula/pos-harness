"""The allowlisting HTTP proxy behind the `local` and `packages` sandbox levels.

A sandboxed shell command has no network of its own (`--unshare-net`).
At these levels it gets one way out: this proxy, which pos runs in-process
on a Unix socket in a private folder. The socket is bound into the
sandbox, where sandbox_relay.py exposes it on 127.0.0.1 and the command's
HTTP_PROXY/HTTPS_PROXY point there. pip, uv, npm, curl and git honour
those; a tool that ignores them gets no network at all.

The proxy handles CONNECT (HTTPS, tunnelled as is) and plain HTTP with an
absolute URL. The requested host is checked against the allowlist before
anything is connected; refusals get a 403 that names the host and how to
allow it. The same approach as Claude Code's sandbox on Linux.
"""

from __future__ import annotations

import atexit
import dataclasses
import logging
import os
import re
import shutil
import socket
import socketserver
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# What `packages` allows: the Python, npm and Rust registries, and GitHub.
PACKAGE_DOMAINS = (
    "pypi.org", "files.pythonhosted.org",
    "registry.npmjs.org",
    "github.com", "codeload.github.com", "objects.githubusercontent.com",
    "crates.io", "static.crates.io", "index.crates.io",
)
# This machine. Reached on any port (LM Studio, a dev server, a database).
LOCALHOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Domains are reached on the web ports only.
WEB_PORTS = frozenset({80, 443})

_DOMAIN = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


def _host(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").lower()


def clean_domains(raw: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """POS_SANDBOX_DOMAINS entries that are host names or `*.` wildcards;
    others (URLs, ports, typos) are dropped with a warning."""
    kept = []
    for entry in raw:
        name = _host(entry)
        if _DOMAIN.match(name):
            kept.append(name)
        else:
            logger.warning("POS_SANDBOX_DOMAINS: %r is not a host name (like example.com or *.example.com); ignored.", entry)
    return tuple(dict.fromkeys(kept))


@dataclasses.dataclass(frozen=True)
class Allowlist:
    """Where a sandboxed command may connect through the proxy.

    Attributes:
        domains: Host names, reached on ports 80 and 443. `*.example.com`
            matches any name under example.com, not example.com itself.
        localhost: Whether this machine is reachable, on any port.
        closed_ports: Local ports that stay closed even so (pos's own server).
    """

    domains: tuple[str, ...] = ()
    localhost: bool = True
    closed_ports: frozenset[int] = frozenset()

    def allows(self, host: str, port: int) -> bool:
        host = _host(host)
        if host in LOCALHOSTS:
            return self.localhost and port not in self.closed_ports
        if port not in WEB_PORTS:
            return False
        for domain in self.domains:
            if domain.startswith("*."):
                if host.endswith(domain[1:]):
                    return True
            elif host == domain:
                return True
        return False


def allowlist_for(level: str, extra: tuple[str, ...] = (), pos_port: int | None = None) -> Allowlist | None:
    """The allowlist of a sandbox level; None for levels without the proxy."""
    if level not in ("local", "packages"):
        return None
    domains = (PACKAGE_DOMAINS if level == "packages" else ()) + clean_domains(extra)
    closed = frozenset({pos_port}) if pos_port else frozenset()
    return Allowlist(tuple(dict.fromkeys(domains)), localhost=True, closed_ports=closed)


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _splice(a: socket.socket, b: socket.socket) -> None:
    """Copies both ways until both sides are done."""
    back = threading.Thread(target=_pipe, args=(b, a), daemon=True)
    back.start()
    _pipe(a, b)
    back.join()


_HOP_HEADERS = {"proxy-connection", "proxy-authorization", "connection", "keep-alive"}


class _Handler(socketserver.StreamRequestHandler):
    rbufsize = 0  # unbuffered: bytes after the headers belong to the tunnel
    server: _Server

    def handle(self) -> None:
        self.connection.settimeout(30)  # for the request head only
        line = self.rfile.readline(8193).decode("latin-1").strip()
        parts = line.split()
        headers: list[str] = []
        while True:
            h = self.rfile.readline(8193)
            if not h or h in (b"\r\n", b"\n") or len(headers) > 100:
                break
            headers.append(h.decode("latin-1").rstrip("\r\n"))
        if len(parts) != 3:
            return self._reply(400, "Bad request.")
        method, target, version = parts
        if method.upper() == "CONNECT":
            host, _, port = target.rpartition(":")
            if not host or not port.isdigit():
                return self._reply(400, f"Bad CONNECT target {target!r}.")
            if not self._check(host, int(port)):
                return None
            upstream = self._connect(host, int(port))
            if upstream is None:
                return None
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        else:
            url = urlsplit(target)
            if url.scheme != "http" or not url.hostname:
                return self._reply(400, "This proxy takes http:// URLs, and CONNECT for https.")
            try:
                port = url.port or 80
            except ValueError:
                return self._reply(400, f"Bad port in {target!r}.")
            if not self._check(url.hostname, port):
                return None
            upstream = self._connect(url.hostname, port)
            if upstream is None:
                return None
            path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            kept = [h for h in headers if h.split(":", 1)[0].strip().lower() not in _HOP_HEADERS]
            head = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close", "", ""])
            upstream.sendall(head.encode("latin-1"))
        self.connection.settimeout(None)
        upstream.settimeout(None)
        try:
            _splice(self.connection, upstream)
        finally:
            upstream.close()
        return None

    def _check(self, host: str, port: int) -> bool:
        if self.server.allow.allows(host, port):
            return True
        self.server.denied(host, port)
        name = _host(host)
        hint = (
            f"Only ports 80 and 443 are open for {name}."
            if name not in LOCALHOSTS and any(self.server.allow.allows(name, p) for p in WEB_PORTS)
            else f"To allow it, add {name} to POS_SANDBOX_DOMAINS in pos's .env and restart pos."
        )
        self._reply(403, f"Blocked by the pos sandbox: {name}:{port} is not allowed ({self.server.level} level). {hint}")
        return False

    def _connect(self, host: str, port: int) -> socket.socket | None:
        try:
            return socket.create_connection((_host(host), port), timeout=15)
        except OSError as e:
            self._reply(502, f"pos sandbox proxy: could not connect to {host}:{port}: {e}")
            return None

    def _reply(self, code: int, text: str) -> None:
        reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}[code]
        body = (text + "\n").encode()
        try:
            self.wfile.write(
                f"HTTP/1.1 {code} {reason}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
            )
        except OSError:
            pass


# Linux only in practice (bubblewrap); the fallback just lets this module
# import where Python has no Unix sockets.
_UnixServer = getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)


class _Server(socketserver.ThreadingMixIn, _UnixServer):
    daemon_threads = True

    def __init__(self, path: str, allow: Allowlist, level: str) -> None:
        self.allow, self.level = allow, level
        self._denied: set[str] = set()
        self._lock = threading.Lock()
        super().__init__(path, _Handler)

    def denied(self, host: str, port: int) -> None:
        key = f"{_host(host)}:{port}"
        with self._lock:
            if key in self._denied:
                return
            self._denied.add(key)
        logger.warning("Sandbox (%s level) blocked a shell command's connection to %s.", self.level, key)

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        logger.debug("sandbox proxy: a connection failed", exc_info=True)


class SandboxProxy:
    """The proxy, listening on `socket_path` inside its own 0700 folder.

    The folder also holds a copy of the relay script, so binding the folder
    into the sandbox brings both. Stops with close() (or at exit).
    """

    SOCKET = "proxy.sock"
    RELAY = "relay.py"

    def __init__(self, allow: Allowlist, level: str) -> None:
        self.allow, self.level = allow, level
        # Short: a Unix socket's path is limited to ~100 bytes.
        base = "/tmp" if os.path.isdir("/tmp") else None
        self.dir = Path(tempfile.mkdtemp(prefix="pos-net-", dir=base))
        os.chmod(self.dir, 0o700)
        shutil.copyfile(Path(__file__).with_name("sandbox_relay.py"), self.dir / self.RELAY)
        self.socket_path = str(self.dir / self.SOCKET)
        self._server = _Server(self.socket_path, allow, level)
        self._thread = threading.Thread(target=self._server.serve_forever, name="pos-sandbox-proxy", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


_proxies: dict[tuple[Allowlist, str], SandboxProxy] = {}
_lock = threading.Lock()


def shared(allow: Allowlist, level: str) -> SandboxProxy:
    """The process's proxy for this allowlist, started on first use."""
    with _lock:
        proxy = _proxies.get((allow, level))
        if proxy is None:
            proxy = _proxies[(allow, level)] = SandboxProxy(allow, level)
            logger.info("Sandbox proxy (%s level) started on %s.", level, proxy.socket_path)
        return proxy


@atexit.register
def close_all() -> None:
    with _lock:
        for proxy in _proxies.values():
            try:
                proxy.close()
            except OSError:
                pass
        _proxies.clear()
