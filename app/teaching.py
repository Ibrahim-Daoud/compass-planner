"""The two pieces of work behind an exam or submission date of a course the user teaches: writing it and grading it.

Both are ordinary tasks with a ``course_id`` and no ``assessment_id``: linked tasks would copy the assessment's date
onto themselves and leave the overdue list once it has passed. So moving the assessment does not move them; planning
again with new dates does.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from app import db, engine
from app.db import ValidationError

LEAD_DAYS = 7       # write by this long before the date, grade by this long after it

# (body prefix, task kind, title prefix)
_JOBS = (("write", "exam_setting", "Write"), ("grade", "grading", "Grade"))


def suggest(assessment: dict, today: date) -> dict:
    """``{"write": date | None, "grade": date | None}`` for a new task, never in the past. Nothing is suggested for
    writing once the date has gone by, nor at all while it is postponed (the real date is not known)."""
    if assessment.get("postponed"):
        return {"write": None, "grade": None}
    day = db.parse_date(assessment["due"][:10])
    lead = timedelta(days=LEAD_DAYS)
    return {"write": max(day - lead, today).isoformat() if day >= today else None,
            "grade": max(day + lead, today).isoformat()}


def _clean(column: str, field: str, value):
    """Validate as the tasks column would, naming the request's field in the message."""
    try:
        return db.clean_value(db.table("tasks").by_name[column], value)
    except ValidationError as exc:
        raise ValidationError(f"{field}: {str(exc).split(': ', 1)[-1]}") from None


def _open_task(conn: sqlite3.Connection, course_id: int, kind: str, title: str) -> int | None:
    """An unfinished task of this name; one handed to someone else still counts."""
    row = conn.execute("SELECT id FROM tasks WHERE course_id = ? AND kind = ? AND title = ? AND assessment_id IS NULL "
                       "AND status IN ('todo', 'doing', 'delegated') ORDER BY id", (course_id, kind, title)).fetchone()
    return row["id"] if row else None


def plan(conn: sqlite3.Connection, now: datetime, assessment_id: int, body: dict) -> dict:
    """``{write_by, grade_by, write_min, grade_min}``, all optional -> ``{"tasks": [row, ...]}``.

    A date left out means the suggested one for a new task and no change to an open one; ``null`` or ``""`` leaves
    that job alone. Planning again updates the open tasks of the same name instead of adding more.
    """
    assessment = db.require_row(conn, "assessments", assessment_id)
    course = db.require_row(conn, "courses", assessment["course_id"])
    if course["kind"] not in engine.TEACHING_KINDS:
        raise ValidationError(f"{course['code']} is not a course you teach")
    if course["archived"]:
        raise ValidationError(f"{course['code']} is archived")
    defaults = suggest(assessment, engine.logical_date(now, db.get_settings(conn)))

    writes = []                     # everything is checked before the first task is written
    for job, kind, verb in _JOBS:
        title = f"{verb}: {assessment['title']}"
        changes = {}
        minutes = body.get(f"{job}_min")
        if minutes is not None and minutes != "":
            changes["estimate_min"] = _clean("estimate_min", f"{job}_min", minutes)
        key = f"{job}_by"
        if key in body and body[key] in (None, ""):
            continue
        task_id = _open_task(conn, course["id"], kind, title)
        if key in body:
            changes["due"] = _clean("due", key, body[key])
        elif task_id is None:
            if defaults[job] is None:
                continue
            changes["due"] = _clean("due", key, defaults[job])
        if task_id is None:
            changes.update(title=title, kind=kind, category="academic", course_id=course["id"])
        writes.append((task_id, changes))
    if not writes:
        raise ValidationError("Give a date for writing or for grading")

    tasks = [db.insert_row(conn, "tasks", changes, now) if task_id is None
             else db.update_row(conn, "tasks", task_id, changes, now)
             for task_id, changes in writes]
    return {"tasks": tasks}
