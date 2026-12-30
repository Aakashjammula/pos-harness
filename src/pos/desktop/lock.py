"""Whether the screen is locked.

Every key and click goes to the lock screen then, while the window list still
names the app behind it: text meant for that app would land in the password
box. So nothing is done, or looked at, while it is locked.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from pos.desktop.atspi import Stopped

_SAVERS = [(f"org.{name}.ScreenSaver", f"/org/{name}/ScreenSaver") for name in ("freedesktop", "gnome", "cinnamon", "mate")]
# Lockers that tell no service. Names as in /proc, which cuts them at 15 letters.
_LOCKERS = frozenset({"swaylock", "hyprlock", "gtklock", "waylock", "i3lock", "slock", "xsecurelock", "physlock"})
_SCAN = 1.0  # seconds between looks for those: reading every process is slow


class Locked(Stopped):
    def __init__(self) -> None:
        Exception.__init__(self, "The screen is locked, so pos stopped. Ask the user to unlock it first.")


class ScreenLock:
    """Asked before every step, so it keeps its connections."""

    def __init__(self) -> None:
        self._buses: dict[str, Any] = {}
        self._scanned, self._running = 0.0, False

    def __call__(self) -> bool:
        return any(self._ask("SESSION", name, path, name, "GetActive") for name, path in _SAVERS) or bool(
            self._ask("SYSTEM", "org.freedesktop.login1", "/org/freedesktop/login1/session/auto",
                      "org.freedesktop.DBus.Properties", "Get", "ss", ("org.freedesktop.login1.Session", "LockedHint"))
        ) or self._locker_runs()

    def _ask(self, bus: str, name: str, path: str, interface: str, method: str, signature: str | None = None,
             body: tuple = ()) -> bool:
        from jeepney import DBusAddress, MessageFlag, MessageType, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        try:
            if bus not in self._buses:
                self._buses[bus] = open_dbus_connection(bus)
            message = new_method_call(DBusAddress(path, name, interface), method, signature, body)
            message.header.flags |= MessageFlag.no_auto_start  # asking must not start one
            reply = self._buses[bus].send_and_get_reply(message, timeout=1)
        except TimeoutError:
            return True  # it is there and says nothing: don't type into what may be a lock screen
        except (OSError, EOFError, KeyError, ValueError):
            self._buses.pop(bus, None)  # no such bus here, or it went away
            return False
        if reply.header.message_type is MessageType.error or not reply.body:
            return False
        value = reply.body[0]
        return bool(value[1] if isinstance(value, tuple) else value)

    def _locker_runs(self) -> bool:
        if time.monotonic() - self._scanned > _SCAN or not self._scanned:
            self._running = False
            for comm in Path("/proc").glob("[0-9]*/comm"):
                try:
                    if comm.read_text().strip() in _LOCKERS:
                        self._running = True
                        break
                except OSError:
                    continue
            self._scanned = time.monotonic()
        return self._running
