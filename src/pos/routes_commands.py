"""Slash-command backend routes: /doctor, /memory, and /compact."""

from __future__ import annotations

import copy
import logging
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, Field

from pos import agent, bg_procs, compaction, config, custom_commands, db, folders, hooks, mcp, meter, perm_rules, pricing, providers, sandbox, skills

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/commands", tags=["commands"])


class MemorySaveBody(BaseModel):
    scope: Literal["global", "project"]
    folder: str | None = None
    content: str


class CompactBody(BaseModel):
    thread_id: str
    focus: str | None = Field(default=None, max_length=500)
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
        "available": st.ok or st.available,
        "enabled": st.enabled,
        "sandboxed": st.ok,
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
    if global_file.is_symlink():
        raise HTTPException(status_code=403, detail="Memory file cannot be a symlink.")
    global_content = global_file.read_text(encoding="utf-8") if global_file.is_file() else ""

    project_allowed = bool(folder and folders.folder_exists(folder) and folders.is_opened(folder))
    project_path: str | None = None
    project_content = ""
    if project_allowed and folder:
        base = Path(folder).resolve()
        project_file = base / "AGENTS.md"
        if project_file.is_symlink():
            raise HTTPException(status_code=403, detail="Project AGENTS.md cannot be a symlink.")
        if not project_file.resolve().is_relative_to(base):
            raise HTTPException(status_code=403, detail="Project AGENTS.md must be inside the opened folder.")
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
        if target.is_symlink():
            raise HTTPException(status_code=403, detail="Memory file cannot be a symlink.")
    else:
        if not body.folder or not folders.folder_exists(body.folder) or not folders.is_opened(body.folder):
            raise HTTPException(status_code=403, detail="Folder is not opened in pos.")
        base = Path(body.folder).resolve()
        target = base / "AGENTS.md"
        if target.is_symlink():
            raise HTTPException(status_code=403, detail="Project AGENTS.md cannot be a symlink.")
        if not target.resolve().is_relative_to(base):
            raise HTTPException(status_code=403, detail="Project AGENTS.md must be inside the opened folder.")

    encoded = body.content.encode("utf-8")
    target.write_text(body.content, encoding="utf-8")
    return {
        "saved": True,
        "path": str(target),
        "bytes": len(encoded),
    }


@router.post("/compact")
async def compact_thread(body: CompactBody, request: Request) -> dict[str, Any]:
    """Compacts older messages of the branch on show into a summary note.

    Under the chat's lock, and refused while a reply runs: both write the
    chat's checkpoints. The result is a new checkpoint (child of the one it
    compacts), and the branch's last turn moves to it -- so the next message
    goes on from the compacted state, and the old one stays as history.

    The notes are written by the chat's model (`body.model`), with the
    user's focus in the request, as automatic compaction does; on any
    error, or after compaction.COMPACT_TIMEOUT, the deterministic ones stand
    in. The lock is held throughout -- a reply starting mid-summary would
    write a checkpoint this one then forks away from -- but the model call
    itself is awaited, not run in a thread, so the server stays free.
    """
    import asyncio

    from pos import app as app_mod
    from pos import branches

    checkpointer = getattr(request.app.state, "checkpointer", None)
    if checkpointer is None:
        raise HTTPException(status_code=404, detail="Checkpointer is not available.")
    async with app_mod._LOCKS.setdefault(body.thread_id, asyncio.Lock()):
        run = app_mod._RUNS.get(body.thread_id)
        if run is not None and not (run.finished or run.worker).done():
            raise HTTPException(status_code=409, detail="Stop the reply before compacting.")
        plan = await asyncio.to_thread(_prepare, checkpointer, body, branches)
        if "result" in plan:
            return plan["result"]
        spec = body.model or config.MODEL_NAME
        notes, usage, model_id = await _summarize(spec, plan["before"], plan["window"], body.focus)
        if usage is not None:
            # Spent whether or not the rest succeeds: recorded first.
            await asyncio.to_thread(db.record_chat_usage, body.thread_id, meter.COMPACTION, model_id, usage)
        return await asyncio.to_thread(_commit, checkpointer, plan, notes, body.focus)


async def _summarize(
    spec: str, before: list[Any], window: int, focus: str | None
) -> tuple[str, dict | None, str]:
    """The model's notes on `before`, steered by `focus`.

    Returns:
        The notes ("" when the model gave none, so the caller falls back),
        the call's usage shaped like a turn's usage_json (cost and a
        "compaction" breakdown, from meter.py) or None when no call was
        made, and the model id to store it under.
    """
    import asyncio

    model_id = config.split_model(spec)[1]
    if config.model_error(spec):
        return "", None, model_id
    usage_meter = meter.UsageMeter(spec)
    notes = ""
    try:
        model = config.build_model(
            spec,
            max_tokens=compaction.notes_tokens(window) * compaction.NOTES_OUTPUT_FACTOR,
            use_responses_api=True,
            output_version="responses/v1",
        )
        prompt = [HumanMessage(compaction.notes_prompt(before, window, (focus or "").strip() or None))]
        # The summarization tag: meter.py counts the call as compaction.
        reply = await asyncio.wait_for(
            model.ainvoke(prompt, config={"callbacks": [usage_meter], "metadata": compaction.note_metadata()}),
            timeout=compaction.COMPACT_TIMEOUT,
        )
        notes = compaction.notes_from(reply, window)
        model_id = (getattr(reply, "response_metadata", None) or {}).get("model_name") or model_id
    except Exception:  # noqa: BLE001 -- timeout or provider error: the deterministic notes stand in
        logger.warning("/compact: the model's notes failed; using the automatic ones", exc_info=True)
    # A call cut off by the timeout never reported back; this counts it
    # (estimated), since the provider read the chat either way.
    usage_meter.finish()
    usage = usage_meter.summary()
    return notes, (usage if usage["calls"] else None), model_id


def _window(spec: str) -> int:
    """The context window the note is sized for: the chat model's, as the
    automatic compaction sizes it, else the .env override, else 64K."""
    try:
        window = pricing.plan_for(spec).context_window
    except Exception:  # noqa: BLE001 -- a lookup failure must not block /compact
        window = None
    return window or config.CONTEXT_WINDOW_OVERRIDE or 64_000


def _prepare(checkpointer: Any, body: CompactBody, branches: Any) -> dict[str, Any]:
    """Reads the branch on show and decides what to compact.

    Returns:
        {"result": ...} when there is nothing to do (the route's answer),
        else what `_summarize` and `_commit` need.
    """
    conn = db.connect()
    try:
        head = branches.head(conn, body.thread_id)
    finally:
        conn.close()
    if head is not None and head["role"] == "assistant" and head["end_checkpoint"]:
        column, base_id = "end_checkpoint", head["end_checkpoint"]
    elif head is not None and head["role"] == "user" and head["base_checkpoint"]:
        column, base_id = "base_checkpoint", head["base_checkpoint"]
    else:
        column, base_id = None, None
    cfg: dict[str, Any] = {"thread_id": body.thread_id, "checkpoint_ns": ""}
    if base_id:
        cfg["checkpoint_id"] = base_id
    tup = checkpointer.get_tuple({"configurable": cfg})
    if tup is None:
        raise HTTPException(status_code=404, detail=f"No checkpoint found for thread '{body.thread_id}'.")

    channel_values = tup.checkpoint.get("channel_values") or {}
    messages = list(channel_values.get("messages") or [])
    if len(messages) < 4:
        return {"result": {"compacted": False, "reason": "Chat is already short."}}

    cutoff_index = max(1, len(messages) - 2)
    # A tool result must stay with the call that asked for it: a kept
    # tail opening on one is refused by the providers (HTTP 400).
    while cutoff_index > 0 and isinstance(messages[cutoff_index], ToolMessage):
        cutoff_index -= 1
    if cutoff_index < 1:
        return {"result": {"compacted": False, "reason": "Nothing old enough to compact."}}
    if not getattr(messages[cutoff_index], "id", None):
        messages[cutoff_index] = messages[cutoff_index].model_copy(update={"id": f"msg-{uuid.uuid4().hex[:12]}"})

    return {
        "thread_id": body.thread_id,
        "head": head,
        "column": column,
        "tup": tup,
        "messages": messages,
        "cutoff_index": cutoff_index,
        "before": messages[:cutoff_index],
        "window": _window(body.model or config.MODEL_NAME),
    }


def _commit(checkpointer: Any, plan: dict[str, Any], notes: str, focus: str | None) -> dict[str, Any]:
    """Writes the compacted checkpoint and moves the branch's last turn to it.

    `notes` empty: the deterministic ones. The focus also heads the notes,
    so the model told to continue sees what the user cared about.
    """
    from langgraph.checkpoint.base import create_checkpoint

    tup, messages, cutoff_index, before = plan["tup"], plan["messages"], plan["cutoff_index"], plan["before"]
    channel_values = tup.checkpoint.get("channel_values") or {}
    tokens_before = compaction.count_tokens(messages)
    cutoff_id = messages[cutoff_index].id

    summarized = bool(notes.strip())
    if not summarized:
        notes = compaction.fallback_notes(before)
    focus_text = (focus or "").strip()
    if focus_text:
        notes = f"Focus: {focus_text}\n\n{notes}"

    calls, changed_files = compaction.tool_log(before)
    users = compaction.user_messages(before)
    note = compaction.build_note(
        users=users,
        notes=notes,
        calls=calls,
        files=changed_files,
        history_path=None,
        window=plan["window"],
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
        # The in-run note requests' running total (compaction.usage_since).
        # This call isn't one of them: it is recorded in chat_usage instead,
        # and adding it here too would count it twice.
        "usage": prev_event.get("usage") or {},
    }

    effective_after = compaction.CompactionMiddleware.effective(messages, new_event)
    tokens_after = compaction.count_tokens(effective_after)
    saved_tokens = max(0, tokens_before - tokens_after)

    # A new checkpoint, not the old one rewritten: its parent is the
    # one compacted, and the channels written get new versions.
    values = dict(copy.deepcopy(channel_values))
    values["messages"] = messages
    values[compaction.EVENT_KEY] = new_event
    versions = dict(tup.checkpoint.get("channel_versions") or {})
    new_versions = {}
    for channel in ("messages", compaction.EVENT_KEY):
        new_versions[channel] = checkpointer.get_next_version(versions.get(channel), None)
    versions.update(new_versions)
    step = int((tup.metadata or {}).get("step", 0)) + 1
    base = {**tup.checkpoint, "channel_values": values, "channel_versions": versions}
    new_checkpoint = create_checkpoint(base, None, step)
    metadata = {**(tup.metadata or {}), "source": "update", "step": step, "parents": {}}
    saved = checkpointer.put(tup.config, new_checkpoint, metadata, new_versions)
    new_id = saved["configurable"]["checkpoint_id"]
    if plan["column"] is not None:
        conn = db.connect()
        try:
            conn.execute(f"UPDATE turns SET {plan['column']} = ? WHERE id = ?", (new_id, plan["head"]["id"]))
            conn.commit()
        finally:
            conn.close()

    return {
        "compacted": True,
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
        "saved_tokens": saved_tokens,
        "messages_compacted": cutoff_index,
        # Whether the model wrote the notes, or the automatic ones stood in.
        "summarized": summarized,
    }


class ExpandCommandBody(BaseModel):
    name: str
    arguments: str = ""
    folder: str | None = None


class PermissionRuleBody(BaseModel):
    rule: str
    scope: Literal["global", "project"] = "global"
    folder: str | None = None


def _validated_folder(folder: str | None) -> str | None:
    if not folder:
        return None
    if folders.folder_exists(folder) and folders.is_opened(folder):
        return folder
    return None


@router.get("/custom")
def list_custom_commands(folder: str | None = None) -> dict[str, Any]:
    """Lists built-in (/review) and custom file-based slash commands (.pos/commands/*.md, .claude/commands/*.md)."""
    safe_folder = _validated_folder(folder)
    return {"commands": custom_commands.list_commands(folder=safe_folder)}


@router.post("/custom/expand")
def expand_custom_command(body: ExpandCommandBody) -> dict[str, Any]:
    """Expands a custom slash command template with $ARGUMENTS / $1..$N substitution."""
    safe_folder = _validated_folder(body.folder)
    expanded = custom_commands.expand_command(body.name, body.arguments, folder=safe_folder)
    if expanded is None:
        raise HTTPException(status_code=404, detail=f"Command '/{body.name}' not found.")
    return {"name": body.name, "expanded": expanded}


@router.get("/permissions")
def get_permission_rules(folder: str | None = None) -> dict[str, Any]:
    """Lists global and (when opened) project persistent permission rules."""
    safe_folder = _validated_folder(folder)
    trusted = bool(safe_folder and folders.is_trusted(safe_folder))
    rules = perm_rules.list_rules(folder=safe_folder, trusted=trusted)
    return {
        "global": [r.to_str() for r in rules if r.scope == "global"],
        "project": [r.to_str() for r in rules if r.scope == "project"],
        "project_allow_active": trusted,
    }


@router.post("/permissions")
def add_permission_rule(body: PermissionRuleBody) -> dict[str, Any]:
    """Adds a persistent Allow(...) or Deny(...) rule."""
    safe_folder = _validated_folder(body.folder) if body.scope == "project" else None
    if body.scope == "project" and not safe_folder:
        raise HTTPException(status_code=403, detail="Open a folder first to save project permission rules.")
    try:
        saved = perm_rules.add_rule(body.rule, scope=body.scope, folder=safe_folder)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"saved": True, "rule": saved.to_str()}


@router.delete("/permissions")
def remove_permission_rule(body: PermissionRuleBody) -> dict[str, Any]:
    """Removes a persistent permission rule."""
    safe_folder = _validated_folder(body.folder) if body.scope == "project" else None
    if body.scope == "project" and not safe_folder:
        raise HTTPException(status_code=403, detail="Open a folder first to remove project permission rules.")
    removed = perm_rules.remove_rule(body.rule, scope=body.scope, folder=safe_folder)
    return {"removed": removed}


@router.get("/hooks")
def get_hooks(folder: str | None = None) -> dict[str, Any]:
    """Lists configured lifecycle hooks (global + trusted project)."""
    safe_folder = _validated_folder(folder)
    trusted = bool(safe_folder and folders.is_trusted(safe_folder))
    return hooks.list_hooks(folder=safe_folder, trusted=trusted)


@router.get("/background")
def get_background_tasks(thread_id: str | None = None) -> dict[str, Any]:
    """Lists background shell tasks for a thread (or all threads)."""
    return {"tasks": bg_procs.manager.list_tasks(thread_id=thread_id)}
