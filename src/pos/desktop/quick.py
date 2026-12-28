"""Commands plain enough to do without a model: "scroll down", "new tab".

They come from the bubble, in the user's own words, and take no tokens and
no waiting. Only whole phrases from this list count; anything more ("open
the settings and turn on dark mode") is a task for the model. Nothing here
types, sends, closes or deletes.
"""

from __future__ import annotations

import re

# What each does, as steps for hands.py. {n} is how many times.
STEPS = {
    "scroll down": "scroll down {n}", "scroll up": "scroll up {n}", "scroll left": "scroll left {n}", "scroll right": "scroll right {n}",
    "page down": "press PageDown {n}", "page up": "press PageUp {n}", "top": "press ctrl+Home", "bottom": "press ctrl+End",
    "new tab": "press ctrl+t", "next tab": "press ctrl+Tab", "previous tab": "press ctrl+shift+Tab", "reload": "press ctrl+r",
    "back": "press alt+Left", "forward": "press alt+Right", "find": "press ctrl+f",
    "zoom in": "press ctrl+plus {n}", "zoom out": "press ctrl+minus {n}", "zoom reset": "press ctrl+0",
    "undo": "press ctrl+z {n}", "redo": "press ctrl+shift+z {n}", "full screen": "press F11", "copy": "press ctrl+c",
    "select all": "press ctrl+a", "save": "press ctrl+s", "bookmark": "press ctrl+d", "reopen tab": "press ctrl+shift+t",
    "volume up": "press VolumeUp {n}", "volume down": "press VolumeDown {n}", "mute": "press VolumeMute",
    "play": "press MediaPlayPause", "next song": "press MediaTrackNext", "previous song": "press MediaTrackPrevious",
    "switch window": "press alt+Tab",
}
# For the desktop, not for the window in front.
ANYWHERE = frozenset({"volume up", "volume down", "mute", "play", "next song", "previous song", "switch window"})
HELP = ("Without a model: scroll down · page up · top · bottom · new tab · next tab · previous tab · reopen tab · reload · go back · "
        "go forward · zoom in · zoom out · reset zoom · find on page · full screen · undo · redo · copy · select all · save · "
        "bookmark this · volume up · volume down · mute · play · pause · next song · previous song · switch window · "
        "show numbers, then click 4 · open an app · again · stop. Add a number to repeat: scroll down 3.")
_HELP = re.compile(r"(?:help|commands|what can i say|what can you do(?: at once| instantly)?)")
_STOP = re.compile(r"(?:stop|stop it|stop that|stop now|cancel|cancel that|halt)")
_TIMES = {"scroll": 5, "volume": 3}
_WORDS = {"once": 1, "twice": 2, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_PHRASES = [(re.compile(p), name) for p, name in (
    (r"scroll (down|up|left|right)", ""), (r"(?:scroll )?(down|up) a page", "page"), (r"page (down|up)", "page"),
    (r"(?:go |scroll )?(?:to )?(?:the )?(top|bottom)(?: of the page)?", ""),
    (r"(?:open )?(?:a )?new tab", "new tab"), (r"(?:go to )?(?:the )?next tab", "next tab"),
    (r"(?:go to )?(?:the )?(?:previous|last) tab", "previous tab"), (r"(?:reload|refresh)(?: the page| this page)?", "reload"),
    (r"go back(?: a page)?|back", "back"), (r"go forward", "forward"), (r"find on (?:the |this )?page|open find", "find"),
    (r"zoom (in|out)", "zoom"), (r"(?:reset zoom|zoom reset|normal size)", "zoom reset"), (r"undo", "undo"),
    (r"(?:go |make it )?full ?screen", "full screen"), (r"redo", "redo"), (r"copy(?: that| this)?", "copy"),
    (r"select (?:all|everything)", "select all"), (r"save(?: it| this| the file)?", "save"),
    (r"bookmark(?: this| it)?(?: page)?", "bookmark"), (r"(?:reopen|bring back)(?: the| that)?(?: last| closed)? tab", "reopen tab"),
    (r"(?:turn )?(?:the )?volume (up|down)", "volume"), (r"turn (?:it|the volume) (up|down)", "volume"), (r"louder", "volume up"),
    (r"quieter", "volume down"), (r"(?:un)?mute", "mute"), (r"(?:play|pause|resume)(?: (?:the )?(?:music|song|video))?", "play"),
    (r"(?:next|skip)(?: this| the)? (?:song|track)", "next song"), (r"(?:previous|last) (?:song|track)", "previous song"),
    (r"(?:switch|next|other|last) (?:window|app)|switch windows", "switch window"),
)]
_OPEN = re.compile(r"(?:open|start|launch) (?:the )?([\w][\w .+&'-]{0,40}?)(?: app)?", re.I)
# Words that make "open ..." a task: a file, a page, or more than one thing.
_TASK = re.compile(r"\b(and|then|in|on|to|with|for|from|my|file|folder|page|site|website|tab|link|settings|new|a|an|this|that|it)\b|\.\w{2,4}$", re.I)
_NUMBER = re.compile(r"(?:(?:click|press|tap)(?: on)?(?: number)?|number) (\d{1,2}|one|two|three|four|five)")
_SHOW = re.compile(r"(show|hide) (?:me )?(?:the )?numbers")
AGAIN = re.compile(r"(?:again|more|a (?:little|bit) more|once more|keep going)", re.I)


def plain(text: str) -> str:
    text = " ".join(text.lower().split()).strip(" .!?")
    return re.sub(r"^(?:please|can you|could you|hey pos|ok pos|pos)[, ]+|[, ]+please$", "", text)


def is_help(text: str) -> bool:
    return bool(_HELP.fullmatch(plain(text)))


def is_stop(text: str) -> bool:
    return bool(_STOP.fullmatch(plain(text)))


def match(text: str) -> dict[str, str | int] | None:
    """The command the words are, or None when a model should read them."""
    words, count = plain(text), 0
    if shown := _SHOW.fullmatch(words):
        return {"action": f"{shown[1]} numbers"}
    if number := _NUMBER.fullmatch(words):  # only while numbers show; else "press 5" is for the model
        return {"action": "number", "count": _WORDS.get(number[1]) or int(number[1])}
    if times := re.search(r" (\d{1,2}|once|twice|one|two|three|four|five)(?: times?| pages?)?$", words):
        count = _WORDS.get(times[1]) or int(times[1])
        words = words[: times.start()]
    for pattern, name in _PHRASES:
        if found := pattern.fullmatch(words):
            side = next((g for g in found.groups() if g), "")
            action = name if name in STEPS else f"{name} {side}".strip() if name else words if words in STEPS else side
            return {"action": action, "count": count} if action in STEPS else None
    opened = _OPEN.fullmatch(plain(text))
    if opened and not _TASK.search(opened[1]):
        return {"action": "open", "app": opened[1]}
    return None


def steps(action: str, count: int = 0) -> str:
    """The steps of a known command; KeyError for any other."""
    usual = _TIMES.get(action.split()[0], 1)
    return STEPS[action].format(n=min(30, max(1, count * (usual if action.startswith(("scroll", "volume")) else 1) or usual)))
