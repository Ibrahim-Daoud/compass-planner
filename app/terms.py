"""Terms (docs/ARCHITECTURE.md section 4): what a new term would archive, the rollover, and when Compass asks.

``settings.term_end`` is the live end date; ``term_name`` and ``term_start`` describe the same term and ``past_terms``
is the history. Nothing here deletes anything.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import date, datetime, timedelta

from app import actions, db, engine
from app.recurrence import fmt_date, fmt_dt, parse_date

ASK_AFTER_DAYS = 7              # the Today card appears this long after the last day
_OPEN = ("todo", "doing", "delegated")


def _date(value, field: str) -> date:
    try:
        return parse_date(value)
    except (TypeError, ValueError):
        raise db.ValidationError(f"{field}: must be a date like 2026-12-17") from None


def _current(settings: dict) -> dict:
    return {"name": settings["term_name"], "start": settings["term_start"], "end": settings["term_end"]}


def _fallback_name(end: date) -> str:
    return f"Term ending {fmt_date(end)}"


def _weekly_events(conn: sqlite3.Connection) -> list[dict]:
    return db.select_rows(conn, "events", {"recurrence": "weekly"})


def preview(conn: sqlite3.Connection, today: date, old_end=None) -> dict:
    """What the new-term dialog shows: ``{current, suggested: {old_name, old_end}, containers: [{id, code, title,
    kind, archive, open_tasks, upcoming: [{title, due}]}], loose_events: [{id, title}]}``."""
    settings = db.get_settings(conn)
    end = _date(old_end or settings["term_end"] or fmt_date(today), "old_end")
    containers = []
    for course in db.select_rows(conn, "courses"):
        if course["archived"]:
            continue
        open_tasks = conn.execute(
            f"SELECT COUNT(*) FROM tasks WHERE course_id = ? AND status IN ({', '.join('?' for _ in _OPEN)})",
            (course["id"], *_OPEN)).fetchone()[0]
        upcoming = conn.execute(
            "SELECT title, due FROM assessments WHERE course_id = ? AND status = 'upcoming' AND due >= ? "
            "ORDER BY due, id", (course["id"], fmt_date(today))).fetchall()
        containers.append({"id": course["id"], "code": course["code"], "title": course["title"],
                           "kind": course["kind"], "archive": course["kind"] not in engine.WORK_KINDS,
                           "open_tasks": open_tasks, "upcoming": [dict(r) for r in upcoming]})
    loose = [{"id": e["id"], "title": e["title"]} for e in _weekly_events(conn)
             if e["course_id"] is None and (not e["repeat_until"] or parse_date(e["repeat_until"]) >= end)]
    return {"current": _current(settings),
            "suggested": {"old_name": settings["term_name"] or _fallback_name(end), "old_end": fmt_date(end)},
            "containers": containers, "loose_events": loose}


def prompt_due(settings: dict, today: date) -> bool:
    """True from a week after the last day of the term. Never for role ``other`` or without an end date."""
    if settings.get("role") == "other" or not settings.get("term_end"):
        return False
    return today >= parse_date(settings["term_end"]) + timedelta(days=ASK_AFTER_DAYS)


def overview(conn: sqlite3.Connection, today: date) -> dict:
    """``{current, past: [{name, start, end, closed_at, count}], prompt}``; ``count`` is the archived containers."""
    settings = db.get_settings(conn)
    counts = dict(conn.execute("SELECT term, COUNT(*) FROM courses WHERE archived = 1 GROUP BY term").fetchall())
    return {"current": _current(settings),
            "past": [dict(t, count=counts.get(t["name"], 0)) for t in settings["past_terms"]],
            "prompt": prompt_due(settings, today)}


def _name(body: dict, field: str) -> str:
    value = body.get(field) or ""
    if not isinstance(value, str) or len(" ".join(value.split())) > 60:
        raise db.ValidationError(f"{field}: must be text of at most 60 characters")
    return " ".join(value.split())


def _ids(body: dict, field: str, known: set) -> list[int]:
    value = body.get(field)
    if not isinstance(value, list) or not all(type(i) is int and i in known for i in value):
        raise db.ValidationError(f"{field}: must list ids that still exist and are not archived")
    return list(dict.fromkeys(value))


class _Undo(Exception):
    pass


def check_rollover(conn: sqlite3.Connection, now: datetime, body) -> None:
    """Raise what ``rollover`` would refuse and change nothing: it runs in full and is then undone."""
    with contextlib.suppress(_Undo), actions.atomic(conn):
        rollover(conn, now, body)
        raise _Undo


def rollover(conn: sqlite3.Connection, now: datetime, body) -> dict:
    """Archive the old term's containers and start the new one, all or nothing. The caller makes the backup first.

    ``body`` is ``{old_name, old_end, name, start, end, archive_ids, end_event_ids}``; ``end_event_ids`` are weekly
    events without a container that stop with the old term. Returns ``{archived, capped_events, current}``."""
    if not isinstance(body, dict):
        raise db.ValidationError("Body must be a JSON object")
    old_end, start, end = (_date(body.get(k), k) for k in ("old_end", "start", "end"))
    if not old_end < start < end:
        raise db.ValidationError("start: must be after the old term's last day and before the new end date")
    name = _name(body, "name")
    if not name:
        raise db.ValidationError("name: is required")
    old_name = _name(body, "old_name") or _fallback_name(old_end)

    with actions.atomic(conn):
        courses = db.select_rows(conn, "courses")
        weekly = _weekly_events(conn)
        archive = _ids(body, "archive_ids", {c["id"] for c in courses if not c["archived"]})
        stop = set(_ids(body, "end_event_ids", {e["id"] for e in weekly if e["course_id"] is None}))

        # First: an event without its own end follows ``term_end``, so the new date would bring old classes back.
        # Containers archived before now are capped too, for the same reason.
        closed = set(archive) | {c["id"] for c in courses if c["archived"]}
        capped = 0
        for event in weekly:
            if event["course_id"] not in closed and event["id"] not in stop:
                continue
            until = max(old_end, parse_date(event["start"][:10]))
            if event["repeat_until"]:
                until = min(until, parse_date(event["repeat_until"]))
            if event["repeat_until"] != fmt_date(until):
                db.update_row(conn, "events", event["id"], {"repeat_until": fmt_date(until)}, now)
                capped += 1

        for course_id in archive:
            db.update_row(conn, "courses", course_id, {"term": old_name, "archived": 1}, now)
        _ignore_finished_mappings(conn, now)

        settings = db.get_settings(conn)
        past = [{"name": old_name, "start": settings["term_start"], "end": fmt_date(old_end),
                 "closed_at": fmt_dt(now)}, *settings["past_terms"]]
        settings = db.set_settings(conn, {"past_terms": past[:db.MAX_PAST_TERMS], "term_name": name,
                                          "term_start": fmt_date(start), "term_end": fmt_date(end)})
    return {"archived": archive, "capped_events": capped, "current": _current(settings)}


def _ignore_finished_mappings(conn: sqlite3.Connection, now: datetime) -> None:
    """Stop asking about Moodle courses whose Compass courses are now all archived."""
    archived = dict(conn.execute("SELECT id, archived FROM courses").fetchall())
    for row in conn.execute("SELECT moodle_id, course_ids FROM moodle_courses WHERE ignored = 0").fetchall():
        try:
            ids = [i for i in json.loads(row["course_ids"]) if i in archived]
        except (TypeError, ValueError):
            continue
        if ids and all(archived[i] for i in ids):
            conn.execute("UPDATE moodle_courses SET ignored = 1, updated_at = ? WHERE moodle_id = ?",
                         (fmt_dt(now), row["moodle_id"]))
