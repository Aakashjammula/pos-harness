"""Hugging Face login, for downloading gated models (e.g. Phonon TTS).

A token is found, in order, in:
1. pos's own copy (`~/.config/pos/hf-token`, 0600), saved by "Log in";
2. the `HF_TOKEN` environment variable;
3. the file `HF_TOKEN_PATH` names, or the `hf auth login` token file
   (`$HF_HOME/token`, default `~/.cache/huggingface/token`).

The token is only ever sent to huggingface.co: to check it (`whoami`) and on
downloads of gated models. Logging out forgets pos's copy only; a token that
came from the environment or `hf auth login` stays where it is.
"""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path
from typing import Any

import httpx

HF_HOST = "huggingface.co"
WHOAMI_URL = f"https://{HF_HOST}/api/whoami-v2"
TOKEN_PATH = Path.home() / ".config" / "pos" / "hf-token"
_LOCK = threading.Lock()


class HfAuthError(RuntimeError):
    """The token was refused, or Hugging Face could not be reached."""


def _read(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def _cli_token_path() -> Path:
    if os.environ.get("HF_TOKEN_PATH"):
        return Path(os.environ["HF_TOKEN_PATH"]).expanduser()
    home = os.environ.get("HF_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".cache" / "huggingface"
    return base / "token"


def find_token() -> tuple[str | None, str | None]:
    """(token, source), where source is "pos", "env" or "hf-cli"."""
    token = _read(TOKEN_PATH)
    if token:
        return token, "pos"
    env = (os.environ.get("HF_TOKEN") or "").strip()
    if env:
        return env, "env"
    token = _read(_cli_token_path())
    if token:
        return token, "hf-cli"
    return None, None


def whoami(token: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 15.0) -> dict[str, Any]:
    """Who the token belongs to. Raises HfAuthError if it is refused."""
    kwargs: dict[str, Any] = {"timeout": timeout}
    if transport is not None:
        kwargs["transport"] = transport
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.get(WHOAMI_URL, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise HfAuthError(f"Could not reach Hugging Face: {exc}") from exc
    if resp.status_code == 401:
        raise HfAuthError("Hugging Face did not accept this token. Check it and try again.")
    if resp.status_code != 200:
        raise HfAuthError(f"Hugging Face answered HTTP {resp.status_code}.")
    data = resp.json()
    return {"name": data.get("name") or "", "fullname": data.get("fullname") or ""}


def status(*, check: bool = True, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Whether a token is available, where from, and (if `check`) whose it is."""
    token, source = find_token()
    if not token:
        return {"logged_in": False, "source": None, "name": None, "error": None}
    out: dict[str, Any] = {"logged_in": True, "source": source, "name": None, "error": None}
    if check:
        try:
            out["name"] = whoami(token, transport=transport)["name"]
        except HfAuthError as exc:
            out["error"] = str(exc)
    return out


def save_token(token: str, *, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Checks `token` with Hugging Face, then keeps it for pos (owner-only file)."""
    token = token.strip()
    if not token:
        raise HfAuthError("Paste a Hugging Face access token.")
    who = whoami(token, transport=transport)
    with _LOCK:
        TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=TOKEN_PATH.parent, prefix=".hf-token.", suffix=".tmp")
        try:
            if os.name != "nt" and hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token + "\n")
            os.replace(tmp, TOKEN_PATH)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return who


def forget_token() -> bool:
    """Removes pos's copy of the token. Returns whether there was one."""
    with _LOCK:
        try:
            TOKEN_PATH.unlink()
            return True
        except FileNotFoundError:
            return False


def auth_header_for(url: str) -> dict[str, str]:
    """An Authorization header for `url` if it is on huggingface.co and a
    token is available; otherwise none. Never for any other host."""
    try:
        host = httpx.URL(url).host
    except Exception:
        return {}
    if host != HF_HOST:
        return {}
    token, _source = find_token()
    return {"Authorization": f"Bearer {token}"} if token else {}
