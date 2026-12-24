"""Date helpers and expansion of weekly events into concrete occurrences.

All times are local wall-clock time (the computer's time zone, daylight saving included),
stored as naive ISO strings: dates ``YYYY-MM-DD`` and datetimes ``YYYY-MM-DDTHH:MM``.

Day-of-week numbering used everywhere in Compass: 0 = Sunday ... 6 = Saturday.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from app import localtime

LOCAL_TZ = localtime.LOCAL     # the computer's zone; see app/localtime.py
DATE_FMT = "%Y-%m-%d"
DT_FMT = "%Y-%m-%dT%H:%M"
MIN_YEAR, MAX_YEAR = 1970, 2100     # dates outside this range are rejected everywhere


def check_year(value):
    """Return ``value`` (a date or datetime) or raise ValueError if its year is out of range."""
    if not MIN_YEAR <= value.year <= MAX_YEAR:
        raise ValueError(f"year must be between {MIN_YEAR} and {MAX_YEAR}")
    return value


# --------------------------------------------------------------------------
# Parsing / formatting
# --------------------------------------------------------------------------

def now_local() -> datetime:
    """Current local wall time (the computer's time zone) as a naive datetime, truncated to the minute."""
    return localtime.now()


def parse_date(value) -> date:
    """Parse ``YYYY-MM-DD`` (also accepts date/datetime objects). Raises ValueError."""
    if isinstance(value, datetime):
        return check_year(value.date())
    if isinstance(value, date):
        return check_year(value)
    if not isinstance(value, str):
        raise ValueError(f"not a date: {value!r}")
    text = value.strip()
    if len(text) == 10:
        return check_year(date.fromisoformat(text))
    if len(text) > 10 and text[10] in "T ":
        return check_year(date.fromisoformat(text[:10]))
    raise ValueError(f"not a date: {value!r}")


def parse_dt(value) -> datetime:
    """Parse ``YYYY-MM-DDTHH:MM[:SS]`` into a naive datetime.

    A date-only string gives midnight. Offsets are converted to local time.
    Raises ValueError on bad input.
    """
    try:
        return check_year(_parse_dt(value))
    except OverflowError:
        raise ValueError(f"not a datetime: {value!r}") from None


def _parse_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(LOCAL_TZ).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if not isinstance(value, str):
        raise ValueError(f"not a datetime: {value!r}")
    text = value.strip().replace(" ", "T")
    if len(text) == 10:
        return datetime.combine(date.fromisoformat(text), time.min)
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(LOCAL_TZ).replace(tzinfo=None)
    return parsed


def parse_hm(value: str) -> time:
    """Parse ``HH:MM``. Raises ValueError."""
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise ValueError(f"not a HH:MM time: {value!r}")
    return time(int(value[:2]), int(value[3:]))


def fmt_date(d) -> str:
    return d.strftime(DATE_FMT)


def fmt_dt(dt: datetime) -> str:
    return dt.strftime(DT_FMT)


def dow(d) -> int:
    """Day of week with 0 = Sunday ... 6 = Saturday."""
    return (d.weekday() + 1) % 7


def week_start(d, start: int = 0) -> date:
    """The first day of the week containing ``d``. ``start`` is the ``week_start`` setting:
    0 = Sunday (default), 1 = Monday (any 0-6 day number works)."""
    if isinstance(d, datetime):
        d = d.date()
    return d - timedelta(days=(dow(d) - start) % 7)


def next_dow_on_or_after(d: date, target_dow: int) -> date:
    """First date >= ``d`` whose day of week is ``target_dow``."""
    return d + timedelta(days=(target_dow - dow(d)) % 7)


def next_dow_after(d: date, target_dow: int) -> date:
    """First date strictly after ``d`` whose day of week is ``target_dow``."""
    return next_dow_on_or_after(d + timedelta(days=1), target_dow)


def daterange(start: date, end: date):
    """Yield every date from start to end inclusive."""
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


# --------------------------------------------------------------------------
# Expansion
# --------------------------------------------------------------------------

def _overlaps(start: datetime, end: datetime, win_start: datetime, win_end: datetime) -> bool:
    """True if [start, end] touches the half-open window [win_start, win_end)."""
    if start >= win_end:
        return False
    return start >= win_start or end > win_start


def _make_occurrence(event: dict, occ_start: datetime, occ_end: datetime, original: date | None = None,
                     exception: dict | None = None) -> dict:
    """One occurrence. ``date`` and ``key`` always name the occurrence's ORIGINAL date, so attendance and reminders
    stay stable when one day of a weekly event is moved (``start``/``end`` then hold the new time)."""
    occ = {k: v for k, v in event.items() if k != "exceptions"}
    occ["event_id"] = event["id"]
    occ["start"] = fmt_dt(occ_start)
    occ["end"] = fmt_dt(occ_end)
    occ["date"] = fmt_date(original or occ_start.date())
    occ["key"] = f"event:{event['id']}:{occ['date']}"
    occ["recurring"] = event.get("recurrence") == "weekly"
    occ["moved"] = 0
    occ["skipped"] = 0
    if exception is not None:
        occ["exception_note"] = exception.get("note") or ""
    return occ


def _exception_map(event: dict, exceptions) -> dict:
    """``{date: exception row}`` for one event, from the ``exceptions`` argument (``{event_id: {date: row}}``) or the
    event's own ``exceptions`` key."""
    if exceptions is not None:
        return exceptions.get(event.get("id")) or {}
    return event.get("exceptions") or {}


def expand_events(events, range_start: date, range_end: date,
                  term_end: date | str | None = None, exceptions: dict | None = None,
                  include_skipped: bool = False) -> list[dict]:
    """Occurrences of ``events`` that overlap ``range_start`` .. ``range_end`` (inclusive).

    * ``recurrence == "none"``: a single occurrence if the event overlaps the range.
    * ``recurrence == "weekly"``: one occurrence on every date from the event's own
      start date that falls on one of ``days_of_week`` (0 = Sunday), up to
      ``repeat_until`` (inclusive), or ``term_end`` when the event has none, or the
      end of the range when neither is known.

    Each occurrence is a copy of the event dict with ``start``/``end`` replaced by the
    occurrence's datetimes plus ``event_id``, ``date``, ``key``, ``recurring``, ``moved`` and ``skipped``.
    Result is sorted by start time.

    One-day changes of a weekly event (table ``event_exceptions``) come from ``exceptions``
    (``{event_id: {date: row}}``) or from each event's own ``exceptions`` key (``db.with_exceptions``). An
    exception on a date that is not a real occurrence is ignored. A ``skip`` removes that day (with
    ``include_skipped`` it is kept, marked ``skipped`` = 1, at its normal time, so a calendar can show a ghost). A
    ``move`` puts the occurrence at ``new_start`` .. ``new_end``, possibly on another day, marked ``moved`` = 1 and
    carrying ``original_start`` / ``original_end``; its ``date`` and ``key`` stay those of the original day.
    """
    window_start = datetime.combine(range_start, time.min)
    window_end = datetime.combine(range_end + timedelta(days=1), time.min)
    term_end_date = parse_date(term_end) if term_end else None
    out: list[dict] = []

    for event in events:
        try:
            ev_start = parse_dt(event["start"])
            ev_end = parse_dt(event["end"])
        except (KeyError, ValueError):
            continue
        duration = max(ev_end - ev_start, timedelta(0))

        if event.get("recurrence") == "weekly":
            days = {int(x) for x in (event.get("days_of_week") or [])}
            if not days:
                continue
            until = event.get("repeat_until")
            cap = parse_date(until) if until else term_end_date

            def real(d: date) -> bool:
                return d >= ev_start.date() and dow(d) in days and (cap is None or d <= cap)

            changes = {d: x for d, x in _exception_map(event, exceptions).items()
                       if x.get("action") in ("skip", "move") and _is_date(d) and real(parse_date(d))}
            last = range_end if cap is None else min(range_end, cap)
            first = max(ev_start.date(), range_start - timedelta(days=duration.days + 1))
            for d in daterange(first, last):
                if dow(d) not in days or fmt_date(d) in changes:
                    continue
                occ_start = datetime.combine(d, ev_start.time())
                occ_end = occ_start + duration
                if _overlaps(occ_start, occ_end, window_start, window_end):
                    out.append(_make_occurrence(event, occ_start, occ_end))
            for ds, change in changes.items():
                d = parse_date(ds)
                occ_start = datetime.combine(d, ev_start.time())
                occ_end = occ_start + duration
                if change["action"] == "skip":
                    if include_skipped and _overlaps(occ_start, occ_end, window_start, window_end):
                        occ = _make_occurrence(event, occ_start, occ_end, exception=change)
                        occ["skipped"] = 1
                        out.append(occ)
                    continue
                try:
                    new_start, new_end = parse_dt(change["new_start"]), parse_dt(change["new_end"])
                except (KeyError, ValueError, TypeError):
                    new_start = None
                if new_start is None or new_end < new_start:
                    if _overlaps(occ_start, occ_end, window_start, window_end):
                        out.append(_make_occurrence(event, occ_start, occ_end))      # unreadable move: ignore it
                    continue
                if _overlaps(new_start, new_end, window_start, window_end):
                    occ = _make_occurrence(event, new_start, new_end, original=d, exception=change)
                    occ["moved"] = 1
                    occ["original_start"] = fmt_dt(occ_start)
                    occ["original_end"] = fmt_dt(occ_end)
                    out.append(occ)
        else:
            if _overlaps(ev_start, ev_end, window_start, window_end):
                out.append(_make_occurrence(event, ev_start, ev_end))

    out.sort(key=lambda o: (o["start"], o["event_id"]))
    return out


def _is_date(value) -> bool:
    try:
        parse_date(value)
        return isinstance(value, str) and len(value) == 10
    except ValueError:
        return False


def find_occurrence(event: dict, day, term_end=None, include_skipped: bool = False,
                    exceptions: dict | None = None) -> dict | None:
    """The occurrence of ``event`` whose ORIGINAL date is ``day`` (a date or ``YYYY-MM-DD``), or None.

    Unlike ``expand_events`` over a one-day range this also finds an occurrence that was moved to another day. A
    skipped occurrence is only returned with ``include_skipped``.
    """
    d = parse_date(day)
    low = high = d
    change = _exception_map(event, exceptions).get(fmt_date(d))
    if change and change.get("action") == "move":
        try:
            low = min(low, parse_dt(change["new_start"]).date())
            high = max(high, parse_dt(change["new_end"]).date())
        except (KeyError, ValueError, TypeError):
            pass
    for occ in expand_events([event], low, high, term_end, exceptions, include_skipped):
        if occ["date"] == fmt_date(d):
            return occ
    return None
