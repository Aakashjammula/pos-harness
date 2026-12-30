"""Permission modes, named as in Claude Code.

| Mode | Runs without asking |
| --- | --- |
| `default` (shown as Manual) | reads in the working folders, read-only shell commands |
| `acceptEdits` | that, plus file edits and mkdir/touch/mv/cp in the working folders |
| `plan` | reads and read-only commands; no changes (the plan is reviewed first) |
| `auto` | everything, with a classifier model reviewing actions outside the rules |
| `dontAsk` | only reads and pre-approved tools; anything that would ask is denied |
| `bypassPermissions` | everything, apart from the few actions no mode approves |

Older pos names still work: `manual` is `default`, `full` is `bypassPermissions`.
`read_only` is internal (scheduled runs that may only look).
"""

from __future__ import annotations

MODES = ("default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions")
ALIASES = {"manual": "default", "full": "bypassPermissions", "bypass": "bypassPermissions",
           "accept_edits": "acceptEdits", "dont_ask": "dontAsk"}
INTERNAL = ("read_only",)
LABELS = {"default": "Manual", "acceptEdits": "Accept edits", "plan": "Plan", "auto": "Auto",
          "dontAsk": "Don't ask", "bypassPermissions": "Bypass permissions"}
# The mode a session starts in when nothing chooses one, as in Claude Code:
# auto in the app, Manual (`default`) for headless `-p` runs.
APP_DEFAULT = "auto"
HEADLESS_DEFAULT = "default"


_CANONICAL_LOWER = {m.lower(): m for m in (*MODES, *INTERNAL)}


def normalize(mode: str | None, fallback: str = "default") -> str:
    """A mode's canonical name; unknown or empty values give `fallback`."""
    raw = (mode or "").strip()
    if raw in MODES or raw in INTERNAL:
        return raw
    low = raw.lower()
    if low in _CANONICAL_LOWER:
        return _CANONICAL_LOWER[low]
    return ALIASES.get(raw, ALIASES.get(low, fallback))


def accepted() -> tuple[str, ...]:
    """Every value the API and command line accept."""
    return (*MODES, *ALIASES, *INTERNAL)
