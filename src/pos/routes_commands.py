"""Slash-command backend routes: /doctor, /memory, and /compact."""

from __future__ import annotations

import copy
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from pos import agent, compaction, config, db, folders, mcp, providers, sandbox, skills

router = APIRouter(prefix="/commands", tags=["commands"])


class MemorySaveBody(BaseModel):
    scope: Literal["global", "project"]
    folder: str | None = None
    content: str


class CompactBody(BaseModel):
    thread_id: str
    focus: str | None = None
    model: str | None = None


@router.get("/doctor")
def doctor(folder: str | None = None, model: str | None = None) -> dict[str, Any]:
    """Returns diagnostic information about the current pos environment."""
    active_model = model or getattr(config, "DEFAULT_MODEL", None) or config.MODEL_NAME or ""

    provider_summary = [
        {
            "id": p.id,
            "name": p.name,
            "configured": p.is_configured(),
            "local": p.local,
            "enabled": p.enabled,
        }
        for p in providers.load_all()
        if p.enabled
    ]

    st = sandbox.status()
    sandbox_info: dict[str, Any] = {
        "available": st.ok,
        "reason": st.reason or None,
        "level": st.level,
        "network": st.network,
    }

    folder_info: dict[str, Any] | None = None
    if folder:
        exists = folders.folder_exists(folder)
        folder_info = {
            "path": folder,
            "exists": exists,
            "trusted": folders.is_trusted(folder) if exists else False,
            "risks": folders.inspect_folder_risks(folder) if exists else [],
        }

    mcp_configs = mcp.load_configs()
    mcp_info = {
        "total": len(mcp_configs),
        "enabled": sum(1 for c in mcp_configs if c.enabled),
    }

    s_dirs = agent.skill_dirs()
    discovered_skills = skills.skill_folders(s_dirs)
    skills_info = {
        "count": len(discovered_skills),
        "dirs": [str(d) for d in s_dirs],
    }

    db_path = Path(db.DB_PATH)
    try:
        size_bytes = db_path.stat().st_size if db_path.is_file() else 0
    except OSError:
        size_bytes = 0
    db_info = {
        "path": str(db_path),
        "size_bytes": size_bytes,
    }

    return {
        "model": active_model,
        "providers": provider_summary,
        "sandbox": sandbox_info,
        "folder": folder_info,
        "mcp": mcp_info,
        "skills": skills_info,
        "database": db_info,
    }


@router.get("/memory")
def get_memory(folder: str | None = None) -> dict[str, Any]:
    """Reads global and (if opened) project AGENTS.md memory files."""
    global_file = agent.MEMORY_DIR / "AGENTS.md"
    global_content = global_file.read_text(encoding="utf-8") if global_file.is_file() else ""

    project_allowed = bool(folder and folders.folder_exists(folder) and folders.is_opened(folder))
    project_path: str | None = None
    project_content = ""
    if project_allowed and folder:
        project_file = Path(folder).resolve() / "AGENTS.md"
        project_path = str(project_file)
        if project_file.is_file():
            project_content = project_file.read_text(encoding="utf-8")

    return {
        "global_path": str(global_file),
        "global_content": global_content,
        "project_path": project_path,
        "project_content": project_content,
        "project_allowed": project_allowed,
    }


@router.post("/memory")
def save_memory(body: MemorySaveBody) -> dict[str, Any]:
    """Writes global or project AGENTS.md memory file."""
    if body.scope == "global":
        target = agent.MEMORY_DIR / "AGENTS.md"
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        if not body.folder or not folders.folder_exists(body.folder) or not folders.is_opened(body.folder):
            raise HTTPException(status_code=403, detail="Folder is not opened in pos.")
        target = Path(body.folder).resolve() / "AGENTS.md"

    encoded = body.content.encode("utf-8")
    target.write_text(body.content, encoding="utf-8")
    return {
        "saved": True,
        "path": str(target),
        "bytes": len(encoded),
    }


@router.post("/compact")
def compact_thread(body: CompactBody, request: Request) -> dict[str, Any]:
    """Compacts older messages in a thread's checkpoint into a summary note."""
    checkpointer = getattr(request.app.state, "checkpointer", None)
    if checkpointer is None:
        raise HTTPException(status_code=404, detail="Checkpointer is not available.")

    tup = checkpointer.get_tuple({"configurable": {"thread_id": body.thread_id}})
    if tup is None:
        raise HTTPException(status_code=404, detail=f"No checkpoint found for thread '{body.thread_id}'.")

    channel_values = tup.checkpoint.get("channel_values") or {}
    messages = list(channel_values.get("messages") or [])
    if len(messages) < 4:
        return {"compacted": False, "reason": "Chat is already short."}

    tokens_before = compaction.count_tokens(messages)
    cutoff_index = max(1, len(messages) - 2)
    if not getattr(messages[cutoff_index], "id", None):
        messages[cutoff_index] = messages[cutoff_index].model_copy(
            update={"id": f"msg-{uuid.uuid4().hex[:12]}"}
        )
    cutoff_id = messages[cutoff_index].id

    before = messages[:cutoff_index]
    notes = compaction.fallback_notes(before)
    focus_text = (body.focus or "").strip()
    if focus_text:
        notes = f"Focus: {focus_text}\n\n{notes}"

    calls, changed_files = compaction.tool_log(before)
    users = compaction.user_messages(before)
    window = config.CONTEXT_WINDOW_OVERRIDE or 64_000
    note = compaction.build_note(
        users=users,
        notes=notes,
        calls=calls,
        files=changed_files,
        history_path=None,
        window=window,
    )

    prev_event = channel_values.get(compaction.EVENT_KEY) or {}
    new_event = {
        "cutoff_id": cutoff_id,
        "note": note,
        "note_id": f"compaction-{uuid.uuid4().hex[:12]}",
        "notes": notes,
        "count": (prev_event.get("count") or 0) + 1,
        "ai_total": sum(isinstance(m, AIMessage) for m in messages),
        "quick": 0,
        "history": prev_event.get("history"),
        "usage": prev_event.get("usage") or {},
    }

    effective_after = compaction.CompactionMiddleware.effective(messages, new_event)
    tokens_after = compaction.count_tokens(effective_after)
    saved_tokens = max(0, tokens_before - tokens_after)

    new_checkpoint = copy.deepcopy(tup.checkpoint)
    new_values = new_checkpoint.setdefault("channel_values", {})
    new_values["messages"] = messages
    new_values[compaction.EVENT_KEY] = new_event
    checkpointer.put(tup.config, new_checkpoint, tup.metadata or {}, {})

    return {
        "compacted": True,
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
        "saved_tokens": saved_tokens,
        "messages_compacted": cutoff_index,
    }
