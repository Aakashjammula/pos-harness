"""Hugging Face login, for downloading gated models (e.g. Phonon TTS).

A token is found, in order, in:
1. pos's own login: "Sign in with Hugging Face" (`~/.config/pos/hf-login.json`,
   an OAuth token pos refreshes before it expires), then a pasted token
   (`~/.config/pos/hf-token`). Both files are owner-only (0600).
2. the `HF_TOKEN` environment variable;
3. the Hugging Face CLI login (`hf auth login`), read with
   `huggingface_hub.get_token()` when installed so expired CLI sign-ins are
   refreshed, else from `HF_TOKEN_PATH` / `$HF_HOME/token`.

2 and 3 are skipped while "Stop using in pos" is on (`hf-ignore-external`).
pos never writes or deletes Hugging Face's own files.

A token is only ever sent to huggingface.co, is never logged, and is never
returned by pos's API.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from pos import netfamily

HF_HOST = "huggingface.co"
HF_URL = f"https://{HF_HOST}"
WHOAMI_URL = f"{HF_URL}/api/whoami-v2"
DEVICE_URL = f"{HF_URL}/oauth/device"
OAUTH_TOKEN_URL = f"{HF_URL}/oauth/token"
# openid+profile: who you are; gated-repos: read public gated repos you were granted.
OAUTH_SCOPE = "openid profile gated-repos"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"

CONFIG_DIR = Path.home() / ".config" / "pos"
TOKEN_PATH = CONFIG_DIR / "hf-token"
LOGIN_PATH = CONFIG_DIR / "hf-login.json"
EXTERNAL_OFF_PATH = CONFIG_DIR / "hf-ignore-external"

REFRESH_MARGIN = 600  # refresh an OAuth token this many seconds before it expires
_LOCK = threading.Lock()
# Tests swap these.
_TRANSPORT: httpx.BaseTransport | None = None
_now: Callable[[], float] = time.time


class HfAuthError(RuntimeError):
    """The token was refused, or Hugging Face could not be reached."""


def oauth_client_id() -> str:
    return (os.environ.get("POS_HF_OAUTH_CLIENT_ID") or "").strip()


def _client(transport: httpx.BaseTransport | None = None, timeout: float = 15.0) -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": timeout}
    t = transport or _TRANSPORT or netfamily.transport_for(HF_URL)  # dodge a dead IPv6 route
    if t is not None:
        kwargs["transport"] = t
    return httpx.Client(**kwargs)


# ── files ──────────────────────────────────────────────────────────────────


def _read(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def _write_private(path: Path, text: str) -> None:
    """Atomically writes `text` to an owner-only (0600) file."""
    if not path.parent.exists():
        path.parent.mkdir(parents=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _unlink(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def _load_login() -> dict[str, Any] | None:
    raw = _read(LOGIN_PATH)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) or not data["access_token"]:
        return None
    return data


def _save_login(data: dict[str, Any]) -> None:
    _write_private(LOGIN_PATH, json.dumps(data) + "\n")


def external_ignored() -> bool:
    return EXTERNAL_OFF_PATH.exists()


def set_external_ignored(ignored: bool) -> None:
    with _LOCK:
        if ignored:
            _write_private(EXTERNAL_OFF_PATH, "1\n")
        else:
            _unlink(EXTERNAL_OFF_PATH)


# ── finding a token ────────────────────────────────────────────────────────


def _cli_token_path() -> Path:
    if os.environ.get("HF_TOKEN_PATH"):
        return Path(os.environ["HF_TOKEN_PATH"]).expanduser()
    home = os.environ.get("HF_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".cache" / "huggingface"
    return base / "token"


def _hub_get_token() -> Callable[[], str | None] | None:
    """huggingface_hub's get_token (refreshes expired CLI OAuth logins), if installed."""
    try:
        from huggingface_hub import get_token
    except Exception:
        return None
    return get_token


def _cli_token() -> str | None:
    get = _hub_get_token()
    if get is not None:
        try:
            token = get()
        except Exception:
            token = None
        if token:
            return token.strip() or None
    return _read(_cli_token_path())


EXPIRED_MSG = "Your Hugging Face sign-in expired. Sign in again."
REFRESH_RETRY = 60  # seconds to wait after a renewal failed for network reasons
_refresh_retry_at = 0.0


class _RefreshRefused(HfAuthError):
    """Hugging Face refused the refresh token: retrying won't help."""


def _login_expired(login: dict[str, Any]) -> bool:
    exp = login.get("expires_at")
    return isinstance(exp, (int, float)) and exp <= _now()


def _refresh_login(login: dict[str, Any]) -> dict[str, Any]:
    """Exchanges the refresh token for a new access token and saves it."""
    refresh = login.get("refresh_token")
    client_id = login.get("client_id") or oauth_client_id()
    if not refresh or not client_id:
        raise _RefreshRefused(EXPIRED_MSG)
    try:
        with _client() as c:
            resp = c.post(
                OAUTH_TOKEN_URL,
                data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id},
            )
        data = resp.json() if resp.status_code < 500 else None
    except (httpx.HTTPError, ValueError) as exc:
        raise HfAuthError("Could not reach Hugging Face to renew the sign-in.") from exc
    if data is None:
        raise HfAuthError(f"Hugging Face answered HTTP {resp.status_code} while renewing the sign-in.")
    if not isinstance(data, dict) or not data.get("access_token"):
        raise _RefreshRefused(EXPIRED_MSG)
    new = {
        **login,
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or refresh,
        "expires_at": int(_now()) + int(data.get("expires_in") or 3600),
    }
    _save_login(new)
    return new


def _oauth_token(*, refresh: bool) -> str | None:
    """pos's sign-in token, renewed when close to expiry. None once it has
    expired and can't be renewed, so other logins are used instead. A refused
    renewal is remembered (no retry until the next sign-in); a network failure
    is retried after REFRESH_RETRY seconds."""
    global _refresh_retry_at
    login = _load_login()
    if login is None:
        return None
    expires_at = login.get("expires_at")
    near = isinstance(expires_at, (int, float)) and expires_at - _now() < REFRESH_MARGIN
    if refresh and near and not login.get("refresh_refused") and _now() >= _refresh_retry_at:
        with _LOCK:
            login = _load_login() or login  # another thread may have refreshed it
            if login.get("expires_at", 0) - _now() < REFRESH_MARGIN and not login.get("refresh_refused"):
                try:
                    login = _refresh_login(login)
                except _RefreshRefused:
                    login = {**login, "refresh_refused": True}
                    _save_login(login)
                except HfAuthError:
                    _refresh_retry_at = _now() + REFRESH_RETRY
    return None if _login_expired(login) else login["access_token"]


def find_token(*, refresh: bool = True) -> tuple[str | None, str | None]:
    """(token, source). Source is "oauth" or "pasted" (pos's own login),
    "env" (HF_TOKEN) or "hf-cli"."""
    token = _oauth_token(refresh=refresh)
    if token:
        return token, "oauth"
    token = _read(TOKEN_PATH)
    if token:
        return token, "pasted"
    if external_ignored():
        return None, None
    return _external_token()


def _external_token() -> tuple[str | None, str | None]:
    env = (os.environ.get("HF_TOKEN") or "").strip()
    if env:
        return env, "env"
    token = _cli_token()
    if token:
        return token, "hf-cli"
    return None, None


def _expired_signin() -> bool:
    login = _load_login()
    return login is not None and _login_expired(login)


def _external_source() -> str | None:
    """Which outside login exists, without reading or renewing its token."""
    if (os.environ.get("HF_TOKEN") or "").strip():
        return "env"
    path = _cli_token_path()
    if path.is_file() or (path.parent / "stored_tokens").is_file():
        return "hf-cli"
    return None


# ── checking a token ───────────────────────────────────────────────────────


def whoami(token: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 15.0) -> dict[str, Any]:
    """Who the token belongs to, and whether it may read gated repos
    (`can_read_gated`: True, False, or None when unknown). Raises HfAuthError if refused."""
    try:
        with _client(transport, timeout) as client:
            resp = client.get(WHOAMI_URL, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise HfAuthError("Could not reach Hugging Face.") from exc
    if resp.status_code == 401:
        raise HfAuthError("Hugging Face did not accept this token. Check it and try again.")
    if resp.status_code != 200:
        raise HfAuthError(f"Hugging Face answered HTTP {resp.status_code}.")
    data = resp.json()
    access = ((data.get("auth") or {}).get("accessToken")) or {}
    role = access.get("role")
    if role == "fineGrained":
        can: bool | None = bool((access.get("fineGrained") or {}).get("canReadGatedRepos"))
    elif role in ("read", "write"):
        can = True
    else:
        can = None
    return {"name": data.get("name") or "", "fullname": data.get("fullname") or "", "can_read_gated": can}


def status(*, check: bool = True, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """What pos uses to download gated models. Never includes a token."""
    token, source = find_token()
    out: dict[str, Any] = {
        "logged_in": bool(token),
        "source": source,
        "name": None,
        "can_read_gated": None,
        "expires_at": None,
        "error": None,
        "ignored_source": None,
        "oauth_available": bool(oauth_client_id()),
        # pos's sign-in expired and couldn't be renewed (another login may be in use).
        "signin_expired": source != "oauth" and _expired_signin(),
    }
    if not token and out["signin_expired"]:
        out["error"] = EXPIRED_MSG
    if not token:
        if external_ignored():
            out["ignored_source"] = _external_source()
        return out
    if source == "oauth":
        login = _load_login() or {}
        out["name"] = login.get("username") or None
        out["can_read_gated"] = True  # granted with the gated-repos scope
        exp = login.get("expires_at")
        out["expires_at"] = exp if isinstance(exp, (int, float)) else None
    if check:
        try:
            who = whoami(token, transport=transport)
        except HfAuthError as exc:
            out["error"] = str(exc)
        else:
            out["name"] = who["name"] or out["name"]
            if source != "oauth":
                out["can_read_gated"] = who["can_read_gated"]
    return out


# ── logging in and out ─────────────────────────────────────────────────────


def save_token(token: str, *, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Checks a pasted `token` with Hugging Face, then keeps it as pos's login
    (replacing a sign-in) and turns external tokens back on."""
    token = token.strip()
    if not token:
        raise HfAuthError("Paste a Hugging Face access token.")
    if len(token) > 512 or any(c.isspace() for c in token):
        raise HfAuthError("That doesn't look like a Hugging Face token.")
    who = whoami(token, transport=transport)
    with _LOCK:
        _write_private(TOKEN_PATH, token + "\n")
        _unlink(LOGIN_PATH)
        _unlink(EXTERNAL_OFF_PATH)
    return who


def forget_token() -> bool:
    """Removes pos's own login (sign-in and pasted token). Returns whether there was one."""
    with _LOCK:
        a = _unlink(LOGIN_PATH)
        b = _unlink(TOKEN_PATH)
    return a or b


def logout() -> str | None:
    """Stops using the current token. pos's own login is deleted; a token from
    HF_TOKEN or the CLI is ignored from now on (its files are left alone).
    Returns the source that was in use."""
    _token, source = find_token(refresh=False)
    if source in ("oauth", "pasted"):
        forget_token()
    elif source in ("env", "hf-cli"):
        set_external_ignored(True)
    return source


def auth_header_for(url: str) -> dict[str, str]:
    """An Authorization header for `url` if it is on huggingface.co and a
    token is available; otherwise none. Never for any other host."""
    try:
        parsed = httpx.URL(url)
    except Exception:
        return {}
    if parsed.scheme != "https" or parsed.host != HF_HOST:
        return {}
    token, _source = find_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


# ── "Sign in with Hugging Face" (OAuth device flow, RFC 8628) ──────────────


@dataclass
class DeviceFlow:
    id: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_in: int
    interval: int
    client_id: str
    device_code: str = field(repr=False)
    state: str = "pending"  # pending | done | denied | expired | cancelled | error
    error: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_code": self.user_code,
            "verification_uri": self.verification_uri,
            "verification_uri_complete": self.verification_uri_complete,
            "expires_in": self.expires_in,
            "state": self.state,
            "error": self.error,
        }


_FLOWS: dict[str, DeviceFlow] = {}


def _hf_link(url: Any, fallback: str) -> str:
    """Only huggingface.co https links are shown to the user."""
    try:
        u = httpx.URL(str(url))
    except Exception:
        return fallback
    return str(u) if u.scheme == "https" and u.host == HF_HOST else fallback


def request_device_code() -> DeviceFlow:
    client_id = oauth_client_id()
    if not client_id:
        raise HfAuthError("Sign in with Hugging Face isn't set up (POS_HF_OAUTH_CLIENT_ID). Paste a token instead.")
    try:
        with _client() as c:
            resp = c.post(DEVICE_URL, data={"client_id": client_id, "scope": OAUTH_SCOPE})
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HfAuthError("Could not reach Hugging Face.") from exc
    if resp.status_code != 200 or not isinstance(data, dict) or not data.get("device_code") or not data.get("user_code"):
        raise HfAuthError(f"Hugging Face could not start the sign-in (HTTP {resp.status_code}).")
    verify = _hf_link(data.get("verification_uri"), f"{HF_URL}/oauth/device")
    return DeviceFlow(
        id=secrets.token_urlsafe(16),
        user_code=str(data["user_code"])[:32],
        verification_uri=verify,
        verification_uri_complete=_hf_link(data.get("verification_uri_complete"), verify),
        expires_in=int(data.get("expires_in") or 900),
        interval=max(1, int(data.get("interval") or 5)),
        client_id=client_id,
        device_code=str(data["device_code"]),
    )


def run_device_flow(flow: DeviceFlow, *, wait: Callable[[float], bool] | None = None) -> None:
    """Polls until the user approves, denies, the code expires, or the flow is
    cancelled; on approval saves the login. `wait(seconds)` returns True to stop."""
    wait = wait or flow.cancel_event.wait
    interval = flow.interval
    deadline = _now() + flow.expires_in
    try:
        while True:
            if wait(interval) or flow.cancel_event.is_set():
                flow.state = "cancelled"
                return
            if _now() >= deadline:
                flow.state, flow.error = "expired", "The code expired. Start again."
                return
            try:
                with _client() as c:
                    resp = c.post(
                        OAUTH_TOKEN_URL,
                        data={"grant_type": DEVICE_GRANT, "device_code": flow.device_code, "client_id": flow.client_id},
                    )
                data = resp.json() if resp.status_code < 500 else None
            except (httpx.HTTPError, ValueError):
                data = None  # transient: keep polling until the deadline
            if not isinstance(data, dict):
                continue
            if data.get("access_token"):
                _finish_device_flow(flow, data)
                return
            err = data.get("error")
            if err == "authorization_pending" or err is None:
                continue
            if err == "slow_down":
                interval += 5
            elif err == "expired_token":
                flow.state, flow.error = "expired", "The code expired. Start again."
                return
            elif err == "access_denied":
                flow.state, flow.error = "denied", "Sign-in was declined on Hugging Face."
                return
            else:
                flow.state, flow.error = "error", f"Hugging Face refused the sign-in ({str(err)[:60]})."
                return
    except Exception as exc:  # never leave a flow stuck in "pending"
        flow.state = "error"
        flow.error = str(exc) if isinstance(exc, HfAuthError) else "Sign-in failed."


def _finish_device_flow(flow: DeviceFlow, data: dict[str, Any]) -> None:
    global _refresh_retry_at
    token = str(data["access_token"])
    who = whoami(token)
    with _LOCK:
        if flow.cancel_event.is_set():  # cancelled while the last poll was in flight
            flow.state = "cancelled"
            return
        _save_login({
            "access_token": token,
            "refresh_token": data.get("refresh_token"),
            "expires_at": int(_now()) + int(data.get("expires_in") or 3600),
            "username": who["name"],
            "client_id": flow.client_id,
        })
        _unlink(TOKEN_PATH)
        _unlink(EXTERNAL_OFF_PATH)
        _refresh_retry_at = 0.0
    flow.state = "done"


def start_device_flow() -> DeviceFlow:
    """Starts a sign-in and polls for it in the background. One at a time."""
    flow = request_device_code()
    with _LOCK:
        for old in _FLOWS.values():
            old.cancel_event.set()
        _FLOWS.clear()
        _FLOWS[flow.id] = flow
    _spawn(flow)
    return flow


def _spawn(flow: DeviceFlow) -> None:
    threading.Thread(target=run_device_flow, args=(flow,), name="hf-device-login", daemon=True).start()


def get_device_flow(flow_id: str) -> DeviceFlow | None:
    return _FLOWS.get(flow_id)


def cancel_device_flow(flow_id: str) -> bool:
    flow = _FLOWS.get(flow_id)
    if flow is None:
        return False
    flow.cancel_event.set()
    if flow.state == "pending":
        flow.state = "cancelled"
    return True
