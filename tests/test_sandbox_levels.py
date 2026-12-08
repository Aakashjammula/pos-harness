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
import threading
from pathlib import Path

import pytest

from pos import agent, config, netproxy, prompt, sandbox
from pos.sandbox import SandboxedShellBackend

needs_bwrap = pytest.mark.skipif(
    shutil.which("bwrap") is None or not sandbox._probe().ok, reason="bubblewrap not available here")


# --- parsing ------------------------------------------------------------------


@pytest.mark.parametrize(("env", "level"), [
    ({}, "strict"),
    ({"POS_SANDBOX": "packages"}, "packages"),
    ({"POS_SANDBOX": " Local "}, "local"),
    ({"POS_SANDBOX": "off"}, "off"),
    ({"POS_SHELL_NETWORK": "1"}, "network"),
    ({"POS_SHELL_NETWORK": "true"}, "network"),
    ({"POS_SHELL_NETWORK": "0"}, "strict"),
    # POS_SANDBOX wins over the older switch.
    ({"POS_SANDBOX": "strict", "POS_SHELL_NETWORK": "1"}, "strict"),
])
def test_level_parsing(env, level):
    assert config.sandbox_level(env) == level


def test_bad_level_falls_back_to_strict_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        assert config.sandbox_level({"POS_SANDBOX": "wide-open"}) == "strict"
    assert "wide-open" in caplog.text and "strict" in caplog.text


# --- the allowlist ------------------------------------------------------------


def test_strict_and_network_have_no_proxy():
    for level in ("strict", "network", "off"):
        assert netproxy.allowlist_for(level) is None


def test_packages_allows_registries_on_web_ports_only():
    allow = netproxy.allowlist_for("packages")
    for host in netproxy.PACKAGE_DOMAINS:
        assert allow.allows(host, 443) and allow.allows(host, 80)
    assert allow.allows("PyPI.org", 443)  # case-insensitive
    assert allow.allows("pypi.org.", 443)  # trailing dot
    assert not allow.allows("pypi.org", 22)
    assert not allow.allows("evil.com", 443)
    assert not allow.allows("pypi.org.evil.com", 443)


def test_local_allows_only_this_machine_on_any_port():
    allow = netproxy.allowlist_for("local")
    for host in ("localhost", "127.0.0.1", "::1", "[::1]", "LOCALHOST"):
        assert allow.allows(host, 1234) and allow.allows(host, 5432)
    assert not allow.allows("pypi.org", 443)
    assert not allow.allows("127.0.0.2", 80)


def test_packages_includes_localhost():
    assert netproxy.allowlist_for("packages").allows("localhost", 1234)


def test_pos_own_port_stays_closed():
    allow = netproxy.allowlist_for("local", pos_port=8000)
    assert not allow.allows("127.0.0.1", 8000) and allow.allows("127.0.0.1", 8001)


def test_extra_domains_and_wildcards():
    allow = netproxy.allowlist_for("local", ("example.com", "*.corp.test", "https://bad.test/", "x.test:8080"))
    assert allow.allows("example.com", 443)
    assert not allow.allows("www.example.com", 443)  # exact names are exact
    assert allow.allows("a.corp.test", 443) and allow.allows("a.b.corp.test", 80)
    assert not allow.allows("corp.test", 443)  # a wildcard covers names under it only
    assert not allow.allows("badcorp.test", 443)
    assert not allow.allows("bad.test", 443) and not allow.allows("x.test", 443)  # not host names: dropped
    assert allow.allows("A.Corp.Test", 443)


def test_network_summary_names_the_reach():
    assert sandbox.network_summary("strict", ()) == "none"
    assert sandbox.network_summary("network", ()) == "full"
    assert sandbox.network_summary("local", ("db.test",)) == "only localhost, db.test"
    assert "PyPI" in sandbox.network_summary("packages", ()) and "localhost" in sandbox.network_summary("packages", ())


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
    assert env["NO_PROXY"] == "" and env["no_proxy"] == ""
    # After /tmp's tmpfs, or the tmpfs would cover it.
    assert args.index("/tmp/.pos-net") > args.index("/tmp")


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


# --- POS_SANDBOX_WRITE --------------------------------------------------------


def test_write_dir_checks(tmp_path, monkeypatch):
    from pos import db

    monkeypatch.setattr(db, "DB_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    (tmp_path / "cache").mkdir()
    (tmp_path / ".aws").mkdir()
    home = Path.home()
    assert sandbox.check_write_dir(str(tmp_path / "cache"))[0] == (tmp_path / "cache").resolve()
    for refused in ("/", str(home), "~", str(home.parent), str(tmp_path / ".aws"), "relative/dir",
                    str(tmp_path / "missing"), str(tmp_path / "data"), str(tmp_path / "data" / "x"),
                    str(Path.home() / ".ssh")):
        path, why = sandbox.check_write_dir(refused)
        assert path is None and why, refused


def test_write_dirs_keeps_the_good_and_logs_the_bad(tmp_path, caplog):
    (tmp_path / "ok").mkdir()
    with caplog.at_level(logging.WARNING):
        kept = sandbox.write_dirs((str(tmp_path / "ok"), "/"))
    assert kept == [str((tmp_path / "ok").resolve())]
    assert "POS_SANDBOX_WRITE" in caplog.text


# --- status, prompt and hints -------------------------------------------------


def test_off_level_is_reported_as_unsandboxed(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_LEVEL", "off")
    sandbox.status.cache_clear()
    try:
        st = sandbox.status()
        assert not st.ok and "POS_SANDBOX=off" in st.reason and st.level == "off"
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
    assert sandbox.prompt_note("strict") == "" and sandbox.prompt_note("network") == ""


def test_blocked_host_gets_the_limited_hint():
    out = "curl: (56) CONNECT tunnel failed, response 403"
    assert "only localhost" in agent._network_hint(out, network=False, limited="only localhost")
    assert "no network" in agent._network_hint(out, network=False)
    assert agent._network_hint(out, network=True, limited="only localhost") == ""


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
        def get_request(self):
            req = super().get_request()
            accepted.append(req)
            return req

    srv = Server(("127.0.0.1", 0), _Hello)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.accepted = accepted
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def proxy():
    p = netproxy.SandboxProxy(netproxy.Allowlist(("allowed.test",), localhost=True), "local")
    yield p
    p.close()


def _ask(proxy: netproxy.SandboxProxy, data: bytes, then: bytes = b"") -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(proxy.socket_path)
        s.sendall(data)
        if then:
            head = b""
            while b"\r\n\r\n" not in head:
                head += s.recv(4096)
            s.sendall(then)
            out = head
        else:
            out = b""
        s.shutdown(socket.SHUT_WR)
        while chunk := s.recv(65536):
            out += chunk
        return out


def test_proxy_folder_is_private(proxy):
    assert (os.stat(proxy.dir).st_mode & 0o777) == 0o700
    assert (proxy.dir / "relay.py").is_file()


def test_proxy_tunnels_an_allowed_connect(proxy, host_server):
    port = host_server.server_address[1]
    out = _ask(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode(),
               then=b"GET /tunnel HTTP/1.0\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 200") and b"hello /tunnel" in out


def test_proxy_denies_a_connect_before_connecting(host_server):
    port = host_server.server_address[1]
    closed = netproxy.SandboxProxy(netproxy.Allowlist((), localhost=False), "packages")
    try:
        out = _ask(closed, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        out += _ask(closed, b"CONNECT blocked.test:443 HTTP/1.1\r\n\r\n")
    finally:
        closed.close()
    assert out.startswith(b"HTTP/1.1 403")
    assert b"blocked.test:443" in out and b"POS_SANDBOX_DOMAINS" in out
    assert host_server.accepted == []  # never connected


def test_proxy_forwards_allowed_plain_http(proxy, host_server):
    port = host_server.server_address[1]
    out = _ask(proxy, f"GET http://127.0.0.1:{port}/plain?q=1 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                      "Proxy-Connection: keep-alive\r\n\r\n".encode())
    assert out.startswith(b"HTTP/1.0 200") and b"hello /plain?q=1" in out


def test_proxy_denies_plain_http_to_other_hosts(proxy):
    out = _ask(proxy, b"GET http://blocked.test/x HTTP/1.1\r\nHost: blocked.test\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and b"blocked.test:80" in out


def test_proxy_allows_a_listed_domain_on_web_ports_only(proxy):
    out = _ask(proxy, b"CONNECT allowed.test:22 HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and b"ports 80 and 443" in out


def test_proxy_rejects_relative_urls(proxy):
    assert _ask(proxy, b"GET /x HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400")


# --- with real bubblewrap -----------------------------------------------------

_FETCH = (
    "python3 -c \"import sys, urllib.request\n"
    "try:\n"
    "    print(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())\n"
    "except Exception as e:\n"
    "    print('FAILED', e)\" "
)


def _run(tmp_path: Path, level: str, command: str):
    folder = tmp_path / "proj"
    folder.mkdir(exist_ok=True)
    backend = SandboxedShellBackend(root_dir=str(folder), env={"PATH": os.environ["PATH"]}, level=level)
    return backend.execute(command)


@needs_bwrap
@pytest.mark.parametrize("level", ["local", "packages"])
def test_sandbox_reaches_the_host_through_the_proxy(tmp_path, host_server, level):
    port = host_server.server_address[1]
    out = _run(tmp_path, level, _FETCH + f"http://127.0.0.1:{port}/in; " + _FETCH + f"http://localhost:{port}/too")
    assert "hello /in" in out.output and "hello /too" in out.output, out.output


@needs_bwrap
@pytest.mark.parametrize("level", ["local", "packages"])
def test_sandbox_is_denied_other_hosts(tmp_path, level):
    out = _run(tmp_path, level, _FETCH + "http://blocked.invalid/; " + _FETCH + "https://blocked.invalid/").output
    assert out.count("FAILED") == 2, out
    assert "403" in out


@needs_bwrap
def test_strict_cannot_reach_the_host(tmp_path, host_server):
    port = host_server.server_address[1]
    out = _run(tmp_path, "strict", _FETCH + f"http://127.0.0.1:{port}/in").output
    assert "FAILED" in out and "hello" not in out


@needs_bwrap
def test_relay_keeps_the_commands_exit_code_and_output(tmp_path):
    out = _run(tmp_path, "local", "echo out; echo err >&2; exit 7")
    assert out.exit_code == 7
    assert "out" in out.output and "[stderr] err" in out.output
