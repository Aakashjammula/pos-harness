"""The `pos` command: runs the server and opens the app.

Packaged, there is one process on one port -- FastAPI serves both the API
and the built UI. Running the two dev servers separately (`npm run dev`
plus uvicorn) still works and is unaffected by anything here.
"""

from __future__ import annotations

import argparse
import os
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

LLAMA_CPP_URL = "http://127.0.0.1:8080/v1"
LMSTUDIO_URL = "http://127.0.0.1:1234/v1"
LOCAL_SERVERS: tuple[tuple[str, str], ...] = (
    ("LM Studio", LMSTUDIO_URL),
    ("llama.cpp", LLAMA_CPP_URL),
)


def _probe_local_server(base_url: str, timeout: float = 0.4) -> bool:
    """Returns True if an OpenAI-compatible server is responding at `base_url`."""
    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 -- local probe
            return 200 <= resp.status < 500
    except urllib.error.HTTPError as e:
        # 401/403 means a server is listening with an API key; 503 means llama.cpp is loading a model.
        return e.code in (401, 403, 503)
    except (OSError, ValueError):
        return False


def _is_pos_repo(cwd: Path) -> bool:
    import re

    pyproject = cwd / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        text = pyproject.read_text(encoding="utf-8", errors="ignore")[:2048]
        return bool(re.search(r'^\s*name\s*=\s*["\']pos-harness["\']', text, re.MULTILINE))
    except OSError:
        return False


def _dotenv_merged(cwd: Path | None = None) -> dict[str, str | None]:
    """Reads `~/.config/pos/.env` and (only inside the pos-harness repo) cwd `.env` without mutating `os.environ`."""
    from dotenv import dotenv_values

    base = cwd or Path.cwd()
    global_env = Path.home() / ".config" / "pos" / ".env"
    local_env = base / ".env"
    merged: dict[str, str | None] = {}
    if _is_pos_repo(base) and local_env.is_file():
        merged.update(dotenv_values(local_env))
    if global_env.is_file():
        merged.update({k: v for k, v in dotenv_values(global_env).items() if v is not None})
    return merged


def _resolve_local_url(
    args: argparse.Namespace,
    env: dict[str, str] | None = None,
    file_env: dict[str, str | None] | None = None,
    probe=_probe_local_server,
) -> tuple[str | None, str | None]:
    """Determines an override for `LMSTUDIO_BASE_URL` from CLI flags or auto-detection."""
    if args.url:
        return args.url.strip(), "from --url"
    if args.llama:
        return LLAMA_CPP_URL, "llama.cpp (--llama)"
    if args.lmstudio:
        return LMSTUDIO_URL, "LM Studio (--lmstudio)"

    cur_env = os.environ if env is None else env
    # Explicit shell env var wins without probing.
    if cur_env.get("LMSTUDIO_BASE_URL"):
        return None, None

    cfg = _dotenv_merged() if file_env is None else file_env
    has_cloud = bool(
        cur_env.get("OPENAI_API_KEY")
        or cfg.get("OPENAI_API_KEY")
        or (
            (cur_env.get("AZURE_OPENAI_API_KEY") or cfg.get("AZURE_OPENAI_API_KEY"))
            and (cur_env.get("AZURE_OPENAI_ENDPOINT") or cfg.get("AZURE_OPENAI_ENDPOINT"))
        )
    )
    configured_local = cfg.get("LMSTUDIO_BASE_URL")
    if has_cloud and not configured_local:
        return None, None

    if configured_local and probe(configured_local):
        return None, None

    for label, url in LOCAL_SERVERS:
        if probe(url):
            return url, f"auto-detected {label}"
    return None, None


def _password() -> None:
    """`pos password`: sets the sign-in password (`--clear` removes it)."""
    import getpass
    import sys

    from pos import password

    if "--clear" in sys.argv[2:]:
        password.clear()
        print("Password removed. Other browsers sign in with the link from `pos link`.")
        return
    first = getpass.getpass(f"New pos password (at least {password.MIN_LENGTH} characters): ")
    if getpass.getpass("Again: ") != first:
        sys.exit("The passwords don't match; nothing changed.")
    try:
        password.set_password(first)
    except ValueError as e:
        sys.exit(str(e))
    print("Password set. Any browser can now sign in at http://127.0.0.1:8000/login")


def _link() -> None:
    """`pos link`: prints the sign-in link for this install."""
    import sys

    from pos import http_headers

    port = sys.argv[2] if len(sys.argv) > 2 else "8000"
    print(http_headers.startup_link(port=port))


def _autostart() -> None:
    """`pos autostart`: starts pos at sign-in (`--off` stops that). See autostart.py."""
    import sys

    from pos import autostart

    autostart.main(sys.argv[2:])


def _ask_pos(port: int, path: str) -> dict:
    """Asks the pos running on this computer to do something; exits with the reason when it can't."""
    import json
    import sys

    from pos import http_headers

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=b"{}",
        headers={"Content-Type": "application/json", "Cookie": f"{http_headers.COOKIE}={http_headers.api_token()}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:  # noqa: S310 -- this computer's own pos
            return json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("detail")
        except (ValueError, AttributeError):
            detail = None
        sys.exit(str(detail or f"pos refused (HTTP {e.code})."))
    except (OSError, ValueError):
        sys.exit(f"pos isn't running on port {port}. Start it with `pos`, then try again.")


def _stop() -> None:
    """`pos stop`: ends every reply that is running. Made to be put on a keyboard shortcut."""
    import sys

    parser = argparse.ArgumentParser(prog="pos stop", description="Stop whatever pos is doing. pos itself keeps running.")
    parser.add_argument("--port", type=int, default=8000, help="the port pos runs on (default: 8000)")
    count = _ask_pos(parser.parse_args(sys.argv[2:]).port, "/chat/stop-all").get("stopped", 0)
    print(f"Stopped {count} repl{'y' if count == 1 else 'ies'}." if count else "Nothing was running.")


def _bubble() -> None:
    """`pos bubble`: opens the small window that floats over other apps (`--stop` closes it)."""
    import sys

    parser = argparse.ArgumentParser(prog="pos bubble", description="Open pos's floating window. pos must be running.")
    parser.add_argument("--port", type=int, default=8000, help="the port pos runs on (default: 8000)")
    parser.add_argument("--stop", action="store_true", help="close it")
    args = parser.parse_args(sys.argv[2:])
    answer = _ask_pos(args.port, f"/bubble/{'stop' if args.stop else 'start'}")
    if args.stop:
        print("Bubble closed." if answer.get("stopped") else "The bubble wasn't open.")
        return
    print("The bubble is open. It closes when pos stops, or with `pos bubble --stop`.")
    if not answer.get("desktop_control"):
        print("Desktop control is off: switch it on in Settings → Plugins → desktop to let pos use your apps.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pos",
        description="Run the pos agent locally.",
        epilog=(
            "Also: `pos password` sets a sign-in password for other browsers; `pos link` prints the sign-in link; "
            "`pos autostart [--off|--print]` starts pos when you sign in, so scheduled tasks run; "
            "`pos bubble [--stop]` opens a small window that floats over your other apps; "
            "`pos stop` stops whatever pos is doing."
        ),
    )
    parser.add_argument(
        "folder",
        nargs="?",
        help="project folder to open (default: current directory)",
    )
    parser.add_argument("--port", type=int, default=8000, help="port to serve on (default: 8000)")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to bind (default: 127.0.0.1 -- this machine only)",
    )
    parser.add_argument("--no-browser", action="store_true", help="don't open a browser")
    parser.add_argument("-m", "--model", help="default model spec (e.g. llamacpp:qwen4-35b-a3b, openai:gpt-5)")
    server = parser.add_mutually_exclusive_group()
    server.add_argument(
        "--llama",
        action="store_true",
        help=f"use llama.cpp server ({LLAMA_CPP_URL})",
    )
    server.add_argument(
        "--lmstudio",
        action="store_true",
        help=f"use LM Studio server ({LMSTUDIO_URL})",
    )
    server.add_argument(
        "--url",
        help="OpenAI-compatible local server base URL (e.g. http://127.0.0.1:8080/v1)",
    )
    parser.add_argument(
        "-p",
        "--prompt",
        help="run headlessly with one prompt (no web UI); also reads piped stdin",
    )
    parser.add_argument(
        "--output-format",
        choices=("text", "json", "stream-json"),
        default="text",
        help="output format for headless mode (-p)",
    )
    from pos import modes

    parser.add_argument(
        "--permission-mode",
        "--mode",
        dest="permission_mode",
        choices=(*modes.MODES, "manual", "full"),
        default=None,
        help="permission mode for headless mode, as in Claude Code (default: permissions.defaultMode, else default)",
    )
    parser.add_argument("--allowedTools", "--allowed-tools", dest="allowed_tools", nargs="+", action="extend",
                        default=[], help='rules that run without asking, e.g. "Bash(git log *)" Edit')
    parser.add_argument("--disallowedTools", "--disallowed-tools", dest="disallowed_tools", nargs="+",
                        action="extend", default=[], help='rules that are refused, e.g. "Bash(git push *)"')
    parser.add_argument("--dangerously-skip-permissions", dest="skip_permissions", action="store_true",
                        help="same as --permission-mode bypassPermissions")
    parser.add_argument(
        "--sandbox-level",
        # config.SANDBOX_LEVELS, spelled out: config isn't imported this early.
        choices=("on", "off", "strict", "local", "packages", "network"),
        default=None,
        help="shell sandbox for headless mode: on or off (default: POS_SANDBOX, then sandbox.enabled in "
        "settings, else off); strict/local/packages/network are older names for on",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=25,
        help="maximum agent turns in headless mode (default: 25)",
    )
    parser.add_argument(
        "--resume",
        default=None,
        help="resume an existing thread_id in headless mode",
    )
    return parser


def main() -> None:
    """Starts the server and opens a browser at it."""
    import sys

    commands = {"password": _password, "link": _link, "autostart": _autostart, "bubble": _bubble, "stop": _stop}
    if len(sys.argv) > 1 and sys.argv[1] in commands:
        commands[sys.argv[1]]()
        return
    parser = _build_parser()
    args = parser.parse_args()

    if args.folder:
        folder_path = Path(args.folder).expanduser().resolve()
        if not folder_path.is_dir():
            sys.exit(f"Not a directory: {folder_path}")
        os.environ["POS_ROOT_DIR"] = str(folder_path)
    elif not os.environ.get("POS_ROOT_DIR"):
        os.environ["POS_ROOT_DIR"] = str(Path.cwd().resolve())

    if args.model:
        os.environ["POS_MODEL"] = args.model.strip()

    local_url, reason = _resolve_local_url(args)
    if local_url:
        os.environ["LMSTUDIO_BASE_URL"] = local_url
        if not args.prompt:
            print(f"Using local server: {local_url} ({reason})")

    if args.prompt is not None:
        from pos import headless

        sys.exit(headless.main_from_args(args))

    from pos import http_headers

    url = f"http://{args.host}:{args.port}"
    # With the API token, so this browser is signed in even if another got
    # there first (see http_headers).
    link = http_headers.startup_link(args.host, args.port)
    if not args.no_browser:
        # A timer, not a call: uvicorn.run blocks, so the browser has to be
        # opened from a thread, and a moment's delay lets the server bind
        # before the first request arrives.
        threading.Timer(1.0, webbrowser.open, args=(link,)).start()

    # The rest of pos reads its port from here: the sign-in link, OAuth
    # callbacks, and the shell sandbox, which keeps this port closed.
    os.environ["POS_PORT"] = str(args.port)
    print(f"pos is running at {url}\nOpen it in another browser with {link}")
    uvicorn.run("pos.app:app", host=args.host, port=args.port, log_level="info")
