"""Dodging a dead IPv6 route (httpx has no happy-eyeballs fallback)."""

from __future__ import annotations

import socket
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from pos import hf_auth, netfamily, routes_hf
from pos.app import app

REAL_IPV6_OK = netfamily.ipv6_ok  # conftest stubs it for every other test


@pytest.fixture
def net(monkeypatch):
    """A fake resolver: which families a host has, and whether IPv6 connects."""
    monkeypatch.setattr(netfamily, "ipv6_ok", REAL_IPV6_OK)
    netfamily.clear_cache()
    for v in netfamily._PROXY_VARS:
        monkeypatch.delenv(v, raising=False)
    state = {"v4": True, "v6": True, "v6_connects": False, "probes": 0}

    def addresses(host, port, family):
        if family == socket.AF_INET6:
            return [("2600::1", port, 0, 0)] * 8 if state["v6"] else []
        return [("1.2.3.4", port)] if state["v4"] else []

    def connect(addr, timeout):
        state["probes"] += 1
        assert timeout == netfamily.PROBE_TIMEOUT
        if not state["v6_connects"]:
            raise TimeoutError("timed out")
        return socket.socket()

    monkeypatch.setattr(netfamily, "_addresses", addresses)
    monkeypatch.setattr(netfamily.socket, "create_connection", connect)
    yield state
    netfamily.clear_cache()


def _bound_ipv4(t) -> bool:
    return t is not None and t._pool._local_address == "0.0.0.0"


def test_dead_ipv6_gets_an_ipv4_transport(net):
    assert _bound_ipv4(netfamily.transport_for("https://huggingface.co/api/whoami-v2"))


def test_working_ipv6_keeps_the_default(net):
    net["v6_connects"] = True
    assert netfamily.transport_for("https://huggingface.co/x") is None


def test_no_choice_means_no_probe(net):
    net["v4"] = False  # IPv6-only host: nothing to fall back to
    assert netfamily.transport_for("https://v6only.example/x") is None
    net["v4"], net["v6"] = True, False  # IPv4-only host
    assert netfamily.transport_for("https://v4only.example/x") is None
    assert net["probes"] == 0


def test_probe_is_cached_per_host(net):
    for _ in range(3):
        netfamily.transport_for("https://huggingface.co/a")
    assert net["probes"] == 1
    netfamily.transport_for("https://github.com/a")
    assert net["probes"] == 2


def test_proxy_setups_are_left_alone(net, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    assert netfamily.transport_for("https://huggingface.co/x") is None
    assert net["probes"] == 0


def test_hf_requests_use_the_ipv4_transport(net, monkeypatch):
    monkeypatch.setattr(hf_auth, "_TRANSPORT", None)
    with hf_auth._client() as c:
        assert c._transport._pool._local_address == "0.0.0.0"


def test_ipv4_binding_skips_ipv6_at_once():
    """The trick itself: with 0.0.0.0 as the source, an IPv6 socket can't bind,
    so create_connection moves straight on instead of waiting."""
    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    t = time.monotonic()
    with pytest.raises(OSError):
        s.bind(("0.0.0.0", 0))
    s.close()
    assert time.monotonic() - t < 0.5


def test_status_check_never_hangs(monkeypatch):
    real = hf_auth.status

    def slow(*, check=True, transport=None):
        if check:
            time.sleep(1)
        return {**real(check=False), "logged_in": True}

    monkeypatch.setattr(hf_auth, "status", slow)
    monkeypatch.setattr(routes_hf, "CHECK_LIMIT", 0.2)
    r = TestClient(app, base_url="http://127.0.0.1").get("/hf/status", params={"check": True})
    # The limit answered (the test client itself waits for the worker thread before closing).
    assert r.status_code == 200 and "didn't answer" in r.json()["error"]


def test_downloads_use_the_ipv4_transport(monkeypatch, tmp_path):
    from pos.voice import download as dl

    asked = []

    def pick(url):
        asked.append(url)
        return httpx.MockTransport(lambda req: httpx.Response(200, content=b"abc"))

    monkeypatch.setattr(netfamily, "transport_for", pick)
    part = tmp_path / "f.part"
    list(dl._fetch("https://huggingface.co/r/f", part, 0, 3, {"timeout": 5}, None))
    assert asked == ["https://huggingface.co/r/f"] and part.read_bytes() == b"abc"
