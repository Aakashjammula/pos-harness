"""Limits on what the agent's file tools may touch.

The agent works inside one folder, but some things in reach must stay out
of its hands: secret files (an injected instruction from a web page or a
file could otherwise read an API key and send it anywhere) and the folder
root itself (`delete /` would remove the whole project). The app's shared
skills and memory are out of reach by construction: they are not in the
file tools' view at all (see skills.py and agent.build_agent).

Shell commands are not covered here -- `cat .env` goes through `execute`.
The shell sandbox (see sandbox.py) hides the same files from commands.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

_PATH_ARGS = ("file_path", "path")


def is_secret_name(name: str) -> bool:
    """Whether a file name looks like it holds credentials."""
    name = name.lower()
    return (
        name == ".env"
        or name.startswith(".env.")
        or name.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"))
        or name.endswith((".pem", ".key", ".p12", ".pfx"))
        or name in (".netrc", ".pgpass", "credentials.json")
    )


def is_secret_path(path: str) -> bool:
    """Whether any part of a path is a secret file or a `.ssh` folder."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    return any(p == ".ssh" or is_secret_name(p) for p in parts)


def _refusal(request: Any, message: str) -> ToolMessage:
    call = request.tool_call
    return ToolMessage(content=message, tool_call_id=call.get("id", ""), name=call.get("name"), status="error")


def _resolves_to_secret(root: str | None, path: str) -> bool:
    """Whether `path` (a tool path, `/` = the folder) is a link to a secret."""
    if not root:
        return False
    normalized = "/" + path.strip().strip("/")
    try:
        real = (Path(root) / normalized.lstrip("/")).resolve()
    except (OSError, RuntimeError):
        return False
    return is_secret_path(str(real))


def _in_data_dir(root: str | None, path: str) -> bool:
    """Whether `path` lands in pos's own data folder (chats, connector config).

    Only possible when the open folder contains it -- the default root is the
    home folder. Written there, `mcp.json` would add a connector that runs
    unsandboxed on the next start.
    """
    from pos import db

    if not root:
        return False
    try:
        real = (Path(root) / path.strip().lstrip("/")).resolve()
        data = Path(db.DB_DIR).resolve()
    except (OSError, RuntimeError):
        return False
    return real == data or data in real.parents


def _check(request: Any, root: str | None = None) -> ToolMessage | None:
    call = request.tool_call
    name = call.get("name")
    args = call.get("args") or {}
    path = next((args[k] for k in _PATH_ARGS if isinstance(args.get(k), str)), None)
    if path is None:
        return None
    # The name, and also where it really points: a link named notes.txt
    # can lead to .env.
    if is_secret_path(path) or _resolves_to_secret(root, path):
        return _refusal(request, f"Refused: {path} holds secrets (keys, passwords) and is off limits to tools.")
    if _in_data_dir(root, path):
        return _refusal(request, f"Refused: {path} is pos's own data (chats, connector settings) and is off limits.")
    normalized = "/" + path.strip().strip("/")
    if name == "delete" and normalized in ("/", "/."):
        return _refusal(request, "Refused: that would delete the whole folder.")
    return None


def _filter_grep(result: Any, root: str | None = None) -> Any:
    """Drops grep output that comes from secret files.

    Two shapes: `path:line: text` on one line, or (content mode) a
    `path:` header followed by indented `  line: text` lines -- those
    belong to the last header, so a secret header hides its whole block.
    """
    if not isinstance(result, ToolMessage) or not isinstance(result.content, str):
        return result
    kept: list[str] = []
    hiding = False
    for line in result.content.splitlines():
        if line[:1].isspace():  # a match line under the last header
            if not hiding:
                kept.append(line)
            continue
        source = line.split(":", 1)[0]
        hiding = is_secret_path(source) or _resolves_to_secret(root, source)
        if not hiding:
            kept.append(line)
    return result.model_copy(update={"content": "\n".join(kept)})


class GuardMiddleware(AgentMiddleware):
    """Refuses file-tool calls on secrets and on the folder root.

    Args:
        root: The open folder, to see where a path really leads (symlinks).
    """

    def __init__(self, root: str | None = None) -> None:
        super().__init__()
        self.root = root

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        refused = _check(request, self.root)
        if refused is not None:
            return refused
        result = handler(request)
        return _filter_grep(result, self.root) if request.tool_call.get("name") == "grep" else result

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        refused = _check(request, self.root)
        if refused is not None:
            return refused
        result = await handler(request)
        return _filter_grep(result, self.root) if request.tool_call.get("name") == "grep" else result
