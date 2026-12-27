"""What a model costs and how much it can hold.

Neither provider publishes this over an API. Azure's Retail Prices API has
prices but no context window; the `/openai/models` endpoints have
capabilities but neither prices nor limits. models.dev collects both, for
both providers, and its numbers for gpt-5.6-luna were checked against
Microsoft's own Retail Prices API and matched to the cent.

It is community-maintained, so it can lag a price change and may not have a
brand-new deployment at all. Hence: values from `.env` always win, the
answer is cached to disk so a flaky network cannot break startup, and a
model that isn't listed simply has no metadata rather than wrong metadata.
"""

from __future__ import annotations

import dataclasses
import hashlib
import ipaddress
import json
import logging
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pos import config, providers, db

logger = logging.getLogger(__name__)

API_URL = "https://models.dev/api.json"
CACHE_PATH = db.DB_DIR / "models.json"
CACHE_TTL_SECONDS = 24 * 60 * 60
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_CATALOGUE_BYTES = 10 * 1024 * 1024
# A copy shipped with pos, for when models.dev can't be reached and nothing
# is cached yet -- a network that blocks it, or a fresh Docker volume.
# Without it every model is "unknown": $0 and no context window. Only the
# providers and fields pos reads; refresh with `python -m pos.models snapshot`.
SNAPSHOT_PATH = Path(__file__).with_name("models_snapshot.json")
_SNAPSHOT_PROVIDERS = ("azure", "openai")
_SNAPSHOT_FIELDS = ("limit", "cost", "reasoning", "reasoning_options", "modalities")
# How long to wait for models.dev, and how long to leave it alone after it
# couldn't be reached. Every chat turn looks a model up several times, so
# without the pause an unreachable models.dev (a firewall, no network)
# cost a full timeout on each lookup -- a minute for a one-word reply.
FETCH_TIMEOUT_SECONDS = 5
RETRY_AFTER_SECONDS = 10 * 60

# time.monotonic() before which models.dev is not tried again.
_retry_after = 0.0

# models.dev keys Azure models under "azure", but init_chat_model wants
# "azure_openai". Anthropic and the rest are listed under their own names.
_PROVIDER_ALIASES = {
    "azure_openai": "azure",
    "google_genai": "google",
    "dashscope": "alibaba",
    "zhipu": "zhipuai",
    "github_models": "github-models",
    "together": "togetherai",
    "fireworks": "fireworks-ai",
    "moonshot": "moonshotai",
}


@dataclasses.dataclass(frozen=True)
class Rates:
    """Per-1M-token USD prices for one context tier.

    Attributes:
        input: Input tokens that were neither cached nor newly written.
        cached: Input tokens served from the prompt cache.
        cache_write: Input tokens newly written to the cache.
        output: Output tokens.
    """

    input: float
    cached: float
    cache_write: float
    output: float


@dataclasses.dataclass(frozen=True)
class ModelInfo:
    """Everything known about one model.

    Attributes:
        name: The name to call it by -- a deployment name on Azure.
        context_window: Total tokens it can hold, input plus output.
        max_output: The most it will generate in one reply.
        short: Rates below `long_threshold` input tokens.
        long: Rates above it, or the same as `short` when the model has no
            second tier.
        long_threshold: Where the second tier starts. None when there is
            only one tier.
        reasoning: Whether it accepts a reasoning effort.
        thinking: The thinking levels it offers, in the provider's own
            words ("off"/"on" for LM Studio, "low".."high" for OpenAI).
            Empty when there is nothing to choose.
        thinking_default: The level it uses when not told; None if unknown.
    """

    name: str
    context_window: int | None = None
    max_output: int | None = None
    short: Rates | None = None
    long: Rates | None = None
    long_threshold: int | None = None
    reasoning: bool = False
    thinking: tuple[str, ...] = ()
    thinking_default: str | None = None
    vision: bool = False  # accepts images in a message


def _effort_levels(entry: dict[str, Any]) -> tuple[tuple[str, ...], str | None]:
    """A models.dev entry's effort levels and the one OpenAI defaults to.

    Only the "effort" kind: other kinds (a token budget) aren't offered.
    """
    for option in entry.get("reasoning_options") or []:
        if option.get("type") == "effort" and option.get("values"):
            values = tuple(str(v) for v in option["values"])
            return values, "medium" if "medium" in values else values[len(values) // 2]
    return (), None


# The thinking levels the installed google-genai SDK can send
# (types.ThinkingLevel); models.dev also lists "xhigh" for newer Geminis,
# which this SDK would refuse before the request went out.
_GEMINI_LEVELS = ("minimal", "low", "medium", "high")


def _native_levels(protocol: str, entry: dict[str, Any], levels: tuple[str, ...],
                   default: str | None) -> tuple[tuple[str, ...], str | None]:
    """The picker's levels for a Claude or Gemini model, from models.dev's.

    config.build_model turns these into the provider's own settings. Two
    things models.dev leaves out are added: "off" for a model that can turn
    thinking off (its "toggle" option), and low/medium/high for one that only
    takes a token budget (Claude Haiku 4.5, Gemini 2.5), which would
    otherwise get no picker at all.
    """
    kinds = {o.get("type") for o in entry.get("reasoning_options") or []}
    if protocol == "google_genai":
        levels = tuple(v for v in levels if v in _GEMINI_LEVELS)
    if not levels and "budget_tokens" in kinds:
        # A budget model's own default: Claude doesn't think unless asked,
        # Gemini 2.5 decides for itself (closest to medium).
        levels, default = ("low", "medium", "high"), "off" if protocol == "anthropic" else "medium"
    if levels and "toggle" in kinds and not {"off", "none"} & set(levels):
        levels = ("off", *levels)
    if default not in levels:
        default = "medium" if "medium" in levels else (levels[0] if levels else None)
    return levels, default


def effort_to_send(provider: str, info: ModelInfo, chosen: str | None) -> str | None:
    """What to send as `reasoning_effort` for the level the user chose.

    None means "send nothing": the model's own default. That is also the
    answer for a level this model doesn't have -- one saved while another
    model was picked -- rather than a value the provider would reject or,
    like LM Studio, quietly treat as something else.

    Args:
        provider: The model's provider, e.g. "lmstudio".
        info: What is known about the model (its `thinking` levels).
        chosen: The level from the picker.
    """
    level = (chosen or "").lower()
    if level not in info.thinking:
        return None
    if provider in ("lmstudio", "llamacpp"):
        # LM Studio and llama-server take OpenAI's effort words: "none" is off,
        # and "on" is their default. A model with real levels (gpt-oss, which
        # LM Studio lists as low/medium/high) gets its level as is.
        if level == "off":
            return "none"
        return None if level == "on" else level
    return level


def lowest_effort(provider: str, info: ModelInfo) -> str | None:
    """Lowest reasoning effort level the model offers, or None if it has none."""
    if not info.thinking:
        return None
    return effort_to_send(provider, info, info.thinking[0])


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _api_url() -> str:
    """Where to download the catalogue: POS_MODELS_URL, else models.dev."""
    return _env("POS_MODELS_URL") or API_URL


def _host() -> str:
    url = _api_url()
    return urllib.parse.urlsplit(url).hostname or url


def _offline() -> bool:
    """POS_MODELS_OFFLINE=1: never download; the cached copy, then the built-in one."""
    return _env("POS_MODELS_OFFLINE").lower() in ("1", "true", "yes")


def _fetch() -> dict[str, Any] | None:
    """Downloads the catalogue, or returns None if it can't be reached."""
    # models.dev answers 403 to urllib's default User-Agent, so send a real
    # one naming this app.
    url = _api_url()
    request = urllib.request.Request(url, headers={"User-Agent": "pos-harness"})
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read(_MAX_CATALOGUE_BYTES))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        logger.warning("could not reach %s (%s)", url, e)
        return None
    return data if isinstance(data, dict) else None


def _model_count(data: dict[str, Any]) -> int:
    """How many models the providers pos reads have, together."""
    total = 0
    for provider in _SNAPSHOT_PROVIDERS:
        entry = data.get(provider)
        models = entry.get("models") if isinstance(entry, dict) else None
        total += len(models) if isinstance(models, dict) else 0
    return total


# A download with fewer models than this is not the catalogue -- an error
# page that happens to be JSON, a proxy's stub, a truncated file...
MIN_MODELS = 20
# ...nor one with under this share of the built-in copy's models.
MIN_SHARE_OF_SNAPSHOT = 0.5


def problem_with(data: Any) -> str | None:
    """Why `data` can't be used as the catalogue, or None when it can.

    A bad download that was kept would price everything at "unknown" for a
    day; checked first, it is dropped and the last good copy stays in use.
    """
    if not isinstance(data, dict):
        return "not a JSON object"
    for provider in _SNAPSHOT_PROVIDERS:
        entry = data.get(provider)
        if not isinstance(entry, dict) or not isinstance(entry.get("models"), dict):
            return f"no {provider!r} provider"
    count = _model_count(data)
    if count < MIN_MODELS:
        return f"only {count} models"
    reference = _model_count(snapshot())
    if reference and count < reference * MIN_SHARE_OF_SNAPSHOT:
        return f"only {count} models, the built-in list has {reference}"
    return None


def _iso_day(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=UTC).strftime("%Y-%m-%d")


# Which copy of the catalogue the last `catalogue()` call answered from (see
# `source`), and that copy's date.
_source: dict[str, Any] = {"source": "none", "updated": None, "reason": None}
# The parsed cache file and its mtime: it is several MB, and every lookup
# used to parse it again.
_cache_memo: tuple[float, dict[str, Any] | None] | None = None
# The last fallback warned about, so it is logged once rather than per lookup.
_warned: str | None = None


def _set_source(source: str, updated: str | None, reason: str | None = None) -> None:
    global _warned
    _source.update(source=source, updated=updated, reason=reason)
    if reason and _warned != f"{source}:{reason}":
        _warned = f"{source}:{reason}"
        what = {
            "cache": f"the copy downloaded on {updated}",
            "snapshot": f"the built-in price list from {updated}",
            "none": "nothing: every price is unknown",
        }[source]
        logger.warning("model prices: %s; using %s", reason, what)


def _read_cache() -> dict[str, Any] | None:
    """The last good download, or None."""
    global _cache_memo
    try:
        mtime = CACHE_PATH.stat().st_mtime
    except OSError:
        return None
    if _cache_memo is not None and _cache_memo[0] == mtime:
        return _cache_memo[1]
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if data is not None and problem_with(data):
        data = None  # written by an older pos, which didn't check
    _cache_memo = (mtime, data)
    return data


def _cache_day() -> str | None:
    try:
        return _iso_day(CACHE_PATH.stat().st_mtime)
    except OSError:
        return None


def _fallback(cached: dict[str, Any] | None, reason: str) -> dict[str, Any]:
    """The last good download if there is one, else the built-in copy."""
    if cached:
        _set_source("cache", _cache_day(), reason)
        return cached
    built_in = snapshot()
    if built_in:
        _set_source("snapshot", (built_in.get("_meta") or {}).get("generated"), reason)
        return built_in
    _set_source("none", None, reason)
    return {}


def _from_file(path: str) -> dict[str, Any] | None:
    """POS_MODELS_FILE: a catalogue of the user's own, in models.dev's shape."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("POS_MODELS_FILE %s can't be read (%s)", path, e)
        return None
    if not isinstance(data, dict) or not any(isinstance(v, dict) and "models" in v for v in data.values()):
        logger.warning("POS_MODELS_FILE %s has no providers in models.dev's shape", path)
        return None
    _set_source("file", _iso_day(Path(path).stat().st_mtime))
    return data


def catalogue(*, refresh: bool = False) -> dict[str, Any]:
    """The model catalogue: where prices and context windows come from.

    In order: POS_MODELS_FILE when set; else a download from models.dev
    (or POS_MODELS_URL), kept on disk for a day; else the last good
    download; else the copy shipped with pos. A download is checked before
    it replaces the cached one (see `problem_with`); POS_MODELS_OFFLINE=1
    skips downloading. `source()` says which copy answered.

    Args:
        refresh: Ignore the cache's age and fetch again.

    Returns:
        The catalogue, or `{}` when there is none at all -- callers treat
        that as "no metadata".
    """
    if path := _env("POS_MODELS_FILE"):
        data = _from_file(path)
        if data is not None:
            return data
        return _fallback(_read_cache(), f"POS_MODELS_FILE {path} can't be used")

    cached = _read_cache()
    if cached and not refresh and time.time() - CACHE_PATH.stat().st_mtime < CACHE_TTL_SECONDS:
        _set_source("download", _cache_day())
        return cached
    if _offline():
        return _fallback(cached, "POS_MODELS_OFFLINE is set")

    global _retry_after
    if not refresh and time.monotonic() < _retry_after:
        return _fallback(cached, _source.get("reason") or f"{_host()} unreachable")
    fresh = _fetch()
    if fresh is None:
        _retry_after = time.monotonic() + RETRY_AFTER_SECONDS
        return _fallback(cached, f"{_host()} unreachable")
    if problem := problem_with(fresh):
        # Not tried again at once either: it is a 7 MB download.
        _retry_after = time.monotonic() + RETRY_AFTER_SECONDS
        return _fallback(cached, f"the download from {_host()} was rejected ({problem})")
    _retry_after = 0.0

    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=CACHE_PATH.parent, prefix=".models.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(fresh, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, CACHE_PATH)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        logger.warning("could not cache the model catalogue: %s", e)
    _set_source("download", _iso_day(time.time()))
    return fresh


def source() -> dict[str, Any]:
    """Where prices come from right now, for the usage page.

    Returns:
        `source`: "download" (models.dev or POS_MODELS_URL, within the last
        day), "cache" (an older download), "snapshot" (the list shipped with
        pos), "file" (POS_MODELS_FILE) or "none"; `updated`, that copy's
        date (YYYY-MM-DD); `reason`, why it isn't a fresh download, when it
        isn't; and `summary`, one line saying all of that.
    """
    catalogue()
    src, updated, reason = _source["source"], _source["updated"], _source["reason"]
    summary = {
        "download": f"{_host()}, updated {updated}",
        "cache": f"{_host()}, downloaded {updated}",
        "snapshot": f"built-in list from {updated or 'an unknown date'}",
        "file": f"{_env('POS_MODELS_FILE')}, updated {updated}",
        "none": "none found",
    }[src]
    if reason:
        summary += f" -- {reason}"
    return {"source": src, "updated": updated, "reason": reason, "summary": summary}


_snapshot: dict[str, Any] | None = None


def snapshot() -> dict[str, Any]:
    """The catalogue copy shipped with pos (see SNAPSHOT_PATH); `{}` if missing."""
    global _snapshot
    if _snapshot is None:
        try:
            _snapshot = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.warning("no built-in model catalogue (%s)", e)
            _snapshot = {}
    return _snapshot


def slim(data: dict[str, Any]) -> dict[str, Any]:
    """The part of a catalogue pos reads: its providers, and per model the
    fields `lookup` uses. 7 MB becomes a few hundred KB."""
    out: dict[str, Any] = {"_meta": {"generated": _iso_day(time.time())}}
    for provider in _SNAPSHOT_PROVIDERS:
        models = (data.get(provider) or {}).get("models") or {}
        out[provider] = {"models": {
            name: {k: entry[k] for k in _SNAPSHOT_FIELDS if k in entry} for name, entry in sorted(models.items())
        }}
    return out


def _candidates(name: str):
    """Names to try, most specific first.

    A reply reports `gpt-5.6-luna-2026-07-09` while the catalogue lists
    `gpt-5.6-luna`, so trailing version segments are peeled off one at a
    time until something matches.

    Args:
        name: The model or deployment name.

    Yields:
        Progressively shorter names.
    """
    parts = name.split("-")
    for stop in range(len(parts), 0, -1):
        yield "-".join(parts[:stop])


def _rates(cost: dict[str, Any] | None) -> Rates | None:
    """Builds a Rates from one of models.dev's cost objects."""
    if not cost:
        return None
    rate = float(cost.get("input") or 0.0)
    # No cache price listed means none is known, not that cached tokens are
    # free: they are billed as ordinary input until a price says otherwise.
    # (OpenAI, for one, charges nothing extra to write the cache.)
    return Rates(
        input=rate,
        cached=float(cost["cache_read"]) if cost.get("cache_read") is not None else rate,
        cache_write=float(cost["cache_write"]) if cost.get("cache_write") is not None else rate,
        output=float(cost.get("output") or 0.0),
    )


def lookup(provider: str, name: str) -> ModelInfo:
    """Finds what a model costs and how much it holds.

    Args:
        provider: "openai", "azure_openai", or any other models.dev
            provider key.
        name: The model name, or on Azure the deployment name -- which only
            matches if whoever created it used the model's own name, or
            .env maps it to one (`prod-chat=gpt-5`, see config.catalogue_name).

    Returns:
        A ModelInfo. Its fields are None when the model isn't listed; the
        caller falls back to whatever `.env` provides.
    """
    if provider == "lmstudio":
        return lmstudio_info(name)
    prov = providers.get(provider)
    if prov is not None and prov.protocol == "openai_compatible" and prov.local:
        return local_openai_info(prov, name)

    if prov is not None and prov.protocol in providers.PLAN_PROTOCOLS:
        return _plan_info(prov.protocol, name)

    data = catalogue()
    key = _PROVIDER_ALIASES.get(provider, provider)
    models = (data.get(key) or {}).get("models") or {}

    entry = None
    for candidate in _candidates(config.catalogue_name(provider, name)):
        if candidate in models:
            entry = models[candidate]
            break
    if entry is None:
        return ModelInfo(name=name)

    limit = entry.get("limit") or {}
    cost = entry.get("cost") or {}
    levels, level_default = _effort_levels(entry)
    if prov is not None and prov.protocol in ("anthropic", "google_genai"):
        levels, level_default = _native_levels(prov.protocol, entry, levels, level_default)
    short = _rates(cost)

    # A second tier appears once the prompt passes a size, which is how the
    # gpt-5 family prices long context. No tier means one price throughout.
    long_rates, threshold = short, None
    for tier in cost.get("tiers") or []:
        size = (tier.get("tier") or {}).get("size")
        if size:
            long_rates, threshold = _rates(tier), int(size)
            break

    return ModelInfo(
        name=name,
        context_window=limit.get("context"),
        max_output=limit.get("output"),
        short=short,
        long=long_rates,
        long_threshold=threshold,
        reasoning=bool(entry.get("reasoning")),
        thinking=levels,
        thinking_default=level_default,
        vision="image" in ((entry.get("modalities") or {}).get("input") or []),
    )


# For a model the catalogue doesn't list yet.
_PLAN_WINDOW = 200_000


def _plan_info(protocol: str, name: str) -> ModelInfo:
    """A model on a subscription: its size from the catalogue, under the
    vendor's own API, and its thinking levels from the program that runs it."""
    module = providers.plan_module(protocol)
    if protocol == "claude_plan":
        known = module.resolved(name)
        base, default = lookup("anthropic", known["resolved"]), "high"
        vision = True
    else:
        known = module.known(name)
        base, default = lookup("openai", name), known["default_effort"]
        vision = known["vision"]
    levels = tuple(known["efforts"])
    return ModelInfo(
        name=name,
        context_window=base.context_window or _PLAN_WINDOW,
        max_output=base.max_output,
        reasoning=True,
        thinking=levels,
        thinking_default=default if default in levels else (levels[0] if levels else None),
        vision=vision,
    )


OPENAI_MODELS_URL = "https://api.openai.com/v1/models"
_OPENAI_ERROR_TTL = 60
_openai_cache: dict[str, tuple[float, list[str], str | None]] = {}

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class _NoCrossOriginAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Strips auth headers on cross-origin redirects and blocks link-local / downgrade redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_new = urllib.parse.urljoin(req.full_url, newurl)
        old_parts = urllib.parse.urlsplit(req.full_url)
        new_parts = urllib.parse.urlsplit(resolved_new)
        old_scheme = old_parts.scheme.lower()
        new_scheme = new_parts.scheme.lower()
        new_host = (new_parts.hostname or "").lower()

        if new_scheme not in ("http", "https") or not new_host:
            raise urllib.error.URLError("Redirect to unsupported URL scheme blocked.")

        if new_host.startswith("169.254."):
            raise urllib.error.URLError("Redirect to link-local address blocked.")
        is_loopback = new_host in _LOOPBACK_HOSTS
        try:
            ip = ipaddress.ip_address(new_host)
        except ValueError:
            ip = None
        if ip is not None:
            if ip.is_link_local or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped and ip.ipv4_mapped.is_link_local):
                raise urllib.error.URLError("Redirect to link-local address blocked.")
            if ip.is_loopback:
                is_loopback = True

        if old_scheme == "https" and new_scheme == "http" and not is_loopback:
            raise urllib.error.URLError("Redirect scheme downgrade from https to http blocked.")

        new_req = super().redirect_request(req, fp, code, msg, headers, resolved_new)
        if new_req is None:
            return None

        old_origin = (old_scheme, (old_parts.hostname or "").lower(), old_parts.port or (443 if old_scheme == "https" else 80))
        new_origin = (new_scheme, new_host, new_parts.port or (443 if new_scheme == "https" else 80))
        if old_origin != new_origin:
            for hdrs in (new_req.headers, new_req.unredirected_hdrs):
                for k in list(hdrs):
                    if k.lower() in ("authorization", "x-api-key"):
                        hdrs.pop(k, None)
        return new_req


_STDLIB_URLOPEN = urllib.request.urlopen
_SAFE_OPENER = urllib.request.build_opener(_NoCrossOriginAuthRedirect())


def _safe_urlopen(request: urllib.request.Request, timeout: float):
    if urllib.request.urlopen is not _STDLIB_URLOPEN:
        return urllib.request.urlopen(request, timeout=timeout)
    return _SAFE_OPENER.open(request, timeout=timeout)


def openai_models(api_key: str) -> tuple[list[str], str | None]:
    """The chat models an OpenAI key can reach.

    OpenAI, unlike Azure, will list what the key has access to -- so there
    is nothing for the user to type. The raw list also contains embeddings,
    audio and image models, so it is intersected with the catalogue's chat
    entries: that both filters it and guarantees every name returned has
    rates and a context window to show.

    Cached in memory for the process's lifetime plus a TTL, since it barely
    changes and a chat request should not wait on it.

    Args:
        api_key: The OpenAI key.

    Returns:
        Sorted model ids, and a message if the call failed.
    """
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    cached = _openai_cache.get(key_hash)
    if cached:
        ttl = _OPENAI_ERROR_TTL if cached[2] is not None else CACHE_TTL_SECONDS
        if time.time() - cached[0] < ttl:
            return cached[1], cached[2]

    request = urllib.request.Request(
        OPENAI_MODELS_URL,
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": "pos-harness"},
    )
    try:
        with _safe_urlopen(request, timeout=15) as response:
            payload = json.loads(response.read(_MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as e:
        message = (
            "OpenAI rejected the API key. Check OPENAI_API_KEY in .env."
            if e.code in (401, 403)
            else f"Could not list OpenAI models (HTTP {e.code})."
        )
        _openai_cache[key_hash] = (time.time(), [], message)
        return [], message
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        message = f"Could not reach OpenAI to list models ({e})."
        _openai_cache[key_hash] = (time.time(), [], message)
        return [], message

    known = (catalogue().get("openai") or {}).get("models") or {}
    ids = sorted(m["id"] for m in payload.get("data", []) if m.get("id") in known)
    _openai_cache[key_hash] = (time.time(), ids, None)
    return ids, None


def _lmstudio_base_url() -> str:
    """Base URL for LM Studio: `providers.json` when customized, else `config.LMSTUDIO_BASE_URL`."""
    saved = providers.saved_entry("lmstudio")
    entry = providers.get("lmstudio")
    if saved and saved.get("base_url") and entry is not None:
        return entry.resolved_base_url()
    if config.LMSTUDIO_BASE_URL:
        return config.LMSTUDIO_BASE_URL
    return entry.resolved_base_url() if entry is not None else ""


def _lmstudio_headers() -> dict[str, str]:
    """Headers for LM Studio's REST calls, with its API token if one is set."""
    headers = {"User-Agent": "pos-harness"}
    saved = providers.saved_entry("lmstudio")
    entry = providers.get("lmstudio")
    if saved and "api_key" in saved and entry is not None:
        key = entry.resolved_api_key()
    else:
        key = config.LMSTUDIO_API_KEY or (entry.resolved_api_key() if entry is not None else "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


_LOCAL_FALLBACKS = ("http://127.0.0.1:1234/v1", "http://127.0.0.1:8080/v1")


def _lmstudio_models_once(base_url: str) -> tuple[list[str], str | None, bool]:
    """Queries one local OpenAI-compatible server.

    Returns (ids, error, reachable_or_loading).
    """
    # The native API says which models are loaded and what type each is; the
    # OpenAI-compatible list (the fallback) says neither.
    host = base_url.rstrip("/").removesuffix("/v1")
    try:
        native = _lmstudio_get(host, "/api/v0/models").get("data") or []
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        native = []
    if native:
        chat = [m for m in native if m.get("id") and m.get("type") != "embeddings"]
        loaded = sorted(m["id"] for m in chat if m.get("state") == "loaded")
        return loaded + sorted(m["id"] for m in chat if m.get("state") != "loaded"), None, True
    request = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers=_lmstudio_headers())
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read(_MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as e:
        if e.code == 503:
            return (
                [],
                f"Local server at {base_url} is still loading the model (HTTP 503). Refresh in a few seconds.",
                True,
            )
        return [], f"Could not reach LM Studio at {base_url} ({e}).", False
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        return [], f"Could not reach LM Studio at {base_url} ({e}).", False
    return sorted(m["id"] for m in payload.get("data", [])), None, True


def lmstudio_models(base_url: str) -> tuple[list[str], str | None]:
    """The models an LM Studio server currently has loaded."""
    ids, error, _ = _lmstudio_models_once(base_url)
    return ids, error


# A local model costs nothing per token. Real zeros, not _UNKNOWN's
# "we don't know" zeros -- so the model counts as priced.
_FREE = Rates(input=0.0, cached=0.0, cache_write=0.0, output=0.0)


# Endpoints a server answered 404 for, by (host, path), with when. Other
# OpenAI-compatible servers (llama.cpp's llama-server) have no LM Studio
# API, and asking on every turn filled their log with 404s. Forgotten after
# a while, in case LM Studio is started on that port instead.
_MISSING: dict[tuple[str, str], float] = {}
MISSING_TTL_SECONDS = 10 * 60


def _local_get(host: str, path: str, headers: dict[str, str], timeout: float = 1.5) -> dict[str, Any]:
    key = (host, path)
    if time.time() - _MISSING.get(key, float("-inf")) < MISSING_TTL_SECONDS:
        raise urllib.error.HTTPError(f"{host}{path}", 404, "Not Found (remembered)", {}, None)  # type: ignore[arg-type]
    request = urllib.request.Request(f"{host}{path}", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read(_MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            _MISSING[key] = time.time()
        raise


def _lmstudio_get(host: str, path: str) -> dict[str, Any]:
    return _local_get(host, path, _lmstudio_headers())


def lmstudio_info(name: str) -> ModelInfo:
    """What LM Studio itself says about one of its models.

    A local model is in no catalogue -- it is whatever file the user
    downloaded -- so the server running it is the only source. Its native
    REST API (`/api/v1/models`) reports the context length the model is
    loaded with (what a conversation actually has to fit in) and its
    thinking options, e.g. `{"allowed_options": ["off", "on"]}`. Older LM
    Studio only has `/api/v0/models`, which gives the context but nothing
    about thinking.

    Not cached: the user can reload a model with a different context length
    at any time, and the call is local and near-instant.

    Args:
        name: The model id as LM Studio lists it, e.g. "qwen/qwen3.5-9b".

    Returns:
        A ModelInfo priced at zero. `context_window` is None when LM Studio
        is unreachable or doesn't know the model.
    """
    info = ModelInfo(name=name, short=_FREE, long=_FREE)
    base_url = _lmstudio_base_url()
    if not base_url:
        return info
    # base_url ends in /v1; the native API lives at the same host.
    host = base_url.rstrip("/").removesuffix("/v1")
    try:
        payload = _lmstudio_get(host, "/api/v1/models")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        payload = None
    if payload is not None:
        entry = next((m for m in payload.get("models") or [] if m.get("key") == name), None)
        if entry is None:
            return info
        loaded = next((i.get("config") or {} for i in entry.get("loaded_instances") or []), {})
        thinking = (entry.get("capabilities") or {}).get("reasoning") or {}
        return dataclasses.replace(
            info,
            context_window=loaded.get("context_length") or entry.get("max_context_length"),
            reasoning=bool(thinking),
            thinking=tuple(str(o) for o in thinking.get("allowed_options") or ()),
            thinking_default=thinking.get("default"),
            vision=bool((entry.get("capabilities") or {}).get("vision")),
        )

    try:
        payload = _lmstudio_get(host, "/api/v0/models")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            logger.warning("Could not ask LM Studio about %s: %s", name, e)
            return info
        # Not LM Studio: perhaps llama.cpp's llama-server.
        return _llama_server_info(host, info)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        logger.warning("Could not ask LM Studio about %s: %s", name, e)
        return info
    entry = next((m for m in payload.get("data", []) if m.get("id") == name), None)
    if entry is None:
        return info
    return dataclasses.replace(
        info,
        context_window=entry.get("loaded_context_length") or entry.get("max_context_length"),
        vision=(entry.get("type") == "vlm"),
    )


def _auth_headers(api_key: str) -> dict[str, str]:
    headers = {"User-Agent": "pos-harness"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def provider_models(
    entry: providers.ProviderConfig, timeout: float | None = None, refresh: bool = False
) -> tuple[list[str], str | None, str]:
    """Lists models for one provider.

    `refresh` skips what was remembered (a plan's login, just changed).

    Returns `(model_ids, error_message, status)` where `status` is one of:
    `"online"`, `"loading"`, `"offline"`, `"unconfigured"`, `"error"`.
    """
    if entry.protocol in providers.PLAN_PROTOCOLS:
        module = providers.plan_module(entry.protocol)
        found, err = module.models(refresh=refresh)
        return [m["id"] for m in found], err, "online" if found else "unconfigured"

    if not entry.is_configured():
        return [], None, "unconfigured"

    if entry.protocol == "azure_openai":
        return list(entry.models), None, "online"

    if entry.protocol == "openai":
        ids, err = openai_models(entry.resolved_api_key())
        merged = list(ids)
        for m in entry.models:
            if m not in merged:
                merged.append(m)
        if err and not merged:
            return [], err, "error"
        return merged, err, "online"

    if entry.protocol == "anthropic":
        api_key = entry.resolved_api_key()
        base = (entry.resolved_base_url() or "https://api.anthropic.com").rstrip("/")
        req = urllib.request.Request(
            f"{base}/v1/models",
            headers={
                "User-Agent": "pos-harness",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        ids: list[str] = []
        err: str | None = None
        try:
            with _safe_urlopen(req, timeout=timeout or 5.0) as resp:
                payload = json.loads(resp.read(_MAX_RESPONSE_BYTES))
            ids = sorted(m["id"] for m in payload.get("data", []) if isinstance(m, dict) and m.get("id"))
        except urllib.error.HTTPError as e:
            err = f"Anthropic returned HTTP {e.code}."
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
            err = f"Could not reach Anthropic ({e})."
        merged = list(ids)
        for m in entry.models:
            if m not in merged:
                merged.append(m)
        if err and not merged:
            return [], err, "error"
        return merged, err, "online"

    if entry.protocol == "google_genai":
        api_key = entry.resolved_api_key()
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(api_key, safe='')}"
        req = urllib.request.Request(url, headers={"User-Agent": "pos-harness"})
        ids = []
        err = None
        try:
            with _safe_urlopen(req, timeout=timeout or 5.0) as resp:
                payload = json.loads(resp.read(_MAX_RESPONSE_BYTES))
            for m in payload.get("models", []):
                if not isinstance(m, dict):
                    continue
                methods = m.get("supportedGenerationMethods") or []
                if methods and "generateContent" not in methods:
                    continue
                name = str(m.get("name") or "").removeprefix("models/")
                if name:
                    ids.append(name)
            ids.sort()
        except urllib.error.HTTPError as e:
            err = f"Google Gemini returned HTTP {e.code}."
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
            err = f"Could not reach Google Gemini ({e})."
        merged = list(ids)
        for m in entry.models:
            if m not in merged:
                merged.append(m)
        if err and not merged:
            return [], err, "error"
        return merged, err, "online"

    # openai_compatible (LM Studio, llama.cpp, Ollama, OpenRouter, custom...)
    base_url = entry.resolved_base_url()
    api_key = entry.resolved_api_key()
    req_timeout = timeout if timeout is not None else (0.6 if entry.local else 5.0)
    headers = _auth_headers(api_key)

    if entry.id == "lmstudio":
        ids, err = lmstudio_models(base_url)
        if ids:
            merged = list(ids)
            for m in entry.models:
                if m not in merged:
                    merged.append(m)
            return merged, None, "online"
        if err and "503" in err:
            return [], err, "loading"
        return [], f"{entry.name} ({base_url}) isn't running.", "offline"

    req = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers=headers)
    try:
        with _safe_urlopen(req, timeout=req_timeout) as resp:
            payload = json.loads(resp.read(_MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as e:
        if e.code == 503:
            return [], f"{entry.name} ({base_url}) is still loading the model (HTTP 503).", "loading"
        return [], f"{entry.name} ({base_url}) returned HTTP {e.code}.", "error"
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        if entry.models and not entry.local:
            return list(entry.models), None, "online"
        return [], f"{entry.name} ({base_url}) isn't running.", "offline"

    ids = sorted(m["id"] for m in payload.get("data", []) if isinstance(m, dict) and m.get("id"))
    for m in entry.models:
        if m not in ids:
            ids.append(m)
    return ids, None, "online"


def _ollama_show_info(host: str, info: ModelInfo, headers: dict[str, str]) -> ModelInfo:
    """Probes Ollama's `POST /api/show` for context length, vision, and thinking support."""
    key = (host, "/api/show")
    if time.time() - _MISSING.get(key, float("-inf")) < MISSING_TTL_SECONDS:
        return info
    body = json.dumps({"name": info.name}).encode("utf-8")
    req = urllib.request.Request(
        f"{host}/api/show",
        data=body,
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            data = json.loads(resp.read(_MAX_RESPONSE_BYTES))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            _MISSING[key] = time.time()
        return info
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return info
    if not isinstance(data, dict):
        return info

    model_info = data.get("model_info") if isinstance(data.get("model_info"), dict) else {}
    ctx = None
    for k, v in model_info.items():
        if (k == "context_length" or k.endswith(".context_length")) and isinstance(v, (int, float)) and v > 0:
            ctx = int(v)
            break

    caps = {str(c).lower() for c in (data.get("capabilities") or []) if isinstance(c, str)}
    has_vision = "vision" in caps
    has_thinking = "thinking" in caps

    return dataclasses.replace(
        info,
        context_window=ctx or info.context_window,
        vision=info.vision or has_vision,
        reasoning=info.reasoning or has_thinking,
        thinking=("off", "on") if has_thinking and not info.thinking else info.thinking,
        thinking_default="on" if has_thinking and not info.thinking_default else info.thinking_default,
    )


def local_openai_info(entry: providers.ProviderConfig, name: str) -> ModelInfo:
    """Reads context length and vision support from a local OpenAI-compatible `/v1/models` response.

    Works with llama.cpp (`meta.n_ctx`, `architecture.input_modalities`, and `/props`),
    Ollama (`/api/show`), and generic local servers that expose `context_length` / `max_context_length`.
    """
    info = ModelInfo(name=name, short=_FREE, long=_FREE)
    base_url = entry.resolved_base_url()
    if not base_url:
        return info
    api_key = entry.resolved_api_key()
    host = base_url.rstrip("/").removesuffix("/v1")
    headers = _auth_headers(api_key)
    req = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers=headers)
    payload: dict[str, Any] = {}
    try:
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            payload = json.loads(resp.read(_MAX_RESPONSE_BYTES))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        payload = {}

    listed = [m for m in payload.get("data", []) if isinstance(m, dict)]
    item = next((m for m in listed if m.get("id") == name), None)
    ctx = None
    if item is not None:
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
        arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
        ctx = meta.get("n_ctx") or item.get("context_length") or item.get("max_context_length")
        modalities = arch.get("input_modalities") or []
        info = dataclasses.replace(
            info,
            context_window=int(ctx) if ctx else None,
            vision="image" in modalities,
        )
    if entry.id == "ollama":
        return _ollama_show_info(host, info, headers)
    if not ctx or entry.id == "llamacpp":
        llama = _llama_server_info(host, info, api_key=api_key, listed=listed)
        info = dataclasses.replace(
            info,
            context_window=llama.context_window or info.context_window,
            vision=info.vision or llama.vision,
            reasoning=info.reasoning or llama.reasoning,
            thinking=llama.thinking or info.thinking,
            thinking_default=llama.thinking_default or info.thinking_default,
        )
        if not info.context_window and (host, "/props") in _MISSING:
            info = _ollama_show_info(host, info, headers)
    return info


def _llama_server_info(
    host: str,
    info: ModelInfo,
    api_key: str = "",
    listed: list[dict[str, Any]] | None = None,
) -> ModelInfo:
    """What llama.cpp's llama-server says about the model it serves.

    It speaks the same OpenAI API as LM Studio but has neither of its model
    lists. `/props` gives the context it was started with (`-c`) and whether
    a vision projector is loaded; failing that, `/v1/models` has the
    model's trained context (`meta.n_ctx_train`). Without a window pos
    never summarizes, never clears old tool results, and a long chat
    overflows the server.
    """
    headers = _auth_headers(api_key)
    try:
        props = _local_get(host, "/props", headers)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        props = {}
    settings = props.get("default_generation_settings") or {}
    window = settings.get("n_ctx") or props.get("n_ctx")
    if not window:
        if listed is None:
            try:
                listed = _local_get(host, "/v1/models", headers).get("data") or []
            except (urllib.error.URLError, TimeoutError, ValueError, OSError):
                listed = []
        entry = next((m for m in listed if m.get("id") == info.name), listed[0] if len(listed) == 1 else None)
        window = ((entry or {}).get("meta") or {}).get("n_ctx_train")
    if not props and not window:
        if (host, "/props") not in _MISSING_LOGGED:
            _MISSING_LOGGED.add((host, "/props"))
            logger.warning("%s has no LM Studio or llama-server API: %s's context window is unknown "
                           "(set POS_CONTEXT_WINDOW).", host, info.name)
        return info
    template = str(props.get("chat_template") or "")
    has_reasoning = info.reasoning or "<think>" in template or "enable_thinking" in template
    return dataclasses.replace(
        info,
        context_window=int(window) if window else None,
        reasoning=has_reasoning,
        thinking=("off", "on") if has_reasoning and not info.thinking else info.thinking,
        thinking_default="on" if has_reasoning and not info.thinking_default else info.thinking_default,
        vision=bool((props.get("modalities") or {}).get("vision")),
    )


_MISSING_LOGGED: set[tuple[str, str]] = set()


if __name__ == "__main__":
    # `python -m pos.models snapshot`: rewrites the shipped copy from
    # models.dev, or from the cached download when it can't be reached.
    import sys

    if sys.argv[1:] != ["snapshot"]:
        sys.exit("usage: python -m pos.models snapshot")
    fetched = _fetch()
    if fetched is not None and (problem := problem_with(fetched)):
        sys.exit(f"The download looks wrong ({problem}); the snapshot was left alone.")
    data = fetched or _read_cache()
    if not data:
        sys.exit("models.dev can't be reached and nothing is cached.")
    SNAPSHOT_PATH.write_text(json.dumps(slim(data), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {SNAPSHOT_PATH} ({SNAPSHOT_PATH.stat().st_size // 1024} KB)")
