"""The file panel's routes: pick a folder, list, search, read and preview files.

Every route works only inside the folder the user opened (see
`folders.require_folder`); `files` enforces the rest -- nothing outside the
folder, never a secret file.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from pos import config, files, folders, fs
from pos.guards import is_secret_name

router = APIRouter()


@router.post("/fs/pick")
def pick_folder():
    """Opens the native OS folder dialog; blocks until it's closed.

    Needs a desktop. In a container, or over SSH, there isn't one -- that
    comes back as a 501 with an explanation rather than a crash, and the
    folder has to be set with POS_ROOT_DIR instead.
    """
    try:
        path = fs.pick_folder()
    except fs.PickerUnavailableError as e:
        raise HTTPException(
            status_code=501,
            detail=f"{e}. Set POS_ROOT_DIR instead, or run the app directly on your machine.",
        ) from e
    if path:
        folders.remember(path)
    return {"path": path}


# Where pos has no desktop (Docker, a server), the UI browses for a folder
# through these instead of /fs/pick's dialog -- only under DEFAULT_ROOT_DIR
# (POS_ROOT_DIR, e.g. the container's mounted folder), never the whole disk.


def _chooser_root() -> Path:
    return Path(config.DEFAULT_ROOT_DIR).resolve()


def _inside_chooser_root(path: str | None) -> Path:
    """`path` (default: the root), resolved; a 403 outside the root, a 404 if
    it is not a folder. Resolved first, so `..` and links can't climb out."""
    from pos import db

    root = _chooser_root()
    if not path:
        return root
    candidate = Path(path)
    if not candidate.is_absolute():
        raise HTTPException(status_code=400, detail="Give an absolute path.")
    try:
        target = candidate.resolve()
    except (OSError, RuntimeError) as e:
        raise HTTPException(status_code=404, detail="No such folder.") from e
    if target != root and root not in target.parents:
        raise HTTPException(status_code=403, detail=f"Only folders inside {root} can be opened.")
    data_dir = Path(db.DB_DIR).resolve()
    if target == data_dir or data_dir in target.parents:
        raise HTTPException(status_code=403, detail="pos's own data folder cannot be opened.")
    rel = target.relative_to(root)
    if any(part.startswith(".") for part in rel.parts):
        raise HTTPException(status_code=403, detail="Hidden folders cannot be opened.")
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="No such folder.")
    return target


@router.get("/fs/folders")
def list_folders(path: str | None = None):
    """The subfolders of `path` (default: the root), for the folder chooser."""
    from pos import db

    root = _chooser_root()
    target = _inside_chooser_root(path)
    data_dir = Path(db.DB_DIR).resolve()
    found = []
    try:
        for entry in target.iterdir():
            if entry.name.startswith(".") or entry.name in files.HEAVY_DIRS:
                continue
            try:
                # A link that leads out of the root (or into pos's data dir) is left out, not followed.
                resolved = entry.resolve()
                if (
                    entry.is_dir()
                    and (resolved == root or root in resolved.parents)
                    and resolved != data_dir
                    and data_dir not in resolved.parents
                ):
                    found.append({"name": entry.name, "path": str(entry)})
            except OSError:
                continue  # unreadable, or a broken link
    except OSError as e:
        raise HTTPException(status_code=403, detail="That folder can't be read.") from e
    found.sort(key=lambda f: f["name"].lower())
    return {
        "root": str(root),
        "path": str(target),
        "parent": None if target == root else str(target.parent),
        "folders": found,
    }


class ChooseBody(BaseModel):
    path: str


@router.post("/fs/choose")
def choose_folder(body: ChooseBody):
    """Opens a folder picked in the chooser -- as /fs/pick does for the dialog's."""
    path = str(_inside_chooser_root(body.path))
    folders.remember(path)
    return {"path": path}


def _open_folder(folder: str) -> str:
    """The folder a file-panel request names, or a 400.

    Same rule as chat (see `folders.require_folder`): the panel only ever
    asks about the folder the user opened, so an absent or vanished one is
    refused -- and so is one the user never opened (folders.is_opened).
    """
    try:
        return folders.require_opened(folder)
    except folders.FolderError as e:
        if e.code == "not_opened":
            raise HTTPException(status_code=403, detail="Open that folder in pos first.") from e
        raise HTTPException(status_code=400, detail="Open a folder first.") from e


class UploadBody(BaseModel):
    folder: str
    name: str
    data: str = Field(max_length=28_000_000)  # base64, about 20 MB


def _safe_upload_name(name: str) -> str:
    """Just the file name, with nothing that could walk out of uploads/."""
    base = Path(name.replace("\\", "/")).name.strip().lstrip(".")
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", base)[:120]
    return base or "file"


@router.post("/fs/upload")
def fs_upload(body: UploadBody):
    """Saves an attached document into the folder's uploads/, for the agent.

    The agent reads files where they are, so a document from elsewhere is
    copied in and then mentioned in the message. Never overwrites: a second
    report.pdf becomes report-2.pdf.
    """
    root = Path(_open_folder(body.folder)).resolve()
    raw_name = Path(body.name.replace("\\", "/")).name
    if is_secret_name(raw_name):
        raise HTTPException(status_code=400, detail="That looks like a secrets file; it isn't uploaded.")
    try:
        raw = base64.b64decode(body.data, validate=True)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(status_code=400, detail="Not valid file data.") from e
    name = _safe_upload_name(body.name)
    if is_secret_name(name):
        raise HTTPException(status_code=400, detail="That looks like a secrets file; it isn't uploaded.")
    uploads = root / "uploads"
    if uploads.is_symlink():
        raise HTTPException(status_code=400, detail="The uploads folder cannot be a symbolic link.")
    uploads.mkdir(exist_ok=True)
    uploads_real = uploads.resolve()
    if uploads_real != root and root not in uploads_real.parents:
        raise HTTPException(status_code=400, detail="The uploads folder resolves outside the open folder.")
    stem, suffix = Path(name).stem, Path(name).suffix
    target, n = uploads / name, 1
    while target.exists() or target.is_symlink():
        n += 1
        target = uploads / f"{stem}-{n}{suffix}"
    target_real = target.resolve()
    if target_real.parent != uploads_real or root not in target_real.parents:
        raise HTTPException(status_code=400, detail="Upload destination escapes the open folder.")
    target.write_bytes(raw)
    return {"path": target.relative_to(root).as_posix()}


@router.get("/fs/tree")
def fs_tree(folder: str, path: str = ""):
    """One folder's entries -- the tree loads a level at a time, on expand."""
    root = _open_folder(folder)
    try:
        entries, truncated = files.list_dir(root, path)
    except files.FileAccessError as e:
        raise HTTPException(status_code=e.status, detail=e.message) from e
    return {
        "path": path.strip("/"),
        "entries": [dataclasses.asdict(entry) for entry in entries],
        "truncated": truncated,
        # For building preview links without sending the path back to us.
        "preview_key": files.folder_key(root),
    }


@router.get("/fs/search")
def fs_search(folder: str, q: str = ""):
    """Files and folders matching `q`, best first -- the @-mention popup."""
    root = _open_folder(folder)
    return {"entries": [dataclasses.asdict(entry) for entry in files.search(root, q)]}


@router.get("/fs/file")
def fs_file(folder: str, path: str):
    """One file's text. Refuses folders, binaries, and anything over 2 MB."""
    root = _open_folder(folder)
    try:
        content = files.read_text(root, path)
    except files.FileAccessError as e:
        raise HTTPException(status_code=e.status, detail=e.message) from e
    return {"path": path.strip("/"), "content": content}


# The previewed page is code the agent wrote, so it runs in a sandbox. The
# CSP `sandbox` directive gives it an opaque ("null") origin even when it is
# opened in a tab of its own: it can run scripts, but it is no longer this
# app's origin, so it cannot read the API's responses (there is no CORS to
# let it), and cannot reach into the app around it. `allow-same-origin` is
# left out on purpose -- with `allow-scripts` it would undo all of that.
# The rest is wide open because a page is useless if its CDN scripts,
# styles and images are blocked; this app's own CSP stays strict.
_PREVIEW_HEADERS = {
    "Content-Security-Policy": "; ".join((
        "sandbox allow-scripts allow-modals allow-forms allow-popups",
        "default-src * data: blob: 'unsafe-inline' 'unsafe-eval'",
        "frame-ancestors 'self'",
    )),
    # The app's DENY would stop its own preview pane from showing this.
    "X-Frame-Options": "SAMEORIGIN",
    "Cache-Control": "no-store",
}


@router.get("/fs/preview/{key}/{path:path}")
def fs_preview(key: str, path: str):
    """Serves a file from the open folder as itself, sandboxed.

    `key` is the folder (see files.folder_key) -- in the path so that a
    page's relative links to its own CSS and images resolve here too.
    """
    try:
        root = files.folder_from_key(key)
        target = files.resolve_inside(root, path)
    except files.FileAccessError as e:
        raise HTTPException(status_code=e.status, detail=e.message) from e
    if target.is_dir():
        raise HTTPException(status_code=400, detail="That is a folder; preview a file in it.")
    return FileResponse(target, headers=_PREVIEW_HEADERS)


class TrustBody(BaseModel):
    folder: str
    trusted: bool = True


@router.get("/fs/trust")
def fs_trust_status(folder: str):
    """Whether `folder` is trusted, plus any config/instruction files found inside it."""
    root = _open_folder(folder)
    return {
        "folder": str(root),
        "trusted": folders.is_trusted(str(root)),
        "risks": folders.inspect_folder_risks(str(root)),
    }


@router.post("/fs/trust")
def fs_set_trust(body: TrustBody):
    """Grants or revokes trust for `body.folder`."""
    try:
        if body.trusted:
            real = folders.trust_folder(body.folder)
            return {"folder": real, "trusted": True}
        folders.untrust_folder(body.folder)
        return {"folder": body.folder, "trusted": False}
    except folders.FolderError as e:
        raise HTTPException(status_code=400, detail=e.message) from e


@router.get("/fs/trusted")
def fs_list_trusted():
    """All folders the user has trusted, for Settings → Safety."""
    return {"folders": folders.list_trusted()}
