"""Which window is where, on KDE.

Wayland tells no program about other windows, but KWin runs small scripts
for the user's own programs. pos needs two answers: which window has the
keyboard, and which one lies under a point. Both keep clicks and keys away
from windows the agent must not touch.
"""

from __future__ import annotations

import json
import os
import random
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pos.desktop.atspi import DesktopError

_SCRIPT = """
function info(w) { return w ? {title: String(w.caption), app: String(w.resourceClass), pid: w.pid,
  origin: [w.clientGeometry.x, w.clientGeometry.y]} : null; }
function shown(w) {
  return !w.minimized && !w.hidden && (w.onAllDesktops || w.desktops.length === 0 ||
    w.desktops.indexOf(workspace.currentDesktop) >= 0);
}
var points = %s, want = %s, out = {at: [], cursor: [workspace.cursorPos.x, workspace.cursorPos.y]};
var stack = workspace.stackingOrder;
if (want) {
  for (var i = stack.length - 1; i >= 0; i--) {
    var w = stack[i];
    if (w.normalWindow && (String(w.resourceClass) + " " + w.caption).toLowerCase().indexOf(want) >= 0) {
      w.minimized = false; workspace.activeWindow = w; break;
    }
  }
}
out.active = info(workspace.activeWindow);
points.forEach(function (p) {
  var found = null;
  for (var i = stack.length - 1; i >= 0 && !found; i--) {
    var g = stack[i].frameGeometry;
    if (shown(stack[i]) && p[0] >= g.x && p[0] < g.x + g.width && p[1] >= g.y && p[1] < g.y + g.height) found = stack[i];
  }
  out.at.push(info(found));
});
out.stack = stack.filter(shown).map(function (w) {
  var g = w.frameGeometry;
  return [String(w.caption), String(w.resourceClass), [g.x, g.y, g.width, g.height], Boolean(w.normalWindow || w.dialog)];
});
callDBus("%s", "/pos", "dev.pos.Desktop", "Answer", JSON.stringify(out));
"""


@dataclass(frozen=True)
class Window:
    title: str
    app: str
    pid: int = 0
    origin: tuple[float, float] = (0, 0)  # of what is inside its frame, on the screen


class KWin:
    def __init__(self) -> None:
        from jeepney.io.blocking import open_dbus_connection

        self._conn = open_dbus_connection("SESSION")
        self.cursor: tuple[float, float] | None = None  # where the mouse was at the last look
        # Every window that shows then, back to front: title, app, place, and whether it hides what is behind it.
        self.stack: list[tuple[str, str, tuple[float, ...], bool]] = []
        self._call("/Scripting", "org.freedesktop.DBus.Peer", "Ping")

    def close(self) -> None:
        self._conn.close()

    def _call(self, path: str, interface: str, method: str, signature: str | None = None, body: tuple = ()) -> Any:
        from jeepney import DBusAddress, MessageType, new_method_call

        reply = self._conn.send_and_get_reply(
            new_method_call(DBusAddress(path, "org.kde.KWin", interface), method, signature, body), timeout=3)
        if reply.header.message_type is MessageType.error:
            raise DesktopError(f"KWin refused {method}.")
        return reply.body

    def look(self, points: list[tuple[float, float]] | None = None, activate: str = "") -> tuple[Window | None, list[Window | None]]:
        """The active window, and the one under each point; `activate` first brings a window forward."""
        from jeepney import HeaderFields, MessageType

        script = _SCRIPT % (json.dumps(points or []), json.dumps(activate.lower()), self._conn.unique_name)
        name = f"pos{random.randrange(1 << 30)}"
        with tempfile.NamedTemporaryFile("w", suffix=".js", dir=os.environ.get("XDG_RUNTIME_DIR"), delete=False) as f:
            f.write(script)
        interface = "org.kde.kwin.Scripting"
        answer = None
        try:
            number = self._call("/Scripting", interface, "loadScript", "ss", (f.name, name))[0]
            # KWin's answer can arrive before the reply to `run`, so send that one without waiting.
            from jeepney import DBusAddress, new_method_call

            self._conn.send_message(new_method_call(
                DBusAddress(f"/Scripting/Script{number}", "org.kde.KWin", "org.kde.kwin.Script"), "run"))
            deadline = time.monotonic() + 2
            while answer is None and time.monotonic() < deadline:
                message = self._conn.receive(timeout=max(0.01, deadline - time.monotonic()))
                if (message.header.message_type is MessageType.method_call
                        and message.header.fields.get(HeaderFields.member) == "Answer"):
                    answer = json.loads(message.body[0])
        except TimeoutError:
            pass
        finally:
            Path(f.name).unlink(missing_ok=True)
            self._call("/Scripting", interface, "unloadScript", "s", (name,))
        if answer is None:
            raise DesktopError("KWin didn't say which window is in front.")

        self.cursor = tuple(answer["cursor"])
        self.stack = [(title, app, tuple(place), solid) for title, app, place, solid in answer["stack"]]

        def window(w: dict | None) -> Window | None:
            return Window(w["title"], w["app"], int(w["pid"] or 0), tuple(w["origin"])) if w else None

        return window(answer["active"]), [window(w) for w in answer["at"]]
