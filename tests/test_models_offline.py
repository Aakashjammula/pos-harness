"""An unreachable models.dev must not slow every lookup down."""

import json
import os
import time

import pytest

from pos import models


@pytest.fixture
def stale_cache(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """A cached catalogue older than its TTL, and a network that never answers."""
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"openai": {"models": {}}}), encoding="utf-8")
    old = time.time() - models.CACHE_TTL_SECONDS - 60
    os.utime(path, (old, old))
    monkeypatch.setattr(models, "CACHE_PATH", path)
    monkeypatch.setattr(models, "_retry_after", 0.0)
    calls = []

    def unreachable():
        calls.append(1)
        return None

    monkeypatch.setattr(models, "_fetch", unreachable)
    return calls


def test_a_failed_fetch_is_not_retried_on_every_lookup(stale_cache):
    for _ in range(4):
        assert models.catalogue() == {"openai": {"models": {}}}
    assert len(stale_cache) == 1


def test_it_tries_again_once_the_pause_is_over(stale_cache, monkeypatch: pytest.MonkeyPatch):
    models.catalogue()
    monkeypatch.setattr(models, "_retry_after", time.monotonic() - 1)
    models.catalogue()
    assert len(stale_cache) == 2


def test_refresh_ignores_the_pause(stale_cache):
    models.catalogue()
    models.catalogue(refresh=True)
    assert len(stale_cache) == 2
