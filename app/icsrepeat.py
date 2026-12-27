"""Weekly repeats in an imported calendar: the dates an ``RRULE`` stands for (RFC 5545 section 3.3.10).

Only ``FREQ=WEEKLY`` with ``INTERVAL``, ``BYDAY``, ``COUNT``, ``UNTIL`` and ``WKST`` is followed. Everything here is
wall time in the series' own zone; ``icsio`` turns each date into local time and decides where the series ends.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.recurrence import MAX_YEAR

WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")          # as datetime.weekday() counts
MAX_INTERVAL = 520                                              # weeks
_PARTS = {"FREQ", "INTERVAL", "BYDAY", "COUNT", "UNTIL", "WKST"}
_NUMBER = re.compile(r"[0-9]{1,10}")
_UNTIL = re.compile(r"[0-9]{8}(T[0-9]{6}Z?)?")


def parse_weekly(text: str, start: datetime) -> dict | None:
    """``{interval, days, wkst, count, until}`` of a weekly rule for a series starting at ``start``, or None when it
    is not one that can be followed exactly (``until`` stays text, "" when there is none)."""
    rule = dict(piece.partition("=")[::2] for piece in text.strip().upper().split(";") if piece)
    if rule.get("FREQ") != "WEEKLY" or set(rule) - _PARTS:
        return None
    interval, count, until = rule.get("INTERVAL", "1"), rule.get("COUNT", ""), rule.get("UNTIL", "")
    days = rule["BYDAY"].split(",") if "BYDAY" in rule else [WEEKDAYS[start.weekday()]]
    wkst = rule.get("WKST", "MO")
    if not (_NUMBER.fullmatch(interval) and 1 <= int(interval) <= MAX_INTERVAL):
        return None
    if "COUNT" in rule and not (_NUMBER.fullmatch(count) and int(count) >= 1):
        return None
    if "UNTIL" in rule:
        if not _UNTIL.fullmatch(until):
            return None
        try:
            datetime.strptime(until[:8], "%Y%m%d")
        except ValueError:
            return None
    if wkst not in WEEKDAYS or any(d not in WEEKDAYS for d in days) or WEEKDAYS[start.weekday()] not in days:
        return None                       # a start that is not one of the rule's own days has no defined meaning
    return {"interval": int(interval), "days": {WEEKDAYS.index(d) for d in days}, "wkst": WEEKDAYS.index(wkst),
            "count": int(count) if count else None, "until": until}


def dates(rule: dict, start: datetime):
    """The series' wall times in order, ``start`` first. Stops at ``COUNT`` and the last year Compass knows;
    ``UNTIL`` is the caller's to apply, since it may need the zone."""
    week = start.date() - timedelta(days=(start.weekday() - rule["wkst"]) % 7)
    offsets = sorted((day - rule["wkst"]) % 7 for day in rule["days"])
    made = 0
    while True:
        for offset in offsets:
            day = week + timedelta(days=offset)
            if day < start.date():
                continue
            if day.year > MAX_YEAR or made == rule["count"]:
                return
            made += 1
            yield datetime.combine(day, start.time())
        week += timedelta(weeks=rule["interval"])
