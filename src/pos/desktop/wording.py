"""One spelling for desktop_do's steps, however a model wrote them.

Small models number their lines, write `click(500, 300)` or say `tap` and
`key`. Refusing that costs a whole round. The approval rules (guard.py) and
the step runner (hands.py) both read the text this returns, so a spelling
can't be harmless to one and do something in the other.
"""

from __future__ import annotations

import re

_NUMBERING = re.compile(r"^(?:[-*•]|\d+[.)])\s+")
_CALL = re.compile(r"^(\w+)\((.*)\)\s*;?$")  # no space before the bracket: "type (a+b)" means the brackets
_NAMES = {
    "tap": "click", "left_click": "click", "leftclick": "click", "double_click": "double", "doubleclick": "double",
    "right_click": "right", "rightclick": "right", "middle_click": "middle", "key": "press", "keypress": "press",
    "hotkey": "press", "write": "type", "input": "type", "sleep": "wait", "swipe": "drag", "mouse_move": "move",
}
# A swipe that only names a side, as phone games do.
_SWIPES = {"up": "500 650 500 350", "down": "500 350 500 650", "left": "650 500 350 500", "right": "350 500 650 500"}


def _bare(line: str) -> str:
    line = line.strip()
    return _NUMBERING.sub("", line.strip("`") if line.startswith("`") else line)


def _line(line: str) -> str:
    line = line.strip()
    if call := _CALL.match(line):
        line = f"{call[1]} {call[2]}"
    verb, _, rest = line.partition(" ")
    verb, rest = verb.lower().rstrip(":"), rest.strip()
    verb = _NAMES.get(verb, verb)
    if verb == "drag" and rest.lower() in _SWIPES:
        rest = _SWIPES[rest.lower()]
    elif verb in ("click", "double", "right", "middle", "move") and rest.lower().startswith("at "):
        rest = rest[3:]
    elif verb == "press":
        rest = re.sub(r"\s*\+\s*", "+", rest.strip("\"'")) if rest.strip() != "+" else rest
    return f"{verb} {rest}".strip()


def tidy(steps: str) -> str:
    out = []
    for line in steps.replace("\\n", "\n").splitlines():
        line = _bare(line)
        if not line:
            continue
        if line[:3].lower() == "if " and ":" in line:
            condition, _, action = line.partition(":")
            out.append(f"if {condition[3:].strip()}: " + "; ".join(_line(a) for a in action.split(";") if a.strip()))
        else:
            out.append(_line(line))
    return "\n".join(out)
