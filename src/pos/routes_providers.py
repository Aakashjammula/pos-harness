"""REST routes for Settings → Providers."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from pos import models as models_mod
from pos import providers

router = APIRouter(prefix="/providers", tags=["providers"])


class ProviderPayload(BaseModel):
    id: str | None = None
    name: str | None = None
    protocol: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    api_version: str | None = None
    models: list[str] | str | None = None
    wire_api: str | None = None
    enabled: bool | None = None
    local: bool | None = None


def _with_status(entry: providers.ProviderConfig, check: bool = True) -> dict[str, Any]:
    out = entry.to_public_dict()
    if not entry.enabled:
        out["status"] = "disabled" if entry.is_configured() else "unconfigured"
        out["discovered_models"] = []
        out["status_error"] = None
        return out
    if not check:
        out["status"] = "configured" if entry.is_configured() else "unconfigured"
        out["discovered_models"] = []
        out["status_error"] = None
        return out
    ids, err, status = models_mod.provider_models(entry)
    out["status"] = status
    out["discovered_models"] = ids
    out["status_error"] = err
    return out


@router.get("")
def list_providers(check: bool = True):
    """Every configured and built-in provider, with live reachability status."""
    return {"providers": [_with_status(p, check=check) for p in providers.load_all()]}


@router.get("/catalog")
def list_provider_catalog():
    """OpenCode-style one-click provider presets (Anthropic, Gemini, OpenRouter, DeepSeek, Groq, ...)."""
    return {"catalog": providers.catalog()}


@router.post("")
def create_or_update_provider(body: ProviderPayload):
    data = body.model_dump(exclude_unset=True)
    if not data.get("id"):
        raise HTTPException(status_code=400, detail="Provider id is required.")
    try:
        saved = providers.upsert(data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"provider": _with_status(saved, check=True)}


@router.patch("/{provider_id}")
def patch_provider(provider_id: str, body: ProviderPayload):
    data = body.model_dump(exclude_unset=True)
    data["id"] = provider_id
    try:
        saved = providers.upsert(data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"provider": _with_status(saved, check=True)}


@router.delete("/{provider_id}")
def delete_provider(provider_id: str):
    try:
        removed = providers.delete(provider_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not removed:
        raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found.")
    return {"deleted": provider_id}


@router.post("/{provider_id}/test")
def test_provider(provider_id: str):
    entry = providers.get(provider_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found.")
    ids, err, status = models_mod.provider_models(entry, timeout=3.0, refresh=True)
    return {
        "id": provider_id,
        "status": status,
        "models": ids,
        "error": err,
    }
