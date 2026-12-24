"""The action registry: validate, apply and undo the changes Compass can make on request.

Every way of asking Compass to change something (the Tell box, later Moodle sync,
announcements and email) ends up as a list of *actions*: ``{op, ...fields}`` in the flat
shape of V3-DESIGN 2.2. Nothing here talks to a model. A model or a parser only
*proposes*; this module is the one place that checks a proposal, writes it in a single
transaction and records exactly how to take it back.

Ops: ``add_assessment``, ``add_task``, ``add_event``, ``mark_attendance``, ``reschedule``,
``set_mode``, ``complete_task`` (D7), ``mark_assessment`` (D7) and ``what_now`` (read only).
Moodle sync (step 5) adds ``update_assessment``, ``link_moodle_item`` and ``set_course``; ``add_assessment`` also
takes ``status``, ``score``, ``max_score`` and a ``moodle`` block that links the new row to its Moodle item.
One day of a weekly block (V3-IDEAS 9) adds ``skip_occurrence``, ``move_occurrence`` and ``restore_occurrence``: they
write ``event_exceptions`` rows and never touch the series. ``resolve_occurrence`` finds the weekly event from loose words.

* ``validate`` builds the exact record the matching API endpoint would build and runs the
  same checks (``db.build_record``), then adds reference checks and plausibility
  warnings. It never writes.
* ``apply_proposal`` re-validates every checked item on the server, applies them all
  inside one savepoint (one fails, none is saved) and keeps an undo record per item.
* ``undo_log`` undoes an apply item by item, newest first. A row that was changed after
  the apply is *kept* as it is, with a reason, and the other items are still undone.

The task helpers that used to live in ``api.py`` (``complete_task``, ``reschedule_task``,
``open_task``) are here so the endpoints and the actions behave identically.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from app import db, engine, runway, when
from app import recurrence as rc
from app.recurrence import fmt_date, fmt_dt, parse_date, parse_dt

MAX_TEXT = 500              # longest text value accepted from a request or a proposal
MAX_ACTIONS = 5             # most actions in one "tell" request (V3-DESIGN 2.2)
LONG_AHEAD_DAYS = 120       # farther than this is worth a second look

#: The flat vocabulary of an action (V3-DESIGN 2.2). Not every op uses every field.
FIELD_NAMES = ("course_id", "type", "title", "date", "time", "time_ref", "end_time", "all_day",
               "weight", "category", "estimate_min", "kind", "confirmed", "status", "mode",
               "target", "said", "score", "max_score", "current_grade", "moodle", "event_id", "new_date",
               "source_note", "postponed", "news_at")


class Conflict(Exception):
    """The request is fine but the data no longer allows it (HTTP 409)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# --------------------------------------------------------------------------
# Task helpers shared with the API endpoints
# --------------------------------------------------------------------------

def valid_date(value) -> str:
    """``YYYY-MM-DD`` text for a date value, or ``ValidationError`` (the API's message)."""
    try:
        return fmt_date(parse_date(value if isinstance(value, str) else ""))
    except ValueError:
        raise db.ValidationError("date: must be a date like 2026-10-20") from None


def open_task(conn: sqlite3.Connection, task_id: int) -> dict:
    """The task with this id, which must still be todo or doing."""
    task = db.require_row(conn, "tasks", task_id)
    if task["status"] not in engine.OPEN_STATUSES:
        raise Conflict(f"That task is already {task['status']}")
    return task


def complete_task(conn: sqlite3.Connection, now: datetime, today: date,
                  task: dict) -> tuple[dict, dict | None, bool]:
    """Mark a task done and spawn the next instance of a weekly task.

    The done transition is one conditional UPDATE, so of two racing or repeated calls
    only the one that really changes the row (rowcount 1) may spawn. A twin is not
    spawned either when an open task with the same title, category and weekday already
    exists (e.g. after done -> todo -> done). Returns (task row, next task or None,
    transitioned).
    """
    stamp = fmt_dt(now)
    cur = conn.execute(
        "UPDATE tasks SET status = 'done', completed_at = ?, updated_at = ? "
        "WHERE id = ? AND status NOT IN ('done')", (stamp, stamp, task["id"]))
    done = db.require_row(conn, "tasks", task["id"])
    if cur.rowcount != 1:
        return done, None, False
    fields = engine.next_recurrence(done, today)
    if fields is None:
        return done, None, True
    twin = conn.execute(
        "SELECT 1 FROM tasks WHERE status IN ('todo', 'doing') AND title = ? AND category = ? "
        "AND recur = 'weekly' AND recur_dow IS ? AND id != ?",
        (done["title"], done["category"], done["recur_dow"], done["id"])).fetchone()
    if twin:
        return done, None, True
    return done, db.insert_row(conn, "tasks", fields, now), True


def reschedule_task(conn: sqlite3.Connection, now: datetime, today: date, task: dict,
                    target=None, missed: bool = False) -> dict:
    """Move an open task to ``target`` (a date), or to the engine's next realistic day when
    ``target`` is empty. Returns the saved task plus ``reschedule`` and ``missed``."""
    if target not in (None, ""):
        target = valid_date(target)
        result = {"date": target, "flag": None, **engine.rethink_fields(task["reschedule_count"] + 1)}
    else:
        result = engine.reschedule(task, today, db.load_data(conn))
    saved = db.update_row(conn, "tasks", task["id"],
                          {"planned_date": result["date"],
                           "reschedule_count": result["reschedule_count"]}, now)
    return {**saved, "reschedule": result, "missed": missed}


# --------------------------------------------------------------------------
# Context and field helpers
# --------------------------------------------------------------------------

@dataclass
class Ctx:
    """What a check or an apply needs: the connection, the clock and the settings."""
    conn: sqlite3.Connection
    now: datetime
    settings: dict
    today: date             # the logical day (see engine.logical_date)


def make_ctx(conn: sqlite3.Connection, now: datetime) -> Ctx:
    settings = db.get_settings(conn)
    return Ctx(conn, now, settings, engine.logical_date(now, settings))


def _clean_fields(raw) -> dict:
    """The fields of an action without ``op``, empty values or surrounding spaces. A key
    outside the schema is an error; a model leaves unused fields ``null``."""
    if not isinstance(raw, dict):
        raise db.ValidationError("fields: must be an object")
    out = {}
    for key, value in raw.items():
        if key == "op":
            continue
        if key not in FIELD_NAMES:
            raise db.ValidationError(f"Unknown field: {key}")
        if isinstance(value, str):
            value = value.strip()
            if len(value) > MAX_TEXT:
                raise db.ValidationError(f"{key}: is too long (at most {MAX_TEXT} characters)")
        if value is None or value == "":
            continue
        out[key] = value
    return out


def _int(f: dict, key: str) -> int | None:
    value = f.get(key)
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise db.ValidationError(f"{key}: must be a whole number")
    return value


def _bool(f: dict, key: str, default: int) -> int:
    value = f.get(key)
    if value is None:
        return default
    if value in (True, 1, "1", "true", "True"):
        return 1
    if value in (False, 0, "0", "false", "False"):
        return 0
    raise db.ValidationError(f"{key}: must be true or false")


def _date(f: dict, key: str, required: bool = True) -> date | None:
    value = f.get(key)
    if value is None:
        if required:
            raise db.ValidationError(f"{key}: is required")
        return None
    try:
        if not isinstance(value, str):
            raise ValueError(value)
        return parse_date(value)
    except ValueError:
        raise db.ValidationError(f"{key}: must be a date like 2026-10-20") from None


def _time(f: dict, key: str) -> str | None:
    value = f.get(key)
    if value is None:
        return None
    try:
        return f"{rc.parse_hm(value):%H:%M}"
    except (ValueError, TypeError, AttributeError):
        raise db.ValidationError(f"{key}: must be a time like 13:00") from None


class _Row:
    """What one check collects besides the normalized fields."""

    def __init__(self):
        self.summary = ""
        self.warnings: list[str] = []
        self.notes: list[str] = []
        self.checked = True

    def warn(self, text: str, uncheck: bool = False) -> None:
        self.warnings.append(text)
        if uncheck:
            self.checked = False


def _day_time(ctx: Ctx, f: dict, row: _Row, purpose: str, require_date: bool = True):
    """(date, "HH:MM" or None, ref_used). An explicit ``time`` wins over ``time_ref``; a
    prayer-relative time is turned into a clock time for that date (D13)."""
    day = _date(f, "date", require_date)
    time_s = _time(f, "time")
    ref_used = False
    ref = f.get("time_ref")
    if time_s is None and ref is not None:
        if day is None:
            raise db.ValidationError("date: is required with time_ref")
        try:
            info = when.resolve_time_ref(ref, day, ctx.settings, purpose)
        except ValueError as exc:
            raise db.ValidationError(str(exc)) from None
        time_s, ref_used = info["time"], True
        row.notes.append(info["label"])
    return day, time_s, ref_used


def _time_fields(f: dict, time_s: str | None, ref_used: bool) -> dict:
    """How the time is kept in the normalized fields: the reference when one was used (so
    it is worked out again if the date is edited), else the clock time."""
    if ref_used:
        return {"time_ref": f["time_ref"]}
    return {"time": time_s} if time_s else {}


def _pick(f: dict, *names: str) -> dict:
    return {k: f[k] for k in names if k in f}


def _course(ctx: Ctx, f: dict, required: bool) -> dict | None:
    course_id = _int(f, "course_id")
    if course_id is None:
        if required:
            raise db.ValidationError("course_id: is required")
        return None
    course = db.require_row(ctx.conn, "courses", course_id)
    if course["archived"]:
        raise db.ValidationError(f"{course['code']} is archived")
    return course


def _target(f: dict, allowed: tuple[str, ...]) -> tuple[str, int]:
    """(source, id) of the thing an action points at; ``source`` defaults when only one fits."""
    target = f.get("target")
    if isinstance(target, int) and not isinstance(target, bool) and len(allowed) == 1:
        target = {"source": allowed[0], "id": target}
    if not isinstance(target, dict):
        raise db.ValidationError("target: is required")
    source = target.get("source") or (allowed[0] if len(allowed) == 1 else None)
    if source not in allowed:
        raise db.ValidationError("target: source must be " + " or ".join(allowed))
    ident = target.get("id")
    if isinstance(ident, str) and ident.isdigit():
        ident = int(ident)
    if isinstance(ident, bool) or not isinstance(ident, int):
        raise db.ValidationError("target: id must be a whole number")
    return source, ident


def _target_norm(source: str, ident: int) -> dict:
    return {"target": {"source": source, "id": ident}}


def _range_warnings(ctx: Ctx, row: _Row, day: date) -> None:
    """Amber notes for a date that is probably a slip: in the past, or far ahead."""
    if day < ctx.today:
        row.warn(f"{when.fmt_day(day)} is in the past.")
    elif (day - ctx.today).days > LONG_AHEAD_DAYS:
        row.warn(f"{when.fmt_day(day)} is more than {LONG_AHEAD_DAYS} days away.")


def _term_end_warning(ctx: Ctx, row: _Row, day: date) -> None:
    try:
        end = parse_date(engine.setting(ctx.settings, "term_end"))
    except (ValueError, TypeError):
        return
    if day > end:
        row.warn(f"{when.fmt_day(day)} is after the end of term ({when.fmt_day(end)}).")


def _named(course: dict | None, title: str) -> str:
    """``SW 612 Quiz 3``, without repeating the code when the title already starts with it."""
    if course and not title.upper().startswith(course["code"].upper()):
        return f"{course['code']} {title}"
    return title


def _event_label(ctx: Ctx, event: dict) -> str:
    course = db.get_row(ctx.conn, "courses", event["course_id"]) if event.get("course_id") else None
    return _named(course, event["title"])


def _same_title(conn: sqlite3.Connection, table: str, title: str, extra: str = "", params=()):
    return conn.execute(f"SELECT * FROM {table} WHERE lower(title) = lower(?) {extra} LIMIT 1",
                        (title, *params)).fetchone()


# --------------------------------------------------------------------------
# add_assessment
# --------------------------------------------------------------------------

def _check_add_assessment(ctx: Ctx, f: dict, row: _Row):
    course = _course(ctx, f, required=True)
    for need in ("type", "title"):
        if need not in f:
            raise db.ValidationError(f"{need}: is required")
    day, time_s, ref_used = _day_time(ctx, f, row, "deadline")
    block = _moodle_block(f, need_key=False)
    if block and block["key"]:
        linked = _linked_assessment(ctx, block["key"])
        if linked:
            raise db.ValidationError(f"That Moodle item is already linked to {linked['title']}")
    # Stored with the course code ("SW 612 Quiz 3"), like imported and hand-entered deadlines, so the
    # linked task reads "Prepare: SW 612 Quiz 3" wherever it shows.
    body = {"course_id": course["id"], "type": f["type"], "title": _named(course, str(f["title"]).strip()),
            "due": f"{fmt_date(day)}T{time_s or '23:59'}", "status": f.get("status") or "upcoming"}
    for name in ("weight", "score", "max_score"):
        if name in f:
            body[name] = f[name]
    if "confirmed" in f:                                         # D15: found in an email or announcement
        body["confirmed"] = _bool(f, "confirmed", 1)
    if f.get("source_note"):
        body["source_note"] = str(f["source_note"])
    if f.get("news_at"):
        body["news_at"] = str(f["news_at"])
    record = db.build_record("assessments", body, ctx.now)

    if record["status"] == "upcoming" and not (block and block["key"]):   # Moodle's dates are not typos, and handed-in work is not "late"
        _range_warnings(ctx, row, day)
    _term_end_warning(ctx, row, day)
    _moodle_flags(row, block)
    if time_s == "00:00":
        row.warn("Due at 00:00 (midnight). Did you mean 23:59?")
    dup = ctx.conn.execute(
        "SELECT title, due FROM assessments WHERE course_id = ? AND type = ? AND substr(due, 1, 10) = ? "
        "LIMIT 1", (course["id"], record["type"], fmt_date(day))).fetchone()
    if dup:
        row.warn(f"Already in Compass: {_named(course, dup['title'])}, {when.fmt_when(parse_dt(dup['due']))}",
                 uncheck=True)
    wanted = {**record, "id": 0}
    study = engine.is_study(course)
    if study and engine.assessment_wants_task(wanted):
        task = engine.assessment_task_fields(wanted)
        row.notes.append(f"Also adds a task: {task['title']} ({task['estimate_min']} min)")
    if study and runway.wants_runway(wanted, ctx.now):
        row.notes.append(f"Also plans up to {runway.session_count(record['type'])} study sessions before it")
    row.summary = (f"Add {record['type'].replace('_', ' ')}: {_named(course, record['title'])}, "
                   f"{when.fmt_when(parse_dt(record['due']))}")
    if record["status"] != "upcoming":
        row.summary += f", {_status_phrase(record['status'], record['score'], record['max_score'])}"
    norm = {"course_id": course["id"], "type": record["type"], "title": record["title"],
            "date": fmt_date(day), **_time_fields(f, time_s or "23:59", ref_used),
            **_pick(f, "said")}
    if record["weight"] is not None:
        norm["weight"] = record["weight"]
    if record["status"] != "upcoming":
        norm["status"] = record["status"]
    for name in ("score", "max_score"):
        if record[name] is not None:
            norm[name] = record[name]
    if "confirmed" in body:
        norm["confirmed"] = body["confirmed"]
    if "source_note" in body:
        norm["source_note"] = body["source_note"]
    if "news_at" in body:
        norm["news_at"] = body["news_at"]
    if block:
        norm["moodle"] = block
    return norm, {"body": body, "name": _named(course, record["title"]), "moodle": block}


def _apply_add_assessment(ctx: Ctx, plan: dict):
    created = db.insert_row(ctx.conn, "assessments", plan["body"], ctx.now)
    task = ctx.conn.execute("SELECT * FROM tasks WHERE assessment_id = ? ORDER BY id LIMIT 1",
                            (created["id"],)).fetchone()
    task = db.decode_row(db.TABLES["tasks"], task) if task else None
    ref = {"table": "assessments", "id": created["id"]}
    if task:
        ref["task_id"] = task["id"]
    undo = {"name": plan["name"], "id": created["id"], "after": created, "task": task}
    block = plan.get("moodle")
    if block and block["key"]:
        undo["item"] = {"key": block["key"], "prev": _write_item(ctx, block, created["id"])}
    return ref, undo


def _undo_add_assessment(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "assessments", undo["id"])
    if current is None:
        _restore_item(ctx, undo.get("item"))
        return None
    if not _same(current, undo["after"]):
        return _edited(undo)
    task = undo["task"]
    if task:
        now_task = db.get_row(ctx.conn, "tasks", task["id"])
        if now_task is not None and now_task != task:
            return f"The task for {undo['name']} was changed after this, so it was left as it is."
    _restore_item(ctx, undo.get("item"))
    db.delete_row(ctx.conn, "assessments", undo["id"])      # takes its open engine task with it
    return None


# --------------------------------------------------------------------------
# add_task
# --------------------------------------------------------------------------

def _check_add_task(ctx: Ctx, f: dict, row: _Row):
    if "title" not in f:
        raise db.ValidationError("title: is required")
    course = _course(ctx, f, required=False)
    day, time_s, ref_used = _day_time(ctx, f, row, "event", require_date=False)
    if day is None and (time_s or "time_ref" in f):
        raise db.ValidationError("date: is required with a time")
    body = {"title": f["title"], "source": "manual",
            "category": f.get("category") or ("academic" if course else "personal")}
    if course:
        body["course_id"] = course["id"]
    if day is not None:
        body["due"] = f"{fmt_date(day)}T{time_s or '23:59'}"
    for key in ("estimate_min", "kind"):
        if key in f:
            body[key] = _int(f, key) if key == "estimate_min" else f[key]
    record = db.build_record("tasks", body, ctx.now)

    if day is not None:
        _range_warnings(ctx, row, day)
        _term_end_warning(ctx, row, day)
    dup = _same_title(ctx.conn, "tasks", record["title"], "AND status IN ('todo', 'doing')")
    if dup:
        row.warn(f"Already in Compass: {dup['title']}", uncheck=True)
    due_text = f", due {when.fmt_when(parse_dt(record['due']))}" if record["due"] else ""
    row.summary = f"Add task: {record['title']}{due_text}"
    norm = {"title": record["title"], "category": record["category"],
            **({"course_id": course["id"]} if course else {}),
            **({"date": fmt_date(day), **_time_fields(f, time_s, ref_used)} if day is not None else {}),
            **{k: record[k] for k in ("estimate_min", "kind") if k in f}, **_pick(f, "said")}
    return norm, {"body": body, "name": record["title"]}


def _apply_add_task(ctx: Ctx, plan: dict):
    created = db.insert_row(ctx.conn, "tasks", plan["body"], ctx.now)
    return ({"table": "tasks", "id": created["id"]},
            {"name": plan["name"], "id": created["id"], "after": created})


def _undo_add_task(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "tasks", undo["id"])
    if current is None:
        return None
    if not _same(current, undo["after"]):
        return _edited(undo)
    db.delete_row(ctx.conn, "tasks", undo["id"])
    return None


# --------------------------------------------------------------------------
# add_event
# --------------------------------------------------------------------------

def _check_add_event(ctx: Ctx, f: dict, row: _Row):
    if "title" not in f:
        raise db.ValidationError("title: is required")
    course = _course(ctx, f, required=False)
    all_day = _bool(f, "all_day", 0)
    day, time_s, ref_used = _day_time(ctx, f, row, "event")
    end_s = _time(f, "end_time")
    if all_day:
        start, end = datetime.combine(day, rc.parse_hm("00:00")), datetime.combine(day, rc.parse_hm("23:59"))
    else:
        if time_s is None:
            raise db.ValidationError("time: is required for an event that is not all day")
        start = datetime.combine(day, rc.parse_hm(time_s))
        if end_s is None:
            end = start + timedelta(hours=1)
        else:
            end = datetime.combine(day, rc.parse_hm(end_s))
            if end <= start:
                raise db.ValidationError("end_time: must be after the start time")
    body = {"title": f["title"], "kind": f.get("kind", "event"), "start": fmt_dt(start), "end": fmt_dt(end),
            "all_day": all_day, "recurrence": "none", "confirmed": _bool(f, "confirmed", 1)}
    if course:
        body["course_id"] = course["id"]
    if "category" in f:
        body["category"] = f["category"]
    record = db.build_record("events", body, ctx.now)

    _range_warnings(ctx, row, day)
    dup = _same_title(ctx.conn, "events", record["title"], "AND substr(start, 1, 10) = ?", (fmt_date(day),))
    if dup:
        row.warn(f"Already in Compass: {dup['title']}, {when.fmt_day(day)}", uncheck=True)
    span = "all day" if all_day else f"{start:%H:%M}-{end:%H:%M}"
    row.summary = f"Add event: {record['title']}, {when.fmt_day(day)} {span}"
    norm = {"title": record["title"], "kind": record["kind"], "date": fmt_date(day),
            **({} if all_day else {**_time_fields(f, time_s, ref_used), **({"end_time": end_s} if end_s else {})}),
            "all_day": bool(all_day), "confirmed": bool(record["confirmed"]),
            **({"course_id": course["id"]} if course else {}), **_pick(f, "category", "said")}
    return norm, {"body": body, "name": record["title"]}


def _apply_add_event(ctx: Ctx, plan: dict):
    created = db.insert_row(ctx.conn, "events", plan["body"], ctx.now)
    return ({"table": "events", "id": created["id"]},
            {"name": plan["name"], "id": created["id"], "after": created})


def _undo_add_event(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "events", undo["id"])
    if current is None:
        return None
    if not _same(current, undo["after"]):
        return _edited(undo)
    marks = ctx.conn.execute("SELECT COUNT(*) FROM attendance WHERE event_id = ?", (undo["id"],)).fetchone()[0]
    if marks:
        return f"{undo['name']} has attendance marked, so it was left as it is."
    db.delete_row(ctx.conn, "events", undo["id"])
    return None


# --------------------------------------------------------------------------
# mark_attendance
# --------------------------------------------------------------------------

def _check_mark_attendance(ctx: Ctx, f: dict, row: _Row):
    _, event_id = _target(f, ("event",))
    day = _date(f, "date")
    if "status" not in f:
        raise db.ValidationError("status: is required")
    event = db.require_row(ctx.conn, "events", event_id)
    course = db.get_row(ctx.conn, "courses", event["course_id"]) if event["course_id"] else None
    if course and course["archived"]:
        raise db.ValidationError(f"{course['code']} is archived")
    db.require_study_event(ctx.conn, event_id)
    body = {"event_id": event_id, "date": fmt_date(day), "status": f["status"]}
    record = db.build_record("attendance", body, ctx.now)
    label = _event_label(ctx, event)
    event = db.with_exceptions(ctx.conn, event)
    if rc.find_occurrence(event, day, ctx.settings.get("term_end")) is None:
        if rc.find_occurrence(event, day, ctx.settings.get("term_end"), include_skipped=True) is not None:
            raise db.ValidationError(f"{label} is skipped on {when.fmt_day(day)}, so there is nothing to mark")
        raise db.ValidationError(f"{label} has no class on {when.fmt_day(day)}")

    old = ctx.conn.execute("SELECT status FROM attendance WHERE event_id = ? AND date = ?",
                           (event_id, fmt_date(day))).fetchone()
    old_status = old["status"] if old else None
    if old_status == record["status"]:
        row.warn(f"Already marked {old_status}.", uncheck=True)
    elif old_status:
        row.warn(f"This replaces the existing mark: {old_status}.")
    if course and course["absence_limit"] is not None and event["required"] \
            and "absent" in (record["status"], old_status) and old_status != record["status"]:
        before = engine.absence_count(course, db.with_exceptions(ctx.conn, db.select_rows(ctx.conn, "events")),
                                      db.select_rows(ctx.conn, "attendance"), ctx.settings.get("term_end"))
        after = before + (1 if record["status"] == "absent" else -1)
        limit = course["absence_limit"]
        text = f"{course['code']}: {after} of {limit} absences after this ({max(limit - after, 0)} left)"
        row.notes.append(text + (", over the limit." if after > limit else "."))
    row.summary = f"Mark {record['status']}: {label}, {when.fmt_day(day)}"
    norm = {**_target_norm("event", event_id), "date": fmt_date(day), "status": record["status"],
            **_pick(f, "said")}
    return norm, {"body": body, "name": f"{label} on {when.fmt_day(day)}"}


def _apply_mark_attendance(ctx: Ctx, plan: dict):
    body = plan["body"]
    before = ctx.conn.execute("SELECT * FROM attendance WHERE event_id = ? AND date = ?",
                              (body["event_id"], body["date"])).fetchone()
    before = db.decode_row(db.TABLES["attendance"], before) if before else None
    after = db.upsert_row(ctx.conn, "attendance", {"event_id": body["event_id"], "date": body["date"]},
                          {"status": body["status"]}, ctx.now)
    return ({"table": "attendance", "id": after["id"]},
            {"name": plan["name"], "id": after["id"], "before": before, "after": after})


def _undo_mark_attendance(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "attendance", undo["id"])
    if current is None:
        return None if undo["before"] is None else _gone(undo)
    if not _same(current, undo["after"]):
        return _edited(undo)
    if undo["before"] is None:
        db.delete_row(ctx.conn, "attendance", undo["id"])
    else:
        db.update_row(ctx.conn, "attendance", undo["id"],
                      {"status": undo["before"]["status"], "note": undo["before"]["note"]}, ctx.now)
    return None


# --------------------------------------------------------------------------
# reschedule
# --------------------------------------------------------------------------

SINGLE_OCCURRENCE_NOTE = ("{name} repeats every week. To change one day, say which day (skip or move that day); "
                          "to change every week, edit the schedule on the Calendar page.")


def _check_reschedule(ctx: Ctx, f: dict, row: _Row):
    source, ident = _target(f, ("task", "assessment", "event"))
    day, time_s, ref_used = _day_time(ctx, f, row, "deadline" if source == "assessment" else "event")
    base = {**_target_norm(source, ident), "date": fmt_date(day), **_pick(f, "said")}
    if source == "task":
        task = open_task(ctx.conn, ident)
        if time_s:
            row.notes.append("A task is planned by day, so the time was not used.")
        _range_warnings(ctx, row, day)
        due = engine._due_of(task)
        if due is not None and day > due.date():
            row.warn(f"That is after its due date ({when.fmt_day(due.date())}).")
        if task["planned_date"] == fmt_date(day):
            row.warn("Already planned for that day.", uncheck=True)
        message = engine.rethink_fields(task["reschedule_count"] + 1)["message"]
        if message:
            row.notes.append(message)
        row.summary = f"Move task to {when.fmt_day(day)}: {task['title']}"
        return base, {"kind": "task", "id": ident, "to_date": fmt_date(day), "name": task["title"]}
    if source == "assessment":
        a = db.require_row(ctx.conn, "assessments", ident)
        if a["status"] != "upcoming":
            raise db.ValidationError(f"{a['title']} is already {a['status']}")
        course = db.get_row(ctx.conn, "courses", a["course_id"])
        keep_time = parse_dt(a["due"]).strftime("%H:%M")
        new_time = time_s or keep_time
        due = f"{fmt_date(day)}T{new_time}"
        db.clean_record(db.TABLES["assessments"], {"due": due})
        _range_warnings(ctx, row, day)
        _term_end_warning(ctx, row, day)
        if time_s == "00:00":
            row.warn("Due at 00:00 (midnight). Did you mean 23:59?")
        if due == a["due"]:
            row.warn("Already due then.", uncheck=True)
        name = _named(course, a["title"])
        row.summary = f"Move {name} to {when.fmt_when(parse_dt(due))}"
        return ({**base, **_time_fields(f, time_s, ref_used)},
                {"kind": "assessment", "id": ident, "due": due, "name": name})
    event = db.require_row(ctx.conn, "events", ident)
    name = _event_label(ctx, event)
    if event["recurrence"] == "weekly":
        raise db.ValidationError(SINGLE_OCCURRENCE_NOTE.format(name=name))
    start, end = parse_dt(event["start"]), parse_dt(event["end"])
    if event["all_day"]:
        new_start = datetime.combine(day, start.time())
    else:
        new_start = datetime.combine(day, rc.parse_hm(time_s) if time_s else start.time())
    new_end = new_start + (end - start)
    db.clean_record(db.TABLES["events"], {"start": fmt_dt(new_start), "end": fmt_dt(new_end)})
    _range_warnings(ctx, row, day)
    if new_start == start:
        row.warn("Already at that time.", uncheck=True)
    row.summary = f"Move {name} to {when.fmt_when(new_start)}"
    return ({**base, **_time_fields(f, time_s, ref_used)},
            {"kind": "event", "id": ident, "start": fmt_dt(new_start), "end": fmt_dt(new_end), "name": name})


def _apply_reschedule(ctx: Ctx, plan: dict):
    conn, kind, ident = ctx.conn, plan["kind"], plan["id"]
    if kind == "task":
        before = db.require_row(conn, "tasks", ident)
        reschedule_task(conn, ctx.now, ctx.today, before, target=plan["to_date"])
        undo = {"restore": {"planned_date": before["planned_date"],
                            "reschedule_count": before["reschedule_count"]}}
        table = "tasks"
    elif kind == "assessment":
        before = db.require_row(conn, "assessments", ident)
        db.update_row(conn, "assessments", ident, {"due": plan["due"]}, ctx.now)
        undo, table = {"restore": {"due": before["due"]}}, "assessments"
    else:
        before = db.require_row(conn, "events", ident)
        db.update_row(conn, "events", ident, {"start": plan["start"], "end": plan["end"]}, ctx.now)
        undo, table = {"restore": {"start": before["start"], "end": before["end"]}}, "events"
    return ({"table": table, "id": ident},
            {**undo, "name": plan["name"], "table": table, "id": ident,
             "after": db.require_row(conn, table, ident)})


def _undo_reschedule(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, undo["table"], undo["id"])
    if current is None:
        return _gone(undo)
    if not _same(current, undo["after"]):
        return _edited(undo)
    db.update_row(ctx.conn, undo["table"], undo["id"], undo["restore"], ctx.now)
    return None


# --------------------------------------------------------------------------
# One day of a weekly block: skip_occurrence, move_occurrence, restore_occurrence
# --------------------------------------------------------------------------
#
# Fields: ``target`` (``{source: "event", id}``) or ``event_id``, ``date`` (the occurrence's ORIGINAL date), and for a
# move ``new_date`` (default: the same day), ``time`` / ``time_ref`` (the new start) and ``end_time``. Without an
# ``end_time`` the occurrence keeps its length. Rows go to ``event_exceptions`` (one per event and date); the series
# itself is never changed, so Undo is exact and "every week" edits are untouched.

ABSENCE_NOTE = "This counts as an absence in Moodle; Compass only changes your plan."
MAX_OVERLAP_WARNINGS = 2
OCCURRENCE_OPS = {"skip": "skip_occurrence", "move": "move_occurrence", "restore": "restore_occurrence"}


def _exception_row(conn: sqlite3.Connection, event_id: int, day: str) -> dict | None:
    found = conn.execute("SELECT * FROM event_exceptions WHERE event_id = ? AND date = ?", (event_id, day)).fetchone()
    return dict(found) if found else None


def _weekly_occurrence(ctx: Ctx, f: dict, need_exception: bool = False):
    """(event with its exceptions, name, date, occurrence, existing exception row) for an occurrence action."""
    if f.get("event_id") is not None:
        ident = _int(f, "event_id")
    else:
        _, ident = _target(f, ("event",))
    event = db.require_row(ctx.conn, "events", ident)
    name = _event_label(ctx, event)
    course = db.get_row(ctx.conn, "courses", event["course_id"]) if event["course_id"] else None
    if course and course["archived"]:
        raise db.ValidationError(f"{course['code']} is archived")
    if event["recurrence"] != "weekly":
        raise db.ValidationError(f"{name} does not repeat every week, so change the event itself instead.")
    day = _date(f, "date")
    event = db.with_exceptions(ctx.conn, event)
    old = _exception_row(ctx.conn, ident, fmt_date(day))
    occ = rc.find_occurrence(event, day, ctx.settings.get("term_end"), include_skipped=True)
    if occ is None and not (need_exception and old):
        raise db.ValidationError(f"{name} doesn't happen on {when.fmt_day(day)}")
    return event, name, day, occ, old


def _occurrence_norm(event: dict, day: date, f: dict) -> dict:
    return {**_target_norm("event", event["id"]), "date": fmt_date(day), **_pick(f, "said")}


def _check_skip_occurrence(ctx: Ctx, f: dict, row: _Row):
    event, name, day, occ, old = _weekly_occurrence(ctx, f)
    if old and old["action"] == "skip":
        row.warn("Already skipped.", uncheck=True)
    elif old:
        row.notes.append("This replaces the change you made to that day.")
    if day < ctx.today:
        row.warn(f"{when.fmt_day(day)} is in the past.")
    if event["required"] and event["kind"] in ("lecture", "lab") \
            and db.is_study_course(ctx.conn, event["course_id"]):
        row.notes.append(ABSENCE_NOTE)
    row.summary = f"Skip {name}, {when.fmt_day(day)}"
    return _occurrence_norm(event, day, f), {"event_id": event["id"], "date": fmt_date(day), "action": "skip",
                                             "new_start": None, "new_end": None,
                                             "label": f"{name} on {when.fmt_day(day)}"}


def _clash_warnings(ctx: Ctx, row: _Row, occ: dict, new_start: datetime, new_end: datetime) -> None:
    """Amber notes when the new time overlaps another fixed event or a prayer block."""
    day = new_start.date()
    others = db.with_exceptions(ctx.conn, db.select_rows(ctx.conn, "events"))
    found = 0
    for other in rc.expand_events(others, day - timedelta(days=1), new_end.date(), ctx.settings.get("term_end")):
        if other["key"] == occ["key"] or not other.get("confirmed", 1) or other.get("all_day"):
            continue
        s, e = parse_dt(other["start"]), parse_dt(other["end"])
        if s < new_end and e > new_start and found < MAX_OVERLAP_WARNINGS:
            row.warn(f"Overlaps {_event_label(ctx, other)} ({s:%H:%M}-{e:%H:%M}).")
            found += 1
    for block in engine.prayer_blocks(day, ctx.settings):
        s, e = parse_dt(block["start"]), parse_dt(block["end"])
        if s < new_end and e > new_start:
            row.warn(f"Overlaps {block.get('name') or 'a prayer'} ({s:%H:%M}-{e:%H:%M}).")


def _check_move_occurrence(ctx: Ctx, f: dict, row: _Row):
    event, name, day, occ, old = _weekly_occurrence(ctx, f)
    new_day = _date(f, "new_date", required=False) or day
    time_s, ref_used = _time(f, "time"), False
    if time_s is None and f.get("time_ref") is not None:
        try:
            info = when.resolve_time_ref(f["time_ref"], new_day, ctx.settings, "event")
        except ValueError as exc:
            raise db.ValidationError(str(exc)) from None
        time_s, ref_used = info["time"], True
        row.notes.append(info["label"])
    original_start = parse_dt(occ["original_start"] if occ.get("moved") else occ["start"])
    original_end = parse_dt(occ["original_end"] if occ.get("moved") else occ["end"])
    length = max(original_end - original_start, timedelta(0))
    if time_s is None:
        if new_day == day:
            raise db.ValidationError("time: is required")
        time_s = f"{original_start:%H:%M}"
    if event["all_day"]:
        new_start = datetime.combine(new_day, original_start.time())
        new_end = new_start + length
    else:
        new_start = datetime.combine(new_day, rc.parse_hm(time_s))
        end_s = _time(f, "end_time")
        if end_s is not None:
            new_end = datetime.combine(new_day, rc.parse_hm(end_s))
            if new_end <= new_start:
                raise db.ValidationError("end_time: must be after the start")
        else:
            new_end = new_start + length
    db.clean_record(db.TABLES["events"], {"start": fmt_dt(new_start), "end": fmt_dt(new_end)})
    if max(day, new_day) < ctx.today:
        row.warn(f"{when.fmt_day(day)} is in the past.")
    if (new_start, new_end) == (original_start, original_end) and not old:
        row.warn("Already at that time.", uncheck=True)
    elif old and old["action"] == "move" and (old["new_start"], old["new_end"]) == (fmt_dt(new_start), fmt_dt(new_end)):
        row.warn("Already moved to that time.", uncheck=True)
    elif old:
        row.notes.append("This replaces the change you made to that day.")
    _clash_warnings(ctx, row, occ, new_start, new_end)
    shown = (f"{when.fmt_when(new_start)}-{new_end:%H:%M}" if new_end.date() == new_start.date()
             else f"{when.fmt_when(new_start)}-{when.fmt_when(new_end)}")
    row.summary = f"Move {name}, {when.fmt_day(day)}, to {shown}"
    norm = {**_occurrence_norm(event, day, f), **({"new_date": fmt_date(new_day)} if new_day != day else {}),
            **_time_fields(f, time_s, ref_used), **({"end_time": f"{new_end:%H:%M}"} if f.get("end_time") else {})}
    return norm, {"event_id": event["id"], "date": fmt_date(day), "action": "move",
                  "new_start": fmt_dt(new_start), "new_end": fmt_dt(new_end),
                  "label": f"{name} on {when.fmt_day(day)}"}


def _check_restore_occurrence(ctx: Ctx, f: dict, row: _Row):
    event, name, day, occ, old = _weekly_occurrence(ctx, f, need_exception=True)
    if old is None:
        raise db.ValidationError(f"{name} on {when.fmt_day(day)} is already as usual")
    row.summary = f"Put {name} back on {when.fmt_day(day)}"
    return _occurrence_norm(event, day, f), {"event_id": event["id"], "date": fmt_date(day),
                                             "label": f"{name} on {when.fmt_day(day)}"}


def _apply_occurrence_change(ctx: Ctx, plan: dict):
    conn, stamp = ctx.conn, fmt_dt(ctx.now)
    before = _exception_row(conn, plan["event_id"], plan["date"])
    if before:
        conn.execute("UPDATE event_exceptions SET action = ?, new_start = ?, new_end = ?, updated_at = ? WHERE id = ?",
                     (plan["action"], plan["new_start"], plan["new_end"], stamp, before["id"]))
    else:
        conn.execute("INSERT INTO event_exceptions (event_id, date, action, new_start, new_end, note, created_at, "
                     "updated_at) VALUES (?, ?, ?, ?, ?, '', ?, ?)",
                     (plan["event_id"], plan["date"], plan["action"], plan["new_start"], plan["new_end"], stamp, stamp))
    after = _exception_row(conn, plan["event_id"], plan["date"])
    return ({"table": "event_exceptions", "id": after["id"], "event_id": plan["event_id"], "date": plan["date"]},
            {"name": plan["label"], "event_id": plan["event_id"], "date": plan["date"], "before": before, "after": after})


def _undo_occurrence_change(ctx: Ctx, undo: dict):
    current = _exception_row(ctx.conn, undo["event_id"], undo["date"])
    if current is None:
        if db.get_row(ctx.conn, "events", undo["event_id"]) is None:
            return _gone(undo)
        return _edited(undo)
    if not _same(current, undo["after"]):
        return _edited(undo)
    before = undo["before"]
    if before is None:
        ctx.conn.execute("DELETE FROM event_exceptions WHERE id = ?", (current["id"],))
    else:
        ctx.conn.execute("UPDATE event_exceptions SET action = ?, new_start = ?, new_end = ?, note = ?, updated_at = ? "
                         "WHERE id = ?", (before["action"], before["new_start"], before["new_end"], before["note"],
                                          before["updated_at"], current["id"]))
    return None


def _apply_restore_occurrence(ctx: Ctx, plan: dict):
    before = _exception_row(ctx.conn, plan["event_id"], plan["date"])
    if before is None:
        raise Conflict(f"{plan['label']} is already as usual")
    ctx.conn.execute("DELETE FROM event_exceptions WHERE id = ?", (before["id"],))
    return ({"table": "event_exceptions", "id": before["id"], "event_id": plan["event_id"], "date": plan["date"]},
            {"name": plan["label"], "event_id": plan["event_id"], "date": plan["date"], "before": before})


def _undo_restore_occurrence(ctx: Ctx, undo: dict):
    before = undo["before"]
    if db.get_row(ctx.conn, "events", undo["event_id"]) is None:
        return _gone(undo)
    if _exception_row(ctx.conn, undo["event_id"], undo["date"]) is not None:
        return _edited(undo)
    ctx.conn.execute(
        "INSERT INTO event_exceptions (event_id, date, action, new_start, new_end, note, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (before["event_id"], before["date"], before["action"], before["new_start"], before["new_end"],
         before["note"], before["created_at"], before["updated_at"]))
    return None


def run_occurrence_op(conn: sqlite3.Connection, now: datetime, event_id: int, day: str, action: str,
                      start: str | None = None, end: str | None = None) -> dict:
    """The API's way in (``POST/DELETE /api/events/<id>/occurrences/<date>``): the same check and the same write as
    the ops, through the same log, so Undo is the shared ``undo_log``. Returns ``apply_proposal``'s answer
    (``log_id``, ``applied``, ``undo_available``) plus ``summary``, ``warnings`` and ``notes``. A hard problem raises
    ``ValidationError``."""
    op = OCCURRENCE_OPS.get(action)
    if op is None:
        raise db.ValidationError("action: must be skip, move or restore")
    db.require_row(conn, "events", event_id)
    fields: dict = {"event_id": event_id, "date": day}
    if action == "move":
        if not start:
            raise db.ValidationError("start: is required to move a day")
        try:
            s = parse_dt(start)
            e = parse_dt(end) if end else None
        except ValueError:
            raise db.ValidationError("start: must be a date and time like 2026-10-20T17:00") from None
        fields.update(new_date=fmt_date(s.date()), time=f"{s:%H:%M}")
        if e is not None:
            if e.date() != s.date():
                raise db.ValidationError("end: must be on the same day as the start")
            fields["end_time"] = f"{e:%H:%M}"
    result = validate(op, fields, conn, now)
    if not result["ok"]:
        raise db.ValidationError(result["error"])
    log_id = create_proposal(conn, now, "tell", result["summary"],
                             [{"op": op, "fields": result["normalized"]}], engine_name="calendar")
    applied = apply_proposal(conn, now, log_id, [{"key": "1", "checked": True}])
    return {**applied, "summary": result["summary"], "warnings": result["warnings"], "notes": result["notes"]}


# ---- finding the weekly event from loose words --------------------------------------------------

_LAB_WORDS = {"lab", "labs"}
_LECTURE_WORDS = {"lecture", "lectures", "lesson", "lessons"}
_CLASS_WORDS = {"class", "classes", "course"}
_JOB_WORDS = {"job", "work", "shift", "shifts", "parttime"}
_KIND_WORDS = _LAB_WORDS | _LECTURE_WORDS | _CLASS_WORDS | _JOB_WORDS


def resolve_occurrence(conn: sqlite3.Connection, now: datetime, words: str, day, action: str,
                       new_time: str | None = None, new_end: str | None = None, new_date=None,
                       event_id: int | None = None) -> dict:
    """Find the weekly event that ``words`` mean on ``day`` and build the fields of the matching op.

    ``words`` is loose ("lab", "job", "lecture", "sw 610 lecture", "history lecture"). ``action`` is ``skip``,
    ``move`` or ``restore``; ``day`` is the occurrence's original date (a date or ``YYYY-MM-DD``). For a move,
    ``new_time`` is ``HH:MM`` or a prayer-relative ``time_ref`` such as ``after_isha``, ``new_end`` is ``HH:MM`` (left
    out: keep the same length) and ``new_date`` the day it moves to (left out: the same day).

    * "lab" with no course named is the research lab ("Lab hours", an event without a course); if it has none that
      day, or a course is named, it is the course lab. "job" / "work" is the job; "lecture" / "class" with a course
      is that course's lecture; "history lecture" matches by its title.
    * Only occurrences that can take the action count: a restore needs one that was skipped or moved.

    Returns ``{op, fields, event_id, label, candidates, reply}``. Exactly one match: ``op`` and ``fields`` are set
    (feed them to ``validate`` / ``create_proposal``). Several: ``op`` is None and ``candidates`` lists
    ``[{event_id, label, time}]`` for a question. None: ``reply`` says so calmly. ``event_id`` limits the search to
    one event (the answer to a question, or a caller that already knows which block).
    """
    from app import assistant_rules as ar
    if action not in OCCURRENCE_OPS:
        raise db.ValidationError("action: must be skip, move or restore")
    day = parse_date(day)
    rules = ar.Ctx(conn, now)
    ctx = Ctx(conn, now, rules.settings, rules.today)
    mentions = rules.courses_in(rules.prep(words or ""))
    prepared = rules.prep(words or "")
    course_ids = {m["course"]["id"] for m in mentions}
    tokens = [t for t in ar._words(ar._cut(prepared, mentions)).split() if t not in ar._STOP]
    term_end = rules.settings.get("term_end")

    def title_tokens(event):
        course = rules.by_id.get(event["course_id"])
        found = set(ar._words(event["title"]).split())
        if course:
            found |= set(ar._words(course["code"]).split()) | rules.alias_words.get(course["id"], set())
        return found | {t.replace("-", "") for t in found}

    weekly_events = db.with_exceptions(conn, [e for e in rules.events if e["recurrence"] == "weekly"])
    known_words = set().union(*(title_tokens(e) for e in weekly_events)) if weekly_events else set()
    pool, already_skipped = [], False
    for event in weekly_events:
        occ = rc.find_occurrence(event, day, term_end, include_skipped=True)
        if occ is None:
            continue
        if action == "skip" and occ["skipped"]:
            already_skipped = True
            continue
        if action == "restore" and not (occ["skipped"] or occ["moved"]):
            continue
        pool.append((event, occ))
    if event_id is not None:
        pool = [(e, o) for e, o in pool if e["id"] == event_id]
        tokens, course_ids = [], set()
    if course_ids:
        pool = [(e, o) for e, o in pool if e["course_id"] in course_ids]

    tokens_of = {event["id"]: title_tokens(event) for event, _ in pool}

    asked = set(tokens)
    if asked & _LAB_WORDS:
        labs = [(e, o) for e, o in pool if e["kind"] == "lab" or tokens_of[e["id"]] & _LAB_WORDS]
        if not course_ids:
            labs = [(e, o) for e, o in labs if e["course_id"] is None] or labs
        pool = labs
    elif asked & _LECTURE_WORDS:
        pool = [(e, o) for e, o in pool if e["kind"] in ("lecture", "course") or tokens_of[e["id"]] & _LECTURE_WORDS]
    elif asked & _CLASS_WORDS:
        if not course_ids:
            pool = [(e, o) for e, o in pool if e["course_id"] is not None]
    elif asked & _JOB_WORDS:
        jobs = [(e, o) for e, o in pool if tokens_of[e["id"]] & {"job", "shift", "shifts"}]
        if jobs or asked & {"job", "shift", "shifts", "parttime"}:
            pool = jobs                                     # "job" is the job; it never means the lab
        else:                                               # plain "work": the job, else any work block
            pool = [(e, o) for e, o in pool if e["kind"] == "work" or "work" in tokens_of[e["id"]]]
    # any other word that is in some weekly title narrows it ("history"), even to nothing that day; a word that is in
    # no title at all ("please", "going") is only filler and is ignored
    for t in tokens:
        if t in _KIND_WORDS or len(t) < 3 or not ar._token_match(t, known_words):
            continue
        pool = [(e, o) for e, o in pool if ar._token_match(t, tokens_of[e["id"]])]
    pool.sort(key=lambda pair: (pair[1]["start"], pair[0]["id"]))

    out = {"op": None, "fields": None, "event_id": None, "label": None, "candidates": [], "reply": None}
    shown = when.fmt_day(day)
    if not pool:
        what = next((t for t in tokens if t in _KIND_WORDS), "block")
        if action == "restore":
            out["reply"] = f"I don't see a skipped or moved {what} on {shown}."
        elif already_skipped:
            out["reply"] = f"That's already skipped on {shown}."
        else:
            out["reply"] = f"I don't see a weekly {what} on {shown}."
        return out
    labelled = [(e, o, _event_label(ctx, e)) for e, o in pool]
    out["candidates"] = [{"event_id": e["id"], "label": label, "time": f"{o['start'][11:16]}-{o['end'][11:16]}"}
                         for e, o, label in labelled]
    if len(pool) > 1:
        return out
    event, occ, label = labelled[0]
    fields: dict = {"target": {"source": "event", "id": event["id"]}, "date": fmt_date(day)}
    if action == "move":
        if new_date:
            fields["new_date"] = fmt_date(parse_date(new_date))
        if new_time:
            fields["time_ref" if re.match(r"(?:before|at|after)_", str(new_time)) else "time"] = new_time
        if new_end:
            fields["end_time"] = new_end
    out.update(op=OCCURRENCE_OPS[action], fields=fields, event_id=event["id"], label=label)
    return out


# --------------------------------------------------------------------------
# set_mode
# --------------------------------------------------------------------------

MODE_NAMES = {"mvd": "a minimum day", "normal": "a normal day"}


def _check_set_mode(ctx: Ctx, f: dict, row: _Row):
    if "mode" not in f:
        raise db.ValidationError("mode: is required")
    day = _date(f, "date", required=False) or ctx.today
    record = db.build_record("day_plans", {"date": fmt_date(day), "mode": f["mode"]}, ctx.now)
    if day < ctx.today:
        row.warn(f"{when.fmt_day(day)} is in the past.")
    plan = db.get_row(ctx.conn, "day_plans", fmt_date(day))
    current = plan["mode"] if plan else "normal"
    if current == record["mode"]:
        row.warn(f"{when.fmt_day(day)} is already {MODE_NAMES[current]}.", uncheck=True)
    row.summary = (f"Make {when.fmt_day(day)} a minimum day" if record["mode"] == "mvd"
                   else f"Back to a normal day for {when.fmt_day(day)}")
    return ({"mode": record["mode"], "date": fmt_date(day), **_pick(f, "said")},
            {"date": fmt_date(day), "mode": record["mode"], "name": when.fmt_day(day)})


def _apply_set_mode(ctx: Ctx, plan: dict):
    before = db.get_row(ctx.conn, "day_plans", plan["date"])
    after = db.upsert_row(ctx.conn, "day_plans", {"date": plan["date"]}, {"mode": plan["mode"]}, ctx.now)
    return ({"table": "day_plans", "id": plan["date"]},
            {"name": plan["name"], "date": plan["date"], "mode": plan["mode"], "before": before, "after": after})


def _undo_set_mode(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "day_plans", undo["date"])
    if current is None:
        return None
    if current["mode"] != undo["mode"]:
        return f"The plan for {undo['name']} was changed after this, so it was left as it is."
    if undo["before"] is None:
        untouched = {k: v for k, v in current.items() if k != "updated_at"} == \
                    {k: v for k, v in undo["after"].items() if k != "updated_at"}
        if untouched:
            db.delete_row(ctx.conn, "day_plans", undo["date"])      # Compass made this row
        else:
            db.update_row(ctx.conn, "day_plans", undo["date"], {"mode": "normal"}, ctx.now)
    else:
        db.update_row(ctx.conn, "day_plans", undo["date"], {"mode": undo["before"]["mode"]}, ctx.now)
    return None


# --------------------------------------------------------------------------
# complete_task (D7)
# --------------------------------------------------------------------------

def _check_complete_task(ctx: Ctx, f: dict, row: _Row):
    _, ident = _target(f, ("task",))
    task = open_task(ctx.conn, ident)
    row.summary = f"Mark done: {task['title']}"
    return {**_target_norm("task", ident), **_pick(f, "said")}, {"id": ident, "name": task["title"]}


def _apply_complete_task(ctx: Ctx, plan: dict):
    before = db.require_row(ctx.conn, "tasks", plan["id"])
    done, spawned, changed = complete_task(ctx.conn, ctx.now, ctx.today, before)
    if not changed:
        raise Conflict(f"{plan['name']} was already done")
    ref = {"table": "tasks", "id": done["id"]}
    if spawned:
        ref["next_task_id"] = spawned["id"]
    return ref, {"name": plan["name"], "id": done["id"], "status": before["status"], "after": done,
                 "next": spawned}


def _undo_complete_task(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "tasks", undo["id"])
    if current is None:
        return _gone(undo)
    if not _same(current, undo["after"]):
        return _edited(undo)
    spawned = undo["next"]
    if spawned:
        later = db.get_row(ctx.conn, "tasks", spawned["id"])
        if later is not None and later != spawned:
            return f"The next copy of {undo['name']} was changed after this, so it was left as it is."
        if later is not None:
            db.delete_row(ctx.conn, "tasks", spawned["id"])
    db.update_row(ctx.conn, "tasks", undo["id"], {"status": undo["status"]}, ctx.now)
    return None


# --------------------------------------------------------------------------
# mark_assessment (D7)
# --------------------------------------------------------------------------

def _check_mark_assessment(ctx: Ctx, f: dict, row: _Row):
    _, ident = _target(f, ("assessment",))
    if f.get("status") not in ("submitted", "missed"):
        raise db.ValidationError("status: must be submitted or missed")
    a = db.require_row(ctx.conn, "assessments", ident)
    course = db.get_row(ctx.conn, "courses", a["course_id"])
    name = _named(course, a["title"])
    if a["status"] == f["status"]:
        row.warn(f"Already marked {a['status']}.", uncheck=True)
    elif a["status"] != "upcoming":
        row.warn(f"It is currently marked {a['status']}.")
    row.summary = f"Mark {name} as {f['status']}"
    return ({**_target_norm("assessment", ident), "status": f["status"], **_pick(f, "said")},
            {"id": ident, "status": f["status"], "name": name})


def _apply_mark_assessment(ctx: Ctx, plan: dict):
    before = db.require_row(ctx.conn, "assessments", plan["id"])
    after = db.update_row(ctx.conn, "assessments", plan["id"], {"status": plan["status"]}, ctx.now)
    return ({"table": "assessments", "id": plan["id"]},
            {"name": plan["name"], "id": plan["id"], "status": before["status"], "after": after})


def _undo_mark_assessment(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "assessments", undo["id"])
    if current is None:
        return _gone(undo)
    if not _same(current, undo["after"]):
        return _edited(undo)
    db.update_row(ctx.conn, "assessments", undo["id"], {"status": undo["status"]}, ctx.now)
    return None


# --------------------------------------------------------------------------
# Moodle sync ops (V3-DESIGN 3.6): update_assessment, link_moodle_item, set_course
# --------------------------------------------------------------------------
#
# The ``moodle`` field is a small block: ``{key, course, seen, label?, warn?, uncheck?}``. ``key`` names the
# Moodle item (``assign:31006``), ``course`` the Moodle course id, ``seen`` the Moodle values this action deals with
# (kept in ``moodle_items.last_seen`` so a later sync only proposes what *Moodle* changed), ``label`` is Moodle's own
# name for the summary, and ``warn`` / ``uncheck`` are notes the sync wants shown on the row (for example "you edited
# this by hand"). Nothing in the block is ever sent to Moodle.

MOODLE_KEY = re.compile(r"(?:assign|quiz|event):[0-9]{1,12}")
ASSESSMENT_STATUSES = ("upcoming", "submitted", "graded", "missed", "excused")


def _moodle_block(f: dict, need_key: bool = True) -> dict | None:
    raw = f.get("moodle")
    if raw is None:
        if need_key:
            raise db.ValidationError("moodle: is required")
        return None
    if not isinstance(raw, dict):
        raise db.ValidationError("moodle: must be an object")
    key = raw.get("key")
    if key in (None, ""):
        if need_key:
            raise db.ValidationError("moodle: key is required")
        key = None
    elif not (isinstance(key, str) and MOODLE_KEY.fullmatch(key)):
        raise db.ValidationError("moodle: key must look like assign:123")
    course = raw.get("course")
    if course is not None and (isinstance(course, bool) or not isinstance(course, int)):
        raise db.ValidationError("moodle: course must be a whole number")
    seen = raw.get("seen") or {}
    if not isinstance(seen, dict) or len(seen) > 20:
        raise db.ValidationError("moodle: seen must be a small object")
    for name, value in seen.items():
        if not (isinstance(name, str) and len(name) <= 40 and isinstance(value, (str, int, float, bool, type(None)))
                and not (isinstance(value, str) and len(value) > 300)):
            raise db.ValidationError("moodle: seen holds plain values only")
    warn = raw.get("warn") or []
    if not (isinstance(warn, list) and len(warn) <= 4 and all(isinstance(w, str) and len(w) <= 300 for w in warn)):
        raise db.ValidationError("moodle: warn must be a short list of text")
    label = raw.get("label") or ""
    if not isinstance(label, str) or len(label) > 160:
        raise db.ValidationError("moodle: label must be short text")
    out = {"key": key, "course": course, "seen": dict(seen)}
    if label:
        out["label"] = label
    if warn:
        out["warn"] = list(warn)
    if raw.get("uncheck"):
        out["uncheck"] = True
    return out


def _moodle_flags(row: _Row, block: dict | None) -> None:
    """Show the sync's own notes on the row, and start it unchecked when the sync asked for that."""
    if not block:
        return
    for text in block.get("warn", []):
        row.warn(text)
    if block.get("uncheck"):
        row.checked = False


def _linked_assessment(ctx: Ctx, key: str) -> dict | None:
    found = ctx.conn.execute("SELECT assessment_id FROM moodle_items WHERE key = ?", (key,)).fetchone()
    return db.get_row(ctx.conn, "assessments", found[0]) if found and found[0] is not None else None


def _item_of(ctx: Ctx, assessment_id: int) -> str | None:
    found = ctx.conn.execute("SELECT key FROM moodle_items WHERE assessment_id = ?", (assessment_id,)).fetchone()
    return found[0] if found else None


def _write_item(ctx: Ctx, block: dict, assessment_id: int) -> dict | None:
    """Link ``block['key']`` to the assessment and remember the Moodle values in ``seen``. Returns the row as it was
    (None when there was none) so an undo can put it back."""
    found = ctx.conn.execute("SELECT * FROM moodle_items WHERE key = ?", (block["key"],)).fetchone()
    prev = dict(found) if found else None
    last = json.loads(prev["last_seen"] or "{}") if prev else {}
    merged = json.dumps({**last, **block["seen"]}, ensure_ascii=False, sort_keys=True)
    stamp = fmt_dt(ctx.now)
    if prev:
        ctx.conn.execute("UPDATE moodle_items SET moodle_course_id = ?, assessment_id = ?, last_seen = ?, "
                         "updated_at = ? WHERE key = ?",
                         (block["course"] if block["course"] is not None else prev["moodle_course_id"],
                          assessment_id, merged, stamp, block["key"]))
    else:
        ctx.conn.execute("INSERT INTO moodle_items (key, moodle_course_id, assessment_id, last_seen, updated_at) "
                         "VALUES (?, ?, ?, ?, ?)", (block["key"], block["course"], assessment_id, merged, stamp))
    return prev


def _restore_item(ctx: Ctx, info: dict | None) -> None:
    """Undo of ``_write_item``: ``info`` is ``{key, prev}``."""
    if not info:
        return
    prev = info["prev"]
    if prev is None:
        ctx.conn.execute("DELETE FROM moodle_items WHERE key = ?", (info["key"],))
    else:
        ctx.conn.execute("UPDATE moodle_items SET moodle_course_id = ?, assessment_id = ?, last_seen = ?, "
                         "updated_at = ? WHERE key = ?",
                         (prev["moodle_course_id"], prev["assessment_id"], prev["last_seen"], prev["updated_at"],
                          info["key"]))


def _number(f: dict, key: str) -> float | None:
    value = f.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip().replace(",", "."))
        except ValueError:
            raise db.ValidationError(f"{key}: must be a number") from None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise db.ValidationError(f"{key}: must be a number")
    return float(value)


def _g(value) -> str:
    return f"{value:g}"


def _status_phrase(status: str, score, max_score) -> str:
    if status == "graded" and score is not None and max_score is not None:
        return f"graded {_g(score)}/{_g(max_score)}"
    if status == "graded" and score is not None:
        return f"graded {_g(score)}"
    return status


def _check_update_assessment(ctx: Ctx, f: dict, row: _Row):
    _, ident = _target(f, ("assessment",))
    a = db.require_row(ctx.conn, "assessments", ident)
    course = db.get_row(ctx.conn, "courses", a["course_id"])
    name = _named(course, a["title"])
    block = _moodle_block(f, need_key=False)
    if block and block["key"]:
        taken = _item_of(ctx, ident)
        if taken and taken != block["key"]:
            raise db.ValidationError(f"{name} is already linked to a different Moodle item")
        other = _linked_assessment(ctx, block["key"])
        if other and other["id"] != ident:
            raise db.ValidationError(f"That Moodle item is already linked to {other['title']}")

    changes: dict = {}
    parts: list[str] = []
    norm = {**_target_norm("assessment", ident)}
    if "title" in f:
        title = _named(course, str(f["title"]).strip())
        norm["title"] = title
        if title != a["title"]:
            changes["title"] = title
            parts.append(f'renamed "{a["title"]}" to "{title}"')
    if "date" in f:
        day, time_s, ref_used = _day_time(ctx, f, row, "deadline")
        due = f"{fmt_date(day)}T{time_s or a['due'][11:16]}"
        norm.update({"date": fmt_date(day), **_time_fields(f, time_s or a["due"][11:16], ref_used)})
        if due != a["due"]:
            changes["due"] = due
            parts.append(f"due {when.fmt_when(parse_dt(a['due']))} to {when.fmt_when(parse_dt(due))}")
            _term_end_warning(ctx, row, day)
    elif "time" in f or "time_ref" in f:
        raise db.ValidationError("date: is required with a time")
    status = f.get("status")
    if status is not None:
        if status not in ASSESSMENT_STATUSES:
            raise db.ValidationError("status: must be one of " + ", ".join(ASSESSMENT_STATUSES))
        norm["status"] = status
        if status != a["status"]:
            changes["status"] = status
    if "confirmed" in f:                          # D15: a move or postponement found in an announcement or email
        norm["confirmed"] = _bool(f, "confirmed", 1)
        if norm["confirmed"] != a["confirmed"]:
            changes["confirmed"] = norm["confirmed"]
            if not norm["confirmed"]:
                parts.append("not confirmed")
    if f.get("source_note"):
        norm["source_note"] = str(f["source_note"])
        if norm["source_note"] != a["source_note"]:
            changes["source_note"] = norm["source_note"]
    if "postponed" in f:                          # D18: the date is to come (or has come)
        norm["postponed"] = _bool(f, "postponed", 0)
        if norm["postponed"] != a["postponed"]:
            changes["postponed"] = norm["postponed"]
            parts.append("postponed, date to come" if norm["postponed"] else "no longer postponed")
    if f.get("news_at"):
        norm["news_at"] = str(f["news_at"])
        if norm["news_at"] != a.get("news_at"):
            changes["news_at"] = norm["news_at"]
    score, max_score = _number(f, "score"), _number(f, "max_score")
    for key, value in (("score", score), ("max_score", max_score)):
        if value is not None:
            norm[key] = value
            if a[key] is None or abs(a[key] - value) > 1e-9:
                changes[key] = value
    if changes:
        db.clean_record(db.table("assessments"), changes)          # the API's own messages for bad values
        merged = {**a, **changes}
        if merged["max_score"] is not None and merged["max_score"] <= 0:
            raise db.ValidationError("max_score: must be greater than 0")
        if {"status", "score", "max_score"} & set(changes):
            if "status" in changes or merged["status"] == "graded":
                parts.append(_status_phrase(merged["status"], merged["score"], merged["max_score"]))
            else:
                parts.append(f"score {_g(merged['score'])}"
                             + (f"/{_g(merged['max_score'])}" if merged["max_score"] is not None else ""))
        if a["status"] in ("submitted", "graded") and changes.get("status") == "upcoming":
            row.warn(f"It is marked {a['status']} now.")
    _moodle_flags(row, block)
    if block:
        norm["moodle"] = block
    if not changes:
        row.warn("Compass already has this.", uncheck=True)
        row.summary = f"{name}: already up to date"
    else:
        row.summary = f"{name}: " + ", ".join(parts)
    return {**norm, **_pick(f, "said")}, {"id": ident, "changes": changes, "name": name, "moodle": block}


def _apply_update_assessment(ctx: Ctx, plan: dict):
    before = db.require_row(ctx.conn, "assessments", plan["id"])
    after = db.update_row(ctx.conn, "assessments", plan["id"], plan["changes"], ctx.now)
    undo = {"name": plan["name"], "id": plan["id"], "before": {k: before[k] for k in plan["changes"]}, "after": after}
    block = plan.get("moodle")
    if block and block["key"]:
        undo["item"] = {"key": block["key"], "prev": _write_item(ctx, block, plan["id"])}
    return {"table": "assessments", "id": plan["id"]}, undo


def _undo_update_assessment(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "assessments", undo["id"])
    if current is None:
        return _gone(undo)
    if not _same(current, undo["after"]):
        return _edited(undo)
    if undo["before"]:
        db.update_row(ctx.conn, "assessments", undo["id"], undo["before"], ctx.now)
    _restore_item(ctx, undo.get("item"))
    return None


def _check_link_moodle_item(ctx: Ctx, f: dict, row: _Row):
    _, ident = _target(f, ("assessment",))
    a = db.require_row(ctx.conn, "assessments", ident)
    course = db.get_row(ctx.conn, "courses", a["course_id"])
    name = _named(course, a["title"])
    block = _moodle_block(f)
    taken = _item_of(ctx, ident)
    if taken == block["key"]:
        row.warn("Already linked.", uncheck=True)
    elif taken:
        raise db.ValidationError(f"{name} is already linked to a different Moodle item")
    other = _linked_assessment(ctx, block["key"])
    if other and other["id"] != ident:
        raise db.ValidationError(f"That Moodle item is already linked to {other['title']}")
    _moodle_flags(row, block)
    label = block.get("label") or block["key"]
    row.summary = f"Link Moodle “{label}” to {name}"
    return ({**_target_norm("assessment", ident), "moodle": block, **_pick(f, "said")},
            {"id": ident, "name": name, "moodle": block})


def _apply_link_moodle_item(ctx: Ctx, plan: dict):
    prev = _write_item(ctx, plan["moodle"], plan["id"])
    return ({"table": "assessments", "id": plan["id"]},
            {"name": plan["name"], "id": plan["id"], "item": {"key": plan["moodle"]["key"], "prev": prev}})


def _undo_link_moodle_item(ctx: Ctx, undo: dict):
    _restore_item(ctx, undo["item"])
    return None


def _check_set_course(ctx: Ctx, f: dict, row: _Row):
    course = _course(ctx, f, required=True)
    grade = _number(f, "current_grade")
    if grade is None:
        raise db.ValidationError("current_grade: is required")
    db.clean_record(db.table("courses"), {"current_grade": grade})
    block = _moodle_block(f, need_key=False)
    _moodle_flags(row, block)
    old = course["current_grade"]
    if old is not None and abs(old - grade) < 1e-9:
        row.warn("Compass already has this.", uncheck=True)
    elif old is not None:
        row.warn(f"Compass has {_g(old)} now.")
    row.summary = f"{course['code']}: course total {_g(grade)}"
    norm = {"course_id": course["id"], "current_grade": grade, **_pick(f, "said")}
    if block:
        norm["moodle"] = block
    return norm, {"id": course["id"], "grade": grade, "code": course["code"], "moodle": block}


def _apply_set_course(ctx: Ctx, plan: dict):
    before = db.require_row(ctx.conn, "courses", plan["id"])
    after = db.update_row(ctx.conn, "courses", plan["id"], {"current_grade": plan["grade"]}, ctx.now)
    undo = {"name": plan["code"], "id": plan["id"], "before": before["current_grade"], "after": after}
    block = plan.get("moodle")
    if block and block.get("course") is not None:
        found = ctx.conn.execute("SELECT last_seen FROM moodle_courses WHERE moodle_id = ?",
                                 (block["course"],)).fetchone()
        if found:
            last = json.loads(found[0] or "{}")
            ctx.conn.execute("UPDATE moodle_courses SET last_seen = ?, updated_at = ? WHERE moodle_id = ?",
                             (json.dumps({**last, **block["seen"]}, sort_keys=True), fmt_dt(ctx.now), block["course"]))
            undo["course_seen"] = {"moodle_id": block["course"], "prev": found[0]}
    return {"table": "courses", "id": plan["id"]}, undo


def _undo_set_course(ctx: Ctx, undo: dict):
    current = db.get_row(ctx.conn, "courses", undo["id"])
    if current is None:
        return _gone(undo)
    if not _same(current, undo["after"]):
        return _edited(undo)
    db.update_row(ctx.conn, "courses", undo["id"], {"current_grade": undo["before"]}, ctx.now)
    info = undo.get("course_seen")
    if info:
        ctx.conn.execute("UPDATE moodle_courses SET last_seen = ? WHERE moodle_id = ?",
                         (info["prev"], info["moodle_id"]))
    return None


# --------------------------------------------------------------------------
# what_now (read only)
# --------------------------------------------------------------------------

def _check_what_now(ctx: Ctx, f: dict, row: _Row):
    row.summary = "Show what to do now"
    return _pick(f, "said"), {}


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

def _same(current, after) -> bool:
    """Is the row still as the action left it? A column added since (NULL in the row, absent from the log) is no edit."""
    if not isinstance(current, dict) or not isinstance(after, dict):
        return current == after
    return all(current.get(k) == after.get(k) for k in {*current, *after})


def _edited(undo: dict) -> str:
    return f"{undo['name']} was edited after this, so it was left as it is."


def _gone(undo: dict) -> str:
    return f"{undo['name']} was deleted after this, so there was nothing to restore."


@dataclass(frozen=True)
class Op:
    """One kind of change. ``check(ctx, fields, row)`` returns ``(normalized, plan)`` or
    raises ``ValidationError``/``NotFound``; ``apply(ctx, plan)`` returns ``(ref, undo)``;
    ``undo(ctx, undo)`` returns None when it restored everything, else why it did not."""
    check: Callable
    apply: Callable | None = None
    undo: Callable | None = None

    @property
    def changes(self) -> bool:
        return self.apply is not None


OPS: dict[str, Op] = {
    "add_assessment": Op(_check_add_assessment, _apply_add_assessment, _undo_add_assessment),
    "add_task": Op(_check_add_task, _apply_add_task, _undo_add_task),
    "add_event": Op(_check_add_event, _apply_add_event, _undo_add_event),
    "mark_attendance": Op(_check_mark_attendance, _apply_mark_attendance, _undo_mark_attendance),
    "reschedule": Op(_check_reschedule, _apply_reschedule, _undo_reschedule),
    "skip_occurrence": Op(_check_skip_occurrence, _apply_occurrence_change, _undo_occurrence_change),
    "move_occurrence": Op(_check_move_occurrence, _apply_occurrence_change, _undo_occurrence_change),
    "restore_occurrence": Op(_check_restore_occurrence, _apply_restore_occurrence, _undo_restore_occurrence),
    "set_mode": Op(_check_set_mode, _apply_set_mode, _undo_set_mode),
    "complete_task": Op(_check_complete_task, _apply_complete_task, _undo_complete_task),
    "mark_assessment": Op(_check_mark_assessment, _apply_mark_assessment, _undo_mark_assessment),
    "update_assessment": Op(_check_update_assessment, _apply_update_assessment, _undo_update_assessment),
    "link_moodle_item": Op(_check_link_moodle_item, _apply_link_moodle_item, _undo_link_moodle_item),
    "set_course": Op(_check_set_course, _apply_set_course, _undo_set_course),
    "what_now": Op(_check_what_now),
}


def _check(ctx: Ctx, op, fields) -> tuple[dict, dict | None]:
    """Check one action. Returns ``(public result, plan)``; the plan is None on an error."""
    result = {"op": op if isinstance(op, str) else None, "ok": False, "normalized": {}, "summary": "",
              "warnings": [], "notes": [], "error": None, "checked": False}
    try:
        if op not in OPS:
            raise db.ValidationError(f"Unknown action: {op}")
        row = _Row()
        clean = _clean_fields(fields)
        result["normalized"] = clean
        normalized, plan = OPS[op].check(ctx, clean, row)
    except (db.ValidationError, db.NotFound, Conflict) as exc:
        result["error"] = exc.message if isinstance(exc, Conflict) else str(exc)
        return result, None
    result.update(ok=True, normalized=normalized, summary=row.summary, warnings=row.warnings,
                  notes=row.notes, checked=row.checked)
    return result, plan


def validate(op, fields, conn: sqlite3.Connection, now: datetime) -> dict:
    """Check one action without writing anything.

    Returns ``{op, ok, normalized, summary, warnings, notes, error, checked}``.
    ``normalized`` holds the cleaned fields (dates as ``YYYY-MM-DD``, times as ``HH:MM``,
    defaults filled in) and is accepted back unchanged by ``validate``. ``warnings`` are
    shown in amber and the row stays selectable; ``checked`` is the state the row should
    start in (a likely duplicate starts unchecked). ``notes`` are plain information, for
    example what "after Isha" worked out to. A hard problem sets ``ok`` False and ``error``.
    """
    return _check(make_ctx(conn, now), op, fields)[0]


# --------------------------------------------------------------------------
# Applying and undoing
# --------------------------------------------------------------------------

@contextmanager
def atomic(conn: sqlite3.Connection):
    """Everything inside happens or none of it does (a savepoint, so it nests)."""
    conn.execute("SAVEPOINT compass_actions")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO SAVEPOINT compass_actions")
        conn.execute("RELEASE SAVEPOINT compass_actions")
        raise
    conn.execute("RELEASE SAVEPOINT compass_actions")


def apply_items(ctx: Ctx, items: list[dict]) -> tuple[list[dict], list[dict]]:
    """Validate and apply ``items`` (``{key, op, fields}``) in order, inside ``atomic``.

    Returns ``(applied, undo_records)``. The first item that no longer validates raises
    ``ValidationError("Nothing was changed: ...")`` and undoes the ones before it.
    """
    applied, records = [], []
    with atomic(ctx.conn):
        for item in items:
            result, plan = _check(ctx, item["op"], item["fields"])
            if not result["ok"]:
                raise db.ValidationError(f"Nothing was changed: {result['error']}")
            op = OPS[item["op"]]
            if not op.changes:
                applied.append({"key": item["key"], "op": item["op"], "ref": None, "summary": result["summary"]})
                continue
            ref, undo = op.apply(ctx, plan)
            applied.append({"key": item["key"], "op": item["op"], "ref": ref, "summary": result["summary"]})
            records.append({"key": item["key"], "op": item["op"], "summary": result["summary"],
                            "undo": undo, "undone": False})
    return applied, records


def undo_records(ctx: Ctx, records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Undo ``records`` newest first. Returns ``(undone, kept)``; a record that was undone is
    marked ``undone`` in place. Run it inside ``atomic``."""
    undone, kept = [], []
    for record in reversed(records):
        if record.get("undone"):
            continue
        reason = OPS[record["op"]].undo(ctx, record["undo"])
        if reason is None:
            record["undone"] = True
            undone.append({"key": record["key"], "summary": record["summary"]})
        else:
            kept.append({"key": record["key"], "reason": reason})
    undone.reverse()
    kept.reverse()
    return undone, kept


# --------------------------------------------------------------------------
# The proposal / apply log (table assistant_log, V3-DESIGN 3.9)
# --------------------------------------------------------------------------

LOG_KINDS = ("tell", "moodle", "announcement", "email")
AUTO_ENGINE = "moodle-auto"                 # the log rows of items the Moodle check added by itself (D14)
DECLINED_META = "moodle_declined"           # Moodle items whose automatic add was undone: they are proposed from then on


def _dump(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _load(text):
    return None if text is None else json.loads(text)


def _log_row(conn: sqlite3.Connection, log_id: int) -> dict:
    found = conn.execute("SELECT * FROM assistant_log WHERE id = ?", (log_id,)).fetchone()
    if found is None:
        raise db.NotFound(f"No proposal with id {log_id}")
    row = dict(found)
    for key in ("source", "proposal", "applied", "undo"):
        row[key] = _load(row[key])
    return row


def create_proposal(conn: sqlite3.Connection, now: datetime, kind: str, text: str, items: list[dict], *,
                    engine_name: str | None = None, model: str | None = None, ms: int | None = None,
                    source: dict | None = None, source_ref: str | None = None,
                    reply: str | None = None, question: str | None = None) -> int:
    """Store a pending proposal and return its log id.

    ``items`` are ``{op, fields, said?}``; each gets a ``key`` (``"1"``, ``"2"``, ...) unless
    it has one. A ``source_ref`` that was already stored raises ``sqlite3.IntegrityError``
    (the API answers 409), so one announcement or email is proposed once.
    """
    if kind not in LOG_KINDS:
        raise db.ValidationError("kind: must be one of " + ", ".join(LOG_KINDS))
    if kind == "tell" and len(items) > MAX_ACTIONS:
        raise db.ValidationError(f"At most {MAX_ACTIONS} actions at a time")
    stored = [{"key": str(item.get("key") or i), "op": item["op"], "said": item.get("said"),
               "fields": item.get("fields") or {}} for i, item in enumerate(items, 1)]
    if len({s["key"] for s in stored}) != len(stored):
        raise db.ValidationError("items: keys must be different")
    cur = conn.execute(
        "INSERT INTO assistant_log (created_at, kind, text, engine, model, ms, status, source_ref, source, proposal) "
        "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
        (fmt_dt(now), kind, text or "", engine_name, model, ms, source_ref, _dump(source),
         _dump({"reply": reply, "question": question, "items": stored})))
    return cur.lastrowid


def proposal_items(conn: sqlite3.Connection, now: datetime, log_id: int) -> list[dict]:
    """The items of a stored proposal, checked again now:
    ``{key, op, said, fields, summary, warnings, notes, error, checked}``."""
    ctx = make_ctx(conn, now)
    out = []
    for item in _log_row(conn, log_id)["proposal"]["items"]:
        result, _ = _check(ctx, item["op"], item["fields"])
        out.append({"key": item["key"], "op": item["op"], "said": item.get("said"),
                    "fields": result["normalized"], "summary": result["summary"],
                    "warnings": result["warnings"], "notes": result["notes"], "error": result["error"],
                    "checked": result["checked"]})
    return out


def apply_proposal(conn: sqlite3.Connection, now: datetime, log_id: int, selections) -> dict:
    """Apply the checked items of a pending proposal, in one transaction.

    ``selections`` is ``[{key, checked, fields?}]``. ``fields`` (an edit) is laid over the
    stored fields; a ``null`` clears one. Items left out are not applied. Returns
    ``{log_id, applied: [{key, ref}], undo_available}``.
    """
    log = _log_row(conn, log_id)
    if log["status"] != "pending":
        raise Conflict(f"That proposal was already {log['status']}")
    if not isinstance(selections, list) or not all(isinstance(s, dict) for s in selections):
        raise db.ValidationError("items: must be a list of {key, checked, fields?}")
    stored = {item["key"]: item for item in log["proposal"]["items"]}
    chosen: dict[str, dict] = {}
    for sel in selections:
        key = sel.get("key")
        if key not in stored:
            raise db.ValidationError(f"items: no item with key {key}")
        if key in chosen:
            raise db.ValidationError(f"items: key {key} appears twice")
        edits = sel.get("fields")
        if edits is not None and not isinstance(edits, dict):
            raise db.ValidationError("fields: must be an object")
        chosen[key] = {"checked": bool(sel.get("checked")), "edits": edits or {}}
    items = []
    for key, item in stored.items():             # proposal order, not request order
        pick = chosen.get(key)
        if pick is None or not pick["checked"]:
            continue
        fields = {**item["fields"], **pick["edits"]}
        items.append({"key": key, "op": item["op"], "fields": fields})
    if not items:
        raise db.ValidationError("Nothing was selected")

    ctx = make_ctx(conn, now)
    with atomic(conn):
        applied, records = apply_items(ctx, items)
        for item in items:                         # keep what was really applied in the log
            stored[item["key"]]["fields"] = item["fields"]
        log["proposal"]["items"] = list(stored.values())
        conn.execute(
            "UPDATE assistant_log SET status = 'applied', applied = ?, undo = ?, applied_at = ?, proposal = ? "
            "WHERE id = ?",
            (_dump([{k: a[k] for k in ("key", "op", "ref", "summary")} for a in applied]), _dump(records),
             fmt_dt(now), _dump(log["proposal"]), log_id))
    return {"log_id": log_id, "applied": [{"key": a["key"], "ref": a["ref"]} for a in applied],
            "undo_available": bool(records)}


def _remember_declined(conn: sqlite3.Connection, records: list[dict]) -> None:
    """Keep the Moodle items of an undone automatic add (``assign:31031``), so the next check proposes them instead."""
    try:
        keys = set(json.loads(db.get_meta(conn, DECLINED_META) or "[]"))
    except ValueError:
        keys = set()
    keys |= {r["key"].rsplit(":", 1)[0] for r in records}
    db.set_meta(conn, DECLINED_META, json.dumps(sorted(keys)))


def undo_log(conn: sqlite3.Connection, now: datetime, log_id: int) -> dict:
    """Undo an applied proposal. Returns ``{undone: [{key, summary}], kept: [{key, reason}]}``.

    Something edited after the apply is kept as it is and named with the reason; the rest
    is still undone. Calling it again retries only what was kept.
    """
    log = _log_row(conn, log_id)
    records = log["undo"] or []
    if log["status"] == "undone":
        raise Conflict("That was already undone")
    if log["status"] != "applied":
        raise Conflict(f"Nothing to undo: it was {log['status']}")
    if not records:
        raise Conflict("That request made no changes, so there is nothing to undo")
    if all(r["undone"] for r in records):
        raise Conflict("That was already undone")
    ctx = make_ctx(conn, now)
    with atomic(conn):
        undone, kept = undo_records(ctx, records)
        finished = all(r["undone"] for r in records)
        conn.execute("UPDATE assistant_log SET undo = ?, status = ?, undone_at = ? WHERE id = ?",
                     (_dump(records), "undone" if finished else "applied",
                      fmt_dt(now) if finished else log["undone_at"], log_id))
        if log["engine"] == AUTO_ENGINE:
            _remember_declined(conn, [r for r in records if r["undone"]])
    return {"undone": undone, "kept": kept}


def dismiss_proposal(conn: sqlite3.Connection, log_id: int) -> dict:
    """Cancel a pending proposal (the Cancel button). Anything already decided is left as it is."""
    log = _log_row(conn, log_id)
    if log["status"] == "pending":
        conn.execute("UPDATE assistant_log SET status = 'dismissed' WHERE id = ?", (log_id,))
        return {"dismissed": True}
    return {"dismissed": log["status"] == "dismissed"}


def dismiss_stale(conn: sqlite3.Connection, now: datetime, kind: str = "tell", hours: int = 24) -> int:
    """Close ``kind`` proposals that were never decided (a closed tab never presses Cancel)."""
    cutoff = fmt_dt(now - timedelta(hours=hours))
    return conn.execute("UPDATE assistant_log SET status = 'dismissed' WHERE status = 'pending' AND kind = ? "
                        "AND created_at < ?", (kind, cutoff)).rowcount


def list_log(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    """The newest log rows, without the proposal and undo internals."""
    out = []
    for found in conn.execute("SELECT id FROM assistant_log ORDER BY created_at DESC, id DESC LIMIT ?",
                              (limit,)).fetchall():
        log = _log_row(conn, found["id"])
        records = log["undo"] or []
        out.append({"id": log["id"], "created_at": log["created_at"], "kind": log["kind"],
                    "text": log["text"], "engine": log["engine"], "model": log["model"], "ms": log["ms"],
                    "status": log["status"], "source_ref": log["source_ref"], "source": log["source"],
                    "applied": log["applied"] or [], "applied_at": log["applied_at"],
                    "undone_at": log["undone_at"],
                    "undo_available": log["status"] == "applied" and any(not r["undone"] for r in records)})
    return out


def clear_log(conn: sqlite3.Connection) -> int:
    """Delete the history (D9), except proposals still waiting for a decision. Returns the count."""
    return conn.execute("DELETE FROM assistant_log WHERE status != 'pending'").rowcount
