"""The notification loop of the exam safety net (V3-DESIGN D16).

``NotifyLoop`` is one background thread started by the server. Every ``TICK_SECONDS`` it calls ``tick``, which

1. does nothing unless Windows notifications are switched on (``settings.windows_notifications``, set from Settings > Alerts);
2. does nothing in the sleep window (``sleep_time`` to ``wake_time``): whatever is due is shown at wake time instead, and
   its text is written then, so "in 2 hours" is never stale;
3. writes an ``exam_alert`` row for every upcoming assessment whose reminder lead has come (``settings.reminder_leads``:
   exam / midterm / final 3 days, 1 day and 2 hours; quiz 1 day and 2 hours; assignment 2 days, 12 hours and 2 hours). A
   row has the dedupe key ``assessment:<id>:<lead>@<due>`` in ``ref``, so each alert is made once, and again for a new
   due date after the exam moves;
4. shows every row that has no ``shown_at`` yet (these alerts, and the ``moodle_added`` / ``exam_added`` rows other code
   records) through ``display(title, body, url)``, and stamps it ``shown`` or ``failed: <why>``.

Nothing is made for work that is submitted, graded, excused or missed (``engine.reminders`` only lists upcoming
assessments) or that is past. Catching up: if Compass was not running when a lead came, only the NEWEST lead that has
come is shown (older ones are recorded as skipped), an exam or quiz at any age and an assignment within
``CATCH_UP_HOURS``. A lead that had already passed when the assessment was added is skipped too, so a new exam
announced the day before is not announced twice (the "new exam found" row covers it). A row older than ``STALE_HOURS``
is skipped, and at most ``MAX_PER_TICK`` are shown per tick (the rest follow a minute later).

The clock is the app's (injected in tests), the thread's waiting is a function tests replace, and ``display`` is
``winnotify.Shell.toast`` (tests pass a fake), so nothing here needs a real clock or a real toast.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta

from app import db, engine, notify, runway, when
from app.recurrence import fmt_date, fmt_dt, parse_date, parse_dt, parse_hm

log = logging.getLogger("compass.alerts")

TICK_SECONDS = 60
START_DELAY_SECONDS = 15
CATCH_UP_HOURS = 12
STALE_HOURS = 24
MAX_PER_TICK = 4
KIND = "exam_alert"
LAST_META = "notify_last"
ALERT_TYPES = ("exam", "quiz", "assignment")       # the lead groups that alert (not "everything else")
LAUNCH = "http://127.0.0.1:{port}/#/today"


def launch_url(port) -> str:
    return LAUNCH.format(port=port or 8765)


def asleep(now: datetime, settings: dict) -> bool:
    """True from ``sleep_time`` to ``wake_time`` (the sleep time may be after midnight, or the evening before)."""
    try:
        sleep, wake = parse_hm(engine.setting(settings, "sleep_time")), parse_hm(engine.setting(settings, "wake_time"))
    except (TypeError, ValueError):
        return False
    t = now.time().replace(second=0, microsecond=0)
    if sleep <= wake:
        return sleep <= t < wake
    return t >= sleep or t < wake


# --------------------------------------------------------------------------
# The words
# --------------------------------------------------------------------------

def _name(assessment: dict, code: str | None) -> str:
    title = assessment["title"]
    if code and code.lower() not in title.lower():
        return f"{code} {title}"
    return title


def when_phrase(due: datetime, now: datetime) -> str:
    """"tomorrow at 13:00", "in 45 minutes", "on Thu 22 Oct at 10:00" ..."""
    minutes = -int(-(due - now).total_seconds() // 60)          # rounded up to the minute
    at = f"{due:%H:%M}"
    if minutes < 60:
        n = max(minutes, 1)
        return f"in {n} minute{'s' if n != 1 else ''}"
    if minutes <= 190:
        hours = round(minutes / 60)
        if abs(minutes - hours * 60) <= 10:
            return f"in {hours} hour{'s' if hours != 1 else ''}, at {at}"
        return f"in {minutes} minutes, at {at}"
    if due.date() == now.date():
        return f"today at {at}"
    if due.date() == now.date() + timedelta(days=1):
        return f"tomorrow at {at}"
    return f"on {when.fmt_day(due.date())} at {at}"


def alert_text(assessment: dict, code: str | None, now: datetime, next_session: str | None = None) -> tuple[str, str]:
    """``(title, body)`` of one alert, in calm words: "SW 612 Quiz 3 is tomorrow at 13:00"."""
    due = parse_dt(assessment["due"])
    verb = "is" if assessment["type"] in ("quiz", *engine.EXAM_TYPES) else "is due"
    title = f"{_name(assessment, code)} {verb} {when_phrase(due, now)}"
    body = f"Next study session: {when.fmt_day(parse_date(next_session))}." if next_session else ""
    return title, body


# --------------------------------------------------------------------------
# Which alerts are due
# --------------------------------------------------------------------------

def _next_session(conn: sqlite3.Connection, assessment_id: int, today) -> str | None:
    row = conn.execute(
        f"SELECT MIN(planned_date) FROM tasks WHERE assessment_id = ? AND {db.RUNWAY_TASK} "
        "AND status IN ('todo', 'doing') AND planned_date >= ?", (assessment_id, fmt_date(today))).fetchone()
    return row[0] if row and row[0] else None


def current_leads(data: dict, now: datetime) -> list[dict]:
    """For each upcoming assessment that has an alert lead behind it: the NEWEST such lead, with the older ones.

    ``[{assessment, lead, key, older: [lead...]}]``. Built from ``engine.reminders`` so the leads are exactly the
    ones the browser reminders use."""
    by_id = {a["id"]: a for a in data.get("assessments", [])}
    grouped: dict[int, list[dict]] = {}
    for r in engine.reminders(now, 0, data):
        if r["source"] != "assessment" or r["type"] not in ALERT_TYPES or not r["fired"]:
            continue
        grouped.setdefault(r["ref_id"], []).append(r)
    out = []
    for assessment_id, items in grouped.items():
        items.sort(key=lambda r: (r["fire_at"], -r["lead_min"]))
        newest = items[-1]
        out.append({"assessment": by_id[assessment_id], "lead": newest["lead_min"], "fire_at": newest["fire_at"],
                    "older": [r["lead_min"] for r in items[:-1]]})
    out.sort(key=lambda x: (x["assessment"]["due"], x["assessment"]["id"]))
    return out


def ref_for(assessment: dict, lead: int) -> str:
    return f"assessment:{assessment['id']}:{lead}@{assessment['due']}"


def make_alerts(conn: sqlite3.Connection, now: datetime, data: dict) -> dict:
    """Write the ``exam_alert`` rows that are due (and the skipped ones). The caller commits. Returns counts."""
    made = skipped = 0
    codes = {c["id"]: c["code"] for c in data.get("courses", [])}
    today = engine.logical_date(now, data["settings"])
    for item in current_leads(data, now):
        a = item["assessment"]
        for lead in item["older"]:
            ref = ref_for(a, lead)
            if not notify.has_ref(conn, KIND, ref):
                _skipped_row(conn, a, lead, now)
                skipped += 1
        ref = ref_for(a, item["lead"])
        if notify.has_ref(conn, KIND, ref):
            continue
        fire = parse_dt(item["fire_at"])
        late = (a["type"] == "assignment" or engine.lead_key_for_assessment(a["type"]) == "assignment") \
            and now - fire > timedelta(hours=CATCH_UP_HOURS)
        before_added = bool(a.get("created_at")) and fire < parse_dt(a["created_at"])
        if late or before_added:
            _skipped_row(conn, a, item["lead"], now)
            skipped += 1
            continue
        title, body = alert_text(a, codes.get(a["course_id"]), now, _next_session(conn, a["id"], today))
        notify.notify(title, body, KIND, ref, conn=conn, now=now)
        made += 1
    return {"made": made, "skipped": skipped}


def _skipped_row(conn: sqlite3.Connection, assessment: dict, lead: int, now: datetime) -> None:
    nid = notify.notify(assessment["title"], "", KIND, ref_for(assessment, lead), conn=conn, now=now)
    notify.mark(conn, nid, notify.SKIPPED, now)


# --------------------------------------------------------------------------
# One look at the clock
# --------------------------------------------------------------------------

def _remember(conn: sqlite3.Connection, now: datetime, ok: bool, why: str) -> None:
    db.set_meta(conn, LAST_META, json.dumps({"at": fmt_dt(now), "ok": ok, "why": why}))


def last_result(conn: sqlite3.Connection) -> dict | None:
    """``{at, ok, why}`` of the newest attempt to show something, or None."""
    try:
        value = json.loads(db.get_meta(conn, LAST_META) or "null")
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def clear_last(conn: sqlite3.Connection) -> None:
    """Forget the last result (turning notifications on again starts fresh)."""
    conn.execute("DELETE FROM meta WHERE key = ?", (LAST_META,))


def show_row(conn: sqlite3.Connection, row: dict, now: datetime, display, port) -> tuple[bool, str]:
    """Show one row and stamp it. The caller does not hold a transaction while Windows works: this commits."""
    ok, why = display(row["title"], row["body"], launch_url(port))
    notify.mark(conn, row["id"], notify.SHOWN if ok else f"failed: {why}", now)
    _remember(conn, now, ok, why)
    conn.commit()
    return ok, why


def tick(conn: sqlite3.Connection, now: datetime, display, port=None) -> dict:
    """Look at the clock once. Returns ``{state, made, skipped, shown, failed}``; ``state`` is ``off``, ``asleep`` or
    ``ok``. Commits its own writes."""
    settings = db.get_settings(conn)
    out = {"state": "ok", "made": 0, "skipped": 0, "shown": 0, "failed": 0}
    if not settings.get("windows_notifications"):
        out["state"] = "off"
        return out
    if asleep(now, settings):
        out["state"] = "asleep"
        return out
    data = db.load_data(conn)
    counts = make_alerts(conn, now, data)
    out.update(made=counts["made"], skipped=counts["skipped"])
    cutoff = fmt_dt(now - timedelta(hours=STALE_HOURS))
    pending = []
    for row in notify.unshown(conn):
        if row["created_at"] < cutoff:
            notify.mark(conn, row["id"], notify.SKIPPED, now)
            out["skipped"] += 1
        else:
            pending.append(row)
    conn.commit()
    for row in pending[:MAX_PER_TICK]:
        ok, _ = show_row(conn, row, now, display, port)
        out["shown" if ok else "failed"] += 1
    return out


def send_test(conn: sqlite3.Connection, now: datetime, display, port=None) -> dict:
    """The "Send a test notification" button: a row of its own, shown at once whatever the sleep window says."""
    nid = notify.notify("This is a test from Compass", "If you can read this, your reminders will show up like this.",
                        "test", None, conn=conn, now=now)
    conn.commit()
    row = {"id": nid, "title": "This is a test from Compass",
           "body": "If you can read this, your reminders will show up like this."}
    ok, why = show_row(conn, row, now, display, port)
    return {"ok": ok, "why": why, "id": nid}


class NotifyLoop:
    """The background thread. ``wait(seconds)`` returns True when it should stop (tests pass their own)."""

    def __init__(self, app, tick_seconds: float = TICK_SECONDS, start_delay: float = START_DELAY_SECONDS, wait=None):
        self.app = app
        self.tick_seconds = tick_seconds
        self.start_delay = start_delay
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self.thread: threading.Thread | None = None

    def start(self) -> "NotifyLoop":
        self.thread = threading.Thread(target=self.run, daemon=True, name="compass-alerts")
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def once(self) -> dict:
        shell = self.app.shell
        if shell is None:
            return {"state": "off"}
        conn = self.app.connect()
        try:
            return tick(conn, self.app.now(), shell.toast, self.app.port)
        finally:
            conn.close()

    def run(self) -> None:
        if self._wait(self.start_delay):
            return
        while True:
            try:
                self.once()
            except Exception:       # the loop must outlive any one bad minute
                log.exception("Notification loop failed")
            if self._wait(self.tick_seconds):
                return
