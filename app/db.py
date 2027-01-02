"""SQLite layer: schema, migrations, validation and generic CRUD.

The schema is declared once (``TABLES``). The same declarations drive the CREATE TABLE
statements, the column whitelist for writes and filters, type and enum validation,
and JSON column encoding, so no request key is ever interpolated into SQL.

Migrations use ``PRAGMA user_version``. To change the schema later, append a new
``(version, function)`` pair to ``MIGRATIONS``; never edit an existing one.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from app import engine, prayer as _prayer
from app.recurrence import (DT_FMT, dow, fmt_date, fmt_dt, now_local, parse_date, parse_dt,
                            parse_hm)

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class ValidationError(ValueError):
    """Bad input; the API maps this to HTTP 400."""


class NotFound(LookupError):
    """Missing row; the API maps this to HTTP 404."""


# --------------------------------------------------------------------------
# Column and table declarations
# --------------------------------------------------------------------------

TODAY = "@today"   # default: the current date
NOW = "@now"       # default: the current datetime

_SQL_TYPE = {"text": "TEXT", "enum": "TEXT", "date": "TEXT", "datetime": "TEXT", "json": "TEXT",
             "int": "INTEGER", "bool": "INTEGER", "real": "REAL",
             "num": "INTEGER"}      # INTEGER affinity keeps a fraction as REAL, so the column of older databases fits
_MAX_TEXT = 20000


@dataclass(frozen=True)
class Col:
    name: str
    type: str
    required: bool = False          # must be supplied on create
    null: bool = False              # NULL allowed
    default: Any = None             # used on create when not supplied
    enum: tuple = ()
    ref: str | None = None          # foreign key table
    on_delete: str = "SET NULL"
    min: float | None = None
    max: float | None = None
    pattern: str | None = None
    time_default: str = "00:00"     # time used when a datetime column receives a bare date
    check: Callable[[Any], Any] | None = None   # json normaliser
    readonly: bool = False          # set by the server, ignored in requests
    filterable: bool = True


def _T(name, **kw):
    return Col(name, "text", **kw)


def _text(name, **kw):      # optional free text, stored as '' when empty
    kw.setdefault("default", "")
    return Col(name, "text", **kw)


def _I(name, **kw):
    return Col(name, "int", **kw)


def _R(name, **kw):
    return Col(name, "real", **kw)


def _N(name, **kw):
    """A number that may have a fraction, in a column that was made for whole numbers."""
    return Col(name, "num", **kw)


def _B(name, **kw):
    kw.setdefault("default", 0)
    return Col(name, "bool", **kw)


def _D(name, **kw):
    return Col(name, "date", **kw)


def _DT(name, **kw):
    return Col(name, "datetime", **kw)


def _E(name, values, **kw):
    return Col(name, "enum", enum=tuple(values), **kw)


def _J(name, **kw):
    return Col(name, "json", filterable=False, **kw)


def _days_of_week(value):
    if not isinstance(value, list):
        raise ValidationError("must be a list of day numbers (0=Sunday .. 6=Saturday)")
    out = set()
    for v in value:
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 6:
            raise ValidationError("days must be integers 0 (Sunday) to 6 (Saturday)")
        out.add(v)
    return sorted(out)


def _review_answers(value):
    if not isinstance(value, dict):
        raise ValidationError("must be an object keyed q1..q8")
    out = {}
    for k, v in value.items():
        if not re.fullmatch(r"q[1-8]", str(k)):
            raise ValidationError(f"unknown question key {k!r} (use q1..q8)")
        if v is not None and not isinstance(v, (str, int, float, bool, list, dict)):
            raise ValidationError(f"answer {k} has an unsupported type")
        out[str(k)] = v
    return out


MAX_PROJECTS = 40
MAX_PROJECT_NAME = 60


def _project_names(value):
    """A workplace's own project names: trimmed, single-spaced, no repeats (case ignored)."""
    if not isinstance(value, list):
        raise ValidationError("must be a list of names")
    out = {}
    for v in value:
        if not isinstance(v, str):
            raise ValidationError("must be a list of names")
        name = " ".join(v.split())
        if len(name) > MAX_PROJECT_NAME:
            raise ValidationError(f"a project name can be at most {MAX_PROJECT_NAME} characters")
        if name:
            out.setdefault(name.casefold(), name)
    if len(out) > MAX_PROJECTS:
        raise ValidationError(f"at most {MAX_PROJECTS} projects")
    return list(out.values())


def _limit_text(rec: dict, **limits) -> None:
    for field, limit in limits.items():
        if len(rec[field]) > limit:
            raise ValidationError(f"{field}: is too long (max {limit} characters)")


CATEGORIES = ("academic", "research", "club", "personal", "competition", "career", "opportunity")
TASK_KINDS = ("study", "assignment", "exam_prep", "lab_report", "reading", "admin",
              "deliverable", "recovery", "planning", "exam_setting", "grading", "other")
ASSESSMENT_TYPES = ("quiz", "assignment", "exam", "midterm", "final", "lab_report", "project",
                    "presentation", "other")
HEX_COLOR = r"#[0-9a-fA-F]{6}"


@dataclass(frozen=True)
class Table:
    name: str
    cols: tuple
    collection: bool = True            # exposed through generic CRUD
    stamps: tuple = ("created_at", "updated_at")
    order: str = "id"
    pk: str = "id"
    constraints: tuple = ()            # extra table constraints (SQL)
    indexes: tuple = ()                # full CREATE INDEX statements
    ignore: tuple = ("id", "created_at", "updated_at")   # accepted and dropped silently
    pre_create: Callable[[dict], None] | None = None
    finalize: Callable[[dict, datetime], dict] | None = None

    @property
    def by_name(self) -> dict:
        return {c.name: c for c in self.cols}

    @property
    def json_cols(self) -> tuple:
        return tuple(c.name for c in self.cols if c.type == "json")


# ---- cross-field rules ---------------------------------------------------

def _finalize_event(rec: dict, now: datetime) -> dict:
    start, end = parse_dt(rec["start"]), parse_dt(rec["end"])
    if end < start:
        raise ValidationError("end: must not be before start")
    extra = {}
    if rec.get("recurrence") == "weekly":
        if not rec.get("days_of_week"):
            raise ValidationError("days_of_week: required for weekly events (0=Sunday .. 6=Saturday)")
        if rec.get("repeat_until") and parse_date(rec["repeat_until"]) < start.date():
            raise ValidationError("repeat_until: must not be before the start date")
    else:
        if rec.get("days_of_week") is not None:
            extra["days_of_week"] = None
        if rec.get("repeat_until") is not None:
            extra["repeat_until"] = None
    return extra


def _pre_create_event(clean: dict) -> None:
    """Classes count towards attendance and are academic unless stated otherwise."""
    academic = clean.get("kind") in ("lecture", "lab")
    if "required" not in clean:
        clean["required"] = 1 if academic else 0
    if "category" not in clean and (academic or clean.get("kind") in ("exam", "course")):
        clean["category"] = "academic"


def _finalize_task(rec: dict, now: datetime) -> dict:
    extra = {}
    if rec.get("recur") == "weekly":
        if rec.get("recur_dow") is None:
            anchor = rec.get("due") or rec.get("planned_date")
            if not anchor:
                raise ValidationError("recur_dow: required for weekly tasks (0=Sunday .. 6=Saturday)")
            extra["recur_dow"] = dow(parse_date(anchor))
    elif rec.get("recur_dow") is not None:
        extra["recur_dow"] = None
    if rec.get("status") == "done":
        if not rec.get("completed_at"):
            extra["completed_at"] = fmt_dt(now)
    elif rec.get("completed_at"):
        extra["completed_at"] = None
    return extra


def _finalize_assessment(rec: dict, now: datetime) -> dict:
    if rec.get("score") is not None and rec.get("max_score") is not None and rec["max_score"] <= 0:
        raise ValidationError("max_score: must be greater than 0")
    return {}


def _finalize_flashcard(rec: dict, now: datetime) -> dict:
    return {}


def _finalize_workplace(rec: dict, now: datetime) -> dict:
    _limit_text(rec, name=80)
    return {}


def _finalize_work_session(rec: dict, now: datetime) -> dict:
    _limit_text(rec, project=MAX_PROJECT_NAME, note=500)
    return {}


TABLES: dict[str, Table] = {}


def _table(t: Table) -> Table:
    TABLES[t.name] = t
    return t


_table(Table("courses", (
    _T("code", required=True),
    _T("title", required=True),
    _E("kind", engine.STUDY_KINDS + engine.TEACHING_KINDS + engine.WORK_KINDS, default="lecture"),
    _text("instructor"),
    _text("crn"),
    _N("credits", null=True, min=0, max=120),      # credit systems differ: 3, 7.5 ECTS, a 30-credit module
    _T("color", default="#7c8aa5", pattern=HEX_COLOR),
    _text("folder_path"),
    _I("absences_baseline", null=True, min=0),
    _I("absence_limit", null=True, min=0),
    _I("dn_warnings", default=0, min=0),
    _E("standing", ("unknown", "good", "ok", "at_risk", "critical"), default="unknown"),
    _R("current_grade", null=True, min=0, max=1000),
    _text("standing_note"),
    _B("archived"),
    _text("term"),                 # the term it was archived with; '' = not tied to a term
), order="code, id"))

_table(Table("events", (
    _T("title", required=True),
    _text("category"),
    _I("course_id", null=True, ref="courses", on_delete="CASCADE"),
    _E("kind", ("lecture", "lab", "exam", "meeting", "event", "work", "personal", "course",
                "teaching", "office_hours"), default="event"),
    _DT("start", required=True, time_default="00:00"),
    _DT("end", required=True, time_default="23:59"),
    _B("all_day"),
    _E("recurrence", ("none", "weekly"), default="none"),
    _J("days_of_week", null=True, check=_days_of_week),
    _D("repeat_until", null=True),
    _text("location"),
    _text("notes"),
    _B("confirmed", default=1),
    _B("required"),
    # The UID (or ``UID#date``) of the calendar series an .ics import made this from, so importing the file again
    # does not add it twice. Server-owned.
    _T("source_uid", null=True, default=None, readonly=True),
), order="start, id", indexes=("CREATE INDEX idx_events_start ON events(start)",),
    pre_create=_pre_create_event, finalize=_finalize_event))

_table(Table("attendance", (
    _I("event_id", required=True, ref="events", on_delete="CASCADE"),
    _D("date", required=True),
    _E("status", ("present", "absent", "excused", "late"), required=True),
    _text("note"),
), collection=False, stamps=(), order="date, id", constraints=("UNIQUE(event_id, date)",)))

_table(Table("assessments", (
    _I("course_id", required=True, ref="courses", on_delete="CASCADE"),
    _E("type", ASSESSMENT_TYPES, default="other"),
    _T("title", required=True),
    _DT("due", required=True, time_default="23:59"),
    _R("weight", null=True, min=0, max=100),
    _E("status", ("upcoming", "submitted", "graded", "missed", "excused"), default="upcoming"),
    _R("score", null=True),
    _R("max_score", null=True),
    _E("recoverable", ("unknown", "yes", "no", "pending"), default="unknown"),
    _text("recovery_action"),
    _text("notes"),
    _T("uid", null=True, default=None),
    # Last title/due seen in an .ics import: lets a re-import tell "Moodle changed it"
    # from "the user edited it". Server-owned.
    _T("import_title", null=True, default=None, readonly=True),
    _DT("import_due", null=True, readonly=True),
    # D15: an exam found in an email or announcement is added with confirmed 0 and the sentence it came from.
    _B("confirmed", default=1),
    _text("source_note"),
    # D18: a postponed exam (the date is to come) and the date of the message behind the last change found in
    # an email or announcement (the newest message wins).
    _B("postponed"),
    _DT("news_at", null=True),
    # How long an exam lasts, in minutes (``due`` is its start). Empty: engine.EXAM_DEFAULT_MIN.
    _I("duration_min", null=True, min=1, max=1440),
), order="due, id", indexes=(
    "CREATE UNIQUE INDEX idx_assessments_uid ON assessments(uid) WHERE uid IS NOT NULL",
    "CREATE INDEX idx_assessments_course ON assessments(course_id, due)"),
    finalize=_finalize_assessment))

_table(Table("tasks", (
    _T("title", required=True),
    _E("category", CATEGORIES, required=True),
    _I("course_id", null=True, ref="courses"),
    _I("assessment_id", null=True, ref="assessments"),
    _E("kind", TASK_KINDS, default="other"),
    _DT("due", null=True, time_default="23:59"),
    _I("consequence", default=2, min=1, max=5),
    _I("estimate_min", default=25, min=1, max=1440),
    _E("status", ("todo", "doing", "done", "dropped", "delegated"), default="todo"),
    _D("planned_date", null=True),
    _T("owner", null=True, default=None),
    _B("optional"),
    _E("recur", ("none", "weekly"), default="none"),
    _I("recur_dow", null=True, min=0, max=6),
    _text("notes"),
    _I("reschedule_count", default=0, min=0),
    _E("source", ("manual", "seed", "ics", "engine"), default="manual"),
    _DT("completed_at", null=True, readonly=True),
), stamps=("created_at", "updated_at"), order="(due IS NULL), due, id",
    indexes=("CREATE INDEX idx_tasks_status_due ON tasks(status, due)",
             "CREATE INDEX idx_tasks_planned ON tasks(planned_date)"),
    ignore=("id", "created_at", "updated_at", "score", "reasons", "course_code", "next_task"),
    finalize=_finalize_task))

_table(Table("day_plans", (
    _D("date", required=True),
    _I("academic_task_id", null=True, ref="tasks"),
    _I("commitment_task_id", null=True, ref="tasks"),
    _I("optional_task_id", null=True, ref="tasks"),
    _E("mode", ("normal", "mvd"), default="normal"),
    _text("note"),
    _I("energy", null=True, min=1, max=5),
    _text("reflection"),
), collection=False, pk="date", order="date", ignore=("created_at", "updated_at")))

_table(Table("focus_sessions", (
    _I("task_id", null=True, ref="tasks"),
    _I("course_id", null=True, ref="courses"),
    _E("category", CATEGORIES, default="academic"),
    _DT("started_at", default=NOW, time_default="00:00"),
    _I("minutes", default=0, min=0, max=1440),
    _I("planned_minutes", default=0, min=0, max=1440),
    _B("completed"),
    _text("note"),
), collection=False, stamps=(), order="started_at, id",
    indexes=("CREATE INDEX idx_focus_started ON focus_sessions(started_at)",)))

_table(Table("people", (
    _T("name", required=True),
    _text("role"),
    _text("portfolio"),
    _text("email"),
    _text("notes"),
), stamps=(), order="name, id"))

_table(Table("decisions", (
    _T("title", required=True),
    _text("portfolio"),            # a team name from settings.club.teams (free text, so a renamed team keeps old rows)
    _I("owner_id", null=True, ref="people"),
    _B("needs_president"),
    _E("status", ("open", "delegated", "waiting", "decided", "deferred"), default="open"),
    _D("due", null=True),
    _text("next_step"),
    _text("notes"),
), order="id"))

_table(Table("flashcards", (
    _T("deck", required=True),
    _T("front", required=True),
    _T("back", required=True),
    _R("ease", default=2.5, min=1.3, max=10),
    _I("interval_days", default=0, min=0),
    _I("reps", default=0, min=0),
    _I("lapses", default=0, min=0),
    _D("due", default=TODAY),
), stamps=("created_at",), order="due, id",
    indexes=("CREATE INDEX idx_flashcards_deck_due ON flashcards(deck, due)",),
    finalize=_finalize_flashcard))

_table(Table("reviews", (
    _D("week_start", required=True),
    _J("answers", default={}, check=_review_answers),
    _text("stop_doing"),
), collection=False, order="week_start DESC",
    constraints=("UNIQUE(week_start)",)))

_table(Table("opportunities", (
    _T("title", required=True),
    _text("kind"),
    _D("deadline", null=True),
    _R("est_hours", null=True, min=0, max=10000),
    _text("conflicts"),
    _I("goal_fit", default=3, min=1, max=5),
    _E("decision", ("pending", "accepted", "declined", "later"), default="pending"),
    _text("notes"),
), stamps=("created_at",), order="id DESC"))

_table(Table("resources", (
    _I("course_id", null=True, ref="courses", on_delete="CASCADE"),
    _T("title", required=True),
    _T("path", required=True),
    _E("kind", ("folder", "guide", "file", "link"), default="file"),
), stamps=(), order="id"))

# --- work hours (schema 16). Not collections: app/workhours.py holds the rules that generic CRUD would skip.
_table(Table("workplaces", (
    _T("name", required=True),
    _R("weekly_limit", null=True, min=0.25, max=168),      # hours; NULL = no limit
    _R("rate", null=True, min=0.01, max=1_000_000_000),    # per hour, in whatever money the user counts
    _J("days_off", default=[], check=_days_of_week),       # days not worked: a warning, never a refusal
    _J("projects", default=[], check=_project_names),
    _B("archived"),
), collection=False, order="name, id", finalize=_finalize_workplace))

_table(Table("work_sessions", (
    _I("workplace_id", required=True, ref="workplaces", on_delete="RESTRICT"),
    _D("day", required=True),                              # the calendar day it started: it counts there
    _DT("start", null=True),                               # NULL with end: only the hours were given
    _DT("end", null=True),
    _I("minutes", required=True, min=1, max=10080),        # time worked, breaks left out. This number is the truth
    _I("break_min", default=0, min=0, max=10080),
    _text("project"),                                      # by name, so removing a project keeps its history
    _text("note"),
    _T("import_key", null=True),                           # marks an imported record, so a second import skips it
), collection=False, order="day, start, id", finalize=_finalize_work_session,
    constraints=("UNIQUE(workplace_id, import_key)",),
    indexes=("CREATE INDEX IF NOT EXISTS idx_work_sessions_day ON work_sessions(workplace_id, day)",)))

_table(Table("work_timer", (
    _I("slot", default=1),                                 # UNIQUE: there is one timer
    _I("workplace_id", required=True, ref="workplaces", on_delete="RESTRICT"),
    _text("project"),
    _T("started_at", required=True),                       # local wall time with seconds
    _J("breaks", default=[]),                              # [[from, to or null while it lasts]]
), collection=False, constraints=("UNIQUE(slot)",)))

COLLECTIONS = tuple(n for n, t in TABLES.items() if t.collection)


# --------------------------------------------------------------------------
# DDL and migrations
# --------------------------------------------------------------------------

def _literal(value) -> str | None:
    if value is None or value in (TODAY, NOW):
        return None
    if isinstance(value, (dict, list)):
        return "'" + json.dumps(value).replace("'", "''") + "'"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return str(value)


def create_table_sql(t: Table) -> str:
    parts = []
    if t.pk == "id":
        parts.append("id INTEGER PRIMARY KEY")
    for c in t.cols:
        piece = f"{c.name} {_SQL_TYPE[c.type]}"
        if c.name == t.pk:
            piece += " PRIMARY KEY"
        elif not c.null:
            piece += " NOT NULL"
        lit = _literal(c.default)
        if lit is not None and not c.required:
            piece += f" DEFAULT {lit}"
        if c.ref:
            piece += f" REFERENCES {c.ref}(id) ON DELETE {c.on_delete}"
        parts.append(piece)
    for s in t.stamps:
        parts.append(f"{s} TEXT NOT NULL")
    parts.extend(t.constraints)
    return f"CREATE TABLE {t.name} (\n  " + ",\n  ".join(parts) + "\n)"


def _migration_1(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    for name in ("courses", "events", "attendance", "assessments", "tasks", "day_plans",
                 "focus_sessions", "people", "decisions", "flashcards", "reviews",
                 "opportunities", "resources"):
        t = TABLES[name]
        conn.execute(create_table_sql(t))
        for stmt in t.indexes:
            conn.execute(stmt)


# Statuses of a linked task that is still "open" for following its assessment.
_FOLLOW_STATUSES = ("todo", "doing", "delegated")
# The study sessions of the exam runway (app/runway.py) are engine tasks too, but they follow their own rules: they
# are not "the" task of the assessment (no due date or title following, not marked done when it is submitted).
RUNWAY_TASK = "(source = 'engine' AND kind = 'study')"
NOT_RUNWAY_TASK = "NOT " + RUNWAY_TASK


def _insert_engine_task(conn: sqlite3.Connection, assessment: dict, now: datetime) -> int:
    """Insert the task linked to ``assessment`` (plain SQL, so it also works inside a
    migration that must not depend on the live table declarations)."""
    f = engine.assessment_task_fields(assessment)
    stamp = fmt_dt(now)
    cur = conn.execute(
        "INSERT INTO tasks (title, category, course_id, assessment_id, kind, due, consequence, "
        "estimate_min, status, source, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'todo', 'engine', ?, ?)",
        (f["title"], f["category"], f["course_id"], f["assessment_id"], f["kind"], f["due"],
         f["consequence"], f["estimate_min"], stamp, stamp))
    return cur.lastrowid


def _migration_2(conn: sqlite3.Connection) -> None:
    """Remember the last imported title/due of each assessment, and give every existing
    upcoming assessment its linked priority task.

    A database created fresh by migration 1 already has the new columns (migration 1 is
    built from the live table declarations), so adding them is conditional.
    """
    have = {r[1] for r in conn.execute("PRAGMA table_info(assessments)")}
    for name in ("import_title", "import_due"):
        if name not in have:
            conn.execute(f"ALTER TABLE assessments ADD COLUMN {name} TEXT")
    # Best guess for rows imported before this version: what they hold now is what was imported.
    conn.execute("UPDATE assessments SET import_title = title, import_due = due "
                 "WHERE uid IS NOT NULL AND import_title IS NULL")
    now = now_local()
    rows = conn.execute(
        "SELECT * FROM assessments WHERE status = 'upcoming' AND id NOT IN "
        "(SELECT assessment_id FROM tasks WHERE assessment_id IS NOT NULL) ORDER BY due, id")
    for row in [dict(r) for r in rows.fetchall()]:
        if engine.assessment_wants_task(row):
            _insert_engine_task(conn, row, now)


def _migration_3(conn: sqlite3.Connection) -> None:
    """The log of "Tell Compass" / sync proposals and what applying them changed (V3-DESIGN 3.9).

    Plain SQL on purpose: a migration must not depend on the live table declarations.
    ``proposal`` holds the items as proposed, ``applied`` what was done, ``undo`` how to
    take each change back; all three are JSON. ``source_ref`` is unique so the same
    announcement or email is only proposed once.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS assistant_log ("
        "id INTEGER PRIMARY KEY, "
        "created_at TEXT NOT NULL, "
        "kind TEXT NOT NULL DEFAULT 'tell', "
        "text TEXT NOT NULL DEFAULT '', "
        "engine TEXT, model TEXT, ms INTEGER, "
        "status TEXT NOT NULL DEFAULT 'pending', "
        "source_ref TEXT UNIQUE, "
        "source TEXT, proposal TEXT, applied TEXT, undo TEXT, "
        "applied_at TEXT, undone_at TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_assistant_log_created ON assistant_log(created_at)")


def _migration_4(conn: sqlite3.Connection) -> None:
    """The Moodle tables of V3-DESIGN 3.9 that sync needs (step 5). Plain SQL on purpose.

    ``moodle_courses`` is the mapping of a Moodle course id to Compass courses (``course_ids`` is a JSON list; the
    combined "EC 605 + L" course maps to two). ``ignored`` hides a course from sync, ``confirmed`` says the user chose
    the mapping, ``last_seen`` (JSON) is the last course value Moodle gave that was dealt with.
    ``moodle_items`` links a Moodle item (``assign:<id>`` / ``quiz:<id>`` / ``event:<id>``) to an assessment; its
    ``last_seen`` (JSON) holds the Moodle values that were already looked at, so a later sync only proposes what
    *Moodle* changed. ``moodle_runs`` is one row per check: progress while it runs, then the diff.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS moodle_courses ("
        "moodle_id INTEGER PRIMARY KEY, "
        "shortname TEXT NOT NULL DEFAULT '', "
        "fullname TEXT NOT NULL DEFAULT '', "
        "course_ids TEXT NOT NULL DEFAULT '[]', "
        "ignored INTEGER NOT NULL DEFAULT 0, "
        "confirmed INTEGER NOT NULL DEFAULT 0, "
        "last_seen TEXT, "
        "updated_at TEXT NOT NULL)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS moodle_items ("
        "key TEXT PRIMARY KEY, "
        "moodle_course_id INTEGER, "
        "assessment_id INTEGER REFERENCES assessments(id) ON DELETE SET NULL, "
        "last_seen TEXT NOT NULL DEFAULT '{}', "
        "updated_at TEXT NOT NULL)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_moodle_items_assessment "
                 "ON moodle_items(assessment_id) WHERE assessment_id IS NOT NULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS moodle_runs ("
        "id INTEGER PRIMARY KEY, "
        "started_at TEXT NOT NULL, "
        "finished_at TEXT, "
        "status TEXT NOT NULL DEFAULT 'running', "
        "progress TEXT NOT NULL DEFAULT '', "
        "diff TEXT, "
        "errors TEXT NOT NULL DEFAULT '[]')")


def _migration_5(conn: sqlite3.Connection) -> None:
    """One day of a weekly block (V3-IDEAS 9): ``event_exceptions``. Plain SQL on purpose.

    A row changes ONE occurrence of a weekly event without touching the series. ``date`` is the occurrence's
    *original* date (``YYYY-MM-DD``); ``action`` is ``skip`` (that day does not happen) or ``move`` (it happens at
    ``new_start`` .. ``new_end``, which may be another day). Deleting the event deletes its exceptions.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS event_exceptions ("
        "id INTEGER PRIMARY KEY, "
        "event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, "
        "date TEXT NOT NULL, "
        "action TEXT NOT NULL CHECK (action IN ('skip', 'move')), "
        "new_start TEXT, new_end TEXT, "
        "note TEXT NOT NULL DEFAULT '', "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "UNIQUE(event_id, date))")


def _migration_6(conn: sqlite3.Connection) -> None:
    """``notifications`` (V3-DESIGN D14/D16): what Compass wants to tell the user, written by ``app/notify.py``.

    A later step shows these as Windows notifications and sets ``shown_at``. ``kind`` says what happened
    (``moodle_added``, ``exam_added``, ...), ``ref`` points at the thing (``log:12``, ``assessment:40``).
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS notifications ("
        "id INTEGER PRIMARY KEY, "
        "created_at TEXT NOT NULL, "
        "kind TEXT NOT NULL, "
        "title TEXT NOT NULL, "
        "body TEXT NOT NULL DEFAULT '', "
        "ref TEXT, "
        "shown_at TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(created_at)")


def _migration_7(conn: sqlite3.Connection) -> None:
    """The exam safety net (V3-DESIGN D16, D17). Plain SQL on purpose.

    ``notifications.result`` says what became of a row: ``shown``, ``skipped`` (too old, or a lead that had already
    passed when the exam was added) or ``failed: <why>`` (Windows would not show it). ``runway`` has one row for each
    assessment whose study sessions Compass plans: ``due`` is the due date those sessions were planned for (a moved
    exam shows up as a different ``due``), ``wanted`` how many sessions its type asks for, ``planned`` how many fitted.
    The sessions themselves are ordinary tasks (``source engine``, ``kind study``, ``assessment_id``).
    """
    conn.execute("ALTER TABLE notifications ADD COLUMN result TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_ref ON notifications(ref)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS runway ("
        "assessment_id INTEGER PRIMARY KEY REFERENCES assessments(id) ON DELETE CASCADE, "
        "due TEXT NOT NULL, "
        "wanted INTEGER NOT NULL DEFAULT 0, "
        "planned INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")


def _migration_8(conn: sqlite3.Connection) -> None:
    """Unconfirmed assessments (V3-DESIGN D15): ``confirmed`` is 0 for an exam Compass found in an email or an
    announcement until one tap confirms it, and ``source_note`` keeps the sentence it was found in. A database
    created fresh by migration 1 already has the columns, so adding them is conditional."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(assessments)")}
    if "confirmed" not in have:
        conn.execute("ALTER TABLE assessments ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 1")
    if "source_note" not in have:
        conn.execute("ALTER TABLE assessments ADD COLUMN source_note TEXT NOT NULL DEFAULT ''")


def _migration_9(conn: sqlite3.Connection) -> None:
    """Postponed exams and "newest message wins" (V3-DESIGN D18). ``assessments.postponed`` is 1 for an exam an
    announcement or email said was postponed with no new date yet; ``assessments.news_at`` is the date of the message
    behind the last change found that way (an older message never overrides it). Conditional like migration 8, because
    a database created fresh by migration 1 already has the columns."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(assessments)")}
    if "postponed" not in have:
        conn.execute("ALTER TABLE assessments ADD COLUMN postponed INTEGER NOT NULL DEFAULT 0")
    if "news_at" not in have:
        conn.execute("ALTER TABLE assessments ADD COLUMN news_at TEXT")


def _migration_12(conn: sqlite3.Connection) -> None:
    """``assessments.duration_min``: how long an exam lasts, so Today can tell "in progress" from "Not marked yet".
    Nullable, and no row is changed. Conditional like migrations 8 and 9."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(assessments)")}
    if "duration_min" not in have:
        conn.execute("ALTER TABLE assessments ADD COLUMN duration_min INTEGER")


#: The name the club category had before version 13, needed to upgrade a database that old.
OLD_CLUB_NAME = "".join(map(chr, (105, 115, 97, 99, 97)))


def _migration_13(conn: sqlite3.Connection) -> None:
    """The club category is renamed to ``club``: in ``tasks`` and ``events``, in the weekly target key, the
    stored checklist link, and in the JSON kept for Tell Compass proposals and their undo records (so an apply made before the upgrade can still be undone).
    Only those values change, never text the user typed."""
    for table in ("tasks", "events"):
        conn.execute(f"UPDATE {table} SET category = 'club' WHERE category = ?", (OLD_CLUB_NAME,))

    def rename(node):
        if isinstance(node, list):
            return [rename(v) for v in node]
        if not isinstance(node, dict):
            return node
        renamed = {("category", OLD_CLUB_NAME): "club", ("link", f"#/{OLD_CLUB_NAME}"): "#/club"}
        return {("club_blocks" if k == f"{OLD_CLUB_NAME}_blocks" else k):
                renamed[k, v] if isinstance(v, str) and (k, v) in renamed else rename(v) for k, v in node.items()}

    for table, key, columns in (("settings", "key", ("value",)), ("assistant_log", "id", ("proposal", "applied", "undo"))):
        for row in conn.execute(f"SELECT {key}, {', '.join(columns)} FROM {table}").fetchall():
            for index, column in enumerate(columns, 1):
                try:
                    old = json.loads(row[index])
                except (TypeError, ValueError):
                    continue
                new = rename(old)
                if new != old:
                    conn.execute(f"UPDATE {table} SET {column} = ? WHERE {key} = ?",
                                 (json.dumps(new, ensure_ascii=False), row[0]))


def _migration_14(conn: sqlite3.Connection) -> None:
    """``courses.term``: the term a container belonged to, set when the user starts a new one. No row is changed.
    Conditional like migrations 8, 9 and 12."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(courses)")}
    if "term" not in have:
        conn.execute("ALTER TABLE courses ADD COLUMN term TEXT NOT NULL DEFAULT ''")


#: What a calendar export names each record by, and the table it lives in.
EXPORT_KINDS = (("event", "events"), ("assessment", "assessments"), ("task", "tasks"))


def _migration_15(conn: sqlite3.Connection) -> None:
    """``export_keys``: the random name a record goes by in a calendar export. Row numbers are given out again after a
    delete and are the same on every computer, so they cannot be it. No row is changed. Not in ``TABLES``, so older
    backups still pass the check before they are upgraded; no trigger, because a Compass file holds no code.

    Also ``events.source_uid`` (see its column), conditional like migrations 8, 9 and 12."""
    conn.execute("CREATE TABLE IF NOT EXISTS export_keys (kind TEXT NOT NULL, row_id INTEGER NOT NULL, "
                 "key TEXT NOT NULL, PRIMARY KEY (kind, row_id))")
    have = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    if "source_uid" not in have:
        conn.execute("ALTER TABLE events ADD COLUMN source_uid TEXT")


def _migration_16(conn: sqlite3.Connection) -> None:
    """Work hours: workplaces, their sessions and the one running timer. New, empty tables; nothing else changes.
    Safe to run again, like the conditional column migrations."""
    for name in ("workplaces", "work_sessions", "work_timer"):
        conn.execute(create_table_sql(TABLES[name]).replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1))
        for stmt in TABLES[name].indexes:
            conn.execute(stmt)


def _new_record(conn: sqlite3.Connection, table_name: str, row_id) -> None:
    """A row number may have belonged to a deleted record: whoever has it now must not inherit its export name."""
    for kind, name in EXPORT_KINDS:
        if name != table_name:
            continue
        try:
            conn.execute("DELETE FROM export_keys WHERE kind = ? AND row_id = ?", (kind, row_id))
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):       # a database still being upgraded has no names to forget
                raise


MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migration_1),
    (2, _migration_2),
    (3, _migration_3),
    (4, _migration_4),
    (5, _migration_5),
    (6, _migration_6),
    (7, _migration_7),
    (8, _migration_8),
    (9, _migration_9),
    (10, lambda conn: _migration_10(conn)),     # defined with the settings validators below
    (11, lambda conn: _migration_11(conn)),
    (12, _migration_12),
    (13, _migration_13),
    (14, _migration_14),
    (15, _migration_15),
    (16, _migration_16),
]
SCHEMA_VERSION = MIGRATIONS[-1][0]


def get_user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations, each in its own transaction. Returns the new version."""
    current = get_user_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version {current} is newer than this app supports ({SCHEMA_VERSION}).")
    for version, fn in MIGRATIONS:
        if version <= current:
            continue
        conn.execute("BEGIN")
        try:
            fn(conn)
            conn.execute(f"PRAGMA user_version = {int(version)}")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        current = version
    return current


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a connection configured for Compass (one per request / thread)."""
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        if str(path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.Error:
        conn.close()            # a damaged file: do not keep it open, the user is told to move it
        raise
    return conn


#: A copy of a database that fails ``PRAGMA quick_check`` is named like this, so it never counts as a backup.
DAMAGED_PREFIX = "damaged-"
DAMAGED_KEEP = 3
#: A daily copy of a database with no records in it is named like this and prunes only its own kind. Without it, a
#: data file that went missing (a new, empty one is made in its place) would push out a good copy at every start.
EMPTY_PREFIX = "empty-"
EMPTY_KEEP = 3
#: The tables that hold what the user entered. Settings and meta are written by Compass itself on a first start.
_RECORD_TABLES = ("courses", "events", "attendance", "assessments", "tasks", "day_plans", "focus_sessions",
                  "people", "decisions", "flashcards", "reviews", "opportunities", "resources",
                  "workplaces", "work_sessions")


def _sound(conn: sqlite3.Connection) -> bool:
    try:
        return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:
        return False


def _has_records(conn: sqlite3.Connection) -> bool:
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return any(conn.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone() for name in _RECORD_TABLES if name in have)


def has_good_backup(backups_dir: str | Path) -> bool:
    """Whether the folder holds a copy that was not marked as damaged or empty. (Copies made by older versions are
    unmarked.)"""
    return any(not p.name.startswith((DAMAGED_PREFIX, EMPTY_PREFIX)) for p in Path(backups_dir).glob("*.db"))


def backup_database(src_path: str | Path, backups_dir: str | Path, now: datetime,
                    keep: int = 14, prefix: str = "compass") -> Path:
    """Copy the database (consistently, even in WAL mode) to ``prefix-<time>.db`` and prune old copies of that
    prefix only, so the copies made before an upgrade or a new term are not pushed out by the daily ones.

    A copy that fails the check is kept as ``damaged-prefix-<time>.db`` (the newest 3, for rescue) and prunes no good
    backup: otherwise every start of a damaged database would push one more of them out. A daily copy with no records
    in it is kept as ``empty-compass-<time>.db`` (the newest 3) for the same reason."""
    backups_dir = Path(backups_dir)
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    dest = backups_dir / f"{prefix}-{stamp}.db"
    n = 1
    while any(dest.with_name(mark + dest.name).exists() for mark in ("", DAMAGED_PREFIX, EMPTY_PREFIX)):
        dest = backups_dir / f"{prefix}-{stamp}-{n}.db"
        n += 1
    src = sqlite3.connect(str(src_path))
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
            sound = _sound(dst)
            empty = sound and prefix == "compass" and not _has_records(dst)
        finally:
            dst.close()
    except sqlite3.Error:
        dest.unlink(missing_ok=True)          # half a copy must not pass for the newest backup
        raise
    finally:
        src.close()
    if not sound:
        dest = dest.replace(dest.with_name(DAMAGED_PREFIX + dest.name))
        prefix, keep = DAMAGED_PREFIX + prefix, DAMAGED_KEEP
    elif empty:
        dest = dest.replace(dest.with_name(EMPTY_PREFIX + dest.name))
        prefix, keep = EMPTY_PREFIX + prefix, EMPTY_KEEP
    files = sorted(backups_dir.glob(f"{prefix}-*.db"), key=lambda p: (p.stat().st_mtime, p.name))
    for old in files[:-keep] if keep > 0 else files:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


ASSISTANT_LOG_DAYS = 90         # D9: how long Tell Compass requests are kept


def purge_assistant_log(conn: sqlite3.Connection, now: datetime, days: int = ASSISTANT_LOG_DAYS) -> int:
    """Delete log rows older than ``days`` days, except proposals still waiting for a
    decision. Returns how many were deleted. Runs on startup."""
    cutoff = fmt_dt(now - timedelta(days=days))
    cur = conn.execute("DELETE FROM assistant_log WHERE created_at < ? AND status != 'pending'", (cutoff,))
    return cur.rowcount


# --------------------------------------------------------------------------
# Value validation
# --------------------------------------------------------------------------

def _fail(field: str, message: str):
    raise ValidationError(f"{field}: {message}")


def clean_value(col: Col, value):
    """Validate and normalise one value for storage. Returns the python value to store
    (JSON columns come back as the normalised python object, not text)."""
    name = col.name
    if value is None or (isinstance(value, str) and value.strip() == "" and col.type != "text"):
        if col.null:
            return None
        _fail(name, "is required and cannot be empty")

    if col.type == "text":
        if not isinstance(value, str):
            _fail(name, "must be text")
        value = value.strip()
        if len(value) > _MAX_TEXT:
            _fail(name, f"is too long (max {_MAX_TEXT} characters)")
        if value == "":
            if col.null:
                return None
            if col.required:
                _fail(name, "is required and cannot be empty")
        if col.pattern and value and not re.fullmatch(col.pattern, value):
            _fail(name, "has an invalid format")
        return value

    if col.type == "enum":
        if not isinstance(value, str) or value not in col.enum:
            _fail(name, "must be one of " + ", ".join(col.enum))
        return value

    if col.type in ("int", "real", "num"):
        if isinstance(value, bool):
            _fail(name, "must be a number")
        if isinstance(value, str):
            try:
                value = float(value.strip())
            except ValueError:
                _fail(name, "must be a number")
        if not isinstance(value, (int, float)) or (isinstance(value, float) and not math.isfinite(value)):
            _fail(name, "must be a number")
        if col.type == "int":
            if int(value) != value:
                _fail(name, "must be a whole number")
            value = int(value)
        elif col.type == "num":
            value = int(value) if int(value) == value else float(value)
        else:
            value = float(value)
        if col.min is not None and value < col.min:
            _fail(name, f"must be at least {col.min:g}")
        if col.max is not None and value > col.max:
            _fail(name, f"must be at most {col.max:g}")
        return value

    if col.type == "bool":
        if isinstance(value, bool):
            return int(value)
        if value in (0, 1) and not isinstance(value, float):
            return int(value)
        if isinstance(value, str) and value.strip().lower() in ("0", "1", "true", "false"):
            return 1 if value.strip().lower() in ("1", "true") else 0
        _fail(name, "must be true/false (or 0/1)")

    if col.type == "date":
        if not isinstance(value, str):
            _fail(name, "must be a date like 2026-10-20")
        try:
            return fmt_date(parse_date(value))
        except ValueError:
            _fail(name, "must be a valid date like 2026-10-20")

    if col.type == "datetime":
        if not isinstance(value, str):
            _fail(name, "must be a datetime like 2026-10-20T14:30")
        text = value.strip()
        try:
            if len(text) == 10:
                parsed = datetime.combine(parse_date(text), parse_hm(col.time_default))
            else:
                parsed = parse_dt(text)
        except ValueError:
            _fail(name, "must be a valid datetime like 2026-10-20T14:30")
        return parsed.strftime(DT_FMT)

    if col.type == "json":
        if col.check:
            try:
                return col.check(value)
            except ValidationError as exc:
                raise ValidationError(f"{name}: {exc}") from None
        return value

    raise AssertionError(f"unhandled column type {col.type}")


def _encode(col: Col, value):
    if col.type == "json" and value is not None:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def decode_row(t: Table, row) -> dict:
    out = dict(row)
    for name in t.json_cols:
        if out.get(name) is not None:
            try:
                out[name] = json.loads(out[name])
            except (TypeError, ValueError):
                out[name] = None
    return out


def clean_record(t: Table, data: Any) -> dict:
    """Validate a request body against a table. Unknown keys are rejected; server-owned
    keys are dropped. Returns only the supplied (cleaned) values."""
    if not isinstance(data, dict):
        raise ValidationError("Body must be a JSON object")
    cols = t.by_name
    clean = {}
    for key, value in data.items():
        if key in t.ignore or (key in cols and cols[key].readonly):
            continue
        if key not in cols:
            raise ValidationError(f"Unknown field: {key}")
        clean[key] = clean_value(cols[key], value)
    return clean


def _default_for(col: Col, now: datetime):
    if col.default == TODAY:
        return fmt_date(now.date())
    if col.default == NOW:
        return fmt_dt(now)
    if isinstance(col.default, (dict, list)):
        return json.loads(json.dumps(col.default))
    return col.default


# --------------------------------------------------------------------------
# Generic CRUD
# --------------------------------------------------------------------------

def table(name: str) -> Table:
    try:
        return TABLES[name]
    except KeyError:
        raise NotFound(f"Unknown table {name}") from None


def get_row(conn: sqlite3.Connection, name: str, pk_value) -> dict | None:
    t = table(name)
    row = conn.execute(f"SELECT * FROM {t.name} WHERE {t.pk} = ?", (pk_value,)).fetchone()
    return decode_row(t, row) if row else None


def require_row(conn: sqlite3.Connection, name: str, pk_value) -> dict:
    row = get_row(conn, name, pk_value)
    if row is None:
        singular = name[:-1] if name.endswith("s") else name
        raise NotFound(f"No {singular} with id {pk_value}")
    return row


def build_record(name: str, data: dict, now: datetime) -> dict:
    """Everything ``insert_row`` checks and fills in, without inserting: validation, class
    defaults, required fields, column defaults and the cross-field rules. Returns the full
    record, or raises ``ValidationError`` with the same message the API would give."""
    t = table(name)
    clean = clean_record(t, data)
    if t.pre_create:
        t.pre_create(clean)
    record = {}
    for c in t.cols:
        if c.name in clean:
            record[c.name] = clean[c.name]
        elif c.required:
            raise ValidationError(f"{c.name}: is required")
        else:
            record[c.name] = _default_for(c, now)
    if t.finalize:
        record.update(t.finalize(record, now))
    return record


def insert_row(conn: sqlite3.Connection, name: str, data: dict, now: datetime, *, linked_task: bool = True) -> dict:
    """Insert one record. ``linked_task=False`` gives a new assessment no preparation task (a past exam from a
    calendar)."""
    t = table(name)
    record = build_record(name, data, now)
    values = {c.name: _encode(c, record[c.name]) for c in t.cols}
    stamp = fmt_dt(now)
    for s in t.stamps:
        values[s] = stamp
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cur = conn.execute(f"INSERT INTO {t.name} ({cols}) VALUES ({marks})", tuple(values.values()))
    pk_value = cur.lastrowid if t.pk == "id" else record[t.pk]
    _new_record(conn, t.name, pk_value)
    row = require_row(conn, name, pk_value)
    if name == "assessments":
        if linked_task:
            ensure_assessment_task(conn, row, now)
        from app import runway          # imported here: runway itself needs this module
        runway.sync_assessment(conn, row["id"], now, manage=True)
    return row


def update_row(conn: sqlite3.Connection, name: str, pk_value, data: dict, now: datetime) -> dict:
    t = table(name)
    existing = require_row(conn, name, pk_value)
    clean = clean_record(t, data)
    if t.pk in clean and clean[t.pk] != existing[t.pk]:
        raise ValidationError(f"{t.pk}: cannot be changed")
    clean.pop(t.pk, None)
    if name == "assessments" and "due" in clean and clean["due"] != existing["due"] and existing.get("postponed")             and "postponed" not in clean:
        clean["postponed"] = 0                  # a new date ends "postponed, date to come"
    merged = {**existing, **clean}
    if t.finalize:
        extra = t.finalize(merged, now)
        for k, v in extra.items():
            if merged.get(k) != v:
                clean[k] = v
    if not clean:
        return existing
    cols = t.by_name
    sets = [f"{k} = ?" for k in clean]
    params = [_encode(cols[k], v) for k, v in clean.items()]
    for s in t.stamps:
        if s == "updated_at":
            sets.append("updated_at = ?")
            params.append(fmt_dt(now))
    params.append(pk_value)
    conn.execute(f"UPDATE {t.name} SET {', '.join(sets)} WHERE {t.pk} = ?", params)
    row = require_row(conn, name, pk_value)
    if name == "assessments":
        _follow_assessment(conn, existing, row, now)
        from app import runway
        runway.sync_assessment(conn, row["id"], now)
    elif name == "courses" and engine.is_study(existing) and not engine.is_study(row):
        mine = "assessment_id IN (SELECT id FROM assessments WHERE course_id = ?)"
        _drop_engine_tasks(conn, mine, (pk_value,))
        conn.execute(f"DELETE FROM runway WHERE {mine}", (pk_value,))
    return row


def delete_row(conn: sqlite3.Connection, name: str, pk_value) -> dict:
    t = table(name)
    existing = require_row(conn, name, pk_value)
    if name == "assessments":
        _drop_engine_tasks(conn, "assessment_id = ?", (pk_value,))
    elif name == "courses":      # its assessments go with it (ON DELETE CASCADE)
        _drop_engine_tasks(
            conn, "assessment_id IN (SELECT id FROM assessments WHERE course_id = ?)", (pk_value,))
    conn.execute(f"DELETE FROM {t.name} WHERE {t.pk} = ?", (pk_value,))
    return existing


# --------------------------------------------------------------------------
# Assessments and their linked priority tasks
# --------------------------------------------------------------------------

def _drop_engine_tasks(conn: sqlite3.Connection, where: str, params: tuple) -> None:
    """Delete the open engine-made tasks matching ``where`` (done ones stay as history)."""
    marks = ", ".join("?" for _ in _FOLLOW_STATUSES)
    conn.execute(f"DELETE FROM tasks WHERE source = 'engine' AND status IN ({marks}) AND {where}",
                 (*_FOLLOW_STATUSES, *params))


def is_study_course(conn: sqlite3.Connection, course_id) -> bool:
    """``engine.is_study`` for a stored container."""
    row = conn.execute("SELECT kind FROM courses WHERE id = ?", (course_id,)).fetchone()
    return row is None or engine.is_study(dict(row))


def require_study_event(conn: sqlite3.Connection, event_id) -> None:
    """Refuse attendance for a class of a container the user does not attend."""
    row = conn.execute("SELECT c.code, c.kind FROM events e JOIN courses c ON c.id = e.course_id "
                       "WHERE e.id = ?", (event_id,)).fetchone()
    if row is not None and not engine.is_study(dict(row)):
        raise ValidationError(f"{row['code']} is not a course you attend, so there is no attendance to mark")


def ensure_assessment_task(conn: sqlite3.Connection, assessment: dict, now: datetime,
                           revive: bool = False) -> int | None:
    """Make sure an upcoming, graded-type assessment has its linked task; never a second one.

    With ``revive`` an existing engine task that was closed (done or dropped because the
    assessment was marked otherwise) is reopened instead. Returns the task id it created
    or reopened, else None.
    """
    if not engine.assessment_wants_task(assessment) or not is_study_course(conn, assessment["course_id"]):
        return None
    linked = conn.execute(f"SELECT id, status, source FROM tasks WHERE assessment_id = ? AND {NOT_RUNWAY_TASK} "
                          "ORDER BY id", (assessment["id"],)).fetchall()
    if not linked:
        task_id = _insert_engine_task(conn, assessment, now)
        _new_record(conn, "tasks", task_id)         # not inside: a migration inserts before export_keys exists
        return task_id
    if revive and not any(r["status"] in _FOLLOW_STATUSES for r in linked):
        for r in linked:
            if r["source"] == "engine":
                conn.execute("UPDATE tasks SET status = 'todo', completed_at = NULL, due = ?, "
                             "updated_at = ? WHERE id = ?",
                             (assessment["due"], fmt_dt(now), r["id"]))
                return r["id"]
    return None


def _follow_assessment(conn: sqlite3.Connection, old: dict, new: dict, now: datetime) -> None:
    """Keep the linked task in step with its assessment after an update."""
    if not is_study_course(conn, new["course_id"]):          # moved to a container that is not taken
        _drop_engine_tasks(conn, "assessment_id = ?", (new["id"],))
        return
    stamp = fmt_dt(now)
    marks = ", ".join("?" for _ in _FOLLOW_STATUSES)
    open_where = f"assessment_id = ? AND status IN ({marks}) AND {NOT_RUNWAY_TASK}"
    open_args = (new["id"], *_FOLLOW_STATUSES)
    status_changed = old["status"] != new["status"]

    if status_changed and new["status"] in ("submitted", "graded", "excused"):
        conn.execute(f"UPDATE tasks SET status = 'done', completed_at = ?, updated_at = ? "
                     f"WHERE {open_where}", (stamp, stamp, *open_args))
        return
    if status_changed and new["status"] == "missed":
        conn.execute(f"UPDATE tasks SET status = 'dropped', updated_at = ? WHERE {open_where}",
                     (stamp, *open_args))
        return
    if new["status"] != "upcoming":
        return

    # Back to upcoming, or a type change into a graded type: reopen/create the task.
    if not engine.assessment_wants_task(old) or not is_study_course(conn, old["course_id"]):
        ensure_assessment_task(conn, new, now, revive=True)
    elif old["due"] != new["due"] and engine.exam_end(old) < now <= engine.exam_end(new):
        ensure_assessment_task(conn, new, now)          # moved ahead: a past exam from a calendar was given none

    for task in conn.execute(f"SELECT id, title, due, course_id FROM tasks WHERE {open_where}",
                             open_args).fetchall():
        changes = {}
        if task["due"] != new["due"]:
            changes["due"] = new["due"]
        if task["course_id"] != new["course_id"]:
            changes["course_id"] = new["course_id"]
        if (old["title"] != new["title"]
                and task["title"] == engine.assessment_task_title(old)):
            changes["title"] = engine.assessment_task_title(new)
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)
            conn.execute(f"UPDATE tasks SET {sets}, updated_at = ? WHERE id = ?",
                         (*changes.values(), stamp, task["id"]))


def upsert_row(conn: sqlite3.Connection, name: str, keys: dict, data: dict, now: datetime) -> dict:
    """Insert or update the single row identified by ``keys`` (a unique column set)."""
    if name == "attendance":
        require_study_event(conn, keys["event_id"])
    t = table(name)
    where = " AND ".join(f"{k} = ?" for k in keys)
    row = conn.execute(f"SELECT {t.pk} FROM {t.name} WHERE {where}", tuple(keys.values())).fetchone()
    if row is None:
        return insert_row(conn, name, {**data, **keys}, now)
    return update_row(conn, name, row[0], {k: v for k, v in data.items() if k not in keys}, now)


_OPS = {"gte": ">=", "lte": "<=", "gt": ">", "lt": "<"}


def select_rows(conn: sqlite3.Connection, name: str, filters: dict | None = None,
                order: str | None = None, limit: int | None = None) -> list[dict]:
    """List rows. ``filters`` maps ``column`` or ``column__gte|lte|gt|lt`` to a string
    (comma separated = any of, ``null`` = IS NULL). Only declared columns are accepted."""
    t = table(name)
    cols = t.by_name
    where, params = [], []
    for key, raw in (filters or {}).items():
        base, _, op = key.partition("__")
        if op and op not in _OPS:
            raise ValidationError(f"Unknown filter operator in {key}")
        if base == "id":
            col = Col("id", "int")
        elif base in cols and cols[base].filterable:
            col = cols[base]
        else:
            raise ValidationError(f"Cannot filter on {base}")
        if op:
            where.append(f"{base} {_OPS[op]} ?")
            params.append(clean_value(replace_nullable(col), raw))
            continue
        parts = [p.strip() for p in str(raw).split(",")]
        if parts == ["null"]:
            where.append(f"{base} IS NULL")
            continue
        values = [clean_value(replace_nullable(col), p) for p in parts]
        if len(values) == 1:
            where.append(f"{base} = ?")
        else:
            where.append(f"{base} IN ({', '.join('?' for _ in values)})")
        params.extend(values)

    sql = f"SELECT * FROM {t.name}"
    if where:
        sql += " WHERE " + " AND ".join(where)
    order_sql = t.order
    if order:
        direction = "DESC" if order.startswith("-") else "ASC"
        col_name = order.lstrip("-")
        if col_name != "id" and col_name not in cols:
            raise ValidationError(f"Cannot order by {col_name}")
        order_sql = f"{col_name} {direction}, id" if t.pk == "id" else f"{col_name} {direction}"
    sql += f" ORDER BY {order_sql}"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [decode_row(t, r) for r in conn.execute(sql, params).fetchall()]


def replace_nullable(col: Col) -> Col:
    """Same column but never required/NOT NULL, so filter values go through type checks only."""
    return Col(col.name, col.type, null=False, enum=col.enum, min=None, max=None,
               time_default=col.time_default)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

#: Career module (optional): goals the user is weighing (certifications, courses, programmes) and one weekly skill
#: habit. Nothing is preset. ``habit.name`` is matched (case-insensitive) against task titles and notes.
DEFAULT_CAREER = {
    "goals": [],
    "habit": {"name": "", "minutes_per_week": 25},
}

#: Club module (optional): the teams a decision or a person can belong to. The user edits this list.
DEFAULT_CLUB = {"teams": ["Events", "Marketing", "Partnerships", "Finance"]}

#: Tell Compass (V3-DESIGN 2.8, D10): the local model and whether Enter-less sending is on.
DEFAULT_ASSISTANT = {"enabled": True, "model": "qwen3:8b", "submit_on_pause": False}

#: Email updates (V3-DESIGN 4.4): reading classic Outlook is off until the user has signed in and turns it on.
DEFAULT_EMAIL = {"enabled": False, "source": "outlook_classic", "days": 3}

#: Optional parts of the app. ``club`` is the ``club`` category and view, ``work`` the Work hours view. All off: a new
#: user sees the plain app (Today, Calendar, Courses, Tasks, Study, Review, Settings).
DEFAULT_MODULES = {"club": False, "career": False, "research": False, "prayer": False, "work": False}

ROLES = ("student", "instructor", "other")
#: Pages ``hidden_pages`` may name. Today, Calendar, Tasks and Settings always show.
HIDEABLE_PAGES = ("triage", "courses", "study", "focus", "review")
MAX_PAST_TERMS = 60

SETTING_DEFAULTS = {
    **engine.DEFAULT_SETTINGS,
    # D16: the server shows Windows notifications (exam alerts, new exams, the daily check). Off until Settings > Alerts
    # turns it on, because that is also when the Start Menu shortcut Windows needs for it is made.
    "windows_notifications": False,
    "onboarding": engine.default_onboarding(),
    "career": DEFAULT_CAREER,
    "club": DEFAULT_CLUB,
    "assistant": DEFAULT_ASSISTANT,
    "email": DEFAULT_EMAIL,
    # Email domains whose senders Compass may read (e.g. "example.edu" covers its subdomains too). Empty: only senders
    # whose address is already saved on a person (people.email) are read.
    "trusted_email_domains": [],
    # --- profile and first-run setup ---
    "profile_name": "",
    "university": "",
    "student_id": "",
    "programme": "",
    "moodle_url": "",
    "modules": dict(DEFAULT_MODULES),
    "setup_done": False,
    # --- roles and terms (schema 14) ---
    "role": "student",
    "hidden_pages": [],
    "term_name": "",              # the current term; its last day is ``term_end``
    "term_start": "",
    "past_terms": [],             # [{name, start, end, closed_at}], newest first
}


def _hm(value):
    try:
        parse_hm(value)
    except ValueError:
        raise ValidationError("must be a time like 08:00") from None
    return value


def _int_range(low, high):
    def check(value):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValidationError(f"must be a whole number from {low} to {high}")
        return value
    return check


def _ratio(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.1 <= value <= 1:
        raise ValidationError("must be a number from 0.1 to 1")
    return float(value)


def _bool_setting(value):
    if not isinstance(value, bool):
        raise ValidationError("must be true or false")
    return value


def _blocks(value):
    if not isinstance(value, list):
        raise ValidationError("must be a list of {name, start, end}")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ValidationError("each entry must be {name, start, end}")
        out.append({"name": str(item.get("name", "")).strip(), "start": _hm(item.get("start")),
                    "end": _hm(item.get("end"))})
    return out


def _class_days(value):
    return _days_of_week(value)


def _date_setting(value):
    if value in ("", None):
        return ""                      # not set
    try:
        return fmt_date(parse_date(value))
    except ValueError:
        raise ValidationError("must be a date like 2026-12-17") from None


def migrate_weekly_targets(value):
    """Old ``ccna_sessions`` becomes ``skill_sessions`` (unless already set); ``iso_sessions`` is dropped."""
    if not isinstance(value, dict):
        return value
    out = dict(value)
    legacy = out.pop("ccna_sessions", None)
    out.pop("iso_sessions", None)
    if legacy is not None and "skill_sessions" not in out:
        out["skill_sessions"] = legacy
    return out


def _weekly_targets(value):
    if not isinstance(value, dict):
        raise ValidationError("must be an object")
    value = migrate_weekly_targets(value)
    out = {}
    for k, v in value.items():
        if k == "planning_min":
            out[k] = _int_range(0, 1440)(v)
        elif isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in v) and v[0] <= v[1]:
            out[k] = v
        else:
            raise ValidationError(f"{k} must be [min, max] with min <= max")
    return out


def _reminder_leads(value):
    if not isinstance(value, dict) or not value:
        raise ValidationError("must be an object of minute lists")
    out = {}
    for k, v in value.items():
        if not isinstance(v, list) or not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in v):
            raise ValidationError(f"{k} must be a list of minutes before the event")
        out[k] = sorted(set(v), reverse=True)
    if "default" not in out:
        raise ValidationError("must include a 'default' entry")
    return out


def _string_list(value):
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ValidationError("must be a list of text values")
    return [x.strip() for x in value if x.strip()]


def _object(value):
    if not isinstance(value, dict):
        raise ValidationError("must be an object")
    return value


def _onboarding(value):
    """``{items: [{key, done}], dismissed}``: only the flags of the "Start here" checklist are kept (labels and links
    are Compass's own). Entries for items Compass does not have are dropped."""
    value = _object(value)
    items, dismissed = value.get("items", []), value.get("dismissed", False)
    if not isinstance(items, list) or not isinstance(dismissed, bool):
        raise ValidationError("must be {items: [...], dismissed: true or false}")
    known = {key for key, _, _ in engine.ONBOARDING_ITEMS}
    out = []
    for item in items:
        if not (isinstance(item, dict) and isinstance(item.get("key"), str) and isinstance(item.get("done", False), bool)):
            raise ValidationError("each item must be {key, done}")
        if item["key"] in known:
            out.append({"key": item["key"], "done": item.get("done", False)})
    return {"items": out, "dismissed": dismissed}


def _assistant(value):
    """``{enabled, model, submit_on_pause}``; keys left out keep their defaults."""
    if not isinstance(value, dict):
        raise ValidationError("must be an object")
    unknown = set(value) - set(DEFAULT_ASSISTANT)
    if unknown:
        raise ValidationError("unknown key: " + ", ".join(sorted(unknown)))
    out = {**DEFAULT_ASSISTANT, **value}
    for key in ("enabled", "submit_on_pause"):
        _bool_setting(out[key])
    model = out["model"]
    if not isinstance(model, str) or not model.strip() or len(model) > 80:
        raise ValidationError("model: must be a model name such as qwen3:8b")
    out["model"] = model.strip()
    return out


def _email(value):
    """``{enabled, source, days}``; keys left out keep their defaults."""
    if not isinstance(value, dict):
        raise ValidationError("must be an object")
    unknown = set(value) - set(DEFAULT_EMAIL)
    if unknown:
        raise ValidationError("unknown key: " + ", ".join(sorted(unknown)))
    out = {**DEFAULT_EMAIL, **value}
    _bool_setting(out["enabled"])
    if out["source"] != "outlook_classic":
        raise ValidationError("source: must be outlook_classic")
    days = out["days"]
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 14:
        raise ValidationError("days: must be a whole number from 1 to 14")
    return out


_DOMAIN = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def _email_domains(value):
    """A list of domain names (``example.edu``); a leading ``@`` or dot is dropped, case is folded, duplicates removed."""
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ValidationError("must be a list of domain names like example.edu")
    out = []
    for item in value:
        domain = item.strip().lstrip("@.").lower()
        if not domain:
            continue
        if not _DOMAIN.match(domain):
            raise ValidationError(f"not a domain name: {item.strip()[:60]}")
        if domain not in out:
            out.append(domain)
    return out


def _theme(value):
    if value not in ("auto", "light", "dark"):
        raise ValidationError("must be auto, light or dark")
    return value


# --- prayer location validators
def _coordinate(low, high):
    def check(value):
        if value is None or value == "":
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or not low <= value <= high:
            raise ValidationError(f"must be a number from {low} to {high}, or empty")
        return float(value)
    return check


def _choice(options, label):
    def check(value):
        if value not in options:
            raise ValidationError(f"must be one of: {', '.join(options)}")
        return value
    return check


def _prayer_label(value):
    if not isinstance(value, str):
        raise ValidationError("must be text")
    return value.strip()[:80]
# --- end prayer location validators


def _short_text(limit):
    def check(value):
        if not isinstance(value, str):
            raise ValidationError("must be text")
        value = " ".join(value.split())
        if len(value) > limit:
            raise ValidationError(f"must be at most {limit} characters")
        return value
    return check


def _moodle_url(value):
    """An https address of a Moodle site (no path needed), or empty for "not set"."""
    if not isinstance(value, str):
        raise ValidationError("must be text")
    value = value.strip()
    if not value:
        return ""
    if not value.lower().startswith("https://"):
        raise ValidationError("must start with https://")
    from urllib.parse import urlsplit
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        raise ValidationError("not a valid address") from None
    host = parts.hostname or ""
    if not host or "." not in host or parts.username or parts.password or parts.query or parts.fragment:
        raise ValidationError("must look like https://moodle.example.edu")
    path = parts.path.rstrip("/")
    return f"https://{host}" + (f":{port}" if port else "") + path


GOAL_STATUSES = ("considering", "registered", "declined", "done")
MAX_GOALS = 40
MAX_TEAMS = 16


def _clean_text(value, label, limit, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be text")
    value = " ".join(value.split()) if limit <= 200 else value.strip()
    if len(value) > limit:
        raise ValidationError(f"{label} must be at most {limit} characters")
    if required and not value:
        raise ValidationError(f"{label} is required")
    return value


def _id_list(value, label):
    if value in (None, ""):
        return []
    if (not isinstance(value, list) or len(value) > 200
            or not all(isinstance(x, int) and not isinstance(x, bool) for x in value)):
        raise ValidationError(f"{label} must be a list of ids")
    return list(value)


def _career_goal(item, index):
    if not isinstance(item, dict):
        raise ValidationError("each goal must be an object")
    known = {"id", "name", "provider", "cost", "currency", "decide_by", "live_dates", "live_time", "self_paced",
             "status", "notes", "event_ids", "task_ids"}
    unknown = set(item) - known
    if unknown:
        raise ValidationError("unknown goal field: " + ", ".join(sorted(unknown)))
    cost = item.get("cost")
    if cost in ("", None):
        cost = None
    elif isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or not 0 <= cost <= 1e9:
        raise ValidationError("cost must be a number of 0 or more")
    status = item.get("status") or "considering"
    if status not in GOAL_STATUSES:
        raise ValidationError("status must be one of " + ", ".join(GOAL_STATUSES))
    live_dates = item.get("live_dates") or []
    if not isinstance(live_dates, list) or len(live_dates) > 60:
        raise ValidationError("live_dates must be a list of dates")
    live_dates = sorted({_date_setting(d) for d in live_dates} - {""})
    live_time = item.get("live_time")
    if live_time in (None, "", []):
        live_time = ["18:00", "21:00"]
    elif not isinstance(live_time, list) or len(live_time) != 2:
        raise ValidationError("live_time must be [start, end]")
    else:
        live_time = [_hm(live_time[0]), _hm(live_time[1])]
    gid = item.get("id")
    gid = f"g{index + 1}" if gid in (None, "") else _clean_text(gid, "id", 40, required=True)
    self_paced = item.get("self_paced")
    return {
        "id": gid,
        "name": _clean_text(item.get("name"), "name", 120, required=True),
        "provider": _clean_text(item.get("provider"), "provider", 120),
        "cost": cost,
        "currency": _clean_text(item.get("currency"), "currency", 12),
        "decide_by": _date_setting(item.get("decide_by")),
        "live_dates": live_dates,
        "live_time": live_time,
        "self_paced": False if self_paced is None else _bool_setting(self_paced),
        "status": status,
        "notes": _clean_text(item.get("notes"), "notes", 2000),
        "event_ids": _id_list(item.get("event_ids"), "event_ids"),
        "task_ids": _id_list(item.get("task_ids"), "task_ids"),
    }


def migrate_career(value):
    """Old shape ``{iso: {...}, ccna: {...}}`` becomes ``{goals: [one goal], habit: {name: "CCNA"}}``.
    Anything already in the new shape is returned unchanged."""
    if not isinstance(value, dict) or not ({"iso", "ccna"} & set(value)):
        return value
    out = {k: v for k, v in value.items() if k not in ("iso", "ccna")}
    iso, ccna = value.get("iso"), value.get("ccna")
    if isinstance(iso, dict) and "goals" not in out:
        status = iso.get("status") or "considering"
        self_paced = status == "self_paced"
        if self_paced:
            status = "registered"
        elif status not in GOAL_STATUSES:
            status = "considering"
        price = iso.get("price_sar")
        out["goals"] = [{
            "id": "g1", "name": "ISO 27001 Lead Implementer", "provider": iso.get("provider") or "",
            "cost": price, "currency": "SAR" if price not in (None, "") else "",
            "decide_by": iso.get("decide_by") or "", "live_dates": iso.get("live_dates") or [],
            "live_time": iso.get("live_time"), "self_paced": self_paced, "status": status,
            "notes": iso.get("notes") or "", "event_ids": iso.get("event_ids") or [],
            "task_ids": iso.get("task_ids") or [],
        }]
    if isinstance(ccna, dict) and "habit" not in out:
        out["habit"] = {"name": "CCNA", "minutes_per_week": ccna.get("minutes_per_week", 25)}
    return out


def _career(value):
    if not isinstance(value, dict):
        raise ValidationError("must be an object")
    value = migrate_career(value)
    unknown = set(value) - {"goals", "habit"}
    if unknown:
        raise ValidationError("unknown field: " + ", ".join(sorted(unknown)))
    goals_in = value.get("goals", [])
    if not isinstance(goals_in, list):
        raise ValidationError("goals must be a list")
    if len(goals_in) > MAX_GOALS:
        raise ValidationError(f"at most {MAX_GOALS} goals")
    goals = [_career_goal(g, i) for i, g in enumerate(goals_in)]
    if len({g["id"] for g in goals}) != len(goals):
        raise ValidationError("goal ids must be unique")
    habit = value.get("habit", {})
    if not isinstance(habit, dict) or set(habit) - {"name", "minutes_per_week"}:
        raise ValidationError("habit must be {name, minutes_per_week}")
    minutes = habit.get("minutes_per_week", 25)
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 5 <= minutes <= 600:
        raise ValidationError("minutes_per_week must be a whole number from 5 to 600")
    return {"goals": goals,
            "habit": {"name": _clean_text(habit.get("name"), "habit name", 60), "minutes_per_week": minutes}}


def _club(value):
    if not isinstance(value, dict) or set(value) - {"teams"}:
        raise ValidationError("must be {teams: [names]}")
    teams = value.get("teams", [])
    if not isinstance(teams, list) or not all(isinstance(t, str) for t in teams):
        raise ValidationError("teams must be a list of names")
    out, seen = [], set()
    for t in teams:
        t = _clean_text(t, "team name", 60)
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    if len(out) > MAX_TEAMS:
        raise ValidationError(f"at most {MAX_TEAMS} teams")
    return {"teams": out}


def _migration_10(conn: sqlite3.Connection) -> None:
    """Generic career and club settings. ``career`` ``{iso, ccna}`` becomes ``{goals, habit}`` (the ISO course turns
    into one goal, the CCNA habit keeps its name), ``weekly_targets`` ``ccna_sessions`` becomes ``skill_sessions`` and
    ``iso_sessions`` is dropped. ``decisions.portfolio`` was an enum in code only, so no table change is needed."""
    for key, convert in (("career", migrate_career), ("weekly_targets", migrate_weekly_targets)):
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            continue
        try:
            old = json.loads(row[0])
        except ValueError:
            continue
        new = convert(old)
        if key == "career":
            try:
                new = _career(new)
            except ValidationError:
                new = DEFAULT_CAREER
        if new != old:
            conn.execute("UPDATE settings SET value = ? WHERE key = ?", (json.dumps(new, ensure_ascii=False), key))


def _migration_11(conn: sqlite3.Connection) -> None:
    """``week_start`` (0 = Sunday, 1 = Monday): new installs default to Monday, but a database that already holds
    settings was used with Sunday weeks, so it keeps Sunday until the user changes it. A fresh database has no
    settings rows yet (they are seeded after migrating), so it is left to the default."""
    if conn.execute("SELECT 1 FROM settings WHERE key = 'week_start'").fetchone():
        return
    if conn.execute("SELECT count(*) FROM settings").fetchone()[0] > 0:
        conn.execute("INSERT INTO settings (key, value) VALUES ('week_start', '0')")


def _week_start_setting(value):
    if isinstance(value, bool) or isinstance(value, float) or value not in (0, 1, 6):
        raise ValidationError("must be 0 (Sunday), 1 (Monday) or 6 (Saturday)")
    return int(value)


def _modules(value):
    if not isinstance(value, dict):
        raise ValidationError("must be an object of true/false values")
    unknown = set(value) - set(DEFAULT_MODULES)
    if unknown:
        raise ValidationError("unknown module: " + ", ".join(sorted(unknown)))
    out = {**DEFAULT_MODULES, **value}
    for key in DEFAULT_MODULES:
        _bool_setting(out[key])
    return {k: out[k] for k in DEFAULT_MODULES}


def _hidden_pages(value):
    pages = _string_list(value)
    unknown = [p for p in pages if p not in HIDEABLE_PAGES]
    if unknown:
        raise ValidationError("can't hide: " + ", ".join(unknown))
    return list(dict.fromkeys(pages))


def _past_terms(value):
    if not isinstance(value, list) or len(value) > MAX_PAST_TERMS:
        raise ValidationError(f"must be a list of at most {MAX_PAST_TERMS} terms")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ValidationError("each entry must be {name, start, end, closed_at}")
        name = _short_text(60)(item.get("name"))
        if not name:
            raise ValidationError("each term needs a name")
        try:
            closed = fmt_dt(parse_dt(item.get("closed_at")))
        except (TypeError, ValueError):
            raise ValidationError("closed_at: must be a date and time") from None
        out.append({"name": name, "start": _date_setting(item.get("start", "")),
                    "end": _date_setting(item.get("end", "")), "closed_at": closed})
    return out


SETTING_VALIDATORS: dict[str, Callable[[Any], Any]] = {
    "wake_time": _hm,
    "sleep_time": _hm,
    "buffer_min": _int_range(0, 120),
    "max_planned_ratio": _ratio,
    "block_min": _int_range(5, 180),
    "block_max": _int_range(5, 240),
    "meals": _blocks,
    "prayer_blocks": _bool_setting,
    "prayer_auto": _bool_setting,
    "prayer_block_min": _int_range(10, 90),
    "prayer_times": _blocks,
    "prayer_city": _prayer_label,
    "prayer_lat": _coordinate(-90, 90),
    "prayer_lon": _coordinate(-180, 180),
    "prayer_method": _choice(tuple(_prayer.METHODS), "method"),
    "prayer_asr": _choice(tuple(_prayer.ASR_RULES), "asr"),
    "week_start": _week_start_setting,
    "class_days": _class_days,
    "term_end": _date_setting,
    "weekly_targets": _weekly_targets,
    "reminder_leads": _reminder_leads,
    "review_day": _int_range(0, 6),
    "allowed_roots": _string_list,
    "onboarding": _onboarding,
    "theme": _theme,
    "career": lambda v: _career(v),
    "club": lambda v: _club(v),
    "assistant": _assistant,
    "email": _email,
    "trusted_email_domains": _email_domains,
    "windows_notifications": _bool_setting,
    "profile_name": _short_text(80),
    "university": _short_text(120),
    "student_id": _short_text(40),
    "programme": _short_text(120),
    "moodle_url": _moodle_url,
    "modules": _modules,
    "setup_done": _bool_setting,
    "role": _choice(ROLES, "role"),
    "hidden_pages": _hidden_pages,
    "term_name": _short_text(60),
    "term_start": _date_setting,
    "past_terms": _past_terms,
}


def get_settings(conn: sqlite3.Connection) -> dict:
    """All settings: stored values over defaults."""
    out = json.loads(json.dumps(SETTING_DEFAULTS))
    for row in conn.execute("SELECT key, value FROM settings"):
        if row["key"] in SETTING_DEFAULTS:
            try:
                out[row["key"]] = json.loads(row["value"])
            except (ValueError, RecursionError):
                pass
    return out


def set_settings(conn: sqlite3.Connection, updates: Any) -> dict:
    if not isinstance(updates, dict) or not updates:
        raise ValidationError("Body must be a JSON object of settings")
    cleaned = {}
    for key, value in updates.items():
        if key not in SETTING_VALIDATORS:
            raise ValidationError(f"Unknown setting: {key}")
        try:
            cleaned[key] = SETTING_VALIDATORS[key](value)
        except ValidationError as exc:
            raise ValidationError(f"{key}: {exc}") from None
    current = get_settings(conn)
    merged = {**current, **cleaned}
    if merged["block_min"] > merged["block_max"]:
        raise ValidationError("block_min: must not be larger than block_max")
    for key, value in cleaned.items():
        conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, json.dumps(value, ensure_ascii=False)))
    return get_settings(conn)


def write_setting(conn: sqlite3.Connection, key: str, value) -> None:
    """Unchecked write used by seeding."""
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, json.dumps(value, ensure_ascii=False)))


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


# --------------------------------------------------------------------------
# Bulk load for the engine
# --------------------------------------------------------------------------

def event_exceptions(conn: sqlite3.Connection, event_ids=None) -> dict:
    """``{event_id: {date: exception row}}`` for the one-day changes of weekly events (all, or just ``event_ids``)."""
    out: dict = {}
    sql, params = "SELECT * FROM event_exceptions", ()
    if event_ids is not None:
        ids = [int(i) for i in event_ids]
        if not ids:
            return out
        sql += f" WHERE event_id IN ({','.join('?' * len(ids))})"
        params = tuple(ids)
    for r in conn.execute(sql + " ORDER BY event_id, date", params):
        out.setdefault(r["event_id"], {})[r["date"]] = dict(r)
    return out


def imported_class_uids(conn: sqlite3.Connection) -> set[str]:
    """``events.source_uid`` of every calendar event an .ics import made."""
    return {r[0] for r in conn.execute("SELECT source_uid FROM events WHERE source_uid IS NOT NULL")}


def with_exceptions(conn: sqlite3.Connection, events):
    """Copies of the event rows with an ``exceptions`` key (``{date: row}``) that ``expand_events`` honours.
    Accepts one event dict or a list; the ``exceptions`` key never reaches an occurrence."""
    single = isinstance(events, dict)
    rows = [events] if single else list(events)
    found = event_exceptions(conn, [e["id"] for e in rows])
    out = [dict(e, exceptions=found.get(e["id"], {})) for e in rows]
    return out[0] if single else out


def export_keys(conn: sqlite3.Connection) -> dict:
    """``{kind: {row id: key}}`` for every event, assessment and task, giving a key to each that has none yet."""
    out = {}
    for kind, table_name in EXPORT_KINDS:
        conn.execute(f"INSERT OR IGNORE INTO export_keys (kind, row_id, key) "
                     f"SELECT ?, id, lower(hex(randomblob(8))) FROM {table_name}", (kind,))
        out[kind] = dict(conn.execute("SELECT row_id, key FROM export_keys WHERE kind = ?", (kind,)).fetchall())
    return out


def load_data(conn: sqlite3.Connection) -> dict:
    """Everything the engine needs, decoded, in one dict."""
    def rows(name):
        t = TABLES[name]
        return [decode_row(t, r) for r in conn.execute(f"SELECT * FROM {name} ORDER BY {t.order}")]
    return {
        "settings": get_settings(conn),
        "courses": rows("courses"),
        "events": with_exceptions(conn, rows("events")),
        "attendance": rows("attendance"),
        "assessments": rows("assessments"),
        "tasks": rows("tasks"),
        "day_plans": {r["date"]: r for r in rows("day_plans")},
        "focus_sessions": rows("focus_sessions"),
        "decisions": rows("decisions"),
        "people": rows("people"),
    }
