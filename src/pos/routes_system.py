"""REST routes for system hardware and live CPU / GPU utilization."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from pos import system

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/hardware")
async def get_hardware(refresh: bool = False):
    """Detected CPU, RAM, GPUs, and compute backends (cached unless refresh=1)."""
    return await asyncio.to_thread(system.hardware, refresh)


@router.get("/usage")
async def get_usage():
    """Live CPU %, RAM usage, and per-GPU utilization / memory / processes."""
    return await asyncio.to_thread(system.usage)
