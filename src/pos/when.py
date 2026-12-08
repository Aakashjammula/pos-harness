"""When a scheduled task runs: a small text format and the clock maths.

The formats, all in the schedule's own time zone:

    daily 08:00
    weekdays 08:00                 Monday to Friday
    weekly fri 17:00               one or more days: weekly mon,wed,fri 09:30
    every 2 hours                  also: every 30 minutes (at least 15)

Written here rather than taken from a cron library: four shapes cover what
people schedule, a sentence-like spec is easier to read back in the UI, and
the only hard part -- daylight saving -- is handled by zoneinfo.

"every N" counts from local midnight each day (every 2 hours: 00:00, 02:00,
...), so the times are the same every day and easy to predict. An interval
that doesn't divide the day just starts over at midnight.

Daylight saving: a daily time that doesn't exist on the day the clocks go
forward (02:30) runs at the same distance past the change (03:30); a time
that happens twice when they go back runs once, the first time. Either way
exactly one run per day.

The zone is an IANA name ("Europe/Berlin") or "local": this computer's own
rules, for when no IANA name is known (Windows doesn't expose one).
"""

from __future__ import annotations

import dataclasses
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LOCAL = "local"
MIN_INTERVAL_MINUTES = 15
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_FULL_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAYS = {**{d: i for i, d in enumerate(DAY_NAMES)}, **{d: i for i, d in enumerate(_FULL_DAYS)}}


class WhenError(ValueError):
    """A spec or time zone that can't be used; the message says why."""


@dataclasses.dataclass(frozen=True)
class When:
    """A parsed spec.

    Attributes:
        kind: "daily", "weekdays", "weekly" or "every".
        at: The time of day (not for "every").
        days: Weekdays it runs on, 0 = Monday.
        minutes: The interval, for "every".
    """

    kind: str
    at: time | None = None
    days: frozenset[int] = frozenset(range(7))
    minutes: int = 0


_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _parse_time(text: str) -> time:
    match = _TIME.match(text)
    if not match:
        raise WhenError(f"'{text}' isn't a time. Use 24-hour HH:MM, like 08:00 or 17:30.")
    return time(int(match.group(1)), int(match.group(2)))


def parse(spec: str) -> When:
    """Reads a spec (see the module docstring).

    Raises:
        WhenError: with a sentence saying what is wrong.
    """
    words = (spec or "").strip().lower().split()
    if not words:
        raise WhenError("Say when it should run, e.g. 'daily 08:00'.")
    kind = words[0]
    if kind in ("daily", "weekdays") and len(words) == 2:
        days = frozenset(range(7)) if kind == "daily" else frozenset(range(5))
        return When(kind, _parse_time(words[1]), days)
    if kind == "weekly" and len(words) == 3:
        days = set()
        for name in words[1].split(","):
            if name not in _DAYS:
                raise WhenError(f"'{name}' isn't a day. Use mon, tue, wed, thu, fri, sat or sun.")
            days.add(_DAYS[name])
        return When("weekly", _parse_time(words[2]), frozenset(days))
    if kind == "every" and len(words) == 3 and words[1].isdigit():
        n, unit = int(words[1]), words[2]
        if unit in ("minute", "minutes", "min", "mins"):
            minutes = n
        elif unit in ("hour", "hours"):
            minutes = n * 60
        else:
            raise WhenError("Use 'every N minutes' or 'every N hours'.")
        if minutes < MIN_INTERVAL_MINUTES:
            raise WhenError(f"The shortest interval is {MIN_INTERVAL_MINUTES} minutes.")
        if minutes > 24 * 60:
            raise WhenError("The longest interval is 24 hours; use 'daily' or 'weekly' beyond that.")
        return When("every", minutes=minutes)
    raise WhenError(
        "Use one of: 'daily 08:00', 'weekdays 08:00', 'weekly fri 17:00', 'every 2 hours', 'every 30 minutes'."
    )


def check_zone(name: str) -> str:
    """Returns `name` if it is a usable zone, else raises WhenError."""
    if name == LOCAL:
        return name
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise WhenError(f"Unknown time zone '{name}'.") from e
    return name


def default_zone() -> str:
    """This computer's zone as an IANA name when it can be found (TZ, or the
    /etc/localtime link on Linux and macOS), else "local"."""
    import os
    from pathlib import Path

    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            return check_zone(name)
        except WhenError:
            pass
    try:
        target = str(Path("/etc/localtime").resolve())
        if "zoneinfo/" in target:
            return check_zone(target.split("zoneinfo/", 1)[1])
    except (OSError, WhenError):
        pass
    return LOCAL


def _to_utc(day: date, at: time, zone: str) -> datetime:
    """A wall-clock time on a day in `zone`, as UTC (see the DST notes above)."""
    naive = datetime.combine(day, at)
    if zone == LOCAL:
        # A naive datetime's astimezone() reads it with the OS's own rules.
        return naive.astimezone(timezone.utc)
    local = naive.replace(tzinfo=ZoneInfo(zone))
    # A time skipped by the clocks going forward comes back from UTC as the
    # real time it means (02:30 -> 03:30); keep that, so it runs once.
    return local.astimezone(timezone.utc)


def _local_day(moment: datetime, zone: str) -> date:
    return local(moment, zone).date()


def _slots_on(spec: When, day: date, zone: str) -> list[datetime]:
    """Every run time on one local day, in UTC, earliest first."""
    if spec.kind != "every":
        return [_to_utc(day, spec.at, zone)] if day.weekday() in spec.days else []
    start = _to_utc(day, time(0, 0), zone)
    end = _to_utc(day + timedelta(days=1), time(0, 0), zone)
    step = timedelta(minutes=spec.minutes)
    out, at = [], start
    while at < end:
        out.append(at)
        at += step
    return out


def next_after(spec: When, zone: str, after: datetime) -> datetime:
    """The first run time strictly after `after` (aware), in UTC."""
    today = _local_day(after, zone)
    for offset in range(-1, 9):  # a week, and a day either side for zone skew
        for slot in _slots_on(spec, today + timedelta(days=offset), zone):
            if slot > after:
                return slot
    raise WhenError("No run time found in the next week.")  # can't happen with a valid spec


def last_at_or_before(spec: When, zone: str, moment: datetime) -> datetime | None:
    """The latest run time at or before `moment`, within the last 8 days."""
    today = _local_day(moment, zone)
    for offset in range(1, -9, -1):
        for slot in reversed(_slots_on(spec, today + timedelta(days=offset), zone)):
            if slot <= moment:
                return slot
    return None


def describe(spec: When) -> str:
    """The spec in words, for the UI: "Weekdays at 08:00"."""
    if spec.kind == "every":
        if spec.minutes % 60 == 0:
            hours = spec.minutes // 60
            return "Every hour" if hours == 1 else f"Every {hours} hours"
        return f"Every {spec.minutes} minutes"
    at = spec.at.strftime("%H:%M") if spec.at else ""
    if spec.kind == "daily":
        return f"Every day at {at}"
    if spec.kind == "weekdays":
        return f"Weekdays at {at}"
    names = ", ".join(DAY_NAMES[d].capitalize() for d in sorted(spec.days))
    return f"Every {names} at {at}"


def default_catch_up(spec: When) -> bool:
    """A missed daily or weekly run is worth doing late; a missed interval
    run isn't -- the next one is never far off."""
    return spec.kind != "every"


def local(moment: datetime, zone: str) -> datetime:
    """`moment` on the schedule's own clock, for showing it."""
    return moment.astimezone() if zone == LOCAL else moment.astimezone(ZoneInfo(zone))


def iso(moment: datetime) -> str:
    """How times are stored: UTC, to the second, so text order is time order."""
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def from_iso(text: str) -> datetime:
    return datetime.fromisoformat(text)
