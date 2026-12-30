"""The accessibility bus (AT-SPI): how screen readers see apps on Linux.

The same on KDE, GNOME, X11, Hyprland and the rest, so nothing here depends
on the desktop. Reads are sent in batches: a window has hundreds of parts,
and asking about each in turn would take seconds.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BATCH = 150
CALL_TIMEOUT = 2.0
MAX_NODES = 4000
MAX_CHILDREN = 400
MAX_TEXT = 2000

_ROOT = "/org/a11y/atspi/accessible/root"
_IFACE = "org.a11y.atspi."
_STATES = {
    "active": 1, "checked": 4, "editable": 7, "enabled": 8, "expanded": 10, "focused": 12, "modal": 16,
    "multi_line": 17, "pressed": 20, "selected": 23, "sensitive": 24, "showing": 25,
}
_WINDOWS = {"frame", "dialog", "alert", "window", "file chooser", "color chooser", "font chooser"}
_PRESS = ("press", "click", "activate", "toggle", "jump", "open", "invoke", "select", "check", "uncheck", "doDefault", "showmenu", "show menu")


class DesktopError(Exception):
    """Something the model should be told in words."""


class Stopped(DesktopError):
    def __init__(self) -> None:
        super().__init__("Stopped by the user.")


@dataclass
class App:
    bus: str
    name: str
    pid: int = 0
    process: str = ""


@dataclass
class Node:
    bus: str
    path: str
    role: str = ""
    name: str = ""
    states: frozenset[str] = frozenset()
    interfaces: frozenset[str] = frozenset()
    text: str = ""
    url: str = ""
    parent: Node | None = field(default=None, repr=False)
    children: list[Node] = field(default_factory=list, repr=False)

    @property
    def key(self) -> tuple[str, str]:
        return self.bus, self.path


def _nothing() -> None:
    """The default stop check: never stops."""


class Atspi:
    """A connection to the accessibility bus.

    `check` is called between batches and raises Stopped to end the work.
    """

    def __init__(self) -> None:
        from jeepney.io.blocking import open_dbus_connection

        self.check: Callable[[], None] = _nothing
        self._woken: set[str] = set()
        self._session = open_dbus_connection("SESSION")
        self._conn = open_dbus_connection(self._ask_session("org.a11y.Bus", "GetAddress"))

    # -- switching accessibility on ------------------------------------------

    def _ask_session(self, interface: str, method: str, signature: str | None = None, body: tuple = ()) -> Any:
        from jeepney import DBusAddress, MessageType, new_method_call

        address = DBusAddress("/org/a11y/bus", "org.a11y.Bus", interface)
        reply = self._session.send_and_get_reply(new_method_call(address, method, signature, body), timeout=5)
        if reply.header.message_type is MessageType.error:
            raise DesktopError(f"The desktop's accessibility service refused {method}.")
        return reply.body[0] if reply.body else None

    def enabled(self) -> bool:
        value = self._ask_session("org.freedesktop.DBus.Properties", "Get", "ss", ("org.a11y.Status", "IsEnabled"))
        return bool(value[1])

    def set_enabled(self, on: bool) -> None:
        self._ask_session("org.freedesktop.DBus.Properties", "Set", "ssv", ("org.a11y.Status", "IsEnabled", ("b", on)))

    def close(self) -> None:
        for conn in (self._conn, self._session):
            try:
                conn.close()
            except OSError:
                pass

    # -- calls ----------------------------------------------------------------

    def _many(self, calls: Iterable[tuple[str, str, str, str, str | None, tuple]], timeout: float = CALL_TIMEOUT) -> list[Any]:
        """Each call's reply body, or None where it failed or took too long.

        A call is (bus name, path, interface, method, signature, body).
        """
        from jeepney import DBusAddress, HeaderFields, MessageType, new_method_call

        calls = list(calls)
        out: list[Any] = [None] * len(calls)
        for start in range(0, len(calls), BATCH):
            self.check()
            waiting: dict[int, int] = {}
            for i, (bus, path, interface, method, signature, body) in enumerate(calls[start : start + BATCH], start):
                serial = next(self._conn.outgoing_serial)
                message = new_method_call(DBusAddress(path, bus, interface), method, signature, body)
                self._conn.send_message(message, serial=serial)
                waiting[serial] = i
            deadline = time.monotonic() + timeout
            while waiting:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                try:
                    # Short waits, so Stop is noticed while an app is slow.
                    reply = self._conn.receive(timeout=min(left, 0.1))
                except TimeoutError:
                    self.check()
                    continue
                i = waiting.pop(reply.header.fields.get(HeaderFields.reply_serial, -1), None)
                if i is not None and reply.header.message_type is MessageType.method_return:
                    out[i] = reply.body
        return out

    def _call(self, node: Node, interface: str, method: str, signature: str | None = None, body: tuple = (),
              timeout: float = CALL_TIMEOUT) -> Any:
        return self._many([(node.bus, node.path, _IFACE + interface, method, signature, body)], timeout)[0]

    @staticmethod
    def _prop(node: Node, interface: str, name: str) -> tuple:
        return node.bus, node.path, "org.freedesktop.DBus.Properties", "Get", "ss", (_IFACE + interface, name)

    # -- reading ----------------------------------------------------------------

    def apps(self) -> list[App]:
        """The running programs that answer on the accessibility bus."""
        registry = Node("org.a11y.atspi.Registry", _ROOT)
        reply = self._call(registry, "Accessible", "GetChildren")
        if reply is None:
            raise DesktopError("The desktop's accessibility service is not answering.")
        roots = [Node(bus, path) for bus, path in reply[0]]
        names = self._many([self._prop(r, "Accessible", "Name") for r in roots])
        pids = self._many([("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                            "GetConnectionUnixProcessID", "s", (r.bus,)) for r in roots])
        found = []
        for root, name, pid in zip(roots, names, pids, strict=True):
            if name is None:
                continue
            number = int(pid[0]) if pid else 0
            found.append(App(root.bus, str(name[0][1]), number, _process_name(number)))
        return found

    def windows(self, app: App) -> list[Node]:
        """An app's visible windows, dialogs first, then the active one."""
        reply = self._call(Node(app.bus, _ROOT), "Accessible", "GetChildren")
        nodes = [Node(bus, path) for bus, path in reply[0]] if reply else []
        self._describe(nodes)
        shown = [n for n in nodes if "showing" in n.states and (n.role in _WINDOWS or n.name)]
        return sorted(shown, key=lambda n: ("modal" not in n.states and n.role not in ("dialog", "alert"),
                                            "active" not in n.states))

    def fill(self, window: Node, skip: Callable[[Node], bool] = lambda _n: False) -> bool:
        """Reads everything visible under `window`; False when it was cut short.

        `skip` says which parts to leave out, with all they contain.
        """
        self._wake(window)
        level, total = [window], 1
        while level:
            replies = self._many([(n.bus, n.path, _IFACE + "Accessible", "GetChildren", None, ()) for n in level])
            children: list[Node] = []
            for node, reply in zip(level, replies, strict=True):
                for bus, path in (reply[0] if reply else [])[:MAX_CHILDREN]:
                    if not path.endswith("/null"):
                        children.append(Node(bus, path, parent=node))
            complete = total + len(children) <= MAX_NODES
            children = children[: MAX_NODES - total]
            self._describe(children)
            level = [n for n in children if "showing" in n.states and not skip(n)]
            for node in level:
                assert node.parent is not None
                node.parent.children.append(node)
            total += len(children)
            if not complete:
                return False
        return True

    def _wake(self, window: Node) -> None:
        """Chromium, and the apps built on it, show an empty window until
        asked something only a screen reader asks. Once for each app."""
        if window.bus in self._woken:
            return
        self._woken.add(window.bus)
        self._call(window, "Accessible", "GetAttributes")
        for tries in range(12):
            reply = self._call(window, "Accessible", "GetChildren")
            if reply is None or reply[0]:
                if tries:  # it was asleep: the page comes a little after the window
                    time.sleep(0.6)
                return
            time.sleep(0.1)

    def _describe(self, nodes: list[Node]) -> None:
        """Fills in role, name, states, interfaces, and text where there is any."""
        accessible = _IFACE + "Accessible"
        calls: list[tuple] = []
        for n in nodes:
            calls += [
                (n.bus, n.path, accessible, "GetRoleName", None, ()),
                self._prop(n, "Accessible", "Name"),
                (n.bus, n.path, accessible, "GetState", None, ()),
                (n.bus, n.path, accessible, "GetInterfaces", None, ()),
            ]
        replies = self._many(calls)
        for i, n in enumerate(nodes):
            role, name, state, interfaces = replies[4 * i : 4 * i + 4]
            n.role = str(role[0]).lower() if role else ""
            n.name = str(name[0][1]) if name else ""
            n.states = _states(state[0]) if state else frozenset()
            n.interfaces = frozenset(str(s).rsplit(".", 1)[-1] for s in interfaces[0]) if interfaces else frozenset()
        # A password's characters are never asked for.
        texts = [n for n in nodes if "Text" in n.interfaces and "showing" in n.states and "password" not in n.role]
        for n, reply in zip(texts, self._many([(n.bus, n.path, _IFACE + "Text", "GetText", "ii", (0, MAX_TEXT))
                                               for n in texts]), strict=True):
            n.text = str(reply[0]) if reply else ""
        pages = [n for n in nodes if "Document" in n.interfaces]
        for key in ("DocURL", "URL"):
            left = [n for n in pages if not n.url]
            replies = self._many([(n.bus, n.path, _IFACE + "Document", "GetAttributeValue", "s", (key,)) for n in left])
            for n, reply in zip(left, replies, strict=True):
                n.url = str(reply[0]) if reply else ""

    def refresh(self, node: Node) -> Node | None:
        """The control as it is right now, or None when it is gone."""
        now = Node(node.bus, node.path, parent=node.parent)
        self._describe([now])
        return now if now.role else None

    def places(self, nodes: list[Node], in_window: bool) -> list[tuple[int, int, int, int] | None]:
        """Where each part is (x, y, width, height), from the window's corner or the screen's."""
        replies = self._many([(n.bus, n.path, _IFACE + "Component", "GetExtents", "u", (int(in_window),)) for n in nodes])
        return [tuple(r[0]) if r and r[0][2] > 0 and r[0][3] > 0 else None for r in replies]

    def at(self, app: App, x: float, y: float) -> Node | None:
        """The deepest part at a place inside the app's front window."""
        node = next(iter(self.windows(app)), None)
        if node is not None:
            self._wake(node)
        for _ in range(12):
            if node is None or "Component" not in node.interfaces:
                break
            reply = self._call(node, "Component", "GetAccessibleAtPoint", "iiu", (int(x), int(y), 1), timeout=0.3)
            if not reply or reply[0][1].endswith("/null") or reply[0] == node.key:
                break
            inner = Node(*reply[0], parent=node)
            self._describe([inner])
            node = inner
        return node

    def menu_items(self, node: Node) -> list[Node]:
        """What a menu holds, open or not; empty for anything else.

        Qt apps keep a closed menu's items readable and usable, while opening
        one this way does nothing on Wayland.
        """
        if node.role not in ("menu", "menu item"):
            return []
        for _ in range(2):  # the items, or a popup that holds them
            reply = self._call(node, "Accessible", "GetChildren")
            children = [Node(bus, path, parent=node) for bus, path in (reply[0] if reply else [])[:MAX_CHILDREN]]
            self._describe(children)
            popup = next((c for c in children if c.role in ("popup menu", "menu") and not c.name), None)
            if popup is None:
                return [c for c in children if "menu item" in c.role and c.name]
            node = popup
        return []

    # -- acting -----------------------------------------------------------------

    def press(self, node: Node) -> bool:
        """Presses a control. False when it offers no way to."""
        index = self._press_action(node)
        if index is not None:
            self.check()
            # No reply in time isn't a failure: an app that opens a dialog may
            # answer only once the dialog closes. What changed on screen tells.
            self._call(node, "Action", "DoAction", "i", (index,), timeout=0.5)
            return True
        parent = node.parent
        if parent is not None and "Selection" in parent.interfaces:
            place = self._call(node, "Accessible", "GetIndexInParent")
            if place and place[0] >= 0:
                done = self._call(parent, "Selection", "SelectChild", "i", (place[0],))
                return bool(done and done[0])
        return False

    def _press_action(self, node: Node) -> int | None:
        if "Action" not in node.interfaces:
            return None
        count = self._many([self._prop(node, "Action", "NActions")])[0]
        total = min(int(count[0][1]) if count else 0, 10)
        names = self._many([(node.bus, node.path, _IFACE + "Action", "GetName", "i", (i,)) for i in range(total)])
        known = {str(n[0]).lower(): i for i, n in reversed(list(enumerate(names))) if n}
        for wanted in _PRESS:
            if wanted.lower() in known:
                return known[wanted.lower()]
        return None

    def focus(self, node: Node) -> None:
        """Asks the app to give a control the keyboard. Whether it did shows in its states."""
        self._call(node, "Component", "GrabFocus")

    def length(self, node: Node) -> int:
        reply = self._many([self._prop(node, "Text", "CharacterCount")])[0]
        return int(reply[0][1]) if reply else 0

    def set_text(self, node: Node, text: str) -> bool:
        self.check()
        reply = self._call(node, "EditableText", "SetTextContents", "s", (text,))
        return bool(reply and reply[0])

    def insert_text(self, node: Node, position: int, text: str) -> bool:
        self.check()
        reply = self._call(node, "EditableText", "InsertText", "isi", (position, text, len(text)))
        return bool(reply and reply[0])


def _states(words: list[int]) -> frozenset[str]:
    bits = sum(int(w) << (32 * i) for i, w in enumerate(words))
    return frozenset(name for name, bit in _STATES.items() if bits >> bit & 1)


def _process_name(pid: int) -> str:
    """What the program really is: an app picks its own accessibility name."""
    if not pid:
        return ""
    try:
        return Path(os.readlink(f"/proc/{pid}/exe")).name
    except OSError:
        try:
            return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
        except OSError:
            return ""
