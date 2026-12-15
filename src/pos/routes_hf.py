"""Hugging Face login routes: status, log in (paste a token), log out."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from pos import hf_auth

router = APIRouter(prefix="/hf", tags=["huggingface"])


class LoginPayload(BaseModel):
    token: str


@router.get("/status")
async def hf_status(check: bool = True):
    """Whether pos has a Hugging Face token, where it came from, and whose it is."""
    return await asyncio.to_thread(hf_auth.status, check=check)


@router.post("/login")
async def hf_login(payload: LoginPayload):
    """Checks the token with Hugging Face and keeps it for gated downloads."""
    try:
        who = await asyncio.to_thread(hf_auth.save_token, payload.token)
    except hf_auth.HfAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"logged_in": True, "source": "pos", "name": who["name"], "error": None}


@router.post("/logout")
async def hf_logout():
    """Forgets pos's copy of the token. A token from HF_TOKEN or `hf auth login`
    is left alone and still used."""
    removed = await asyncio.to_thread(hf_auth.forget_token)
    out = await asyncio.to_thread(hf_auth.status, check=False)
    return {"removed": removed, **out}
