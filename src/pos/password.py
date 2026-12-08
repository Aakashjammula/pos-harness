"""An optional sign-in password, so any browser can get the API token.

The token (http_headers) reaches the first browser to load the page, or one
opened with the startup link. That assumes a single browser: open pos in
VS Code's browser first and Edge is locked out. With a password set, any
browser signs in by typing it once.

The agent must not be able to sign in, so:
- the hash lives in pos's data folder, which the shell sandbox hides and
  the file tools refuse;
- it is set only from a terminal (`pos password`), never over HTTP, so
  nothing the agent sends to the server can set or change it;
- wrong guesses are rate-limited, so it can't be guessed through curl.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from pathlib import Path

MIN_LENGTH = 8
# scrypt's recommended interactive parameters: ~50 ms and 16 MB per check.
_N, _R, _P = 2**14, 8, 1
# Wrong guesses allowed per window, across all clients: everyone is local.
_MAX_FAILURES = 5
_WINDOW = 60.0

_failures: list[float] = []
_lock = threading.Lock()


def _path() -> Path:
    from pos import db

    return Path(db.DB_DIR) / "password"


def _hash(password: str, salt: bytes, n: int = _N, r: int = _R, p: int = _P) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)


def is_set() -> bool:
    """Whether a password has been set."""
    return _path().is_file()


def set_password(password: str) -> None:
    """Stores the password's hash, owner-only.

    Raises:
        ValueError: The password is shorter than MIN_LENGTH.
    """
    if len(password) < MIN_LENGTH:
        raise ValueError(f"The password must be at least {MIN_LENGTH} characters.")
    salt = secrets.token_bytes(16)
    line = f"scrypt${_N}${_R}${_P}${salt.hex()}${_hash(password, salt).hex()}"
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(line)


def clear() -> None:
    """Removes the password; sign-in goes back to the startup link."""
    _path().unlink(missing_ok=True)


def check(password: str) -> bool:
    """Whether `password` is the one set. False when none is set."""
    try:
        scheme, n, r, p, salt, digest = _path().read_text(encoding="utf-8").strip().split("$")
    except (OSError, ValueError):
        return False
    if scheme != "scrypt":
        return False
    return hmac.compare_digest(_hash(password, bytes.fromhex(salt), int(n), int(r), int(p)), bytes.fromhex(digest))


def retry_after() -> int:
    """Seconds until another guess is allowed; 0 if one is now."""
    now = time.monotonic()
    with _lock:
        _failures[:] = [t for t in _failures if now - t < _WINDOW]
        if len(_failures) < _MAX_FAILURES:
            return 0
        return max(1, int(_WINDOW - (now - _failures[0])) + 1)


def attempt(password: str) -> bool:
    """Checks a sign-in, counting it against the limit if wrong."""
    if retry_after():
        return False
    ok = check(password)
    if not ok:
        with _lock:
            _failures.append(time.monotonic())
    return ok


def reset_limit() -> None:
    """Forgets past wrong guesses (tests)."""
    with _lock:
        _failures.clear()
