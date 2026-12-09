"""Parser for the common forms of OSM `opening_hours`.

Supported: `24/7`; day selectors (`Mo`, `Mo-Fr`, `Sa-Mo`, `Mo,We,Fr`); one or more time
ranges (`09:00-12:00,14:00-18:00`); overnight ranges (`20:00-02:00`); `24:00`; `off` /
`closed`; several rules separated by `;` (a later rule replaces the days it names, as in
OSM); and a bare `PH off`, recorded as a caveat.

Everything else is reported as UNPARSED rather than guessed at: months, weeks, years,
sunrise/sunset, `PH` or `SH` selectors with times, open-ended `09:00+`, nth-weekday
`Su[1]`, `||` fallbacks, quoted comments, `open`/`unknown` states.

Why not a library: the model stores weekly windows, which would throw away the
date-specific rules a full evaluator (e.g. opening-hours-py) is good at. Revisit if the
UNPARSED rate for the target cities turns out to be high.
"""

import re
from datetime import time

from pydantic import BaseModel

from app.models.place import HoursParseStatus, HoursWindow, OpeningHours

_DAYS = ("mo", "tu", "we", "th", "fr", "sa", "su")
_ALL_DAYS = tuple(range(7))

_UNSUPPORTED = re.compile(
    r"""
    \b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec
        |sunrise|sunset|dawn|dusk|easter|week|sh|open|unknown)\b
    | [\[\]"+]
    | \|\|
    | \d{4}
    """,
    re.IGNORECASE | re.VERBOSE,
)
_PH_OFF = re.compile(r"ph (?:off|closed)", re.IGNORECASE)
_TIME_RANGE = r"\d{1,2}:\d{2}-\d{1,2}:\d{2}"
_RULE = re.compile(
    rf"^(?:(?P<days>[a-z][a-z,\- ]*?) )?(?P<body>off|closed|{_TIME_RANGE}(?:,{_TIME_RANGE})*)$",
    re.IGNORECASE,
)


class ParsedHours(BaseModel):
    status: HoursParseStatus
    hours: OpeningHours | None = None


class _Unparsed(Exception):
    pass


def parse_opening_hours(raw: str | None) -> ParsedHours:
    if raw is None or not raw.strip():
        return ParsedHours(status=HoursParseStatus.MISSING)
    try:
        return ParsedHours(status=HoursParseStatus.PARSED, hours=_parse(raw))
    except _Unparsed:
        return ParsedHours(status=HoursParseStatus.UNPARSED)


def _normalize(raw: str) -> str:
    text = raw.replace("–", "-").replace("—", "-")
    text = re.sub(r"\s*([-,])\s*", r"\1", text)  # "Mo - Fr", "09:00 - 17:00", "a, b"
    return re.sub(r"\s+", " ", text).strip()


def _parse(raw: str) -> OpeningHours:
    text = _normalize(raw)
    if text.lower() == "24/7":
        return _build({d: [(0, 1440)] for d in _ALL_DAYS}, ph_off=False)
    if _UNSUPPORTED.search(text):
        raise _Unparsed

    schedule: dict[int, list[tuple[int, int]]] = {}
    ph_off = False
    for rule in (part.strip() for part in text.split(";")):
        if not rule:
            continue
        if _PH_OFF.fullmatch(rule):
            ph_off = True
            continue
        match = _RULE.match(rule)
        if match is None:
            raise _Unparsed
        days = _parse_days(match["days"])
        body = match["body"].lower()
        intervals = [] if body in ("off", "closed") else _parse_intervals(body)
        for day in days:  # a later rule replaces the days it names
            schedule[day] = intervals
    return _build(schedule, ph_off)


def _parse_days(selector: str | None) -> list[int]:
    if selector is None:
        return list(_ALL_DAYS)
    days: list[int] = []
    for token in selector.lower().split(","):
        token = token.strip()
        if "-" in token:
            first, _, last = token.partition("-")
            start, end = _day_index(first), _day_index(last)
            span = (end - start) % 7  # wraps, e.g. Sa-Mo
            days.extend((start + i) % 7 for i in range(span + 1))
        else:
            days.append(_day_index(token))
    return days


def _day_index(token: str) -> int:
    if token not in _DAYS:
        raise _Unparsed
    return _DAYS.index(token)


def _parse_intervals(body: str) -> list[tuple[int, int]]:
    intervals = []
    for chunk in body.split(","):
        start_text, _, end_text = chunk.partition("-")
        start, end = _minutes(start_text), _minutes(end_text)
        if start == end:
            raise _Unparsed
        if end < start:  # overnight: closes the following day
            end += 1440
        intervals.append((start, end))
    return intervals


def _minutes(text: str) -> int:
    hours_text, _, minutes_text = text.partition(":")
    hours, minutes = int(hours_text), int(minutes_text)
    if minutes > 59 or hours > 24 or (hours == 24 and minutes != 0):
        raise _Unparsed
    return hours * 60 + minutes


def _build(schedule: dict[int, list[tuple[int, int]]], ph_off: bool) -> OpeningHours:
    windows = [
        HoursWindow(
            weekday=day,
            open=time(start // 60, start % 60),
            close=time((end % 1440) // 60, end % 60),
            close_next_day=end >= 1440,
        )
        for day, intervals in schedule.items()
        for start, end in intervals
    ]
    windows.sort(key=lambda w: (w.weekday, w.open))
    return OpeningHours(windows=windows, ph_off=ph_off)
