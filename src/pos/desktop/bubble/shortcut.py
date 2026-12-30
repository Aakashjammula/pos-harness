"""Meta+Shift+Backspace stops pos from anywhere, on KDE, while the bubble is open.

Not Esc by itself: taking that key would take it from every app, and seeing
every key to notice it would show pos all that is typed. KDE accepts a
shortcut that something else has and then never reports it, so pos asks
first whether it is free. Elsewhere `pos stop` can be put on one by hand.
"""

from __future__ import annotations

import atexit
import threading
from collections.abc import Callable
from typing import Any

_META, _SHIFT, _BACKSPACE = 0x10000000, 0x02000000, 0x01000003  # as Qt numbers them
CHOICES = (("Meta+Shift+Backspace", _META | _SHIFT | _BACKSPACE), ("Meta+Backspace", _META | _BACKSPACE))
_ACTION = ["pos-bubble", "stop", "pos", "Stop pos"]
_USE_THESE = 2 | 4  # active now; not whatever was saved before


class StopShortcut:
    def __init__(self, pressed: Callable[[], None]) -> None:
        self._pressed = pressed
        self._conn: Any = None
        self._closed = False
        self.keys = ""  # the ones that work, for people

    def open(self) -> bool:
        from jeepney import MatchRule
        from jeepney.bus_messages import message_bus
        from jeepney.io.blocking import open_dbus_connection

        try:
            self._conn = open_dbus_connection("SESSION")
            free = next(((name, keys) for name, keys in CHOICES if not self._call("getGlobalShortcutsByKey", "i", (keys,))[0]), None)
            if free is None:
                self.close()
                return False
            self.keys, keys = free
            self._call("doRegister", "as", (_ACTION,))
            self._call("setShortcutKeys", "asa(ai)u", (_ACTION, [([keys, 0, 0, 0],)], _USE_THESE))
            rule = MatchRule(type="signal", interface="org.kde.kglobalaccel.Component", member="globalShortcutPressed")
            self._conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=3)
        except Exception:  # noqa: BLE001 -- not KDE, or a KDE that answers otherwise: only a convenience
            self.keys = ""
            self.close()
            return False
        atexit.register(self.close)
        threading.Thread(target=self._listen, daemon=True).start()
        return True

    def _call(self, method: str, signature: str, body: tuple) -> tuple:
        from jeepney import DBusAddress, MessageFlag, MessageType, new_method_call

        message = new_method_call(DBusAddress("/kglobalaccel", "org.kde.kglobalaccel", "org.kde.KGlobalAccel"), method, signature, body)
        message.header.flags |= MessageFlag.no_auto_start
        reply = self._conn.send_and_get_reply(message, timeout=3)
        if reply.header.message_type is MessageType.error:
            raise OSError(method)
        return reply.body

    def _listen(self) -> None:
        from jeepney import HeaderFields, MessageType

        while not self._closed:
            try:
                message = self._conn.receive(timeout=1)
            except TimeoutError:
                continue
            except Exception:  # noqa: BLE001 -- closed
                return
            fields = message.header.fields
            if (message.header.message_type is MessageType.signal and fields.get(HeaderFields.member) == "globalShortcutPressed"
                    and tuple(message.body[:2]) == (_ACTION[0], _ACTION[1])):
                self._pressed()

    def close(self) -> None:
        """Gives the keys back."""
        atexit.unregister(self.close)
        self._closed = True
        conn, self._conn = self._conn, None
        if conn is None:
            return
        conn.close()
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        try:  # on a connection of its own: the listener may be reading the other
            with open_dbus_connection("SESSION") as own:
                own.send_and_get_reply(new_method_call(
                    DBusAddress("/kglobalaccel", "org.kde.kglobalaccel", "org.kde.KGlobalAccel"), "unregister", "ss", tuple(_ACTION[:2])), timeout=2)
        except Exception:  # noqa: BLE001 -- closing down
            pass
