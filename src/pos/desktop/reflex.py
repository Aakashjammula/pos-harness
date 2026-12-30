"""Sandboxed per-frame reflex scripts for fast 3D games.

When static colour rules aren't enough (e.g. perspective runners like Temple Run),
a call may pass `watch SECONDS reflex` followed by a pure Python function:

    def decide(frame, state):
        ...

The code is AST-whitelisted before compilation (no imports, no I/O, no dunder
attribute access, no exec/eval), runs with a minimal safe builtins table, and
every returned action is validated to be a single safe game step.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from typing import Any

from pos.desktop import guard
from pos.desktop.atspi import DesktopError

MAX_RANGE = 10_000
MAX_BOX_SAMPLES = 24
FRAME_BUDGET = 0.05  # seconds per frame before counting as slow
MAX_SLOW_FRAMES = 3

_ALLOWED_VERBS = frozenset({"press", "hold", "swipe", "click"})

_ALLOWED_NODES = (
    ast.Module,
    ast.FunctionDef,
    ast.arguments,
    ast.arg,
    ast.Return,
    ast.Assign,
    ast.AugAssign,
    ast.AnnAssign,
    ast.Expr,
    ast.Pass,
    ast.Break,
    ast.Continue,
    ast.If,
    ast.For,
    ast.While,
    ast.BoolOp,
    ast.BinOp,
    ast.UnaryOp,
    ast.IfExp,
    ast.Compare,
    ast.Call,
    ast.keyword,
    ast.Constant,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.Attribute,
    ast.Subscript,
    ast.Slice,
    ast.Name,
    ast.Load,
    ast.Store,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Set,
    ast.Starred,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.comprehension,
    # Operators
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.UAdd,
    ast.USub,
    ast.Not,
    ast.Invert,
    ast.BitAnd,
    ast.BitOr,
    ast.BitXor,
    ast.LShift,
    ast.RShift,
    ast.And,
    ast.Or,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
)

_FORBIDDEN_NAMES = frozenset({
    "exec", "eval", "compile", "open", "__import__", "getattr", "setattr", "delattr",
    "globals", "locals", "vars", "type", "object", "dir", "input", "breakpoint",
    "memoryview", "classmethod", "staticmethod", "property", "super", "help", "exit", "quit",
})


def _safe_range(*args: int) -> range:
    r = range(*args)
    if len(r) > MAX_RANGE:
        raise ValueError(f"range() too large (max {MAX_RANGE})")
    return r


_SAFE_BUILTINS: dict[str, Any] = {
    "abs": abs,
    "min": min,
    "max": max,
    "sum": sum,
    "len": len,
    "range": _safe_range,
    "int": int,
    "float": float,
    "round": round,
    "enumerate": enumerate,
    "zip": zip,
    "bool": bool,
    "all": all,
    "any": any,
    "sorted": sorted,
    "reversed": reversed,
    "tuple": tuple,
    "list": list,
    "dict": dict,
    "set": set,
    "str": str,
    "True": True,
    "False": False,
    "None": None,
}


def _clamp_box(img: Any, x1: int, y1: int, x2: int, y2: int) -> tuple[int, int, int, int]:
    w, h = img.size
    a, b = max(0, min(1000, int(x1))), max(0, min(1000, int(y1)))
    c, d = max(0, min(1000, int(x2))), max(0, min(1000, int(y2)))
    if a > c:
        a, c = c, a
    if b > d:
        b, d = d, b
    left = min(w - 1, a * w // 1000)
    top = min(h - 1, b * h // 1000)
    right = max(left + 1, min(w, c * w // 1000))
    bottom = max(top + 1, min(h, d * h // 1000))
    return left, top, right, bottom


class Frame:
    """Read-only view of a captured screen frame on the 0-1000 coordinate grid."""

    __slots__ = ("_img", "_lut", "size")

    def __init__(self, image: Any, lut: tuple[str, ...]) -> None:
        self._img = image
        self._lut = lut
        self.size: tuple[int, int] = image.size

    def rgb(self, x: int, y: int) -> tuple[int, int, int]:
        w, h = self.size
        px = max(0, min(w - 1, int(x) * w // 1000))
        py = max(0, min(h - 1, int(y) * h // 1000))
        pixel = self._img.getpixel((px, py))
        return int(pixel[0]), int(pixel[1]), int(pixel[2])

    def box_mean(self, x1: int, y1: int, x2: int, y2: int) -> tuple[float, float, float]:
        crop = self._img.crop(_clamp_box(self._img, x1, y1, x2, y2))
        sw, sh = min(crop.width, MAX_BOX_SAMPLES), min(crop.height, MAX_BOX_SAMPLES)
        small = crop.resize((sw, sh), 0)
        raw = small.tobytes()
        n = sw * sh
        if not n:
            return 0.0, 0.0, 0.0
        r = sum(raw[0::3]) / n
        g = sum(raw[1::3]) / n
        b = sum(raw[2::3]) / n
        return r, g, b

    def box_luma(self, x1: int, y1: int, x2: int, y2: int) -> float:
        r, g, b = self.box_mean(x1, y1, x2, y2)
        return 0.299 * r + 0.587 * g + 0.114 * b

    def _grey_grid(self, x1: int, y1: int, x2: int, y2: int) -> tuple[bytes, int, int]:
        crop = self._img.crop(_clamp_box(self._img, x1, y1, x2, y2))
        sw, sh = min(crop.width, MAX_BOX_SAMPLES), min(crop.height, MAX_BOX_SAMPLES)
        small = crop.resize((sw, sh), 0).convert("L")
        return small.tobytes(), sw, sh

    def box_edges(self, x1: int, y1: int, x2: int, y2: int) -> float:
        raw, sw, sh = self._grey_grid(x1, y1, x2, y2)
        if sw < 2 and sh < 2:
            return 0.0
        total = 0
        count = 0
        if sw >= 2:
            for row in range(sh):
                off = row * sw
                for col in range(sw - 1):
                    total += abs(raw[off + col + 1] - raw[off + col])
                count += sw - 1
        if sh >= 2:
            for row in range(sh - 1):
                off = row * sw
                nxt = off + sw
                for col in range(sw):
                    total += abs(raw[nxt + col] - raw[off + col])
                count += sw
        return total / count if count else 0.0

    def box_diff(self, prev_frame: Frame | None, x1: int, y1: int, x2: int, y2: int) -> float:
        if prev_frame is None or not isinstance(prev_frame, Frame):
            return 0.0
        cur, sw, sh = self._grey_grid(x1, y1, x2, y2)
        prev, pw, ph = prev_frame._grey_grid(x1, y1, x2, y2)
        if (sw, sh) != (pw, ph) or not cur:
            return 0.0
        return sum(abs(a - b) for a, b in zip(cur, prev, strict=True)) / len(cur)

    def has_colour(self, x1: int, y1: int, x2: int, y2: int, name: str, share: float = 0.05) -> bool:
        target = "grey" if name.lower() == "gray" else name.lower()
        crop = self._img.crop(_clamp_box(self._img, x1, y1, x2, y2))
        sw, sh = min(crop.width, 20), min(crop.height, 20)
        small = crop.resize((sw, sh), 0)
        raw = small.tobytes()
        lut = self._lut
        hits = sum(lut[((raw[i] >> 4) << 8) | ((raw[i + 1] >> 4) << 4) | (raw[i + 2] >> 4)] == target
                   for i in range(0, len(raw), 3))
        return hits >= max(1, share * sw * sh)

    has_color = has_colour


def _check_ast(tree: ast.Module) -> None:
    if not tree.body:
        raise DesktopError("Reflex script is empty. Define def decide(frame, state): ...")
    decide_fn: ast.FunctionDef | None = None
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            if stmt.name.startswith("_"):
                raise DesktopError(f"Reflex function name {stmt.name!r} is not allowed.")
            if stmt.name == "decide":
                decide_fn = stmt
        elif isinstance(stmt, ast.Assign):
            pass
        else:
            raise DesktopError(f"Reflex top-level {type(stmt).__name__} is not allowed; define def decide(frame, state): ...")

    if decide_fn is None:
        raise DesktopError("Reflex script must define def decide(frame, state): ...")
    if len(decide_fn.args.args) != 2 or decide_fn.args.vararg or decide_fn.args.kwarg or decide_fn.args.kwonlyargs:
        raise DesktopError("Reflex decide() must take exactly two arguments: (frame, state).")

    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise DesktopError(f"Reflex script forbids {type(node).__name__}.")
        if isinstance(node, ast.FunctionDef) and node.decorator_list:
            raise DesktopError("Reflex script forbids decorators.")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise DesktopError(f"Reflex script forbids private/dunder attribute {node.attr!r}.")
        if isinstance(node, ast.Name):
            if node.id.startswith("_") or node.id in _FORBIDDEN_NAMES:
                raise DesktopError(f"Reflex script forbids name {node.id!r}.")
        if isinstance(node, ast.arg) and node.arg.startswith("_"):
            raise DesktopError(f"Reflex script forbids parameter {node.arg!r}.")


def compile_reflex(code: str) -> Callable[[Any, dict], str | None]:
    """Compile and return a sandboxed `decide(frame, state) -> str | None` function."""
    try:
        tree = ast.parse(code, filename="<reflex>", mode="exec")
    except SyntaxError as e:
        raise DesktopError(f"Reflex syntax error: {e.msg} (line {e.lineno}).") from None
    _check_ast(tree)
    compiled = compile(tree, "<reflex>", "exec")
    namespace: dict[str, Any] = {"__builtins__": dict(_SAFE_BUILTINS)}
    try:
        exec(compiled, namespace, namespace)  # noqa: S102 -- strictly AST-whitelisted above
    except Exception as e:  # noqa: BLE001
        raise DesktopError(f"Reflex failed to load ({type(e).__name__}: {e}).") from None
    fn = namespace.get("decide")
    if not callable(fn):
        raise DesktopError("Reflex script must define callable decide(frame, state).")
    return fn


def validate_action(action: Any) -> str | None:
    """Ensure a reflex return value is None, 'stop', or a single safe game step."""
    if action is None:
        return None
    if not isinstance(action, str):
        raise DesktopError(f"Reflex must return a string or None, not {type(action).__name__}.")
    text = action.strip()
    if not text:
        return None
    if "\n" in text or "\r" in text or ";" in text:
        raise DesktopError(f"Reflex may return only one step at a time, got {text[:60]!r}.")
    lower = text.lower()
    if lower == "stop":
        return "stop"
    verb = lower.split(None, 1)[0]
    if verb not in _ALLOWED_VERBS:
        raise DesktopError(f"Reflex step {verb!r} is not allowed. Use press, hold, swipe, click or stop.")
    if guard.is_risky(f"{guard.PREFIX}desktop_do", {"app": "game", "steps": text}):
        raise DesktopError(f"Reflex step {text[:60]!r} uses a risky key and is not allowed.")
    return text
