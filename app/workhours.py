"""Work hours: workplaces, sessions, the one running timer, importing a backup and the CSV file.

A session's ``minutes`` is the truth: it is what was measured, typed or imported, so it is only worked out again
when its times or break are changed. A session counts on the calendar day it started. Limits and days off are only
ever warnings (the page shows them): no hours are refused or dropped because of them.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timedelta

from app import actions, db, localtime
from app import recurrence as rc
from app.recurrence import fmt_date, fmt_dt

MAX_DAY_MIN = 24 * 60              # one typed or timed session; an imported one may be longer
MAX_IMPORT_ENTRIES = 20000
STAMP = "%Y-%m-%dT%H:%M:%S"

_DAY = db.Col("day", "date")
_BREAK = db.Col("break_min", "int", min=0, max=MAX_DAY_MIN)
_HOURS = db.Col("hours", "real", min=0, max=24)
_TIME_KEYS = ("day", "start", "end", "break_min", "hours")


# ---- small helpers -------------------------------------------------------

def _body(body, *allowed) -> dict:
    if not isinstance(body, dict):
        raise db.ValidationError("Body must be a JSON object")
    unknown = [k for k in body if k not in allowed]
    if unknown:
        raise db.ValidationError(f"Unknown field: {unknown[0]}")
    return body


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _seconds(start: datetime, end: datetime) -> int:
    """Real seconds between two local times, across a clock change too."""
    return int((localtime.to_utc(end) - localtime.to_utc(start)).total_seconds())


def _round_min(seconds: float) -> int:
    return int(seconds / 60 + 0.5)


def hours_text(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def _clock_time(field: str, value):
    try:
        return rc.parse_hm(value.strip() if isinstance(value, str) else value)
    except ValueError:
        raise db.ValidationError(f"{field}: must be a time like 09:30") from None


# ---- workplaces ----------------------------------------------------------

def overview(conn, now: datetime) -> dict:
    places = db.select_rows(conn, "workplaces")
    totals = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT workplace_id, COUNT(*), SUM(minutes) FROM work_sessions GROUP BY workplace_id")}
    for place in places:
        place["sessions"], place["minutes"] = totals.get(place["id"], (0, 0))
    return {"workplaces": places, "timer": timer_state(conn, now)}


def _timer_row(conn) -> dict | None:
    rows = db.select_rows(conn, "work_timer")
    return rows[0] if rows else None


def _not_timed_here(conn, workplace_id: int) -> None:
    timer = _timer_row(conn)
    if timer and timer["workplace_id"] == workplace_id:
        raise actions.Conflict("A timer is running for this workplace. Stop or discard it first.")


def update_workplace(conn, now: datetime, workplace_id: int, body) -> dict:
    db.require_row(conn, "workplaces", workplace_id)
    if isinstance(body, dict) and body.get("archived") in (True, 1):
        _not_timed_here(conn, workplace_id)
    return db.update_row(conn, "workplaces", workplace_id, body, now)


def delete_workplace(conn, workplace_id: int, force: bool) -> None:
    """Remove a workplace. With sessions it takes ``force``, so hours never go unasked."""
    place = db.require_row(conn, "workplaces", workplace_id)
    _not_timed_here(conn, workplace_id)
    count, minutes = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(minutes), 0) FROM work_sessions WHERE workplace_id = ?",
        (workplace_id,)).fetchone()
    if count and not force:
        word = "session" if count == 1 else "sessions"
        raise actions.Conflict(f"{place['name']} has {count} {word} ({hours_text(minutes)}). "
                               "Archive it to keep them, or delete them with it.")
    conn.execute("DELETE FROM work_sessions WHERE workplace_id = ?", (workplace_id,))
    db.delete_row(conn, "workplaces", workplace_id)


# ---- sessions ------------------------------------------------------------

def list_sessions(conn, workplace_id: int) -> list:
    db.require_row(conn, "workplaces", workplace_id)
    return db.select_rows(conn, "work_sessions", {"workplace_id": workplace_id})


def _timing(day_raw, start_raw, end_raw, break_raw, hours_raw) -> dict:
    """The stored time fields from what the form gives: start and end (minus a break), or only the hours."""
    if _blank(day_raw):
        raise db.ValidationError("day: is required")
    day = rc.parse_date(db.clean_value(_DAY, day_raw))
    brk = 0 if _blank(break_raw) else db.clean_value(_BREAK, break_raw)
    hours = None
    if not _blank(hours_raw):
        if isinstance(hours_raw, bool):
            raise db.ValidationError("hours: must be a number")
        hours = db.clean_value(_HOURS, hours_raw)
    if not (_blank(start_raw) and _blank(end_raw)):
        if _blank(start_raw) or _blank(end_raw) or hours is not None:
            raise db.ValidationError("Enter a start and an end time, or just the hours.")
        start = datetime.combine(day, _clock_time("start", start_raw))
        end = datetime.combine(day, _clock_time("end", end_raw))
        if end == start:
            raise db.ValidationError("end: must not be the same as start")
        if end < start:
            end += timedelta(days=1)          # it ran past midnight
        minutes = _round_min(_seconds(start, end)) - brk
        if minutes <= 0:
            raise db.ValidationError("break_min: the break is as long as the whole session")
        return {"day": fmt_date(day), "start": fmt_dt(start), "end": fmt_dt(end), "minutes": minutes,
                "break_min": brk}
    if hours is None:
        raise db.ValidationError("Enter a start and an end time, or just the hours.")
    minutes = round(hours * 60)
    if minutes <= 0:
        raise db.ValidationError("hours: must be more than zero")
    return {"day": fmt_date(day), "start": None, "end": None, "minutes": minutes, "break_min": 0}


def add_session(conn, now: datetime, body) -> dict:
    body = _body(body, "workplace_id", "project", "note", *_TIME_KEYS)
    place = db.require_row(conn, "workplaces", _workplace_id(body))
    record = _timing(*(body.get(k) for k in _TIME_KEYS))
    record.update(workplace_id=place["id"], project=body.get("project") or "", note=body.get("note") or "")
    return db.insert_row(conn, "work_sessions", record, now)


def _workplace_id(body: dict) -> int:
    value = body.get("workplace_id")
    if not isinstance(value, int) or isinstance(value, bool):
        raise db.ValidationError("workplace_id: a whole number is required")
    return value


def update_session(conn, now: datetime, session_id: int, body) -> dict:
    body = _body(body, "project", "note", *_TIME_KEYS)
    row = db.require_row(conn, "work_sessions", session_id)
    changes = {k: body[k] or "" for k in ("project", "note") if k in body}
    if any(k in body for k in _TIME_KEYS):
        had = {"day": row["day"], "start": row["start"] and row["start"][11:],
               "end": row["end"] and row["end"][11:], "break_min": row["break_min"]}
        want = {**had, **{k: body[k] for k in had if k in body}}
        if not _blank(body.get("hours")):
            timing = _timing(want["day"], body.get("start"), body.get("end"), None, body["hours"])
            if row["start"] is None and timing["minutes"] == row["minutes"]:
                timing["break_min"] = row["break_min"]
            changes.update(timing)
        elif any(str(want[k] or "") != str(had[k] or "") for k in had):
            if had["start"] is None and _blank(want["start"]) and _blank(want["end"]):
                day = rc.parse_date(db.clean_value(_DAY, want["day"]))       # only the hours: move the day
                changes["day"] = fmt_date(day)
            else:
                changes.update(_timing(want["day"], want["start"], want["end"], want["break_min"], None))
    return db.update_row(conn, "work_sessions", session_id, changes, now)


def delete_session(conn, session_id: int) -> dict:
    """Delete and hand back the record, which is what ``restore_session`` takes to undo it."""
    return db.delete_row(conn, "work_sessions", session_id)


def restore_session(conn, now: datetime, body) -> dict:
    body = _body(body, "id", "created_at", "updated_at", "workplace_id", "day", "start", "end", "minutes",
                 "break_min", "project", "note", "import_key")
    db.require_row(conn, "workplaces", _workplace_id(body))
    return db.insert_row(conn, "work_sessions", body, now)


# ---- the timer -----------------------------------------------------------

def _stamp(value: str) -> datetime:
    return datetime.strptime(value, STAMP)


def _open_break(timer: dict):
    """Where the running break began, or None."""
    breaks = timer["breaks"] or []
    return _stamp(breaks[-1][0]) if breaks and breaks[-1][1] is None else None


def _break_seconds(timer: dict, end: datetime) -> int:
    """Break time before ``end``."""
    total = 0
    for begun, over in timer["breaks"] or []:
        begun = _stamp(begun)
        over = end if over is None else min(_stamp(over), end)
        total += max(0, _seconds(begun, over))
    return total


def timer_state(conn, now: datetime) -> dict | None:
    """The running timer with the time worked so far, so the page does not depend on the device's clock."""
    timer = _timer_row(conn)
    if not timer:
        return None
    paused = _open_break(timer)
    end = paused or now
    breaks = _break_seconds(timer, now)
    return {"workplace_id": timer["workplace_id"], "project": timer["project"], "started_at": timer["started_at"],
            "paused": paused is not None, "break_sec": breaks,
            "worked_sec": max(0, _seconds(_stamp(timer["started_at"]), end) - _break_seconds(timer, end))}


def _running(conn) -> dict:
    timer = _timer_row(conn)
    if not timer:
        raise actions.Conflict("No timer is running.")
    return timer


def start_timer(conn, now: datetime, body) -> dict:
    body = _body(body, "workplace_id", "project")
    place = db.require_row(conn, "workplaces", _workplace_id(body))
    if place["archived"]:
        raise actions.Conflict("That workplace is archived.")
    if _timer_row(conn):
        raise actions.Conflict("A timer is already running.")
    project = body.get("project") or ""
    if not isinstance(project, str) or len(project) > db.MAX_PROJECT_NAME:
        raise db.ValidationError("project: is too long")
    db.insert_row(conn, "work_timer", {"workplace_id": place["id"], "project": project,
                                       "started_at": now.strftime(STAMP)}, now)
    return timer_state(conn, now)


def pause_timer(conn, now: datetime) -> dict:
    timer = _running(conn)
    if _open_break(timer) is None:
        breaks = [*(timer["breaks"] or []), [now.strftime(STAMP), None]]
        db.update_row(conn, "work_timer", timer["id"], {"breaks": breaks}, now)
    return timer_state(conn, now)


def resume_timer(conn, now: datetime) -> dict:
    timer = _running(conn)
    if _open_break(timer) is not None:
        breaks = [*timer["breaks"][:-1], [timer["breaks"][-1][0], now.strftime(STAMP)]]
        db.update_row(conn, "work_timer", timer["id"], {"breaks": breaks}, now)
    return timer_state(conn, now)


def stop_timer(conn, now: datetime, body) -> dict:
    """Save the running timer as a session. ``ended_at`` is for a timer left running; during a break the session
    ends where the break began. A refusal leaves the timer running."""
    body = _body(body, "ended_at", "note")
    timer = _running(conn)
    started = _stamp(timer["started_at"])
    end = now
    given = not _blank(body.get("ended_at"))
    if given:
        try:
            end = rc.parse_dt(body["ended_at"])
        except ValueError:
            raise db.ValidationError("ended_at: must be a date and time") from None
        if _seconds(now, end) > 60:
            raise db.ValidationError("ended_at: that time is in the future")
    paused = _open_break(timer)
    if paused is not None and (not given or end > paused):
        end = paused
    brk = _break_seconds(timer, end)
    minutes = _round_min(_seconds(started, end) - brk)
    if minutes <= 0:
        raise db.ValidationError("The end must be after the start, plus any breaks.")
    if minutes > MAX_DAY_MIN:
        raise db.ValidationError("This timer has run for more than 24 hours. Set when the work really ended.")
    row = db.insert_row(conn, "work_sessions", {
        "workplace_id": timer["workplace_id"], "day": fmt_date(started), "start": fmt_dt(started),
        "end": fmt_dt(end), "minutes": minutes, "break_min": _round_min(brk), "project": timer["project"],
        "note": body.get("note") or ""}, now)
    discard_timer(conn)
    return row


def discard_timer(conn) -> None:
    conn.execute("DELETE FROM work_timer")


# ---- importing a backup ----------------------------------------------------
# The file: {"profile": {"projects": [...], "rate": n}, "entries": [{"start", "end", "mins", "project", "note",
# "breakMins", "noTimes"}]}, times as ISO 8601 with a zone.

def _number(value, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError
    return value


def _name(value) -> str:
    return " ".join(str(value or "").split())[:db.MAX_PROJECT_NAME].strip()


def _imported(entry: dict, seen: dict) -> dict | None:
    """One entry as a session record (without its workplace), or None when it holds no time."""
    minutes = round(_number(entry["mins"], 0, 10080))
    brk = round(_number(entry.get("breakMins") or 0, 0, 10080))
    start = rc.parse_dt(entry["start"])
    project, note = _name(entry.get("project")), str(entry.get("note") or "").strip()[:500]
    record = {"day": fmt_date(start), "start": None, "end": None, "minutes": minutes, "break_min": brk,
              "project": project, "note": note}
    if not entry.get("noTimes"):
        end = rc.parse_dt(entry["end"])
        if end < start:
            raise ValueError
        record.update(start=fmt_dt(start), end=fmt_dt(end))
    # What the entry says, plus how many identical ones came before it in this file: two equal entries are two
    # sessions, and the same file read again gives the same keys.
    said = json.dumps([entry.get(k) for k in ("start", "end", "mins", "project", "note", "breakMins", "noTimes")])
    digest = hashlib.sha256(said.encode("utf-8")).hexdigest()[:32]
    seen[digest] = seen.get(digest, 0) + 1
    record["import_key"] = f"{digest}-{seen[digest]}"
    return record if minutes else None


def import_backup(conn, now: datetime, workplace_id: int, body) -> dict:
    """Add a backup's sessions to a workplace. Every entry is read before anything is written."""
    place = db.require_row(conn, "workplaces", workplace_id)
    entries = body.get("entries") if isinstance(body, dict) else None
    if not isinstance(entries, list) or len(entries) > MAX_IMPORT_ENTRIES:
        raise db.ValidationError("That file is not an hours backup (it needs a list of entries).")
    records, seen, empty = [], {}, 0
    for number, entry in enumerate(entries, 1):
        try:
            record = _imported(entry, seen)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            raise db.ValidationError(f"Entry {number} of that file could not be read, so nothing was imported.") from None
        if record is None:
            empty += 1
        else:
            records.append(record)

    known = {r[0] for r in conn.execute("SELECT import_key FROM work_sessions WHERE workplace_id = ?",
                                        (workplace_id,))}
    fresh = [r for r in records if r["import_key"] not in known]
    for record in fresh:
        db.insert_row(conn, "work_sessions", {**record, "workplace_id": workplace_id}, now)

    profile = body.get("profile") if isinstance(body.get("profile"), dict) else {}
    listed = profile.get("projects") if isinstance(profile.get("projects"), list) else []
    projects = {p.casefold(): p for p in place["projects"]}
    for name in [_name(p) for p in listed if isinstance(p, str)] + [r["project"] for r in records]:
        if name and len(projects) < db.MAX_PROJECTS:
            projects.setdefault(name.casefold(), name)
    changes = {"projects": list(projects.values())}
    rate = profile.get("rate")
    if place["rate"] is None and not isinstance(rate, bool) and isinstance(rate, (int, float)) and 0 < rate <= 1e9:
        changes["rate"] = rate
    db.update_row(conn, "workplaces", workplace_id, changes, now)

    return {"added": len(fresh), "skipped": len(records) - len(fresh), "empty": empty,
            "minutes": sum(r["minutes"] for r in fresh),
            "warning": "The file also had a timer still running. That was not imported: add it by hand."
            if profile.get("active") else ""}


# ---- CSV -------------------------------------------------------------------

def _cell(value) -> str:
    """A spreadsheet would run a cell that starts like a formula, so such text is marked as text."""
    text = str(value or "")
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def csv_file(conn, workplace_id: int) -> tuple[str, bytes]:
    """``(file name, content)``: every session of one workplace, oldest first."""
    place = db.require_row(conn, "workplaces", workplace_id)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(["Date", "Start", "End", "Project", "Note", "Break minutes", "Minutes worked", "Hours worked"])
    for s in list_sessions(conn, workplace_id):
        writer.writerow([s["day"], (s["start"] or "")[11:], (s["end"] or "")[11:], _cell(s["project"]),
                         _cell(s["note"]), s["break_min"], s["minutes"], f"{s['minutes'] / 60:.2f}"])
    slug = re.sub(r"[^a-z0-9]+", "-", place["name"].lower()).strip("-")[:40] or str(workplace_id)
    return f"work-hours-{slug}.csv", out.getvalue().encode("utf-8-sig")
