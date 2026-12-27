"""Multi-provider registry backed by `~/.config/pos/providers.json`.

A provider is data (id, name, protocol, base_url, api_key, wire_api, enabled),
not hardcoded `if/elif` branches. Built-in presets cover LM Studio, llama.cpp,
Ollama, OpenAI, and Azure OpenAI; users can add any custom OpenAI-compatible
server (vLLM, OpenRouter, Groq, MLX, etc.) via the Settings UI or by editing
`~/.config/pos/providers.json`.

Existing `.env` configurations continue to work as fallbacks when a provider
hasn't been saved in `providers.json`.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

PROTOCOLS = ("openai_compatible", "openai", "azure_openai", "anthropic", "google_genai", "claude_plan", "codex_plan")
# Run on a subscription through the vendor's own program, which has its own
# login: no key or URL here (claude_plan.py, codex_plan.py).
PLAN_PROTOCOLS = ("claude_plan", "codex_plan")
WIRE_APIS = ("responses", "chat_completions")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_LOCK = threading.RLock()


def _clear_pricing_cache() -> None:
    try:
        from pos import pricing

        pricing._catalogue_plan.cache_clear()
    except Exception:
        pass


@dataclasses.dataclass
class ProviderConfig:
    """One model provider entry."""

    id: str
    name: str
    protocol: str = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    api_version: str = ""
    models: list[str] = dataclasses.field(default_factory=list)
    wire_api: str = "responses"
    enabled: bool = True
    local: bool = False
    builtin: bool = False

    def resolved_api_key(self) -> str:
        """Expands `$ENV_VAR` references in `api_key`."""
        return resolve_value(self.api_key)

    def resolved_base_url(self) -> str:
        """Expands `$ENV_VAR` references in `base_url`."""
        return _ipv4_loopback(resolve_value(self.base_url))

    def is_configured(self) -> bool:
        """Whether this provider has the minimum fields required to call it."""
        if self.protocol in ("openai", "anthropic", "google_genai"):
            return bool(self.resolved_api_key())
        if self.protocol in PLAN_PROTOCOLS:
            return plan_module(self.protocol).setup_error() is None
        if self.protocol == "azure_openai":
            return bool(self.resolved_base_url() and self.resolved_api_key())
        return bool(self.resolved_base_url())

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "api_version": self.api_version,
            "models": list(self.models),
            "wire_api": self.wire_api,
            "enabled": self.enabled,
            "local": self.local,
        }

    def to_public_dict(self) -> dict[str, Any]:
        """Safe for GET /providers: masks raw secrets."""
        raw_key = self.api_key
        resolved = self.resolved_api_key()
        if raw_key.startswith("$"):
            hint = raw_key
        elif resolved:
            hint = f"...{resolved[-4:]}" if len(resolved) > 8 else "••••"
        else:
            hint = ""
        return {
            "id": self.id,
            "name": self.name,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "has_api_key": bool(resolved),
            "api_key_hint": hint,
            "api_version": self.api_version,
            "models": list(self.models),
            "wire_api": self.wire_api,
            "enabled": self.enabled,
            "local": self.local,
            "builtin": self.builtin,
            "configured": self.is_configured(),
        }


def plan_module(protocol: str) -> Any:
    """The module behind a PLAN_PROTOCOLS entry. Imported on use."""
    if protocol == "claude_plan":
        from pos import claude_plan as module
    else:
        from pos import codex_plan as module
    return module


_ALLOWED_ENV_PREFIXES = (
    "OPENAI_",
    "AZURE_OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "GOOGLE_",
    "OPENROUTER_",
    "DEEPSEEK_",
    "GROQ_",
    "XAI_",
    "MISTRAL_",
    "TOGETHER_",
    "FIREWORKS_",
    "CEREBRAS_",
    "PERPLEXITY_",
    "HF_",
    "HUGGINGFACE_",
    "GITHUB_",
    "NVIDIA_",
    "SAMBANOVA_",
    "COHERE_",
    "MOONSHOT_",
    "ZHIPU_",
    "DASHSCOPE_",
    "DEEPINFRA_",
    "VENICE_",
    "SILICONFLOW_",
    "LMSTUDIO_",
    "LLAMACPP_",
    "OLLAMA_",
    "VLLM_",
    "POS_PROVIDER_",
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def resolve_value(raw: str) -> str:
    """Expands a leading `$ENV_VAR` reference (allowlisted prefixes only), otherwise returns `raw` stripped."""
    val = (raw or "").strip()
    if val.startswith("$") and len(val) > 1 and val[1:].replace("_", "").isalnum():
        var = val[1:]
        if not var.startswith(_ALLOWED_ENV_PREFIXES):
            return ""
        return os.environ.get(var, "").strip()
    return val


def _validate_url_literal(url: str) -> None:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError as e:
        raise ValueError("Invalid base_url.") from e
    if parts.username is not None or parts.password is not None:
        raise ValueError("base_url must not contain credentials.")
    scheme = parts.scheme.lower()
    if not host:
        raise ValueError("base_url must include a host.")
    if host.startswith("169.254."):
        raise ValueError("Link-local addresses are not allowed in base_url.")
    is_loopback = host in _LOOPBACK_HOSTS
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_link_local or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped and ip.ipv4_mapped.is_link_local):
            raise ValueError("Link-local addresses are not allowed in base_url.")
        if ip.is_loopback:
            is_loopback = True
    if scheme == "https":
        return
    if scheme == "http" and is_loopback:
        return
    if scheme == "http":
        raise ValueError("Use https:// for remote providers, or http://localhost / http://127.0.0.1 for local servers.")
    raise ValueError("base_url must use https:// (or http:// for localhost).")


def validate_base_url(base_url: str, *, protocol: str, allow_empty: bool = False) -> None:
    val = (base_url or "").strip()
    if not val:
        if protocol in ("openai", "anthropic", "google_genai", *PLAN_PROTOCOLS) or allow_empty:
            return
        raise ValueError("base_url is required.")
    if val.startswith("$"):
        var = val[1:]
        if not (var and var.replace("_", "").isalnum() and var.startswith(_ALLOWED_ENV_PREFIXES)):
            raise ValueError("Environment variable reference in base_url is not allowed.")
        resolved = os.environ.get(var, "").strip()
        if resolved:
            _validate_url_literal(resolved)
        return
    _validate_url_literal(val)


def _ipv4_loopback(url: str) -> str:
    if sys.platform != "win32" or not url:
        return url
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    if (parts.hostname or "").lower() != "localhost":
        return url
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit(parts._replace(netloc=f"127.0.0.1{port}"))


def providers_path() -> Path:
    """Where provider settings are persisted."""
    override = os.environ.get("POS_PROVIDERS_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "pos" / "providers.json"


def _norm_url(url: str) -> str:
    return url.rstrip("/").replace("://localhost:", "://127.0.0.1:")


def _builtin_defaults() -> list[ProviderConfig]:
    """Built-in provider presets, seeded with any `.env` values present."""
    env_lm_url = os.environ.get("LMSTUDIO_BASE_URL", "").strip()
    env_lm_key = os.environ.get("LMSTUDIO_API_KEY", "").strip()
    env_llama_url = os.environ.get("LLAMACPP_BASE_URL", "").strip()
    env_ollama_url = os.environ.get("OLLAMA_BASE_URL", "").strip()
    env_openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    env_azure_endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "").strip()
    env_azure_key = os.environ.get("AZURE_OPENAI_API_KEY", "").strip()
    env_azure_ver = os.environ.get("OPENAI_API_VERSION", "").strip() or "2025-04-01-preview"

    # If the user previously put llama.cpp's :8080 into LMSTUDIO_BASE_URL, don't
    # duplicate :8080 on both lmstudio and llamacpp.
    lm_url = env_lm_url or "http://127.0.0.1:1234/v1"
    llama_url = env_llama_url or "http://127.0.0.1:8080/v1"
    if env_lm_url and _norm_url(env_lm_url) == _norm_url(llama_url):
        lm_url = "http://127.0.0.1:1234/v1"

    azure_models: list[str] = []
    raw_specs = [m.strip() for m in os.environ.get("POS_MODELS", "").split(",") if m.strip()]
    pos_model = os.environ.get("POS_MODEL") or os.environ.get("AZURE_OPENAI_DEPLOYMENT") or ""
    if not raw_specs and pos_model and env_azure_endpoint and env_azure_key:
        raw_specs = [pos_model]
    for spec in raw_specs:
        if spec.startswith("azure_openai:"):
            azure_models.append(spec.split(":", 1)[1])
        elif ":" not in spec and env_azure_endpoint and env_azure_key:
            azure_models.append(spec)

    return [
        ProviderConfig(
            id="llamacpp",
            name="llama.cpp",
            protocol="openai_compatible",
            base_url=llama_url,
            api_key="",
            wire_api="responses",
            enabled=True,
            local=True,
            builtin=True,
        ),
        ProviderConfig(
            id="lmstudio",
            name="LM Studio",
            protocol="openai_compatible",
            base_url=lm_url,
            api_key=env_lm_key,
            wire_api="responses",
            enabled=True,
            local=True,
            builtin=True,
        ),
        ProviderConfig(
            id="ollama",
            name="Ollama",
            protocol="openai_compatible",
            base_url=env_ollama_url or "http://127.0.0.1:11434/v1",
            api_key="",
            wire_api="chat_completions",
            enabled=bool(env_ollama_url),
            local=True,
            builtin=True,
        ),
        ProviderConfig(
            id="openai",
            name="OpenAI",
            protocol="openai",
            base_url="",
            api_key="$OPENAI_API_KEY" if env_openai_key else "",
            wire_api="responses",
            enabled=bool(env_openai_key),
            local=False,
            builtin=True,
        ),
        ProviderConfig(
            id="azure_openai",
            name="Azure OpenAI",
            protocol="azure_openai",
            base_url="$AZURE_OPENAI_ENDPOINT" if env_azure_endpoint else "",
            api_key="$AZURE_OPENAI_API_KEY" if env_azure_key else "",
            api_version=env_azure_ver,
            models=azure_models,
            wire_api="responses",
            enabled=bool(env_azure_endpoint and env_azure_key),
            local=False,
            builtin=True,
        ),
        # Off until switched on in Settings: they start another program.
        ProviderConfig(
            id="claude_plan",
            name="Claude plan (runs Claude Code)",
            protocol="claude_plan",
            wire_api="chat_completions",
            enabled=False,
            builtin=True,
        ),
        ProviderConfig(
            id="chatgpt_plan",
            name="ChatGPT plan (runs Codex)",
            protocol="codex_plan",
            wire_api="chat_completions",
            enabled=False,
            builtin=True,
        ),
    ]


def _read_saved() -> list[dict[str, Any]]:
    path = providers_path()
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict) and isinstance(data.get("providers"), list):
        return [item for item in data["providers"] if isinstance(item, dict)]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _write_saved(items: list[ProviderConfig]) -> None:
    with _LOCK:
        path = providers_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"providers": [p.to_storage_dict() for p in items]}
        text = json.dumps(payload, indent=2) + "\n"
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".providers.", suffix=".tmp")
        try:
            if os.name != "nt" and hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def load_all() -> list[ProviderConfig]:
    """Returns built-in defaults merged with any entries saved in `providers.json`."""
    defaults = _builtin_defaults()
    by_id: dict[str, ProviderConfig] = {p.id: p for p in defaults}
    order = [p.id for p in defaults]

    for raw in _read_saved():
        pid = str(raw.get("id") or "").strip().lower()
        if not pid:
            continue
        if pid in by_id:
            base = by_id[pid]
            by_id[pid] = ProviderConfig(
                id=pid,
                name=str(raw.get("name") or base.name),
                protocol=str(raw.get("protocol") or base.protocol),
                base_url=str(raw.get("base_url") if "base_url" in raw else base.base_url),
                api_key=str(raw.get("api_key") if "api_key" in raw else base.api_key),
                api_version=str(raw.get("api_version") if "api_version" in raw else base.api_version),
                models=list(raw.get("models")) if isinstance(raw.get("models"), list) else list(base.models),
                wire_api=str(raw.get("wire_api") or base.wire_api),
                enabled=bool(raw.get("enabled")) if "enabled" in raw else base.enabled,
                local=bool(raw.get("local")) if "local" in raw else base.local,
                builtin=True,
            )
        else:
            by_id[pid] = ProviderConfig(
                id=pid,
                name=str(raw.get("name") or pid),
                protocol=str(raw.get("protocol") or "openai_compatible"),
                base_url=str(raw.get("base_url") or ""),
                api_key=str(raw.get("api_key") or ""),
                api_version=str(raw.get("api_version") or ""),
                models=[str(m).strip() for m in raw.get("models") or [] if str(m).strip()],
                wire_api=str(raw.get("wire_api") or "chat_completions"),
                enabled=bool(raw.get("enabled", True)),
                local=bool(raw.get("local", False)),
                builtin=False,
            )
            order.append(pid)

    return [by_id[pid] for pid in order]


def get(provider_id: str) -> ProviderConfig | None:
    """Looks up one provider by id."""
    for p in load_all():
        if p.id == provider_id:
            return p
    return None


def saved_entry(provider_id: str) -> dict[str, Any] | None:
    """Returns the raw saved dict from `providers.json` for `provider_id`, or None if unsaved."""
    for raw in _read_saved():
        if str(raw.get("id") or "").strip().lower() == provider_id:
            return raw
    return None


def known_ids() -> set[str]:
    """Every registered provider id (built-in + custom)."""
    return {p.id for p in load_all()}


def upsert(data: dict[str, Any]) -> ProviderConfig:
    """Creates or updates a provider in `providers.json`."""
    pid = str(data.get("id") or "").strip().lower()
    if not _ID_RE.match(pid):
        raise ValueError("Provider id must be lowercase letters, digits, '-' or '_' (max 32 chars).")

    with _LOCK:
        all_items = load_all()
        existing = next((p for p in all_items if p.id == pid), None)

        default_protocol = existing.protocol if existing else "openai_compatible"
        protocol = str(data.get("protocol") or default_protocol).strip()
        if protocol not in PROTOCOLS:
            raise ValueError(f"Protocol must be one of: {', '.join(PROTOCOLS)}.")

        default_wire_api = (
            existing.wire_api
            if existing
            else ("responses" if protocol != "openai_compatible" else "chat_completions")
        )
        wire_api = str(data.get("wire_api") or default_wire_api).strip()
        if wire_api not in WIRE_APIS:
            raise ValueError(f"wire_api must be one of: {', '.join(WIRE_APIS)}.")

        base_url = str(data.get("base_url") if "base_url" in data else (existing.base_url if existing else "")).strip()
        allow_empty = existing is not None and "base_url" not in data and existing.base_url == ""
        validate_base_url(base_url, protocol=protocol, allow_empty=allow_empty)

        # Preserve existing api_key when caller omits it or passes None (e.g. UI edit without retyping key),
        # unless base_url's host changed so secrets are never silently sent to a new host.
        if "api_key" in data and data["api_key"] is not None:
            api_key = str(data["api_key"]).strip()
        elif existing:
            old_resolved = existing.resolved_base_url()
            old_host = (urlsplit(old_resolved).hostname or "").lower() if old_resolved else ""
            new_resolved = _ipv4_loopback(resolve_value(base_url))
            new_host = (urlsplit(new_resolved).hostname or "").lower() if new_resolved else ""
            api_key = "" if (existing.api_key and old_host != new_host) else existing.api_key
        else:
            api_key = ""

        raw_models = data.get("models")
        if isinstance(raw_models, list):
            model_list = [str(m).strip() for m in raw_models if str(m).strip()]
        elif isinstance(raw_models, str):
            model_list = [m.strip() for m in raw_models.split(",") if m.strip()]
        else:
            model_list = list(existing.models) if existing else []

        updated = ProviderConfig(
            id=pid,
            name=str(data.get("name") or (existing.name if existing else pid)).strip(),
            protocol=protocol,
            base_url=base_url,
            api_key=api_key,
            api_version=str(
                data.get("api_version") if "api_version" in data else (existing.api_version if existing else "")
            ).strip(),
            models=model_list,
            wire_api=wire_api,
            enabled=bool(data.get("enabled")) if "enabled" in data else (existing.enabled if existing else True),
            local=bool(data.get("local")) if "local" in data else (existing.local if existing else False),
            builtin=existing.builtin if existing else False,
        )

        if existing:
            all_items = [updated if p.id == pid else p for p in all_items]
        else:
            all_items.append(updated)
        _write_saved(all_items)
        _clear_pricing_cache()
        return updated


def delete(provider_id: str) -> bool:
    """Deletes a custom provider. Built-in providers cannot be deleted (disable them instead)."""
    with _LOCK:
        all_items = load_all()
        target = next((p for p in all_items if p.id == provider_id), None)
        if target is None:
            return False
        if target.builtin:
            raise ValueError("Built-in providers cannot be removed; switch them off instead.")
        _write_saved([p for p in all_items if p.id != provider_id])
        _clear_pricing_cache()
        return True


# OpenCode-inspired one-click provider catalog (native + OpenAI-compatible + local servers).
PROVIDER_CATALOG: tuple[dict[str, Any], ...] = (
    # Native frontier APIs
    {
        "id": "anthropic",
        "name": "Anthropic",
        "category": "frontier",
        "description": "Claude Opus, Sonnet & Haiku via native Messages API",
        "protocol": "anthropic",
        "base_url": "",
        "env_var": "ANTHROPIC_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["claude-sonnet-4-5", "claude-opus-4-5", "claude-haiku-4-5"],
    },
    {
        "id": "google_genai",
        "name": "Google Gemini",
        "category": "frontier",
        "description": "Gemini 2.5 Pro & Flash via Google AI Studio API",
        "protocol": "google_genai",
        "base_url": "",
        "env_var": "GEMINI_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["gemini-2.5-pro", "gemini-2.5-flash"],
    },
    # Cloud gateways & fast inference (OpenAI-compatible)
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "category": "cloud",
        "description": "Unified gateway to 200+ models with one API key",
        "protocol": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "env_var": "OPENROUTER_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "category": "cloud",
        "description": "DeepSeek Chat & Reasoner (R1) API",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "env_var": "DEEPSEEK_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["deepseek-chat", "deepseek-reasoner"],
    },
    {
        "id": "groq",
        "name": "Groq",
        "category": "cloud",
        "description": "Ultra-fast LPU inference for open-weight models",
        "protocol": "openai_compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "env_var": "GROQ_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "xai",
        "name": "xAI (Grok)",
        "category": "cloud",
        "description": "Grok models from xAI",
        "protocol": "openai_compatible",
        "base_url": "https://api.x.ai/v1",
        "env_var": "XAI_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["grok-3", "grok-3-mini"],
    },
    {
        "id": "mistral",
        "name": "Mistral AI",
        "category": "cloud",
        "description": "Mistral Large, Codestral & Devstral",
        "protocol": "openai_compatible",
        "base_url": "https://api.mistral.ai/v1",
        "env_var": "MISTRAL_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "together",
        "name": "Together AI",
        "category": "cloud",
        "description": "Hosted open-source models (Qwen, Llama, DeepSeek)",
        "protocol": "openai_compatible",
        "base_url": "https://api.together.xyz/v1",
        "env_var": "TOGETHER_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "fireworks",
        "name": "Fireworks AI",
        "category": "cloud",
        "description": "High-throughput serverless open-weight models",
        "protocol": "openai_compatible",
        "base_url": "https://api.fireworks.ai/inference/v1",
        "env_var": "FIREWORKS_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "cerebras",
        "name": "Cerebras",
        "category": "cloud",
        "description": "Wafer-scale high-speed inference",
        "protocol": "openai_compatible",
        "base_url": "https://api.cerebras.ai/v1",
        "env_var": "CEREBRAS_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "perplexity",
        "name": "Perplexity",
        "category": "cloud",
        "description": "Web-grounded Sonar & Sonar Reasoning models",
        "protocol": "openai_compatible",
        "base_url": "https://api.perplexity.ai",
        "env_var": "PERPLEXITY_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["sonar-pro", "sonar-reasoning-pro", "sonar"],
    },
    {
        "id": "github_models",
        "name": "GitHub Models",
        "category": "cloud",
        "description": "Free-tier & PAT access via GitHub Models inference",
        "protocol": "openai_compatible",
        "base_url": "https://models.inference.ai.azure.com",
        "env_var": "GITHUB_TOKEN",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["gpt-4o", "o3-mini"],
    },
    {
        "id": "huggingface",
        "name": "Hugging Face",
        "category": "cloud",
        "description": "Hugging Face Inference Providers router",
        "protocol": "openai_compatible",
        "base_url": "https://router.huggingface.co/v1",
        "env_var": "HF_TOKEN",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "nvidia",
        "name": "NVIDIA NIM",
        "category": "cloud",
        "description": "NVIDIA Build / NIM hosted endpoints",
        "protocol": "openai_compatible",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "env_var": "NVIDIA_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "sambanova",
        "name": "SambaNova",
        "category": "cloud",
        "description": "Fast RDU inference for Llama, Qwen & DeepSeek",
        "protocol": "openai_compatible",
        "base_url": "https://api.sambanova.ai/v1",
        "env_var": "SAMBANOVA_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "cohere",
        "name": "Cohere",
        "category": "cloud",
        "description": "Command A / Command R+ via OpenAI-compatible API",
        "protocol": "openai_compatible",
        "base_url": "https://api.cohere.ai/compatibility/v1",
        "env_var": "COHERE_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["command-a-03-2025", "command-r-plus"],
    },
    {
        "id": "moonshot",
        "name": "Moonshot (Kimi)",
        "category": "cloud",
        "description": "Kimi K2 & long-context Moonshot models",
        "protocol": "openai_compatible",
        "base_url": "https://api.moonshot.ai/v1",
        "env_var": "MOONSHOT_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "zhipu",
        "name": "Z.AI / Zhipu (GLM)",
        "category": "cloud",
        "description": "GLM-4.5 & Zhipu coding models",
        "protocol": "openai_compatible",
        "base_url": "https://api.z.ai/api/paas/v4",
        "env_var": "ZHIPU_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["glm-4.5", "glm-4.5-air"],
    },
    {
        "id": "dashscope",
        "name": "Alibaba DashScope (Qwen)",
        "category": "cloud",
        "description": "Hosted Qwen3 / Qwen-Coder models",
        "protocol": "openai_compatible",
        "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "env_var": "DASHSCOPE_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": ["qwen-max", "qwen-plus", "qwen3-coder-plus"],
    },
    {
        "id": "deepinfra",
        "name": "DeepInfra",
        "category": "cloud",
        "description": "Low-cost serverless open-weight inference",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepinfra.com/v1/openai",
        "env_var": "DEEPINFRA_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "venice",
        "name": "Venice AI",
        "category": "cloud",
        "description": "Privacy-focused hosted open models",
        "protocol": "openai_compatible",
        "base_url": "https://api.venice.ai/api/v1",
        "env_var": "VENICE_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    {
        "id": "siliconflow",
        "name": "SiliconFlow",
        "category": "cloud",
        "description": "Fast hosted Qwen, DeepSeek & open models",
        "protocol": "openai_compatible",
        "base_url": "https://api.siliconflow.cn/v1",
        "env_var": "SILICONFLOW_API_KEY",
        "wire_api": "chat_completions",
        "local": False,
        "models": [],
    },
    # Additional local servers
    {
        "id": "vllm",
        "name": "vLLM",
        "category": "local",
        "description": "Local vLLM OpenAI-compatible server (:8000)",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:8000/v1",
        "env_var": "VLLM_API_KEY",
        "wire_api": "chat_completions",
        "local": True,
        "models": [],
    },
    {
        "id": "mlx",
        "name": "MLX Server",
        "category": "local",
        "description": "Apple Silicon mlx_lm.server (:8080)",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:8080/v1",
        "env_var": "",
        "wire_api": "chat_completions",
        "local": True,
        "models": [],
    },
    {
        "id": "jan",
        "name": "Jan",
        "category": "local",
        "description": "Jan local desktop API server (:1337)",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:1337/v1",
        "env_var": "",
        "wire_api": "chat_completions",
        "local": True,
        "models": [],
    },
    {
        "id": "koboldcpp",
        "name": "KoboldCpp",
        "category": "local",
        "description": "KoboldCpp local OpenAI-compatible server (:5001)",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:5001/v1",
        "env_var": "",
        "wire_api": "chat_completions",
        "local": True,
        "models": [],
    },
)


def catalog() -> list[dict[str, Any]]:
    """Returns catalog presets annotated with whether each is already added."""
    existing = known_ids()
    return [{**item, "added": item["id"] in existing} for item in PROVIDER_CATALOG]
