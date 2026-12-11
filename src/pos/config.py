"""Settings read from the environment.

Single local user, no database of credentials: every setting here comes
from `.env`, edited by hand. See `.env.example` for the full list.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_openai import ChatOpenAI
from pos import lmstudio, providers

_POS_REPO_RE = re.compile(r'^\s*name\s*=\s*["\']pos-harness["\']', re.MULTILINE)


def _is_pos_repo(cwd: Path) -> bool:
    pyproject = cwd / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        return bool(_POS_REPO_RE.search(pyproject.read_text(encoding="utf-8", errors="ignore")[:2048]))
    except OSError:
        return False


def _load_env(cwd: Path | None = None) -> None:
    """Loads `~/.config/pos/.env` first, then local `.env` only inside the pos-harness repo."""
    load_dotenv(Path.home() / ".config" / "pos" / ".env")
    base = cwd or Path.cwd()
    if _is_pos_repo(base):
        local_env = base / ".env"
        if local_env.is_file():
            load_dotenv(local_env)


_load_env()


def _int_env(name: str, default: int) -> int:
    """Reads an int from the environment, falling back to `default`."""
    raw = os.environ.get(name)
    return int(raw) if raw else default


def _optional_float_env(name: str) -> float | None:
    """Reads a float from the environment, or None when it isn't set."""
    raw = os.environ.get(name)
    return float(raw) if raw else None


def _detect_provider() -> tuple[str, str | None]:
    """Works out which provider to use from the keys that are present.

    Azure is chosen when it has both the endpoint and the key it needs,
    then OpenAI when its key is present, then LM Studio when only a base
    URL is given -- it needs no key at all, so it's the last resort rather
    than something that could out-rank a real, deliberately configured
    provider. Azure is checked first only because it needs two variables,
    so its presence is the more deliberate signal -- if more than one is
    set, delete the ones you don't want.

    Returns:
        The provider name, and a description of what's missing -- None when
        the configuration is usable.
    """
    if os.environ.get("AZURE_OPENAI_API_KEY") and os.environ.get("AZURE_OPENAI_ENDPOINT"):
        return "azure_openai", None
    if os.environ.get("OPENAI_API_KEY"):
        return "openai", None
    if os.environ.get("LMSTUDIO_BASE_URL"):
        return "lmstudio", None

    # Half-configured Azure is the likeliest mistake, so name the missing half.
    if os.environ.get("AZURE_OPENAI_ENDPOINT"):
        return "azure_openai", "AZURE_OPENAI_ENDPOINT is set but AZURE_OPENAI_API_KEY is not. Add it to .env."
    if os.environ.get("AZURE_OPENAI_API_KEY"):
        return "azure_openai", "AZURE_OPENAI_API_KEY is set but AZURE_OPENAI_ENDPOINT is not. Add it to .env."

    return "azure_openai", (
        "No provider configured. Set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_KEY, "
        "OPENAI_API_KEY, or LMSTUDIO_BASE_URL, in .env -- see .env.example."
    )


# The provider used when a model name doesn't name one itself. Follows from
# which keys exist; there is nothing to configure.
PROVIDER, CONFIG_ERROR = _detect_provider()

# LM Studio's OpenAI-compatible server, e.g. "http://localhost:1234/v1".
# Needs no key -- build_model below sends a placeholder one, since the
# OpenAI SDK requires the field to be non-empty even when the server
# ignores it.
def _ipv4_loopback(url: str | None) -> str | None:
    """`localhost` as `127.0.0.1`, on Windows.

    There `localhost` resolves to `::1` first, and a connection to a port
    nothing listens on over IPv6 takes ~2 s to be refused before Windows
    tries IPv4 -- where LM Studio listens. That was 2 s on every new
    connection, and pos asks LM Studio about the model on every turn.
    """
    if sys.platform != "win32" or not url:
        return url
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    if (parts.hostname or "").lower() != "localhost":
        return url
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit(parts._replace(netloc=f"127.0.0.1{port}"))


LMSTUDIO_BASE_URL = _ipv4_loopback(os.environ.get("LMSTUDIO_BASE_URL"))
# Only when LM Studio's server has "Require API token" on.
LMSTUDIO_API_KEY = os.environ.get("LMSTUDIO_API_KEY") or None

# Which providers this .env can actually reach.
AVAILABLE_PROVIDERS = {
    name
    for name, ready in (
        ("azure_openai", bool(os.environ.get("AZURE_OPENAI_API_KEY") and os.environ.get("AZURE_OPENAI_ENDPOINT"))),
        ("openai", bool(os.environ.get("OPENAI_API_KEY"))),
        ("lmstudio", bool(LMSTUDIO_BASE_URL)),
    )
    if ready
}

KEY_VARIABLES = {
    "azure_openai": "AZURE_OPENAI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "lmstudio": "LMSTUDIO_BASE_URL",
}


def split_model(spec: str) -> tuple[str, str]:
    """Splits a model specification into its provider and model name.

    `init_chat_model` already understands "<provider>:<model>", so naming
    the provider in the model is the cheapest way to let one .env hold keys
    for both and switch between them from the picker. A bare name means
    whichever provider the keys point at.

    Args:
        spec: "openai:gpt-5", "azure_openai:my-deployment", or "gpt-5".

    Returns:
        (provider, model name).
    """
    provider, separator, name = spec.partition(":")
    if separator and (provider in KEY_VARIABLES or provider in providers.known_ids()):
        return provider, name
    return PROVIDER, spec

# The model to use. On Azure this is a *deployment* name, chosen by whoever
# created it, so it only matches a catalogue entry when they used the
# model's own name. AZURE_OPENAI_DEPLOYMENT is still honoured so existing
# .env files keep working.
#
# Empty when nothing is set. There is deliberately no default: a name baked
# in here would be a deployment that exists on one Azure resource and
# nowhere else, so an unset POS_MODEL would fail with a 404 for a name the
# user never typed. With an OpenAI key the list can be discovered instead
# (see app.list_models), and Azure is told to set it.
MODEL_NAME = os.environ.get("POS_MODEL") or os.environ.get("AZURE_OPENAI_DEPLOYMENT") or ""

# A model for chat titles, e.g. a small cheap one. Empty (the default) means
# titles come from the first message with no model call -- a title request on
# the chat's own local model would take over its cache.
TITLE_MODEL = os.environ.get("POS_TITLE_MODEL", "").strip()

# Whether the agent's shell commands may use the network (pip install, curl).
# Off by default: a command that can reach the internet can also send your
# files somewhere. See sandbox.py.
SHELL_NETWORK = os.environ.get("POS_SHELL_NETWORK", "").strip().lower() in ("1", "true", "yes")

# Refuse shell commands when they can't be sandboxed (bubblewrap missing or
# blocked, or not Linux), instead of running them after an approval.
REQUIRE_SANDBOX = os.environ.get("POS_REQUIRE_SANDBOX", "").strip().lower() in ("1", "true", "yes")

# Host names the server answers to. Anything else is refused: a web page on
# another site can point its own domain at 127.0.0.1 ("DNS rebinding") and
# would otherwise get this API -- files and a shell -- from your browser.
# Add names with POS_ALLOWED_HOSTS=pos.lan,192.168.1.5 if you serve it to them.
ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1") + tuple(
    h.strip().lower() for h in os.environ.get("POS_ALLOWED_HOSTS", "").split(",") if h.strip()
)

# Models offered in the UI's picker, each optionally prefixed with its
# provider ("openai:gpt-5"). Azure cannot list deployments with an API key
# alone, so they are named here; leave it unset for just the one above.
MODEL_SPECS = [m.strip() for m in os.environ.get("POS_MODELS", "").split(",") if m.strip()] or (
    [MODEL_NAME] if MODEL_NAME else []
)

# Overrides. Everything below is looked up per model (see models.py); these
# only exist for a deployment the catalogue doesn't know, or a rate that has
# changed before the catalogue caught up. Unset means "use the catalogue".
CONTEXT_WINDOW_OVERRIDE = _int_env("AZURE_OPENAI_CONTEXT_WINDOW", 0) or None
LONG_CONTEXT_THRESHOLD_OVERRIDE = _int_env("AZURE_OPENAI_LONG_CONTEXT_THRESHOLD", 0) or None

PRICE_SHORT_OVERRIDE = {
    "input": _optional_float_env("AZURE_OPENAI_PRICE_INPUT_SHORT"),
    "cached": _optional_float_env("AZURE_OPENAI_PRICE_CACHED_SHORT"),
    "cache_write": _optional_float_env("AZURE_OPENAI_PRICE_CACHE_WRITE_SHORT"),
    "output": _optional_float_env("AZURE_OPENAI_PRICE_OUTPUT_SHORT"),
}
PRICE_LONG_OVERRIDE = {
    "input": _optional_float_env("AZURE_OPENAI_PRICE_INPUT_LONG"),
    "cached": _optional_float_env("AZURE_OPENAI_PRICE_CACHED_LONG"),
    "cache_write": _optional_float_env("AZURE_OPENAI_PRICE_CACHE_WRITE_LONG"),
    "output": _optional_float_env("AZURE_OPENAI_PRICE_OUTPUT_LONG"),
}

# Where the agent works when a request carries no usable folder. Normally
# the UI sends one -- picked through the native dialog -- so this is only
# the fallback for a first run or a bad path.
DEFAULT_ROOT_DIR = os.environ.get("POS_ROOT_DIR") or str(Path.home())


def azure_specs() -> list[str]:
    """The Azure models to offer -- the ones named in .env.

    Azure cannot list a resource's deployments from an API key, and a
    deployment's name is whatever its creator chose, so there is nothing to
    discover. OpenAI models are not included here; they are listed from the
    key itself (see models.openai_models).

    Returns:
        Specs whose provider is Azure, with the prefix left as written.
    """
    return [spec for spec in MODEL_SPECS if split_model(spec)[0] == "azure_openai"]


def model_error(spec: str) -> str | None:
    """Why this model can't be called, or None when it can.

    A model may name a provider whose keys are absent -- POS_MODELS can
    list both providers while .env only has one set of keys -- or there may
    be no model at all, which is what an empty POS_MODEL on Azure means.

    Args:
        spec: The model as configured.

    Returns:
        A sentence naming what to set, or None.
    """
    if not spec:
        return (
            "No model configured. Set POS_MODEL in .env -- an Azure deployment name cannot be "
            "discovered from an API key, so there is nothing to fall back to."
        )
    provider, _ = split_model(spec)
    if provider in AVAILABLE_PROVIDERS:
        return None
    entry = providers.get(provider)
    if entry is not None:
        if entry.is_configured():
            return None
        if entry.protocol == "openai":
            return f"{entry.name} needs an API key (Settings → Providers or OPENAI_API_KEY)."
        if entry.protocol == "azure_openai":
            return f"{entry.name} needs an endpoint and API key (Settings → Providers)."
        return f"{entry.name} needs a Base URL (Settings → Providers)."
    if not AVAILABLE_PROVIDERS:
        return CONFIG_ERROR
    key_var = KEY_VARIABLES.get(provider)
    if key_var:
        return f"{spec} needs {key_var} in .env."
    return f"Unknown provider '{provider}'."


def build_model(spec: str, **kwargs: Any) -> Any:
    """Builds a chat model for `spec`, routing LM Studio through its base URL.

    `init_chat_model("<provider>:<model>")` only understands providers it
    ships support for, and LM Studio isn't one of them -- it just speaks
    the OpenAI protocol on a different host. So it gets ChatLMStudio with an
    explicit `base_url`; the model name alone would otherwise fall through
    to OpenAI's own servers.

    Args:
        spec: A model spec, e.g. "openai:gpt-5" or "lmstudio:qwen3-30b".
        **kwargs: Passed through to the model's constructor. For `lmstudio`,
            `use_responses_api` and `output_version` are dropped first --
            LM Studio always goes through its Responses API (see
            lmstudio.py: it is the endpoint that reports cached tokens).
            `reasoning_effort` is kept: LM Studio honors it ("none" turns
            thinking off).

    Returns:
        A LangChain chat model, ready to `.invoke(...)`.
    """
    provider, name = split_model(spec)
    entry = providers.get(provider)
    if entry is not None and entry.protocol == "openai_compatible":
        base_url = entry.resolved_base_url()
        api_key = entry.resolved_api_key() or None
        if provider == "lmstudio":
            # Respect tests or runtime overrides of config.LMSTUDIO_BASE_URL / API_KEY.
            if LMSTUDIO_BASE_URL:
                base_url = LMSTUDIO_BASE_URL
            if LMSTUDIO_API_KEY and not api_key:
                api_key = LMSTUDIO_API_KEY
        if entry.local:
            # A small model left unbounded can think or repeat itself until the
            # window is full; a caller's own limit (titles) wins.
            kwargs.setdefault("max_tokens", 8192)
            # Small local models get several calls at once wrong (mixed-up
            # arguments, a call answered twice); one at a time is reliable.
            kwargs["model_kwargs"] = {"parallel_tool_calls": False, **kwargs.get("model_kwargs", {})}
        if entry.wire_api == "responses":
            kwargs.pop("use_responses_api", None)
            kwargs.pop("output_version", None)
            return lmstudio.chat_model(name, base_url=base_url, api_key=api_key, **kwargs)
        kwargs.pop("use_responses_api", None)
        kwargs.pop("output_version", None)
        return ChatOpenAI(
            model=name,
            base_url=base_url,
            api_key=api_key or "not-needed",
            use_responses_api=False,
            **kwargs,
        )
    if entry is not None and entry.protocol == "openai":
        api_key = entry.resolved_api_key()
        if api_key:
            kwargs.setdefault("api_key", api_key)
        base_url = entry.resolved_base_url()
        if base_url:
            kwargs.setdefault("base_url", base_url)
        return init_chat_model(f"openai:{name}", **kwargs)
    if entry is not None and entry.protocol == "azure_openai":
        endpoint = entry.resolved_base_url()
        api_key = entry.resolved_api_key()
        if endpoint:
            kwargs.setdefault("azure_endpoint", endpoint)
        if api_key:
            kwargs.setdefault("api_key", api_key)
        if entry.api_version:
            kwargs.setdefault("api_version", entry.api_version)
        return init_chat_model(f"azure_openai:{name}", **kwargs)
    return init_chat_model(f"{provider}:{name}", **kwargs)
