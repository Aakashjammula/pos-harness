"""Tool calls as plain words: "Pressing Seven in kcalc"."""

from __future__ import annotations

import json
from typing import Any

DESKTOP = "mcp__desktop__"
_MAX_APPROVAL = 1500

_VERBS = {
    "click": "Pressing", "type": "Typing", "snapshot": "Reading", "windows": "Looking at the open windows",
    "key": "Pressing", "keys": "Pressing", "press": "Pressing", "screenshot": "Looking at", "screen": "Looking at", "look": "Looking at",
    "scroll": "Scrolling", "drag": "Dragging", "open": "Opening", "wait": "Waiting", "move": "Moving the mouse",
}
_TOOLS = {
    "execute": "Running a command", "web_search": "Searching the web", "web_url_read": "Reading a web page",
    "read_file": "Reading a file", "write_file": "Writing a file", "edit_file": "Editing a file",
}


def one_line(value: Any, limit: int = 60) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def tail(text: str, limit: int) -> str:
    """The end of a text, on one line."""
    text = " ".join(text.split())
    return text if len(text) <= limit else "…" + text[-limit:].partition(" ")[2]


def _short_name(tool: str) -> str:
    name = tool.rsplit("__", 1)[-1]
    return name.removeprefix("desktop_") if tool.startswith(DESKTOP) else name


def live(tool: str, args: dict[str, Any]) -> str:
    """What the agent is doing, in one short line."""
    name = _short_name(tool)
    if not tool.startswith(DESKTOP):
        return _TOOLS.get(name) or f"Using {name.replace('_', ' ')}"
    app = one_line(args.get("app"), 30)
    what = one_line(args.get("element") or args.get("key") or args.get("keys"), 40)
    verb = _VERBS.get(name)
    if verb is None:
        verb = name.replace("_", " ").capitalize()
    if name == "point":
        return "Showing you where"
    if name in ("windows", "wait", "move"):
        return verb
    if name == "do":
        steps = [one_line(s, 40) for s in str(args.get("steps") or "").splitlines() if s.strip()]
        if not steps:
            return f"Using {app or 'an app'}"
        more = f" (+{len(steps) - 1} more)" if len(steps) > 1 else ""
        return f"In {app}: {steps[0]}{more}" if app else f"{steps[0]}{more}"
    if name in ("snapshot", "screenshot", "screen", "look", "open"):
        return f"{verb} {app or 'the screen'}"
    where = f" in {app}" if app else ""
    if name == "type":
        return f"{verb}{f' into {what}' if what else ''}{where}"
    return f"{verb}{f' {what}' if what else ''}{where}"


def _plain_step(step: str) -> str:
    """One line of desktop_do for a person: places on the screen mean nothing to them."""
    words = step.split()
    verb = words[0].lower() if words else ""
    if verb in ("click", "move") and all(w.replace(".", "").isdigit() for w in words[1:]):
        return "click" if verb == "click" else "move the mouse"
    if verb == "wait" and len(words) == 2 and words[1].isdigit():
        return f"wait {int(words[1]) / 1000:g} s"
    return one_line(step, 60)


def step(tool: str, args: dict[str, Any]) -> str:
    """A line for the bubble's list of what was done: every step of a desktop_do, not only the first."""
    if tool != f"{DESKTOP}desktop_do":
        return live(tool, args)
    steps = [_plain_step(s) for s in str(args.get("steps") or "").splitlines() if s.strip()]
    app = one_line(args.get("app"), 30)
    return one_line(f"In {app or 'an app'}: {', '.join(steps)}", 240) if steps else live(tool, args)


_ASKS = {"Pressing": "Press", "Typing": "Type", "Dragging": "Drag", "Scrolling": "Scroll", "Opening": "Open", "Running": "Run",
         "Writing": "Write", "Editing": "Edit", "Reading": "Read", "Using": "Use", "Moving": "Move", "Looking": "Look"}


def ask(tool: str, args: dict[str, Any]) -> str:
    """The same line as a request: "Press Pay now in Shop"."""
    first, _, rest = live(tool, args).partition(" ")
    return f"{_ASKS.get(first, first)} {rest}".strip()


def approval_item(tool: str, args: dict[str, Any]) -> dict[str, str]:
    """One waiting call: a heading, and every argument it would run with."""
    lines = []
    for key, value in args.items():
        if value in (None, "", False) or key == "ref":
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        lines.append(f"{key}: {text}")
    detail = "\n".join(lines)
    if len(detail) > _MAX_APPROVAL:  # never hide that there is more
        cut = len(detail) - _MAX_APPROVAL
        detail = f"{detail[:_MAX_APPROVAL]}\n… {cut} more characters. Open pos to read it all."
    return {"title": ask(tool, args), "tool": _short_name(tool), "detail": detail}


def plain(text: str) -> str:
    """A reply without its Markdown marks; the bubble shows plain text, so a
    reply can't make it load a picture from the web."""
    out = []
    for line in text.replace("**", "").replace("`", "").splitlines():
        out.append(line.lstrip("#").lstrip() if line.startswith("#") else line)
    return "\n".join(out).strip()
