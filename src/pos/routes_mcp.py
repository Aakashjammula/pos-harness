"""Connector routes: check, add, remove and sign in to MCP servers.

  POST   /mcp/check                 probe a URL the way claude.ai does
  GET    /mcp/servers               every connector, with its status
  POST   /mcp/servers               add a custom connector
  DELETE /mcp/servers/{name}        remove one you added
  POST   /mcp/servers/{name}/login  start signing in; returns the page to open
  GET    /mcp/oauth/callback        where that page sends the browser back
"""

from __future__ import annotations

import asyncio
import functools
import html
import json
import logging
import threading
from importlib import resources

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from pos import mcp, mcp_auth

logger = logging.getLogger(__name__)
router = APIRouter()
_RESTART_LOCK = threading.Lock()
_BACKGROUND: set[asyncio.Task] = set()


def _track_task(task: asyncio.Task) -> asyncio.Task:
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


def _restart() -> None:
    with _RESTART_LOCK:
        try:
            mcp.registry.restart(mcp.load_configs())
        except Exception:  # noqa: BLE001 -- connectors never take the app down
            logger.exception("MCP connectors failed to restart")


def _restart_soon() -> None:
    _track_task(asyncio.get_running_loop().create_task(asyncio.to_thread(_restart)))


class CheckBody(BaseModel):
    url: str


@router.post("/mcp/check")
async def check(body: CheckBody):
    url = body.url.strip()
    if not mcp.allowed_server_url(url):
        raise HTTPException(status_code=400, detail="Use an https:// address.")
    return await mcp_auth.check(url)


PRESET_CATEGORIES = ["dev", "docs", "productivity", "design", "crm", "finance", "data", "search", "comms"]


@functools.cache
def _presets() -> tuple[dict, ...]:
    text = resources.files("pos").joinpath("connector_presets.json").read_text(encoding="utf-8")
    return tuple(json.loads(text))


@functools.cache
def _local_presets() -> tuple[dict, ...]:
    text = resources.files("pos").joinpath("local_connector_presets.json").read_text(encoding="utf-8")
    return tuple(json.loads(text))


@router.get("/mcp/presets")
def presets():
    """Ready-made connectors for Add connector; `added` when one with the same URL or name exists."""
    user = mcp.user_servers()
    urls = {s["url"].rstrip("/") for s in user.values() if s.get("url")}
    names = set(user.keys())
    return {
        "categories": PRESET_CATEGORIES,
        "redirect_uri": mcp_auth.redirect_uri(),  # for "create your own OAuth app"
        "presets": [{**p, "added": p["url"].rstrip("/") in urls} for p in _presets()],
        "local_presets": [{**p, "added": mcp.server_name(p["name"]) in names or p["id"] in names} for p in _local_presets()],
    }


@router.get("/mcp/servers")
def servers():
    statuses = mcp.registry.statuses()
    user = mcp.user_servers()
    builtins = {b.name for b in mcp.BUILTINS}
    names = sorted(set(statuses) | set(user) | builtins)
    return {
        "servers": [
            {
                "name": n,
                "builtin": n in builtins and n not in user,
                "status": statuses.get(n, "not started"),
                **(
                    {
                        "url": user[n]["url"],
                        "command": user[n]["command"],
                        "args": user[n]["args"],
                        "env_keys": user[n]["env_keys"],
                        "auth": user[n]["auth"],
                        "headers": user[n]["headers"],
                    }
                    if n in user
                    else {}
                ),
            }
            for n in names
        ]
    }


class AddBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list, max_length=32)
    env: dict[str, str] = Field(default_factory=dict, max_length=16)
    auth: str = "none"  # "oauth" | "none"
    headers: dict[str, str] = Field(default_factory=dict, max_length=4)
    # For servers without dynamic registration: the user's own OAuth app.
    client_id: str | None = Field(default=None, max_length=300)
    client_secret: str | None = Field(default=None, max_length=500)


@router.post("/mcp/servers")
async def add(body: AddBody):
    if body.command and body.command.strip():
        try:
            key = mcp.add_stdio_server(body.name, body.command, body.args, body.env or None)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        _restart_soon()
        return {"name": key}

    if not body.url or not body.url.strip():
        raise HTTPException(status_code=400, detail="Provide either a server URL or a local command.")
    oauth = body.auth == "oauth"
    body.client_id = (body.client_id or "").strip() or None
    body.client_secret = (body.client_secret or "").strip() or None
    if not oauth and (body.client_id or body.client_secret):
        raise HTTPException(status_code=400, detail="A client ID and secret are only used with OAuth sign-in.")
    if body.client_secret and not body.client_id:
        raise HTTPException(status_code=400, detail="A client secret needs its client ID.")
    try:
        key = mcp.add_server(body.name, body.url.strip(), body.headers or None, "oauth" if oauth else "none")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if oauth and body.client_id:
        mcp_auth.set_client(key, body.client_id.strip(), (body.client_secret or "").strip() or None, body.url.strip())
    _restart_soon()
    return {"name": key}


@router.delete("/mcp/servers/{name}")
async def remove(name: str):
    if not mcp.remove_server(name):
        raise HTTPException(status_code=404, detail="Only connectors you added can be removed; built-ins can be switched off.")
    _restart_soon()
    return {"ok": True}


@router.post("/mcp/servers/{name}/login")
async def login(name: str):
    server = mcp.user_servers().get(name)
    if not server or server["auth"] != "oauth":
        raise HTTPException(status_code=404, detail="No connector by that name signs in with OAuth.")
    try:
        url, task = await mcp_auth.start_login(name, server["url"])
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e

    async def finish() -> None:
        try:
            await task
        except Exception:  # noqa: BLE001 -- shown as the connector's status
            logger.exception("Sign-in to %s failed", name)
            return
        await asyncio.to_thread(_restart)

    _track_task(asyncio.get_running_loop().create_task(finish()))
    return {"url": url}


@router.get("/mcp/oauth/callback")
async def oauth_callback(code: str = "", state: str = "", error: str = ""):
    ok = bool(code) and mcp_auth.complete(code, state)
    message = "Signed in. You can close this tab and go back to pos." if ok else (
        f"Sign-in didn't finish ({html.escape(error) or 'unknown or expired request'}). Close this tab and try again from pos."
    )
    return HTMLResponse(
        f"<!doctype html><meta charset=utf-8><title>pos</title>"
        f"<body style='font-family:system-ui;padding:3rem;background:#111;color:#eee'><p>{message}</p>"
        f"<script>setTimeout(()=>window.close(),1500)</script></body>"
    )
