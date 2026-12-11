"""Scheduled tasks (schedules.py), for the Scheduled page.

  GET    /schedules                 Every schedule, newest first.
  POST   /schedules                 Make one.
  GET    /schedules/status          The timer: when it last checked, the latest finished run.
  PATCH  /schedules/{id}            Change one (switching it on never runs it at once).
  DELETE /schedules/{id}            Delete one and its history; its chats stay.
  POST   /schedules/{id}/run        Run it now.
  GET    /schedules/{id}/runs       Its run history, newest first.
"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from pos import schedules

router = APIRouter()


class ScheduleBody(BaseModel):
    name: str = Field(max_length=200)
    prompt: str = Field(max_length=20_000)
    folder: str
    model: str | None = None
    reasoning_effort: str = ""
    when_spec: str = Field(max_length=200)
    timezone: str | None = None  # IANA name from the browser; this computer's zone if left out
    permission: Literal["read_only", "auto", "full"] = "read_only"
    allow_browser: bool = False
    catch_up: bool | None = None  # left out: on for daily/weekly, off for "every N"
    enabled: bool = True
    email_result: bool = False  # needs POS_SMTP_* in .env (mail.py)
    token_limit: int | None = None  # tokens per run; left out: schedules.DEFAULT_TOKEN_LIMIT


class SchedulePatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    prompt: str | None = Field(default=None, max_length=20_000)
    folder: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    when_spec: str | None = Field(default=None, max_length=200)
    timezone: str | None = None
    permission: Literal["read_only", "auto", "full"] | None = None
    allow_browser: bool | None = None
    catch_up: bool | None = None
    enabled: bool | None = None
    email_result: bool | None = None
    token_limit: int | None = None


@router.get("/schedules")
def list_schedules():
    return {"schedules": schedules.list_all()}


@router.get("/schedules/status")
def schedules_status():
    return schedules.scheduler.status()


@router.post("/schedules")
def create_schedule(body: ScheduleBody):
    try:
        return schedules.create(body.model_dump())
    except schedules.ScheduleError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.patch("/schedules/{schedule_id}")
def update_schedule(schedule_id: int, body: SchedulePatch):
    try:
        updated = schedules.update(schedule_id, body.model_dump(exclude_unset=True))
    except schedules.ScheduleError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail="No such schedule.")
    return updated


@router.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: int):
    if not schedules.delete(schedule_id):
        raise HTTPException(status_code=404, detail="No such schedule.")
    return {"deleted": schedule_id}


@router.post("/schedules/{schedule_id}/run")
async def run_schedule_now(schedule_id: int):
    # async: starting the run needs the server's event loop.
    if await asyncio.to_thread(schedules.get, schedule_id) is None:
        raise HTTPException(status_code=404, detail="No such schedule.")
    run_id = schedules.scheduler.run_now(schedule_id)
    if run_id is None:
        raise HTTPException(status_code=409, detail="It is already running.")
    return {"run_id": run_id}


@router.get("/schedules/{schedule_id}/runs")
def schedule_runs(schedule_id: int):
    if schedules.get(schedule_id) is None:
        raise HTTPException(status_code=404, detail="No such schedule.")
    return {"runs": schedules.runs(schedule_id)}
