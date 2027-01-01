"""REST routes for the bubble: the small window that floats over other apps.

  GET  /bubble        Whether it is open, whether the user closed it, and why it can't open if it can't.
  POST /bubble/start  Opens it (or opens it up again).
  POST /bubble/quick  Does a command that needs no model ("scroll down"), or says it isn't one.
  POST /bubble/stop   Closes it, as the user's × does: it stays closed until there is something new.
  POST /bubble/hide   Closes it for now (the page does, when the user is back on it): it opens again as usual.
  It also closes when pos stops.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from pos import db, http_headers, mcp, modes
from pos.desktop import quick
from pos.desktop.bubble import process

router = APIRouter(prefix="/bubble", tags=["bubble"])

_OFF = "Desktop control is off, so pos can only chat here. Switch it on in pos: Settings → Plugins → desktop."


class StartBody(BaseModel):
    model: str | None = None  # the page's current pick; None: the last chat's
    thread_id: str | None = None  # the page's open chat, so the bubble picks up the same session
    working: bool = False  # pos is answering there now: show it as it happens
    permission_mode: Literal["default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions",
                             "manual", "full"] = "auto"


def _last_model() -> str | None:
    conn = db.connect()
    try:
        row = conn.execute("SELECT model FROM turns WHERE model IS NOT NULL AND model != '' ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return row["model"] if row else None


def _own_url(request: Request) -> str:
    """Where this server listens: not the Host header, which a proxy may change."""
    host, port = request.scope.get("server") or ("127.0.0.1", 8000)
    return f"http://{f'[{host}]' if ':' in host else host}:{port}"


@router.get("")
def get_bubble() -> dict:
    return {"running": process.bubble.running, "closed": process.bubble.closed, "unavailable": process.unavailable()}


@router.post("/start")
def start_bubble(body: StartBody, request: Request) -> dict:
    # The bubble can start chats, so from now on a page load no longer gets
    # the token for free (see http_headers: nothing the agent runs may be first).
    http_headers.claim()
    on = mcp.load_settings()["desktop_control"]
    db.DB_DIR.mkdir(parents=True, exist_ok=True)
    try:
        process.bubble.start({
            "url": _own_url(request),
            "token": http_headers.api_token(),
            "store": str(db.DB_DIR / "bubble.json"),
            "model": body.model or _last_model(),
            "thread_id": body.thread_id,
            "working": body.working,
            # Keep the user's chosen mode; bypass never carries over from the page.
            "permission_mode": (
                "auto" if (norm_mode := modes.normalize(body.permission_mode)) == "bypassPermissions" else norm_mode
            ),
            "notice": "" if on else _OFF,
        })
    except process.BubbleError as e:
        raise HTTPException(status_code=409, detail=f"Can't open the bubble: {e}.") from e
    return {"running": True, "desktop_control": on}


class QuickBody(BaseModel):
    text: str


@router.post("/quick")
def quick_command(body: QuickBody) -> dict:
    found = quick.match(body.text)
    if found is None:
        raise HTTPException(status_code=422, detail="That isn't a quick command.")
    if not mcp.load_settings()["desktop_control"]:
        raise HTTPException(status_code=409, detail=_OFF)
    try:
        return {"said": mcp.registry.call_internal("desktop", "desktop_quick", found)}
    except Exception as e:  # noqa: BLE001 -- shown in the bubble
        raise HTTPException(status_code=409, detail=f"That didn't work ({type(e).__name__}). Is the desktop connector running?") from e


@router.post("/stop")
def stop_bubble() -> dict:
    return {"stopped": process.bubble.stop()}


@router.post("/hide")
def hide_bubble() -> dict:
    return {"stopped": process.bubble.stop(by_user=False)}


def shutdown() -> None:
    """Closes the bubble with pos."""
    process.bubble.stop()
