"""iCalendar (RFC 5545) export and Moodle-style import.

Export writes UTC times (converted from local wall time with the computer's zone, daylight
saving included), CRLF line endings, 75-octet line
folding, escaped text, stable UIDs and VALARMs derived from ``reminder_leads``.

Import parses folded lines, ``DTSTART;VALUE=DATE``, ``TZID=`` parameters and ``Z``
times. Times with no zone, or with any zone other than UTC, are taken as local time;
``Z`` and ``UTC`` times are converted to local time. Every importable VEVENT becomes an
assessment keyed by its UID, so re-importing the same file changes nothing.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, time, timedelta

from app import engine, localtime
from app import recurrence as rc
from app.recurrence import fmt_dt, parse_date, parse_dt

UID_DOMAIN = "compass.local"
PRODID = "-//Compass//Study Platform//EN"
UTC_ZONES = {"UTC", "GMT", "Z", "ETC/UTC", "ETC/GMT", "UCT"}
CRLF = "\r\n"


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
        last = end.date() if end.date() >= start.date() else start.date()
        lines.append(f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}")
        lines.append(f"DTEND;VALUE=DATE:{(last + timedelta(days=1)).strftime('%Y%m%d')}")
    else:
        lines.append(f"DTSTART:{_utc(start)}")
        lines.append(f"DTEND:{_utc(max(end, start))}")
    lines.append(f"SUMMARY:{escape_text(summary)}")
    if description:
        lines.append(f"DESCRIPTION:{escape_text(description)}")
    if location:
        lines.append(f"LOCATION:{escape_text(location)}")
    if categories:
        lines.append(f"CATEGORIES:{escape_text(categories)}")
    lines.append("STATUS:TENTATIVE" if tentative else "STATUS:CONFIRMED")
    lines.append("TRANSP:TRANSPARENT" if (transparent or tentative) else "TRANSP:OPAQUE")
    if not all_day and not tentative:
        for minutes in leads:
            lines += ["BEGIN:VALARM", "ACTION:DISPLAY",
                      f"DESCRIPTION:{escape_text(summary)}",
                      f"TRIGGER:-PT{int(minutes)}M", "END:VALARM"]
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
        for occ in rc.expand_events(events, first, last, term_end):
            course = courses.get(occ.get("course_id"))
            uid = f"compass-event-{occ['event_id']}-{occ['date'].replace('-', '')}@{UID_DOMAIN}"
            leads = engine.leads_for(settings, engine.lead_key_for_event(occ.get("kind")))
            lines += _vevent(
                uid, occ["title"], parse_dt(occ["start"]), parse_dt(occ["end"]), now,
                all_day=bool(occ.get("all_day")), description=occ.get("notes") or "",
                location=occ.get("location") or "", categories=course["code"] if course else "",
                tentative=not occ.get("confirmed", 1), leads=leads)

    # ---- assessments -----------------------------------------------------------
    for a in data.get("assessments", []):
        if a.get("status") not in ("upcoming", "missed") or a.get("course_id") in archived:
            continue
        course = courses.get(a.get("course_id"))
        due = parse_dt(a["due"])
        uid = a.get("uid") or f"compass-assessment-{a['id']}@{UID_DOMAIN}"
        desc = " ".join(x for x in (
            f"Weight {a['weight']:g}%." if a.get("weight") is not None else "",
            a.get("notes") or "") if x)
        lines += _vevent(uid, a["title"], due, due, now, description=desc,
                         categories=course["code"] if course else "",
                         leads=engine.leads_for(settings, engine.lead_key_for_assessment(a.get("type"))))

    # ---- dated tasks -------------------------------------------------------------
    for t in data.get("tasks", []):
        if t.get("status") not in ("todo", "doing") or not t.get("due") or t.get("course_id") in archived:
            continue
        if scope == "academic" and t.get("category") != "academic":
            continue
        course = courses.get(t.get("course_id"))
        due = parse_dt(t["due"])
        lines += _vevent(f"compass-task-{t['id']}@{UID_DOMAIN}", "Task: " + t["title"], due, due, now,
                         description=t.get("notes") or "", transparent=True,
                         categories=course["code"] if course else "",
                         leads=engine.leads_for(settings, "default"))

    lines.append("END:VCALENDAR")
    return CRLF.join(fold_line(line) for line in lines) + CRLF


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


def _parse_time(value: str, params: dict):
    """-> (local naive datetime, is_date_only). Raises ValueError."""
    v = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or (len(v) == 8 and v.isdigit()):
        return rc.check_year(datetime.strptime(v[:8], "%Y%m%d")), True
    utc = v.endswith(("Z", "z"))
    v = v.rstrip("Zz")
    fmt = "%Y%m%dT%H%M%S" if len(v) >= 15 else "%Y%m%dT%H%M"
    parsed = datetime.strptime(v, fmt)
    if utc or params.get("TZID", "").upper() in UTC_ZONES:
        try:
            parsed = localtime.from_utc(parsed)
        except OverflowError:
            raise ValueError("date out of range") from None
    return rc.check_year(parsed), False


MAX_DESCRIPTION = 20_000          # characters of an imported description that are looked at (notes keep 500)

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
    (list), start, end (local naive datetimes; end may be None) and all_day.
    ``start`` is None when DTSTART is missing or unreadable."""
    events: list[dict] = []
    current: dict | None = None
    alarm_depth = 0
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
                           "_duration": None}
            elif current is not None and kind == "VALARM":
                alarm_depth += 1
            continue
        if name == "END":
            kind = value.strip().upper()
            if kind == "VALARM" and alarm_depth:
                alarm_depth -= 1
            elif kind == "VEVENT" and current is not None:
                if current["end"] is None and current["start"] is not None:
                    dur = current.pop("_duration")
                    if dur is not None:
                        current["end"] = current["start"] + dur
                current.pop("_duration", None)
                events.append(current)
                current = None
            continue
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
            try:
                current["start"], current["all_day"] = _parse_time(value, params)
            except ValueError:
                current["start"] = None
        elif name == "DTEND":
            try:
                end, date_only = _parse_time(value, params)
                current["end"] = end - timedelta(days=1) if date_only else end
            except (ValueError, OverflowError):
                pass
        elif name == "DURATION":
            current["_duration"] = _parse_duration(value)
    return events


# --------------------------------------------------------------------------
# Import: mapping to assessments
# --------------------------------------------------------------------------

_CODE = re.compile(r"^([A-Za-z]+)\s*[-_ ]?\s*(\d+)\s*[-_ ]?\s*(L|LAB)?$", re.IGNORECASE)


def course_pattern(code: str) -> re.Pattern:
    """Regex that finds a course code in free text: ``SW 614``, ``SW614``, and for labs
    ``SW 614 L`` / ``SW614L`` / ``SW 614 Lab``. A lecture code never matches its lab."""
    m = _CODE.match((code or "").strip())
    if not m:
        words = r"\s*".join(re.escape(w) for w in (code or "").split())
        return re.compile(rf"(?<![A-Za-z0-9]){words}(?![A-Za-z0-9])", re.IGNORECASE)
    prefix, number, lab = m.groups()
    base = rf"(?<![A-Za-z0-9]){re.escape(prefix)}[\s\-_]*{number}(?![0-9])"
    if lab:
        return re.compile(base + r"[\s\-_]*(?:L|LABS?)(?![A-Za-z0-9])", re.IGNORECASE)
    return re.compile(base + r"(?![\s\-_]*(?:L|LABS?)(?![A-Za-z0-9]))", re.IGNORECASE)


def match_course(fields: list[str], courses: list[dict], crn_field: str = "") -> dict | None:
    """Course whose code appears first in the first field that contains any code.
    ``fields`` are searched in order (categories, summary, description); a CRN in
    ``crn_field`` is a last resort."""
    candidates = [(c, course_pattern(c["code"])) for c in courses if not c.get("archived")]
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


def plan_import(events: list[dict], courses: list[dict], existing_by_uid: dict,
                default_course_id: int | None = None) -> dict:
    """Decide what to do with parsed events (pure; the API applies the result).

    Returns ``{creates: [assessment dicts], updates: [(assessment_id, fields)],
    remembered: [(assessment_id, {import_title?, import_due?})], skipped: int,
    unmatched: [{uid, summary, due}]}``. ``remembered`` are the new "last imported" markers. Events that are Compass's own
    export, "opens" markers, have no start, or are already up to date are skipped.
    """
    creates, updates, unmatched, remembered = [], [], [], []
    skipped = 0
    seen: set[str] = set()
    default_course = next((c for c in courses if c["id"] == default_course_id), None)

    for ev in events:
        if ev.get("start") is None:
            skipped += 1
            continue
        uid = ev.get("uid") or _synthetic_uid(ev)
        if uid.endswith("@" + UID_DOMAIN) or uid in seen or is_opening_event(ev["summary"]):
            skipped += 1
            continue
        seen.add(uid)
        title = clean_title(ev["summary"]) or "Untitled"
        due_dt = datetime.combine(ev["start"].date(), time(23, 59)) if ev["all_day"] else ev["start"]
        due = fmt_dt(due_dt)

        existing = existing_by_uid.get(uid)
        if existing is not None:
            # A field is updated only when the calendar's value differs from the one seen at
            # the last import: a title or due date the user edited by hand is left alone.
            # The "last seen" markers always follow the calendar.
            changes, marks = {}, {}
            if existing.get("import_title") != title:
                marks["import_title"] = title
                if existing.get("title") != title:
                    changes["title"] = title
            if existing.get("import_due") != due:
                marks["import_due"] = due
                if existing.get("due") != due:
                    changes["due"] = due
            if marks:
                remembered.append((existing["id"], marks))
            if changes:
                updates.append((existing["id"], changes))
            else:
                skipped += 1
            continue

        course = match_course([" ".join(ev["categories"]), ev["summary"], ev["description"]],
                              courses, crn_field=" ".join(ev["categories"])) or default_course
        if course is None:
            unmatched.append({"uid": uid, "summary": ev["summary"], "due": due})
            continue
        notes = _strip_html(ev["description"])[:500]
        creates.append({"course_id": course["id"], "type": guess_type(title), "title": title,
                        "due": due, "uid": uid, "notes": notes})
    return {"creates": creates, "updates": updates, "skipped": skipped, "unmatched": unmatched,
            "remembered": remembered}
