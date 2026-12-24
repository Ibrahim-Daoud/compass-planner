"""The daily Moodle check (V3-DESIGN 3.7, D14) and the Today card's data.

``DailyCheck`` is one background thread started by the server. It wakes every ``TICK_SECONDS``, asks ``decide``
whether a check is due, and if so runs it in that same thread, so a request never waits for it. ``decide`` is pure
(it gets the time and the history of the checks), and the thread's waiting is a function that tests replace, so
nothing here needs a real clock.

When it runs:
* never when nothing is connected (no key and no calendar link), and never when the credential store can't be read;
* at startup when the last good check is more than ``CHECK_AFTER_HOURS`` (20) hours old, then every
  ``EVERY_HOURS`` (24) while Compass keeps running (a good check made by this process counts from its own time);
* after a failure it waits before trying again: ``RETRY_OFFLINE_MINUTES`` when Moodle didn't answer,
  ``RETRY_EXPIRED_HOURS`` when the key expired (at once when a new key was connected since).
A failed check is recorded in ``moodle_runs`` like any other (status ``error``, with the reason and a ``code``).
Two checks never overlap: ``moodlesync.start_run`` hands back the one that is already running.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta

from app import db, moodle, moodleics, moodlesync, outlookmail
from app.recurrence import fmt_dt, parse_dt

log = logging.getLogger("compass.moodle")

CHECK_AFTER_HOURS = 20
EVERY_HOURS = 24
RETRY_OFFLINE_MINUTES = 30
RETRY_EXPIRED_HOURS = 6
TICK_SECONDS = 600
ANNOUNCE_EVERY_HOURS = 2            # D18: the Announcements forums are read on their own this often (no full sync)
ANNOUNCE_RETRY_MINUTES = 30         # after a read that failed
START_DELAY_SECONDS = 20
EXPIRED_CODES = ("invalidtoken", "expiredtoken")
DISMISSED_META = "moodle_card_dismissed"
ADDED_VISIBLE_HOURS = 48


# --------------------------------------------------------------------------
# When to check
# --------------------------------------------------------------------------

def history(conn: sqlite3.Connection) -> dict:
    """``{last_ok, last_try, last_code}``: when the last good check finished, when the last finished attempt did
    (good or not), and the error code of that attempt (None when it was good)."""
    ok = conn.execute("SELECT finished_at FROM moodle_runs WHERE status = 'ok' ORDER BY id DESC LIMIT 1").fetchone()
    last = conn.execute("SELECT status, finished_at, errors FROM moodle_runs WHERE status IN ('ok', 'error') "
                        "ORDER BY id DESC LIMIT 1").fetchone()
    code = None
    if last and last["status"] == "error":
        errors = json.loads(last["errors"] or "[]")
        code = (errors[0].get("code") if errors else None) or "error"
    return {"last_ok": parse_dt(ok[0]) if ok and ok[0] else None,
            "last_try": parse_dt(last["finished_at"]) if last and last["finished_at"] else None,
            "last_code": code}


def decide(now: datetime, started_at: datetime, last_ok: datetime | None, last_try: datetime | None = None,
           last_code: str | None = None, connected_at: datetime | None = None) -> tuple[bool, str]:
    """``(run, why)``. ``started_at`` is when this Compass started: a good check made since then is next due after 24 h,
    an older one after 20 h (so a restart in the evening still checks the next morning, not a day later)."""
    if last_ok is not None:
        need = timedelta(hours=EVERY_HOURS if last_ok >= started_at else CHECK_AFTER_HOURS)
        if now - last_ok < need:
            return False, "fresh"
    failed_since = last_try is not None and last_code is not None and (last_ok is None or last_try > last_ok)
    if failed_since:
        if connected_at is not None and connected_at > last_try:
            return True, "reconnected"
        wait = timedelta(hours=RETRY_EXPIRED_HOURS) if last_code in EXPIRED_CODES \
            else timedelta(minutes=RETRY_OFFLINE_MINUTES)
        if now - last_try < wait:
            return False, "retry later"
    return True, "never checked" if last_ok is None else "due"


def announce_due(now: datetime, last: dict | None) -> bool:
    """True when the announcements were never read, or the last read is over 2 hours old (30 minutes after a failure)."""
    if not last or not last.get("at"):
        return True
    try:
        age = now - parse_dt(last["at"])
    except (ValueError, TypeError):
        return True
    return age >= (timedelta(hours=ANNOUNCE_EVERY_HOURS) if last.get("ok", True) else timedelta(minutes=ANNOUNCE_RETRY_MINUTES))


def announcements_tick(app) -> dict:
    """Read only the Announcements forums when 2 hours have passed since the last read (the daily check reads them too and
    counts). One allowlisted forum call per course; never a full sync. Returns ``{ran, why?, posts?, added?, proposals?, errors?}``."""
    if connection() != "key":
        return {"ran": False, "why": "not connected"}
    conn = app.connect()
    try:
        now = app.now()
        try:
            last = json.loads(db.get_meta(conn, moodlesync.ANNOUNCE_META) or "{}")
        except (ValueError, TypeError):
            last = {}
        if not announce_due(now, last):
            return {"ran": False, "why": "fresh"}
        if conn.execute("SELECT 1 FROM moodle_runs WHERE status = 'running'").fetchone():
            return {"ran": False, "why": "a check is running"}
        try:
            client = (getattr(app, "moodle_client", None) or moodlesync.default_client)()
        except moodle.MoodleError as exc:
            return {"ran": False, "why": exc.code}
        return {"ran": True, **moodlesync.read_announcements(conn, client, now)}
    finally:
        conn.close()


def connection() -> str | None:
    """``"key"``, ``"ics"`` (no key, but a calendar link) or None (nothing to read, or the store can't be read)."""
    try:
        if moodle.has_token():
            return "key"
        if moodle.has_calendar_url():
            return "ics"
    except moodle.StorageError:
        return None
    return None


def _connected_at(conn: sqlite3.Connection) -> datetime | None:
    try:
        record = json.loads(db.get_meta(conn, "moodle_connection") or "{}")
        return parse_dt(record["connected_at"])
    except (ValueError, KeyError, TypeError):
        return None


def tick(app, started_at: datetime) -> dict:
    """Look at the clock once and run a check if one is due. Returns ``{ran, why, via?, run_id?}``. A failed check is a
    recorded run, not an exception."""
    via = connection()
    if via is None:
        return {"ran": False, "why": "not connected"}
    conn = app.connect()
    try:
        h = history(conn)
        connected_at = _connected_at(conn)
    finally:
        conn.close()
    go, why = decide(app.now(), started_at, h["last_ok"], h["last_try"], h["last_code"], connected_at)
    if not go:
        return {"ran": False, "why": why}
    res = moodleics.start(app) if via == "ics" else moodlesync.start_sync(app, background=False)
    return {"ran": res["started"], "why": why if res["started"] else "already running", "via": via,
            "run_id": res["run_id"]}


class DailyCheck:
    """The background thread. ``wait(seconds)`` returns True when it should stop (tests pass their own)."""

    def __init__(self, app, tick_seconds: float = TICK_SECONDS, start_delay: float = START_DELAY_SECONDS, wait=None):
        self.app = app
        self.tick_seconds = tick_seconds
        self.start_delay = start_delay
        self.started_at = app.now()
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self.thread: threading.Thread | None = None

    def start(self) -> "DailyCheck":
        self.thread = threading.Thread(target=self.run, daemon=True, name="moodle-daily")
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        if self._wait(self.start_delay):
            return
        while True:
            try:
                tick(self.app, self.started_at)
            except Exception:       # the loop must outlive any one bad day
                log.exception("Daily Moodle check failed")
            try:
                outlookmail.tick(self.app)          # classic Outlook, every 30 minutes, only when Settings > Email is on
            except Exception:
                log.exception("Email check failed")
            try:
                announcements_tick(self.app)        # Moodle Announcements only, every 2 hours (D18)
            except Exception:
                log.exception("Announcements check failed")
            if self._wait(self.tick_seconds):
                return


# --------------------------------------------------------------------------
# The Today card
# --------------------------------------------------------------------------

def _meta(row) -> dict:
    return json.loads(row["diff"]) if row and row["diff"] else {}


def card(conn: sqlite3.Connection, now: datetime, *, via: str | None, connected_at: datetime | None = None) -> dict:
    """``GET /api/moodle/daily``. ``{visible, state, via, last_check, message, run_id, added, review}``.

    ``state`` is ``off`` (nothing connected: no card), ``ok``, ``offline``, ``expired`` or ``error``. ``added`` is
    what the newest good check added by itself (kept for ``ADDED_VISIBLE_HOURS``, so a quiet check the next morning
    doesn't hide it); ``review`` is how many proposed updates are still waiting. Dismissing hides everything up to
    that check; the next check that has something to say shows the card again."""
    out = {"visible": False, "state": "off", "via": via, "last_check": None, "message": "", "run_id": None,
           "added": None, "review": None}
    if via is None:
        return out
    runs = conn.execute("SELECT id, status, finished_at, diff, errors FROM moodle_runs "
                        "WHERE status IN ('ok', 'error') ORDER BY id DESC LIMIT 10").fetchall()
    out["state"] = "ok"
    if not runs:
        return out
    latest = runs[0]
    out["run_id"] = latest["id"]
    good = next((r for r in runs if r["status"] == "ok"), None)
    out["last_check"] = good["finished_at"] if good else None
    try:
        dismissed = int(db.get_meta(conn, DISMISSED_META) or 0)
    except ValueError:
        dismissed = 0
    problem = False
    if latest["status"] == "error":
        errors = json.loads(latest["errors"] or "[]")
        first = errors[0] if errors else {}
        code = first.get("code")
        stale = connected_at is not None and latest["finished_at"] and connected_at > parse_dt(latest["finished_at"])
        if not stale and latest["id"] > dismissed:
            problem = True
            out["state"] = "expired" if code in EXPIRED_CODES else ("offline" if code == "unreachable" else "error")
            out["message"] = first.get("message", "")
    cutoff = fmt_dt(now - timedelta(hours=ADDED_VISIBLE_HOURS))
    for r in runs:
        if r["status"] != "ok" or r["id"] <= dismissed or (r["finished_at"] or "") < cutoff:
            continue
        view = moodlesync.auto_view(conn, _meta(r).get("auto"))
        if view and view["count"] and not view["undone"]:
            out["added"] = {**view, "run_id": r["id"]}
            break
    if good and good["id"] > dismissed:
        meta = _meta(good)
        pid = meta.get("proposal_id")
        pending = conn.execute("SELECT status FROM assistant_log WHERE id = ?", (pid,)).fetchone() if pid else None
        count = (meta.get("counts") or {}).get("all", 0)
        if pending and pending[0] == "pending" and count:
            out["review"] = {"count": count, "run_id": good["id"], "proposal_id": pid}
    out["visible"] = bool(out["added"] or out["review"] or problem)
    return out


def dismiss(conn: sqlite3.Connection, run_id) -> int:
    """Hide the card for every check up to ``run_id``. Returns the stored id."""
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id < 0:
        raise db.ValidationError("run_id: a whole number is required")
    try:
        current = int(db.get_meta(conn, DISMISSED_META) or 0)
    except ValueError:
        current = 0
    db.set_meta(conn, DISMISSED_META, str(max(current, run_id)))
    return max(current, run_id)
