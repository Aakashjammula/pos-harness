"""Computes the USD cost of one model call from its token usage.

Rates come from the model catalogue (see models.py), so switching model or
provider switches the arithmetic with it. For Azure, `.env` can still
override any single value, for a deployment the catalogue has never heard
of or a price that changed before the catalogue caught up.

Grounded in a real observed `usage_metadata` shape (not assumed): the
`cache_read` and `cache_creation` counts LangChain reports are a breakdown
*of* `input_tokens`, not additional tokens on top of it.

These are estimates from list prices: the provider's bill (Azure Cost
Management, OpenAI's usage page) is the real figure.
"""

from __future__ import annotations

import dataclasses
import functools

from pos import config, models, providers

# The rates of a model nothing is known about. Never used to price a call:
# a Plan holding them has `known` False, and its calls are "unknown", not $0.
_UNKNOWN = models.Rates(input=0.0, cached=0.0, cache_write=0.0, output=0.0)

# What a call to a model on this machine costs: nothing.
_FREE = models.Rates(input=0.0, cached=0.0, cache_write=0.0, output=0.0)

# The overrides are AZURE_OPENAI_* variables, for Azure deployments; applied
# to every provider they once repriced OpenAI and even local models too.
_OVERRIDDEN_PROVIDER = "azure_openai"


@dataclasses.dataclass(frozen=True)
class Plan:
    """The numbers needed to price and size one model.

    Attributes:
        short: Rates below `long_threshold` input tokens.
        long: Rates at or above it.
        long_threshold: Where the second tier starts; None for one tier.
        context_window: Total tokens the model holds, or None if unknown.
        known: False when no price was found: its calls cost "unknown".
    """

    short: models.Rates
    long: models.Rates
    long_threshold: int | None
    context_window: int | None
    known: bool


def _apply(rates: models.Rates | None, override: dict[str, float | None]) -> models.Rates | None:
    """`rates` with the override's set values in place of its own.

    Fields neither sets fall back as the catalogue's do: cached and
    cache-write input to the input rate. None when input or output is still
    unknown after that -- a price with a hole in it is no price.
    """
    base = dataclasses.asdict(rates) if rates is not None else {}
    merged = {k: override[k] if override.get(k) is not None else base.get(k) for k in ("input", "cached", "cache_write", "output")}
    if merged["input"] is None or merged["output"] is None:
        return None
    merged["cached"] = merged["input"] if merged["cached"] is None else merged["cached"]
    merged["cache_write"] = merged["input"] if merged["cache_write"] is None else merged["cache_write"]
    return models.Rates(**merged)


def plan_for(spec: str, reported: str | None = None) -> Plan:
    """Everything needed to price and size one model.

    LM Studio models skip the cache: their context length is whatever the
    model is loaded with right now, which the user can change between turns.

    Args:
        spec: The model as configured -- "openai:gpt-5", or a bare name for
            whichever provider the keys point at.
        reported: The model id the reply carried; see `_plan`.

    Returns:
        A Plan.
    """
    prov_id = config.split_model(spec)[0]
    prov = providers.get(prov_id)
    if prov_id == "lmstudio" or (prov is not None and prov.local):
        # Free whatever the lookup said. The lookups already give zeros, so
        # this changes nothing today; it is the guard that a local model is
        # never priced by a later lookup change, a catalogue entry sharing
        # its name, or an override meant for a cloud provider (the overrides
        # once did: see _OVERRIDDEN_PROVIDER). Known, so not "unpriced".
        return dataclasses.replace(_plan(spec, reported), short=_FREE, long=_FREE, known=True)
    if prov is not None and prov.protocol in providers.PLAN_PROTOCOLS:
        # Covered by the subscription. Not cached: the context window is
        # known better once the program has listed its models.
        return dataclasses.replace(_plan(spec, reported), short=_FREE, long=_FREE, known=True)
    return _catalogue_plan(spec, reported)


@functools.lru_cache(maxsize=64)
def _catalogue_plan(spec: str, reported: str | None = None) -> Plan:
    """`_plan`, cached -- for catalogue models, whose answer doesn't change."""
    return _plan(spec, reported)


def _plan(spec: str, reported: str | None = None) -> Plan:
    """Everything needed to price and size one model.

    Called through `plan_for`, which caches it for catalogue models.

    Args:
        spec: The model as configured -- "openai:gpt-5", or a bare name for
            whichever provider the keys point at. Its provider decides which
            price table is read, since the two differ.
        reported: The model id the reply carried, tried when `spec`'s name
            is an Azure deployment the catalogue has never heard of. (The
            Responses API often reports the deployment name itself, so
            `name=model` in POS_MODELS is the dependable way.)

    Returns:
        A Plan. `known` is False when the model is unrecognised and nothing
        in `.env` filled the gap.
    """
    provider, name = config.split_model(spec)
    info = models.lookup(provider, name)
    if info.short is None and reported and reported != name:
        info = models.lookup(provider, reported)

    short: models.Rates | None = info.short
    long_rates: models.Rates | None = info.long if info.long_threshold else None
    threshold = info.long_threshold
    window = config.CONTEXT_WINDOW_OVERRIDE or info.context_window
    if provider == _OVERRIDDEN_PROVIDER:
        short = _apply(short, config.PRICE_SHORT_OVERRIDE)
        long_rates = _apply(long_rates or short, config.PRICE_LONG_OVERRIDE)
        threshold = config.LONG_CONTEXT_THRESHOLD_OVERRIDE or threshold

    return Plan(
        short=short or _UNKNOWN,
        long=long_rates or short or _UNKNOWN,
        long_threshold=threshold,
        context_window=window,
        known=short is not None,
    )


def call_cost(
    spec: str,
    input_tokens: int,
    output_tokens: int,
    cache_read: int,
    cache_creation: int,
    reported: str | None = None,
) -> float | None:
    """The USD cost of one model call, or None when its price is unknown.

    Args:
        spec: The model as configured, used to look up its rates.
        input_tokens: Total input tokens for the call, as reported in
            `usage_metadata["input_tokens"]`. Includes `cache_read` and
            `cache_creation` tokens -- they are not additional.
        output_tokens: Output tokens for the call.
        cache_read: Input tokens served from the prompt cache.
        cache_creation: Input tokens newly written to the prompt cache.
        reported: The model id the reply carried (see `_plan`).
    """
    plan = plan_for(spec, reported)
    if not plan.known:
        return None
    over_threshold = plan.long_threshold is not None and input_tokens > plan.long_threshold
    rates = plan.long if over_threshold else plan.short
    uncached = max(0, input_tokens - cache_read - cache_creation)

    return (
        uncached * rates.input
        + cache_read * rates.cached
        + cache_creation * rates.cache_write
        + output_tokens * rates.output
    ) / 1_000_000


def cost_usd(
    spec: str,
    input_tokens: int,
    output_tokens: int,
    cache_read: int,
    cache_creation: int,
    reported: str | None = None,
) -> float:
    """`call_cost`, with an unknown price counted as 0.0."""
    return call_cost(spec, input_tokens, output_tokens, cache_read, cache_creation, reported) or 0.0
