"""The exam runway (V3-DESIGN D17): study sessions planned before an exam, midterm, final or quiz.

When one of those is added by any route (the form, Tell Compass, the Moodle check, an .ics import) ``db.insert_row`` calls
``sync_assessment``, which plans study sessions in the free time before it:

=========  =========  ==========================
type       sessions   starts (days before)
=========  =========  ==========================
final      5          10
midterm    4          7
exam       4          7
quiz       2          3
=========  =========  ==========================

Rules, all checked here and nowhere else:

* A session is an ordinary task: ``source engine``, ``kind study``, category academic, the exam's course, linked with
  ``assessment_id``, ``planned_date`` = its day, ``due`` = the end of that day, about ``block_max`` minutes
  ("Study for SW 612 Midterm (2 of 4)"). It competes in the academic lane like any other task.
* At most one session per day per exam, on a day before the exam's own day (so never on or after the exam time), and
  not before the window opens or before today.
* A day takes a session only when it has room by the same rules ``engine.reschedule`` uses: fewer than three planned
  priorities and enough spare capacity (``engine.day_capacity``, 60% of free time by default) after what is planned
  already. When fewer days fit than sessions wanted, fewer are planned (``planned`` < ``wanted``), never an overloaded day.
* The sessions are spread over the days that fit, the last on the latest one.
* If the exam moves (or its type changes), the sessions that are not done are planned again; done ones stay and count.
  If it is submitted, graded, excused, missed, past, or no longer a runway type, the open ones are removed. Deleting the
  exam deletes them (``db.delete_row``). Undoing the add removes the exam and so them.
* The exam's own "Prepare:" task is never touched.
* Assessments that exist already get sessions only when asked (``plan_existing``, the button in Settings > Alerts). After
  that, or when an exam is added, changing it keeps the plan in step; an exam that was never planned is left alone.

The ``runway`` table (schema v7) marks the assessments Compass plans for; its ``due`` is the due date the sessions were
planned for.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from app import db, engine
from app import recurrence as rc
from app.recurrence import fmt_date, fmt_dt, parse_date, parse_dt

SESSIONS = {"final": 5, "midterm": 4, "exam": 4, "quiz": 2}
WINDOW_DAYS = {"final": 10, "midterm": 7, "exam": 7, "quiz": 3}
KIND = "study"


def session_count(kind: str | None) -> int:
    """How many study sessions this assessment type asks for (0: none)."""
    return SESSIONS.get(kind or "", 0)


def session_title(assessment: dict, number: int, total: int) -> str:
    return f"Study for {assessment['title']} ({number} of {total})"


def wants_runway(assessment: dict, now: datetime) -> bool:
    """True while the assessment is a runway type, still upcoming and not yet past."""
    if assessment.get("status") != "upcoming" or assessment.get("type") not in SESSIONS:
        return False
    try:
        return parse_dt(assessment["due"]) > now
    except (KeyError, TypeError, ValueError):
        return False


def _sessions(conn: sqlite3.Connection, assessment_id: int) -> list[dict]:
    rows = conn.execute(
        f"SELECT * FROM tasks WHERE assessment_id = ? AND {db.RUNWAY_TASK} ORDER BY planned_date, id",
        (assessment_id,)).fetchall()
    return [db.decode_row(db.TABLES["tasks"], r) for r in rows]


def _marker(conn: sqlite3.Connection, assessment_id: int):
    return conn.execute("SELECT * FROM runway WHERE assessment_id = ?", (assessment_id,)).fetchone()


def _remove_open(conn: sqlite3.Connection, assessment_id: int) -> int:
    marks = ", ".join("?" for _ in db._FOLLOW_STATUSES)
    cur = conn.execute(
        f"DELETE FROM tasks WHERE assessment_id = ? AND {db.RUNWAY_TASK} AND status IN ({marks})",
        (assessment_id, *db._FOLLOW_STATUSES))
    return cur.rowcount


# --------------------------------------------------------------------------
# Choosing the days
# --------------------------------------------------------------------------

def _room_today(day: date, now: datetime, data: dict) -> int:
    """Capacity left on ``day`` when it is today: only the free time still ahead counts."""
    settings = data.get("settings", {})
    occs = rc.expand_events(data.get("events", []), day - timedelta(days=1), day + timedelta(days=1),
                            engine.setting(settings, "term_end"))
    left = 0
    for start, end in engine.free_slots(day, occs, settings):
        start = max(start, now)
        if end > start:
            left += engine._minutes(end - start)
    return int(left * float(engine.setting(settings, "max_planned_ratio")))


def candidate_days(assessment: dict, now: datetime, data: dict) -> list[str]:
    """The days (oldest first) that could take a session for this assessment: inside its window, before its own day,
    not before today, with room under the 3-priority and capacity rules."""
    settings = data.get("settings", {})
    today = engine.logical_date(now, settings)
    exam_day = parse_dt(assessment["due"]).date()
    first = max(today, exam_day - timedelta(days=WINDOW_DAYS[assessment["type"]]))
    last = exam_day - timedelta(days=1)
    block = int(engine.setting(settings, "block_max"))
    cost = engine._clamp(block, int(engine.setting(settings, "block_min")),
                         block * engine.MAX_BLOCKS_PER_TASK)
    counts, minutes = engine._planned_load(data, None)
    out = []
    day = first
    while day <= last:
        key = fmt_date(day)
        if counts.get(key, 0) < engine.MAX_PRIORITIES_PER_DAY:
            capacity = _room_today(day, now, data) if day == today else engine.day_capacity(day, data)[1]
            if capacity - minutes.get(key, 0) >= cost:
                out.append(key)
        day += timedelta(days=1)
    return out


def spread(days: list[str], count: int) -> list[str]:
    """``count`` of the ``days``, evenly spread, the first and the last of them included. All of them when there are
    no more days than sessions; one session goes on the latest day."""
    if count <= 0 or not days:
        return []
    if len(days) <= count:
        return list(days)
    if count == 1:
        return [days[-1]]
    last = len(days) - 1
    return [days[round(k * last / (count - 1))] for k in range(count)]


def _make_room(conn: sqlite3.Connection, assessment: dict, now: datetime, data: dict) -> list[str]:
    """The nearest exam is not left with no session only because later ones were planned first.

    When ``assessment`` found no day, one open session of a LATER exam is taken off a day in its window: the latest exam
    first, the day closest to ``assessment`` first. Only a session Compass placed and nobody has touched (to do, on the
    day it was planned for, never rescheduled, not pinned), of an exam that keeps at least one other open session. It
    moves to another day of its own exam that has room, or is dropped. Returns the freed day as ``[day]``, else ``[]``."""
    pinned = {plan.get(f"{lane}_task_id") for plan in (data.get("day_plans") or {}).values() for lane in engine.LANES}
    later = sorted((a for a in data["assessments"] if a["id"] != assessment["id"] and a["due"] > assessment["due"]
                    and wants_runway(a, now)), key=lambda a: (a["due"], a["id"]), reverse=True)
    for other in later:
        open_ = [s for s in _sessions(conn, other["id"]) if s["status"] in db._FOLLOW_STATUSES]
        if len(open_) < 2:
            continue
        for session in reversed([s for s in open_ if _untouched(s, pinned)]):
            without = {**data, "tasks": [t for t in data["tasks"] if t["id"] != session["id"]]}
            day = session["planned_date"]
            if day not in candidate_days(assessment, now, without):
                continue
            _move_off(conn, other, session, now, data)
            return [day]
    return []


def _untouched(session: dict, pinned: set) -> bool:
    return (session["status"] == "todo" and not session["reschedule_count"] and session["id"] not in pinned
            and session["due"] == f"{session['planned_date']}T23:59")


def _move_off(conn: sqlite3.Connection, assessment: dict, session: dict, now: datetime, data: dict) -> None:
    """Take a session off its day: onto the latest other day of its exam with room, else remove it."""
    taken = {s["planned_date"] for s in _sessions(conn, assessment["id"])}
    free = [d for d in candidate_days(assessment, now, data) if d not in taken]
    if free:
        conn.execute("UPDATE tasks SET planned_date = ?, due = ?, updated_at = ? WHERE id = ?",
                     (free[-1], f"{free[-1]}T23:59", fmt_dt(now), session["id"]))
    else:
        conn.execute("DELETE FROM tasks WHERE id = ?", (session["id"],))
        conn.execute("UPDATE runway SET planned = planned - 1, updated_at = ? WHERE assessment_id = ?",
                     (fmt_dt(now), assessment["id"]))
    done = sum(1 for s in _sessions(conn, assessment["id"]) if s["status"] == "done")
    _renumber(conn, assessment, done, SESSIONS[assessment["type"]], now)


# --------------------------------------------------------------------------
# Keeping the sessions in step with the assessment
# --------------------------------------------------------------------------

def _stamp(conn: sqlite3.Connection, assessment_id: int, due: str, wanted: int, planned: int, now: datetime) -> None:
    stamp = fmt_dt(now)
    conn.execute(
        "INSERT INTO runway (assessment_id, due, wanted, planned, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(assessment_id) DO UPDATE SET due = excluded.due, wanted = excluded.wanted, "
        "planned = excluded.planned, updated_at = excluded.updated_at",
        (assessment_id, due, wanted, planned, stamp, stamp))


def _renumber(conn: sqlite3.Connection, assessment: dict, done: int, total: int, now: datetime) -> None:
    """Open sessions follow the assessment's title and course, and count on from the done ones."""
    marks = ", ".join("?" for _ in db._FOLLOW_STATUSES)
    rows = conn.execute(
        f"SELECT id, title, course_id FROM tasks WHERE assessment_id = ? AND {db.RUNWAY_TASK} AND status IN ({marks}) "
        "ORDER BY planned_date, id", (assessment["id"], *db._FOLLOW_STATUSES)).fetchall()
    for number, row in enumerate(rows, start=done + 1):
        title = session_title(assessment, number, total)
        if row["title"] != title or row["course_id"] != assessment["course_id"]:
            conn.execute("UPDATE tasks SET title = ?, course_id = ?, updated_at = ? WHERE id = ?",
                         (title, assessment["course_id"], fmt_dt(now), row["id"]))


def sync_assessment(conn: sqlite3.Connection, assessment_id: int, now: datetime, *, manage: bool = False) -> dict | None:
    """Bring the study sessions of one assessment in step with it. Called after every insert, update and (via
    ``plan_existing``) on request.

    ``manage`` says this assessment may be planned for the first time (a new one, or the button); without it an
    assessment that was never planned is left alone. Returns ``{wanted, planned, done, days}`` or None when nothing
    applies."""
    a = db.get_row(conn, "assessments", assessment_id)
    if a is None:
        return None
    marker = _marker(conn, assessment_id)
    if marker is None and not manage:
        return None
    if a["type"] not in SESSIONS or not db.is_study_course(conn, a["course_id"]):
        _remove_open(conn, assessment_id)
        conn.execute("DELETE FROM runway WHERE assessment_id = ?", (assessment_id,))
        return None
    total = SESSIONS[a["type"]]
    sessions = _sessions(conn, assessment_id)
    done = sum(1 for s in sessions if s["status"] == "done")
    if not wants_runway(a, now):
        _remove_open(conn, assessment_id)
        _stamp(conn, assessment_id, "", total, 0, now)        # an empty due: coming back to "upcoming" plans again
        return {"wanted": total, "planned": 0, "done": done, "days": []}

    open_ = [s for s in sessions if s["status"] in db._FOLLOW_STATUSES]
    if marker is not None and marker["due"] == a["due"] and marker["wanted"] == total:
        _renumber(conn, a, done, total, now)
        return {"wanted": total, "planned": marker["planned"], "done": done, "days": [s["planned_date"] for s in open_]}

    _remove_open(conn, assessment_id)
    need = max(total - done, 0)
    data = db.load_data(conn)
    days = spread(candidate_days(a, now, data), need)
    if not days and need and not done:
        days = _make_room(conn, a, now, data)
    block = int(engine.setting(data["settings"], "block_max"))
    for number, day in enumerate(days, start=done + 1):
        db.insert_row(conn, "tasks", {
            "title": session_title(a, number, total), "category": "academic", "course_id": a["course_id"],
            "assessment_id": a["id"], "kind": KIND, "due": f"{day}T23:59", "planned_date": day,
            "consequence": 4 if a["type"] in engine.EXAM_TYPES else 3, "estimate_min": block,
            "status": "todo", "source": "engine"}, now)
    _stamp(conn, assessment_id, a["due"], total, done + len(days), now)
    return {"wanted": total, "planned": done + len(days), "done": done, "days": days}


# --------------------------------------------------------------------------
# Assessments that were there before (the one-time button)
# --------------------------------------------------------------------------

def unplanned(conn: sqlite3.Connection, now: datetime) -> list[dict]:
    """Upcoming runway-type assessments of study courses that Compass has never planned for, soonest first."""
    rows = conn.execute(
        "SELECT * FROM assessments WHERE status = 'upcoming' AND due > ? AND type IN (%s) "
        "AND id NOT IN (SELECT assessment_id FROM runway) "
        "AND course_id NOT IN (SELECT id FROM courses WHERE archived = 1 OR kind NOT IN (%s)) ORDER BY due, id"
        % (", ".join("?" for _ in SESSIONS), ", ".join("?" for _ in engine.STUDY_KINDS)),
        (fmt_dt(now), *SESSIONS, *engine.STUDY_KINDS)).fetchall()
    return [db.decode_row(db.TABLES["assessments"], r) for r in rows]


def offer(conn: sqlite3.Connection, now: datetime) -> dict:
    """What the one-time button would plan: ``{count, items: [{id, title, type, due, sessions}]}``."""
    items = [{"id": a["id"], "title": a["title"], "type": a["type"], "due": a["due"],
              "sessions": session_count(a["type"])} for a in unplanned(conn, now)]
    return {"count": len(items), "items": items}


def plan_existing(conn: sqlite3.Connection, now: datetime) -> dict:
    """Plan sessions for every assessment in ``unplanned``. Returns
    ``{count, sessions, items: [{id, title, due, wanted, planned, days}]}``. Each one is its own plan, in due order, so
    the capacity one exam took is gone for the next."""
    items = []
    for a in unplanned(conn, now):
        result = sync_assessment(conn, a["id"], now, manage=True) or {}
        items.append({"id": a["id"], "title": a["title"], "due": a["due"], "wanted": result.get("wanted", 0),
                      "planned": result.get("planned", 0), "days": result.get("days", [])})
    return {"count": len(items), "sessions": sum(i["planned"] for i in items), "items": items}


def summary(conn: sqlite3.Connection, assessment_id: int) -> dict | None:
    """The marker row of one assessment as a dict (for the API and tests), or None."""
    row = _marker(conn, assessment_id)
    return dict(row) if row else None
