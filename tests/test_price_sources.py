"""Where prices come from: models.dev, the last good download, the copy
shipped with pos, or a file of your own -- and which one is in use."""

from __future__ import annotations

import io
import json
import logging
import os
import time

import pytest
from fastapi.testclient import TestClient

from pos import config, models, pricing


def catalogue_with(count: int, *, extra: dict | None = None) -> dict:
    """A catalogue in models.dev's shape with `count` models per provider."""
    entry = {"cost": {"input": 1.0, "output": 2.0}, "limit": {"context": 1000, "output": 100}}
    data = {p: {"models": {f"m{i}": entry for i in range(count)}} for p in ("azure", "openai")}
    for provider, names in (extra or {}).items():
        data[provider]["models"].update(names)
    return data


@pytest.fixture
def online(monkeypatch: pytest.MonkeyPatch):
    """Downloads allowed, and answered by the returned list (None = unreachable)."""
    monkeypatch.delenv("POS_MODELS_OFFLINE", raising=False)
    answers: list = []
    fetched: list = []

    def fetch():
        fetched.append(1)
        return answers.pop(0) if answers else None

    monkeypatch.setattr(models, "_fetch", fetch)
    return answers, fetched


def test_the_snapshot_ships_and_is_valid():
    snap = models.snapshot()
    assert models.problem_with(snap) is None
    assert snap["_meta"]["generated"]
    # The fields pos reads are there for a well-known model.
    assert snap["openai"]["models"]["gpt-5"]["cost"]["input"] > 0


def test_offline_uses_the_built_in_list_and_says_so():
    data = models.catalogue()
    assert data is models.snapshot()
    src = models.source()
    assert src["source"] == "snapshot" and src["updated"] == models.snapshot()["_meta"]["generated"]
    assert "built-in list from" in src["summary"] and "POS_MODELS_OFFLINE" in src["summary"]


def test_unreachable_falls_back_to_the_built_in_list_with_a_warning(online, caplog):
    with caplog.at_level(logging.WARNING, logger="pos.models"):
        models.catalogue()
    src = models.source()
    assert src["source"] == "snapshot"
    assert "models.dev unreachable" in src["summary"]
    assert any("built-in price list" in r.getMessage() for r in caplog.records)


def test_a_good_download_is_cached_and_reported(online):
    answers, _ = online
    good = catalogue_with(60)
    answers.append(good)
    assert models.catalogue() == good
    assert json.loads(models.CACHE_PATH.read_text(encoding="utf-8")) == good
    src = models.source()
    assert src["source"] == "download" and src["reason"] is None
    assert src["summary"].startswith("models.dev, updated ")


@pytest.mark.parametrize("bad", [
    {"error": "blocked by proxy"},  # no providers
    catalogue_with(3),  # far too few models
    catalogue_with(30),  # under half the built-in list
])
def test_a_bad_download_is_rejected_and_the_last_good_copy_kept(online, bad):
    answers, _ = online
    good = catalogue_with(80)
    models.CACHE_PATH.write_text(json.dumps(good), encoding="utf-8")
    old = time.time() - models.CACHE_TTL_SECONDS - 60
    os.utime(models.CACHE_PATH, (old, old))
    answers.append(bad)
    assert models.catalogue() == good
    assert json.loads(models.CACHE_PATH.read_text(encoding="utf-8")) == good  # not overwritten
    src = models.source()
    assert src["source"] == "cache" and "rejected" in src["reason"]


def test_a_bad_cache_is_ignored(online):
    models.CACHE_PATH.write_text(json.dumps({"openai": {"models": {}}}), encoding="utf-8")
    assert models.catalogue() is models.snapshot()


def test_models_url_overrides_where_it_downloads(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("POS_MODELS_OFFLINE", raising=False)
    monkeypatch.setenv("POS_MODELS_URL", "https://mirror.example/models.json")
    asked: list[str] = []

    def urlopen(request, *args, **kwargs):
        asked.append(request.full_url)
        return io.BytesIO(json.dumps(catalogue_with(60)).encode())

    monkeypatch.setattr(models.urllib.request, "urlopen", urlopen)
    models.catalogue()
    assert asked == ["https://mirror.example/models.json"]
    assert models.source()["summary"].startswith("mirror.example, updated ")


def test_models_file_is_used_instead_of_downloading(online, tmp_path, monkeypatch: pytest.MonkeyPatch):
    _, fetched = online
    mine = catalogue_with(1, extra={"azure": {"house-model": {"cost": {"input": 7.0, "output": 9.0}}}})
    path = tmp_path / "prices.json"
    path.write_text(json.dumps(mine), encoding="utf-8")
    monkeypatch.setenv("POS_MODELS_FILE", str(path))
    assert models.catalogue() == mine
    assert fetched == []
    assert models.source()["source"] == "file"
    assert models.lookup("azure_openai", "house-model").short.input == 7.0


def test_an_unreadable_models_file_falls_back(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("POS_MODELS_FILE", str(tmp_path / "missing.json"))
    assert models.catalogue() is models.snapshot()
    assert "POS_MODELS_FILE" in models.source()["reason"]


def test_usage_and_models_report_the_source():
    from pos import app as app_mod

    client = TestClient(app_mod.app)
    prices = client.get("/usage").json()["prices"]
    assert prices["source"] == "snapshot" and prices["summary"]
    assert client.get("/models").json()["prices"]["source"] == "snapshot"


# -- an Azure deployment named after nothing ------------------------------------


def test_deployment_entries_parse():
    assert config._parse_entry("prod-chat=gpt-5") == ("prod-chat", "gpt-5")
    assert config._parse_entry(" azure_openai:prod = gpt-5.1 ") == ("azure_openai:prod", "gpt-5.1")
    assert config._parse_entry("gpt-5") == ("gpt-5", None)


def test_a_mapped_deployment_gets_its_models_price_and_window(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "MODEL_ALIASES", {("azure_openai", "prod-chat"): "gpt-5"})
    gpt5 = models.lookup("azure_openai", "gpt-5")
    info = models.lookup("azure_openai", "prod-chat")
    assert info.name == "prod-chat"  # still called by its own name
    assert info.short == gpt5.short and info.context_window == gpt5.context_window
    plan = pricing.plan_for("azure_openai:prod-chat")
    assert plan.known and plan.context_window == gpt5.context_window


def test_an_unmapped_deployment_is_unknown_not_free():
    plan = pricing.plan_for("azure_openai:prod-chat")
    assert not plan.known and plan.context_window is None
    assert pricing.call_cost("azure_openai:prod-chat", 1000, 100, 0, 0) is None
