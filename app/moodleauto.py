"""D14: new structured deadlines from Moodle are added without asking; everything else stays a proposal.

``classify`` decides, row by row, from a check's diff rows. A row is added automatically only when it is a brand new
assignment, quiz or calendar item of a mapped course that is still ahead, was never seen before (not linked, not
deleted by hand, not undone), has nothing handed in yet, is not flagged by the sync ("two sections", "past due"), and
still validates as a checked row against Compass as it is now (a likely duplicate does not). Changed dates, grades,
submitted statuses, links, course totals and past-due adds are never touched, and nothing is ever deleted.

``auto_add`` applies the chosen rows through the same ``actions`` path as everything else (``create_proposal`` then
``apply_proposal``, one ``assistant_log`` row of kind ``moodle`` with engine ``moodle-auto``), so one Undo takes the
whole batch back. Undone items are remembered (``meta.moodle_declined``, written by ``actions.undo_log``) and are proposed, unchecked, from then on
instead of coming back by themselves. More than ``MAX_AUTO`` at once looks like a first load of the term: nothing is
added and it is all proposed, to be looked at once.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from app import actions, db, notify, when
from app.recurrence import fmt_dt, parse_dt

ENGINE = actions.AUTO_ENGINE
MAX_AUTO = 12
EXAM_LABEL = {"exam": "exam", "midterm": "midterm", "final": "final exam", "quiz": "quiz"}
UNDONE_NOTE = "You undid this one before."


def load_declined(conn: sqlite3.Connection) -> set:
    """Moodle items whose automatic add was undone (written by ``actions.undo_log``)."""
    try:
        return set(json.loads(db.get_meta(conn, actions.DECLINED_META) or "[]"))
    except (ValueError, TypeError):
        return set()


def hold_reason(row: dict, known: set, declined: set, now_s: str) -> str | None:
    """Why ``row`` is NOT added automatically (None: it may be)."""
    if row["kind"] != "add" or row["op"] != "add_assessment":
        return "not_add"
    fields = row["fields"]
    block = fields.get("moodle") or {}
    if row["item"] in declined:
        return "declined"
    if row["item"] in known:
        return "known"
    if block.get("uncheck"):
        return "past_due" if row["due"] < now_s else "unclear"
    if row["due"] < now_s:
        return "past_due"
    if fields.get("status") not in (None, "upcoming"):
        return "handed_in"
    return None


def classify(rows: list[dict], known: set, declined: set, now_s: str) -> tuple[list[dict], list[dict], dict]:
    """``(auto, rest, held)``: the rows to add now, the rows that stay proposals (in the original order), and the
    reason each add that was held back was held (``{row key: reason}``). Pure: no database."""
    auto, held = [], {}
    for row in rows:
        why = hold_reason(row, known, declined, now_s)
        if why is None:
            auto.append(row)
        elif why != "not_add":
            held[row["key"]] = why
    if len(auto) > MAX_AUTO:
        for row in auto:
            held[row["key"]] = "cap"
        auto = []
    chosen = {id(r) for r in auto}
    return auto, [r for r in rows if id(r) not in chosen], held


def _mark_declined(rows: list[dict], declined: set) -> None:
    for row in rows:
        if row["kind"] == "add" and row["item"] in declined:
            block = row["fields"].setdefault("moodle", {})
            block["warn"] = [*block.get("warn", []), UNDONE_NOTE][-4:]
            block["uncheck"] = True


def describe(conn: sqlite3.Connection, ref: dict) -> dict:
    a = db.get_row(conn, "assessments", ref["id"])
    course = db.get_row(conn, "courses", a["course_id"]) if a["course_id"] else None
    return {"assessment_id": a["id"], "title": a["title"], "course_code": course["code"] if course else "",
            "type": a["type"], "due": a["due"]}


def announce(conn: sqlite3.Connection, now: datetime, log_id: int, added: list[dict]) -> None:
    """The two kinds of notification of D14: the batch, and each new exam, midterm, final or quiz."""
    n = len(added)
    shown = ", ".join(f"{a['title']} ({when.fmt_day(parse_dt(a['due']).date())})" for a in added[:3])
    if n > 3:
        shown += f" and {n - 3} more"
    notify.notify(f"Added {n} deadline{'' if n == 1 else 's'} from Moodle", shown, "moodle_added", f"log:{log_id}",
                  conn=conn, now=now)
    for a in added:
        if a["type"] in EXAM_LABEL:
            notify.notify(f"New {EXAM_LABEL[a['type']]}: {a['title']}",
                          f"{when.fmt_when(parse_dt(a['due']))}. Added from Moodle.", "exam_added",
                          f"assessment:{a['assessment_id']}", conn=conn, now=now)


def auto_add(conn: sqlite3.Connection, now: datetime, rows: list[dict], known: set) -> tuple[dict | None, list[dict]]:
    """Apply the rows ``classify`` allows. Returns ``(record, rest)``: ``rest`` is what still goes to the proposal;
    ``record`` is ``{log_id, added: [...], held, error}`` or None when nothing was added and nothing failed. Call inside the caller's transaction."""
    declined = load_declined(conn)
    auto, _, held = classify(rows, known, declined, fmt_dt(now))
    _mark_declined(rows, declined)
    checked = []
    for row in auto:
        result = actions.validate(row["op"], row["fields"], conn, now)
        if result["ok"] and result["checked"]:
            checked.append(row)
        else:
            held[row["key"]] = "invalid" if not result["ok"] else "unchecked"
    if not checked:
        return None, rows
    log_id = actions.create_proposal(conn, now, "moodle", "Added from Moodle",
                                     [{"key": r["key"], "op": r["op"], "fields": r["fields"]} for r in checked],
                                     engine_name=ENGINE)
    try:
        res = actions.apply_proposal(conn, now, log_id, [{"key": r["key"], "checked": True} for r in checked])
    except (db.ValidationError, actions.Conflict) as exc:
        conn.execute("UPDATE assistant_log SET status = 'dismissed' WHERE id = ?", (log_id,))
        message = exc.message if isinstance(exc, actions.Conflict) else str(exc)
        return {"log_id": None, "added": [], "held": held, "error": message}, rows
    added = [describe(conn, a["ref"]) for a in res["applied"]]
    announce(conn, now, log_id, added)
    taken = {id(r) for r in checked}
    return {"log_id": log_id, "added": added, "held": held, "error": None}, [r for r in rows if id(r) not in taken]
