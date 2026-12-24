"""Sync from Moodle (V3-DESIGN part 2, step 5): snapshot -> mapping -> diff -> proposal.

What happens when "Check Moodle now" is pressed:

1. ``fetch_snapshot`` reads Moodle through ``moodle.Client`` (so only the 13 allowlisted, read-only functions can be
   called): who you are, your courses, the assignments and quizzes of the mapped courses, the calendar, the grade
   items, and the submission status of what is recent. Moodle's answers become plain "items" (``assign:<id>``,
   ``quiz:<id>``, ``event:<id>``). A function that fails is listed in ``errors`` and the rest still counts.
2. ``build_diff`` compares those items with Compass and proposes actions (``actions.py`` ops): add a new
   deadline, link an existing assessment to its Moodle item, move a due date, mark submitted or graded, copy a
   course total. A field is proposed only when *Moodle's* value changed since the last time it was dealt with
   (``moodle_items.last_seen``), so something you edited by hand is left alone.
3. The proposal is stored in ``assistant_log`` (kind ``moodle``) and nothing is applied (D5). Apply and Undo go through
   ``actions.apply_proposal`` / ``actions.undo_log``, the same path as Tell Compass.

Not synced: attendance. The mobile service has no attendance module functions, and attendance plugins are site-specific,
so Compass keeps your own marks (``ATTENDANCE_NOTE``).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from app import actions, announce, db, engine, icsio, moodle, moodleauto, when
from app import recurrence as rc
from app.recurrence import fmt_dt, parse_dt

log = logging.getLogger("compass.moodle")

HISTORY_DAYS = 21           # an unmatched item due longer ago than this is history: not proposed, not even read
                            # (so is one that was handed in and is past its date)
CAL_PAST_DAYS = 14          # the calendar window (3.4)
CAL_AHEAD_DAYS = 60
CAL_PAGE = 50
CAL_MAX_PAGES = 3
MAX_STATUS_CALLS = 60       # most submission-status / attempt calls in one check
RUNS_KEEP = 30
STALE_RUN_MINUTES = 10
LOCAL_TZ = rc.LOCAL_TZ

ATTENDANCE_NOTE = "Attendance isn't available through Moodle's app service; Compass keeps your own marks."
STATUS_RANK = {"upcoming": 0, "submitted": 1, "graded": 2}

GROUPS = (
    ("new", "New deadlines"),
    ("link", "Already in Compass"),
    ("changed", "Changed on Moodle"),
    ("status", "Submitted or graded"),
    ("total", "Course totals"),
)


# --------------------------------------------------------------------------
# Small pure helpers
# --------------------------------------------------------------------------

def local_dt(stamp, tz=LOCAL_TZ) -> str | None:
    """``YYYY-MM-DDTHH:MM`` (Compass's wall time) for a Moodle timestamp; ``None`` for 0 / missing."""
    try:
        value = int(stamp)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return datetime.fromtimestamp(value, tz).strftime("%Y-%m-%dT%H:%M")


def _num(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) < 1e-6


_SECTION = re.compile(r"\s*[-–—]\s*(sun|mon|tue|wed|thu|fri|sat)[a-z]*\s+section\s*$", re.IGNORECASE)
_CLICK = re.compile(r"\s*[-–—:]\s*click here.*$", re.IGNORECASE)
_SUBMISSION = re.compile(r"\s+submission\s*$", re.IGNORECASE)


def section_of(name: str) -> tuple[str, str | None]:
    """``("Lab 6", "thu")`` for ``Lab 6 - Thursday Section``; ``(name, None)`` when there is no section."""
    found = _SECTION.search(name or "")
    if not found:
        return (name or "").strip(), None
    return name[:found.start()].strip(), found.group(1).lower()


def clean_name(name: str) -> str:
    """Moodle's name without the parts that only make sense on Moodle: the section ("- Sunday section"), a trailing
    "submission" and "- Click here to see the file"."""
    text = " ".join(str(name or "").split())
    base = _SECTION.sub("", text)
    base = _CLICK.sub("", base)
    base = _SUBMISSION.sub("", base)
    return base.strip() or text


_STOP = {"submission", "section", "the", "of", "report"}


def _tokens(title: str, code: str) -> list[str]:
    text = title or ""
    if code:
        text = icsio.course_pattern(code).sub(" ", text)
    text = clean_name(text).lower()
    return [t for t in re.findall(r"[a-z]+|\d+", text) if t not in _STOP]


def name_score(a: str, b: str, code: str = "") -> float:
    """How alike two titles are, 0 to 1. Numbers must agree ("Lab 5" is never "Lab 6")."""
    ta, tb = _tokens(a, code), _tokens(b, code)
    if not ta or not tb:
        return 0.0
    if {t for t in ta if t.isdigit()} != {t for t in tb if t.isdigit()}:
        return 0.0
    if ta == tb:
        return 1.0
    if set(ta) <= set(tb) or set(tb) <= set(ta):
        return 0.85
    return SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()


def match_quality(score: float, hours: float) -> bool:
    """The first-sync rule of 3.5: same course, similar title, due within a day (or within three when the titles are
    the same)."""
    return (score >= 1.0 and hours <= 72) or (score >= 0.8 and hours <= 24)


# ---- course codes ---------------------------------------------------------

_MCODE = re.compile(r"^\s*([A-Za-z]{2,5})\s*[-_ ]?\s*(\d{2,4})\b\s*(\+\s*L\b|L\b|[-\s]*LAB\b)?", re.IGNORECASE)
_LAB_NAME = re.compile(r"^\s*(?:[A-Za-z]{2,5}\s*\d{2,4}\s*)?(?:l\s*)?labs?\b", re.IGNORECASE)


def _norm_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def codes_in(text: str) -> list[str]:
    """The Compass course codes a Moodle course name stands for: ``SW 612 L - A1`` -> ``["SW 612 L"]``,
    ``EC 605 + L (F2026)`` -> ``["EC 605", "EC 605 L"]``, ``BHV 650 - A1`` -> ``["BHV 650"]``."""
    found = _MCODE.match(text or "")
    if not found:
        return []
    base = f"{found.group(1).upper()} {found.group(2)}"
    tail = (found.group(3) or "").strip()
    if tail.startswith("+"):
        return [base, f"{base} L"]
    if tail:
        return [f"{base} L"]
    return [base]


def auto_map(moodle_course: dict, courses: list[dict]) -> list[int]:
    """Compass course ids for a Moodle course, by the code at the start of its short or full name. Empty when none."""
    live = [c for c in courses if not c.get("archived")]
    by_code = {_norm_code(c["code"]): c["id"] for c in live}
    for text in (moodle_course.get("shortname"), moodle_course.get("fullname")):
        ids = [by_code[_norm_code(code)] for code in codes_in(text or "") if _norm_code(code) in by_code]
        if ids:
            return ids
    guess = icsio.match_course([moodle_course.get("shortname") or "", moodle_course.get("fullname") or ""], live)
    return [guess["id"]] if guess else []


def route_course(name: str, course_ids: list[int], courses_by_id: dict) -> int | None:
    """Which Compass course an item of a Moodle course belongs to. The combined "EC 605 + L" course sends items whose
    name starts with "Lab" to the lab course and everything else to the lecture course (3.5)."""
    ids = [c for c in course_ids if c in courses_by_id]
    if not ids:
        return None
    if len(ids) == 1:
        return ids[0]
    labs = [c for c in ids if courses_by_id[c]["kind"] == "lab"]
    others = [c for c in ids if courses_by_id[c]["kind"] != "lab"]
    if labs and others:
        return labs[0] if _LAB_NAME.match(name or "") else others[0]
    return ids[0]


def guess_type(kind: str, name: str) -> str:
    guessed = icsio.guess_type(name)
    if kind == "quiz":
        return guessed if guessed in ("midterm", "final", "exam") else "quiz"
    if kind == "assign" and guessed == "other":
        return "assignment"
    return guessed


# --------------------------------------------------------------------------
# Reading Moodle
# --------------------------------------------------------------------------

class Snapshot:
    """What Moodle said, as plain data."""

    def __init__(self, user_id: int):
        self.user_id = user_id
        self.courses: list[dict] = []           # [{id, shortname, fullname}]
        self.mapping: dict[int, dict] = {}      # moodle id -> {course_ids, ignored}
        self.items: dict[str, dict] = {}
        self.course_grades: dict[int, float] = {}
        self.errors: list[dict] = []
        self.complete: dict[int, dict] = {}     # moodle id -> {"assign": bool, "quiz": bool}: was the list read in full
        self.hidden = 0                         # modules Moodle would not show (other sections)
        self.undated = 0
        self.other_section = 0
        self.calls = 0


def _error(function: str, exc: moodle.MoodleError, what: str = "") -> dict:
    return {"function": function, "what": what, "message": exc.message}


class _Reader:
    def __init__(self, client, snap: Snapshot, tz, progress):
        self.client, self.snap, self.tz = client, snap, tz
        self.progress = progress or (lambda text: None)

    def call(self, function: str, params: dict | None = None, what: str = ""):
        """One allowlisted call. A broken key or no network stops the whole check; any other failure is listed."""
        self.snap.calls += 1
        try:
            return self.client.call(function, params or {})
        except (moodle.KeyExpired, moodle.Unreachable, moodle.NotAllowed):
            raise
        except moodle.MoodleError as exc:
            self.snap.errors.append(_error(function, exc, what))
            return None


def fetch_snapshot(client, *, resolve, today, open_keys=frozenset(), graded_keys=frozenset(), progress=None,
                   now: datetime | None = None, tz=LOCAL_TZ) -> Snapshot:
    """Read Moodle once and return a ``Snapshot``.

    ``resolve(moodle_courses)`` returns the mapping ``{moodle id: {course_ids, ignored}}``. ``open_keys`` /
    ``graded_keys`` name the Moodle items Compass already has linked and not graded / graded; a graded one is not
    asked about again. ``today`` is the logical day, for deciding what is recent.
    """
    info = moodle.site_user(client.call("core_webservice_get_site_info", {}))
    snap = Snapshot(info["userid"])
    snap.calls = 1
    rd = _Reader(client, snap, tz, progress)
    rd.progress("Reading your courses")
    data = rd.call("core_course_get_enrolled_courses_by_timeline_classification",
                   {"classification": "inprogress", "limit": 0, "offset": 0, "sort": "fullname"}, "courses")
    courses = (data or {}).get("courses") if isinstance(data, dict) else None
    snap.courses = [{"id": c["id"], "shortname": str(c.get("shortname") or ""), "fullname": str(c.get("fullname") or "")}
                    for c in (courses or []) if isinstance(c, dict) and isinstance(c.get("id"), int)]
    snap.mapping = resolve(snap.courses)
    active = [mid for mid, m in snap.mapping.items() if m["course_ids"] and not m["ignored"]]
    if not active:
        return snap
    snap.complete = {mid: {"assign": False, "quiz": False} for mid in active}

    _read_assignments(rd, active, tz)
    _read_quizzes(rd, active, tz)
    _read_calendar(rd, active, now, tz)
    grades = _read_grade_items(rd, active)
    _read_course_totals(rd, active)
    _read_statuses(rd, today, open_keys, graded_keys, tz)
    _apply_grades(snap, grades)
    _settle_sections(snap)
    return snap


def _read_assignments(rd: _Reader, active: list[int], tz) -> None:
    rd.progress("Reading assignments")
    data = rd.call("mod_assign_get_assignments", {"courseids": active}, "assignments")
    if not isinstance(data, dict):
        return
    rd.snap.hidden = len([w for w in data.get("warnings") or [] if isinstance(w, dict)])
    for course in data.get("courses") or []:
        mid = course.get("id")
        if mid not in rd.snap.complete:
            continue
        rd.snap.complete[mid]["assign"] = True
        for a in course.get("assignments") or []:
            due_ts = a.get("duedate") or a.get("cutoffdate")
            due = local_dt(due_ts, tz)
            if due is None:
                rd.snap.undated += 1
                continue
            name = str(a.get("name") or "").strip() or "Assignment"
            base, day = section_of(name)
            maximum = _num(a.get("grade"))
            rd.snap.items[f"assign:{a['id']}"] = {
                "key": f"assign:{a['id']}", "kind": "assign", "instance": a["id"], "moodle_course": mid,
                "name": name, "title": clean_name(name)[:200], "due": due, "cutoff": local_dt(a.get("cutoffdate"), tz),
                "max_score": maximum if maximum and maximum > 0 else None, "status": None, "score": None,
                "section_base": base.lower() if day else None, "section_day": day, "mine": None,
                "unclear": False, "nosubmissions": bool(a.get("nosubmissions")), "extension": None}


def _read_quizzes(rd: _Reader, active: list[int], tz) -> None:
    rd.progress("Reading quizzes")
    data = rd.call("mod_quiz_get_quizzes_by_courses", {"courseids": active}, "quizzes")
    if not isinstance(data, dict):
        return
    for q in data.get("quizzes") or []:
        mid = q.get("course")
        if mid not in rd.snap.complete:
            continue
        rd.snap.complete[mid]["quiz"] = True
        due = local_dt(q.get("timeclose"), tz)
        if due is None:
            rd.snap.undated += 1
            continue
        name = str(q.get("name") or "").strip() or "Quiz"
        maximum = _num(q.get("grade"))
        rd.snap.items[f"quiz:{q['id']}"] = {
            "key": f"quiz:{q['id']}", "kind": "quiz", "instance": q["id"], "moodle_course": mid, "name": name,
            "title": clean_name(name)[:200], "due": due, "cutoff": None, "max_score": maximum if maximum and maximum > 0 else None,
            "status": None, "score": None, "section_base": None, "section_day": None, "mine": None,
            "unclear": False, "nosubmissions": False, "extension": None}


def _read_calendar(rd: _Reader, active: list[int], now: datetime | None, tz) -> None:
    """Dated activities that are neither an assignment nor a quiz (those come from their own lists)."""
    if now is None:
        return
    rd.progress("Reading the calendar")
    start = int((now - timedelta(days=CAL_PAST_DAYS)).replace(tzinfo=tz).timestamp())
    end = int((now + timedelta(days=CAL_AHEAD_DAYS)).replace(tzinfo=tz).timestamp())
    after = None
    for _ in range(CAL_MAX_PAGES):
        params = {"timesortfrom": start, "timesortto": end, "limitnum": CAL_PAGE}
        if after:
            params["aftereventid"] = after
        data = rd.call("core_calendar_get_action_events_by_timesort", params, "calendar")
        events = (data or {}).get("events") if isinstance(data, dict) else None
        for e in events or []:
            if not isinstance(e, dict) or e.get("modulename") in ("assign", "quiz"):
                continue
            course = e.get("course") if isinstance(e.get("course"), dict) else {}
            mid = course.get("id", e.get("courseid"))
            due = local_dt(e.get("timesort") or e.get("timestart"), tz)
            name = icsio.clean_title(str(e.get("name") or e.get("activityname") or "").strip())
            if mid not in rd.snap.complete or due is None or not name or icsio.is_opening_event(name):
                continue
            key = f"event:{e['id']}"
            rd.snap.items[key] = {
                "key": key, "kind": "event", "instance": e["id"], "moodle_course": mid, "name": name, "title": name,
                "due": due, "cutoff": None, "max_score": None, "status": None, "score": None, "section_base": None,
                "section_day": None, "mine": None, "unclear": False, "nosubmissions": False, "extension": None}
        last = (data or {}).get("lastid") if isinstance(data, dict) else None
        if not events or len(events) < CAL_PAGE or not last:
            break
        after = last


def _read_grade_items(rd: _Reader, active: list[int]) -> dict:
    """``{(module, instance): (score, maximum)}`` for every graded item Moodle shows."""
    out: dict = {}
    for n, mid in enumerate(active, 1):
        rd.progress(f"Reading grades ({n} of {len(active)})")
        data = rd.call("gradereport_user_get_grade_items", {"courseid": mid, "userid": rd.snap.user_id}, f"grades:{mid}")
        users = data.get("usergrades") if isinstance(data, dict) else None
        for user in users or []:
            for gi in user.get("gradeitems") or []:
                if gi.get("itemtype") != "mod" or gi.get("gradeishidden") or gi.get("gradehiddenbydate"):
                    continue
                score, top = _num(gi.get("graderaw")), _num(gi.get("grademax"))
                if score is not None and top and top > 0:
                    out[(gi.get("itemmodule"), gi.get("iteminstance"))] = (score, top)
    return out


def _read_course_totals(rd: _Reader, active: list[int]) -> None:
    data = rd.call("gradereport_overview_get_course_grades", {}, "course totals")
    grades = data.get("grades") if isinstance(data, dict) else None
    for g in grades or []:
        total = _num(g.get("rawgrade"))
        if g.get("courseid") in active and total is not None:
            rd.snap.course_grades[g["courseid"]] = round(total, 2)


def _wants_status(item: dict, floor: str, open_keys, graded_keys) -> bool:
    if item["kind"] == "event" or item["key"] in graded_keys:
        return False
    return item["key"] in open_keys or item["due"][:10] >= floor


def _read_statuses(rd: _Reader, today, open_keys, graded_keys, tz) -> None:
    floor = (today - timedelta(days=HISTORY_DAYS)).isoformat()
    wanted = [i for i in rd.snap.items.values() if _wants_status(i, floor, open_keys, graded_keys)]
    wanted.sort(key=lambda i: i["due"])
    wanted = wanted[:MAX_STATUS_CALLS]
    for n, item in enumerate(wanted, 1):
        rd.progress(f"Reading what you handed in ({n} of {len(wanted)})")
        if item["kind"] == "assign":
            data = rd.call("mod_assign_get_submission_status", {"assignid": item["instance"], "userid": rd.snap.user_id},
                           item["key"])
            if isinstance(data, dict):
                _read_assign_status(item, data, tz)
        else:
            data = rd.call("mod_quiz_get_user_attempts", {"quizid": item["instance"], "userid": rd.snap.user_id,
                                                         "status": "all"}, item["key"])
            if isinstance(data, dict):
                done = [a for a in data.get("attempts") or [] if isinstance(a, dict) and a.get("state") == "finished"]
                item["status"] = "submitted" if done else "upcoming"


def _read_assign_status(item: dict, data: dict, tz) -> None:
    last = data.get("lastattempt") if isinstance(data.get("lastattempt"), dict) else {}
    sub = last.get("submission") if isinstance(last.get("submission"), dict) else {}
    state = sub.get("status") or "new"
    handed_in = state in ("submitted", "draft", "reopened") and bool(sub.get("id", 1))
    item["mine"] = bool(handed_in or last.get("canedit") or last.get("cansubmit"))
    extension = local_dt(last.get("extensionduedate"), tz)
    if extension and extension > item["due"]:
        item["extension"], item["due"] = item["due"], extension
    item["status"] = "submitted" if state == "submitted" else "upcoming"
    feedback = data.get("feedback") if isinstance(data.get("feedback"), dict) else {}
    grade = feedback.get("grade") if isinstance(feedback.get("grade"), dict) else {}
    score = _num(grade.get("grade"))
    if score is not None and score >= 0 and (last.get("graded") or last.get("gradingstatus") == "graded"):
        item["status"], item["score"] = "graded", score
        if item["max_score"] is None:
            item["max_score"] = 100.0


def _apply_grades(snap: Snapshot, grades: dict) -> None:
    for item in snap.items.values():
        found = grades.get((item["kind"], item["instance"]))
        if found and item["status"] in (None, "upcoming", "submitted", "graded"):
            item["status"], item["score"], item["max_score"] = "graded", found[0], found[1]


def _settle_sections(snap: Snapshot) -> None:
    """Treat a "<X> - <Day> section" pair as one item: keep the one you can submit to (3.5)."""
    groups: dict = {}
    for item in snap.items.values():
        if item["section_day"]:
            groups.setdefault((item["moodle_course"], item["section_base"]), []).append(item)
    for members in groups.values():
        if len(members) < 2:
            continue
        mine = [m for m in members if m["mine"]]
        if len(mine) == 1:
            for m in members:
                if m is not mine[0]:
                    del snap.items[m["key"]]
                    snap.other_section += 1
        else:
            for m in members:
                m["unclear"] = True


# --------------------------------------------------------------------------
# Compass side: state, mapping
# --------------------------------------------------------------------------

def _json(text, default):
    try:
        value = json.loads(text) if text else default
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def load_state(conn: sqlite3.Connection, now: datetime) -> dict:
    settings = db.get_settings(conn)
    courses = db.select_rows(conn, "courses")
    assessments = db.select_rows(conn, "assessments")
    items = {}
    for r in conn.execute("SELECT * FROM moodle_items").fetchall():
        items[r["key"]] = {"assessment_id": r["assessment_id"], "moodle_course_id": r["moodle_course_id"],
                           "last_seen": _json(r["last_seen"], {})}
    stored = {r["moodle_id"]: dict(r) for r in conn.execute("SELECT * FROM moodle_courses").fetchall()}
    return {"settings": settings, "today": engine.logical_date(now, settings), "courses": courses,
            "assessments": assessments, "items": items, "stored": stored}


def link_sets(state: dict) -> tuple[set, set]:
    """(keys linked to an assessment that is not graded yet, keys linked to a graded one)."""
    by_id = {a["id"]: a for a in state["assessments"]}
    open_keys, graded = set(), set()
    for key, item in state["items"].items():
        a = by_id.get(item["assessment_id"])
        if a is not None:
            (graded if a["status"] == "graded" else open_keys).add(key)
    return open_keys, graded


def resolve_mapping(conn: sqlite3.Connection, now: datetime, moodle_courses: list[dict], courses: list[dict]) -> dict:
    """Mapping for every Moodle course in the list. A course seen for the first time is mapped by its code and saved
    (``confirmed`` stays 0 until the user chooses in Settings). A course with no match stays unmapped."""
    live = {c["id"] for c in courses if not c.get("archived")}
    stored = {r["moodle_id"]: dict(r) for r in conn.execute("SELECT * FROM moodle_courses").fetchall()}
    stamp = fmt_dt(now)
    out = {}
    for mc in moodle_courses:
        row = stored.get(mc["id"])
        if row is None:
            ids = auto_map(mc, courses)
            conn.execute("INSERT INTO moodle_courses (moodle_id, shortname, fullname, course_ids, ignored, confirmed, "
                         "updated_at) VALUES (?, ?, ?, ?, 0, 0, ?)",
                         (mc["id"], mc["shortname"], mc["fullname"], json.dumps(ids), stamp))
            ignored = False
        else:
            ids = _json(row["course_ids"], [])
            if not ids and not row["confirmed"]:
                ids = auto_map(mc, courses)
            if (row["shortname"], row["fullname"], _json(row["course_ids"], [])) != (mc["shortname"], mc["fullname"], ids):
                conn.execute("UPDATE moodle_courses SET shortname = ?, fullname = ?, course_ids = ?, updated_at = ? "
                             "WHERE moodle_id = ?", (mc["shortname"], mc["fullname"], json.dumps(ids), stamp, mc["id"]))
            ignored = bool(row["ignored"])
        out[mc["id"]] = {"course_ids": [i for i in ids if i in live], "ignored": ignored}
    return out


def mapping_needed(conn: sqlite3.Connection) -> list[dict]:
    """Moodle courses with no Compass course that are not ignored: ``[{moodle_id, name}]``."""
    out = []
    for r in conn.execute("SELECT * FROM moodle_courses ORDER BY fullname").fetchall():
        ids = _json(r["course_ids"], [])
        live = [i for i in ids if conn.execute("SELECT 1 FROM courses WHERE id = ? AND archived = 0", (i,)).fetchone()]
        if not live and not r["ignored"]:
            out.append({"moodle_id": r["moodle_id"], "name": r["shortname"] or r["fullname"]})
    return out


def list_courses(conn: sqlite3.Connection) -> list[dict]:
    """``GET /api/moodle/courses``: the Moodle courses seen so far and what each maps to."""
    codes = {r["id"]: r["code"] for r in conn.execute("SELECT id, code FROM courses").fetchall()}
    out = []
    for r in conn.execute("SELECT * FROM moodle_courses ORDER BY fullname, moodle_id").fetchall():
        ids = [i for i in _json(r["course_ids"], []) if i in codes]
        state = "ignored" if r["ignored"] else "mapped" if ids else "unmapped"
        out.append({"moodle_id": r["moodle_id"], "shortname": r["shortname"], "fullname": r["fullname"],
                    "course_ids": ids, "codes": [codes[i] for i in ids], "ignored": bool(r["ignored"]),
                    "confirmed": bool(r["confirmed"]), "state": state})
    return out


def set_course_mapping(conn: sqlite3.Connection, now: datetime, moodle_id: int, body: dict) -> dict:
    """``PUT /api/moodle/courses/<id> {course_ids, ignored}``."""
    found = conn.execute("SELECT 1 FROM moodle_courses WHERE moodle_id = ?", (moodle_id,)).fetchone()
    if found is None:
        raise db.NotFound("Compass hasn't seen that Moodle course yet. Check Moodle first.")
    ids = body.get("course_ids", [])
    if not isinstance(ids, list) or len(ids) > 4 or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise db.ValidationError("course_ids: must be a short list of course ids")
    ignored = body.get("ignored", False)
    if not isinstance(ignored, bool):
        raise db.ValidationError("ignored: must be true or false")
    for i in ids:
        course = db.get_row(conn, "courses", i)
        if course is None:
            raise db.ValidationError(f"course_ids: no course with id {i}")
        if course["archived"]:
            raise db.ValidationError(f"{course['code']} is archived")
    conn.execute("UPDATE moodle_courses SET course_ids = ?, ignored = ?, confirmed = 1, updated_at = ? WHERE moodle_id = ?",
                 (json.dumps(list(dict.fromkeys(ids))), int(ignored), fmt_dt(now), moodle_id))
    return next(c for c in list_courses(conn) if c["moodle_id"] == moodle_id)


# --------------------------------------------------------------------------
# The diff
# --------------------------------------------------------------------------

def _when(stamp: str | None) -> str:
    return when.fmt_when(parse_dt(stamp)) if stamp else "no date"


def _fmt_g(value) -> str:
    return f"{value:g}"


def _block(item: dict, seen: dict, warn=None, uncheck=False) -> dict:
    out = {"key": item["key"], "course": item["moodle_course"], "seen": seen, "label": item["name"][:160]}
    if warn:
        out["warn"] = warn
    if uncheck:
        out["uncheck"] = True
    return out


def _seen_of(title: str, item: dict) -> dict:
    seen = {"title": title, "due": item["due"]}
    if item["status"]:
        seen["status"] = item["status"]
    if item["score"] is not None:
        seen["score"] = item["score"]
    if item["max_score"] is not None:
        seen["max_score"] = item["max_score"]
    return seen


def build_diff(snap: Snapshot, state: dict, now: datetime) -> dict:
    """Compare ``snap`` with Compass. Returns ``{rows, gone, notes, counts, history, ...}``; each row is
    ``{key, item, kind, group, op, fields, name, course_code, due}`` ready for ``actions.create_proposal``."""
    courses = {c["id"]: c for c in state["courses"]}
    by_id = {a["id"]: a for a in state["assessments"]}
    today = state["today"]
    now_s = fmt_dt(now)
    linked_ids = {i["assessment_id"] for i in state["items"].values() if i["assessment_id"] in by_id}
    routed = []
    unrouted = 0
    for item in sorted(snap.items.values(), key=lambda i: (i["due"], i["key"])):
        cid = route_course(item["name"], snap.mapping.get(item["moodle_course"], {}).get("course_ids", []), courses)
        if cid is None or snap.mapping.get(item["moodle_course"], {}).get("ignored"):
            unrouted += 1
            continue
        routed.append((item, cid))

    # First-sync linking (3.5): an assessment you already have, same course, similar title, due within a day.
    matches: dict[str, dict] = {}
    pairs = []
    for item, cid in routed:
        known = state["items"].get(item["key"])
        if known and known["assessment_id"] in by_id:
            continue
        code = courses[cid]["code"]
        for a in state["assessments"]:
            if a["course_id"] != cid or a["id"] in linked_ids:
                continue
            hours = abs((parse_dt(a["due"]) - parse_dt(item["due"])).total_seconds()) / 3600
            score = name_score(a["title"], item["title"], code)
            if match_quality(score, hours):
                pairs.append((-score, hours, item["key"], a["id"]))
    pairs.sort()
    taken: set = set()
    for _, _, key, aid in pairs:
        if key in matches or aid in taken:
            continue
        matches[key] = by_id[aid]
        taken.add(aid)

    rows: list[dict] = []
    history = 0

    def add_row(item, kind, group, op, fields, course):
        rows.append({"key": f"{item['key']}:{kind}", "item": item["key"], "kind": kind, "group": group, "op": op,
                     "fields": fields, "name": item["name"], "course_code": course["code"], "due": item["due"]})

    for item, cid in routed:
        course = courses[cid]
        title = actions._named(course, item["title"])
        known = state["items"].get(item["key"])
        a = by_id.get(known["assessment_id"]) if known else None
        last = known["last_seen"] if known and a else {}
        link_row = False
        if a is None and item["key"] in matches:
            a, link_row = matches[item["key"]], True
        if a is None:
            # Old work, and work that was handed in and is past its date, is history: nothing to plan or chase.
            # (A graded item is still worth recording, and anything not handed in is shown so it can be looked at.)
            old = item["due"][:10] < (today - timedelta(days=HISTORY_DAYS)).isoformat()
            if old or (item["status"] == "submitted" and item["due"] < now_s):
                history += 1
                continue
            _add_new(add_row, item, course, title, now_s)
            continue
        _compare(add_row, item, course, title, a, last, link_row, snap)

    gone = _gone(snap, state, by_id, courses)
    rows += _totals(snap, state, courses)
    order = {g: n for n, (g, _) in enumerate(GROUPS)}
    rows.sort(key=lambda r: (order[r["group"]], r["due"] or "", r["key"]))
    notes = [ATTENDANCE_NOTE]
    for mid, grade in snap.course_grades.items():
        ids = snap.mapping.get(mid, {}).get("course_ids", [])
        if len(ids) > 1:
            notes.append(f"{_course_names(courses, ids)}: Moodle has one total for both, so it isn't copied.")
    return {"rows": rows, "gone": gone, "notes": notes, "history": history, "unrouted": unrouted,
            "counts": count_rows(rows)}


def _course_names(courses: dict, ids: list[int]) -> str:
    return " + ".join(courses[i]["code"] for i in ids if i in courses)


def _add_new(add_row, item: dict, course: dict, title: str, now_s: str) -> None:
    fields = {"course_id": course["id"], "type": guess_type(item["kind"], item["name"]), "title": item["title"],
              "date": item["due"][:10], "time": item["due"][11:16]}
    status = item["status"]
    if status in ("submitted", "graded"):
        fields["status"] = status
    if status == "graded":
        fields["score"], fields["max_score"] = item["score"], item["max_score"]
    warn, uncheck = [], False
    if item["unclear"]:
        warn.append("Moodle lists this for two sections. Tick it only if it is yours.")
        uncheck = True
    if status == "upcoming" and item["due"] < now_s:
        warn.append("Past due, and Moodle shows nothing handed in.")
        uncheck = True
    fields["moodle"] = _block(item, _seen_of(title, item), warn, uncheck)
    add_row(item, "add", "new", "add_assessment", fields, course)


def _compare(add_row, item: dict, course: dict, title: str, a: dict, last: dict, link_row: bool, snap) -> None:
    """Rows for an item that has an assessment: a link (first sync), a title/due change, a status/grade change."""
    target = {"source": "assessment", "id": a["id"]}
    agreed: dict = {}                    # Moodle values Compass already has: recorded when the link is made
    change: dict = {}                    # fields of the "changed on Moodle" row
    change_seen: dict = {}
    change_warn: list[str] = []
    clean_change = True                  # False when Compass differs from what Moodle had last time

    # title: a rename on Moodle is proposed; on the first look the hand-made title simply stays
    if a["title"] == title:
        agreed["title"] = title
    elif "title" in last and last["title"] != title:
        change["title"], change_seen["title"] = item["title"], title
        if a["title"] != last["title"]:
            clean_change = False
            change_warn.append("You changed the title yourself.")
    elif "title" not in last:
        agreed["title"] = title

    # due date
    if a["due"] == item["due"]:
        agreed["due"] = item["due"]
    elif last.get("due") == item["due"]:
        pass                                           # Moodle did not move it; your date stays
    else:
        change["date"], change["time"] = item["due"][:10], item["due"][11:16]
        change_seen["due"] = item["due"]
        if last.get("due") is None or a["due"] != last.get("due"):
            clean_change = False
            change_warn.append("You may have set this date yourself." if last.get("due") is None
                               else "You changed this date yourself.")

    if link_row:
        add_row(item, "link", "link", "link_moodle_item",
                {"target": target, "moodle": _block(item, agreed)}, course)
    if change:
        fields = {"target": target, **change,
                  "moodle": _block(item, change_seen, change_warn, not clean_change)}
        add_row(item, "change", "changed", "update_assessment", fields, course)

    status_fields, seen, warn, uncheck = _status_change(item, a, last)
    if status_fields:
        fields = {"target": target, **status_fields, "moodle": _block(item, seen, warn, uncheck)}
        add_row(item, "status", "status", "update_assessment", fields, course)


def _status_change(item: dict, a: dict, last: dict):
    """(fields, seen, warnings, unchecked) for a submitted or graded item, or an empty result when nothing is new."""
    moodle_status = item["status"]
    if moodle_status not in ("submitted", "graded"):
        return {}, {}, [], False
    mine = a["status"]
    warn, uncheck = [], False
    seen = {"status": moodle_status}
    if moodle_status == "submitted":
        if mine != "upcoming" and mine != "missed":
            return {}, {}, [], False
        if mine == "missed":
            warn.append("Compass has this as missed.")
            uncheck = True
        return {"status": "submitted"}, seen, warn, uncheck
    # graded
    score, top = item["score"], item["max_score"]
    seen.update({"score": score, "max_score": top})
    if mine == "graded" and _same(a["score"], score) and (_same(a["max_score"], top) or a["max_score"] is not None and top is None):
        return {}, {}, [], False
    if mine == "graded" and last.get("score") is not None and _same(last.get("score"), score) \
            and _same(last.get("max_score"), top):
        return {}, {}, [], False                       # Moodle did not change it; your number stays
    if mine == "graded" and a["score"] is not None and not _same(a["score"], score):
        warn.append(f"Compass has {_fmt_g(a['score'])}"
                    + (f"/{_fmt_g(a['max_score'])}" if a["max_score"] is not None else "") + " now.")
        uncheck = last.get("score") is None or not _same(a["score"], last.get("score"))
    if mine in ("missed", "excused"):
        warn.append(f"Compass has this as {mine}.")
        uncheck = True
    fields = {"status": "graded", "score": score}
    if top is not None:
        fields["max_score"] = top
    return fields, seen, warn, uncheck


def _gone(snap: Snapshot, state: dict, by_id: dict, courses: dict) -> list[dict]:
    """Linked items Moodle no longer lists (shown, never deleted)."""
    out = []
    for key, known in state["items"].items():
        kind = key.split(":", 1)[0]
        a = by_id.get(known["assessment_id"])
        mid = known["moodle_course_id"]
        if a is None or kind not in ("assign", "quiz") or key in snap.items or a["status"] != "upcoming":
            continue
        if not snap.complete.get(mid, {}).get(kind):
            continue
        course = courses.get(a["course_id"])
        out.append({"key": key, "title": actions._named(course, a["title"])})
    return sorted(out, key=lambda g: g["title"])


def _totals(snap: Snapshot, state: dict, courses: dict) -> list[dict]:
    rows = []
    for mid, grade in sorted(snap.course_grades.items()):
        ids = snap.mapping.get(mid, {}).get("course_ids", [])
        if len(ids) != 1 or ids[0] not in courses:
            continue
        course = courses[ids[0]]
        last = _json((state["stored"].get(mid) or {}).get("last_seen"), {})
        mine = course["current_grade"]
        if (mine is not None and abs(mine - grade) < 0.01) or (last.get("grade") is not None
                                                                and abs(last["grade"] - grade) < 0.01):
            continue
        warn = ["Moodle's total counts work that isn't graded yet, so it can look low."]
        fields = {"course_id": course["id"], "current_grade": grade,
                  "moodle": {"key": None, "course": mid, "seen": {"grade": grade}, "warn": warn, "uncheck": True}}
        rows.append({"key": f"course:{mid}:total", "item": f"course:{mid}", "kind": "total", "group": "total",
                     "op": "set_course", "fields": fields, "name": course["code"], "course_code": course["code"],
                     "due": None})
    return rows


def count_rows(rows: list[dict]) -> dict:
    """Counts by kind: ``{new, link, changed, submitted, graded, total, all}``. A row that moves the date and renames
    counts once under ``changed``."""
    counts = {"new": 0, "link": 0, "changed": 0, "submitted": 0, "graded": 0, "total": 0}
    for r in rows:
        if r["kind"] == "add":
            counts["new"] += 1
        elif r["kind"] == "link":
            counts["link"] += 1
        elif r["kind"] == "change":
            counts["changed"] += 1
        elif r["kind"] == "total":
            counts["total"] += 1
        elif r["kind"] == "status":
            counts["graded" if r["fields"].get("status") == "graded" else "submitted"] += 1
    counts["all"] = len(rows)
    return counts


# --------------------------------------------------------------------------
# Runs: one row per check, in the background
# --------------------------------------------------------------------------

def default_client():
    token = moodle.stored_token()
    if not token:
        raise moodle.MoodleError("Moodle isn't connected. Connect it in Settings first.", "notconnected", 409)
    return moodle.Client(token)


def close_stale_runs(conn: sqlite3.Connection, now: datetime) -> int:
    """A check that was still 'running' when Compass stopped never finishes: close it."""
    cutoff = fmt_dt(now - timedelta(minutes=STALE_RUN_MINUTES))
    return conn.execute(
        "UPDATE moodle_runs SET status = 'error', finished_at = ?, errors = ? WHERE status = 'running' AND started_at < ?",
        (fmt_dt(now), json.dumps([{"function": "", "what": "", "message": "Compass was closed before this check finished."}]),
         cutoff)).rowcount


def start_run(conn: sqlite3.Connection, now: datetime) -> tuple[int, bool]:
    """(run id, created). A check that is already running is returned instead of starting a second one."""
    close_stale_runs(conn, now)
    running = conn.execute("SELECT id FROM moodle_runs WHERE status = 'running' ORDER BY id DESC LIMIT 1").fetchone()
    if running:
        return running[0], False
    cur = conn.execute("INSERT INTO moodle_runs (started_at, status, progress) VALUES (?, 'running', 'Starting')",
                       (fmt_dt(now),))
    conn.execute("DELETE FROM moodle_runs WHERE id NOT IN (SELECT id FROM moodle_runs ORDER BY id DESC LIMIT ?)",
                 (RUNS_KEEP,))
    return cur.lastrowid, True


def sync_once(conn: sqlite3.Connection, client, now: datetime, progress=None, tz=LOCAL_TZ,
              auto_add: bool = False) -> dict:
    """Fetch, diff and store the proposal. Returns ``{diff, proposal_id, errors}``.

    Applies nothing, except with ``auto_add`` (D14): then the brand new deadlines ``moodleauto`` allows are added
    first, through the same apply path (one log row, one Undo), and ``diff.auto`` says what was added. The rest is
    proposed exactly as before.
    """
    state = load_state(conn, now)
    open_keys, graded_keys = link_sets(state)

    def resolve(moodle_courses):
        with conn:
            return resolve_mapping(conn, now, moodle_courses, state["courses"])

    snap = fetch_snapshot(client, resolve=resolve, today=state["today"], open_keys=open_keys, graded_keys=graded_keys,
                          progress=progress, now=now, tz=tz)
    state = load_state(conn, now)                   # the mapping rows the check just saved
    diff = build_diff(snap, state, now)
    rows, auto, proposal_id = diff["rows"], None, None
    with conn:
        conn.execute("UPDATE assistant_log SET status = 'dismissed' WHERE kind = 'moodle' AND status = 'pending'")
        if auto_add:
            auto, rows = moodleauto.auto_add(conn, now, rows, set(state["items"]))
        past = [r for r in rows if r["kind"] == "add" and (r["due"] or "") < fmt_dt(now)] if hide_past(conn) else []
        if past:            # 19 Oct 2026: the review must not ask about new items whose date has passed
            rows = [r for r in rows if r not in past]
            diff["history"] += len(past)
        if rows:
            proposal_id = actions.create_proposal(
                conn, now, "moodle", "Check Moodle",
                [{"key": r["key"], "op": r["op"], "fields": r["fields"]} for r in rows], engine_name="moodle")
    meta = {
        "proposal_id": proposal_id, "checked_at": fmt_dt(now), "counts": count_rows(rows), "gone": diff["gone"],
        "notes": diff["notes"], "history": diff["history"], "other_section": snap.other_section,
        "undated": snap.undated, "hidden": snap.hidden, "calls": snap.calls,
        "mapping_needed": mapping_needed(conn), "auto": auto,
        "rows": [{k: r[k] for k in ("key", "item", "kind", "group", "op", "name", "course_code", "due")}
                 for r in rows],
    }
    return {"diff": meta, "proposal_id": proposal_id, "errors": snap.errors}


def finish_run(conn: sqlite3.Connection, now: datetime, run_id: int, status: str, diff=None, errors=None, text="") -> None:
    conn.execute("UPDATE moodle_runs SET status = ?, finished_at = ?, progress = ?, diff = ?, errors = ? WHERE id = ?",
                 (status, fmt_dt(now), text, json.dumps(diff) if diff is not None else None,
                  json.dumps(errors or []), run_id))
    conn.commit()


def error_entry(exc: moodle.MoodleError) -> dict:
    """What a failed run keeps: the safe message, and the code the daily check and the Today card read."""
    return {"function": "", "what": "", "message": exc.message, "code": exc.code}


def auto_enabled(conn: sqlite3.Connection) -> bool:
    """D14 is on unless ``meta.moodle_auto_add`` is "0" (no screen for it yet)."""
    return db.get_meta(conn, "moodle_auto_add") != "0"


def hide_past(conn: sqlite3.Connection) -> bool:
    """New Moodle items whose date has passed are left out of the review (counted as history) unless
    ``meta.moodle_hide_past`` is "0" (no screen for it; the older tests switch it off to read the real probe data)."""
    return db.get_meta(conn, "moodle_hide_past") != "0"


ANNOUNCE_META = "announce_last"         # {at, ok, posts, added, proposals}: when the forums were last read (D18)


def record_announcements(conn: sqlite3.Connection, now: datetime, result: dict) -> None:
    try:
        db.set_meta(conn, ANNOUNCE_META, json.dumps({"at": fmt_dt(now), "ok": not result.get("errors"),
                                                     "posts": result.get("posts", 0), "added": result.get("added", 0),
                                                     "proposals": result.get("proposals", 0)}))
        conn.commit()
    except sqlite3.Error:
        conn.rollback()


def read_announcements(conn: sqlite3.Connection, client, now: datetime) -> dict:
    """The Announcements forums of the followed courses (V3-DESIGN 4.1, D15), read after the main check and, D18, on
    their own every 2 hours (``moodledaily.announcements_tick``). A failure here never fails the check: it is reported
    in the run and the deadlines above stand. The time of the read is kept in ``meta.announce_last``."""
    try:
        out = announce.moodle_posts(conn, client, now)
        result = {"posts": out["posts"], "added": len(out["added"]), "proposals": out["proposals"], "errors": out["errors"]}
    except Exception as exc:
        conn.rollback()
        log.exception("Reading the announcements failed")
        result = {"posts": 0, "added": 0, "proposals": 0, "errors": [f"Announcements stopped unexpectedly ({type(exc).__name__})."]}
    record_announcements(conn, now, result)
    return result


def run_job(app, run_id: int) -> None:
    """The body of a check (runs in a background thread; it has its own connection)."""
    conn = app.connect()

    def progress(text: str) -> None:
        conn.execute("UPDATE moodle_runs SET progress = ? WHERE id = ?", (text, run_id))
        conn.commit()

    def finish(status: str, diff=None, errors=None, text="") -> None:
        finish_run(conn, app.now(), run_id, status, diff, errors, text)

    try:
        try:
            client = (getattr(app, "moodle_client", None) or default_client)()
            result = sync_once(conn, client, app.now(), progress, auto_add=auto_enabled(conn))
            result["diff"]["announcements"] = read_announcements(conn, client, app.now())
            finish("ok", result["diff"], result["errors"], "Done")
        except moodle.MoodleError as exc:
            conn.rollback()
            finish("error", None, [error_entry(exc)], exc.message)
        except Exception as exc:    # never leave a run "running" and never put a traceback in front of the user
            conn.rollback()
            log.exception("Moodle check failed")
            message = f"The check stopped unexpectedly ({type(exc).__name__}). Nothing was changed."
            finish("error", None, [{"function": "", "what": "", "message": message}], message)
    finally:
        conn.close()


def start_sync(app, background: bool = True) -> dict:
    """``POST /api/moodle/sync``: begin a check (or join the one that is running). Returns ``{run_id, started}``."""
    conn = app.connect()
    try:
        with conn:
            run_id, created = start_run(conn, app.now())
    finally:
        conn.close()
    if created:
        if background:
            threading.Thread(target=run_job, args=(app, run_id), daemon=True, name=f"moodle-check-{run_id}").start()
        else:
            run_job(app, run_id)
    return {"run_id": run_id, "started": created}


def auto_view(conn: sqlite3.Connection, auto: dict | None) -> dict | None:
    """What a check added by itself (D14), for ``GET /api/moodle/runs/<id>`` and the Today card:
    ``{log_id, count, items: [{assessment_id, title, course_code, type, due}], undo_available, undone, error}``.
    None when the check added nothing and nothing went wrong."""
    if not auto or not (auto.get("added") or auto.get("error")):
        return None
    out = {"log_id": auto.get("log_id"), "count": len(auto.get("added") or []), "items": auto.get("added") or [],
           "undo_available": False, "undone": False, "error": auto.get("error")}
    row = conn.execute("SELECT status, undo FROM assistant_log WHERE id = ?", (out["log_id"],)).fetchone()         if out["log_id"] else None
    if row:
        records = _json(row["undo"], []) if row["undo"] else []
        out["undone"] = row["status"] == "undone"
        out["undo_available"] = row["status"] == "applied" and any(not r.get("undone") for r in records)
    return out


def get_run(conn: sqlite3.Connection, now: datetime, run_id: int) -> dict:
    """``GET /api/moodle/runs/<id>``: progress while it runs, then the diff.

    ``diff.groups`` is ``[{id, title, rows: [{key, item, kind, op, name, course_code, summary, warnings, notes, error,
    checked, fields}]}]``; the rows are checked again against Compass as it is now. Once the proposal is applied or
    cancelled the rows are gone and ``proposal_status`` says why. ``auto`` says what the check added by itself (D14;
    see ``auto_view``).
    """
    row = conn.execute("SELECT * FROM moodle_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise db.NotFound(f"No Moodle check with id {run_id}")
    meta = _json(row["diff"], {}) if row["diff"] else None
    out = {"id": row["id"], "status": row["status"], "progress": row["progress"], "started_at": row["started_at"],
           "finished_at": row["finished_at"], "errors": _json(row["errors"], []), "proposal_id": None,
           "proposal_status": None, "diff": None, "auto": None}
    if meta is None:
        return out
    out["auto"] = auto_view(conn, meta.get("auto"))
    pid = meta.get("proposal_id")
    out["proposal_id"] = pid
    live: dict = {}
    if pid:
        status = conn.execute("SELECT status FROM assistant_log WHERE id = ?", (pid,)).fetchone()
        out["proposal_status"] = status[0] if status else None
        if out["proposal_status"] == "pending":
            live = {i["key"]: i for i in actions.proposal_items(conn, now, pid)}
    groups = []
    for gid, title in GROUPS:
        rows = []
        for r in meta["rows"]:
            if r["group"] != gid or r["key"] not in live:
                continue
            item = live[r["key"]]
            rows.append({**{k: r[k] for k in ("key", "item", "kind", "op", "name", "course_code", "due")},
                         "summary": item["summary"], "warnings": item["warnings"], "notes": item["notes"],
                         "error": item["error"], "checked": item["checked"], "fields": item["fields"]})
        if rows:
            groups.append({"id": gid, "title": title, "rows": rows})
    out["diff"] = {"checked_at": meta["checked_at"], "counts": meta["counts"], "groups": groups, "gone": meta["gone"],
                   "notes": meta["notes"], "history": meta["history"], "other_section": meta.get("other_section", 0),
                   "mapping_needed": meta["mapping_needed"]}
    return out


def apply_run(conn: sqlite3.Connection, now: datetime, run_id: int, keys) -> dict:
    """``POST /api/moodle/runs/<id>/apply {items: [keys]}``: apply the ticked rows through the shared path."""
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise db.ValidationError("items: must be a list of row keys")
    row = conn.execute("SELECT diff FROM moodle_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise db.NotFound(f"No Moodle check with id {run_id}")
    meta = _json(row["diff"], {}) if row["diff"] else {}
    if not meta.get("proposal_id"):
        raise actions.Conflict("That check found nothing to apply")
    return actions.apply_proposal(conn, now, meta["proposal_id"], [{"key": k, "checked": True} for k in keys])


def status_extra(conn: sqlite3.Connection, now: datetime) -> dict:
    """The parts of ``GET /api/moodle/status`` that come from sync: last check, last apply, what is waiting."""
    last = conn.execute("SELECT id, finished_at, diff FROM moodle_runs WHERE status = 'ok' ORDER BY id DESC LIMIT 1").fetchone()
    pending, last_check = {}, None
    if last:
        last_check = last["finished_at"]
        meta = _json(last["diff"], {}) if last["diff"] else {}
        pid = meta.get("proposal_id")
        if pid:
            state = conn.execute("SELECT status FROM assistant_log WHERE id = ?", (pid,)).fetchone()
            if state and state[0] == "pending":
                pending = {k: v for k, v in (meta.get("counts") or {}).items() if v}
    applied = conn.execute("SELECT MAX(applied_at) FROM assistant_log WHERE kind = 'moodle' AND applied_at IS NOT NULL").fetchone()
    return {"last_check": last_check, "last_apply": applied[0] if applied else None, "pending": pending,
            "mapping_needed": bool(mapping_needed(conn))}
