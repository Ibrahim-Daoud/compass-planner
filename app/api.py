"""HTTP API: routing, request checks and handlers (SPEC section 7).

``handle()`` takes a parsed HTTP request and returns a ``Response``; ``server.py``
only moves bytes. Every request gets its own SQLite connection and, for writes, one
transaction that is rolled back on any error.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from app import (VERSION, actions, alerts, announce, assistant, dataops, db, engine, files, host, icsio, instance, localtime, moodle,
                 moodledaily, moodlesync, notify, outlookmail, prayer, runway, seed, updates)
from app import recurrence as rc
from app.recurrence import fmt_date, fmt_dt, parse_date

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_RESTORE_BYTES = 128 * 1024 * 1024      # POST /api/restore carries a whole database file
MAX_CALENDAR_DAYS = 400
RESERVED_QUERY = {"order", "limit", "scored"}


# --------------------------------------------------------------------------
# Plumbing
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: dict = field(default_factory=dict)


def json_response(payload, status: int = 200) -> Response:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(status, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})


def error_response(status: int, message: str) -> Response:
    return json_response({"error": message}, status)


class App:
    """Shared server state: where the database lives and what time it is."""

    def __init__(self, db_path, clock=None, backups_dir=None, shell=None):
        self.db_path = Path(db_path)
        self.shell = shell                # winnotify.Shell: the real one is set by server.py, tests inject a fake
        self.backups_dir = Path(backups_dir) if backups_dir else self.db_path.parent / "backups"
        self.clock = clock or rc.now_local
        # With the seconds kept, for the work timer (``clock`` is truncated to the minute).
        self.exact_clock = clock or (lambda: localtime.from_utc(localtime.now_utc()))
        self.port: int | None = None      # set by the server once bound
        self.moodle_client = None         # tests put a fake client factory here (see moodlesync.default_client)
        self.sync_inline = False          # tests run a Moodle check in the request instead of a thread
        self.email_runner = None          # tests put a fake of subprocess.run here (see outlookmail.run_script)
        self.email_new_outlook = None     # ... and a fake of outlookmail.uses_new_outlook
        self.email_inline = False         # tests run an email check in the request instead of a thread
        self.secret: bytes | None = None  # the per-user secret (app.instance); set by server.py for a managed launch
        self.request_stop = None          # server.py sets a function that stops the server (POST /api/quit)
        self.damaged = False              # the last backup failed SQLite's check: the page says so

    def now(self) -> datetime:
        return self.clock()

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)

    def startup(self, make_backup: bool = True) -> dict:
        """Create/migrate the database (copying it first when upgrading), seed on first run, back it up."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            before = db.get_user_version(conn)
            if make_backup and 0 < before < db.SCHEMA_VERSION:      # keep a copy of what we are about to upgrade
                db.backup_database(self.db_path, self.backups_dir, self.now(), keep=5,
                                   prefix="before-upgrade")
            version = db.migrate(conn)
            seeded = False
            with conn:
                seeded = seed.seed(conn, self.now())
                if not seeded:
                    dataops.adopt_existing(conn)
                db.purge_assistant_log(conn, self.now())
                moodlesync.close_stale_runs(conn, self.now())
            if db.get_settings(conn).get("moodle_url"):      # (the module starts with none set)
                moodle.set_base_url(db.get_settings(conn)["moodle_url"])
        finally:
            conn.close()
        backup = None
        if make_backup:
            backup = db.backup_database(self.db_path, self.backups_dir, self.now(), keep=14)
            self.damaged = backup.name.startswith(db.DAMAGED_PREFIX)
        return {"schema_version": version, "seeded": seeded, "backup": str(backup) if backup else None}


class Request:
    def __init__(self, app: App, method: str, path: str, query: dict, headers, body: bytes,
                 conn: sqlite3.Connection):
        self.app = app
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.raw_body = body
        self.conn = conn
        self.now = app.now()
        self._today = None
        self._json = None

    @property
    def today(self) -> date:
        """The logical day: until sleep_time (when it is after midnight) it is still
        yesterday. Every handler that defaults to "today" uses this."""
        if self._today is None:
            self._today = engine.logical_date(self.now, db.get_settings(self.conn))
        return self._today

    # ---- body ----------------------------------------------------------
    def json(self, default=None):
        if self._json is not None:
            return self._json
        if not self.raw_body.strip():
            if default is not None:
                return default
            raise ApiError(400, "Request body must be a JSON object")
        try:
            value = json.loads(self.raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "Request body is not valid JSON") from None
        if not isinstance(value, dict):
            raise ApiError(400, "Request body must be a JSON object")
        self._json = value
        return value

    # ---- query helpers ------------------------------------------------------
    def qdate(self, name: str, default: date | None = None) -> date:
        raw = self.query.get(name)
        if raw in (None, ""):
            if default is None:
                raise ApiError(400, f"{name}: a date like 2026-10-20 is required")
            return default
        try:
            return parse_date(raw)
        except ValueError:
            raise ApiError(400, f"{name}: must be a date like 2026-10-20") from None

    def qint(self, name: str, default: int | None = None, low=None, high=None) -> int | None:
        raw = self.query.get(name)
        if raw in (None, ""):
            return default
        try:
            value = int(raw)
        except ValueError:
            raise ApiError(400, f"{name}: must be a whole number") from None
        if (low is not None and value < low) or (high is not None and value > high):
            raise ApiError(400, f"{name}: out of range")
        return value


ROUTES: list[tuple[str, re.Pattern, callable]] = []


def route(method: str, pattern: str, database: bool = True):
    """``database=False``: the route answers without opening the database (``rq.conn`` is None)."""
    compiled = re.compile(pattern)

    def decorator(fn):
        fn.database = database
        ROUTES.append((method, compiled, fn))
        return fn
    return decorator


def _hdr(headers, name: str):
    if hasattr(headers, "get"):
        value = headers.get(name)
        if value is None:
            value = headers.get(name.lower())
        return value
    return None


def check_security(app: App, method: str, headers) -> None:
    """Host check for every request; header + Origin checks for every write."""
    if app.port is not None:
        host = (_hdr(headers, "Host") or "").lower()
        if host not in (f"127.0.0.1:{app.port}", f"localhost:{app.port}"):
            raise ApiError(403, "Unexpected Host header")
    if method in ("GET", "HEAD"):
        return
    if _hdr(headers, "X-Compass") != "1":
        raise ApiError(403, "Missing X-Compass header")
    origin = _hdr(headers, "Origin")
    if origin is not None and app.port is not None:
        if origin not in (f"http://127.0.0.1:{app.port}", f"http://localhost:{app.port}"):
            raise ApiError(403, "Cross-origin request rejected")


def check_api_request(app: App, method: str, headers) -> None:
    """``check_security``, and for /api: never for another site. The browser says where a request came from, which
    also covers the plain GETs that carry no Origin (another page could otherwise start a download of the whole
    database). Another port on this computer counts as another site. Page files stay open to a link from anywhere."""
    if (_hdr(headers, "Sec-Fetch-Site") or "").strip().lower() in ("cross-site", "same-site"):
        raise ApiError(403, "Cross-site request rejected")
    check_security(app, method, headers)


def handle(app: App, method: str, target: str, headers, body: bytes = b"") -> Response:
    """Dispatch one /api request."""
    try:
        check_api_request(app, method, headers)
        split = urlsplit(target)
        path = unquote(split.path)
        query = dict(parse_qsl(split.query, keep_blank_values=True))
        matched_path = False
        for verb, pattern, fn in ROUTES:
            m = pattern.fullmatch(path)
            if not m:
                continue
            matched_path = True
            if verb != method:
                continue
            if not getattr(fn, "database", True):
                return json_response(fn(Request(app, method, path, query, headers, body, None)))
            conn = app.connect()
            try:
                rq = Request(app, method, path, query, headers, body, conn)
                result = fn(rq, *m.groups())
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()
            return result if isinstance(result, Response) else json_response(result)
        if matched_path:
            raise ApiError(405, "Method not allowed")
        raise ApiError(404, "Not found")
    except ApiError as exc:
        return error_response(exc.status, exc.message)
    except actions.Conflict as exc:
        return error_response(409, exc.message)
    except moodle.MoodleError as exc:
        return error_response(exc.status, exc.message)
    except db.ValidationError as exc:
        return error_response(400, str(exc))
    except db.NotFound as exc:
        return error_response(404, str(exc))
    except sqlite3.IntegrityError as exc:
        message = str(exc)
        if "FOREIGN KEY" in message:
            return error_response(400, "A referenced record does not exist")
        if "UNIQUE" in message:
            return error_response(409, "That record already exists")
        return error_response(400, "The data conflicts with existing records")
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            return error_response(409, "The database is busy, try again")
        return error_response(500, "Database error")
    except Exception as exc:    # last resort: never leak a traceback to the browser
        import traceback
        traceback.print_exc()
        return error_response(500, f"Internal error: {type(exc).__name__}")


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _route_id(value: str) -> int:
    return int(value)


def _week_start_setting(rq: Request) -> int:
    return engine.week_start_of(db.get_settings(rq.conn))


def _week_range(rq: Request) -> tuple[date, date]:
    start = rc.week_start(rq.today, _week_start_setting(rq))
    return start, start + timedelta(days=6)


def _scored_tasks(rq: Request, tasks: list[dict]) -> list[dict]:
    data = db.load_data(rq.conn)
    ctx = engine.build_context(data, rq.now)
    out = []
    for t in tasks:
        score, reasons = engine.score_task(t, rq.now, ctx)
        out.append({**t, "score": score, "reasons": reasons,
                    "course_code": engine._course_code(ctx, t.get("course_id"))})
    return out


# --------------------------------------------------------------------------
# Core endpoints
# --------------------------------------------------------------------------

@route("GET", r"/api/health", database=False)
def h_health(rq):
    """Also how a second launch tells a running Compass from some other program on the same port. It waits less
    than a second for the answer, so this never touches the database."""
    out = {"ok": True, "app": "compass", "version": VERSION}
    challenge = rq.query.get("challenge")
    if challenge and rq.app.secret and rq.app.port and re.fullmatch(r"[0-9A-Za-z]{8,128}", challenge):
        # Shows the caller we hold the user's secret. The port is our own, never one the request names.
        out["proof"] = instance.proof(rq.app.secret, rq.app.port, challenge)
    return out


@route("GET", r"/api/update")
def h_update(rq):
    """``{current, latest, url, available, enabled}``: is a newer release out? Only tells; never installs. Nothing
    is asked of GitHub until setup is finished, so the person has had the chance to read about it and turn it off."""
    if not db.get_settings(rq.conn).get("setup_done"):
        return {"current": VERSION, "latest": None, "url": None, "available": False, "enabled": updates.enabled()}
    out = updates.check()
    return {k: out[k] for k in ("current", "latest", "url", "available", "enabled")}


@route("PUT", r"/api/update")
def h_update_set(rq):
    """Turn the update check on or off: ``{"enabled": false}``."""
    body = rq.json()
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise ApiError(400, "Send {\"enabled\": true or false}")
    updates.set_enabled(body["enabled"])
    return h_update(rq)


@route("GET", r"/api/bootstrap")
def h_bootstrap(rq):
    data = db.load_data(rq.conn)
    return {
        "settings": data["settings"],
        "courses": data["courses"],
        "people": data["people"],
        "today": engine.today_payload(rq.today, rq.now, data),
        "now": fmt_dt(rq.now),
        "onboarding": engine.onboarding_status(data["settings"].get("onboarding"), data),
        "backups_dir": str(rq.app.backups_dir),
        "data_damaged": rq.app.damaged,
        "good_backup": db.has_good_backup(rq.app.backups_dir),
    }


@route("GET", r"/api/settings")
def h_settings_get(rq):
    return db.get_settings(rq.conn)


@route("PATCH", r"/api/settings")
def h_settings_patch(rq):
    body = rq.json()
    before = db.get_settings(rq.conn).get("moodle_url") if "moodle_url" in body else None
    out = db.set_settings(rq.conn, body)
    if "moodle_url" in body:
        moodle.set_base_url(out["moodle_url"])
        if (out["moodle_url"] or "") != (before or ""):
            moodle.address_changed()        # the saved key belongs to the old site: connect again
            moodle.CONNECT.reset()
    return out


@route("GET", r"/api/today")
def h_today(rq):
    day = rq.qdate("date", rq.today)
    return engine.today_payload(day, rq.now, db.load_data(rq.conn))


@route("GET", r"/api/dayplans")
def h_dayplans_list(rq):
    filters = {}
    if rq.query.get("from"):
        filters["date__gte"] = rq.query["from"]
    if rq.query.get("to"):
        filters["date__lte"] = rq.query["to"]
    return db.select_rows(rq.conn, "day_plans", filters)


@route("GET", r"/api/dayplans/([^/]+)")
def h_dayplan_get(rq, day):
    return db.get_row(rq.conn, "day_plans", _valid_date(day))


@route("PUT", r"/api/dayplans/([^/]+)")
def h_dayplan_put(rq, day):
    day = _valid_date(day)
    return db.upsert_row(rq.conn, "day_plans", {"date": day}, rq.json(), rq.now)


def _valid_date(text: str) -> str:
    try:
        return fmt_date(parse_date(text))
    except ValueError:
        raise ApiError(400, "date: must be a date like 2026-10-20") from None


@route("GET", r"/api/calendar")
def h_calendar(rq):
    default_from, default_to = _week_range(rq)
    start = rq.qdate("from", default_from)
    end = rq.qdate("to", default_to)
    if end < start:
        raise ApiError(400, "to: must not be before from")
    if (end - start).days > MAX_CALENDAR_DAYS:
        raise ApiError(400, f"Range is too long (max {MAX_CALENDAR_DAYS} days)")
    return engine.calendar_items(start, end, db.load_data(rq.conn), rq.now)


@route("GET", r"/api/risk")
def h_risk(rq):
    return engine.risk_table(db.load_data(rq.conn), rq.now)


# --------------------------------------------------------------------------
# Attendance
# --------------------------------------------------------------------------

@route("PUT", r"/api/attendance")
def h_attendance_put(rq):
    body = rq.json()
    event_id, day = body.get("event_id"), body.get("date")
    if not isinstance(event_id, int) or isinstance(event_id, bool):
        raise ApiError(400, "event_id: a whole number is required")
    day = _valid_date(day if isinstance(day, str) else "")
    event = db.with_exceptions(rq.conn, db.require_row(rq.conn, "events", event_id))
    term_end = db.get_settings(rq.conn).get("term_end")
    if rc.find_occurrence(event, day, term_end) is None:
        if rc.find_occurrence(event, day, term_end, include_skipped=True) is not None:
            raise ApiError(400, f"That day is skipped ({day}), so there is nothing to mark")
        # A mark left on a day the class no longer meets is kept, so it can still be corrected.
        if not rq.conn.execute("SELECT 1 FROM attendance WHERE event_id = ? AND date = ?", (event_id, day)).fetchone():
            raise ApiError(400, f"That event has no occurrence on {day}")
    rest = {k: v for k, v in body.items() if k not in ("event_id", "date")}
    return db.upsert_row(rq.conn, "attendance", {"event_id": event_id, "date": day}, rest, rq.now)


@route("DELETE", r"/api/attendance")
def h_attendance_delete(rq):
    event_id = rq.qint("event_id")
    if event_id is None:
        raise ApiError(400, "event_id: required")
    day = fmt_date(rq.qdate("date"))
    row = rq.conn.execute("SELECT id FROM attendance WHERE event_id = ? AND date = ?",
                          (event_id, day)).fetchone()
    if row is None:
        raise ApiError(404, "No attendance recorded for that class and date")
    db.delete_row(rq.conn, "attendance", row[0])
    return {"deleted": True}


@route("GET", r"/api/attendance")
def h_attendance_list(rq):
    sql = ("SELECT a.id, a.event_id, a.date, a.status, a.note, e.course_id AS course_id, "
           "e.title AS title, e.kind AS kind FROM attendance a JOIN events e ON e.id = a.event_id")
    where, params = [], []
    course_id = rq.qint("course_id")
    if course_id is not None:
        where.append("e.course_id = ?")
        params.append(course_id)
    event_id = rq.qint("event_id")
    if event_id is not None:
        where.append("a.event_id = ?")
        params.append(event_id)
    if rq.query.get("from"):
        where.append("a.date >= ?")
        params.append(fmt_date(rq.qdate("from")))
    if rq.query.get("to"):
        where.append("a.date <= ?")
        params.append(fmt_date(rq.qdate("to")))
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY a.date DESC, a.id DESC"
    return [dict(r) for r in rq.conn.execute(sql, params)]


# --------------------------------------------------------------------------
# Task actions
# --------------------------------------------------------------------------

def _open_task(rq, task_id: str) -> dict:
    return actions.open_task(rq.conn, int(task_id))


def _complete_task(rq, task: dict) -> tuple[dict, dict | None, bool]:
    """Mark a task done and spawn the next instance of a weekly task (see ``actions``)."""
    return actions.complete_task(rq.conn, rq.now, rq.today, task)


@route("POST", r"/api/tasks/(\d+)/complete")
def h_task_complete(rq, task_id):
    task = db.require_row(rq.conn, "tasks", int(task_id))
    done, next_task, _ = _complete_task(rq, task)
    return {**done, "next_task": next_task}


@route("PATCH", r"/api/tasks/(\d+)")
def h_task_patch(rq, task_id):
    """Generic update, except that moving a task to done goes through the same atomic
    path as /complete, so a weekly task never loses its next instance."""
    body = rq.json()
    task = db.require_row(rq.conn, "tasks", int(task_id))
    if body.get("status") != "done" or task["status"] == "done":
        return db.update_row(rq.conn, "tasks", task["id"], body, rq.now)
    others = {k: v for k, v in body.items() if k != "status"}
    db.clean_record(db.TABLES["tasks"], body)          # validate everything before any write
    task = db.update_row(rq.conn, "tasks", task["id"], others, rq.now)
    done, next_task, transitioned = _complete_task(rq, task)
    return {**done, "next_task": next_task} if transitioned else done


def _reschedule(rq, task_id: str, allow_target: bool, missed: bool) -> dict:
    task = _open_task(rq, task_id)
    target = rq.json({}).get("to_date") if allow_target else None
    if target not in (None, ""):
        target = _valid_date(target if isinstance(target, str) else "")
    return actions.reschedule_task(rq.conn, rq.now, rq.today, task, target, missed)


@route("POST", r"/api/tasks/(\d+)/reschedule")
def h_task_reschedule(rq, task_id):
    return _reschedule(rq, task_id, allow_target=True, missed=False)


@route("POST", r"/api/tasks/(\d+)/miss")
def h_task_miss(rq, task_id):
    return _reschedule(rq, task_id, allow_target=False, missed=True)


# --------------------------------------------------------------------------
# Deleting things that carry attendance
# --------------------------------------------------------------------------

def _force(rq) -> bool:
    return str(rq.query.get("force", "")).lower() in ("1", "true")


def _attendance_guard(rq, what: str, count: int) -> None:
    if count and not _force(rq):
        raise ApiError(409, f"This {what} has attendance records ({count}); "
                            "archive it instead, or pass ?force=1")


@route("DELETE", r"/api/events/(\d+)")
def h_event_delete(rq, event_id):
    db.require_row(rq.conn, "events", int(event_id))
    count = rq.conn.execute("SELECT COUNT(*) FROM attendance WHERE event_id = ?",
                            (int(event_id),)).fetchone()[0]
    _attendance_guard(rq, "event", count)
    db.delete_row(rq.conn, "events", int(event_id))
    return {"deleted": True, "id": int(event_id)}


@route("POST", r"/api/events/(\d+)/occurrences/(\d{4}-\d{2}-\d{2})")
def h_occurrence_set(rq, event_id, day):
    """Change ONE day of a weekly event: ``{action: "skip"}`` or ``{action: "move", start, end?}``. The series is not
    touched. Goes through the same op, log and Undo as Tell Compass: the answer has ``log_id``."""
    body = rq.json()
    unknown = sorted(set(body) - {"action", "start", "end"})
    if unknown:
        raise ApiError(400, f"Unknown field: {unknown[0]}")
    action = body.get("action")
    if action not in ("skip", "move"):
        raise ApiError(400, "action: must be skip or move")
    for key in ("start", "end"):
        if body.get(key) is not None and not isinstance(body[key], str):
            raise ApiError(400, f"{key}: must be a date and time like 2026-10-20T17:00")
    return actions.run_occurrence_op(rq.conn, rq.now, int(event_id), _valid_date(day), action,
                                     body.get("start"), body.get("end"))


@route("DELETE", r"/api/events/(\d+)/occurrences/(\d{4}-\d{2}-\d{2})")
def h_occurrence_restore(rq, event_id, day):
    """Put a skipped or moved day back to the series' normal time."""
    return actions.run_occurrence_op(rq.conn, rq.now, int(event_id), _valid_date(day), "restore")


@route("DELETE", r"/api/courses/(\d+)")
def h_course_delete(rq, course_id):
    db.require_row(rq.conn, "courses", int(course_id))
    count = rq.conn.execute(
        "SELECT COUNT(*) FROM attendance a JOIN events e ON e.id = a.event_id WHERE e.course_id = ?",
        (int(course_id),)).fetchone()[0]
    _attendance_guard(rq, "course", count)
    db.delete_row(rq.conn, "courses", int(course_id))
    return {"deleted": True, "id": int(course_id)}


# --------------------------------------------------------------------------
# Focus sessions and stats
# --------------------------------------------------------------------------

@route("POST", r"/api/focus")
def h_focus_post(rq):
    body = dict(rq.json())
    task_id = body.get("task_id")
    if task_id not in (None, ""):
        if not isinstance(task_id, int) or isinstance(task_id, bool):
            raise ApiError(400, "task_id: a whole number is required")
        task = db.require_row(rq.conn, "tasks", task_id)
        body.setdefault("category", task["category"])
        if task["course_id"] is not None:
            body.setdefault("course_id", task["course_id"])
    return json_response(db.insert_row(rq.conn, "focus_sessions", body, rq.now), 201)


@route("GET", r"/api/focus")
def h_focus_list(rq):
    filters = {}
    settings = db.get_settings(rq.conn)     # from/to are logical days
    if rq.query.get("from"):
        filters["started_at__gte"] = fmt_dt(engine.logical_day_start(rq.qdate("from"), settings))
    if rq.query.get("to"):
        nxt = rq.qdate("to") + timedelta(days=1)
        filters["started_at__lt"] = fmt_dt(engine.logical_day_start(nxt, settings))
    for key in ("task_id", "course_id", "category"):
        if rq.query.get(key):
            filters[key] = rq.query[key]
    return db.select_rows(rq.conn, "focus_sessions", filters)


@route("DELETE", r"/api/focus/(\d+)")
def h_focus_delete(rq, focus_id):
    db.delete_row(rq.conn, "focus_sessions", int(focus_id))
    return {"deleted": True, "id": int(focus_id)}


@route("GET", r"/api/prayers")
def h_prayers(rq):
    """Prayer blocks per day for ``from``..``to`` (empty when prayer blocks are off)."""
    start, end = rq.qdate("from", rq.today), rq.qdate("to", rq.today)
    if end < start or (end - start).days > 62:
        raise ApiError(400, "to: must be on or after from, at most 62 days later")
    settings = db.get_settings(rq.conn)
    return [{"date": fmt_date(day), **block}
            for day in rc.daterange(start, end) for block in engine.prayer_blocks(day, settings)]


# --- prayer preview
@route("GET", r"/api/prayer/options")
def h_prayer_options(rq):
    """Cities, calculation methods and Asr rules for Settings, plus the computer's time zone."""
    now = rc.now_local()
    return {**prayer.options(), "zone": localtime.zone_description(now)}


@route("GET", r"/api/prayer/preview")
def h_prayer_preview(rq):
    """Today's (or ``date``'s) five prayer times for ``lat``/``lon``/``method``/``asr``; whatever is
    left out comes from the saved settings. Nothing is saved."""
    settings = db.get_settings(rq.conn)

    def number(name, setting_key, low, high):
        raw = rq.query.get(name)
        if raw in (None, ""):
            value = engine.setting(settings, setting_key)
            if value is None:
                raise ApiError(400, f"{name}: a number from {low} to {high} is required")
            return float(value)
        try:
            value = float(raw)
        except ValueError:
            raise ApiError(400, f"{name}: must be a number") from None
        if not low <= value <= high:
            raise ApiError(400, f"{name}: must be from {low} to {high}")
        return value

    lat, lon = number("lat", "prayer_lat", -90, 90), number("lon", "prayer_lon", -180, 180)
    method = rq.query.get("method") or engine.setting(settings, "prayer_method")
    asr = rq.query.get("asr") or engine.setting(settings, "prayer_asr")
    if method not in prayer.METHODS:
        raise ApiError(400, "method: unknown calculation method")
    if asr not in prayer.ASR_RULES:
        raise ApiError(400, "asr: must be standard or hanafi")
    day = rq.qdate("date", rq.today)
    try:
        times = prayer.times_for(day, (lat, lon), method, asr)
    except ValueError as err:
        raise ApiError(400, str(err)) from None
    return {"date": fmt_date(day), "method": method, "asr": asr, "lat": lat, "lon": lon,
            "zone": localtime.zone_description(datetime.combine(day, time(12))),
            "times": [{"name": name, "time": f"{times[name]:%H:%M}", "prayer": name in prayer.PRAYERS}
                      for name in prayer.NAMES]}
# --- end prayer preview


@route("GET", r"/api/stats/week")
def h_stats_week(rq):
    start = rc.week_start(rq.qdate("start", rq.today), _week_start_setting(rq))
    return engine.week_stats(start, db.load_data(rq.conn), rq.now)


# --------------------------------------------------------------------------
# Flashcards
# --------------------------------------------------------------------------

@route("GET", r"/api/flashcards/due")
def h_flashcards_due(rq):
    sql, params = "SELECT * FROM flashcards WHERE due <= ?", [fmt_date(rq.today)]
    if rq.query.get("deck"):
        sql += " AND deck = ?"
        params.append(rq.query["deck"])
    sql += " ORDER BY due, id"
    limit = rq.qint("limit", None, 1, 1000)
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return [db.decode_row(db.TABLES["flashcards"], r) for r in rq.conn.execute(sql, params)]


@route("GET", r"/api/flashcards/decks")
def h_flashcards_decks(rq):
    today = fmt_date(rq.today)
    rows = rq.conn.execute(
        "SELECT deck, COUNT(*) AS total, "
        "SUM(CASE WHEN due <= ? THEN 1 ELSE 0 END) AS due, "
        "SUM(CASE WHEN reps = 0 THEN 1 ELSE 0 END) AS new "
        "FROM flashcards GROUP BY deck ORDER BY deck", (today,))
    return [dict(r) for r in rows]


@route("POST", r"/api/flashcards/(\d+)/review")
def h_flashcard_review(rq, card_id):
    grade = rq.json().get("grade")
    if isinstance(grade, bool) or not isinstance(grade, int) or grade not in (0, 1, 2, 3):
        raise ApiError(400, "grade: must be 0 (again), 1 (hard), 2 (good) or 3 (easy)")
    card = db.require_row(rq.conn, "flashcards", int(card_id))
    return db.update_row(rq.conn, "flashcards", card["id"], engine.sm2(card, grade, rq.today), rq.now)


@route("POST", r"/api/flashcards/import")
def h_flashcards_import(rq):
    body = rq.json()
    deck, text = body.get("deck"), body.get("text")
    if not isinstance(deck, str) or not deck.strip():
        raise ApiError(400, "deck: is required")
    if not isinstance(text, str):
        raise ApiError(400, "text: one card per line as 'front | back'")
    created, skipped = 0, []
    for line in text.splitlines():
        if not line.strip():
            continue
        front, sep, back = line.partition("|")
        if not sep or not front.strip() or not back.strip():
            skipped.append(line.strip())
            continue
        db.insert_row(rq.conn, "flashcards",
                      {"deck": deck.strip(), "front": front.strip(), "back": back.strip()}, rq.now)
        created += 1
    return json_response({"deck": deck.strip(), "created": created, "skipped": skipped}, 201)


# --------------------------------------------------------------------------
# Weekly reviews
# --------------------------------------------------------------------------

def _review_week(rq: Request, text: str) -> str:
    day = parse_date(_valid_date(text))
    wstart = _week_start_setting(rq)
    if rc.dow(day) != wstart:
        raise ApiError(400, f"week_start: must be a { {0: 'Sunday', 1: 'Monday', 6: 'Saturday'}[wstart]}")
    return fmt_date(day)


@route("GET", r"/api/reviews")
def h_reviews_list(rq):
    return db.select_rows(rq.conn, "reviews")


@route("GET", r"/api/reviews/([^/]+)/prefill")
def h_review_prefill(rq, week):
    return engine.review_prefill(_review_week(rq, week), db.load_data(rq.conn), rq.now)


@route("GET", r"/api/reviews/([^/]+)")
def h_review_get(rq, week):
    week = _review_week(rq, week)
    row = rq.conn.execute("SELECT id FROM reviews WHERE week_start = ?", (week,)).fetchone()
    if row:
        return db.get_row(rq.conn, "reviews", row[0])
    return {"id": None, "week_start": week, "answers": {}, "stop_doing": "",
            "created_at": None, "updated_at": None}


@route("PUT", r"/api/reviews/([^/]+)")
def h_review_put(rq, week):
    week = _review_week(rq, week)
    return db.upsert_row(rq.conn, "reviews", {"week_start": week}, rq.json(), rq.now)


# --------------------------------------------------------------------------
# Opportunities, reminders, calendar files
# --------------------------------------------------------------------------

@route("POST", r"/api/opportunities/(\d+)/gate")
def h_opportunity_gate(rq, opp_id):
    opp = db.require_row(rq.conn, "opportunities", int(opp_id))
    result = engine.opportunity_gate(opp, db.load_data(rq.conn), rq.now)
    return {"opportunity_id": opp["id"], **result}


@route("GET", r"/api/reminders")
def h_reminders(rq):
    try:
        hours = float(rq.query.get("hours", 48))
    except ValueError:
        raise ApiError(400, "hours: must be a number") from None
    if not 0 <= hours <= 24 * 30:
        raise ApiError(400, "hours: must be between 0 and 720")
    return engine.reminders(rq.now, hours, db.load_data(rq.conn))


@route("GET", r"/api/export\.ics")
def h_export_ics(rq):
    scope = rq.query.get("scope", "all")
    if scope not in ("all", "academic"):
        raise ApiError(400, "scope: must be all or academic")
    data = db.load_data(rq.conn)
    data["export_keys"] = db.export_keys(rq.conn)
    text = icsio.export_ics(data, rq.now, scope)
    name = f"compass-{scope}-{rq.now.strftime('%Y%m%d')}.ics"
    return Response(200, text.encode("utf-8"), "text/calendar; charset=utf-8",
                    {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def _add_imported_class(rq, item: dict) -> None:
    """One calendar event from an import, with the days its series leaves out or moves."""
    row = db.insert_row(rq.conn, "events", item["fields"], rq.now)
    rq.conn.execute("UPDATE events SET source_uid = ? WHERE id = ?", (item["uid"], row["id"]))
    stamp = fmt_dt(rq.now)
    rq.conn.executemany(
        "INSERT INTO event_exceptions (event_id, date, action, new_start, new_end, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(row["id"], day, *change, stamp, stamp) for day, change in item["exceptions"].items()])


def _remember_import(rq, assessment_id: int, title=None, due=None) -> None:
    """Record the title/due last seen in an import (server-owned columns)."""
    if title is not None:
        rq.conn.execute("UPDATE assessments SET import_title = ? WHERE id = ?", (title, assessment_id))
    if due is not None:
        rq.conn.execute("UPDATE assessments SET import_due = ? WHERE id = ?", (due, assessment_id))


@route("POST", r"/api/import/ics")
def h_import_ics(rq):
    body = rq.json()
    text = body.get("text")
    if not isinstance(text, str) or "BEGIN:VCALENDAR" not in text.upper():
        raise ApiError(400, "text: the contents of an .ics calendar file are required")
    default_course = body.get("course_id")
    if default_course is not None:
        if not isinstance(default_course, int) or isinstance(default_course, bool):
            raise ApiError(400, "course_id: a whole number is required")
        db.require_row(rq.conn, "courses", default_course)
    courses = db.select_rows(rq.conn, "courses")
    existing = {a["uid"]: a for a in db.select_rows(rq.conn, "assessments") if a["uid"]}
    plan = icsio.plan_import(icsio.parse_ics(text), courses, existing, default_course, now=rq.now,
                             term_end=db.get_settings(rq.conn)["term_end"],
                             existing_classes=db.imported_class_uids(rq.conn))
    past = 0
    for fields in plan["creates"]:
        over = engine.exam_end(fields) < rq.now
        past += over
        # Nothing to prepare for an exam that is over; a past assignment may still have to be handed in.
        row = db.insert_row(rq.conn, "assessments", fields, rq.now,
                            linked_task=not over or fields["type"] in engine.SUBMISSION_TYPES)
        _remember_import(rq, row["id"], title=fields["title"], due=fields["due"])
    for assessment_id, fields in plan["updates"]:
        db.update_row(rq.conn, "assessments", assessment_id, fields, rq.now)
    for assessment_id, marks in plan["remembered"]:
        _remember_import(rq, assessment_id, title=marks.get("import_title"), due=marks.get("import_due"))
    for item in plan["classes"]:
        _add_imported_class(rq, item)
    counted = ("skipped", "unmatched", "own", "cancelled", "repeating", "changed_instances", "unknown_zone",
               "classes_kept", "past_repeats", "cancelled_kept", "old_single", "capped",
               "capped_classes", "open_until")
    return {"created": len(plan["creates"]) + len(plan["classes"]), "updated": len(plan["updates"]),
            "classes": len(plan["classes"]), "past": past, **{name: plan[name] for name in counted}}


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------

@route("GET", r"/api/resources/scan")
def h_resources_scan(rq):
    course_id = rq.qint("course_id")
    if course_id is None:
        raise ApiError(400, "course_id: required")
    course = db.require_row(rq.conn, "courses", course_id)
    return files.scan_folder(course["folder_path"])


@route("POST", r"/api/open")
def h_open(rq):
    path = rq.json().get("path")
    roots = [c["folder_path"] for c in db.select_rows(rq.conn, "courses") if c["folder_path"]]
    roots += db.get_settings(rq.conn).get("allowed_roots") or []
    try:
        opened = files.open_path(path, roots)
    except files.OpenError as exc:
        raise ApiError(exc.status, exc.message) from None
    return {"opened": opened}


@route("POST", r"/api/backup")
def h_backup(rq):
    rq.conn.commit()
    path = db.backup_database(rq.app.db_path, rq.app.backups_dir, rq.now, keep=14)
    rq.app.damaged = path.name.startswith(db.DAMAGED_PREFIX)
    return {"path": str(path), "damaged": rq.app.damaged}


# --------------------------------------------------------------------------
# Tell Compass: validate, apply, undo, log (V3-DESIGN 2.10)
# --------------------------------------------------------------------------

@route("POST", r"/api/assistant/interpret")
def h_assistant_interpret(rq):
    """Understand a sentence: ``{text}`` (at most 500 characters) -> a stored proposal to review."""
    return assistant.interpret(rq.conn, rq.now, rq.json().get("text"))


@route("GET", r"/api/assistant/status")
def h_assistant_status(rq):
    return assistant.status(rq.conn)


@route("POST", r"/api/assistant/dismiss/(\d+)")
def h_assistant_dismiss(rq, log_id):
    """Cancel on the preview card: the proposal is closed and nothing is applied."""
    return actions.dismiss_proposal(rq.conn, int(log_id))


@route("POST", r"/api/assistant/validate")
def h_assistant_validate(rq):
    """Check one action without writing: ``{op, fields}`` -> the result of ``actions.validate``."""
    body = rq.json()
    op = body.get("op")
    if not isinstance(op, str) or not op:
        raise ApiError(400, "op: is required")
    return actions.validate(op, body.get("fields") or {}, rq.conn, rq.now)


@route("POST", r"/api/assistant/apply")
def h_assistant_apply(rq):
    """Apply the checked items of a pending proposal in one transaction."""
    body = rq.json()
    proposal_id = body.get("proposal_id")
    if not isinstance(proposal_id, int) or isinstance(proposal_id, bool):
        raise ApiError(400, "proposal_id: a whole number is required")
    return actions.apply_proposal(rq.conn, rq.now, proposal_id, body.get("items"))


# --------------------------------------------------------------------------
# Exam news from announcements, email and pasted text (V3-DESIGN 4.6, D15)
# --------------------------------------------------------------------------

@route("POST", r"/api/quit")
def h_quit(rq):
    """Close Compass: the answer is sent first, then the server stops (the sidebar's Quit Compass button and
    ``Quit Compass.vbs``). Like every write it needs the ``X-Compass`` header and a request from this computer."""
    if rq.app.request_stop is None:
        raise ApiError(409, "This Compass can't close itself here")
    rq.app.request_stop()
    return {"ok": True, "stopping": True}


@route("GET", r"/api/inbound")
def h_inbound(rq):
    """The Today card: exams found by themselves (unconfirmed, with their quote) and proposals waiting for a decision."""
    return announce.inbound(rq.conn, rq.now)


@route("GET", r"/api/proposals")
def h_proposals(rq):
    if (rq.query.get("status") or "pending") != "pending":
        raise ApiError(400, "status: only pending is supported")
    return {"proposals": announce.inbound(rq.conn, rq.now)["proposals"]}


@route("POST", r"/api/proposals")
def h_proposals_create(rq):
    """A Claude session posts what it found in an email. Nothing is applied; the rows wait unchecked on Today."""
    return json_response(announce.create_external(rq.conn, rq.now, rq.json()), 201)


@route("GET", r"/api/proposals/(\d+)")
def h_proposal(rq, log_id):
    """One stored proposal as the preview card shows it (rows checked again now)."""
    return announce.proposal_view(rq.conn, rq.now, int(log_id))


@route("POST", r"/api/proposals/(\d+)/dismiss")
def h_proposal_dismiss(rq, log_id):
    return actions.dismiss_proposal(rq.conn, int(log_id))


@route("GET", r"/api/email/status")
def h_email_status(rq):
    return outlookmail.status(rq.conn, rq.now)


@route("POST", r"/api/email/check")
def h_email_check(rq):
    """Read classic Outlook now (also when email is off in Settings: it is the button). Poll ``/api/email/status``."""
    return outlookmail.start_check(rq.app, background=not rq.app.email_inline)


@route("POST", r"/api/assistant/undo/(\d+)")
def h_assistant_undo(rq, log_id):
    return actions.undo_log(rq.conn, rq.now, int(log_id))


@route("GET", r"/api/assistant/log")
def h_assistant_log(rq):
    return actions.list_log(rq.conn, rq.qint("limit", 20, 1, 100))


@route("DELETE", r"/api/assistant/log")
def h_assistant_log_clear(rq):
    """Clear the history (D9). Proposals still waiting for a decision stay."""
    return {"deleted": actions.clear_log(rq.conn)}


# --------------------------------------------------------------------------
# Moodle: connect, status, disconnect (V3-DESIGN 3.8). The key never leaves the server.
# --------------------------------------------------------------------------

MOODLE_META = "moodle_connection"


def _moodle_record(conn) -> dict:
    """The non secret details saved when connecting: ``{user, userid, username, sitename, connected_at}``."""
    try:
        record = json.loads(db.get_meta(conn, MOODLE_META) or "{}")
    except ValueError:
        return {}
    return record if isinstance(record, dict) else {}


def moodle_status(conn, now) -> dict:
    """What Settings shows. It reads whether a key exists but never includes the key or the calendar link."""
    out = {"available": moodle.storage_available(), "message": None, "connected": False, "user": None,
           "userid": None, "connected_at": None, "last_check": None, "last_apply": None, "pending": {},
           "mapping_needed": False, "fallback_ics": False, "needs_reconnect": False}
    try:
        connected, fallback = moodle.has_token(), moodle.has_calendar_url()
        if not connected and moodle.token_needs_reconnect():
            out["needs_reconnect"] = True
            out["message"] = "The Moodle address changed, so the saved key was not used. Connect Moodle again."
    except moodle.StorageError as exc:
        out["available"], out["message"] = False, exc.message
        return out
    out["connected"], out["fallback_ics"] = connected, fallback
    out.update(moodlesync.status_extra(conn, now))
    if connected:
        record = _moodle_record(conn)
        out["user"], out["userid"], out["connected_at"] = (record.get("user"), record.get("userid"),
                                                           record.get("connected_at"))
    return out


@route("GET", r"/api/moodle/status")
def h_moodle_status(rq):
    return moodle_status(rq.conn, rq.now)


@route("GET", r"/api/moodle/daily")
def h_moodle_daily(rq):
    """The Today card (3.7, D14): what the daily check added, what is waiting for review, the last check, and the
    calm states (offline, key expired). It never calls Moodle."""
    via = moodledaily.connection()
    return moodledaily.card(rq.conn, rq.now, via=via, connected_at=moodledaily._connected_at(rq.conn))


@route("POST", r"/api/moodle/daily/dismiss")
def h_moodle_daily_dismiss(rq):
    return {"dismissed": moodledaily.dismiss(rq.conn, rq.json().get("run_id"))}


@route("POST", r"/api/moodle/connect/start")
def h_moodle_connect_start(rq):
    """Step 1 of getting the key: a Moodle login-handoff link, valid for 10 minutes."""
    if not moodle.storage_available():
        raise moodle.StorageError()
    return moodle.CONNECT.begin()


@route("POST", r"/api/moodle/connect")
def h_moodle_connect(rq):
    """Step 2: ``{link}`` is the pasted moodlemobile:// link. Checks it, tests the key, stores it."""
    link = rq.json().get("link")
    user = moodle.CONNECT.finish(link)
    db.set_meta(rq.conn, MOODLE_META, moodle.connection_record(user, rq.now))
    return {"connected": True, "user": user["user"], "userid": user["userid"],
            "message": moodle.connected_message(user)}


@route("DELETE", r"/api/moodle/connect")
def h_moodle_disconnect(rq):
    """Forget the key (it is removed from Windows Credential Manager)."""
    forgotten = moodle.forget_token()
    moodle.CONNECT.reset()
    rq.conn.execute("DELETE FROM meta WHERE key = ?", (MOODLE_META,))
    return {"connected": False, "forgotten": forgotten}


@route("GET", r"/api/moodle/courses")
def h_moodle_courses(rq):
    """The Moodle courses seen so far and which Compass course(s) each maps to (V3-DESIGN 3.5)."""
    return moodlesync.list_courses(rq.conn)


@route("PUT", r"/api/moodle/courses/(\d+)")
def h_moodle_course_put(rq, moodle_id):
    """Confirm or change a mapping: ``{course_ids, ignored}``."""
    return moodlesync.set_course_mapping(rq.conn, rq.now, int(moodle_id), rq.json())


@route("POST", r"/api/moodle/sync")
def h_moodle_sync(rq):
    """Start a check in the background (or join the one running). Reads Moodle only; applies nothing (D5)."""
    if not moodle.has_token():
        raise ApiError(409, "Moodle isn't connected. Connect it in Settings first.")
    rq.conn.commit()          # no read transaction stays open while the check writes
    return moodlesync.start_sync(rq.app, background=not rq.app.sync_inline)


@route("GET", r"/api/moodle/runs/(\d+)")
def h_moodle_run(rq, run_id):
    """Progress while it runs, then the diff as a proposal (rows checked again against Compass now)."""
    return moodlesync.get_run(rq.conn, rq.now, int(run_id))


@route("POST", r"/api/moodle/runs/(\d+)/apply")
def h_moodle_run_apply(rq, run_id):
    """Apply the ticked rows: ``{items: [keys]}``. Undo is ``POST /api/assistant/undo/<log_id>``."""
    return moodlesync.apply_run(rq.conn, rq.now, int(run_id), rq.json().get("items"))


@route("PUT", r"/api/moodle/fallback")
def h_moodle_fallback_put(rq):
    """Save the Moodle calendar export link (D3, deadlines only). Stored like the key; never returned."""
    moodle.save_calendar_url(rq.json().get("url"))
    return {"fallback_ics": True}


@route("DELETE", r"/api/moodle/fallback")
def h_moodle_fallback_delete(rq):
    return {"fallback_ics": False, "forgotten": moodle.forget_calendar_url()}


@route("GET", r"/api/moodle/handler")
def h_moodle_handler_get(rq):
    """One-click connect: is Compass's ``moodlemobile://`` link handler set up (app/linkhandler.py)?"""
    return host.links.status()


@route("POST", r"/api/moodle/handler")
def h_moodle_handler_set(rq):
    try:
        return host.links.register()
    except (host.HandlerError, OSError) as exc:
        raise ApiError(409, str(exc) if isinstance(exc, host.HandlerError)
                       else "Windows did not let Compass save the link setting.") from None


@route("DELETE", r"/api/moodle/handler")
def h_moodle_handler_remove(rq):
    try:
        return host.links.unregister()
    except (host.HandlerError, OSError) as exc:
        raise ApiError(409, str(exc) if isinstance(exc, host.HandlerError)
                       else "Windows did not let Compass remove the link setting.") from None


# --------------------------------------------------------------------------
# Alerts: Windows notifications, Start with Windows, the exam runway (V3-DESIGN D16, D17)
# --------------------------------------------------------------------------

def alerts_status(rq) -> dict:
    """What Settings > Alerts shows. Reads the Startup folder and one registry value; changes nothing."""
    shell = rq.app.shell
    settings = db.get_settings(rq.conn)
    enabled = bool(settings.get("windows_notifications"))
    last = alerts.last_result(rq.conn)
    if shell is None:
        startup = {"state": "unavailable", "exists": False, "disabled": False, "path": None,
                   "message": "Windows notifications are not set up in this copy of Compass."}
        available, shortcut = False, False
    else:
        startup = shell.startup_state()
        available, shortcut = shell.available, shell.start_menu_exists()
    return {
        "windows": {"enabled": enabled, "available": available, "shortcut": shortcut,
                    "active": bool(enabled and available and shortcut and not (last and not last.get("ok"))),
                    "last": last, "message": "" if shell is None else shell.unavailable_reason()},
        "startup": startup,
        "recent": notify.recent(rq.conn, 6),
        "runway": runway.offer(rq.conn, rq.now),
        "host": {"os": host.OS, "labels": host.labels(), "can": host.capabilities()},
    }


def _need_shell(rq):
    if rq.app.shell is None:
        raise ApiError(409, "Windows notifications are not set up in this copy of Compass.")
    return rq.app.shell


def _on_flag(rq) -> bool:
    on = rq.json().get("on")
    if not isinstance(on, bool):
        raise ApiError(400, "on: true or false is required")
    return on


@route("GET", r"/api/alerts")
def h_alerts(rq):
    return alerts_status(rq)


@route("POST", r"/api/alerts/windows")
def h_alerts_windows(rq):
    """Turn Windows notifications on (makes the Start Menu shortcut Windows needs) or off (removes it)."""
    on, shell = _on_flag(rq), _need_shell(rq)
    try:
        if on:
            shell.create_start_menu()
        else:
            shell.remove_start_menu()
    except host.ShellError as exc:
        raise ApiError(409, str(exc)) from None
    db.set_settings(rq.conn, {"windows_notifications": on})
    alerts.clear_last(rq.conn)
    return alerts_status(rq)


@route("POST", r"/api/alerts/startup")
def h_alerts_startup(rq):
    """Start with Windows: create or delete the one shortcut in the Startup folder (and nothing else)."""
    on, shell = _on_flag(rq), _need_shell(rq)
    try:
        if on:
            shell.create_startup()
        else:
            shell.remove_startup()
    except host.ShellError as exc:
        raise ApiError(409, str(exc)) from None
    return alerts_status(rq)


@route("POST", r"/api/alerts/test")
def h_alerts_test(rq):
    shell = _need_shell(rq)
    rq.conn.commit()
    result = alerts.send_test(rq.conn, rq.now, shell.toast, rq.app.port)
    return {**alerts_status(rq), "test": result}


@route("GET", r"/api/runway")
def h_runway(rq):
    return runway.offer(rq.conn, rq.now)


@route("POST", r"/api/runway/plan")
def h_runway_plan(rq):
    """The one-time button: plan study sessions for the exams, midterms, finals and quizzes that were there before."""
    return runway.plan_existing(rq.conn, rq.now)


# --------------------------------------------------------------------------
# Generic CRUD
# --------------------------------------------------------------------------

_COLL = "(" + "|".join(db.COLLECTIONS) + ")"


@route("GET", rf"/api/{_COLL}")
def h_list(rq, name):
    filters = {k: v for k, v in rq.query.items() if k not in RESERVED_QUERY}
    limit = rq.qint("limit", None, 1, 5000)
    rows = db.select_rows(rq.conn, name, filters, rq.query.get("order") or None, limit)
    if name == "tasks" and rq.query.get("scored") in ("1", "true"):
        rows = _scored_tasks(rq, rows)
    return rows


@route("POST", rf"/api/{_COLL}")
def h_create(rq, name):
    return json_response(db.insert_row(rq.conn, name, rq.json(), rq.now), 201)


@route("GET", rf"/api/{_COLL}/(\d+)")
def h_get(rq, name, row_id):
    row = db.require_row(rq.conn, name, int(row_id))
    if name == "tasks" and rq.query.get("scored") in ("1", "true"):
        row = _scored_tasks(rq, [row])[0]
    return row


@route("PATCH", rf"/api/{_COLL}/(\d+)")
def h_patch(rq, name, row_id):
    return db.update_row(rq.conn, name, int(row_id), rq.json(), rq.now)


@route("DELETE", rf"/api/{_COLL}/(\d+)")
def h_delete(rq, name, row_id):
    db.delete_row(rq.conn, name, int(row_id))
    return {"deleted": True, "id": int(row_id)}


# --------------------------------------------------------------------------
# Backup download and restore
# --------------------------------------------------------------------------

@route("GET", r"/api/backup/download")
def h_backup_download(rq):
    """A consistent copy of the whole database as one file (SQLite's online backup, safe while Compass runs)."""
    rq.conn.commit()
    data = dataops.snapshot_bytes(rq.app.db_path)
    name = f"compass-backup-{rq.now.strftime('%Y%m%d-%H%M%S')}.db"
    return Response(200, data, "application/octet-stream",
                    {"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{name}"'})


@route("POST", r"/api/restore")
def h_restore(rq):
    """Replace the database with an uploaded Compass database (the raw file as the request body).

    The file is checked first (a real Compass database, not newer than this app). A safety copy of the current
    data goes to the backups folder, then the content is copied in through SQLite's backup API, so the live file is
    never swapped out from under a running connection.
    """
    rq.conn.commit()
    old_url = db.get_settings(rq.conn).get("moodle_url") or ""
    try:
        out = dataops.restore(rq.app.db_path, rq.app.backups_dir, rq.raw_body, rq.now)
    except dataops.RestoreError as exc:
        raise ApiError(400, str(exc)) from None
    rq.app.damaged = False              # the restored copy passed the integrity check
    conn = rq.app.connect()
    try:
        new_url = db.get_settings(conn).get("moodle_url") or ""
        moodle.set_base_url(new_url)
    finally:
        conn.close()
    if new_url != old_url:
        moodle.address_changed()        # the restored file points at another Moodle: the saved key is not for it
        moodle.CONNECT.reset()
    return out


# Route modules register themselves on import, so they come after everything they use.
from app import api_teaching, api_terms, api_workhours  # noqa: E402,F401
