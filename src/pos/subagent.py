"""Sequential read-only explore subagent tool.

Gives the main agent a single `explore_codebase` tool that runs an isolated,
fresh-context read-only research loop over the open folder and returns a short
distilled answer. Keeping file-browsing chatter inside this subagent keeps the
parent conversation's 32K-64K context clean on local models.
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
import threading
import time
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool

from pos import meter
from pos.guards import is_secret_path

IGNORED_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__"})
MAX_LIST_ENTRIES = 80
MAX_SEARCH_MATCHES = 30
MAX_SNIPPET_LINES = 150
_MAX_SEARCH_FILE_BYTES = 1_048_576  # 1 MiB
_MAX_MATCH_LINE_CHARS = 200
# One search reads at most this many files, for at most this long: with no
# match, an unbounded walk of a big repo (build output, vendored code) ties
# up the run for minutes.
MAX_SEARCH_FILES = 5_000
SEARCH_SECONDS = 10.0
_BINARY_PROBE_BYTES = 4096

EXPLORE_SYSTEM_PROMPT = (
    "Answer the question using only the read-only tools. "
    "Be concise, cite file paths and line numbers, and stop as soon as you know the answer."
)


def _in_data_dir(root: Path, target: Path) -> bool:
    """Whether `target` lands inside pos's own data folder (DB_DIR), except
    for a chat-mode session's own scratch folder under DB_DIR/chats/<id>."""
    from pos import db
    from pos.guards import in_private_pos_dir

    if in_private_pos_dir(target):
        return True
    try:
        data = Path(db.DB_DIR).resolve()
    except (OSError, RuntimeError):
        return False
    if not (target == data or data in target.parents):
        return False
    chats_dir = (data / "chats").resolve()
    if root.parent == chats_dir and (target == root or root in target.parents):
        return False
    return True


def _resolve_inside(root: Path, path: str) -> Path:
    """Resolve `path` strictly within `root`, rejecting escapes and secret paths."""
    raw = (path or ".").strip()
    if not raw or raw == ".":
        target = root
    else:
        candidate = Path(raw)
        target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        rel = target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Refused: path {path!r} is outside the workspace root.") from exc
    if rel.parts and is_secret_path(rel.as_posix()):
        raise ValueError(f"Refused: path {path!r} is a protected secret path.")
    if _in_data_dir(root, target):
        raise ValueError(f"Refused: path {path!r} is in pos's own data folder.")
    return target


def _is_binary_file(path: Path) -> bool:
    """Return True if the file's leading bytes contain a NUL byte."""
    try:
        with path.open("rb") as fh:
            return b"\x00" in fh.read(_BINARY_PROBE_BYTES)
    except OSError:
        return True


def _extract_text(message: Any) -> str:
    """Extract plain text from a LangChain AIMessage (Chat Completions or Responses API)."""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                if block.strip():
                    parts.append(block.strip())
            elif isinstance(block, dict) and block.get("type") in ("text", "output_text"):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return "\n".join(parts).strip()
    return str(content).strip() if content else ""


def _truncate(text: str, max_chars: int) -> str:
    """Cleanly truncate `text` to at most `max_chars` characters."""
    text = text.strip()
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    suffix = "\n... [truncated]"
    if max_chars <= len(suffix):
        return text[:max_chars]
    return text[: max_chars - len(suffix)].rstrip() + suffix


def make_read_only_tools(root_dir: str | Path) -> list[BaseTool]:
    """Create the 3 read-only filesystem tools strictly scoped inside `root_dir`."""
    root = Path(root_dir).resolve()

    def list_files(path: str = ".") -> str:
        """List directory entries under `path` (capped at 80 entries)."""
        try:
            target = _resolve_inside(root, path)
        except (ValueError, OSError) as exc:
            return f"Error: {exc}"
        if not target.exists():
            return f"Error: directory not found: {path}"
        if not target.is_dir():
            return f"Error: not a directory: {path}"

        entries: list[str] = []
        truncated = False
        try:
            children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as exc:
            return f"Error: could not list {path}: {exc}"

        for child in children:
            name = child.name
            if name in IGNORED_DIRS:
                continue
            try:
                resolved = child.resolve()
                rel = resolved.relative_to(root)
            except (ValueError, OSError):
                continue
            if is_secret_path(rel.as_posix()) or _in_data_dir(root, resolved):
                continue
            if len(entries) >= MAX_LIST_ENTRIES:
                truncated = True
                break
            entries.append(f"{name}/" if child.is_dir() else name)

        if not entries:
            return "(empty directory)"
        out = "\n".join(entries)
        if truncated:
            out += f"\n... (truncated at {MAX_LIST_ENTRIES} entries)"
        return out

    def search_text(query: str, glob: str = "*") -> str:
        """Search literal text across files in the workspace (capped at 30 matches)."""
        if not query:
            return "Error: query must not be empty."
        pattern = (glob or "*").strip() or "*"
        match_full_path = "/" in pattern
        matches: list[str] = []
        truncated = False
        scanned = 0
        deadline = time.monotonic() + SEARCH_SECONDS
        cut_short = ""

        for dirpath, dirnames, filenames in os.walk(root):
            current_dir = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in IGNORED_DIRS
                and not is_secret_path(d)
                and not _in_data_dir(root, (current_dir / d).resolve())
            )
            for filename in sorted(filenames):
                if scanned >= MAX_SEARCH_FILES or time.monotonic() > deadline:
                    cut_short = f"\n... (search stopped after {scanned} files; narrow it with `glob` or a path)"
                    break
                file_path = current_dir / filename
                try:
                    resolved = file_path.resolve()
                    rel = resolved.relative_to(root)
                except (ValueError, OSError):
                    continue
                rel_posix = rel.as_posix()
                if is_secret_path(rel_posix) or _in_data_dir(root, resolved):
                    continue
                target_name = rel_posix if match_full_path else filename
                if not fnmatch.fnmatch(target_name, pattern):
                    continue
                try:
                    if resolved.stat().st_size > _MAX_SEARCH_FILE_BYTES:
                        continue
                except OSError:
                    continue
                if _is_binary_file(resolved):
                    continue
                scanned += 1
                try:
                    with resolved.open("r", encoding="utf-8", errors="replace") as fh:
                        for lineno, line in enumerate(fh, start=1):
                            if query in line:
                                snippet = line.rstrip("\r\n")
                                if len(snippet) > _MAX_MATCH_LINE_CHARS:
                                    snippet = snippet[:_MAX_MATCH_LINE_CHARS] + "..."
                                matches.append(f"{rel_posix}:{lineno}: {snippet}")
                                if len(matches) >= MAX_SEARCH_MATCHES:
                                    truncated = True
                                    break
                except OSError:
                    continue
                if truncated:
                    break
            if truncated or cut_short:
                break

        if not matches:
            return "No matches found." + cut_short
        out = "\n".join(matches)
        if truncated:
            out += f"\n... (truncated at {MAX_SEARCH_MATCHES} matches)"
        return out + cut_short

    def read_snippet(path: str, start_line: int = 1, end_line: int = 120) -> str:
        """Read a bounded range of lines from a text file (max 150 lines)."""
        try:
            target = _resolve_inside(root, path)
        except (ValueError, OSError) as exc:
            return f"Error: {exc}"
        if not target.exists():
            return f"Error: file not found: {path}"
        if target.is_dir():
            return f"Error: path is a directory, not a file: {path}"
        try:
            size = target.stat().st_size
        except OSError as exc:
            return f"Error: could not read {path}: {exc}"
        if size > _MAX_SEARCH_FILE_BYTES:
            return f"Error: file is too large to read ({size} bytes; limit is {_MAX_SEARCH_FILE_BYTES} bytes): {path}"
        if _is_binary_file(target):
            return f"Error: binary file cannot be read as text: {path}"

        start = max(1, int(start_line))
        end = max(start, int(end_line))
        if end - start + 1 > MAX_SNIPPET_LINES:
            end = start + MAX_SNIPPET_LINES - 1

        try:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            return f"Error: could not read {path}: {exc}"

        rel_posix = target.relative_to(root).as_posix()
        total = len(lines)
        if total == 0:
            return f"{rel_posix} (empty file)"
        if start > total:
            return f"{rel_posix} has only {total} lines (requested start_line={start})."

        actual_end = min(end, total)
        body = [f"{lineno}: {lines[lineno - 1]}" for lineno in range(start, actual_end + 1)]
        header = f"{rel_posix} (lines {start}-{actual_end} of {total}):"
        return "\n".join([header, *body])

    return [
        StructuredTool.from_function(list_files, name="list_files"),
        StructuredTool.from_function(search_text, name="search_text"),
        StructuredTool.from_function(read_snippet, name="read_snippet"),
    ]


_STOPPED = "Explore stopped: the user pressed Stop."


def _run_tool_call(tool_map: dict[str, BaseTool], call: dict[str, Any]) -> ToolMessage:
    """Execute one read-only tool call safely, returning a ToolMessage."""
    name = str(call.get("name") or "")
    call_id = str(call.get("id") or "")
    args = call.get("args") or {}
    tool = tool_map.get(name)
    if tool is None:
        return ToolMessage(
            content=f"Error: unknown tool {name!r}. Available tools: {', '.join(tool_map)}.",
            tool_call_id=call_id,
            name=name,
        )
    try:
        output = tool.invoke(args)
    except Exception as exc:
        output = f"Error running {name}: {exc}"
    return ToolMessage(content=str(output), tool_call_id=call_id, name=name)


# Tags the explorer's model calls so the turn's usage meter files them under
# "explore" rather than "chat": they still count toward the turn's totals
# (the run's callbacks reach them as usual), but the Usage page can show
# what exploring cost on its own.
_METERED = {"metadata": {meter.KIND_KEY: meter.EXPLORE}}


def make_explore_tool(
    model: Any,
    root_dir: str | Path,
    *,
    max_steps: int = 8,
    max_result_chars: int = 2400,
    stop: threading.Event | None = None,
) -> BaseTool:
    """Build the `explore_codebase` read-only subagent tool scoped to `root_dir`.

    `stop` is the run's Stop: checked before each model call and tool call,
    so pressing Stop doesn't wait out up to `max_steps` more model calls.
    """
    root = Path(root_dir).resolve()
    steps_limit = max(1, int(max_steps))
    ro_tools = make_read_only_tools(root)
    tool_map = {t.name: t for t in ro_tools}

    def _initial_messages(question: str, path: str) -> tuple[list[Any] | None, str | None]:
        try:
            target = _resolve_inside(root, path)
        except (ValueError, OSError) as exc:
            return None, f"Error: {exc}"
        rel = target.relative_to(root).as_posix()
        prompt = question if rel in ("", ".") else f"Focus on `{rel}`.\n\nQuestion: {question}"
        return [SystemMessage(content=EXPLORE_SYSTEM_PROMPT), HumanMessage(content=prompt)], None

    def _stopped() -> bool:
        return stop is not None and stop.is_set()

    def _finish_at_limit(last_response: Any) -> str:
        partial = _extract_text(last_response) if last_response is not None else ""
        note = f"[Stopped after reaching max_steps={steps_limit} without a final answer.]"
        combined = f"{partial}\n\n{note}" if partial else note
        return _truncate(combined, max_result_chars)

    def explore_codebase(question: str, path: str = ".") -> str:
        """Explore the codebase read-only to answer a question concisely with file/line citations.

        Args:
            question: What you want to find out about the codebase.
            path: Optional relative directory or file within the workspace to focus on (default ".").
        """
        messages, err = _initial_messages(question, path)
        if err is not None:
            return _truncate(err, max_result_chars)
        assert messages is not None

        try:
            bound = model.bind_tools(ro_tools)
            last_response: Any = None
            for _ in range(steps_limit):
                if _stopped():
                    return _STOPPED
                response = bound.invoke(messages, config=_METERED)
                last_response = response
                messages.append(response)
                tool_calls = getattr(response, "tool_calls", None) or []
                if not tool_calls:
                    answer = _extract_text(response) or "(no answer returned)"
                    return _truncate(answer, max_result_chars)
                for call in tool_calls:
                    if _stopped():
                        return _STOPPED
                    messages.append(_run_tool_call(tool_map, call))
            return _finish_at_limit(last_response)
        except Exception as exc:
            return _truncate(f"Explore failed: {exc}", max_result_chars)

    async def aexplore_codebase(question: str, path: str = ".") -> str:
        """Async version of `explore_codebase`."""
        messages, err = _initial_messages(question, path)
        if err is not None:
            return _truncate(err, max_result_chars)
        assert messages is not None

        try:
            bound = model.bind_tools(ro_tools)
            last_response: Any = None
            for _ in range(steps_limit):
                if _stopped():
                    return _STOPPED
                if hasattr(bound, "ainvoke"):
                    response = await bound.ainvoke(messages, config=_METERED)
                else:
                    response = await asyncio.to_thread(bound.invoke, messages, config=_METERED)
                last_response = response
                messages.append(response)
                tool_calls = getattr(response, "tool_calls", None) or []
                if not tool_calls:
                    answer = _extract_text(response) or "(no answer returned)"
                    return _truncate(answer, max_result_chars)
                for call in tool_calls:
                    if _stopped():
                        return _STOPPED
                    # Off the event loop: a search reads files, and a
                    # blocked loop can't even take a Stop request.
                    messages.append(await asyncio.to_thread(_run_tool_call, tool_map, call))
            return _finish_at_limit(last_response)
        except Exception as exc:
            return _truncate(f"Explore failed: {exc}", max_result_chars)

    return StructuredTool.from_function(
        func=explore_codebase,
        coroutine=aexplore_codebase,
        name="explore_codebase",
        description=(
            "Run an isolated read-only subagent to search and inspect the workspace and return a concise "
            "answer with file paths and line numbers. Use this for multi-file research to keep context clean."
        ),
    )
