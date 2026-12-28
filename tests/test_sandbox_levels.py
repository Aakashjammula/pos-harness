"""Sandbox levels (POS_SANDBOX): parsing, the allowlist, bwrap's command
line, extra writable folders, and the allowlisting proxy with its relay.

Everything runs offline: the "internet" is a fake host name, and the host
server is a local one on 127.0.0.1.
"""

from __future__ import annotations

import http.server
import logging
import os
import shutil
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path

import pytest

from pos import agent, config, netproxy, prompt, sandbox
from pos.sandbox import SandboxedShellBackend

needs_bwrap = pytest.mark.skipif(
    shutil.which("bwrap") is None or not sandbox._probe().ok, reason="bubblewrap not available here")
needs_unix_sockets = pytest.mark.skipif(
    not hasattr(socketserver, "UnixStreamServer"), reason="Unix domain sockets (Linux sandbox)")
HOST = netproxy.HOST_ALIAS


# --- parsing ------------------------------------------------------------------


@pytest.mark.parametrize(("env", "level"), [
    ({}, "off"),  # off by default, as in Claude Code
    ({"POS_SANDBOX": "on"}, "on"),
    ({"POS_SANDBOX": "OFF"}, "off"),
    ({"POS_REQUIRE_SANDBOX": "1"}, "on"),
    ({"POS_SANDBOX": "packages"}, "packages"),
    ({"POS_SANDBOX": " Local "}, "local"),
    ({"POS_SANDBOX": "off"}, "off"),
    ({"POS_SHELL_NETWORK": "1"}, "network"),
    ({"POS_SHELL_NETWORK": "true"}, "network"),
    ({"POS_SHELL_NETWORK": "0"}, "off"),
    # POS_SANDBOX wins over the older switch.
    ({"POS_SANDBOX": "strict", "POS_SHELL_NETWORK": "1"}, "strict"),
])
def test_level_parsing(env, level):
    assert config.sandbox_level(env) == level


def test_bad_level_falls_back_to_on_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        assert config.sandbox_level({"POS_SANDBOX": "wide-open"}) == "on"
    assert "wide-open" in caplog.text and "using on" in caplog.text


def test_overriding_the_old_switch_warns(caplog):
    with caplog.at_level(logging.WARNING):
        assert config.sandbox_level({"POS_SANDBOX": "local", "POS_SHELL_NETWORK": "1"}) == "local"
    assert "POS_SHELL_NETWORK" in caplog.text


@pytest.mark.parametrize(("raw", "url", "ports"), [
    (None, "", {1234}),
    (None, "http://127.0.0.1:4321/v1", {1234, 4321}),
    (None, "http://192.168.1.5:4321/v1", {1234}),  # not this machine
    ("5432, 6379", "", {5432, 6379}),
    ("none", "http://127.0.0.1:4321/v1", set()),
    ("80000, abc, 22", "", {22}),
])
def test_host_ports(raw, url, ports, monkeypatch):
    monkeypatch.setenv("POS_PORT", "8000")
    assert sandbox.host_ports(raw, url) == frozenset(ports)


def test_host_ports_never_include_pos_own_port(monkeypatch):
    monkeypatch.setenv("POS_PORT", "9123")
    assert 9123 not in sandbox.host_ports("9123,5432", "")
    assert 9123 in sandbox.closed_ports()


def test_cli_exports_the_port_it_serves_on(monkeypatch):
    from pos import cli

    ran = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: ran.update(k))
    monkeypatch.setattr(sys, "argv", ["pos", "--port", "9321", "--no-browser"])
    monkeypatch.setenv("POS_PORT", "8000")
    cli.main()
    assert ran["port"] == 9321 and os.environ["POS_PORT"] == "9321"
    assert 9321 in sandbox.closed_ports()


# --- the allowlist ------------------------------------------------------------


def test_strict_and_network_have_no_proxy():
    for level in ("strict", "network", "off"):
        assert netproxy.allowlist_for(level) is None


def test_packages_allows_the_registries():
    allow = netproxy.allowlist_for("packages")
    for host in netproxy.PACKAGE_DOMAINS:
        assert allow.allows(host, 443) and allow.allows(host, 80)
    assert allow.allows("raw.githubusercontent.com", 443)
    assert allow.allows("PyPI.org", 443)  # case-insensitive
    assert allow.allows("pypi.org.", 443)  # trailing dot
    assert allow.allows("pypi.org", 22)  # as in Claude Code, an entry with no port opens every port
    assert not allow.allows("evil.com", 443)
    assert not allow.allows("pypi.org.evil.com", 443)


def test_this_machine_only_as_the_alias_and_only_listed_ports():
    allow = netproxy.allowlist_for("local", ports=frozenset({1234, 5432}), closed=frozenset({8000}))
    assert allow.allows(HOST, 1234) and allow.allows(HOST.upper(), 5432)
    assert "POS_SANDBOX_PORTS" in allow.refusal(HOST, 6379)
    # localhost and IP addresses are the sandbox's own, never the machine's.
    for host in ("localhost", "127.0.0.1", "::1", "[::1]", "127.0.0.2", "::ffff:127.0.0.1", "a.localhost", "10.0.0.1"):
        why = allow.refusal(host, 1234)
        assert why and HOST in why, host
    assert not allow.allows("pypi.org", 443)


def test_pos_own_port_stays_closed_even_if_listed():
    allow = netproxy.allowlist_for("local", ports=frozenset({8000, 8001}), closed=frozenset({8000}))
    assert "pos's own server" in allow.refusal(HOST, 8000)
    assert allow.allows(HOST, 8001)


def test_ports_out_of_range_are_refused():
    allow = netproxy.allowlist_for("packages")
    assert not allow.allows("pypi.org", 0) and not allow.allows("pypi.org", 70000)


def test_extra_domains_and_wildcards():
    allow = netproxy.allowlist_for("local", ("example.com", "*.corp.test", "https://bad.test/", "x.test:8080", "10.1.2.3",
                                             "example.*"))
    assert allow.allows("example.com", 443)
    assert not allow.allows("www.example.com", 443)  # exact names are exact
    assert allow.allows("a.corp.test", 443) and allow.allows("a.b.corp.test", 80)
    assert not allow.allows("corp.test", 443)  # a wildcard covers names under it only
    assert not allow.allows("badcorp.test", 443)
    assert not allow.allows("bad.test", 443)  # not a host name: dropped
    assert allow.allows("x.test", 8080) and not allow.allows("x.test", 443)  # host:port opens that port only
    assert "port 8080" in allow.refusal("x.test", 443)
    assert not allow.allows("10.1.2.3", 443)
    assert not allow.allows("example.com.evil", 443)  # `example.*` matches nothing
    assert allow.allows("A.Corp.Test", 443)
    assert allow.allows("example.com", 22)  # no port: every port


def test_network_summary_names_the_reach():
    assert sandbox.network_summary("strict", ()) == "none"
    assert sandbox.network_summary("network", ()) == "full"
    assert sandbox.network_summary("local", ("db.test",), frozenset({1234})) == f"only db.test, {HOST} (this machine) on port 1234"
    assert sandbox.network_summary("local", (), frozenset()) == "nothing outside the sandbox"
    text = sandbox.network_summary("packages", (), frozenset({1234, 5432}))
    assert "PyPI" in text and "ports 1234, 5432" in text


# --- bwrap's command line -----------------------------------------------------


def _pairs(args: list[str], flag: str) -> list[tuple[str, str]]:
    return [(args[i + 1], args[i + 2]) for i, a in enumerate(args) if a == flag]


def test_bwrap_strict_has_no_network_and_no_proxy(tmp_path):
    args = sandbox.bwrap_args(str(tmp_path), "strict")
    assert "--unshare-net" in args
    assert not any(name.endswith("_PROXY") for name, _ in _pairs(args, "--setenv"))


def test_bwrap_network_shares_the_network(tmp_path):
    assert "--unshare-net" not in sandbox.bwrap_args(str(tmp_path), "network")


@pytest.mark.parametrize("level", ["local", "packages"])
def test_bwrap_proxied_levels_keep_their_own_loopback_and_get_the_proxy(tmp_path, level):
    proxy_dir = tmp_path / "net"
    proxy_dir.mkdir()
    args = sandbox.bwrap_args(str(tmp_path), level, proxy_dir=str(proxy_dir))
    assert "--unshare-net" in args
    assert (str(proxy_dir), "/tmp/.pos-net") in _pairs(args, "--ro-bind")
    env = dict(_pairs(args, "--setenv"))
    url = f"http://127.0.0.1:{sandbox.RELAY_PORT}"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        assert env[name] == url
    # localhost stays inside the sandbox.
    assert env["NO_PROXY"] == env["no_proxy"] == "localhost,127.0.0.1,::1"
    # After /tmp's tmpfs, or the tmpfs would cover it.
    assert args.index("/tmp/.pos-net") > args.index("/tmp")


def test_python_for_the_relay_is_never_bound_wholesale(tmp_path):
    args = sandbox.bwrap_args(str(tmp_path), "local", proxy_dir=str(tmp_path))
    home = Path.home().resolve()
    bound = {Path(src) for src, _ in _pairs(args, "--ro-bind")}
    assert home not in bound and home / ".local" not in bound


def test_relay_command_wraps_the_shell_command():
    argv = sandbox.relay_command("echo hi")
    assert argv[1] == "-I" and argv[-3:] == ["/bin/sh", "-c", "echo hi"]
    assert str(sandbox.RELAY_PORT) in argv


def test_bwrap_binds_extra_writable_folders_and_blanks_their_secrets(tmp_path):
    cache = tmp_path / "cache"
    (cache / "sub").mkdir(parents=True)
    (cache / "sub" / ".env").write_text("X=1")
    args = sandbox.bwrap_args(str(tmp_path / "proj"), "strict", write=[str(cache)])
    assert (str(cache), str(cache)) in _pairs(args, "--bind")
    assert ("/dev/null", str(cache / "sub" / ".env")) in _pairs(args, "--ro-bind")


def test_secret_tails_match_the_whole_path(tmp_path):
    gh = tmp_path / "gh"  # like POS_SANDBOX_WRITE=~/.config/gh
    gh.mkdir()
    (gh / "hosts.yml").write_text("oauth_token: x")
    args = sandbox.bwrap_args(str(tmp_path / "proj"), "strict", write=[str(gh)])
    assert ("/dev/null", str(gh / "hosts.yml")) in _pairs(args, "--ro-bind")


def test_git_repos_in_writable_folders_are_protected(tmp_path):
    cache = tmp_path / "w"
    for repo in (cache, cache / "inner"):
        (repo / ".git" / "hooks").mkdir(parents=True)
        (repo / ".git" / "config").write_text("[core]\n")
    args = sandbox.bwrap_args(str(tmp_path / "proj"), "strict", write=[str(cache)])
    ro = _pairs(args, "--ro-bind")
    for repo in (cache, cache / "inner"):
        assert (str(repo / ".git" / "hooks"), str(repo / ".git" / "hooks")) in ro
        assert (str(repo / ".git" / "config"), str(repo / ".git" / "config")) in ro


# --- POS_SANDBOX_WRITE --------------------------------------------------------


def test_write_dir_checks(tmp_path, monkeypatch):
    from pos import db

    monkeypatch.setattr(db, "DB_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    (tmp_path / "cache").mkdir()
    (tmp_path / ".aws").mkdir()
    (tmp_path / "tools" / "bin").mkdir(parents=True)
    home = Path.home()
    assert sandbox.check_write_dir(str(tmp_path / "cache"))[0] == (tmp_path / "cache").resolve()
    refused = [
        "/", str(home), "~", str(home.parent), str(tmp_path / ".aws"), "relative/dir",
        str(tmp_path / "missing"), str(tmp_path / "data"), str(tmp_path / "data" / "x"), str(home / ".ssh"),
        # Things that run later, outside the sandbox, and toolchains.
        "~/.local", "~/.local/bin", "~/.local/share", "~/.local/share/uv", "~/.local/share/uv/python",
        "~/.config", "~/.config/systemd/user", "~/.config/autostart", "~/.cargo", "~/.cargo/registry",
        str(tmp_path / "tools" / "bin"),
        # pos's own Python and code.
        sys.prefix, sys.base_prefix, str(Path(sandbox.__file__).parent),
    ]
    for entry in refused:
        path, why = sandbox.check_write_dir(entry)
        assert path is None and why, entry


def test_write_dirs_keeps_the_good_and_logs_the_bad(tmp_path, caplog):
    (tmp_path / "ok").mkdir()
    with caplog.at_level(logging.WARNING):
        kept = sandbox.write_dirs((str(tmp_path / "ok"), str(tmp_path / "nope-xyz")))
    assert kept == [str((tmp_path / "ok").resolve())]
    assert "POS_SANDBOX_WRITE" in caplog.text


# --- status, prompt and hints -------------------------------------------------


def test_off_level_is_reported_as_unsandboxed(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_LEVEL", "off")
    sandbox.status.cache_clear()
    try:
        st = sandbox.status()
        assert not st.ok and not st.enabled and "sandbox is off" in st.reason and st.level == "off"
        assert agent.shell_has_network()  # unsandboxed: the machine's network
    finally:
        sandbox.status.cache_clear()


@needs_bwrap
def test_status_reports_the_level(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_LEVEL", "packages")
    sandbox.status.cache_clear()
    try:
        st = sandbox.status()
        assert st.ok and st.level == "packages" and "PyPI" in st.network
        assert not agent.shell_has_network() and "PyPI" in agent.shell_network_limit()
    finally:
        sandbox.status.cache_clear()


def test_prompt_states_a_limited_network_in_one_line():
    note = sandbox.prompt_note("packages")
    text = prompt.system_prompt(network=False, limited=note)
    assert note in text and "NO network" not in text and "packages level" in text
    assert "localhost is the sandbox's own" in note
    assert sandbox.prompt_note("strict") == "" and sandbox.prompt_note("network") == ""


def test_blocked_host_gets_the_limited_hint():
    out = "curl: (56) CONNECT tunnel failed, response 403"
    assert "only x" in agent._network_hint(out, network=False, limited="only x")
    assert agent._network_hint(out, network=True, limited="only x") == ""


def test_a_refused_local_port_gets_no_dont_retry_hint():
    out = "curl: (7) Failed to connect to localhost port 45678: Connection refused"
    assert agent._network_hint(out, network=False, limited="only x") == ""
    assert agent._network_hint(out, network=False) == ""
    assert "no network" in agent._network_hint("curl: (6) Could not resolve host: x", network=False)


# --- the proxy ----------------------------------------------------------------


class _Hello(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"hello {self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def host_server():
    """An HTTP server on this machine's 127.0.0.1, counting connections."""
    accepted = []

    class Server(http.server.ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self):
            req = super().get_request()
            accepted.append(req)
            return req

    srv = Server(("127.0.0.1", 0), _Hello)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.accepted = accepted
    srv.port = srv.server_address[1]
    yield srv
    srv.shutdown()
    srv.server_close()


def _proxy(ports=frozenset(), **kw):
    return netproxy.SandboxProxy(netproxy.Allowlist(("allowed.test",), frozenset(ports)), "local", **kw)


@pytest.fixture
def proxy(host_server):
    if not hasattr(socketserver, "UnixStreamServer"):
        pytest.skip("Unix domain sockets (Linux sandbox)")
    p = _proxy({host_server.port})
    yield p
    p.close()


def _ask(proxy: netproxy.SandboxProxy, data: bytes, then: bytes = b"") -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(proxy.socket_path)
        s.sendall(data)
        out = b""
        if then:
            while b"\r\n\r\n" not in out:
                out += s.recv(4096)
            s.sendall(then)
        s.shutdown(socket.SHUT_WR)
        while chunk := s.recv(65536):
            out += chunk
        return out


@needs_unix_sockets
def test_proxy_folder_is_private(proxy):
    assert (os.stat(proxy.dir).st_mode & 0o777) == 0o700
    assert (proxy.dir / "relay.py").is_file()


@needs_unix_sockets
def test_proxy_tunnels_an_allowed_connect(proxy, host_server):
    out = _ask(proxy, f"CONNECT {HOST}:{host_server.port} HTTP/1.1\r\n\r\n".encode(),
               then=b"GET /tunnel HTTP/1.0\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 200") and b"hello /tunnel" in out


@needs_unix_sockets
def test_proxy_denies_before_connecting(proxy, host_server):
    out = _ask(proxy, f"CONNECT 127.0.0.1:{host_server.port} HTTP/1.1\r\n\r\n".encode())
    out += _ask(proxy, b"CONNECT blocked.test:443 HTTP/1.1\r\n\r\n")
    out += _ask(proxy, f"CONNECT {HOST}:{host_server.port + 1} HTTP/1.1\r\n\r\n".encode())
    assert out.startswith(b"HTTP/1.1 403")
    assert b"blocked.test:443" in out and b"WebFetch(domain:blocked.test)" in out and b"allowedDomains" in out
    assert b"POS_SANDBOX_PORTS" in out
    assert host_server.accepted == []  # never connected


@needs_unix_sockets
def test_proxy_forwards_allowed_plain_http(proxy, host_server):
    out = _ask(proxy, f"GET http://{HOST}:{host_server.port}/plain?q=1 HTTP/1.1\r\nHost: x\r\n"
                      "Proxy-Connection: keep-alive\r\n\r\n".encode())
    assert out.startswith(b"HTTP/1.0 200") and b"hello /plain?q=1" in out


@needs_unix_sockets
def test_proxy_denies_plain_http_to_other_hosts(proxy):
    out = _ask(proxy, b"GET http://blocked.test/x HTTP/1.1\r\nHost: blocked.test\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and b"blocked.test:80" in out


@needs_unix_sockets
def test_proxy_rejects_bad_requests(proxy):
    assert _ask(proxy, b"GET /x HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400")
    assert _ask(proxy, b"CONNECT allowed.test:70000 HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400")
    assert _ask(proxy, b"GET http://allowed.test:99999/ HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400")


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.7", "192.168.1.1", "169.254.169.254", "::1", "::ffff:10.0.0.1", "fd00::1"])
def test_names_resolving_to_private_addresses_are_refused(monkeypatch, ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    monkeypatch.setattr(netproxy.socket, "getaddrinfo",
                        lambda *a, **k: [(family, socket.SOCK_STREAM, 6, "", (ip, 443))])
    allow = netproxy.Allowlist(("rebind.test",))
    with pytest.raises(netproxy.Refused) as e:
        netproxy.open_upstream(allow, "rebind.test", 443)
    assert e.value.code == 403 and "private" in str(e.value)


@needs_unix_sockets
def test_connections_are_capped(host_server):
    p = _proxy({host_server.port}, max_connections=2)
    held = []
    try:
        for _ in range(2):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(p.socket_path)
            held.append(s)
        time.sleep(0.2)
        out = _ask(p, f"CONNECT {HOST}:{host_server.port} HTTP/1.1\r\n\r\n".encode())
        assert out.startswith(b"HTTP/1.1 503")
    finally:
        for s in held:
            s.close()
        p.close()


@needs_unix_sockets
def test_idle_tunnels_are_closed(host_server, monkeypatch):
    monkeypatch.setattr(netproxy, "IDLE_TIMEOUT", 0.5)
    p = _proxy({host_server.port})
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(10)
            s.connect(p.socket_path)
            s.sendall(f"CONNECT {HOST}:{host_server.port} HTTP/1.1\r\n\r\n".encode())
            assert s.recv(4096).startswith(b"HTTP/1.1 200")
            start = time.monotonic()
            while s.recv(4096):
                pass
            assert time.monotonic() - start < 8
    finally:
        p.close()


@needs_unix_sockets
def test_stale_proxy_folders_are_cleaned(tmp_path):
    old = tmp_path / "pos-net-old"
    old.mkdir()
    live = netproxy.SandboxProxy(netproxy.Allowlist(), "local")
    try:
        alive = tmp_path / "pos-net-live"
        alive.mkdir()
        os.symlink(live.socket_path, alive / "proxy.sock")
        fresh = tmp_path / "pos-net-fresh"
        fresh.mkdir()
        past = time.time() - 3600
        for d in (old, alive):
            os.utime(d, (past, past))
        removed = netproxy.clean_stale(str(tmp_path))
    finally:
        live.close()
    assert removed == [old] and alive.exists() and fresh.exists()


# --- with real bubblewrap -----------------------------------------------------

_FETCH = (
    "python3 -c \"import sys, urllib.request\n"
    "try:\n"
    "    print(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())\n"
    "except Exception as e:\n"
    "    print('FAILED', e)\" "
)


def _run(tmp_path: Path, level: str, command: str, write: list[str] | None = None):
    folder = tmp_path / "proj"
    folder.mkdir(exist_ok=True)
    backend = SandboxedShellBackend(root_dir=str(folder), env={"PATH": os.environ["PATH"]}, level=level, write=write)
    return backend.execute(command)


@needs_bwrap
@pytest.mark.parametrize("level", ["local", "packages"])
def test_sandbox_reaches_listed_host_ports_through_the_proxy(tmp_path, host_server, level, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_PORTS", str(host_server.port))
    out = _run(tmp_path, level, _FETCH + f"http://{HOST}:{host_server.port}/in").output
    assert "hello /in" in out, out


@needs_bwrap
def test_sandbox_cannot_reach_unlisted_host_ports_or_pos(tmp_path, host_server, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_PORTS", "1")
    monkeypatch.setenv("POS_PORT", str(host_server.port))  # pretend it is pos
    out = _run(tmp_path, "local", _FETCH + f"http://{HOST}:{host_server.port}/; "
               + _FETCH + f"http://127.0.0.1:{host_server.port}/").output
    assert out.count("FAILED") == 2 and "hello" not in out, out
    assert host_server.accepted == []


@needs_bwrap
@pytest.mark.parametrize("level", ["local", "packages"])
def test_sandbox_is_denied_other_hosts(tmp_path, level):
    out = _run(tmp_path, level, _FETCH + "http://blocked.invalid/; " + _FETCH + "https://blocked.invalid/").output
    assert out.count("FAILED") == 2, out
    assert "403" in out


@needs_bwrap
@pytest.mark.parametrize("level", ["strict", "local"])
def test_a_server_the_command_starts_is_reachable_on_localhost(tmp_path, level):
    cmd = ("python3 -m http.server 45678 --bind 127.0.0.1 >/dev/null 2>&1 & "
           "python3 -c \"import time, urllib.request\n"
           "for _ in range(50):\n"
           "    try:\n"
           "        print('GOT', urllib.request.urlopen('http://localhost:45678/', timeout=2).status); break\n"
           "    except Exception as e:\n"
           "        err = e; time.sleep(0.1)\n"
           "else:\n"
           "    print('FAILED', err)\"; kill %1")
    out = _run(tmp_path, level, cmd).output
    assert "GOT 200" in out, out


@needs_bwrap
def test_strict_cannot_reach_the_host(tmp_path, host_server):
    out = _run(tmp_path, "strict", _FETCH + f"http://127.0.0.1:{host_server.port}/in").output
    assert "FAILED" in out and "hello" not in out


@needs_bwrap
def test_relay_keeps_the_commands_exit_code_and_output(tmp_path):
    out = _run(tmp_path, "local", "echo out; echo err >&2; exit 7")
    assert out.exit_code == 7
    assert "out" in out.output and "[stderr] err" in out.output


@needs_bwrap
def test_writable_folder_is_writable_but_its_git_hooks_are_not(tmp_path):
    w = tmp_path / "w"
    (w / ".git" / "hooks").mkdir(parents=True)
    _run(tmp_path, "strict", f"echo x > {w}/made; echo evil > {w}/.git/hooks/pre-commit; true", write=[str(w)])
    assert (w / "made").read_text().strip() == "x"
    assert not (w / ".git" / "hooks" / "pre-commit").exists()


# --- what a command can read --------------------------------------------------


@pytest.fixture
def home_project():
    """A project inside the real home folder, beside a file it must not read.

    In the real home on purpose: under /tmp (tmp_path) the sandbox's own
    /tmp would hide the neighbour anyway and prove nothing.
    """
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(dir=Path.home(), prefix=".pos-sandbox-test-") as base:
        base_path = Path(base)
        (base_path / "neighbour.txt").write_text("NOT-YOURS\n")
        project = base_path / "proj"
        project.mkdir()
        (project / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        yield project


@needs_bwrap
@pytest.mark.parametrize("level", ["strict", "local", "packages", "network"])
def test_home_outside_the_folder_is_not_readable(home_project, level):
    neighbour = home_project.parent / "neighbour.txt"
    backend = SandboxedShellBackend(root_dir=str(home_project), env={"PATH": os.environ["PATH"]}, level=level)
    out = backend.execute(f"cat {neighbour}").output
    assert "NOT-YOURS" not in out and "No such file" in out, out
    # The folder's parents exist only as the way to it.
    assert backend.execute(f"ls -A {home_project.parent}").output.split() == ["proj"]
    if Path.home().parent == Path("/home"):
        assert backend.execute("ls -A /home").output.split() == [Path.home().name]
    # pos's global memory is in the prompt already; commands don't see it.
    assert not agent.MEMORY_DIR.is_dir() or "Global agent memory" not in backend.execute(
        f"cat {agent.MEMORY_DIR}/AGENTS.md").output


@needs_bwrap
def test_python_git_and_pytest_work_in_a_home_folder(home_project):
    if shutil.which("uv") is None:
        pytest.skip("needs uv to give the project its own environment")
    import subprocess

    # The project's own environment, as a user would have it: inside the folder.
    made = subprocess.run(
        "uv venv -q .venv && uv pip install -q --offline -p .venv/bin/python pytest",
        shell=True, cwd=home_project, capture_output=True, text=True)
    if made.returncode != 0:
        pytest.skip(f"pytest not in uv's cache: {made.stderr[-200:]}")
    backend = SandboxedShellBackend(root_dir=str(home_project), env={"PATH": os.environ["PATH"]}, level="strict")
    out = backend.execute("python3 -c 'print(6 * 7)'; git add -A && git status --short; "
                          ".venv/bin/python -m pytest -q -p no:cacheprovider 2>&1 | tail -1").output
    assert "42" in out, out
    assert "A  test_ok.py" in out, out
    assert "1 passed" in out, out
