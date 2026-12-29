"""Reading an app as a short numbered list, and acting on one entry of it.

    Window: note.txt - KWrite   App: kwrite
    [e1 menu item "File"]
    [e2 text "note.txt" value="Dear team"]
    [e3 button "Save"] (disabled)

A control keeps its number for as long as it exists. Before acting, the
control is read again: it must still be there, still have the label the
list showed, and the caller's words for it must contain that whole label
(see guard.py for why).
"""

from __future__ import annotations

import html
import re
import time
import unicodedata
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from pos.desktop import guard
from pos.desktop.options import Options
from pos.desktop.atspi import App, DesktopError, Node

MAX_CONTROLS = 150
MAX_CHARS = 6_000  # about 1,500 tokens
CHANGE_CHARS = 2_000
NAME_CHARS = 60
VALUE_CHARS = 60
LONG_VALUE_CHARS = 300  # a document or a multi-line box
MAX_REFS = 5_000
SETTLE = (0.05, 0.1, 0.15, 0.25)  # seconds between looks for a change

_CONTROLS = {
    "button", "push button", "toggle button", "check box", "radio button", "menu item", "check menu item",
    "radio menu item", "menu", "entry", "password text", "combo box", "list item", "link", "page tab", "tree item",
    "table cell", "slider", "spin button", "switch", "icon", "push button menu", "toggle switch", "terminal",
    "column header", "table column header",
}
_READABLE = {
    "label", "text", "static", "text leaf", "paragraph", "heading", "status bar", "notification", "tool tip",
    "caption", "document text", "block quote", "description value",
}
_SHORT = {"push button": "button", "push button menu": "button", "password text": "password", "check menu item": "menu item",
          "radio menu item": "menu item", "document text": "text", "toggle switch": "switch"}
_BROWSERS = ("firefox", "chrom", "brave", "edge", "opera", "vivaldi", "librewolf", "zen", "epiphany", "falkon")


def clean(text: str, limit: int = 0) -> str:
    """One line of plain text: labels can carry markup and object marks."""
    text = html.unescape(re.sub(r"</?[a-zA-Z][^<>]{0,60}>", "", text)).replace("\ufffc", " ").replace('"', "'")
    text = "".join("" if unicodedata.category(c) == "Cf" else c if c.isprintable() else " " for c in text)
    text = " ".join(text.split())
    return text[:limit].rstrip() + guard.CUT if limit and len(text) > limit else text


def _value(node: Node) -> str:
    """What a field holds. Line breaks show as \\n: with the lines joined, a
    model thought its text had gone wrong and typed everything again."""
    if "multi_line" not in node.states:
        return clean(node.text, VALUE_CHARS)
    return clean(node.text.strip("\n").replace("\n", " \\n "), LONG_VALUE_CHARS).replace(" \\n ", "\\n")


def _words(text: str) -> str:
    return " ".join(clean(text).lower().split())


def label(node: Node) -> str:
    """The control's name as the list shows it; every rule judges this text."""
    name = clean(node.name, NAME_CHARS)
    if node.role == "terminal":  # an app with a built-in terminal, like Kate
        return f"terminal {name}".strip()
    if "password" in node.role:
        return f"password {name}".strip()
    return name or guard.UNNAMED


def is_control(node: Node) -> bool:
    return node.role in _CONTROLS or "editable" in node.states and "EditableText" in node.interfaces


def is_password(node: Node) -> bool:
    return "password" in node.role


def is_pos_title(title: str) -> bool:
    return bool(re.fullmatch(r"POS( [-—–] .*)?", clean(title)))


class Desktop:
    """The user's desktop, through `bus` (atspi.Atspi, or a fake in tests)."""

    def __init__(self, bus: Any, blocked: set[tuple[str, int]] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.bus = bus
        self.blocked = blocked or set()
        self._sleep = sleep
        self._refs: dict[tuple[str, str], str] = {}
        self._shown: dict[str, tuple[Node, App, str]] = {}  # ref -> the control, its app, the label shown
        self._count = 0
        self.options = Options()
        # Types with the keyboard into a control that has it: hands.py, for apps that take no text by name.
        self.typist: Callable[[App, str, Callable[[], bool], list[tuple[str, str]]], None] | None = None

    # -- finding apps -------------------------------------------------------

    def _apps(self) -> list[App]:
        only = self.options.only_app.lower()
        return [a for a in self.bus.apps() if not guard.is_blocked(a.name, a.process)
                and (not only or only in a.name.lower() or only in a.process.lower())]

    @staticmethod
    def _id(app: App) -> str:
        return clean(app.name) or app.process or "app"

    def windows(self) -> str:
        lines = []
        for app in self._apps():
            for window in self.bus.windows(app):
                if self._is_pos(window):
                    continue
                active = " (active)" if "active" in window.states else ""
                lines.append(f'{self._id(app)}: "{clean(window.name, 100)}"{active}')
        if not lines:
            return "No open windows can be read. An app may need a restart to become readable."
        return "Open windows, as app: title\n" + "\n".join(lines)

    def _find(self, name: str) -> list[App]:
        wanted = _words(name)
        apps = self._apps()
        exact = [a for a in apps if wanted in (_words(a.name), a.process.lower())]
        found = exact or [a for a in apps if wanted and (wanted in _words(a.name) or wanted in a.process.lower())]
        if not found:
            if guard.is_blocked(name):
                raise DesktopError(f"{name} is off limits: a password manager, a permission dialog, or an app the user keeps private.")
            if self.options.only_app:
                raise DesktopError(f"The user shares only {self.options.only_app} with pos, and nothing else by that name is open.")
            names = list(dict.fromkeys(self._id(a) for a in apps if self.bus.windows(a)))[:12]
            raise DesktopError(f"No app called {name!r} is open and readable. {f'Open: {", ".join(names)}.' if names else 'None is.'} "
                               "A browser that was open before pos must be opened again to be readable; until then use it by sight.")
        return found

    # -- pos itself -----------------------------------------------------------

    def _is_pos(self, node: Node) -> bool:
        """pos's own page: an agent that could use it could approve itself. Also a page the user keeps private."""
        if node.role in ("frame", "window", "dialog") and guard.is_private(node.name) or node.role.startswith("document") and guard.is_private(node.name):
            return True
        if node.url:
            parts = urlsplit(node.url)
            try:
                port = parts.port or (443 if parts.scheme == "https" else 80)
            except ValueError:
                return True
            if ((parts.hostname or "").rstrip(".").lower(), port) in self.blocked:
                return True
        # A page whose address isn't given, or pos under another address.
        return bool(node.role.startswith("document") and clean(node.name) == "POS"
                    or node.role in ("frame", "window") and is_pos_title(node.name))

    # -- reading ----------------------------------------------------------------

    def _read(self, app: App) -> tuple[list[tuple[Node, list[Node]]], bool]:
        """Each window with its visible parts in reading order."""
        out, complete = [], True
        for window in self.bus.windows(app):
            if self._is_pos(window):
                continue
            complete = self.bus.fill(window, self._is_pos) and complete
            parts: list[Node] = []
            stack = list(reversed(window.children))
            while stack:
                node = stack.pop()
                parts.append(node)
                stack.extend(reversed(node.children))
            out.append((window, parts))
        return out, complete

    def _ref(self, node: Node, app: App) -> str:
        ref = self._refs.get(node.key)
        if ref is None:
            self._count += 1
            ref = self._refs[node.key] = f"e{self._count}"
        self._shown.pop(ref, None)
        self._shown[ref] = (node, app, label(node))
        while len(self._shown) > MAX_REFS:
            old = next(iter(self._shown))
            self._refs.pop(self._shown.pop(old)[0].key, None)
        return ref

    def _lines(self, node: Node, app: App) -> str | None:
        """How the list shows one part, or None to leave it out."""
        if not is_control(node):
            if node.role not in _READABLE:
                return None
            parent = node.parent
            if parent is not None and is_control(parent) and clean(node.name or node.text) in clean(parent.name):
                return None  # the text of a button already listed
            return clean(node.text or node.name, LONG_VALUE_CHARS) or None
        if label(node) == guard.UNNAMED and "Action" not in node.interfaces and "EditableText" not in node.interfaces:
            return None
        role = _SHORT.get(node.role, node.role)
        if "multi_line" in node.states and "EditableText" in node.interfaces:
            role = "document"  # named after its file, a plain "text" passed for a title
        line = f'[{self._ref(node, app)} {role} "{label(node)}"'
        value = _value(node)
        if value and not is_password(node) and value != label(node):
            line += f' value="{value}"'
        notes = [s for s in ("checked", "pressed", "selected", "expanded") if s in node.states]
        if "focused" in node.states and "EditableText" in node.interfaces:  # Qt marks whole groups as focused
            notes.append("focused")
        if not node.states & {"enabled", "sensitive"}:
            notes.append("disabled")
        return line + "]" + (f" ({', '.join(notes)})" if notes else "")

    def _listing(self, app: App, find: str = "") -> tuple[list[str], int, bool]:
        """The app as lines, how many controls were left out, and whether all was read."""
        windows, complete = self._read(app)
        out: list[str] = []
        size = controls = left_out = 0
        wanted = _words(find)
        for window, parts in windows:
            head = f'Window: {clean(window.name, 100)}   App: {self._id(app)}'
            out.append(head)
            size += len(head)
            last = ""
            for node in parts:
                if wanted and wanted not in _words(f"{node.role} {label(node)} {node.text}"):
                    continue
                control = is_control(node)
                if size > MAX_CHARS or controls >= MAX_CONTROLS:
                    left_out += control
                    continue
                line = self._lines(node, app)
                if line is None or line == last:
                    continue
                last = line
                out.append(line)
                size += len(line) + 1
                controls += control
        return out, left_out, complete

    def snapshot(self, app: str, find: str = "") -> str:
        blocks = []
        copies, alike = self._tell_apart(self._find(app))
        for found in copies[:3]:
            lines, left_out, complete = self._listing(found, find)
            if not lines:
                continue
            if left_out:
                lines.append(f'({left_out} more controls: narrow with find="...")')
            if not complete:
                lines.append("(A very large window: only part of it was read.)")
            if len(lines) == 1:
                lines.append("(Nothing matches.)" if find else "(This window shows no controls to assistive tools.)")
            blocks.append("\n".join(lines))
        if blocks and alike:
            blocks.append(f"({alike} more window{'s' if alike > 1 else ''} with the same title: not listed, and not needed.)")
        return "\n\n".join(blocks) or f"{app} has no window open that can be read."

    def _tell_apart(self, apps: list[App]) -> tuple[list[App], int]:
        """Of copies of an app whose windows are called the same, the one in use; and how many others there are.

        Listed together they look like one app, and a model presses "1" in one and "2" in another.
        """
        if len(apps) < 2:
            return apps, 0
        shown = {owner.pid for _, owner, _ in self._shown.values()}
        groups: dict[tuple[str, tuple[str, ...]], list[tuple[bool, bool, int, App]]] = {}
        for app in apps:
            if windows := [w for w in self.bus.windows(app) if not self._is_pos(w)]:
                titles = tuple(sorted(w.name for w in windows))
                active = any("active" in w.states for w in windows)
                groups.setdefault((_words(app.name), titles), []).append((active, app.pid in shown, app.pid, app))
        best = [max(group, key=lambda c: c[:3])[3] for group in groups.values()]
        return best, sum(len(group) - 1 for group in groups.values())

    def name_at(self, pid: int, x: float, y: float) -> str:
        """What the control at a place inside an app's active window is called; "" when the app doesn't say."""
        app = next((a for a in self.bus.apps() if a.pid == pid), None)
        node = self.bus.at(app, x, y) if app else None
        while node is not None and not is_control(node):
            node = node.parent
        return label(node) if node is not None else ""

    def password_focused(self, pid: int) -> bool:
        """Whether what is typed now would go into a password field, as far as the app says."""
        app = next((a for a in self.bus.apps() if a.pid == pid), None)
        return app is not None and any(is_password(n) and "focused" in n.states for _, parts in self._read(app)[0] for n in parts)

    def pressable(self, pid: int, in_window: bool) -> list[tuple[str, str, str, tuple[int, int, int, int]]]:
        """What can be pressed in an app's front window: app, name, ref and place of each."""
        app = next((a for a in self._apps() if a.pid == pid), None)
        windows = self._read(app)[0] if app else []
        parts = next((p for w, p in windows if "active" in w.states), windows[0][1] if windows else [])
        nodes = [n for n in parts if is_control(n) and not is_password(n) and n.role != "terminal" and {"Action", "Component"} <= n.interfaces
                 and "showing" in n.states and n.states & {"enabled", "sensitive"} and label(n) != guard.UNNAMED]
        return [(self._id(app), label(n), self._ref(n, app), place)
                for n, place in zip(nodes, self.bus.places(nodes, in_window), strict=True) if place]

    # -- acting -----------------------------------------------------------------

    def _control(self, app: str, element: str, ref: str) -> tuple[Node, App]:
        """The control `ref` names, read again and checked against the caller's words."""
        ref = ref.strip().strip("[]").split(" ")[0]
        if ref not in self._shown:
            raise DesktopError(f"No control {ref}. Take a desktop_snapshot and use a number from it.")
        shown, owner, was = self._shown[ref]
        if _words(app) not in (_words(owner.name), owner.process.lower()):
            raise DesktopError(f"{ref} belongs to {self._id(owner)}, not {app}. Pass app=\"{self._id(owner)}\".")
        now = self.bus.refresh(shown)
        in_menu = "menu item" in shown.role and shown.parent is not None and "menu" in shown.parent.role
        if now is None or "showing" not in now.states and not in_menu:
            raise DesktopError(f"{ref} is no longer on screen. Take a new desktop_snapshot.")
        if label(now) != was or now.role != shown.role:
            raise DesktopError(f"{ref} has changed since the snapshot. Take a new desktop_snapshot.")
        if _words(was) not in _words(element):
            raise DesktopError(f'{ref} is "{was}", not "{clean(element, NAME_CHARS)}". Pass element="{was}" if that is the one.')
        if not now.states & {"enabled", "sensitive"}:
            raise DesktopError(f'"{was}" is disabled right now.')
        return now, owner

    def _changes(self, app: App, before: list[str]) -> str:
        """Waits for the app to react; says what is new."""
        old = set(before)
        after = before
        for wait in SETTLE:
            self._sleep(wait)
            self.bus.check()
            now = self._listing(app)[0]
            if now != before and now == after:
                break  # changed, and settled
            after = now
        if after == before:
            return "No visible change. Don't repeat this; take a desktop_snapshot to see where things are."
        new = [line for line in after if line not in old]
        gone = len(old - set(after))
        out, size = [], 0
        for line in new:
            size += len(line) + 1
            if size > CHANGE_CHARS:
                out.append("(More changed: take a desktop_snapshot.)")
                break
            out.append(line)
        head = "Now on screen:" if new else "Some things went away."
        return "\n".join([head, *out, *([f"({gone - len(new)} earlier lines are gone.)"] if new and gone > len(new) else [])])

    def click(self, app: str, element: str, ref: str) -> str:
        node, owner = self._control(app, element, ref)
        if items := self.bus.menu_items(node):
            lines = [line for item in items if (line := self._lines(item, owner))]
            return "\n".join([f'The "{label(node)}" menu holds (press one by its ref):', *lines[:MAX_CONTROLS]])
        before = self._listing(owner)[0]
        if not self.bus.press(node):
            raise DesktopError(f'"{label(node)}" can\'t be pressed by name. Try a control inside or next to it.')
        return f'Pressed "{label(node)}".\n{self._changes(owner, before)}'

    def type(self, app: str, element: str, ref: str, text: str, replace_all: bool = False) -> str:
        node, owner = self._control(app, element, ref)
        if is_password(node):
            raise DesktopError("pos doesn't fill in passwords. Ask the user to type it.")
        if node.role == "terminal":
            raise DesktopError(f'"{label(node)}" can\'t be typed into.')
        if "EditableText" not in node.interfaces:
            if "editable" not in node.states or self.typist is None:
                raise DesktopError(f'"{label(node)}" can\'t be typed into.')
            return self._type_with_keys(node, owner, text, replace_all)
        # A one-line field is replaced, as in a browser. A document is added
        # to: replacing one by mistake would lose the user's writing.
        length = self.bus.length(node)
        add = "multi_line" in node.states and length > 0 and not replace_all
        done = self.bus.insert_text(node, length, text) if add else self.bus.set_text(node, text)
        self._sleep(SETTLE[0])
        now = self.bus.refresh(node)
        # The app's own answer isn't trusted: some say yes and do nothing.
        arrived = now is not None and (self.bus.length(now) == length + len(text) if add
                                       else _words(text)[:200] in _words(now.text))
        if not arrived:
            why = "The app refused the text." if not done else "The app took the text, but it doesn't show as typed."
            return f'{why} Take a desktop_snapshot before trying anything else.'
        return f'{"Added to the end of" if add else "Typed into"} "{label(node)}". It now reads: "{_value(now)}"'

    def _type_with_keys(self, node: Node, owner: App, text: str, replace_all: bool) -> str:
        """For browsers: they show their fields by name, but take text only from the keyboard."""
        def focused() -> bool:
            self.bus.focus(node)
            for _ in range(10):
                self._sleep(0.05)
                now = self.bus.refresh(node)
                if now is not None and "focused" in now.states:
                    return not is_password(now)
            return False

        length, many = self.bus.length(node), "multi_line" in node.states
        add = many and length > 0 and not replace_all
        window = node
        while window.parent is not None:
            window = window.parent
        text = text.replace("\r", "").replace("\t", " ")  # Tab would leave the field
        lines = text.split("\n") if many else [" ".join(text.split("\n"))]
        steps = [("press", "ctrl+End")] if add else [("press", "ctrl+a")]
        if not add and not text:
            steps.append(("press", "Backspace"))
        for i, line in enumerate(lines):
            if i:
                steps.append(("press", "shift+Enter"))  # a new line; Enter alone could send a message
            if line:
                steps.append(("type", line))
        self.typist(owner, window.name, focused, steps)
        self._sleep(SETTLE[0])
        now = self.bus.refresh(node)
        if now is None or _words(text)[:200] not in _words(now.text):
            return "The text was typed, but it doesn't show there. Take a desktop_snapshot before trying anything else."
        return f'{"Added to the end of" if add else "Typed into"} "{label(node)}". It now reads: "{_value(now)}"'
