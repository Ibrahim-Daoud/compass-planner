"""Work hours: workplaces, sessions, the one running timer, importing a backup and the CSV file.

A session's ``minutes`` is the truth: it is what was measured, typed or imported, so it is only worked out again
from its times when those are changed; a new break alone adds or takes the difference. A session counts on the calendar day it started. Limits and days off are only
ever warnings (the page shows them): no hours are refused or dropped because of them.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timedelta, timezone

from app import actions, db, localtime
from app import recurrence as rc
from app.recurrence import fmt_date, fmt_dt

MAX_DAY_MIN = 24 * 60              # one typed or timed session; an imported one may be longer
MAX_IMPORT_ENTRIES = 20000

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


def _write_alone(conn) -> None:
    """Take the write lock before reading what the change depends on, so a second tab or a double click waits for
    this request to end and then sees its result."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _timer_row(conn) -> dict | None:
    rows = db.select_rows(conn, "work_timer")
    return rows[0] if rows else None


def _not_timed_here(conn, workplace_id: int) -> None:
    timer = _timer_row(conn)
    if timer and timer["workplace_id"] == workplace_id:
        raise actions.Conflict("A timer is running for this workplace. Stop or discard it first.")


def update_workplace(conn, now: datetime, workplace_id: int, body) -> dict:
    _write_alone(conn)
    row = db.update_row(conn, "workplaces", workplace_id, body, now)
    if row["archived"]:
        _not_timed_here(conn, workplace_id)          # raises, which undoes the update
    return row


def delete_workplace(conn, workplace_id: int, force: bool) -> None:
    """Remove a workplace. With sessions it takes ``force``, so hours never go unasked."""
    _write_alone(conn)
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
    # Its number may be given to the next workplace, which must be able to import everything.
    conn.execute("DELETE FROM meta WHERE key LIKE ?", (_deleted_mark(workplace_id) + "%",))
    db.delete_row(conn, "workplaces", workplace_id)


# ---- sessions ------------------------------------------------------------

def list_sessions(conn, workplace_id: int) -> list:
    db.require_row(conn, "workplaces", workplace_id)
    return db.select_rows(conn, "work_sessions", {"workplace_id": workplace_id})


def _timing(day_raw, start_raw, end_raw, break_raw, hours_raw, days: int = 0) -> dict:
    """The stored time fields from what the form gives: start and end (minus a break), or only the hours. ``days`` is
    how many days after ``day`` it ends, for a stored session that runs a day or longer."""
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
        end = datetime.combine(day + timedelta(days=days), _clock_time("end", end_raw))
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
        changes.update(_new_timing(row, body))
    return db.update_row(conn, "work_sessions", session_id, changes, now)


def _new_timing(row: dict, body: dict) -> dict:
    """The time fields an edit changes. The form sends all of them back, so each is compared with what is stored."""
    had = {"day": row["day"], "start": row["start"] and row["start"][11:],
           "end": row["end"] and row["end"][11:], "break_min": row["break_min"]}
    want = {**had, **{k: body[k] for k in had if k in body}}
    if not _blank(body.get("hours")) and not _same_hours(row, body):
        return _timing(want["day"], body.get("start"), body.get("end"), None, body["hours"])
    day = rc.parse_date(db.clean_value(_DAY, want["day"]))
    if any(str(want[k] or "") != str(had[k] or "") for k in ("start", "end")):
        return _new_times(row, want)
    # The same times: a session moves as it is, with its length and its measured minutes.
    moved = {"day": fmt_date(day)}
    if row["start"] is None:
        return moved
    start, end = rc.parse_dt(row["start"]), rc.parse_dt(row["end"])
    by = day - start.date()
    if by:
        moved.update(start=fmt_dt(start + by), end=fmt_dt(end + by))
    brk = 0 if _blank(want["break_min"]) else db.clean_value(_BREAK, want["break_min"])
    if brk != row["break_min"]:
        _check_long(row)
        # Not from the wall times: in an hour that a clock change repeats they can be read two ways.
        minutes = row["minutes"] + row["break_min"] - brk
        if minutes <= 0:
            raise db.ValidationError("break_min: the break is as long as the whole session")
        moved.update(minutes=minutes, break_min=brk)
    return moved


def _new_times(row: dict, want: dict) -> dict:
    """A changed start or end. The form has no end date, so that of a session of a day or longer is kept."""
    _check_long(row)
    days = 0
    if row["start"] is not None:
        start, end = rc.parse_dt(row["start"]), rc.parse_dt(row["end"])
        if end - start >= timedelta(days=1):
            days = (end.date() - start.date()).days
    return _timing(want["day"], want["start"], want["end"], want["break_min"], None, days)


def _check_long(row: dict) -> None:
    """More than a day of minutes that the stored start and end do not account for (an imported session) is never
    worked out again from times, which would cut it without a word."""
    span = _round_min(_seconds(rc.parse_dt(row["start"]), rc.parse_dt(row["end"]))) if row["start"] else 0
    if row["minutes"] > max(MAX_DAY_MIN, span + CLOCK_SLACK_MIN):
        raise db.ValidationError(f"This session has {hours_text(row['minutes'])}, more than its start and end can "
                                 "hold. To replace that, clear both and enter the hours.")


def _same_hours(row: dict, body: dict) -> bool:
    """Whether the form only sent back the hours of a session without times (rounded, and over 24 if imported so)."""
    if row["start"] is not None or not (_blank(body.get("start")) and _blank(body.get("end"))):
        return False
    try:
        return not isinstance(body["hours"], bool) and round(float(body["hours"]) * 60) == row["minutes"]
    except (TypeError, ValueError, OverflowError):
        return False


def delete_session(conn, session_id: int) -> dict:
    """Delete and hand back the record, which is what ``restore_session`` takes to undo it. An imported one is
    remembered as deleted, so that reading its backup again does not bring it back."""
    row = db.delete_row(conn, "work_sessions", session_id)
    if row["import_key"]:
        db.set_meta(conn, _deleted_mark(row["workplace_id"], row["import_key"]), "1")
    return row


def _deleted_mark(workplace_id: int, import_key: str = "") -> str:
    """The ``meta`` key saying an imported session was deleted; without ``import_key``, what those of one workplace
    begin with."""
    return f"work-deleted:{workplace_id}:{import_key}"


def restore_session(conn, now: datetime, body) -> dict:
    body = _body(body, "id", "created_at", "updated_at", "workplace_id", "day", "start", "end", "minutes",
                 "break_min", "project", "note", "import_key")
    db.require_row(conn, "workplaces", _workplace_id(body))
    row = db.insert_row(conn, "work_sessions", body, now)
    if row["import_key"]:
        conn.execute("DELETE FROM meta WHERE key = ?", (_deleted_mark(row["workplace_id"], row["import_key"]),))
    return row


# ---- the timer -----------------------------------------------------------

def _stamp(now: datetime) -> str:
    """The moment ``now`` as the timer stores it: the wall time with its offset from UTC, so that a later clock
    change or time-zone change does not move it."""
    offset = now - localtime.to_utc(now)
    return now.replace(microsecond=0, tzinfo=timezone(offset)).isoformat()


def _instant(stamp: str) -> datetime:
    """A stored stamp as naive UTC. Version 1.1.0 stored no offset: those are read in the zone of now."""
    at = datetime.fromisoformat(stamp)
    return localtime.to_utc(at) if at.tzinfo is None else at.astimezone(timezone.utc).replace(tzinfo=None)


def _open_break(timer: dict):
    """Where the running break began (UTC), or None."""
    breaks = timer["breaks"] or []
    return _instant(breaks[-1][0]) if breaks and breaks[-1][1] is None else None


def _break_seconds(timer: dict, end: datetime) -> int:
    """Break time before ``end`` (UTC)."""
    total = 0
    for begun, over in timer["breaks"] or []:
        over = end if over is None else min(_instant(over), end)
        total += max(0, int((over - _instant(begun)).total_seconds()))
    return total


def timer_state(conn, now: datetime) -> dict | None:
    """The running timer with the time worked so far, so the page does not depend on the device's clock."""
    timer = _timer_row(conn)
    if not timer:
        return None
    paused = _open_break(timer)
    at_now = localtime.to_utc(now)
    end = paused or at_now
    breaks = _break_seconds(timer, at_now)
    return {"workplace_id": timer["workplace_id"], "project": timer["project"], "started_at": timer["started_at"],
            "paused": paused is not None, "break_sec": breaks,
            "worked_sec": max(0, int((end - _instant(timer["started_at"])).total_seconds())
                              - _break_seconds(timer, end))}


def _running(conn, seen=None) -> dict:
    """The timer, for a change to it. ``seen`` is the ``started_at`` of the one the page was showing."""
    _write_alone(conn)
    timer = _timer_row(conn)
    if not timer:
        raise actions.Conflict("No timer is running.")
    _same_timer(timer, seen)
    return timer


def _same_timer(timer: dict, seen) -> None:
    if not _blank(seen) and seen != timer["started_at"]:
        raise actions.Conflict("This page showed another timer, which has ended. Nothing was changed.")


def start_timer(conn, now: datetime, body) -> dict:
    body = _body(body, "workplace_id", "project")
    _write_alone(conn)
    place = db.require_row(conn, "workplaces", _workplace_id(body))
    if place["archived"]:
        raise actions.Conflict("That workplace is archived.")
    if _timer_row(conn):
        raise actions.Conflict("A timer is already running.")
    project = body.get("project") or ""
    if not isinstance(project, str) or len(project) > db.MAX_PROJECT_NAME:
        raise db.ValidationError("project: is too long")
    db.insert_row(conn, "work_timer", {"workplace_id": place["id"], "project": project,
                                       "started_at": _stamp(now)}, now)
    return timer_state(conn, now)


def pause_timer(conn, now: datetime) -> dict:
    timer = _running(conn)
    if _open_break(timer) is None:
        breaks = [*(timer["breaks"] or []), [_stamp(now), None]]
        db.update_row(conn, "work_timer", timer["id"], {"breaks": breaks}, now)
    return timer_state(conn, now)


def resume_timer(conn, now: datetime) -> dict:
    timer = _running(conn)
    if _open_break(timer) is not None:
        breaks = [*timer["breaks"][:-1], [timer["breaks"][-1][0], _stamp(now)]]
        db.update_row(conn, "work_timer", timer["id"], {"breaks": breaks}, now)
    return timer_state(conn, now)


def stop_timer(conn, now: datetime, body) -> dict:
    """Save the running timer as a session. ``ended_at`` is for a timer left running; during a break the session
    ends where the break began. A refusal leaves the timer running."""
    body = _body(body, "ended_at", "note", "started_at")
    timer = _running(conn, body.get("started_at"))
    started, at_now = _instant(timer["started_at"]), localtime.to_utc(now)      # all of these are UTC
    end = at_now
    given = not _blank(body.get("ended_at"))
    if given:
        try:
            wall = rc.parse_dt(body["ended_at"])
            end = localtime.to_utc(wall)
            if end <= started:                 # in an hour that a clock change repeats, the second reading is meant
                end = localtime.to_utc(wall.replace(fold=1))
        except ValueError:
            raise db.ValidationError("ended_at: must be a date and time") from None
        if (end - at_now).total_seconds() > 60:
            raise db.ValidationError("ended_at: that time is in the future")
    paused = _open_break(timer)
    if paused is not None and (not given or end > paused):
        end = paused
    brk = _break_seconds(timer, end)
    minutes = _round_min((end - started).total_seconds() - brk)
    if minutes <= 0:
        raise db.ValidationError("The end must be after the start, plus any breaks." if given else
                                 "That is less than a minute of work, so there is nothing to save yet.")
    if minutes > MAX_DAY_MIN:
        raise db.ValidationError("This timer has run for more than 24 hours. Set when the work really ended.")
    start, end = localtime.from_utc(started), localtime.from_utc(end)     # wall times of the zone it is stopped in
    day = timer["started_at"][:10]         # the day it was where the work started, whatever the zone is now
    # Times that would read backwards (the clock went back) or start on another day are left out; the minutes stay.
    timed = end >= start and fmt_date(start) == day
    row = db.insert_row(conn, "work_sessions", {
        "workplace_id": timer["workplace_id"], "day": day, "start": fmt_dt(start) if timed else None,
        "end": fmt_dt(end) if timed else None, "minutes": minutes, "break_min": _round_min(brk), "project": timer["project"],
        "note": body.get("note") or ""}, now)
    conn.execute("DELETE FROM work_timer")
    return row


def discard_timer(conn, seen=None) -> None:
    """Drop the timer. None running is fine; one the page was not showing (see ``_running``) is not dropped."""
    _write_alone(conn)
    timer = _timer_row(conn)
    if timer:
        _same_timer(timer, seen)
        conn.execute("DELETE FROM work_timer")


# ---- importing a backup ----------------------------------------------------
# The file: {"profile": {"projects": [...], "rate": n}, "entries": [{"start", "end", "mins", "project", "note",
# "breakMins", "noTimes"}]}, times as ISO 8601 with a zone.

MAX_NOTE = 500
CLOCK_SLACK_MIN = 2                # minutes a file may differ from its own times before it is mentioned


class _BadEntry(ValueError):
    """What is wrong with one entry of a backup, in words for the user."""


def _number(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 10080:
        raise _BadEntry(f"its {what} must be a number from 0 to 10080")
    return round(value)


def _moment(value, what: str) -> tuple[datetime, datetime]:
    """``(local wall time, the same moment in UTC)``. Only the second can be compared across a clock change."""
    try:
        text = re.sub("[zZ]$", "+00:00", value.strip())
        local, given = rc.parse_dt(text), datetime.fromisoformat(text.replace(" ", "T"))
        if given.tzinfo is None:
            return local, localtime.to_utc(given)
        return local, given.astimezone(timezone.utc).replace(tzinfo=None)
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise _BadEntry(f"its {what} is not a date and time") from None


def _plain(value) -> str:
    """Text the database can hold: a file may carry half of a character that was cut in two."""
    return str(value or "").encode("utf-8", "replace").decode("utf-8")


def _name(value) -> str:
    return " ".join(_plain(value).split())[:db.MAX_PROJECT_NAME].strip()


def _imported(entry, seen: dict) -> dict:
    """One entry as a session record without its workplace. ``odd`` and ``cut`` say what the user should hear of it."""
    if not isinstance(entry, dict):
        raise _BadEntry("it is not a record")
    minutes = _number(entry.get("mins"), "minutes")
    brk = _number(entry.get("breakMins") or 0, "break")
    start, began = _moment(entry.get("start"), "start")
    note = _plain(entry.get("note")).strip()
    record = {"day": fmt_date(start), "start": None, "end": None, "minutes": minutes, "break_min": brk,
              "project": _name(entry.get("project")), "note": note[:MAX_NOTE],
              "odd": False, "cut": len(note) > MAX_NOTE}
    if not entry.get("noTimes"):
        end, over = _moment(entry.get("end"), "end")
        if over < began:
            raise _BadEntry("it ends before it starts")
        if over > began:
            record["odd"] = abs((over - began).total_seconds() / 60 - brk - minutes) > CLOCK_SLACK_MIN
            if end >= start:               # else the clock went back in between: such times would read backwards
                record.update(start=fmt_dt(start), end=fmt_dt(end))
    # What the entry says, plus how many identical ones came before it in this file: two equal entries are two
    # sessions, and the same file read again gives the same keys. Keys are stored, so this must never change.
    said = json.dumps([entry.get(k) for k in ("start", "end", "mins", "project", "note", "breakMins", "noTimes")])
    digest = hashlib.sha256(said.encode("utf-8")).hexdigest()[:32]
    seen[digest] = seen.get(digest, 0) + 1
    record["import_key"] = f"{digest}-{seen[digest]}"
    return record


def _import_warning(fresh: list, active) -> str:
    """What the user should know about an import that worked."""
    said = []
    odd, cut = (sum(r[k] for r in fresh) for k in ("odd", "cut"))
    if odd:
        said.append(f"{odd} {'session has' if odd == 1 else 'sessions have'} minutes that do not match the start, end "
                    "and break. The minutes were kept as they are in the file.")
    if cut:
        said.append(f"{cut} {'note was' if cut == 1 else 'notes were'} cut to {MAX_NOTE} characters.")
    if active:
        said.append("The file also had a timer still running. That was not imported: add it by hand.")
    return " ".join(said)


def import_backup(conn, now: datetime, workplace_id: int, body) -> dict:
    """Add a backup's sessions to a workplace. Every entry is read before anything is written."""
    _write_alone(conn)
    place = db.require_row(conn, "workplaces", workplace_id)
    entries = body.get("entries") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        raise db.ValidationError("That file is not an hours backup (it needs a list of entries).")
    if len(entries) > MAX_IMPORT_ENTRIES:
        raise db.ValidationError(f"That file has {len(entries)} entries. One import takes up to {MAX_IMPORT_ENTRIES}.")
    records, seen = [], {}
    for number, entry in enumerate(entries, 1):
        try:
            records.append(_imported(entry, seen))
        except _BadEntry as exc:
            raise db.ValidationError(
                f"Entry {number} of that file could not be read: {exc}. Nothing was imported.") from None
    empty = sum(not r["minutes"] for r in records)
    records = [r for r in records if r["minutes"]]

    profile = body.get("profile") if isinstance(body.get("profile"), dict) else {}
    listed = profile.get("projects") if isinstance(profile.get("projects"), list) else []
    spelling = {p.casefold(): p for p in place["projects"]}
    for name in [_name(p) for p in listed if isinstance(p, str)] + [r["project"] for r in records]:
        if name:
            spelling.setdefault(name.casefold(), name)
    changes = {"projects": list(spelling.values())[:db.MAX_PROJECTS]}
    rate = profile.get("rate")
    if place["rate"] is None and not isinstance(rate, bool) and isinstance(rate, (int, float)) and 0.01 <= rate <= 1e9:
        changes["rate"] = rate

    known = {r[0] for r in conn.execute("SELECT import_key FROM work_sessions WHERE workplace_id = ?",
                                        (workplace_id,))}
    mark = _deleted_mark(workplace_id)
    gone = {r[0][len(mark):] for r in conn.execute("SELECT key FROM meta WHERE key LIKE ?", (mark + "%",))}
    fresh = [r for r in records if r["import_key"] not in known | gone]
    deleted = sum(r["import_key"] in gone for r in records)
    for record in fresh:
        row = {k: v for k, v in record.items() if k not in ("odd", "cut")}
        row.update(workplace_id=workplace_id, project=spelling.get(record["project"].casefold(), ""))
        db.insert_row(conn, "work_sessions", row, now)
    db.update_row(conn, "workplaces", workplace_id, changes, now)

    return {"added": len(fresh), "skipped": len(records) - len(fresh) - deleted, "deleted": deleted, "empty": empty,
            "minutes": sum(r["minutes"] for r in fresh), "warning": _import_warning(fresh, profile.get("active"))}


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
                         _cell(s["note"]), s["break_min"], s["minutes"], f"{s['minutes'] / 60:.4f}"])
    slug = re.sub(r"[^a-z0-9]+", "-", place["name"].lower()).strip("-")[:40] or str(workplace_id)
    return f"work-hours-{slug}.csv", out.getvalue().encode("utf-8-sig")
