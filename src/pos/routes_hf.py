"""Hugging Face login routes: status, sign in (device code) or paste a token,
log out / stop using an outside token. No response ever contains a token."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from pos import hf_auth

router = APIRouter(prefix="/hf", tags=["huggingface"])


class LoginPayload(BaseModel):
    token: str = Field(max_length=1024)


class FlowPayload(BaseModel):
    id: str = Field(max_length=64)


CHECK_LIMIT = 20.0  # seconds: never leave Settings stuck on "Checking…"


async def _status(check: bool = True) -> dict:
    if not check:
        return await asyncio.to_thread(hf_auth.status, check=False)
    try:
        return await asyncio.wait_for(asyncio.to_thread(hf_auth.status, check=True), CHECK_LIMIT)
    except TimeoutError:
        out = await asyncio.to_thread(hf_auth.status, check=False)
        if out["logged_in"]:
            out["error"] = "Hugging Face didn't answer in time. Check your connection."
        return out


@router.get("/status")
async def hf_status(check: bool = True):
    """Who pos downloads gated models as, where the token came from, and
    whether it can read gated repos."""
    return await _status(check)


@router.post("/login")
async def hf_login(payload: LoginPayload):
    """Checks a pasted token with Hugging Face and keeps it for gated downloads."""
    try:
        await asyncio.to_thread(hf_auth.save_token, payload.token)
    except hf_auth.HfAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _status()


@router.post("/logout")
async def hf_logout():
    """Deletes pos's own login, or stops using a token from HF_TOKEN / the
    Hugging Face CLI (their files are left alone)."""
    stopped = await asyncio.to_thread(hf_auth.logout)
    return {"stopped": stopped, **await _status(check=False)}


@router.post("/use-external")
async def hf_use_external():
    """Undoes "Stop using in pos" for HF_TOKEN / the Hugging Face CLI."""
    await asyncio.to_thread(hf_auth.set_external_ignored, False)
    return await _status()


@router.post("/device/start")
async def hf_device_start():
    """Starts "Sign in with Hugging Face": returns the code to show the user."""
    try:
        flow = await asyncio.to_thread(hf_auth.start_device_flow)
    except hf_auth.HfAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return flow.public()


@router.get("/device/poll")
async def hf_device_poll(id: str):
    """The sign-in's state: pending, done, denied, expired, cancelled or error."""
    flow = hf_auth.get_device_flow(id)
    if flow is None:
        raise HTTPException(status_code=404, detail="No such sign-in. Start again.")
    out = flow.public()
    if flow.state == "done":
        out["status"] = await _status(check=False)
    return out


@router.post("/device/cancel")
async def hf_device_cancel(payload: FlowPayload):
    return {"cancelled": hf_auth.cancel_device_flow(payload.id)}
