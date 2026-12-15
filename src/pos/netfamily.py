"""Avoids hanging on a dead IPv6 route.

httpx (sync) tries a host's addresses one after another and has no "happy
eyeballs" fallback, so when IPv6 is advertised but doesn't route, every
IPv6 address eats the full connect timeout before IPv4 is tried (Hugging
Face has 8 of them: minutes). curl and browsers race IPv4 after ~200 ms,
which is why they work. See github.com/NousResearch/hermes-agent/issues/37662.

`transport_for(url)` probes the host's IPv6 once (short connect), and if it
doesn't connect returns a transport bound to IPv4; otherwise None (httpx's
default). Results are cached per host for a while.
"""

from __future__ import annotations

import os
import socket
import threading
import time

import httpx

PROBE_TIMEOUT = 1.5
CACHE_SECONDS = 600
_PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")

_lock = threading.Lock()
_cache: dict[tuple[str, int], tuple[float, bool]] = {}  # (host, port) -> (checked_at, ipv6_ok)


def _addresses(host: str, port: int, family: int) -> list[tuple]:
    try:
        return [info[4] for info in socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)]
    except OSError:
        return []


def _ipv6_works(host: str, port: int) -> bool:
    """True if IPv6 connects quickly, or if there is no IPv4 to fall back to."""
    v6 = _addresses(host, port, socket.AF_INET6)
    if not v6 or not _addresses(host, port, socket.AF_INET):
        return True  # nothing to choose between
    try:
        with socket.create_connection(v6[0][:2], timeout=PROBE_TIMEOUT):
            return True
    except OSError:
        return False


def ipv6_ok(host: str, port: int = 443) -> bool:
    key = (host, port)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    ok = _ipv6_works(host, port)
    with _lock:
        _cache[key] = (now, ok)
    return ok


def transport_for(url: str) -> httpx.HTTPTransport | None:
    """An IPv4-only transport when `url`'s host has a dead IPv6 route; else None.
    Leaves proxied setups alone (the proxy does the connecting)."""
    if any(os.environ.get(v) for v in _PROXY_VARS):
        return None
    try:
        u = httpx.URL(url)
    except Exception:
        return None
    if not u.host:
        return None
    port = u.port or (443 if u.scheme == "https" else 80)
    if ipv6_ok(u.host, port):
        return None
    # Binding to 0.0.0.0 makes every IPv6 attempt fail at once, so IPv4 is used.
    return httpx.HTTPTransport(local_address="0.0.0.0")


def clear_cache() -> None:
    with _lock:
        _cache.clear()
