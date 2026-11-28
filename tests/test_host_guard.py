"""Only pages served from this machine may talk to the server (DNS rebinding)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pos.app import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost:8000", "[::1]:8000", "localhost"])
def test_local_hosts_are_served(client, host):
    assert client.get("/tools", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example.com", "evil.example.com:8000", "127.0.0.1.nip.io:8000"])
def test_other_hosts_are_refused(client, host):
    r = client.get("/fs/file", params={"folder": "/", "path": "etc/passwd"}, headers={"host": host})
    assert r.status_code == 403


def test_cross_site_post_is_refused(client):
    r = client.post(
        "/chat/stop",
        json={"thread_id": "x"},
        headers={"host": "127.0.0.1:8000", "origin": "https://evil.example.com"},
    )
    assert r.status_code == 403


def test_same_origin_post_is_allowed(client):
    r = client.post(
        "/chat/stop",
        json={"thread_id": "x"},
        headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:8000"},
    )
    assert r.status_code != 403


def test_post_from_another_local_port_is_refused(client):
    r = client.post(
        "/chat/stop",
        json={"thread_id": "x"},
        headers={"host": "127.0.0.1:8000", "origin": "http://localhost:5173"},
    )
    assert r.status_code == 403


def test_same_site_but_not_same_origin_is_refused(client):
    r = client.post(
        "/chat/stop",
        json={"thread_id": "x"},
        headers={"host": "127.0.0.1:8000", "sec-fetch-site": "same-site"},
    )
    assert r.status_code == 403
