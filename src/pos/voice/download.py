"""Resumable, SHA-256-verified Hugging Face model downloader using httpx."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx

from pos import hf_auth, netfamily, voice

HF_BASE_URL = "https://huggingface.co"
_CHUNK_SIZE = 256 * 1024


class DownloadError(RuntimeError):
    """Raised when a model download fails or fails integrity verification."""


class DownloadCancelled(DownloadError):
    """Raised when the caller cancels; the `.partial` file is kept for resume."""


class _SourceFailed(Exception):
    """One download source failed; the next one is tried."""

    def __init__(self, message: str, *, denied: bool = False) -> None:
        super().__init__(message)
        self.denied = denied  # 401/403: login or the model's terms needed


def source_urls(model: dict[str, Any], base_url: str | None = None) -> list[str]:
    """Where a model file can be fetched, in order: its Hugging Face repo at
    the pinned commit, then each backup mirror. Every source must serve the
    same bytes; the SHA-256 check after download enforces it."""
    if model.get("url"):
        # A fixed file outside Hugging Face (e.g. a GitHub release asset).
        return [str(model["url"])]
    root = (base_url or HF_BASE_URL).rstrip("/")
    revision = model.get("revision") or "main"
    urls = [f"{root}/{model['repo']}/resolve/{revision}/{model['file']}"]
    if not model.get("gated"):
        for mirror in voice.mirror_repos():
            urls.append(f"{root}/{mirror}/resolve/main/{model['id']}/{model['file']}")
    return urls


def _fetch(
    url: str,
    part_path: Path,
    existing: int,
    expected_size: int,
    client_kwargs: dict[str, Any],
    cancel: threading.Event | None,
    extra_headers: dict[str, str] | None = None,
) -> Iterator[dict[str, Any]]:
    """Streams one source into `part_path`, resuming at `existing` bytes."""
    headers: dict[str, str] = dict(extra_headers or {})
    if existing > 0 and (expected_size == 0 or existing < expected_size):
        headers["Range"] = f"bytes={existing}-"
    if "transport" not in client_kwargs:
        t = netfamily.transport_for(url)  # dodge a dead IPv6 route
        if t is not None:
            client_kwargs = {**client_kwargs, "transport": t}
    try:
        with httpx.Client(**client_kwargs) as client:
            with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code == 416 and expected_size > 0 and existing == expected_size:
                    return
                if resp.status_code in (401, 403):
                    raise _SourceFailed(f"HTTP {resp.status_code} from {httpx.URL(url).host}", denied=True)
                if resp.status_code not in (200, 206):
                    raise _SourceFailed(f"HTTP {resp.status_code} from {httpx.URL(url).host}")
                resuming = resp.status_code == 206 and existing > 0
                mode = "ab" if resuming else "wb"
                downloaded = existing if resuming else 0
                content_len = int(resp.headers.get("content-length") or 0)
                total = (existing + content_len) if (resuming and content_len) else (content_len or expected_size)

                yield {
                    "status": "downloading",
                    "downloaded_bytes": downloaded,
                    "total_bytes": total,
                    "percent": round((downloaded / total) * 100, 1) if total else 0.0,
                }

                last_reported = downloaded
                report_step = max(_CHUNK_SIZE, (total // 200) if total else _CHUNK_SIZE)
                with part_path.open(mode) as fh:
                    for chunk in resp.iter_bytes(chunk_size=_CHUNK_SIZE):
                        if cancel is not None and cancel.is_set():
                            raise DownloadCancelled("Download cancelled; it resumes next time.")
                        if not chunk:
                            continue
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if downloaded - last_reported >= report_step or (total and downloaded >= total):
                            last_reported = downloaded
                            yield {
                                "status": "downloading",
                                "downloaded_bytes": downloaded,
                                "total_bytes": total,
                                "percent": round(min(100.0, (downloaded / total) * 100), 1) if total else 0.0,
                            }
    except (DownloadCancelled, _SourceFailed):
        raise
    except Exception as exc:
        raise _SourceFailed(f"{type(exc).__name__} from {httpx.URL(url).host}: {exc}") from exc


def model_dir(model: dict[str, Any]) -> Path:
    """One folder per model; its sizes sit side by side (file names carry the size).
    A folder under a former id (e.g. "...-q8") is renamed on first use.
    A catalog other than voice input's (TTS) sets `_dir` to its own folder."""
    if model.get("_dir"):
        return Path(model["_dir"])
    path = voice.MODELS_DIR / str(model["id"])
    if not path.exists():
        for alias in model.get("aliases", []):
            old = voice.MODELS_DIR / str(alias)
            if old.is_dir():
                try:
                    old.rename(path)
                except OSError:
                    return old
                break
    return path


def _safe_rel_path(base: Path, rel: str) -> Path:
    """Resolve a relative catalog path under `base`, rejecting absolute paths and `..` traversal."""
    rel_path = Path(rel)
    if (
        not rel
        or rel.startswith(("/", "\\"))
        or rel_path.is_absolute()
        or bool(rel_path.drive)
        or bool(rel_path.root)
        or ".." in rel_path.parts
        or not rel_path.parts
    ):
        raise DownloadError(f"Unsafe model file path: {rel!r}")
    return base / rel_path


def _sub_jobs(model: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand a multi-file model entry into per-file download jobs."""
    mdir = str(model_dir(model))
    jobs: list[dict[str, Any]] = []
    for f in model["files"]:
        repo = f.get("repo") or model["repo"]
        jobs.append(
            {
                "id": model["id"],
                "repo": repo,
                "revision": f.get("revision") if f.get("repo") else model.get("revision"),
                "file": f["path"],
                "size_bytes": int(f["size_bytes"]),
                "sha256": f.get("sha256") or "",
                "gated": bool(model.get("gated")) and repo == model["repo"] and not f.get("url"),
                "url": f.get("url"),
                "_dir": mdir,
            }
        )
    return jobs


def model_file_path(model: dict[str, Any]) -> Path:
    if model.get("files"):
        return model_dir(model)
    return _safe_rel_path(model_dir(model), str(model["file"]))


def partial_file_path(model: dict[str, Any]) -> Path:
    return _safe_rel_path(model_dir(model), f"{model['file']}.partial")


def is_installed(model: dict[str, Any]) -> bool:
    if model.get("files"):
        return all(is_installed(job) for job in _sub_jobs(model))
    path = model_file_path(model)
    if not path.is_file():
        return False
    expected = model.get("size_bytes")
    if isinstance(expected, int) and expected > 0:
        try:
            return path.stat().st_size == expected
        except OSError:
            return False
    return True


def delete_model(model: dict[str, Any]) -> bool:
    if model.get("files"):
        removed = False
        for job in _sub_jobs(model):
            removed = delete_model(job) or removed
        mdir = model_dir(model)
        if mdir.is_dir():
            for sub in sorted((p for p in mdir.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
                try:
                    sub.rmdir()
                except OSError:
                    pass
            try:
                mdir.rmdir()
            except OSError:
                pass
        return removed
    removed = False
    for p in (model_file_path(model), partial_file_path(model)):
        if p.is_symlink():
            continue
        if p.is_file():
            try:
                p.unlink()
                removed = True
            except OSError:
                pass
    mdir = model_dir(model)
    if mdir.is_dir():
        try:
            mdir.rmdir()
        except OSError:
            pass
    return removed


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download_model(
    model: dict[str, Any],
    *,
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 60.0,
    cancel: threading.Event | None = None,
) -> Iterator[dict[str, Any]]:
    """Downloads `model` into `~/.config/pos/models/stt/<id>/`, yielding progress dicts.

    Resumes from an existing `.partial` file via HTTP Range requests, verifies
    byte size and SHA-256 before renaming `.partial` -> final path. Network
    failures leave `.partial` intact for resume; SHA-256 mismatch removes `.partial`.
    """
    if model.get("files"):
        total = int(model.get("size_bytes") or 0)
        done_before = 0
        for job in _sub_jobs(model):
            size = int(job["size_bytes"])
            for ev in download_model(job, base_url=base_url, transport=transport, timeout=timeout, cancel=cancel):
                if ev["status"] == "done":
                    break
                got = done_before + int(ev.get("downloaded_bytes") or 0)
                yield {
                    "status": ev["status"],
                    "downloaded_bytes": got,
                    "total_bytes": total,
                    "percent": round(min(100.0, got / total * 100), 1) if total else 0.0,
                    "file": job["file"],
                }
            done_before += size
        yield {
            "status": "done",
            "downloaded_bytes": total,
            "total_bytes": total,
            "percent": 100.0,
            "path": str(model_dir(model)),
        }
        return

    final_path = model_file_path(model)
    part_path = partial_file_path(model)
    expected_size = int(model.get("size_bytes") or 0)
    expected_sha = str(model.get("sha256") or "").strip().lower()

    if is_installed(model):
        size = final_path.stat().st_size
        yield {
            "status": "done",
            "downloaded_bytes": size,
            "total_bytes": size,
            "percent": 100.0,
            "path": str(final_path),
        }
        return

    final_path.parent.mkdir(parents=True, exist_ok=True)
    if final_path.is_symlink() or part_path.is_symlink():
        raise DownloadError(f"Refusing to write through symlink: {final_path.name}")
    base_resolved = model_dir(model).resolve()
    if not final_path.resolve().is_relative_to(base_resolved) or not part_path.resolve().is_relative_to(base_resolved):
        raise DownloadError(f"Refusing to write through symlink: {final_path.name}")
    existing = part_path.stat().st_size if part_path.is_file() else 0
    if expected_size > 0 and existing > expected_size:
        part_path.unlink(missing_ok=True)
        existing = 0

    client_kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "timeout": httpx.Timeout(timeout, connect=15.0),
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    errors: list[str] = []
    denied = False
    for url in source_urls(model, base_url):
        existing = part_path.stat().st_size if part_path.is_file() else 0
        if expected_size > 0 and existing == expected_size:
            break  # complete; verified below
        # Gated models need the user's Hugging Face token; it goes to
        # huggingface.co only (httpx drops it on redirects to other hosts).
        auth = hf_auth.auth_header_for(url) if model.get("gated") else {}
        try:
            yield from _fetch(url, part_path, existing, expected_size, client_kwargs, cancel, auth)
            break
        except DownloadCancelled:
            raise
        except _SourceFailed as exc:
            # This source is gone or broken: the next one continues from the
            # same .partial, since every source serves the same bytes.
            errors.append(str(exc))
            denied = denied or exc.denied
    else:
        if denied and model.get("gated"):
            page = f"{HF_BASE_URL}/{model['repo']}"
            if hf_auth.find_token()[0]:
                raise DownloadError(
                    f"Hugging Face refused the download. Open {page}, accept the model's terms, then try again."
                )
            raise DownloadError(
                f"This model needs a Hugging Face login. Log in under Settings → Text to speech, accept its terms at {page}, then try again."
            )
        detail = "; ".join(errors) or "no download source"
        raise DownloadError(f"Download failed from every source ({detail}). Try again to resume.")

    actual_size = part_path.stat().st_size if part_path.is_file() else 0
    if expected_size > 0 and actual_size != expected_size:
        raise DownloadError(
            f"Incomplete download: got {actual_size} bytes, expected {expected_size}. Try again to resume."
        )

    yield {
        "status": "verifying",
        "downloaded_bytes": actual_size,
        "total_bytes": expected_size or actual_size,
        "percent": 100.0,
    }

    if expected_sha:
        actual_sha = _sha256_file(part_path)
        if actual_sha.lower() != expected_sha:
            part_path.unlink(missing_ok=True)
            raise DownloadError("Downloaded file failed SHA-256 verification and was discarded.")

    os.replace(part_path, final_path)
    yield {
        "status": "done",
        "downloaded_bytes": actual_size,
        "total_bytes": expected_size or actual_size,
        "percent": 100.0,
        "path": str(final_path),
    }
