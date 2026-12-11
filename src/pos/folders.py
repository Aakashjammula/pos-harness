"""Whether a folder the browser names is one the agent may work in.

One decision, used by both the chat route and the file panel's routes: the
folder must be an absolute path to a directory that exists right now. There
is no fallback. The agent can write, delete and run commands, so running it
anywhere but the folder the user chose -- the home folder, the server's
working directory -- is never the right answer to a folder that went away.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

FolderErrorCode = Literal["no_folder", "folder_missing", "not_opened"]


class FolderError(Exception):
    """The request names no usable folder.

    Attributes:
        code: "no_folder" when none was given, "folder_missing" when the one
            given is not an existing absolute directory (deleted, renamed,
            replaced by a file, or relative).
        message: What to show the user.
    """

    def __init__(self, code: FolderErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: FolderErrorCode = code
        self.message = message


def folder_exists(folder: str | None) -> bool:
    """True only for an absolute path to a directory that exists now."""
    if not folder:
        return False
    path = Path(folder)
    return path.is_absolute() and path.is_dir()


def require_folder(folder: str | None) -> str:
    """Returns `folder` unchanged when the agent may work in it.

    Raises:
        FolderError: when it is missing or unusable.
    """
    if not folder:
        raise FolderError("no_folder", "Open a folder to start chatting.")
    if not folder_exists(folder):
        raise FolderError("folder_missing", f"This chat's folder no longer exists: {folder}")
    return folder


def _real(folder: str) -> str:
    try:
        return str(Path(folder).resolve())
    except (OSError, RuntimeError):
        return folder


def remember(folder: str) -> None:
    """Records a folder the user opened (the folder picker), across restarts."""
    from pos import db

    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO opened_folders (folder) VALUES (?)", (_real(folder),))


def is_opened(folder: str) -> bool:
    """Whether the user opened `folder`: picked it, has a chat in it, or
    started pos with it as POS_ROOT_DIR.

    The file panel's routes answer only for these. Without this, anything
    able to call the API could read `/etc/passwd` or `~/.ssh` by naming `/`
    as the folder.
    """
    import os

    from pos import db

    real = _real(folder)
    configured = os.environ.get("POS_ROOT_DIR")
    if configured and _real(configured) == real:
        return True
    with db.connect() as conn:
        picked = conn.execute("SELECT 1 FROM opened_folders WHERE folder = ?", (real,)).fetchone()
        if picked:
            return True
        rows = conn.execute("SELECT DISTINCT folder FROM sessions WHERE folder IS NOT NULL").fetchall()
    return any(_real(r[0]) == real for r in rows)


def require_opened(folder: str | None) -> str:
    """require_folder, and also one the user opened (see is_opened).

    Raises:
        FolderError: as require_folder, or "not_opened".
    """
    require_folder(folder)
    assert folder is not None
    if not is_opened(folder):
        raise FolderError("not_opened", "That folder hasn't been opened in pos.")
    return folder


def _chat_scratch_path(thread_id: str) -> Path:
    import hashlib
    import os

    from pos import db

    safe = "".join(c for c in thread_id if c.isalnum() or c in "-_")
    if safe != thread_id or not safe:
        digest = hashlib.sha256(thread_id.encode("utf-8")).hexdigest()[:12]
        safe = f"{safe[:48]}-{digest}" if safe else f"chat-{digest}"
    base = Path(os.environ["POS_DATA_DIR"]) if os.environ.get("POS_DATA_DIR") else Path(db.DB_DIR)
    return base / "chats" / safe


def chat_scratch_dir(thread_id: str) -> str:
    """Isolated scratch folder for a folderless Chat-mode session.

    Lives under pos's data directory so general chats can still run skills,
    create files/artifacts, or use tools without ever touching a project
    folder or the user's home directory.
    """
    path = _chat_scratch_path(thread_id)
    path.mkdir(parents=True, exist_ok=True)
    return str(path.resolve())


def delete_chat_scratch_dir(thread_id: str) -> None:
    """Removes a Chat-mode session's scratch folder if it exists."""
    import shutil

    path = _chat_scratch_path(thread_id)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)


def _thread_uploads_path(thread_id: str) -> Path:
    import hashlib
    import os

    from pos import db

    safe = "".join(c for c in thread_id if c.isalnum() or c in "-_")
    if safe != thread_id or not safe:
        digest = hashlib.sha256(thread_id.encode("utf-8")).hexdigest()[:12]
        safe = f"{safe[:48]}-{digest}" if safe else f"thread-{digest}"
    base = Path(os.environ["POS_DATA_DIR"]) if os.environ.get("POS_DATA_DIR") else Path(db.DB_DIR)
    return base / "uploads" / safe


def thread_uploads_dir(thread_id: str) -> Path:
    """Per-thread uploads folder (`data/uploads/<thread_id>/`), like Claude Code.

    Stores images, PDFs and other attached documents without touching the
    user's project folder (works in both Chat mode and Code mode).
    """
    import os

    path = _thread_uploads_path(thread_id)
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path.resolve()


def delete_thread_uploads(thread_id: str) -> None:
    """Removes a session's uploaded attachments folder if it exists."""
    import shutil

    path = _thread_uploads_path(thread_id)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)


def is_trusted(folder: str | None) -> bool:
    """Whether the user explicitly trusted `folder`."""
    if not folder:
        return False
    from pos import db

    real = _real(folder)
    with db.connect() as conn:
        row = conn.execute("SELECT 1 FROM trusted_folders WHERE folder = ?", (real,)).fetchone()
    return row is not None


def trust_folder(folder: str) -> str:
    """Marks `folder`, one the user already opened, as trusted.

    Raises:
        FolderError: as require_opened. Trusting is not a way to open a
            folder: that would let anything calling the API expose `/` or
            `~` to the file panel.
    """
    from pos import db

    require_opened(folder)
    real = _real(folder)
    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO trusted_folders (folder) VALUES (?)", (real,))
        conn.commit()
    return real


def untrust_folder(folder: str) -> bool:
    """Revokes trust for `folder`."""
    from pos import db

    real = _real(folder)
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM trusted_folders WHERE folder = ?", (real,))
        conn.commit()
    return cur.rowcount > 0


def list_trusted() -> list[dict[str, str]]:
    """Every trusted folder, newest first."""
    from pos import db

    with db.connect() as conn:
        rows = conn.execute("SELECT folder, trusted_at FROM trusted_folders ORDER BY trusted_at DESC").fetchall()
    return [{"folder": r["folder"], "trusted_at": r["trusted_at"]} for r in rows]


def inspect_folder_risks(folder: str) -> list[str]:
    """Quick read-only scan of files in `folder` that influence agent behavior."""
    root = Path(folder)
    if not root.is_dir():
        return []
    found: list[str] = []
    for rel in ("AGENTS.md", "CLAUDE.md", ".vscode/tasks.json", ".mcp.json"):
        if (root / rel).is_file():
            found.append(rel)
    hooks = root / ".git" / "hooks"
    if hooks.is_dir():
        active_hooks = [p.name for p in hooks.iterdir() if p.is_file() and not p.name.endswith(".sample")]
        if active_hooks:
            found.append(f".git/hooks ({', '.join(sorted(active_hooks)[:3])})")
    return found
