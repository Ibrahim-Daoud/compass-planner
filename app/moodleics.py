"""The calendar-link fallback of the daily check (D3): no key, but a stored Moodle calendar link.

The link is fetched (``moodle.fetch_calendar``: HTTPS to Moodle only, a timeout, a size limit) and read with the
existing ``.ics`` import (``icsio.plan_import``). Deadlines only: a new event for a known course that is still ahead
and validates as a checked row is added through ``actions`` (one log row, one Undo, the same notifications as the
key route). The import then stamps the event's ``uid`` on the new assessment so tomorrow's check does not add it
again. Changed dates in the calendar are counted, not applied (D14), and nothing is ever deleted. A weekly series of
deadlines is expanded as the import does; a weekly class is left to the import, since this adds no timetable.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime

from app import actions, db, icsio, moodle, moodleauto, moodlesync
from app.recurrence import fmt_dt


def _stamp(conn: sqlite3.Connection, log_id: int, created: list[tuple[int, dict]]) -> None:
    """Give the new assessments their ``uid`` / last-imported markers, and refresh the Undo records, which compare an
    assessment with the row as it was when it was added."""
    for assessment_id, c in created:
        conn.execute("UPDATE assessments SET uid = ?, import_title = ?, import_due = ? WHERE id = ?",
                     (c["uid"], c["title"], c["due"], assessment_id))
    row = conn.execute("SELECT undo FROM assistant_log WHERE id = ?", (log_id,)).fetchone()
    records = json.loads(row[0])
    for record in records:
        record["undo"]["after"] = db.get_row(conn, "assessments", record["undo"]["id"])
    conn.execute("UPDATE assistant_log SET undo = ? WHERE id = ?", (json.dumps(records, ensure_ascii=False), log_id))


def import_new(conn: sqlite3.Connection, now: datetime, text: str) -> dict:
    """Add the new deadlines in ``text`` (an .ics file). Returns the run's diff record (see ``moodlesync.sync_once``)
    with ``source: "ics"``, ``auto`` (what was added), ``changed`` (dates that differ, not applied) and ``unmatched``."""
    courses = db.select_rows(conn, "courses")
    existing = {a["uid"]: a for a in db.select_rows(conn, "assessments") if a["uid"]}
    plan = icsio.plan_import(icsio.parse_ics(text), courses, existing, None, now=now,
                             term_end=db.get_settings(conn)["term_end"], existing_classes=db.imported_class_uids(conn))
    declined = moodleauto.load_declined(conn)
    now_s = fmt_dt(now)
    by_course = {c["id"]: c for c in courses}
    rows, creates, held = [], {}, {}
    for c in plan["creates"]:
        item = f"ics:{c['uid']}"
        row = {"key": f"{item}:add", "item": item, "kind": "add", "op": "add_assessment", "name": c["title"],
               "course_code": by_course[c["course_id"]]["code"], "due": c["due"],
               "fields": {"course_id": c["course_id"], "type": c["type"], "title": c["title"],
                          "date": c["due"][:10], "time": c["due"][11:16]}}
        why = moodleauto.hold_reason(row, set(), declined, now_s)
        if why is None:
            result = actions.validate(row["op"], row["fields"], conn, now)
            why = None if result["ok"] and result["checked"] else ("invalid" if not result["ok"] else "unchecked")
        if why:
            held[row["key"]] = why
            continue
        rows.append(row)
        creates[row["key"]] = c
    auto = None
    if rows:
        log_id = actions.create_proposal(
            conn, now, "moodle", "Added from the Moodle calendar link",
            [{"key": r["key"], "op": r["op"], "fields": r["fields"]} for r in rows], engine_name=moodleauto.ENGINE,
            source={"origin": "ics"})
        try:
            res = actions.apply_proposal(conn, now, log_id, [{"key": r["key"], "checked": True} for r in rows])
        except (db.ValidationError, actions.Conflict) as exc:
            conn.execute("UPDATE assistant_log SET status = 'dismissed' WHERE id = ?", (log_id,))
            auto = {"log_id": None, "added": [], "held": held,
                    "error": exc.message if isinstance(exc, actions.Conflict) else str(exc)}
        else:
            _stamp(conn, log_id, [(a["ref"]["id"], creates[a["key"]]) for a in res["applied"]])
            added = [moodleauto.describe(conn, a["ref"]) for a in res["applied"]]
            moodleauto.announce(conn, now, log_id, added)
            auto = {"log_id": log_id, "added": added, "held": held, "error": None}
    changing = {assessment_id for assessment_id, _ in plan["updates"]}
    for assessment_id, marks in plan["remembered"]:       # the calendar's latest title / date, as the import does,
        if assessment_id in changing:                       # except where a change was not applied: keep it findable
            continue
        for name, value in marks.items():
            conn.execute(f"UPDATE assessments SET {name} = ? WHERE id = ?", (value, assessment_id))
    return {"proposal_id": None, "checked_at": now_s, "counts": moodlesync.count_rows([]), "gone": [],
            "notes": [], "history": 0, "other_section": 0, "mapping_needed": [], "auto": auto, "rows": [],
            "source": "ics", "changed": len(plan["updates"]), "unmatched": len(plan["unmatched"])}


def run_job(app, run_id: int) -> None:
    conn = app.connect()
    try:
        try:
            text = (getattr(app, "calendar_fetch", None) or moodle.fetch_calendar)()
            with conn:
                diff = import_new(conn, app.now(), text)
            moodlesync.finish_run(conn, app.now(), run_id, "ok", diff, [], "Done")
        except moodle.MoodleError as exc:
            conn.rollback()
            moodlesync.finish_run(conn, app.now(), run_id, "error", None, [moodlesync.error_entry(exc)], exc.message)
        except Exception as exc:
            conn.rollback()
            moodlesync.log.exception("Moodle calendar check failed")
            message = f"The calendar check stopped unexpectedly ({type(exc).__name__}). Nothing was changed."
            moodlesync.finish_run(conn, app.now(), run_id, "error", None,
                                  [{"function": "", "what": "", "message": message}], message)
    finally:
        conn.close()


def start(app, background: bool = False) -> dict:
    """Like ``moodlesync.start_sync``: begin a calendar check, or join the check that is running."""
    conn = app.connect()
    try:
        with conn:
            run_id, created = moodlesync.start_run(conn, app.now())
    finally:
        conn.close()
    if created:
        if background:
            threading.Thread(target=run_job, args=(app, run_id), daemon=True, name=f"moodle-ics-{run_id}").start()
        else:
            run_job(app, run_id)
    return {"run_id": run_id, "started": created}
