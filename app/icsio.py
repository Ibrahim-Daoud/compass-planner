"""iCalendar (RFC 5545) export and Moodle-style import.

Export writes UTC times (converted from local wall time with the computer's zone, daylight
saving included), CRLF line endings, 75-octet line
folding, escaped text, stable UIDs (from ``db.export_keys``) and VALARMs derived from ``reminder_leads``.
A deadline has no DTEND, an exam lasts its length (all day when only its date is known), and a postponed
assessment is left out, as is the task Compass made to prepare an assessment that is listed on the same date.

Import parses folded lines, ``DTSTART;VALUE=DATE``, ``TZID=`` parameters and ``Z``
times. ``Z``, ``UTC`` and ``TZID`` times are converted to local time, a ``TZID`` by the rules
in the file's own ``VTIMEZONE``; one the file cannot answer is kept as written and counted.
Times with no zone are local. Every importable VEVENT becomes an assessment keyed by its UID,
so re-importing the same file changes nothing.

A weekly series (``icsrepeat``) is expanded. A timed one with a length that is not a piece of work is a class: one
weekly event in the app's calendar (one event a date when it is not every week). Any other is one assessment a date.
Other repeats come in as their first date.
"""

from __future__ import annotations

import bisect
import hashlib
import re
from collections import Counter
from datetime import datetime, time, timedelta

from app import engine, icsrepeat, localtime
from app import recurrence as rc
from app.recurrence import fmt_date, fmt_dt, parse_date, parse_dt

UID_DOMAIN = "compass.local"
PRODID = "-//Compass//Study Platform//EN"
UTC_ZONES = {"UTC", "GMT", "Z", "ETC/UTC", "ETC/GMT", "UCT"}
CRLF = "\r\n"
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")      # no content line may hold these; a tab may


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------

def escape_text(value: str) -> str:
    """Escape a TEXT value (RFC 5545 section 3.3.11)."""
    return (value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def unescape_text(value: str) -> str:
    out, i = [], 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append("\n" if nxt in "nN" else nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def fold_line(line: str) -> str:
    """Fold a content line so no physical line exceeds 75 octets (UTF-8 safe)."""
    if len(line.encode("utf-8")) <= 75:
        return line
    parts: list[str] = []
    cur, cur_bytes, limit = "", 0, 75
    for ch in line:
        size = len(ch.encode("utf-8"))
        if cur_bytes + size > limit:
            parts.append(cur)
            cur, cur_bytes, limit = ch, size, 74   # continuation lines start with a space
        else:
            cur += ch
            cur_bytes += size
    parts.append(cur)
    return (CRLF + " ").join(parts)


def unfold(text: str) -> list[str]:
    lines: list[list[str]] = []          # the pieces of each line, joined once: += per piece is quadratic
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1].append(raw[1:])
        elif raw.strip():
            lines.append([raw])
    return ["".join(pieces) for pieces in lines]


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

def _utc(dt: datetime) -> str:
    return localtime.to_utc(dt).strftime("%Y%m%dT%H%M%SZ")


def _vevent(uid: str, summary: str, start: datetime, end: datetime, now: datetime, *,
            all_day=False, description="", location="", categories="", tentative=False,
            transparent=False, leads=()) -> list[str]:
    lines = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{_utc(now)}"]
    if all_day:
        last = end.date()
        if end.time() == time.min:           # an end at 00:00 is the start of that day, not a day of its own
            last -= timedelta(days=1)
        last = max(last, start.date())
        lines.append(f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}")
        lines.append(f"DTEND;VALUE=DATE:{(last + timedelta(days=1)).strftime('%Y%m%d')}")
    else:
        begin, finish = _utc(start), _utc(end)
        lines.append(f"DTSTART:{begin}")
        if finish > begin:                   # RFC 5545: DTEND is later than DTSTART, or left out
            lines.append(f"DTEND:{finish}")
    lines.append(f"SUMMARY:{escape_text(summary)}")
    if description:
        lines.append(f"DESCRIPTION:{escape_text(description)}")
    if location:
        lines.append(f"LOCATION:{escape_text(location)}")
    if categories:
        lines.append(f"CATEGORIES:{escape_text(categories)}")
    lines.append("STATUS:TENTATIVE" if tentative else "STATUS:CONFIRMED")
    lines.append("TRANSP:TRANSPARENT" if (transparent or tentative) else "TRANSP:OPAQUE")
    if not tentative:
        related = ";RELATED=END" if all_day else ""       # a date is due at its end, not at the midnight it starts
        for minutes in leads:
            lines += ["BEGIN:VALARM", "ACTION:DISPLAY",
                      f"DESCRIPTION:{escape_text(summary)}",
                      f"TRIGGER{related}:-PT{int(minutes)}M", "END:VALARM"]
    lines.append("END:VEVENT")
    return lines


def export_ics(data: dict, now: datetime, scope: str = "all") -> str:
    """Build the calendar. ``scope`` is ``all`` or ``academic`` (course events, exams,
    assessments and academic tasks only)."""
    if scope not in ("all", "academic"):
        raise ValueError("scope must be 'all' or 'academic'")
    settings = data.get("settings", {})
    courses = {c["id"]: c for c in data.get("courses", [])}
    archived = {i for i, c in courses.items() if c.get("archived")}       # hidden here; their data stays
    keys = data.get("export_keys") or {}        # db.export_keys; without them (tests) the row number stands in

    def key(kind, row_id):
        return keys.get(kind, {}).get(row_id, row_id)

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", "X-WR-CALNAME:Compass"]

    # ---- fixed events ------------------------------------------------------
    events = [e for e in data.get("events", []) if e.get("course_id") not in archived]
    if scope == "academic":
        events = [e for e in events
                  if e.get("course_id") in courses or e.get("kind") in ("lecture", "lab", "exam", "course")]
    if events:
        try:
            term_end = parse_date(engine.setting(settings, "term_end"))
        except (ValueError, TypeError):          # no term end set: weekly events stop at their own end date
            term_end = None
        first = min(parse_dt(e["start"]).date() for e in events)
        if term_end is None and any(e.get("recurrence") == "weekly" and not e.get("repeat_until") for e in events):
            term_end = max(first, now.date()) + timedelta(days=112)      # open-ended weekly events: 16 weeks ahead
        last = max(([term_end] if term_end else []) + [parse_dt(e["end"]).date() for e in events]
                   + [parse_date(e["repeat_until"]) for e in events if e.get("repeat_until")])
        moved = _moved_dates(events)            # a class moved outside those dates is still a class
        first, last = min([first, *moved]), max([last, *moved])
        for occ in rc.expand_events(events, first, last, term_end):
            course = courses.get(occ.get("course_id"))
            # Only a weekly event has its date in the name: a one-off one that is moved must stay the same event.
            day = f"-{occ['date'].replace('-', '')}" if occ["recurring"] else ""
            uid = f"compass-event-{key('event', occ['event_id'])}{day}@{UID_DOMAIN}"
            leads = engine.leads_for(settings, engine.lead_key_for_event(occ.get("kind")))
            lines += _vevent(
                uid, occ["title"], parse_dt(occ["start"]), parse_dt(occ["end"]), now,
                all_day=bool(occ.get("all_day")), description=occ.get("notes") or "",
                location=occ.get("location") or "", categories=course["code"] if course else "",
                tentative=not occ.get("confirmed", 1), leads=() if occ.get("all_day") else leads)

    # ---- assessments -----------------------------------------------------------
    listed = {}
    for a in data.get("assessments", []):
        if a.get("status") not in ("upcoming", "missed") or a.get("course_id") in archived:
            continue
        listed[a["id"]] = a["due"]
        if a.get("status") == "upcoming" and a.get("postponed"):     # D18: its old date is not when it happens
            continue
        course = courses.get(a.get("course_id"))
        due = parse_dt(a["due"])
        uid = a.get("uid") or f"compass-assessment-{key('assessment', a['id'])}@{UID_DOMAIN}"
        desc = " ".join(x for x in (
            f"Weight {a['weight']:g}%." if a.get("weight") is not None else "",
            a.get("notes") or "") if x)
        # An exam starts at ``due`` and lasts its length; one with only a date (23:59, no length) is the whole day.
        date_only = (a.get("type") in engine.EXAM_TYPES and not a.get("duration_min")
                     and (due.hour, due.minute) == (23, 59))
        lines += _vevent(uid, a["title"], due, engine.exam_end(a) or due, now, all_day=date_only, description=desc,
                         categories=course["code"] if course else "",
                         leads=engine.leads_for(settings, engine.lead_key_for_assessment(a.get("type"))))

    # ---- dated tasks -------------------------------------------------------------
    for t in data.get("tasks", []):
        if t.get("status") not in ("todo", "doing") or not t.get("due") or t.get("course_id") in archived:
            continue
        if scope == "academic" and t.get("category") != "academic":
            continue
        # "Prepare: ..." on the date of its assessment is one deadline, not two (and none while that is postponed).
        # A study session, a task typed by hand and one moved to its own date stay.
        if engine._is_its_assessment(t, listed):
            continue
        course = courses.get(t.get("course_id"))
        due = parse_dt(t["due"])
        lines += _vevent(f"compass-task-{key('task', t['id'])}@{UID_DOMAIN}", "Task: " + t["title"], due, due, now,
                         description=t.get("notes") or "", transparent=True,
                         categories=course["code"] if course else "",
                         leads=engine.leads_for(settings, "default"))

    lines.append("END:VCALENDAR")
    return CRLF.join(fold_line(_CONTROL.sub("", line)) for line in lines) + CRLF


def _moved_dates(events: list[dict]) -> list:
    """The days that one-day moves of weekly events go to."""
    days = []
    for event in events:
        for change in (event.get("exceptions") or {}).values():
            if change.get("action") == "move":
                for value in (change.get("new_start"), change.get("new_end")):
                    try:
                        days.append(parse_dt(value).date())
                    except ValueError:
                        pass                     # expand_events leaves such a move alone too
    return days


# --------------------------------------------------------------------------
# Import: parsing
# --------------------------------------------------------------------------

def _split_unquoted(text: str, sep: str, maxsplit: int = -1) -> list[str]:
    parts, cur, quoted = [], [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if ch == sep and not quoted and (maxsplit < 0 or len(parts) < maxsplit):
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def parse_property(line: str):
    """``NAME;PARAM=x:value`` -> (NAME, {PARAM: x}, value)."""
    head_value = _split_unquoted(line, ":", 1)
    if len(head_value) != 2:
        return None
    pieces = _split_unquoted(head_value[0], ";")
    params = {}
    for piece in pieces[1:]:
        key, _, val = piece.partition("=")
        params[key.strip().upper()] = val.strip().strip('"')
    return pieces[0].strip().upper(), params, head_value[1]


# --------------------------------------------------------------------------
# Time zones: the offset rules a file carries in its own VTIMEZONE blocks
# --------------------------------------------------------------------------

# Windows has no zone database, and Outlook names its zones in Windows' own words, so the file's rules are the only
# ones used. Anything they cannot answer is reported, never guessed.
MAX_OBSERVANCES = 200             # STANDARD / DAYLIGHT parts of one zone
MAX_RDATES = 400
_OFFSET = re.compile(r"^([+-])(\d{2})(\d{2})(\d{2})?$")
_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")          # as datetime.weekday() counts
_BYDAY = re.compile(r"^([+-]?\d)?(MO|TU|WE|TH|FR|SA|SU)$")
_RULE_PARTS = {"FREQ", "INTERVAL", "BYMONTH", "BYDAY", "BYMONTHDAY", "UNTIL", "COUNT", "WKST"}


def _naive(value: str) -> datetime:
    v = value.strip().rstrip("Zz")
    return datetime.strptime(v, "%Y%m%dT%H%M%S" if len(v) >= 15 else "%Y%m%dT%H%M")


def _offset(value: str) -> timedelta:
    m = _OFFSET.match(value.strip())
    if not m:
        raise ValueError("not a UTC offset")
    sign, hours, minutes, seconds = m.groups()
    delta = timedelta(hours=int(hours), minutes=int(minutes), seconds=int(seconds or 0))
    return -delta if sign == "-" else delta


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> datetime:
    """The ``n``-th such weekday of the month; negative counts from the end."""
    if n > 0:
        first = datetime(year, month, 1)
        day = first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    else:
        last = datetime(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        day = last - timedelta(days=(last.weekday() - weekday) % 7 + 7 * (-n - 1))
    if day.month != month:
        raise ValueError("no such day")
    return day


def _rule_onset(rule: dict, start: datetime, year: int) -> datetime | None:
    """When a yearly ``RRULE`` fires in ``year``."""
    month = int(rule.get("BYMONTH") or start.month)
    by_day, by_monthday = rule.get("BYDAY"), rule.get("BYMONTHDAY")
    if by_day:
        m = _BYDAY.match(by_day)
        if not m:
            raise ValueError("unsupported BYDAY")
        weekday = _WEEKDAYS.index(m.group(2))
        if m.group(1):
            day = _nth_weekday(year, month, weekday, int(m.group(1)))
        else:                       # "the Sunday among these days of the month"
            days = [datetime(year, month, int(d)) for d in (by_monthday or "").split(",")]
            day = next((d for d in days if d.weekday() == weekday), None)
            if day is None:
                return None
    else:
        day = datetime(year, month, int(by_monthday or start.day))
    return day.replace(hour=start.hour, minute=start.minute, second=start.second)


def _onsets(part: dict, wall: datetime) -> list[datetime]:
    """The moments at which one STANDARD / DAYLIGHT part takes over, enough of them to answer for any time in
    ``wall``'s year. Raises ValueError for rules that are not understood."""
    start = _naive(part["DTSTART"])
    found = [start]
    for value in part.get("RDATE", []):
        found.append(_naive(value))
    if "RRULE" in part:
        rule = dict(piece.split("=", 1) for piece in part["RRULE"].upper().split(";") if piece)
        if set(rule) - _RULE_PARTS or rule.get("FREQ") != "YEARLY" or rule.get("INTERVAL", "1") != "1":
            raise ValueError("unsupported rule")
        years = {wall.year, wall.year - 1}
        until = _naive(rule["UNTIL"]) if "T" in rule.get("UNTIL", "") else None
        if rule.get("UNTIL") and until is None:
            until = datetime.strptime(rule["UNTIL"][:8], "%Y%m%d").replace(hour=23, minute=59)
        if until is not None:
            years |= {until.year, until.year - 1}
        count = int(rule["COUNT"]) if "COUNT" in rule else None
        if count is not None:
            years |= {start.year + count - 1, start.year + count - 2}
        for year in years:
            if year < start.year or year > wall.year or (count is not None and year >= start.year + count):
                continue
            onset = _rule_onset(rule, start, year)
            if onset is None or onset < start:
                continue
            if until is not None:
                in_utc = rule["UNTIL"].endswith("Z")
                if (onset - _offset(part["TZOFFSETFROM"]) if in_utc else onset) > until:
                    continue
            found.append(onset)
    return found


def _changes(parts: list[dict], year: int):
    """``(onsets, offsets, offset before them)`` of a zone, sorted, for times in ``year``; None if unreadable."""
    if not parts or len(parts) > MAX_OBSERVANCES or sum(len(p.get("RDATE", [])) for p in parts) > MAX_RDATES:
        return None
    try:
        end = datetime(year, 12, 31, 23, 59, 59)
        found = []
        for part in parts:
            after = _offset(part["TZOFFSETTO"])
            found += [(onset, after) for onset in _onsets(part, end)]
        found.sort(key=lambda change: change[0])
        before = _offset(min(parts, key=lambda p: _naive(p["DTSTART"]))["TZOFFSETFROM"])
        return [onset for onset, _ in found], [after for _, after in found], before
    except (KeyError, ValueError, OverflowError):
        return None


def zone_offset(zones: dict, tzid: str, wall: datetime) -> timedelta | None:
    """The offset from UTC in force at ``wall`` in the zone ``tzid`` of the file, or None when its rules cannot
    answer. ``zones`` is ``{TZID: {"parts": [...], "years": {}}}``; a year is worked out once."""
    zone = zones.get(tzid)
    if zone is None:
        return None
    if wall.year not in zone["years"]:
        zone["years"][wall.year] = _changes(zone["parts"], wall.year)
    changes = zone["years"][wall.year]
    if changes is None:
        return None
    onsets, offsets, before = changes
    index = bisect.bisect_right(onsets, wall)
    return offsets[index - 1] if index else before


def _to_local(wall: datetime, tzid: str, zones: dict) -> tuple[datetime, bool]:
    """``wall`` in the zone ``tzid`` ("" = already local) -> (local time, zone_unknown). Raises ValueError."""
    local, unknown = wall, False
    try:
        if tzid.upper() in UTC_ZONES:
            local = localtime.from_utc(wall)
        elif tzid:
            offset = zone_offset(zones, tzid, wall)
            if offset is None:
                unknown = True
            else:
                local = localtime.from_utc(wall - offset)
    except OverflowError:
        raise ValueError("date out of range") from None
    return rc.check_year(local), unknown


def _zone_of(value: str, params: dict) -> str:
    return "UTC" if value.strip().endswith(("Z", "z")) else params.get("TZID", "")


def _parse_time(value: str, params: dict, zones: dict | None = None):
    """-> (local naive datetime, is_date_only, zone_unknown). Raises ValueError. ``zones`` as ``zone_offset``;
    ``zone_unknown`` says the time named a zone that could not be worked out and was kept as written."""
    v = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or (len(v) == 8 and v.isdigit()):
        return rc.check_year(datetime.strptime(v[:8], "%Y%m%d")), True, False
    local, unknown = _to_local(_naive(v), _zone_of(v, params), zones or {})
    return local, False, unknown


def _finish_event(event: dict, zones: dict) -> None:
    """Read the times once every VTIMEZONE of the file is known (they may come after the events)."""
    start, end, duration = event.pop("_start"), event.pop("_end"), event.pop("_duration")
    exdates, recurrence_id = event.pop("_exdates"), event.pop("_rid")
    if start is not None:
        try:
            event["start"], event["all_day"], event["zone_unknown"] = _parse_time(*start, zones)
            # A series is counted in its own zone: the wall time as written, and the zone it was written in.
            event["wall"], event["tzid"] = ((event["start"], "") if event["all_day"]
                                            else (_naive(start[0]), _zone_of(*start)))
        except ValueError:
            event["start"] = None
    if end is not None:
        try:
            value, date_only, _ = _parse_time(*end, zones)
            event["end"] = value - timedelta(days=1) if date_only else value
        except (ValueError, OverflowError):
            pass
    if event["end"] is None and event["start"] is not None and duration is not None:
        try:
            event["end"] = event["start"] + duration
        except OverflowError:
            pass
    for value, params in exdates:
        try:
            event["exdates"].append(_parse_time(value, params, zones)[:2])
        except ValueError:
            pass
    if recurrence_id is not None:
        try:
            event["recurrence_id"] = _parse_time(*recurrence_id, zones)[:2]
        except ValueError:
            pass
    event["zones"] = zones


MAX_DESCRIPTION = 20_000          # characters of an imported description that are looked at (notes keep 500)
MAX_EXDATES = 2_000               # left-out dates read from one event

# A weekly series is bounded, so a hand-made file cannot make the import run for ever or fill the database.
OPEN_WEEKS = 26                   # how far a series with no end goes when no end of term is set
MAX_SERIES_DATES = 10_000         # dates walked for one series (past ones included), and for one file
MAX_FILE_DATES = 50_000
MAX_SERIES_ITEMS = 200            # dates one series, and all of one file, may bring in from today on
MAX_FILE_ITEMS = 500             # each new assessment is also planned for, so this is what an import can take
MAX_FILE_CLASSES = 2_000          # classes listed date by date are not planned for, so a year of them fits

_DURATION = re.compile(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def _parse_duration(value: str) -> timedelta | None:
    m = _DURATION.match(value.strip().upper())
    if not m:
        return None
    sign, weeks, days, hours, minutes, seconds = m.groups()
    delta = timedelta(weeks=int(weeks or 0), days=int(days or 0), hours=int(hours or 0),
                      minutes=int(minutes or 0), seconds=int(seconds or 0))
    return -delta if sign == "-" else delta


def parse_ics(text: str) -> list[dict]:
    """Parse VEVENTs. Each result has uid, summary, description, location, categories
    (list), start, end (local naive datetimes; end may be None), all_day, cancelled, repeats,
    instance, zone_unknown and own_file (the file is a Compass export). ``start`` is None when DTSTART is missing or unreadable.

    For series: rrule, rdate, exdates (``(local, date_only)``), recurrence_id (the same pair or None), ``range``
    (the change is for that date and all later ones) and, with a start, wall / tzid / zones (the start as written)."""
    events: list[dict] = []
    current: dict | None = None
    alarm_depth = 0
    own_file = False
    zones: dict[str, dict] = {}
    zone: dict | None = None             # the VTIMEZONE being read, and its STANDARD / DAYLIGHT part
    part: dict | None = None
    for line in unfold(text):
        prop = parse_property(line)
        if prop is None:
            continue
        name, params, value = prop
        if name == "BEGIN":
            kind = value.strip().upper()
            if kind == "VEVENT":
                current = {"uid": "", "summary": "", "description": "", "location": "",
                           "categories": [], "start": None, "end": None, "all_day": False,
                           "cancelled": False, "repeats": False, "instance": False, "zone_unknown": False,
                           "rrule": "", "rdate": False, "exdates": [], "recurrence_id": None, "range": False,
                           "_start": None, "_end": None, "_duration": None, "_exdates": [], "_rid": None}
            elif current is not None and kind == "VALARM":
                alarm_depth += 1
            elif current is None and kind == "VTIMEZONE":
                zone = {"tzid": "", "parts": []}
            elif zone is not None and kind in ("STANDARD", "DAYLIGHT"):
                part = {}
            continue
        if name == "END":
            kind = value.strip().upper()
            if kind == "VALARM" and alarm_depth:
                alarm_depth -= 1
            elif kind == "VEVENT" and current is not None:
                events.append(current)
                current = None
            elif kind == "VTIMEZONE" and zone is not None:
                zones[zone["tzid"]] = {"parts": zone["parts"], "years": {}}
                zone = part = None
            elif kind in ("STANDARD", "DAYLIGHT") and zone is not None and part is not None:
                zone["parts"].append(part)
                part = None
            continue
        if zone is not None:
            if part is None:
                if name == "TZID":
                    zone["tzid"] = unescape_text(value).strip()
            elif name == "RDATE":
                part.setdefault("RDATE", []).extend(value.split(","))
            else:
                part[name] = value.strip()
            continue
        if name == "PRODID" and current is None:
            own_file = value.strip() == PRODID
        if current is None or alarm_depth:
            continue
        if name == "UID":
            current["uid"] = value.strip()
        elif name == "SUMMARY":
            current["summary"] = unescape_text(value).strip()
        elif name == "DESCRIPTION":
            current["description"] = unescape_text(value).strip()[:MAX_DESCRIPTION]
        elif name == "LOCATION":
            current["location"] = unescape_text(value).strip()
        elif name == "CATEGORIES":
            current["categories"] += [unescape_text(c).strip()
                                      for c in _split_unquoted(value, ",") if c.strip()]
        elif name == "DTSTART":
            current["_start"] = (value, params)
        elif name == "DTEND":
            current["_end"] = (value, params)
        elif name == "STATUS":
            current["cancelled"] = value.strip().upper() == "CANCELLED"
        elif name == "RRULE":
            current["repeats"] = True
            current["rrule"] = "several" if current["rrule"] else value.strip()      # two rules: not followed
        elif name in ("RDATE", "EXRULE"):
            current["repeats"] = current["repeats"] or name == "RDATE"
            current["rdate"] = True
        elif name == "EXDATE":
            room = MAX_EXDATES - len(current["_exdates"])
            current["_exdates"] += [(v, params) for v in value.split(",", room)[:room]]
        elif name == "RECURRENCE-ID":
            current["instance"] = True
            current["_rid"] = (value, params)
            current["range"] = params.get("RANGE", "").upper() == "THISANDFUTURE"
        elif name == "DURATION":
            current["_duration"] = _parse_duration(value)
    for event in events:
        _finish_event(event, zones)
        event["own_file"] = own_file
    return events


# --------------------------------------------------------------------------
# Import: mapping to assessments
# --------------------------------------------------------------------------

_CODE = re.compile(r"^([A-Za-z]+)\s*[-_ ]?\s*(\d+)\s*[-_ ]?\s*(L|LAB)?$", re.IGNORECASE)


def course_pattern(code: str, lab_apart: bool = True) -> re.Pattern:
    """Regex that finds a course code in free text: ``SW 614``, ``SW614``, and for labs
    ``SW 614 L`` / ``SW614L`` / ``SW 614 Lab``. A lecture code never matches its lab, unless ``lab_apart`` is False."""
    m = _CODE.match((code or "").strip())
    if not m:
        words = r"\s*".join(re.escape(w) for w in (code or "").split())
        return re.compile(rf"(?<![A-Za-z0-9]){words}(?![A-Za-z0-9])", re.IGNORECASE)
    prefix, number, lab = m.groups()
    base = rf"(?<![A-Za-z0-9]){re.escape(prefix)}[\s\-_]*{number}(?![0-9])"
    if lab:
        return re.compile(base + r"[\s\-_]*(?:L|LABS?)(?![A-Za-z0-9])", re.IGNORECASE)
    if not lab_apart:
        return re.compile(base, re.IGNORECASE)
    return re.compile(base + r"(?![\s\-_]*(?:L|LABS?)(?![A-Za-z0-9]))", re.IGNORECASE)


def course_patterns(courses: list[dict]) -> list[tuple[dict, re.Pattern]]:
    """``[(course, pattern)]``. A lab is a course of its own ("SW 614 L") only where the list has one; otherwise
    "CS 101 Lab" is the CS 101 course, whose lab is one of its class times."""
    parsed = [(c, _CODE.match((c.get("code") or "").strip())) for c in courses]
    labs = {(m.group(1).upper(), m.group(2)) for c, m in parsed if m and m.group(3) and not c.get("archived")}
    return [(c, course_pattern(c["code"], lab_apart=not m or bool(m.group(3)) or (m.group(1).upper(), m.group(2)) in labs))
            for c, m in parsed]


def match_course(fields: list[str], courses: list[dict], crn_field: str = "") -> dict | None:
    """Course whose code appears first in the first field that contains any code.
    ``fields`` are searched in order (categories, summary, description); a CRN in
    ``crn_field`` is a last resort."""
    candidates = course_patterns([c for c in courses if not c.get("archived")])
    for field in fields:
        best = None
        for course, pattern in candidates:
            m = pattern.search(field or "")
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), course)
        if best:
            return best[1]
    if crn_field:
        for course in courses:
            crn = (course.get("crn") or "").strip()
            if crn and re.search(rf"(?<!\d){re.escape(crn)}(?!\d)", crn_field):
                return course
    return None


def guess_type(summary: str) -> str:
    s = summary.lower()
    if "project" in s:
        return "project"
    if "midterm" in s or "mid-term" in s:
        return "midterm"
    if re.search(r"\bexam\b|\bfinal\b", s) and not re.search(r"presentation", s):
        return "final" if "final" in s else "exam"
    if "quiz" in s:
        return "quiz"
    if "presentation" in s or re.search(r"\bpresent\b", s):
        return "presentation"
    if "project" in s:
        return "project"
    if re.search(r"\blab\b|report", s):
        return "lab_report"
    if re.search(r"assignment|homework|\bhw\b|problem set|\bpset\b", s):
        return "assignment"
    if re.search(r"\bfinal\b", s):
        return "final"
    return "other"


# No leading \s* here: with one, a long run of spaces was tried from every position in it (cubic time).
_SUFFIX = re.compile(r"\b(is due|are due|closes|is closing|due)$", re.IGNORECASE)
_OPENS = re.compile(r"\b(opens?|is opened|is opening|opening)\s*$", re.IGNORECASE)


def clean_title(summary: str) -> str:
    """Strip Moodle's ``is due`` / ``closes`` suffix."""
    text = summary.strip()
    found = _SUFFIX.search(text)
    if not found:
        return text
    title = text[:found.start()].rstrip()
    if title.endswith(("-", ":")):
        title = title[:-1].rstrip()
    return title or text


def is_opening_event(summary: str) -> bool:
    return bool(_OPENS.search(summary.strip()))


def _synthetic_uid(event: dict) -> str:
    start = event["start"].isoformat() if event.get("start") else ""
    digest = hashlib.sha1(f"{event.get('summary', '')}|{start}".encode("utf-8")).hexdigest()[:16]
    return f"import-{digest}@compass.import"


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^<>]+>", " ", text)).strip()      # [^<>]: [^>] is quadratic on "<<<<"


def _follow_calendar(existing: dict, title: str, due: str) -> tuple[dict, dict]:
    """``(marks, changes)`` for an assessment that is already here. A field is updated only when the calendar's value
    differs from the one seen at the last import: a title or due date the user edited by hand is left alone. The
    "last seen" markers always follow the calendar."""
    marks, changes = {}, {}
    if existing.get("import_title") != title:
        marks["import_title"] = title
        if existing.get("title") != title:
            changes["title"] = title
    if existing.get("import_due") != due:
        marks["import_due"] = due
        if existing.get("due") != due:
            changes["due"] = due
    return marks, changes


def _take_existing(plan: dict, existing: dict, title: str, due: str) -> None:
    marks, changes = _follow_calendar(existing, title, due)
    if marks:
        plan["remembered"].append((existing["id"], marks))
    if changes:
        plan["updates"].append((existing["id"], changes))
    else:
        plan["skipped"] += 1


def _assessment(ev: dict, course: dict, uid: str, title: str, due: str) -> dict:
    return {"course_id": course["id"], "type": guess_type(title), "title": title, "due": due, "uid": uid,
            "notes": _strip_html(ev["description"])[:500]}


_LAB = re.compile(r"\b(lab|laboratory)\b", re.IGNORECASE)


def _is_class(ev: dict) -> bool:
    """A timed event of up to a day that does not read as work to hand in or sit: a lecture, a tutorial.
    Never in a Compass export: its classes have a UID of Compass's own, so what is left there is an assessment."""
    if ev.get("own_file") or ev["all_day"] or ev["end"] is None or not timedelta(0) < ev["end"] - ev["start"] <= timedelta(days=1):
        return False
    title = clean_title(ev["summary"])
    lab_session = bool(_LAB.search(title)) and "report" not in title.lower()   # "lab" alone reads as a report
    return (lab_session or guess_type(title) == "other") and not _SUFFIX.search(ev["summary"].strip())


# "Lecture 1", "Tutorial #2": the number is which meeting it is, not which class.
_MEETING_NUMBER = re.compile(r"\b(lecture|tutorial|seminar|workshop|practical|lab|class|session)[ #\-]{0,3}\d+\)?$")


# Two of these with one title are still work to hand in or sit, not a class. The second kind can also name what a
# class is about ("Essay workshop").
_DEADLINE_WORD = re.compile(r"\b(deadline|submission|submit|hand[- ]?in|turn[- ]?in|(?:class|lab|practical) test)\b", re.IGNORECASE)
_WORK_WORD = re.compile(r"\b(test|viva|coursework|essay|worksheet|problem sheet|draft|response)\b", re.IGNORECASE)
_CLASS_WORD = re.compile(r"\b(lecture|tutorial|seminar|workshop|practical|class|session|lab|laboratory)\b", re.IGNORECASE)


def _reads_as_work(title: str) -> bool:
    if guess_type(clean_title(title)) in ("quiz", *engine.EXAM_TYPES):      # "Lab exam" has "lab" in it, but is no class
        return True
    return bool(_DEADLINE_WORD.search(title) or (_WORK_WORD.search(title) and not _CLASS_WORD.search(title)))


def _class_key(summary: str) -> str:
    return _MEETING_NUMBER.sub(r"\1", clean_title(summary).lower())


def _listed_classes(events: list[dict]) -> set[str]:
    """Titles (lower case) of classes a timetable lists one date at a time: the same one on two dates or more."""
    days: dict[str, set] = {}
    for ev in events:
        if ev.get("start") and not (ev["instance"] or ev["repeats"] or ev["cancelled"]) and _is_class(ev) \
                and not _reads_as_work(ev["summary"]):
            days.setdefault(_class_key(ev["summary"]), set()).add(ev["start"].date())
    return {title for title, found in days.items() if len(found) > 1}


def _occurrences(master: dict, rule: dict, instances: list[dict], horizon, budget: dict):
    """``(dates, instances that fit no date, cut)`` of a weekly series. A date is ``{wall, local, gone, moved}``:
    ``gone`` is one left out or cancelled, ``moved`` the changed instance that stands for it. ``horizon`` ends a series
    with no end of its own."""
    zones, tzid = master["zones"], master["tzid"]

    def local_of(wall):
        return wall if master["all_day"] else _to_local(wall, tzid, zones)[0]

    until, until_day, until_time = rule["until"], None, None
    if until:
        until_day = datetime.strptime(until[:8], "%Y%m%d").date()
        if "T" in until and not master["all_day"] and not master["zone_unknown"]:
            try:
                until_time = _to_local(_naive(until), "UTC" if until.endswith("Z") else tzid, zones)[0]
                until_day = None
            except ValueError:
                pass                      # a date the calendar cannot hold: its day is enough
    ex_times = {value for value, date_only in master["exdates"] if not date_only}
    ex_days = {value.date() for value, date_only in master["exdates"] if date_only}
    by_time, by_day, loose = {}, {}, []
    for inst in instances:
        if inst["recurrence_id"] is None or inst["range"]:
            loose.append(inst)
        else:
            value, date_only = inst["recurrence_id"]
            (by_day if date_only else by_time)[value.date() if date_only else value] = inst

    found, cut = [], False
    for wall in icsrepeat.dates(rule, master["wall"]):
        if until_day is not None and wall.date() > until_day:
            break
        try:
            local = local_of(wall)
        except ValueError:
            break
        if until_time is not None and local > until_time:
            break
        if found:
            if horizon is not None and local.date() > horizon:
                break
            if len(found) >= MAX_SERIES_DATES or budget["dates"] <= 0:
                cut = True
                break
        budget["dates"] -= 1
        inst = by_time.pop(local, None) or by_day.pop(wall.date(), None)
        if inst is None:
            gone, moved = local in ex_times or wall.date() in ex_days, None
        else:
            gone, moved = inst["cancelled"], inst if not inst["cancelled"] and inst["start"] else None
        found.append({"wall": wall, "local": local, "gone": gone, "moved": moved})
    return found, [*loose, *by_time.values(), *by_day.values()], cut


def _class_fields(ev: dict, course: dict, start: datetime, end: datetime, **repeat) -> dict:
    kind = course.get("kind") or "lecture"
    if kind in engine.STUDY_KINDS and _LAB.search(ev["summary"]):
        kind = "lab"
    return {"title": (clean_title(ev["summary"]) or "Untitled")[:500], "course_id": course["id"],
            "kind": kind if kind in engine.STUDY_KINDS + engine.TEACHING_KINDS else "work",
            "start": fmt_dt(start), "end": fmt_dt(end), "location": ev["location"][:500],
            "notes": _strip_html(ev["description"])[:500], "confirmed": 1, **repeat}


def _weekly_class(ev: dict, course: dict, rule: dict, found: list[dict]) -> tuple[dict, dict]:
    """``(event fields, {date: (action, new_start, new_end)})`` of a class that meets every week. The event has one
    time of day, the commonest one here; a date the file's zone puts at another time (daylight saving) is a one-day
    move, like a changed instance."""
    length = ev["end"] - ev["start"]
    usual = Counter(d["local"].time() for d in found).most_common(1)[0][0]
    first = next(d for d in found if d["local"].time() == usual)
    shift = first["local"].date() - first["wall"].date()         # the file's zone may put it on another day here
    slots = [d["wall"].date() + shift for d in found]
    days = sorted({rc.dow(first["wall"] + timedelta(days=day - first["wall"].weekday()) + shift) for day in rule["days"]})
    exceptions = {}
    for slot, d in zip(slots, found):
        planned = (datetime.combine(slot, usual), datetime.combine(slot, usual) + length)
        if d["gone"]:
            exceptions[fmt_date(slot)] = ("skip", None, None)
            continue
        moved = d["moved"]
        new_start = moved["start"] if moved else d["local"]
        new_end = moved["end"] if moved and moved["end"] and moved["end"] >= new_start else new_start + length
        if (new_start, new_end) != planned:
            exceptions[fmt_date(slot)] = ("move", fmt_dt(new_start), fmt_dt(new_end))
    start = datetime.combine(slots[0], usual)
    fields = _class_fields(ev, course, start, start + length, recurrence="weekly",
                           days_of_week=days,
                           repeat_until=fmt_date(slots[-1]) if rule["count"] or rule["until"] else None)
    return fields, exceptions


def _plan_series(plan: dict, ev: dict, uid: str, rule: dict, instances: list[dict], course: dict | None, ctx: dict):
    """Add one weekly series to ``plan``. The first date keeps the file's UID (what an earlier version imported); a
    later one is ``<uid>#<its original date>``, so it stays the same when other dates are changed."""
    open_ended = rule["count"] is None and not rule["until"]
    is_class = _is_class(ev)
    horizon = None
    if open_ended:
        first_day = ev["start"].date()
        term_end = ctx["term_end"]
        horizon = (term_end if term_end and term_end >= first_day     # a term that ended before this began says nothing
                   else max((ctx["now"] + timedelta(weeks=OPEN_WEEKS)).date(), first_day))
    reach = horizon
    if open_ended and is_class:           # a changed date written in the file counts, however far ahead it is
        named = [i["recurrence_id"][0].date() for i in instances if i["recurrence_id"]]
        reach = max([horizon, *named, *(value.date() for value, _ in ev["exdates"])])
    found, loose, cut = _occurrences(ev, rule, instances, reach, ctx["budget"])
    plan["changed_instances"] += sum(not inst["cancelled"] for inst in loose)
    if not found:
        return
    existing_by_uid, classes = ctx["existing"], ctx["classes"]
    keys = [uid] + [f"{uid}#{d['wall']:%Y%m%d}" for d in found[1:]]
    is_class = is_class or any(k in classes for k in keys)

    if is_class and rule["interval"] == 1:
        if uid in classes:                # already in the timetable: what the user did with it since stays
            plan["classes_kept"] += 1
            plan["skipped"] += 1
            ctx["budget"]["items"] -= 1      # or a second import would bring in what the limit held back
        elif cut or ctx["budget"]["items"] <= 0:
            plan["capped"] += 1
        elif all(d["gone"] for d in found):
            return
        elif course is None:
            plan["unmatched"].append({"uid": uid, "summary": ev["summary"], "due": fmt_dt(ev["start"])})
        else:
            fields, exceptions = _weekly_class(ev, course, rule, found)
            if max(fields["end"], fields["repeat_until"] or "")[:4] <= str(rc.MAX_YEAR):
                ctx["budget"]["items"] -= 1
                plan["classes"].append({"uid": uid, "fields": fields, "exceptions": exceptions})
                plan["old_single"] += uid in existing_by_uid
                plan["unknown_zone"] += ev["zone_unknown"]
        return

    if course is None:                    # dates of it imported earlier say which course it went to
        sibling = next((existing_by_uid[k].get("course_id") for k in keys if k in existing_by_uid), None)
        course = next((c for c in ctx["courses"] if c["id"] == sibling), None)
    taken, added, unmatched = 0, 0, False
    for key, d in zip(keys, found):
        here = classes if is_class else existing_by_uid
        if d["gone"]:
            plan["cancelled_kept"] += key in here
            continue
        if key != uid and key in ctx["seen"]:
            plan["skipped"] += 1
            continue
        ctx["seen"].add(key)
        source = d["moved"] or ev
        start = d["moved"]["start"] if d["moved"] else d["local"]
        title = clean_title(source["summary"]) or clean_title(ev["summary"]) or "Untitled"
        due = datetime.combine(start.date(), time(23, 59)) if source["all_day"] else start
        existing = None if is_class else existing_by_uid.get(key)
        past = due < ctx["now"]
        new = existing is None and key not in classes
        if new and past and not is_class:
            plan["past_repeats"] += 1
            plan["skipped"] += 1
            continue
        if new and course is None:
            if not unmatched:
                plan["unmatched"].append({"uid": uid, "summary": ev["summary"], "due": fmt_dt(due)})
                unmatched = True
            continue
        if is_class or not past:      # a class's past dates are part of the timetable; counted whether new or not
            if taken >= MAX_SERIES_ITEMS or ctx["budget"]["items"] <= 0:
                cut = True
                break
            taken += 1
            ctx["budget"]["items"] -= 1
        if existing is not None:
            _take_existing(plan, existing, title, fmt_dt(due))
        elif key in classes:
            plan["classes_kept"] += 1
            plan["skipped"] += 1
            continue
        elif is_class:
            length = ev["end"] - ev["start"]
            end = source["end"] if source["end"] and source["end"] >= start else start + length
            if end.year > rc.MAX_YEAR:
                continue
            fields = _class_fields(source, course, start, end, recurrence="none", days_of_week=None, repeat_until=None)
            plan["classes"].append({"uid": key, "fields": fields, "exceptions": {}})
            plan["old_single"] += key in existing_by_uid
            added += 1
        else:
            plan["creates"].append(_assessment(source, course, key, title, fmt_dt(due)))
            added += 1
        plan["unknown_zone"] += ev["zone_unknown"]
    if open_ended and added:
        plan["open_until"] = max(plan["open_until"], fmt_date(horizon))
    plan["capped"] += cut


def plan_import(events: list[dict], courses: list[dict], existing_by_uid: dict,
                default_course_id: int | None = None, *, now: datetime | None = None, term_end: str = "",
                existing_classes=frozenset()) -> dict:
    """Decide what to do with parsed events (pure; the API applies the result). ``term_end`` is the setting of that
    name, ``existing_classes`` the ``source_uid`` of every calendar event an earlier import made.

    Returns ``{creates: [assessment dicts], updates: [(assessment_id, fields)],
    remembered: [(assessment_id, {import_title?, import_due?})], skipped: int,
    unmatched: [{uid, summary, due}], own: int, cancelled: int, repeating: int, changed_instances: int,
    unknown_zone: int, classes: [{uid, fields, exceptions}], classes_kept: int, past_repeats: int,
    cancelled_kept: int, old_single: int, capped: int, capped_classes: int, open_until: str}``.
    ``own`` (a Compass export) and ``cancelled`` (``STATUS:CANCELLED``) count some of the skipped items.
    ``repeating`` counts the series that came in as one date, ``changed_instances`` changed dates left out.
    ``unknown_zone`` counts the items taken in with a time that could not be converted. ``remembered`` are the new
    "last imported" markers. Events that are Compass's own export, "opens" markers, have no start, or are already up
    to date are skipped.

    For weekly series: ``classes`` are events to add (``exceptions`` = ``{date: (skip|move, new_start, new_end)}``),
    ``classes_kept`` ones already there and left as they are, ``old_single`` new ones that an earlier version also
    imported as one assessment (left alone). ``past_repeats`` counts past dates not brought in, ``cancelled_kept``
    dates the calendar no longer has that are still here, ``capped`` series cut short,
    ``capped_classes`` single-dated classes over their limit (the next import of the file adds them), and ``open_until`` is where
    series with no end stopped ("" when none was turned into dates).
    """
    plan = {"creates": [], "updates": [], "skipped": 0, "unmatched": [], "remembered": [], "own": 0, "cancelled": 0,
            "repeating": 0, "changed_instances": 0, "unknown_zone": 0, "classes": [], "classes_kept": 0,
            "past_repeats": 0, "cancelled_kept": 0, "old_single": 0, "capped": 0, "capped_classes": 0, "open_until": ""}
    seen: set[str] = set()
    came_in: set[str] = set()                 # UIDs that are (or already were) an assessment
    repeating: set[str] = set()
    expanded: set[str] = set()                # weekly series: their changed instances are dealt with there
    default_course = next((c for c in courses if c["id"] == default_course_id), None)
    listed = _listed_classes(events)
    said: set[str] = set()                    # classes of no course are listed once each
    instances: dict[str, list] = {}
    for ev in events:
        if ev["instance"] and ev.get("uid"):
            instances.setdefault(ev["uid"], []).append(ev)
    try:
        term_day = parse_date(term_end) if term_end else None
    except ValueError:
        term_day = None
    ctx = {"now": now or localtime.now(), "term_end": term_day, "existing": existing_by_uid,
           "classes": existing_classes, "courses": courses, "seen": seen,
           "budget": {"dates": MAX_FILE_DATES, "items": MAX_FILE_ITEMS, "dated": MAX_FILE_CLASSES}}

    # A series that is not expanded is stood for by its first date, wherever the file lists the changed instances
    # (RECURRENCE-ID), so those are looked at last.
    for ev in sorted(events, key=lambda e: e["instance"]):
        if ev["instance"] and ev.get("uid") in expanded:
            continue
        if ev.get("start") is None:
            plan["skipped"] += 1
            continue
        uid = ev.get("uid") or _synthetic_uid(ev)
        if uid.endswith("@" + UID_DOMAIN):
            plan["skipped"] += 1
            plan["own"] += 1
            continue
        if uid in seen:
            plan["skipped"] += 1
            if ev["instance"] and uid in came_in:
                repeating.add(uid)
                plan["changed_instances"] += 1
            continue
        if ev["cancelled"]:                 # nothing to add, and nothing already here is removed
            plan["skipped"] += 1
            plan["cancelled"] += 1
            if not ev["instance"]:          # the whole event or series: its changed dates go with it
                seen.add(uid)
            continue
        if is_opening_event(ev["summary"]):
            plan["skipped"] += 1
            continue
        seen.add(uid)
        title = clean_title(ev["summary"]) or "Untitled"
        due_dt = datetime.combine(ev["start"].date(), time(23, 59)) if ev["all_day"] else ev["start"]
        due = fmt_dt(due_dt)
        course = match_course([" ".join(ev["categories"]), ev["summary"], ev["description"]],
                              courses, crn_field=" ".join(ev["categories"])) or default_course

        rule = None
        if ev["rrule"] and not ev["instance"] and not ev["rdate"]:
            rule = icsrepeat.parse_weekly(ev["rrule"], ev["wall"])
        if rule is not None:
            expanded.add(uid)
            _plan_series(plan, ev, uid, rule, instances.get(uid, []), course, ctx)
            continue

        existing = existing_by_uid.get(uid)
        if existing is not None:
            came_in.add(uid)
            plan["unknown_zone"] += ev["zone_unknown"]
            if ev["repeats"]:
                repeating.add(uid)
            if ev["own_file"]:          # a Compass export is not the source calendar: what is here stays
                plan["skipped"] += 1
                plan["own"] += 1
                continue
            _take_existing(plan, existing, title, due)
            continue

        if uid in ctx["classes"]:             # already in the timetable
            plan["classes_kept"] += 1
            plan["skipped"] += 1
            continue
        if _class_key(ev["summary"]) in listed and not ev["repeats"] and _is_class(ev):
            if course is None:
                if _class_key(ev["summary"]) not in said:
                    said.add(_class_key(ev["summary"]))
                    plan["unmatched"].append({"uid": uid, "summary": ev["summary"], "due": due})
            elif ctx["budget"]["dated"] <= 0:
                plan["capped_classes"] += 1
            elif ev["end"].year <= rc.MAX_YEAR:
                ctx["budget"]["dated"] -= 1
                fields = _class_fields(ev, course, ev["start"], ev["end"], recurrence="none", days_of_week=None,
                                       repeat_until=None)
                plan["classes"].append({"uid": uid, "fields": fields, "exceptions": {}})
                plan["unknown_zone"] += ev["zone_unknown"]
            continue

        if course is None:
            plan["unmatched"].append({"uid": uid, "summary": ev["summary"], "due": due})
            continue
        came_in.add(uid)
        plan["unknown_zone"] += ev["zone_unknown"]
        if ev["repeats"]:
            repeating.add(uid)
        plan["creates"].append(_assessment(ev, course, uid, title, due))
    plan["repeating"] = len(repeating)
    return plan
