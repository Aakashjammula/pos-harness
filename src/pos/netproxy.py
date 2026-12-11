"""The allowlisting HTTP proxy behind the `local` and `packages` sandbox levels.

A sandboxed shell command has no network of its own (`--unshare-net`).
At these levels it gets one way out: this proxy, which pos runs in-process
on a Unix socket in a private folder. The socket is bound into the
sandbox, where sandbox_relay.py exposes it on 127.0.0.1 and the command's
HTTP_PROXY/HTTPS_PROXY point there. pip, uv, npm, curl and git honour
those; a tool that ignores them gets no network at all.

`localhost` inside the sandbox is the sandbox's own (NO_PROXY keeps it
there), so a server the command starts is reachable as usual. This
machine's services are reached as HOST_ALIAS, and only on the ports
POS_SANDBOX_PORTS opens; pos's own port is always closed.

The proxy handles CONNECT (HTTPS, tunnelled as is) and plain HTTP with an
absolute URL. The requested host is checked against the allowlist before
anything is connected, and a name that resolves to a private, loopback or
link-local address is refused (no DNS rebinding into the LAN). Refusals
get a 403 that says why and how to allow it. The same approach as Claude
Code's sandbox on Linux.
"""

from __future__ import annotations

import atexit
import dataclasses
import ipaddress
import logging
import os
import re
import shutil
import socket
import socketserver
import stat
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# What `packages` allows: the Python, npm and Rust registries, and GitHub.
PACKAGE_DOMAINS = (
    "pypi.org", "files.pythonhosted.org",
    "registry.npmjs.org",
    "github.com", "codeload.github.com", "objects.githubusercontent.com",
    "raw.githubusercontent.com", "release-assets.githubusercontent.com",
    "crates.io", "static.crates.io", "index.crates.io",
)
# The name this machine has inside the sandbox; the proxy connects it to
# 127.0.0.1. Plain `localhost` there is the sandbox's own loopback.
HOST_ALIAS = "host.pos.internal"
LOCALHOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Domains are reached on the web ports only.
WEB_PORTS = frozenset({80, 443})
# Connections served at once, and how long one may sit idle.
MAX_CONNECTIONS = 256
IDLE_TIMEOUT = 300.0

_DOMAIN = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


def _host(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").lower()


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


def clean_domains(raw: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """POS_SANDBOX_DOMAINS entries that are host names or `*.` wildcards;
    others (URLs, ports, IP addresses, typos) are dropped with a warning."""
    kept = []
    for entry in raw:
        name = _host(entry)
        if _DOMAIN.match(name) and not _is_ip(name):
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
        ports: This machine's ports, reached as HOST_ALIAS.
        closed_ports: This machine's ports that stay closed even if listed
            (pos's own server).
    """

    domains: tuple[str, ...] = ()
    ports: frozenset[int] = frozenset()
    closed_ports: frozenset[int] = frozenset()

    def _listed(self, name: str) -> bool:
        return any(name.endswith(d[1:]) if d.startswith("*.") else name == d for d in self.domains)

    def refusal(self, host: str, port: int) -> str | None:
        """Why the proxy won't connect to host:port, or None if it will."""
        name = _host(host)
        if not 1 <= port <= 65535:
            return f"{port} is not a port."
        if name == HOST_ALIAS:
            if port in self.closed_ports:
                return f"port {port} is pos's own server; shell commands can't open it."
            if port in self.ports:
                return None
            return (f"port {port} of this machine is not open to the sandbox. To allow it, add {port} to "
                    "POS_SANDBOX_PORTS in pos's .env and restart pos.")
        if name in LOCALHOSTS or name.endswith(".localhost") or _is_ip(name):
            return (f"this machine is reachable only as {HOST_ALIAS} (localhost is the sandbox's own), "
                    "and other hosts only by name.")
        if port not in WEB_PORTS:
            return f"only ports 80 and 443 are open to {'it' if self._listed(name) else 'other hosts'}."
        if self._listed(name):
            return None
        return f"to allow it, add {name} to POS_SANDBOX_DOMAINS in pos's .env and restart pos."

    def allows(self, host: str, port: int) -> bool:
        return self.refusal(host, port) is None


def allowlist_for(level: str, extra: tuple[str, ...] = (), ports: frozenset[int] = frozenset(),
                  closed: frozenset[int] = frozenset()) -> Allowlist | None:
    """The allowlist of a sandbox level; None for levels without the proxy."""
    if level not in ("local", "packages"):
        return None
    domains = (PACKAGE_DOMAINS if level == "packages" else ()) + clean_domains(extra)
    return Allowlist(tuple(dict.fromkeys(domains)), frozenset(ports) - closed, frozenset(closed))


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:  # includes the idle timeout
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _splice(a: socket.socket, b: socket.socket) -> None:
    """Copies both ways until both sides are done or idle too long."""
    for s in (a, b):
        s.settimeout(IDLE_TIMEOUT)
    back = threading.Thread(target=_pipe, args=(b, a), daemon=True)
    back.start()
    _pipe(a, b)
    back.join()


class Refused(Exception):
    """The proxy won't connect; the message says why."""

    def __init__(self, code: int, text: str) -> None:
        super().__init__(text)
        self.code = code


def open_upstream(allow: Allowlist, host: str, port: int) -> socket.socket:
    """Connects to an allowed host:port. HOST_ALIAS is this machine's
    127.0.0.1; any other name must resolve to public addresses only, and is
    connected by the address checked, so it can't change in between.

    Raises:
        Refused: With a 403 (not allowed) or 502 (could not connect).
    """
    name = _host(host)
    if name == HOST_ALIAS:
        targets = ["127.0.0.1"]
    else:
        try:
            infos = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise Refused(502, f"pos sandbox proxy: could not resolve {name}: {e}") from None
        targets = list(dict.fromkeys(str(info[4][0]) for info in infos))
        private = [ip for ip in targets if not _is_public(ip)]
        if private or not targets:
            raise Refused(403, f"Blocked by the pos sandbox: {name} resolves to a private address ({', '.join(private)}).")
    error: OSError | None = None
    for ip in targets:
        try:
            return socket.create_connection((ip, port), timeout=15)
        except OSError as e:
            error = e
    raise Refused(502, f"pos sandbox proxy: could not connect to {name}:{port}: {error}")


_HOP_HEADERS = {"proxy-connection", "proxy-authorization", "connection", "keep-alive"}


class _Handler(socketserver.StreamRequestHandler):
    rbufsize = 0  # unbuffered: bytes after the headers belong to the tunnel
    server: _Server

    def handle(self) -> None:
        try:
            self._handle()
        except Refused as e:
            self._reply(e.code, str(e))

    def _handle(self) -> None:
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
            raise Refused(400, "Bad request.")
        method, target, version = parts
        if method.upper() == "CONNECT":
            host, _, port_text = target.rpartition(":")
            if not host or not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
                raise Refused(400, f"Bad CONNECT target {target!r}.")
            port = int(port_text)
            self._check(host, port)
            upstream = open_upstream(self.server.allow, host, port)
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        else:
            url = urlsplit(target)
            if url.scheme != "http" or not url.hostname:
                raise Refused(400, "This proxy takes http:// URLs, and CONNECT for https.")
            try:
                port = url.port or 80
            except ValueError:
                raise Refused(400, f"Bad port in {target!r}.") from None
            self._check(url.hostname, port)
            upstream = open_upstream(self.server.allow, url.hostname, port)
            path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            kept = [h for h in headers if h.split(":", 1)[0].strip().lower() not in _HOP_HEADERS]
            head = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close", "", ""])
            upstream.sendall(head.encode("latin-1"))
        try:
            _splice(self.connection, upstream)
        finally:
            upstream.close()

    def _check(self, host: str, port: int) -> None:
        why = self.server.allow.refusal(host, port)
        if why is None:
            return
        self.server.denied(host, port)
        raise Refused(403, f"Blocked by the pos sandbox ({self.server.level} level): {_host(host)}:{port}. {why}")

    def _reply(self, code: int, text: str) -> None:
        reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway", 503: "Service Unavailable"}[code]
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
    block_on_close = False

    def __init__(self, path: str, allow: Allowlist, level: str, max_connections: int = MAX_CONNECTIONS) -> None:
        self.allow, self.level = allow, level
        self._denied: set[str] = set()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(max_connections)
        super().__init__(path, _Handler)

    def process_request(self, request, client_address) -> None:  # noqa: ANN001
        # A thread per connection, but only so many: a command can't make
        # pos itself run out of threads.
        if not self._slots.acquire(blocking=False):
            try:
                # Read the request head first (briefly: this is the accept
                # loop), so closing doesn't reset the reply away.
                request.settimeout(0.05)
                request.recv(65536)
            except OSError:
                pass
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:  # noqa: ANN001
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def denied(self, host: str, port: int) -> None:
        key = f"{_host(host)}:{port}"
        with self._lock:
            if key in self._denied:
                return
            self._denied.add(key)
        logger.warning("Sandbox (%s level) blocked a shell command's connection to %s.", self.level, key)

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        logger.debug("sandbox proxy: a connection failed", exc_info=True)


_PREFIX = "pos-net-"


def _tmp_base() -> str | None:
    # Short: a Unix socket's path is limited to ~100 bytes.
    return "/tmp" if os.path.isdir("/tmp") else None


class SandboxProxy:
    """The proxy, listening on `socket_path` inside its own 0700 folder.

    The folder also holds a copy of the relay script, so binding the folder
    into the sandbox brings both. Stops with close() (or at exit).
    """

    SOCKET = "proxy.sock"
    RELAY = "relay.py"

    def __init__(self, allow: Allowlist, level: str, max_connections: int = MAX_CONNECTIONS) -> None:
        self.allow, self.level = allow, level
        self.dir = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=_tmp_base()))
        os.chmod(self.dir, 0o700)
        shutil.copyfile(Path(__file__).with_name("sandbox_relay.py"), self.dir / self.RELAY)
        self.socket_path = str(self.dir / self.SOCKET)
        self._server = _Server(self.socket_path, allow, level, max_connections)
        self._thread = threading.Thread(target=self._server.serve_forever, name="pos-sandbox-proxy", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


def clean_stale(base: str | None = None, min_age: float = 60.0) -> list[Path]:
    """Removes proxy folders a crashed pos left behind: this user's, old
    enough, and with nobody listening on their socket. Returns them."""
    removed = []
    folder = Path(base or _tmp_base() or tempfile.gettempdir())
    for d in folder.glob(f"{_PREFIX}*"):
        try:
            st = d.lstat()
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or time.time() - st.st_mtime < min_age:
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(1)
                s.connect(str(d / SandboxProxy.SOCKET))
            continue  # a live pos owns it
        except OSError:
            pass
        shutil.rmtree(d, ignore_errors=True)
        removed.append(d)
    return removed


_proxies: dict[tuple[Allowlist, str], SandboxProxy] = {}
_lock = threading.Lock()


def shared(allow: Allowlist, level: str) -> SandboxProxy:
    """The process's proxy for this allowlist, started on first use."""
    with _lock:
        proxy = _proxies.get((allow, level))
        if proxy is None:
            if not _proxies:
                try:
                    clean_stale()
                except OSError:
                    pass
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
