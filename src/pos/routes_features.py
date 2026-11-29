"""Features: the plans made in plan mode, their design docs, and finishing them."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from pos import features, folders, mcp, snapshots

logger = logging.getLogger(__name__)
router = APIRouter()

_TABS = (("plan", "Plan"), ("hld", "HLD"), ("lld", "LLD"), ("changes", "Changes"))


def _out(f: features.Feature) -> dict:
    return {**dataclasses.asdict(f), "private": features.design_root(f.folder) != Path(f.folder).resolve()}


def _feature(feature_id: str) -> features.Feature:
    f = features.get(feature_id)
    if f is None:
        raise HTTPException(status_code=404, detail="No such feature.")
    return f


@router.get("/features")
def list_features(folder: str):
    try:
        folder = folders.require_opened(folder)
    except folders.FolderError as e:
        raise HTTPException(status_code=400, detail=e.message) from e
    return {"features": [_out(f) for f in features.list_for(folder)]}


@router.get("/features/{feature_id}/docs")
def docs(feature_id: str):
    """The feature's docs as tabs, in a fixed order; a doc not written yet is empty."""
    f = _feature(feature_id)
    paths = features.doc_paths(f)
    tabs = []
    for key, name in _TABS:
        path = paths.get(key)
        if path is None:
            continue
        text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        tabs.append({"name": name, "key": key, "path": "/" + path.relative_to(features.design_root(f.folder)).as_posix(), "markdown": text})
    return {"feature": _out(f), "tabs": tabs}


@router.post("/features/{feature_id}/done")
async def done(feature_id: str):
    f = _feature(feature_id)
    end: str | None = None
    try:
        end = await asyncio.to_thread(snapshots.take, f.folder, f.thread_id)
    except snapshots.SnapshotError as e:
        logger.warning("No end snapshot for feature %s: %s", feature_id, e)
    return _out(features.update(feature_id, status="done", end_snapshot=end))


@router.post("/features/{feature_id}/abandon")
def abandon(feature_id: str):
    _feature(feature_id)
    return _out(features.update(feature_id, status="abandoned"))


class PrivacyBody(BaseModel):
    folder: str
    private: bool


@router.get("/features/settings")
def feature_settings(folder: str):
    """Whether this folder's design docs are kept private, and new vs existing project."""
    try:
        folder = folders.require_opened(folder)
    except folders.FolderError as e:
        raise HTTPException(status_code=400, detail=e.message) from e
    private = set(mcp.load_settings().get("private_design_folders") or [])
    return {"private": folder in private, "kind": "new" if features.is_new_project(folder) else "existing"}


@router.put("/features/settings")
def set_feature_settings(body: PrivacyBody):
    try:
        folder = folders.require_opened(body.folder)
    except folders.FolderError as e:
        raise HTTPException(status_code=400, detail=e.message) from e
    current = [f for f in mcp.load_settings().get("private_design_folders") or [] if f != folder]
    mcp.save_settings({"private_design_folders": current + ([folder] if body.private else [])})
    return feature_settings(folder)
