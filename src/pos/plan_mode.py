"""Plan mode: research and plan; nothing that changes things runs.

`PlanModeMiddleware` refuses every tool call that could change the user's
system, except writing this chat's feature docs (see `features`). It is a
hard gate, not a prompt: the model is told about plan mode, but a model
that ignores that still gets refused.

`DesignDocsMiddleware` serves the design docs of a folder whose docs are
private (settings `private_design_folders`): the model keeps using the
paths `/docs/design/...` and `/docs/features/<slug>/...`, and this
middleware reads and writes them in pos's data folder instead.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

from pos import features

REFUSAL_PREFIX = "Plan mode: "
# Tools that only read, or only talk to the user, whatever the mode.
READ_TOOLS = {"ls", "read_file", "glob", "grep", "skill", "submit_plan", "explore_codebase"}
WRITE_TOOLS = {"write_file", "edit_file"}
_PATH_ARGS = ("file_path", "path")


def _path_arg(args: dict) -> str | None:
    return next((args[k] for k in _PATH_ARGS if isinstance(args.get(k), str)), None)


def _message(request: Any, content: str, error: bool = False) -> ToolMessage:
    call = request.tool_call
    return ToolMessage(content=content, tool_call_id=call.get("id", ""), name=call.get("name"),
                       status="error" if error else "success")


def _virtual(f: features.Feature, real: Path) -> str:
    """A doc's tool path: `/` + its path under the design root."""
    return "/" + real.relative_to(features.design_root(f.folder)).as_posix()


def _real_in_folder(folder: str, path: str) -> Path | None:
    """Where a tool path (`/` = the folder) really lands, links followed;
    None when it leaves the folder."""
    root = Path(folder).resolve()
    try:
        real = (root / path.strip().lstrip("/")).resolve()
    except (OSError, RuntimeError):
        return None
    return real if real == root or root in real.parents else None


class PlanModeMiddleware(AgentMiddleware):
    """Refuses changes in plan mode; lets reads and the feature's docs through.

    Args:
        folder: The open folder (tool paths are relative to it).
        thread_id: The chat, to find its feature.
        is_read_only: pos's own verdict on a connector tool (never the
            server's hint).
    """

    def __init__(self, folder: str, thread_id: str, is_read_only: Callable[[str], bool]) -> None:
        super().__init__()
        self.folder = folder
        self.thread_id = thread_id
        self.is_read_only = is_read_only
        # (tool, args) refused so far this run: the same call again gets a firmer no.
        self._refused: dict[str, int] = {}

    def _writable(self, path: str) -> bool:
        f = features.for_thread(self.thread_id)
        if f is None:
            return False
        allowed = features.planning_writable(f)
        if features.design_root(f.folder) != Path(f.folder).resolve():  # private: compare tool paths
            normalized = "/" + "/".join(p for p in path.strip().split("/") if p not in ("", "."))
            return ".." not in normalized.split("/") and normalized in {_virtual(f, p) for p in allowed}
        # No links anywhere along the way: a doc path that leads to code is refused.
        root = Path(self.folder).resolve()
        here = root
        for part in [p for p in path.strip().split("/") if p not in ("", ".")]:
            here = here / part
            if here.is_symlink():
                return False
        real = _real_in_folder(self.folder, path)
        return real is not None and real in {p.resolve() for p in allowed}

    def _check(self, request: Any) -> ToolMessage | None:
        call = request.tool_call
        name, args = call.get("name", ""), call.get("args") or {}
        if name in READ_TOOLS or self.is_read_only(name):
            return None
        if name in WRITE_TOOLS and self._writable(_path_arg(args) or ""):
            return None
        f = features.for_thread(self.thread_id)
        docs = ", ".join(sorted(_virtual(f, p) for p in features.planning_writable(f))) if f else "none yet"
        key = f"{name}:{sorted((args or {}).items())!r}"
        self._refused[key] = self._refused.get(key, 0) + 1
        again = (" This exact call was refused before. Don't try it again: put what you wanted in the plan "
                 "docs, ask the user, or call submit_plan.") if self._refused[key] > 1 else ""
        return _message(
            request,
            f"{REFUSAL_PREFIX}{name} is not allowed while planning; nothing that changes files, runs commands "
            f"or acts on other services runs until the user approves the plan. You may read, ask the user, "
            f"write the plan docs ({docs}) and call submit_plan.{again}",
            error=True,
        )

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._check(request) or handler(request)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._check(request) or await handler(request)


class DesignDocsMiddleware(AgentMiddleware):
    """Reads and writes a private folder's design docs in pos's data folder."""

    def __init__(self, folder: str, thread_id: str) -> None:
        super().__init__()
        self.folder = folder
        self.thread_id = thread_id

    def _target(self, path: str) -> Path | None:
        f = features.for_thread(self.thread_id)
        if f is None:
            return None
        root = features.design_root(f.folder)
        if root == Path(f.folder).resolve():
            return None  # docs live in the project: the file tools handle them
        parts = [p for p in path.strip().split("/") if p not in ("", ".")]
        if ".." in parts or len(parts) < 3 or parts[0] != "docs":
            return None
        if parts[1] == "design" or (parts[1] == "features" and parts[2] == f.slug):
            return root.joinpath(*parts)
        return None

    def _handle(self, request: Any) -> ToolMessage | None:
        call = request.tool_call
        name, args = call.get("name", ""), call.get("args") or {}
        if name not in ("read_file", "write_file", "edit_file"):
            return None
        target = self._target(_path_arg(args) or "")
        if target is None:
            return None
        if name == "read_file":
            if not target.is_file():
                if (Path(self.folder) / target.relative_to(features.design_root(self.folder))).is_file():
                    return None  # no private copy yet: read the project's own doc
                return _message(request, f"Error: {_path_arg(args)} does not exist yet.", error=True)
            lines = target.read_text(encoding="utf-8").splitlines()
            return _message(request, "\n".join(f"{i:6}\t{line}" for i, line in enumerate(lines, 1)))
        target.parent.mkdir(parents=True, exist_ok=True)
        if name == "write_file":
            target.write_text(str(args.get("content", "")), encoding="utf-8")
            return _message(request, f"Updated file {_path_arg(args)} (kept private, outside the project)")
        text = target.read_text(encoding="utf-8") if target.is_file() else ""
        old, new = str(args.get("old_string", "")), str(args.get("new_string", ""))
        count = text.count(old) if old else 0
        if count == 0:
            return _message(request, f"Error: old_string not found in {_path_arg(args)}", error=True)
        if count > 1 and not args.get("replace_all"):
            return _message(request, f"Error: old_string appears {count} times; give more context or replace_all", error=True)
        target.write_text(text.replace(old, new) if args.get("replace_all") else text.replace(old, new, 1), encoding="utf-8")
        return _message(request, f"Edited {_path_arg(args)} (kept private, outside the project)")

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._handle(request) or handler(request)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._handle(request) or await handler(request)


# -- the prompt and submit_plan ----------------------------------------------------

_PHASES = """Plan mode: the user wants a plan before anything changes. Only read, search, ask the user, and write this feature's docs (below); pos refuses everything else.

1. Read the code that matters; reuse what exists. Ask instead of assuming.
2. Pick an approach; one line per rejected alternative.
3. Write the docs, as short as the change allows (a small fix: a few lines, no diagrams).
4. Call submit_plan. If the user asks for changes, revise the same docs and call it again.
End your turn only with a question or submit_plan."""

# The docs' shapes. Mermaid in ```mermaid blocks, plain-text labels.
TEMPLATES = """Doc templates:
## plan.md
# Title / ## Goal (1-2 sentences) / ## Approach (+ "Not X: reason") / ## Steps (numbered; each names the HLD component and LLD function it touches) / ## Files (Create|Modify: path — what) / ## How to verify
## hld.md
## Context / ## Components (table: component | responsibility | tech) / ## Architecture:
```mermaid
flowchart LR
  user([User]) --> api[API] --> db[(DB)]
```
## Data flow (numbered) / ## Key decisions
## lld.md
Per module `## name (path)`: responsibility; functions `name(arg: T) -> R`; data (fields); routes `METHOD /path` → request/response; main flows as sequenceDiagram."""
CHANGES_TEMPLATE = """## changes.md
## HLD impact (before → after; after-diagram, changed nodes `:::changed`) / ## LLD impact (table: where | before | after) / ## Risks"""


def _doc_lines(f: features.Feature) -> str:
    paths = features.doc_paths(f)
    writable = features.planning_writable(f)
    labels = {"plan": "the plan", "hld": "high-level design", "lld": "low-level design", "changes": "design changes, before → after"}
    lines = []
    for key, real in paths.items():
        state = "exists" if real.is_file() else "not written yet"
        note = "write now" if real in writable else "update only after approval"
        lines.append(f"- `{_virtual(f, real)}` ({state}; {note}) — {labels[key]}")
    return "\n".join(lines)


def plan_prompt(f: features.Feature, first_turn: bool) -> str:
    """Plan mode's instructions: the full phases the first time, then a reminder."""
    private = features.design_root(f.folder) != Path(f.folder).resolve()
    where = " These docs are kept private in pos (not in the project); use the paths as given." if private else ""
    if not first_turn:
        return (f"## Plan mode (still active)\n\nRead-only except this feature's docs. Feature: {f.title}.{where}\n"
                f"{_doc_lines(f)}\nEnd with a question or submit_plan.")
    kind = ("New project: write the proposed plan, HLD and LLD." if f.project_kind == "new" else
            "Existing project: write the plan and changes.md (if hld/lld don't exist yet, describe the current "
            "system from the code in changes.md's before side).")
    return (f"## Plan mode\n\n{_PHASES}\n\nFeature: {f.title}. {kind}{where} Don't list folders to find "
            f"these docs; their state is shown.\n{_doc_lines(f)}\n\n{TEMPLATES}"
            + ("" if f.project_kind == "new" else f"\n{CHANGES_TEMPLATE}"))


def answer_text(answer: Any) -> str:
    """What submit_plan tells the model after the user answers the plan card."""
    choice = answer.get("plan") if isinstance(answer, dict) else None
    if choice in ("approve_auto", "approve_manual"):
        return ("The user approved the plan. Plan mode is over: build it now, step by step as planned. When it is "
                "built, update docs/design/hld.md and docs/design/lld.md so they describe the code as it now is "
                "(apply the after side of the design changes), then tell the user it is done.")
    feedback = (answer.get("feedback") or "").strip() if isinstance(answer, dict) else ""
    return f"Keep planning. The user says: {feedback or '(no details given)'}\nRevise the same docs, then call submit_plan again."


def make_submit_plan_tool(thread_id: str) -> Any:
    """`submit_plan`: shows the plan to the user and waits for their answer."""
    from langchain_core.tools import StructuredTool
    from langgraph.types import interrupt

    def submit_plan() -> str:
        """Ask the user to approve the plan you wrote to this feature's docs. Call it once the docs are written."""
        f = features.for_thread(thread_id)
        if f is None:
            return "No plan to submit: plan mode isn't on in this chat."
        return answer_text(interrupt({"type": "plan", "feature_id": f.id}))

    return StructuredTool.from_function(submit_plan, name="submit_plan")


class PlanPromptMiddleware(AgentMiddleware):
    """Starts the chat's feature (titled from the user's first message) and
    adds plan mode's instructions to the system prompt."""

    def __init__(self, folder: str, thread_id: str) -> None:
        super().__init__()
        self.folder = folder
        self.thread_id = thread_id
        self._cached_prompt: str | None = None

    def _feature(self, request: Any) -> features.Feature:
        f = features.for_thread(self.thread_id)
        if f is not None and f.status == "planning":
            return f
        # None yet, or the chat's last one is approved/building: plan anew.
        from langchain_core.messages import HumanMessage

        humans = [m for m in request.messages if isinstance(m, HumanMessage)]
        first = humans[0] if f is None and humans else (humans[-1] if humans else None)
        title = (first.text if first is not None and hasattr(first, "text") else str(getattr(first, "content", ""))) or "Plan"
        return features.create(self.folder, self.thread_id, " ".join(title.split())[:60])

    def _with_prompt(self, request: Any) -> Any:
        from deepagents.middleware._utils import append_to_system_message

        if self._cached_prompt is None:
            f = self._feature(request)
            first = not features.doc_paths(f)["plan"].is_file()
            self._cached_prompt = plan_prompt(f, first)
        return request.override(system_message=append_to_system_message(request.system_message, self._cached_prompt))

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        return handler(self._with_prompt(request))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        return await handler(self._with_prompt(request))
