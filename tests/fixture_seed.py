"""A realistic filled-in database for tests (nine courses, tasks, a person, decisions, an event). Not used by the app.

Relative dates ("due tomorrow", "planned today", next Thursday) come from the real
date at seed time; the dates fixed in the spec stay fixed.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from app import db
from app import recurrence as rc

#: The values the app used before it got neutral defaults (a Sunday-to-Thursday week, late sleep, a term end). The
#: older tests were written against them, so test hydraulics and builders start from these.
LEGACY_SETTINGS = {
    "wake_time": "08:00", "sleep_time": "00:30", "class_days": [0, 1, 2, 3, 4], "week_start": 0, "term_end": "2026-12-17",
    "review_day": 6,
    "weekly_targets": {"academic_blocks": [5, 8], "club_blocks": [2, 3], "skill_sessions": [1, 1],
                       "planning_min": 15}, "allowed_roots": ["D:\\Courses"],
    "modules": {"club": True, "career": True, "research": True, "prayer": True}, "setup_done": True,
}

FOLDER_ROOT = "D:\\Courses\\"

# code, title, kind, crn, credits, instructor, folder (relative), color
COURSES = [
    ("BHV 650", "Consumer Behavior and Market Theory", "lecture", "8109", 2, "Dr Example Five",
     "BHV 650", "#a3a35f"),
    ("SW 610", "Marine Ecology and Conservation", "lecture", "8104", 4, "Dr Example Three",
     "SW 610", "#9a82b8"),
    ("SW 612", "Hydraulic Control Systems", "lecture", "8105", 3, "Dr Example Four",
     "SW 612", "#c28f6b"),
    ("SW 612 L", "Hydraulic Control Systems Lab", "lab", "8106", 1, "Lab Tutor Two",
     "SW 612\\SW 612 Labs", "#d6ad8a"),
    ("ENG 602", "Modern Poetry and Visual Culture", "lecture", "8101", 2, "Dr Example One",
     "ENG 602", "#6f8fb8"),
    ("EC 605", "Organic Chemistry", "lecture", "8102", 4, "Dr Example Two",
     "EC 605", "#5f9c8f"),
    ("EC 605 L", "Organic Chemistry Lab", "lab", "8103", 1, "Lab Tutor One",
     "EC 605 Lab", "#7fb3a6"),
    ("SW 614", "Thermal Systems", "lecture", "8107", 3, "Dr Example Four",
     "SW 614", "#b8798b"),
    ("SW 614 L", "Thermal Systems Lab", "lab", "8108", 1, "Lab Tutor Three",
     "SW 614\\Labs", "#cf9aa8"),
]


def is_seeded(conn: sqlite3.Connection) -> bool:
    return db.get_meta(conn, "seeded_at") is not None


def seed(conn: sqlite3.Connection, now: datetime) -> bool:
    """Insert the first-run data. Does nothing and returns False if already seeded."""
    if is_seeded(conn):
        return False
    today = now.date()
    tomorrow = today + timedelta(days=1)
    due_tomorrow = f"{rc.fmt_date(tomorrow)}T23:59"

    for key, value in {**db.SETTING_DEFAULTS, **LEGACY_SETTINGS}.items():
        db.write_setting(conn, key, value)

    for code, title, kind, crn, credits, instructor, folder, color in COURSES:
        db.insert_row(conn, "courses", {
            "code": code, "title": title, "kind": kind, "crn": crn, "credits": credits,
            "instructor": instructor, "folder_path": FOLDER_ROOT + folder, "color": color,
            "standing": "unknown",
        }, now)

    db.insert_row(conn, "people", {
        "name": "Example Person", "role": "Director", "portfolio": "Partnerships",
    }, now)

    def task(**fields):
        fields.setdefault("source", "seed")
        return db.insert_row(conn, "tasks", fields, now)

    today_s = rc.fmt_date(today)
    task(title="Academic triage: check all 9 courses (grade, attendance, missed work, next deadline)",
         category="academic", kind="recovery", consequence=5, estimate_min=90,
         due=due_tomorrow, planned_date=today_s)
    task(title="List every attendance warning (course, date, absences)",
         category="academic", kind="recovery", consequence=5, estimate_min=30, due=due_tomorrow)
    task(title="Ask an instructor about the late work policy",
         category="academic", kind="recovery", consequence=5, estimate_min=25, due=due_tomorrow)
    task(title="Enter lecture & lab times for all courses",
         category="academic", kind="planning", consequence=4, estimate_min=30, due=due_tomorrow)
    task(title="Import Moodle calendar (.ics) or enter upcoming deadlines",
         category="academic", kind="planning", consequence=4, estimate_min=25, due=due_tomorrow)

    next_thursday = rc.next_dow_on_or_after(today, 4)
    task(title="Weekly progress report to the supervisor",
         category="research", kind="deliverable", consequence=3, estimate_min=45,
         due=f"{rc.fmt_date(next_thursday)}T23:59", planned_date=rc.fmt_date(next_thursday),
         recur="weekly", recur_dow=4, notes="Confirm this is still weekly.")
    task(title="Confirm Board Games Evening (22 Oct) and delegate logistics",
         category="club", kind="admin", consequence=3, estimate_min=30, due="2026-10-19T23:59")

    next_friday = rc.next_dow_on_or_after(today, 5)
    task(title="Spanish practice session (20-30 min)",
         category="career", kind="study", consequence=2, estimate_min=25, optional=1,
         planned_date=rc.fmt_date(next_friday), recur="weekly", recur_dow=5)
    task(title="Decide on the first aid course: live course vs self-paced",
         category="career", kind="admin", consequence=2, estimate_min=30, optional=1,
         due="2026-11-08T23:59")

    next_saturday = rc.next_dow_on_or_after(today, 6)
    task(title="Weekly review & plan (15 min)",
         category="personal", kind="planning", consequence=3, estimate_min=15,
         planned_date=rc.fmt_date(next_saturday), recur="weekly", recur_dow=6)

    person_id = conn.execute("SELECT id FROM people WHERE name = ?", ("Example Person",)).fetchone()[0]
    db.insert_row(conn, "decisions", {
        "title": "Games evening 22 Oct: go/no-go and logistics owner",
        "portfolio": "Partnerships", "needs_president": 1, "status": "open",
    }, now)
    db.insert_row(conn, "decisions", {
        "title": "November bake sale: date and sponsor role",
        "portfolio": "Partnerships", "owner_id": person_id, "needs_president": 0,
        "status": "delegated",
    }, now)

    db.insert_row(conn, "events", {
        "title": "Club Board Games Evening", "category": "club", "kind": "event",
        "start": "2026-10-22T00:00", "end": "2026-10-22T23:59", "all_day": 1, "confirmed": 0,
        "notes": "Tentative: may slip.",
    }, now)

    db.set_meta(conn, "seeded_at", rc.fmt_dt(now))
    return True


def startup(app, **kwargs) -> dict:
    """``app.startup()`` followed by the filled-in fixture database, for the API tests that need courses and tasks.
    The app itself now starts empty (see ``tests/test_seed_files.py``)."""
    info = app.startup(**kwargs)
    conn = app.connect()
    try:
        with conn:
            conn.execute("DELETE FROM meta WHERE key = 'seeded_at'")
            seed(conn, app.now())
    finally:
        conn.close()
    return info
