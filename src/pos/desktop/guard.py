"""Which desktop actions stop for a yes, and which apps are off limits.

The model names the control it is about to use (`element`) and the app; pos
judges the call by those words before the connector runs it. That is only
safe because the connector refuses a name that doesn't contain the real
control's whole label (engine.py): a model can add words, which can only
add a question, but can't call a Delete button "Close".

The word lists are English. A label in another language is not recognised,
so Auto mode suits an English desktop; Manual asks for everything anyway.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from pos.desktop.wording import tidy

SERVER = "desktop"
PREFIX = f"mcp__{SERVER}__"

# Shown in place of a name the control doesn't have. Counts as risky.
UNNAMED = "unnamed"
CUT = " [cut]"  # after a name too long to show whole

# Asks in every mode, Full included: money, credentials, and terminals
# (typing in one runs commands outside pos's sandbox).
_FLOOR = re.compile(
    r"\b(pay|payment|purchase|buy|checkout|place\s+(your\s+)?order|order\s+now|subscribe|donate|transfer|"
    r"password|passcode|passphrase|passkey|credentials?|secret|token|api\s*key|otp|pin|cvv|card\s+number|"
    r"terminal|console|shell|command\s+line)\b",
    re.I,
)
# Asks in Auto mode, and even after "Always allow".
_RISKY = re.compile(
    r"\b(delete|remove|erase|trash|discard|clear|reset|format|wipe|overwrite|replace|send|submit|post|publish|share|"
    r"reply|forward|install|uninstall|update|upgrade|quit|exit|close|log\s*out|sign\s*out|shut\s*down|restart|"
    r"reboot|suspend|run|execute|allow|accept|agree|grant|approve|authori[sz]e|unlock|disable|"
    r"don.?t\s+save|move\s+to)\b",
    re.I,
)
# In desktop_do's steps: text to type, and keys that close, delete or leave the app.
_TYPED = re.compile(r"(?:^|[:;])\s*type\s+(.+)$", re.I | re.M)
_KEY_STEP = re.compile(r"(?:^|[:;])\s*(?:press|hold)\s+([^\s;]+)", re.I | re.M)
_KEY_ALIASES = {"control": "ctrl", "return": "enter", "del": "delete", "super": "meta", "win": "meta"}
_ENTER = re.compile(r"(?:^|[:;])\s*(press|hold)\s+\S*(enter|return)\b", re.I | re.M)
# Where Enter sends what was written. Looked for in the app's name and the window's title.
_MESSENGERS = re.compile(
    r"\b(telegram|slack|discord|vesktop|whatsapp|signal|element|teams|messenger|messages|instagram|thunderbird|evolution|kmail|"
    r"geary|gmail|outlook|mail|chat|skype|zoom|matrix|nheko|neochat|fractal|dino|gajim|linkedin|messaging)\b", re.I)
_SECRET = re.compile(r"\b(sk|pk|rk|ghp|gho|github_pat|xox[abp]|AKIA)[-_A-Za-z0-9]{8,}|^(?=.*\d)(?=.*[A-Za-z])\S{24,}$")
# Dangerous shell commands caught even when typed into an IDE integrated terminal or unlisted terminal.
_DANGEROUS_SHELL = re.compile(
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r|"
    r"\brm\s+--recursive\b.*\b--force\b|\brm\s+--force\b.*\b--recursive\b|"
    r"\b(?:curl|wget)\b[^;\n]*\|\s*(?:sudo\s+)?(?:ba|da|z|k)?sh\b|"
    r"\bsudo\s|"
    r"\bdd\b[^;\n]*\bof=/dev/|"
    r"\bmkfs(?:\.[a-z0-9]+)?\b|"
    r"\bchmod\s+-[a-zA-Z]*R[a-zA-Z]*\s+777\s+/|"
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
    re.I,
)

_TERMINALS = frozenset(
    "konsole yakuake kitty alacritty foot ghostty wezterm terminator tilix guake xterm urxvt st rio ptyxis kgx "
    "terminology cool-retro-term warp hyper tabby".split()
)
# Password managers, sign-in and permission dialogs, lock screens.
_BLOCKED = (
    "polkit", "kwallet", "ksecret", "secretservice", "keepass", "bitwarden", "1password", "seahorse", "enpass",
    "proton-pass", "protonpass", "pinentry", "askpass", "kscreenlocker", "swaylock", "hyprlock", "gdm", "sddm",
    "xdg-desktop-portal", "gcr-prompter", "gnome-keyring", "kdesu", "gksu", "lastpass", "dashlane",
)


def is_terminal(app: str) -> bool:
    name = app.strip().lower().rsplit(".", 1)[-1].removesuffix("-server")
    return name in _TERMINALS or "terminal" in name or "konsole" in name


# Apps the user keeps to themselves (options.py). Set by the connector before each call.
_private: tuple[str, ...] = ()


def set_private(names: tuple[str, ...]) -> None:
    global _private
    _private = tuple(n.lower() for n in names)


def is_private(*names: str) -> bool:
    return any(p in n.lower() for n in names for p in _private)


def is_blocked(*names: str) -> bool:
    """Whether any of an app's names marks it as one pos never reads or uses."""
    return any(b in n.lower() for n in names for b in _BLOCKED) or is_private(*names)


def messenger(*names: str) -> str:
    """The word that marks an app or window as one for messages, or ""."""
    found = next((m for n in names if (m := _MESSENGERS.search(n))), None)
    return found[0] if found else ""


def is_costly(name: str) -> bool:
    """Whether a control of this name must go through an approval by name."""
    return bool(_FLOOR.search(name) or _RISKY.search(name))


def needs_yes(tool: str, args: dict) -> bool:
    """Asks in every mode, whatever was allowed before."""
    if not tool.startswith(PREFIX) or tool.endswith(("_windows", "_snapshot", "_screen", "_point")):
        return False
    if is_terminal(str(args.get("app") or "")):
        return True
    typed = [str(args.get("text") or ""), *_TYPED.findall(tidy(str(args.get("steps") or "")))]
    return bool(
        _FLOOR.search(str(args.get("element") or ""))
        or any(_SECRET.search(t.strip().strip('"')) or _DANGEROUS_SHELL.search(t) for t in typed)
    )


def allowed_from_the_start(mode: str, desktop_mode: bool, env: Mapping[str, str]) -> set[str]:
    """Picking Desktop mode is the yes for ordinary clicks and keys by sight. What
    is_risky names still asks. Only on KDE: elsewhere pos can't tell which button
    is under a place, so it can't refuse a click on Pay (hands.py `_costly`)."""
    kde = "kde" in env.get("XDG_CURRENT_DESKTOP", "").lower()
    return {PREFIX + "desktop_do"} if desktop_mode and mode == "auto" and kde else set()


def _has_risky_key(steps: str) -> bool:
    """Whether any press/hold step uses a chord that closes, deletes or leaves the app."""
    for match in _KEY_STEP.finditer(steps):
        chord = {_KEY_ALIASES.get(k, k) for k in match[1].strip("\"'").lower().split("+") if k}
        if (
            {"alt", "f4"} <= chord
            or ("ctrl" in chord and bool(chord & {"w", "q", "enter"}))
            or {"ctrl", "alt"} <= chord
            or "delete" in chord
            or "meta" in chord
        ):
            return True
    return False


def is_risky(tool: str, args: dict) -> bool:
    """Auto mode's rule: the action could lose, send or change something that matters."""
    if needs_yes(tool, args) or args.get("replace_all"):
        return True
    if tool.endswith("_do"):
        steps = tidy(str(args.get("steps") or ""))
        return bool(_has_risky_key(steps) or _ENTER.search(steps) and messenger(str(args.get("app") or "")))
    if tool.endswith(("_open", "_screen", "_point")):
        return False
    element = str(args.get("element") or "")
    return not element.strip() or UNNAMED in element.lower() or CUT in element or bool(_RISKY.search(element))
