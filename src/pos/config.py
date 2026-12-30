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
def _parse_entry(entry: str) -> tuple[str, str | None]:
    """One model as written in .env: "spec" or "spec=catalogue model".

    An Azure deployment is named by whoever created it, so `prod-chat`
    tells the catalogue nothing. `prod-chat=gpt-5` says which model it
    runs, for its price and context window; the name before `=` is still
    what is called and shown.

    Returns:
        The spec, and the model to look it up as (None when not given).
    """
    spec, separator, model = entry.partition("=")
    spec, model = spec.strip(), model.strip()
    return spec, (model or None) if separator else None


_MODEL_ENTRY = _parse_entry(os.environ.get("POS_MODEL") or os.environ.get("AZURE_OPENAI_DEPLOYMENT") or "")
MODEL_NAME = _MODEL_ENTRY[0]

# A model for chat titles, e.g. a small cheap one. Empty (the default) means
# titles come from the first message with no model call -- a title request on
# the chat's own local model would take over its cache.
TITLE_MODEL = os.environ.get("POS_TITLE_MODEL", "").strip()

# The agent's shell sandbox (sandbox.py), as in Claude Code: OFF unless
# turned on. POS_SANDBOX takes
#   on       -- commands run in the sandbox: they write only to the working
#               folders and the chat's /tmp, and reach only allowed hosts;
#   off      -- no sandbox (the default); your permission mode decides.
# Older levels still work and map to the closest Claude Code behaviour:
#   strict   -- on, no extra hosts;
#   local    -- on, plus this machine's ports (POS_SANDBOX_PORTS);
#   packages -- on, plus the package registries and this machine's ports;
#   network  -- on, any host allowed.
# Unset, `sandbox.enabled` in Claude Code's settings files decides
# (settings_files.py). A command that can reach the internet can also send
# your files somewhere.
SANDBOX_VALUES = ("on", "off")
LEGACY_SANDBOX_LEVELS = ("strict", "local", "packages", "network")
# Every value POS_SANDBOX, --sandbox-level and a chat's level accept.
SANDBOX_LEVELS = (*SANDBOX_VALUES, *LEGACY_SANDBOX_LEVELS)


def sandbox_level(env: Any = os.environ) -> str:
    """POS_SANDBOX, lower-cased: `on`, `off` or an older level.

    Unset, it is `off` -- as in Claude Code -- except that the older
    POS_SHELL_NETWORK=1 still means `network`, and POS_REQUIRE_SANDBOX=1
    means `on` (a sandbox that is required can't be off). A value that
    isn't one of SANDBOX_LEVELS means `on`, with a warning: whoever set it
    wanted some sandbox.
    """
    import logging

    log = logging.getLogger(__name__)
    raw = (env.get("POS_SANDBOX") or "").strip().lower()
    legacy = (env.get("POS_SHELL_NETWORK") or "").strip().lower() in ("1", "true", "yes")
    required = (env.get("POS_REQUIRE_SANDBOX") or "").strip().lower() in ("1", "true", "yes")
    if not raw:
        return "network" if legacy else "on" if required else "off"
    if raw not in SANDBOX_LEVELS:
        log.warning("POS_SANDBOX=%s is not one of %s; using on.", raw, ", ".join(SANDBOX_LEVELS))
        raw = "on"
    if legacy and raw != "network":
        log.warning("POS_SHELL_NETWORK=1 is ignored: POS_SANDBOX=%s decides the shell's network.", raw)
    return raw


def sandbox_level_from_env(env: Any = os.environ) -> bool:
    """Whether the environment chose the sandbox (else the settings files do)."""
    return any((env.get(name) or "").strip() for name in ("POS_SANDBOX", "POS_SHELL_NETWORK", "POS_REQUIRE_SANDBOX"))


def _csv_env(name: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in os.environ.get(name, "").split(",") if p.strip())


SANDBOX_LEVEL = sandbox_level()
# True when POS_SANDBOX (or an older switch) is set: it then wins over the
# settings files' `sandbox.enabled`, as a command-line flag would.
SANDBOX_FROM_ENV = sandbox_level_from_env()
# Whether the agent's shell commands have the full network.
SHELL_NETWORK = SANDBOX_LEVEL == "network"
# More hosts sandboxed commands may reach (`*.example.com`, `host:port` ok),
# added to `sandbox.network.allowedDomains` from the settings files.
SANDBOX_DOMAINS = _csv_env("POS_SANDBOX_DOMAINS")
# More folders shell commands may write to (e.g. ~/.cache/uv), added to
# `sandbox.filesystem.allowWrite`.
SANDBOX_WRITE = _csv_env("POS_SANDBOX_WRITE")
# This machine's ports sandboxed commands may reach (as host.pos.internal).
# None (unset) means LM Studio's for the `local`, `packages` and `network`
# levels and none for `on`/`strict`; see sandbox.host_ports.
SANDBOX_PORTS = os.environ.get("POS_SANDBOX_PORTS")

# Refuse shell commands when the sandbox is on but can't run (bubblewrap
# missing or blocked, or not Linux), instead of running them unsandboxed --
# Claude Code's `sandbox.failIfUnavailable`. Also turns the sandbox on when
# POS_SANDBOX is unset.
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
_MODEL_ENTRIES = [_parse_entry(m) for m in os.environ.get("POS_MODELS", "").split(",") if m.strip()]
MODEL_SPECS = [spec for spec, _ in _MODEL_ENTRIES if spec] or ([MODEL_NAME] if MODEL_NAME else [])

# Deployment -> the catalogue model it runs, from the `name=model` entries
# above, keyed by (provider, name).
MODEL_ALIASES: dict[tuple[str, str], str] = {
    split_model(spec): model for spec, model in [_MODEL_ENTRY, *_MODEL_ENTRIES] if spec and model
}


def catalogue_name(provider: str, name: str) -> str:
    """The name to look `name` up by in the model catalogue: the model a
    `deployment=model` entry in POS_MODEL/POS_MODELS gives, else itself."""
    return MODEL_ALIASES.get((provider, name), name)

# Overrides. Everything below is looked up per model (see models.py); these
# only exist for a deployment the catalogue doesn't know, or a rate that has
# changed before the catalogue caught up. Unset means "use the catalogue".
# POS_CONTEXT_WINDOW: for a model server that doesn't say (one that is
# neither LM Studio nor llama-server). The Azure name is the older spelling.
CONTEXT_WINDOW_OVERRIDE = (
    _int_env("POS_CONTEXT_WINDOW", 0) or _int_env("AZURE_OPENAI_CONTEXT_WINDOW", 0) or None
)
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
        if entry.protocol in ("openai", "anthropic", "google_genai"):
            env_hint = {
                "openai": " or OPENAI_API_KEY",
                "anthropic": " or ANTHROPIC_API_KEY",
                "google_genai": " or GEMINI_API_KEY",
            }[entry.protocol]
            return f"{entry.name} needs an API key (Settings → Providers{env_hint})."
        if entry.protocol in providers.PLAN_PROTOCOLS:
            return providers.plan_module(entry.protocol).setup_error()
        if entry.protocol == "azure_openai":
            return f"{entry.name} needs an endpoint and API key (Settings → Providers)."
        return f"{entry.name} needs a Base URL (Settings → Providers)."
    if not AVAILABLE_PROVIDERS:
        return CONFIG_ERROR
    key_var = KEY_VARIABLES.get(provider)
    if key_var:
        return f"{spec} needs {key_var} in .env."
    return f"Unknown provider '{provider}'."


# Thinking-token budgets for the models that take a budget rather than an
# effort word (Claude before 4.6, Gemini 2.5). Claude's minimum is 1024.
_CLAUDE_BUDGETS = {"minimal": 1024, "low": 2048, "medium": 8192, "high": 16384, "xhigh": 32000, "max": 32000}
_GEMINI_BUDGETS = {"minimal": 512, "low": 1024, "medium": 8192, "high": 24576}
_CLAUDE_MAX_TOKENS = 64000
_CLAUDE_VERSION = re.compile(r"claude-(opus|sonnet|haiku)-(\d+)(?:-(\d))?(?:-\d{8})?$")


def _claude_thinking(name: str, level: str | None, max_tokens: int | None) -> dict[str, Any]:
    """ChatAnthropic settings for a picker level ("off", "low".."max").

    Three generations want three shapes (Anthropic's thinking docs):
    4.6 and later think adaptively, steered by `output_config.effort`
    (langchain's `reasoning_effort`); older models take a fixed
    `budget_tokens`, below `max_tokens`; and Opus/Sonnet 5.5 and Fable can't
    turn thinking off at all -- `{"type": "disabled"}` is a 400 there, so
    "off" (or a title's "none") becomes their lowest effort instead.
    Display is "omitted" by default from 4.7 on, which streams empty
    thinking blocks; "summarized" gives the picker something to show.
    """
    level = (level or "").lower()
    if not level:
        return {}
    match = _CLAUDE_VERSION.search(name)
    always_on = "fable" in name or "mythos" in name
    adaptive = always_on
    summarized = always_on
    if match:
        family, version = match.group(1), (int(match.group(2)), int(match.group(3) or 0))
        always_on = always_on or (family != "haiku" and version >= (5, 5))
        adaptive = adaptive or version >= (4, 6)
        summarized = summarized or version >= (4, 7)
    if level in ("off", "none") and not always_on:
        return {"thinking": {"type": "disabled"}}
    if adaptive:
        thinking: dict[str, Any] = {"type": "adaptive"}
        if summarized:
            thinking["display"] = "summarized"
        settings: dict[str, Any] = (
            {"reasoning_effort": "low"} if level in ("off", "none") else {"reasoning_effort": level, "thinking": thinking}
        )
        if max_tokens is None:
            # langchain-anthropic sizes max_tokens from its own model list
            # and falls back to 4096 for a model newer than it (Opus 5.5) --
            # which the thinking alone can use up. Every 4.6+ model takes 64K.
            settings["max_tokens"] = _CLAUDE_MAX_TOKENS
        return settings
    budget = _CLAUDE_BUDGETS.get(level, _CLAUDE_BUDGETS["medium"])
    if max_tokens is None:
        # The budget is spent out of max_tokens; leave room after it for
        # the answer and tool calls.
        return {"thinking": {"type": "enabled", "budget_tokens": budget}, "max_tokens": budget + 16384}
    budget = min(budget, max_tokens - 1)
    if budget < 1024:
        return {}  # too small a reply to think in (a title)
    return {"thinking": {"type": "enabled", "budget_tokens": budget}}


def _gemini_thinking(name: str, level: str | None) -> dict[str, Any]:
    """ChatGoogleGenerativeAI settings for a picker level.

    Gemini 3 and later take a `thinking_level` word; 2.5 takes a
    `thinking_budget` in tokens, 0 being off (except 2.5 Pro, which always
    thinks: 128 is its least). `include_thoughts` sends the thought
    summaries back, so the picker's level has something to show.
    """
    level = (level or "").lower()
    if not level:
        return {}
    by_budget = re.search(r"gemini-(1|2)\.", name) is not None
    if level in ("off", "none"):
        if by_budget:
            return {"thinking_budget": 128 if "pro" in name else 0}
        # Gemini 3 can't stop thinking; "low" is the least every model takes.
        return {"thinking_level": "low"}
    if by_budget:
        return {"thinking_budget": _GEMINI_BUDGETS.get(level, _GEMINI_BUDGETS["medium"]), "include_thoughts": True}
    # The installed SDK knows minimal..high only (models._GEMINI_LEVELS).
    return {"thinking_level": level if level in _GEMINI_BUDGETS else "high", "include_thoughts": True}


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
            thinking off). For Claude and Gemini it is translated into
            their own settings (_claude_thinking, _gemini_thinking).

    Returns:
        A LangChain chat model, ready to `.invoke(...)`.
    """
    provider, name = split_model(spec)
    entry = providers.get(provider)
    if entry is not None and entry.protocol == "openai_compatible":
        base_url = entry.resolved_base_url()
        api_key = entry.resolved_api_key() or None
        if provider == "lmstudio":
            # Only fall back to static config.LMSTUDIO_* when providers.json hasn't customized lmstudio.
            saved = providers.saved_entry("lmstudio")
            if LMSTUDIO_BASE_URL and (not saved or not saved.get("base_url")):
                base_url = LMSTUDIO_BASE_URL
            if LMSTUDIO_API_KEY and not api_key and (not saved or "api_key" not in saved):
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
        from pos.local_reasoning import ReasoningChatOpenAI

        # Thinking models keep their reasoning across a tool loop (local_reasoning.py).
        return ReasoningChatOpenAI(
            model=name,
            base_url=base_url,
            api_key=api_key or "not-needed",
            use_responses_api=False,
            **kwargs,
        )
    if entry is not None and entry.protocol in providers.PLAN_PROTOCOLS:
        return providers.plan_module(entry.protocol).chat_model(name, **kwargs)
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
    if entry is not None and entry.protocol == "anthropic":
        kwargs.pop("use_responses_api", None)
        kwargs.pop("output_version", None)
        kwargs.update(_claude_thinking(name, kwargs.pop("reasoning_effort", None), kwargs.get("max_tokens")))
        api_key = entry.resolved_api_key()
        if api_key:
            kwargs.setdefault("api_key", api_key)
        base_url = entry.resolved_base_url()
        if base_url:
            kwargs.setdefault("base_url", base_url)
        return init_chat_model(f"anthropic:{name}", **kwargs)
    if entry is not None and entry.protocol == "google_genai":
        kwargs.pop("use_responses_api", None)
        kwargs.pop("output_version", None)
        kwargs.update(_gemini_thinking(name, kwargs.pop("reasoning_effort", None)))
        api_key = entry.resolved_api_key()
        if api_key:
            kwargs.setdefault("google_api_key", api_key)
        return init_chat_model(f"google_genai:{name}", **kwargs)
    return init_chat_model(f"{provider}:{name}", **kwargs)
