"""The `pos` command: runs the server and opens the app.

Packaged, there is one process on one port -- FastAPI serves both the API
and the built UI. Running the two dev servers separately (`npm run dev`
plus uvicorn) still works and is unaffected by anything here.
"""

from __future__ import annotations

import argparse
import os
import threading
import webbrowser

import uvicorn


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


def main() -> None:
    """Starts the server and opens a browser at it."""
    import sys

    commands = {"password": _password, "link": _link, "autostart": _autostart}
    if len(sys.argv) > 1 and sys.argv[1] in commands:
        commands[sys.argv[1]]()
        return
    parser = argparse.ArgumentParser(
        prog="pos",
        description="Run the pos agent locally.",
        epilog=(
            "Also: `pos password` sets a sign-in password for other browsers; `pos link` prints the sign-in link; "
            "`pos autostart [--off|--print]` starts pos when you sign in, so scheduled tasks run."
        ),
    )
    parser.add_argument("--port", type=int, default=8000, help="port to serve on (default: 8000)")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to bind (default: 127.0.0.1 -- this machine only)",
    )
    parser.add_argument("--no-browser", action="store_true", help="don't open a browser")
    args = parser.parse_args()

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
