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
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any

from pos import config, providers, db

logger = logging.getLogger(__name__)

API_URL = "https://models.dev/api.json"
CACHE_PATH = db.DB_DIR / "models.json"
CACHE_TTL_SECONDS = 24 * 60 * 60
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_CATALOGUE_BYTES = 10 * 1024 * 1024

# models.dev keys Azure models under "azure", but init_chat_model wants
# "azure_openai". Anthropic and the rest are listed under their own names.
_PROVIDER_ALIASES = {"azure_openai": "azure"}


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
    if provider == "lmstudio":
        # LM Studio takes OpenAI's effort words: "none" is off, and "on" is
        # what it does unasked (any other word logs a warning and means on).
        return "none" if level == "off" else None
    return level


def _fetch() -> dict[str, Any] | None:
    """Downloads the catalogue, or returns None if it can't be reached."""
    # models.dev answers 403 to urllib's default User-Agent, so send a real
    # one naming this app.
    request = urllib.request.Request(API_URL, headers={"User-Agent": "pos-harness"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read(_MAX_CATALOGUE_BYTES))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        logger.warning("could not reach models.dev (%s); using the cached copy", e)
        return None


def catalogue(*, refresh: bool = False) -> dict[str, Any]:
    """The models.dev catalogue, from disk when it's fresh enough.

    Args:
        refresh: Ignore the cache's age and fetch again.

    Returns:
        The catalogue, or `{}` when there is neither a usable cache nor a
        reachable network -- callers treat that as "no metadata".
    """
    cached: dict[str, Any] | None = None
    if CACHE_PATH.is_file():
        age = time.time() - CACHE_PATH.stat().st_mtime
        try:
            cached = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
        if cached and not refresh and age < CACHE_TTL_SECONDS:
            return cached

    fresh = _fetch()
    if fresh is None:
        return cached or {}

    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(fresh), encoding="utf-8")
    except OSError as e:
        logger.warning("could not cache the model catalogue: %s", e)
    return fresh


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
    return Rates(
        input=float(cost.get("input") or 0.0),
        cached=float(cost.get("cache_read") or 0.0),
        cache_write=float(cost.get("cache_write") or 0.0),
        output=float(cost.get("output") or 0.0),
    )


def lookup(provider: str, name: str) -> ModelInfo:
    """Finds what a model costs and how much it holds.

    Args:
        provider: "openai", "azure_openai", or any other models.dev
            provider key.
        name: The model name, or on Azure the deployment name -- which only
            matches if whoever created it used the model's own name.

    Returns:
        A ModelInfo. Its fields are None when the model isn't listed; the
        caller falls back to whatever `.env` provides.
    """
    if provider == "lmstudio":
        return lmstudio_info(name)
    prov = providers.get(provider)
    if prov is not None and prov.protocol == "openai_compatible" and prov.local:
        return local_openai_info(prov, name)

    data = catalogue()
    key = _PROVIDER_ALIASES.get(provider, provider)
    models = (data.get(key) or {}).get("models") or {}

    entry = None
    for candidate in _candidates(name):
        if candidate in models:
            entry = models[candidate]
            break
    if entry is None:
        return ModelInfo(name=name)

    limit = entry.get("limit") or {}
    cost = entry.get("cost") or {}
    levels, level_default = _effort_levels(entry)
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


OPENAI_MODELS_URL = "https://api.openai.com/v1/models"
_openai_cache: dict[str, tuple[float, list[str], str | None]] = {}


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
    if cached and time.time() - cached[0] < CACHE_TTL_SECONDS:
        return cached[1], cached[2]

    request = urllib.request.Request(
        OPENAI_MODELS_URL,
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": "pos-harness"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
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


def _lmstudio_headers() -> dict[str, str]:
    """Headers for LM Studio's REST calls, with its API token if one is set."""
    headers = {"User-Agent": "pos-harness"}
    if config.LMSTUDIO_API_KEY:
        headers["Authorization"] = f"Bearer {config.LMSTUDIO_API_KEY}"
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
    """The models an LM Studio or llama.cpp server currently has loaded.

    Unlike OpenAI's, these ids won't be in models.dev's catalogue -- they're
    whatever the user downloaded -- so nothing is filtered out. Not cached:
    the loaded set changes as the user swaps models, and the call is a local,
    near-instant one anyway.

    If `base_url` is unreachable, checks the other default local server
    (LM Studio on :1234 or llama.cpp on :8080) and switches `config.LMSTUDIO_BASE_URL`
    when one answers, so switching local servers works without restarting pos.
    """
    ids, error, reachable = _lmstudio_models_once(base_url)
    if reachable:
        return ids, error
    norm = base_url.rstrip("/").replace("://localhost:", "://127.0.0.1:")
    if norm in _LOCAL_FALLBACKS:
        for alt in _LOCAL_FALLBACKS:
            if alt == norm:
                continue
            alt_ids, alt_err, alt_ok = _lmstudio_models_once(alt)
            if alt_ok:
                config.LMSTUDIO_BASE_URL = alt
                return alt_ids, alt_err
    return ids, error


# A local model costs nothing per token. Real zeros, not _UNKNOWN's
# "we don't know" zeros -- so the model counts as priced.
_FREE = Rates(input=0.0, cached=0.0, cache_write=0.0, output=0.0)


def _lmstudio_get(host: str, path: str) -> dict[str, Any]:
    request = urllib.request.Request(f"{host}{path}", headers=_lmstudio_headers())
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read(_MAX_RESPONSE_BYTES))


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
    if not config.LMSTUDIO_BASE_URL:
        return info
    # base_url ends in /v1; the native API lives at the same host.
    host = config.LMSTUDIO_BASE_URL.rstrip("/").removesuffix("/v1")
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
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        logger.warning("Could not ask LM Studio about %s: %s", name, e)
        return info
    entry = next((m for m in payload.get("data", []) if m.get("id") == name), None)
    if entry is None:
        return info
    return dataclasses.replace(
        info,
        context_window=entry.get("loaded_context_length") or entry.get("max_context_length"),
    )


def _auth_headers(api_key: str) -> dict[str, str]:
    headers = {"User-Agent": "pos-harness"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def provider_models(entry: providers.ProviderConfig, timeout: float | None = None) -> tuple[list[str], str | None, str]:
    """Lists models for one provider.

    Returns `(model_ids, error_message, status)` where `status` is one of:
    `"online"`, `"loading"`, `"offline"`, `"unconfigured"`, `"error"`.
    """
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

    # openai_compatible (LM Studio, llama.cpp, Ollama, OpenRouter, custom...)
    base_url = entry.resolved_base_url()
    api_key = entry.resolved_api_key()
    req_timeout = timeout if timeout is not None else (0.6 if entry.local else 5.0)
    headers = _auth_headers(api_key)

    if entry.id == "lmstudio":
        host = base_url.rstrip("/").removesuffix("/v1")
        try:
            req = urllib.request.Request(f"{host}/api/v0/models", headers=headers)
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                native = json.loads(resp.read(_MAX_RESPONSE_BYTES)).get("data") or []
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            native = []
        if native:
            chat = [m for m in native if m.get("id") and m.get("type") != "embeddings"]
            loaded = sorted(m["id"] for m in chat if m.get("state") == "loaded")
            ids = loaded + sorted(m["id"] for m in chat if m.get("state") != "loaded")
            for m in entry.models:
                if m not in ids:
                    ids.append(m)
            return ids, None, "online"

    req = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=req_timeout) as resp:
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


def local_openai_info(entry: providers.ProviderConfig, name: str) -> ModelInfo:
    """Reads context length and vision support from a local OpenAI-compatible `/v1/models` response.

    Works with llama.cpp (`meta.n_ctx`, `architecture.input_modalities`) as well
    as generic local servers that expose `context_length` / `max_context_length`.
    """
    info = ModelInfo(name=name, short=_FREE, long=_FREE)
    base_url = entry.resolved_base_url()
    if not base_url:
        return info
    req = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers=_auth_headers(entry.resolved_api_key()))
    try:
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            payload = json.loads(resp.read(_MAX_RESPONSE_BYTES))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return info

    item = next((m for m in payload.get("data", []) if isinstance(m, dict) and m.get("id") == name), None)
    if item is None:
        return info
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
    ctx = meta.get("n_ctx") or item.get("context_length") or item.get("max_context_length")
    modalities = arch.get("input_modalities") or []
    vision = "image" in modalities
    return dataclasses.replace(
        info,
        context_window=int(ctx) if ctx else None,
        vision=vision,
    )
