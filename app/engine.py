"""Compass engine: scoring, risk, free time, daily suggestions, rescheduling, stats.

Everything here is a pure function: data in, data out. ``now`` is always a parameter
(a naive local datetime) so results are reproducible with fixed dates.

``data`` is a plain dict of already-decoded rows (see ``db.load_data``)::

    {"settings": {...}, "courses": [...], "events": [...], "attendance": [...],
     "assessments": [...], "tasks": [...], "day_plans": {"YYYY-MM-DD": {...}},
     "focus_sessions": [...], "decisions": [...], "people": [...]}

Day-of-week numbering: 0 = Sunday ... 6 = Saturday.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time, timedelta

from app import prayer as pr
from app import recurrence as rc
from app.recurrence import fmt_date, fmt_dt, parse_date, parse_dt, parse_hm

# --------------------------------------------------------------------------
# Constants and defaults
# --------------------------------------------------------------------------

#: Container kinds (``courses.kind``): taken as a student, taught, or plain work (no end expected for an area).
STUDY_KINDS = ("lecture", "lab")
TEACHING_KINDS = ("teaching",)
WORK_KINDS = ("project", "area")


def is_study(course: dict) -> bool:
    """True for a container the user takes; only these have absences, risk, grades and study planning."""
    return (course.get("kind") or "lecture") in STUDY_KINDS


DEFAULT_SETTINGS = {
    "wake_time": "07:30",
    "sleep_time": "23:30",
    "buffer_min": 15,
    "max_planned_ratio": 0.6,
    "block_min": 25,
    "block_max": 50,
    "meals": [
        {"name": "Lunch", "start": "13:30", "end": "14:15"},
        {"name": "Dinner", "start": "20:00", "end": "20:45"},
    ],
    "prayer_blocks": False,
    "prayer_auto": True,
    "prayer_block_min": 30,
    "prayer_times": [],
    # --- prayer location: no default location, so nothing is calculated until one is chosen
    "prayer_city": "",
    "prayer_lat": None,
    "prayer_lon": None,
    "prayer_method": "mwl",
    "prayer_asr": "standard",
    # --- end prayer location
    "week_start": 1,                        # 0 = Sunday, 1 = Monday, 6 = Saturday: the first day of the week
    "class_days": [1, 2, 3, 4, 5],          # 0 = Sunday ... 6 = Saturday: Monday to Friday
    "term_end": "",                         # empty = not set; recurring events then run until their own end date
    "weekly_targets": {
        "academic_blocks": [5, 8],
        "club_blocks": [0, 0],             # club, career: no target until the user sets one
        "skill_sessions": [0, 0],           # the weekly skill habit (settings.career.habit)
        "planning_min": 15,
    },
    "reminder_leads": {
        "exam": [4320, 1440, 120],
        "quiz": [1440, 120],
        "assignment": [2880, 720, 120],
        "lecture": [15],
        "default": [60],
    },
    "review_day": 0,                        # Sunday
    "allowed_roots": [],
    "onboarding": {},
    "theme": "auto",
}

CATEGORY_WEIGHT = {
    "academic": 1.0,
    "research": 0.8,
    "club": 0.65,
    "personal": 0.6,
    "competition": 0.5,
    "career": 0.35,
    "opportunity": 0.2,
}
RISK_MULT = {"critical": 1.5, "high": 1.3, "medium": 1.1, "low": 1.0, "unknown": 1.0}
RISK_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1, "unknown": 0}

OPEN_STATUSES = ("todo", "doing")
LANES = ("academic", "commitment", "optional")
LANE_CATEGORIES = {
    "academic": ("academic",),
    "commitment": ("research", "club"),
    "optional": ("career", "competition", "personal", "opportunity"),
}
MAX_PRIORITIES_PER_DAY = 3
#: Weekly-target nudge: from this day of the week (3 = Wednesday) a category whose
#: blocks are below their weekly range gets a reason and a small score boost.
NUDGE_FROM_DOW = 3
NUDGE_BOOST = 1.1
NUDGE_TARGETS = (("academic", "academic_blocks", "academic"), ("club", "club_blocks", "club"))
MAX_BLOCKS_PER_TASK = 3
RESCHEDULE_HORIZON_DAYS = 45
RETHINK_AFTER = 3
HEAVY_CAPACITY_MIN = 120
EXAM_DEFAULT_MIN = 120          # how long an exam lasts when its duration_min is empty
OPTIONAL_PAUSED_TEXT = "Today is demanding. Optional work is paused."


def setting(settings: dict, key: str):
    """Setting value with the built-in default as a fallback."""
    if settings and key in settings:
        return settings[key]
    return DEFAULT_SETTINGS[key]


def week_start_of(settings: dict) -> int:
    """The ``week_start`` setting as 0 (Sunday), 1 (Monday) or 6 (Saturday)."""
    value = setting(settings, "week_start")
    return value if value in (1, 6) else 0


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _is_open(task: dict) -> bool:
    return task.get("status") in OPEN_STATUSES


def _due_of(obj: dict) -> datetime | None:
    value = obj.get("due")
    if not value:
        return None
    try:
        return parse_dt(value)
    except ValueError:
        return None


def _hours_between(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds() / 3600.0


def _minutes(delta: timedelta) -> int:
    return int(delta.total_seconds() // 60)


def _clamp(value, low, high):
    return max(low, min(high, value))


def _by_id(rows) -> dict:
    return {r["id"]: r for r in rows}


def _course_code(ctx: dict, course_id) -> str | None:
    course = (ctx or {}).get("courses", {}).get(course_id)
    return course["code"] if course else None


def _date_in(value, start: date, end: date) -> bool:
    if not value:
        return False
    try:
        return start <= parse_date(value) <= end
    except ValueError:
        return False


# --------------------------------------------------------------------------
# Course risk
# --------------------------------------------------------------------------

def is_occurrence(event: dict, day: str, term_end=None) -> bool:
    """True if ``event`` really occurs (starts) on the date ``day`` (``YYYY-MM-DD``)."""
    try:
        d = parse_date(day)
    except ValueError:
        return False
    return rc.find_occurrence(event, d, term_end) is not None


def absence_count(course: dict, events: list, attendance: list, term_end=None) -> int:
    """Baseline absences plus ``absent`` attendance rows for the course's required events.

    Only required events count (an optional session never costs an absence), and only
    rows on a date that is still a real occurrence: if a class is moved to other days or
    ends earlier, absences logged on dates it no longer meets do not count (the rows are
    kept, so moving the class back restores them).
    """
    required = {e["id"]: e for e in events
                if e.get("course_id") == course["id"] and e.get("required")}
    seen: dict = {}
    logged = 0
    for a in attendance:
        event = required.get(a.get("event_id"))
        if event is None or a.get("status") != "absent":
            continue
        key = (a["event_id"], a.get("date"))
        if key not in seen:
            seen[key] = is_occurrence(event, a.get("date"), term_end)
        if seen[key]:
            logged += 1
    return int(course.get("absences_baseline") or 0) + logged


def _when_phrase(hours: float, days: int) -> str:
    """``days`` counts calendar days, as the countdown chips do, so both read the same at any time of day."""
    if hours < 1:
        return "within the hour"
    if hours < 48:
        return f"in {round(hours)} h"
    return f"in {days} days"


def exam_end(assessment: dict) -> datetime | None:
    """When an assessment is over. An exam (``EXAM_TYPES``) starts at ``due`` and lasts ``duration_min`` minutes,
    ``EXAM_DEFAULT_MIN`` when none is set; for anything else ``due`` is the deadline itself. An exam stored with only a
    date (23:59) and no length has no known start, so nothing is added to it."""
    due = _due_of(assessment)
    if due is None or assessment.get("type") not in EXAM_TYPES:
        return due
    minutes = assessment.get("duration_min")
    if not minutes:
        if (due.hour, due.minute) == (23, 59):
            return due
        minutes = EXAM_DEFAULT_MIN
    return due + timedelta(minutes=int(minutes))


def in_progress(assessment: dict, now: datetime) -> bool:
    """An upcoming exam that has started and not ended. Never a postponed one (D18): its date is to come."""
    due = _due_of(assessment)
    if due is None or assessment.get("status") != "upcoming" or assessment.get("postponed"):
        return False
    end = exam_end(assessment)
    return end > due and due <= now <= end


def _archived_ids(data: dict) -> set:
    return {c["id"] for c in data.get("courses", []) if c.get("archived")}


def _shown_occurrences(occs: list[dict], data: dict, since: datetime | None = None) -> list[dict]:
    """An archived course's classes are hidden from ``since`` on; earlier ones stay, they carry the attendance record.
    Without ``since`` all of them are left out."""
    archived = _archived_ids(data)
    return [o for o in occs if o.get("course_id") not in archived
            or (since is not None and parse_dt(o["start"]) < since)]


def _non_study_ids(data: dict) -> set:
    """Containers the user teaches or works on: their dates show, but no risk, overdue or attendance."""
    return {c["id"] for c in data.get("courses", []) if not is_study(c)}


def course_risk(course: dict, absences: int, assessments: list, now: datetime) -> dict:
    """Risk level for one course with the reasons behind it.

    critical: absences at the limit, a missed assessment with unconfirmed recovery,
              or standing critical.
    high:     absences >= min(75% of the limit, limit - 1) (limit >= 2), an attendance warning,
              standing at_risk, an assessment worth >= 10% due within 72 h, or an
              assessment still marked upcoming whose due date has passed.
    medium:   absences >= 50% of the limit, an assessment due within 7 days, or
              standing ok with a note.
    low:      standing good (or nothing worrying in the data entered).
    unknown:  nothing entered yet for this course ("needs audit").
    """
    critical: list[str] = []
    high: list[str] = []
    medium: list[str] = []

    limit = course.get("absence_limit")
    if limit is not None:
        if limit == 0:
            if absences:
                critical.append(f"Absences over the limit ({absences}/0)")
        elif absences >= limit:
            critical.append(f"Absences at the limit ({absences}/{limit})")
        else:
            used = f"{absences} of {limit} absences used ({limit - absences} left)"
            if limit >= 2 and absences >= min(0.75 * limit, limit - 1):
                high.append(used)
            elif absences >= 0.5 * limit:
                medium.append(used)

    standing = course.get("standing") or "unknown"
    if standing == "critical":
        critical.append("Standing is critical")
    elif standing == "at_risk":
        high.append("Standing is at risk")

    dn = int(course.get("dn_warnings") or 0)
    if dn >= 1:
        high.append(f"{dn} attendance warning" + ("s" if dn != 1 else ""))

    high_window = now + timedelta(hours=72)
    week_window = now + timedelta(days=7)
    for a in assessments:
        status = a.get("status")
        if status == "upcoming" and a.get("postponed"):
            continue                                # D18: its old date is not when it happens
        title = a.get("title") or "assessment"
        due = _due_of(a)
        if status == "missed":
            recoverable = a.get("recoverable") or "unknown"
            if recoverable in ("unknown", "pending"):
                state = "recovery not confirmed" if recoverable == "unknown" else "recovery pending"
                critical.append(f"Missed: {title} ({state})")
            elif recoverable == "no":
                medium.append(f"Missed: {title} (not recoverable)")
        elif in_progress(a, now):
            weight = a.get("weight")
            if weight is not None and weight >= 10:
                high.append(f"{title} is in progress ({weight:g}% of grade)")
            else:
                medium.append(f"{title} is in progress")
        elif status == "upcoming" and due is not None and due >= now:
            weight = a.get("weight")
            if due <= high_window and weight is not None and weight >= 10:
                high.append(f"{title} due {_when_phrase(_hours_between(due, now), (due.date() - now.date()).days)} ({weight:g}% of grade)")
            elif due <= week_window:
                medium.append(f"{title} due {_when_phrase(_hours_between(due, now), (due.date() - now.date()).days)}")
        elif status == "upcoming" and due is not None:
            high.append(f"{title} is past due: mark it submitted or missed")

    if standing == "ok" and (course.get("standing_note") or "").strip():
        note = course["standing_note"].strip()
        medium.append("Standing OK with a note: " + (note if len(note) <= 60 else note[:57] + "..."))

    reasons = critical + high + medium
    if critical:
        level = "critical"
    elif high:
        level = "high"
    elif medium:
        level = "medium"
    else:
        has_data = bool(
            assessments or course.get("current_grade") is not None or absences
            or course.get("absence_limit") is not None
            or course.get("absences_baseline") is not None
        )
        if standing in ("good", "ok"):
            level, reasons = "low", [f"Standing is {standing}, nothing close"]
        elif has_data:
            level, reasons = "low", ["No warning signs in what has been entered"]
        else:
            level, reasons = "unknown", ["Needs audit: nothing entered yet"]
    return {"level": level, "reasons": reasons}


def build_context(data: dict, now: datetime) -> dict:
    """Shared lookups for scoring: courses by id and the risk of each study course."""
    courses = _by_id(data.get("courses", []))
    risk = {}
    assessments_by_course: dict = {}
    for a in data.get("assessments", []):
        assessments_by_course.setdefault(a.get("course_id"), []).append(a)
    for cid, course in courses.items():
        if not is_study(course):
            continue
        absences = absence_count(course, data.get("events", []), data.get("attendance", []),
                                 setting(data.get("settings", {}), "term_end"))
        risk[cid] = course_risk(course, absences, assessments_by_course.get(cid, []), now)
        risk[cid]["absences"] = absences
    return {"courses": courses, "risk": risk, "nudges": weekly_nudges(data, now),
            "today": logical_date(now, data.get("settings", {}))}


def weekly_nudges(data: dict, now: datetime) -> dict[str, str]:
    """Category -> reason for the weekly targets still below range late in the week
    (``NUDGE_FROM_DOW`` onwards). Ranges, not quotas: a nudge only reorders, it never
    adds a priority or planned time."""
    settings = data.get("settings", {})
    today = logical_date(now, settings)
    wstart = week_start_of(settings)
    if (rc.dow(today) - wstart) % 7 < NUDGE_FROM_DOW:     # the fourth day of the week onwards
        return {}
    targets = week_stats(rc.week_start(today, wstart), data, now)["targets"]
    out = {}
    for category, key, label in NUDGE_TARGETS:
        t = targets.get(key)
        if not t or t["state"] != "below":
            continue
        low, high = t["target"][0], t["target"][-1]
        span = f"{low}" if low == high else f"{low}-{high}"
        out[category] = f"Weekly target: {t['count']} of {span} {label} blocks so far"
    return out


def risk_table(data: dict, now: datetime, ctx: dict | None = None) -> list[dict]:
    """One row per non-archived course, most urgent first (``GET /api/risk``)."""
    ctx = ctx or build_context(data, now)
    rows = []
    for course in sorted(data.get("courses", []), key=lambda c: (c.get("code") or "", c["id"])):
        if course.get("archived") or not is_study(course):
            continue
        risk = ctx["risk"][course["id"]]
        mine = [a for a in data.get("assessments", []) if a.get("course_id") == course["id"]]
        upcoming = sorted(
            (a for a in mine if a.get("status") == "upcoming"
             and _due_of(a) is not None and (_due_of(a) >= now or in_progress(a, now))),
            key=lambda a: _due_of(a))
        next_due = None
        if upcoming:
            a = upcoming[0]
            next_due = {"assessment_id": a["id"], "title": a["title"], "type": a.get("type"),
                        "due": a["due"], "weight": a.get("weight"), "duration_min": a.get("duration_min")}
        missed = [{"assessment_id": a["id"], "title": a["title"], "due": a["due"],
                   "recoverable": a.get("recoverable"), "recovery_action": a.get("recovery_action")}
                  for a in mine if a.get("status") == "missed"]
        rows.append({
            "course_id": course["id"],
            "code": course.get("code"),
            "title": course.get("title"),
            "kind": course.get("kind"),
            "color": course.get("color"),
            "level": risk["level"],
            "reasons": risk["reasons"],
            "absences": risk["absences"],
            "absence_limit": course.get("absence_limit"),
            "dn_warnings": course.get("dn_warnings") or 0,
            "standing": course.get("standing"),
            "standing_note": course.get("standing_note"),
            "current_grade": course.get("current_grade"),
            "next_due": next_due,
            "missed": missed,
        })
    rows.sort(key=lambda r: (-RISK_ORDER[r["level"]], r["code"] or "", r["course_id"]))
    return rows


# --------------------------------------------------------------------------
# Task scoring
# --------------------------------------------------------------------------

def urgency(hours: float | None) -> float:
    """Urgency 0..1 from hours until due (None = no due date)."""
    if hours is None:
        return 0.25
    if hours <= 0:
        return 1.0
    if hours <= 24:
        return 0.95
    if hours <= 72:
        return 0.8
    if hours <= 24 * 7:
        return 0.55
    if hours <= 24 * 14:
        return 0.35
    return 0.2


def _due_reason(hours: float | None, days: int | None) -> str:
    if hours is None:
        return "No due date"
    if hours <= 0:
        return "Overdue"
    return "Due " + _when_phrase(hours, days)


_CONSEQUENCE_REASON = {
    5: "Threatens passing or eligibility",
    4: "Graded work",
    3: "Promised to someone",
    1: "Nice to have",
}


def score_task(task: dict, now: datetime, ctx: dict | None = None) -> tuple[float, list[str]]:
    """Priority score (higher = do sooner) and the reasons behind it.

    score = 100 * category_weight * (0.45 * consequence/5 + 0.55 * urgency)
            * course_risk_multiplier * (0.6 if optional)
            * (1.1 if the category is behind its weekly target, see ``weekly_nudges``)
    """
    ctx = ctx or {}
    category = task.get("category") or "personal"
    weight = CATEGORY_WEIGHT.get(category, 0.5)
    consequence = _clamp(int(task.get("consequence") or 2), 1, 5)
    due = _due_of(task)
    hours = _hours_between(due, now) if due is not None else None
    today = ctx.get("today") or now.date()
    reasons = [_due_reason(hours, (due.date() - today).days if due is not None else None)]

    cons_reason = _CONSEQUENCE_REASON.get(consequence)
    if consequence == 4 or (task.get("assessment_id") and consequence < 4):
        cons_reason = "Graded work"
    if cons_reason:
        reasons.append(cons_reason)

    mult = 1.0
    course_id = task.get("course_id")
    risk = ctx.get("risk", {}).get(course_id) if course_id is not None else None
    if risk:
        mult = RISK_MULT.get(risk["level"], 1.0)
        code = _course_code(ctx, course_id) or "course"
        if risk["level"] in ("critical", "high"):
            reasons.append(f"Course at risk: {code}")
        elif risk["level"] == "medium":
            reasons.append(f"Course to watch: {code}")

    if category == "research":
        reasons.append("Research commitment")
    elif category == "club":
        reasons.append("Club commitment")

    nudge = ctx.get("nudges", {}).get(category)
    if nudge and not task.get("optional"):
        mult *= NUDGE_BOOST
        reasons.append(nudge)

    optional_factor = 0.6 if task.get("optional") else 1.0
    if task.get("optional"):
        reasons.append("Optional")

    score = 100 * weight * (0.45 * consequence / 5 + 0.55 * urgency(hours)) * mult * optional_factor
    return round(score, 1), reasons


def _scored(task: dict, now: datetime, ctx: dict) -> dict:
    score, reasons = score_task(task, now, ctx)
    return {"task": task, "score": score, "reasons": reasons,
            "course_code": _course_code(ctx, task.get("course_id"))}


def _rank_key(item: dict):
    t = item["task"]
    return (-item["score"], t.get("due") or "9999", t["id"])


# --------------------------------------------------------------------------
# Free time
# --------------------------------------------------------------------------

def day_window(day: date, settings: dict) -> tuple[datetime, datetime]:
    """Waking window for ``day``. A sleep time at or before wake time is after midnight
    and belongs to the same day."""
    start = datetime.combine(day, parse_hm(setting(settings, "wake_time")))
    end = datetime.combine(day, parse_hm(setting(settings, "sleep_time")))
    if end <= start:
        end += timedelta(days=1)
    return start, end


# --------------------------------------------------------------------------
# Logical day (the day rolls over at sleep time, not at midnight)
# --------------------------------------------------------------------------

def rollover_time(settings: dict) -> time:
    """Clock time at which a new logical day starts: the sleep time when it is after
    midnight (at or before wake time, as in ``day_window``), else midnight."""
    try:
        sleep = parse_hm(setting(settings, "sleep_time"))
        wake = parse_hm(setting(settings, "wake_time"))
    except (TypeError, ValueError):
        return time.min
    return sleep if sleep <= wake else time.min


def logical_date(moment: datetime, settings: dict) -> date:
    """The day ``moment`` belongs to. With sleep at 00:30, 00:10 on the 17th is still
    the 16th. Mirrors ``logicalToday`` in web/js/dates.js."""
    if moment.time() < rollover_time(settings):
        return moment.date() - timedelta(days=1)
    return moment.date()


def logical_day_start(day: date, settings: dict) -> datetime:
    """First moment of logical ``day``; the day ends where the next one starts."""
    return datetime.combine(day, rollover_time(settings))


def _logical_in(value, start: date, end: date, settings: dict) -> bool:
    """``_date_in`` for a datetime string, judged by its logical day (a bare date is
    taken as that day)."""
    if not value:
        return False
    if isinstance(value, str) and len(value.strip()) == 10:
        return _date_in(value, start, end)
    try:
        moment = parse_dt(value)
    except ValueError:
        return False
    return start <= logical_date(moment, settings) <= end


def _merge(intervals: list) -> list:
    merged: list = []
    for s, e in sorted(intervals):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return merged


ALL_DAY_BLOCKING_KINDS = ("event", "personal", "work", "course")


def all_day_blockers(day: date, occurrences: list) -> list[dict]:
    """Confirmed all-day occurrences that cover ``day`` and use up the whole day
    (kind event, personal, work or course; tentative ones and lectures never do)."""
    out = []
    for occ in occurrences:
        if not occ.get("all_day") or not occ.get("confirmed", 1):
            continue
        if occ.get("kind") not in ALL_DAY_BLOCKING_KINDS:
            continue
        try:
            s, e = parse_dt(occ["start"]), parse_dt(occ["end"])
        except (KeyError, ValueError):
            continue
        last = e.date()
        if e > s and e.time() == time.min:      # an end at midnight is exclusive
            last -= timedelta(days=1)
        if s.date() <= day <= max(last, s.date()):
            out.append(occ)
    return out


JUMUAH_MIN = 60


def prayer_location(settings: dict):
    """``(lat, lon)`` of the prayer location in ``settings``, or None when none is set."""
    lat, lon = setting(settings, "prayer_lat"), setting(settings, "prayer_lon")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and not isinstance(lat, bool):
        return float(lat), float(lon)
    return None


def prayer_blocks(day: date, settings: dict) -> list[dict]:
    """Prayer blocks for ``day`` when ``prayer_blocks`` is on: the five prayers for the chosen
    location (``prayer_auto``, needs ``prayer_lat``/``prayer_lon``), each from the adhan for
    ``prayer_block_min`` minutes (Friday Dhuhr is Jumu'ah, at least an hour), plus any extra
    ``prayer_times`` entered by hand.
    ``{name, start, end, auto}``; times are ISO datetimes."""
    if not setting(settings, "prayer_blocks"):
        return []
    out = []
    location = prayer_location(settings)
    if setting(settings, "prayer_auto") and location is not None:
        minutes = int(setting(settings, "prayer_block_min"))
        adhan = pr.times_for(day, location, setting(settings, "prayer_method"), setting(settings, "prayer_asr"))
        for name in pr.PRAYERS:
            start = adhan[name]
            length = minutes
            if name == "Dhuhr" and rc.dow(day) == 5:
                name, length = "Jumu'ah", max(minutes, JUMUAH_MIN)
            out.append({"name": name, "start": fmt_dt(start),
                        "end": fmt_dt(start + timedelta(minutes=length)), "auto": True})
    for block in setting(settings, "prayer_times") or []:
        try:
            s = datetime.combine(day, parse_hm(block["start"]))
            e = datetime.combine(day, parse_hm(block["end"]))
        except (KeyError, ValueError):
            continue
        if e <= s:
            e += timedelta(days=1)
        out.append({"name": block.get("name") or "Prayer", "start": fmt_dt(s), "end": fmt_dt(e), "auto": False})
    out.sort(key=lambda p: p["start"])
    return out


def free_slots(day: date, occurrences: list, settings: dict) -> list[tuple[datetime, datetime]]:
    """Free (start, end) intervals of ``day``.

    The window runs from wake to sleep time. Confirmed timed occurrences, meals and
    hand-entered prayer times are removed, each padded by ``buffer_min``; calculated
    prayer blocks (``prayer_blocks``) are removed as they are, since their length
    already includes getting there. A confirmed
    all-day event of kind event/personal/work/course removes the whole day. Tentative
    events and other all-day entries do not take capacity. Slots shorter than
    ``block_min`` are dropped.
    """
    if all_day_blockers(day, occurrences):
        return []
    win_start, win_end = day_window(day, settings)
    buffer = timedelta(minutes=int(setting(settings, "buffer_min")))
    block_min = int(setting(settings, "block_min"))

    busy = [(parse_dt(p["start"]), parse_dt(p["end"])) for p in prayer_blocks(day, settings)
            if p.get("auto")]
    for occ in occurrences:
        if not occ.get("confirmed", 1) or occ.get("all_day"):
            continue
        try:
            s, e = parse_dt(occ["start"]), parse_dt(occ["end"])
        except (KeyError, ValueError):
            continue
        busy.append((s - buffer, e + buffer))

    fixed_blocks = list(setting(settings, "meals") or [])
    if setting(settings, "prayer_blocks"):
        fixed_blocks += list(setting(settings, "prayer_times") or [])
    for block in fixed_blocks:
        try:
            s = datetime.combine(day, parse_hm(block["start"]))
            e = datetime.combine(day, parse_hm(block["end"]))
        except (KeyError, ValueError):
            continue
        if e <= s:
            e += timedelta(days=1)
        busy.append((s - buffer, e + buffer))

    slots = []
    cursor = win_start
    for s, e in _merge([b for b in busy if b[1] > win_start and b[0] < win_end]):
        if s > cursor:
            slots.append((cursor, min(s, win_end)))
        cursor = max(cursor, e)
    if cursor < win_end:
        slots.append((cursor, win_end))
    return [(s, e) for s, e in slots if _minutes(e - s) >= block_min]


def day_capacity(day: date, data: dict) -> tuple[int, int]:
    """(free_min, capacity_min) for a date, using the stored events and settings."""
    settings = data.get("settings", {})
    occs = rc.expand_events(data.get("events", []), day - timedelta(days=1),
                            day + timedelta(days=1), setting(settings, "term_end"))
    occs = _shown_occurrences(occs, data)
    free = sum(_minutes(e - s) for s, e in free_slots(day, occs, settings))
    return free, int(free * float(setting(settings, "max_planned_ratio")))


# --------------------------------------------------------------------------
# Blocks
# --------------------------------------------------------------------------

def split_minutes(total: int, block_min: int, block_max: int) -> tuple[int, int]:
    """(number of blocks, block size) for a task of ``total`` minutes in one day.

    Blocks are even, between block_min and block_max, at most MAX_BLOCKS_PER_TASK per day.
    """
    total = max(int(total), block_min)
    parts = min(math.ceil(total / block_max), MAX_BLOCKS_PER_TASK)
    total = min(total, parts * block_max)
    size = math.ceil(total / parts / 5) * 5
    return parts, _clamp(size, block_min, block_max)


def place_blocks(picks: list[dict], slots: list[tuple[datetime, datetime]],
                 settings: dict, capacity_min: int) -> list[dict]:
    """Place the picked tasks into free slots, earliest slots first, in the order given.

    ``picks`` items: ``{"task": ..., "lane": ..., "minutes": optional override}``.
    Each block is block_min..block_max long, a buffer separates blocks, and the total
    never exceeds ``capacity_min``.
    """
    block_min = int(setting(settings, "block_min"))
    block_max = int(setting(settings, "block_max"))
    buffer = timedelta(minutes=int(setting(settings, "buffer_min")))
    open_slots = [[s, e] for s, e in slots]
    cap_left = capacity_min
    blocks: list[dict] = []

    for pick in picks:
        task = pick["task"]
        total = pick.get("minutes") or task.get("estimate_min") or block_min
        parts, size = split_minutes(total, block_min, block_max)
        for part in range(1, parts + 1):
            if cap_left < block_min:
                break
            want = min(size, cap_left)
            placed = False
            for slot in open_slots:
                room = _minutes(slot[1] - slot[0])
                duration = min(want, room)
                if duration < block_min:
                    continue
                start, end = slot[0], slot[0] + timedelta(minutes=duration)
                blocks.append({
                    "start": fmt_dt(start), "end": fmt_dt(end),
                    "task_id": task["id"], "label": task.get("title"),
                    "lane": pick.get("lane"), "category": task.get("category"),
                    "minutes": duration, "part": part, "parts": parts,
                })
                slot[0] = end + buffer
                cap_left -= duration
                placed = True
                break
            if not placed:
                break
    return blocks


# --------------------------------------------------------------------------
# Day suggestions
# --------------------------------------------------------------------------

def _decorate_occurrence(occ: dict, ctx: dict, att_map: dict) -> dict:
    out = dict(occ)
    out["course_code"] = _course_code(ctx, occ.get("course_id"))
    course = ctx.get("courses", {}).get(occ.get("course_id"))
    out["color"] = course.get("color") if course else None
    out["attendance"] = att_map.get((occ.get("event_id"), occ.get("date")))
    return out


def _eligible_tasks(tasks: list, day: date) -> list:
    out = []
    for t in tasks:
        if not _is_open(t):
            continue
        planned = t.get("planned_date")
        if planned and planned > fmt_date(day):
            continue
        out.append(t)
    return out


def _lane_of(task: dict) -> str | None:
    for lane, cats in LANE_CATEGORIES.items():
        if task.get("category") in cats:
            return lane
    return None


def _ranked_lanes(tasks: list, now: datetime, ctx: dict) -> dict[str, list]:
    lanes: dict[str, list] = {lane: [] for lane in LANES}
    for t in tasks:
        lane = _lane_of(t)
        if lane:
            lanes[lane].append(_scored(t, now, ctx))
    for items in lanes.values():
        items.sort(key=_rank_key)
    return lanes


def _ceil_to_5(dt: datetime) -> datetime:
    extra = (-dt.minute) % 5
    return dt.replace(second=0, microsecond=0) + timedelta(minutes=extra)


def suggest_day(day: date, now: datetime, data: dict, ctx: dict | None = None) -> dict:
    """Everything Today needs for one date (see SPEC section 5).

    Keys: date, fixed, free_slots, free_min, capacity_min, load, suggestions, picks,
    optional_paused, mode, mvd_suggested, mvd, overdue, blocks, wrap.
    """
    settings = data.get("settings", {})
    ctx = ctx or build_context(data, now)
    day_s = fmt_date(day)
    today = logical_date(now, settings)
    block_min = int(setting(settings, "block_min"))

    every = rc.expand_events(data.get("events", []), day - timedelta(days=1),
                             day + timedelta(days=1), setting(settings, "term_end"), include_skipped=True)
    every = _shown_occurrences(every, data, now)
    occs = [o for o in every if not o.get("skipped")]            # a skipped day takes no time and counts for nothing
    att_map = {(a["event_id"], a["date"]): a["status"] for a in data.get("attendance", [])}
    fixed = [_decorate_occurrence(o, ctx, att_map) for o in every if o["start"][:10] == day_s]

    slots = free_slots(day, occs, settings)
    free_min = sum(_minutes(e - s) for s, e in slots)
    capacity_min = int(free_min * float(setting(settings, "max_planned_ratio")))

    plan = (data.get("day_plans") or {}).get(day_s)
    mode = (plan or {}).get("mode") or "normal"
    tasks_by_id = _by_id(data.get("tasks", []))

    # ---- load ---------------------------------------------------------
    ref = now if day == today else logical_day_start(day, settings)
    archived = _archived_ids(data)
    live = [a for a in data.get("assessments", []) if a.get("course_id") not in archived]
    running = [a for a in data.get("assessments", []) if in_progress(a, now)]
    heavy_reasons: list[str] = [f"{a['title']} in progress" for a in live if day == today and in_progress(a, now)]
    soon = []
    for a in live:
        due = _due_of(a)
        if (a.get("status") == "upcoming" and not a.get("postponed")
                and due is not None and ref <= due <= ref + timedelta(hours=48)):
            soon.append(a)
    for a in sorted(soon, key=_due_of):
        heavy_reasons.append(f"{a['title']} due {_when_phrase(_hours_between(_due_of(a), ref), (_due_of(a).date() - day).days)}")
    for cid, risk in sorted(ctx["risk"].items()):
        course = ctx["courses"][cid]
        if risk["level"] == "critical" and not course.get("archived"):
            heavy_reasons.append(f"Course at critical risk: {course['code']}")
    blockers = all_day_blockers(day, occs)
    heavy_reasons[:0] = [f"All-day: {o['title']}" for o in blockers]
    if not blockers and capacity_min < HEAVY_CAPACITY_MIN:
        heavy_reasons.append(f"Only {capacity_min} min of planned capacity today")

    if heavy_reasons:
        load = {"level": "heavy", "reasons": heavy_reasons}
    else:
        near72 = any(
            a.get("status") == "upcoming" and not a.get("postponed") and _due_of(a) is not None
            and ref <= _due_of(a) <= ref + timedelta(hours=72)
            for a in live)
        any_high = any(r["level"] == "high" for r in ctx["risk"].values())
        if capacity_min >= 240 and not near72 and not any_high:
            load = {"level": "light", "reasons": ["Plenty of free time and nothing urgent close by"]}
        else:
            load = {"level": "normal", "reasons": []}

    # ---- suggestions ---------------------------------------------------
    # Left out of suggestions and the overdue list (pins still show): prep for assessments in
    # "Not marked yet" (that card is the one place to settle them) or of an exam in progress, prep for a postponed exam
    # whose old date has passed (D18: there is no date to be late for), and archived courses.
    awaiting = {a["assessment_id"] for a in past_due_assessments(now, data, ctx)}
    awaiting |= {a["id"] for a in running}
    awaiting |= {a["id"] for a in data.get("assessments", [])
                 if a.get("status") == "upcoming" and a.get("postponed") and (_due_of(a) or now) < now}
    offered = [t for t in data.get("tasks", [])
               if t.get("assessment_id") not in awaiting and t.get("course_id") not in archived]
    eligible = _eligible_tasks(offered, day)
    lanes = _ranked_lanes(eligible, now, ctx)

    pinned_optional = bool(plan and plan.get("optional_task_id"))
    optional_paused = None
    if load["level"] == "heavy" and not pinned_optional:
        optional_paused = OPTIONAL_PAUSED_TEXT
        lanes["optional"] = [i for i in lanes["optional"] if not i["task"].get("optional")]

    suggestions = {lane: lanes[lane][:MAX_PRIORITIES_PER_DAY] for lane in LANES}

    # ---- picks (pinned in the day plan, else the top suggestion) ----------
    picks: dict[str, dict | None] = {}
    for lane in LANES:
        pin_id = (plan or {}).get(f"{lane}_task_id")
        pinned = tasks_by_id.get(pin_id) if pin_id else None
        if pinned is not None and pinned.get("status") != "dropped":
            item = _scored(pinned, now, ctx)
            item.update(pinned=True, done=pinned.get("status") == "done")
            picks[lane] = item
        elif lanes[lane]:
            item = dict(lanes[lane][0])
            item.update(pinned=False, done=False)
            picks[lane] = item
        else:
            picks[lane] = None

    # ---- overdue -------------------------------------------------------
    overdue = []
    for t in eligible:
        due = _due_of(t)
        if due is not None and due < now:
            item = _scored(t, now, ctx)
            item["hours_overdue"] = round(_hours_between(now, due), 1)
            overdue.append(item)
    overdue.sort(key=lambda i: (i["task"].get("due") or "", i["task"]["id"]))

    # ---- minimum viable day ----------------------------------------------
    classes = [o for o in fixed if o.get("required") and o.get("confirmed", 1) and not o.get("skipped")]
    academic_session = picks["academic"] and dict(picks["academic"], minutes=block_min)
    urgent_commitment = picks["commitment"] and dict(picks["commitment"])
    prepare_tomorrow = None
    tomorrow_open = _eligible_tasks(
        [t for t in offered if not (picks["academic"] and t["id"] == picks["academic"]["task"]["id"])],
        day + timedelta(days=1))
    tomorrow_lanes = _ranked_lanes(tomorrow_open, now, ctx)
    if tomorrow_lanes["academic"]:
        prepare_tomorrow = dict(tomorrow_lanes["academic"][0],
                                label="Open tomorrow's first task and write its first step")
    mvd = {"classes": classes, "academic_session": academic_session,
           "urgent_commitment": urgent_commitment, "prepare_tomorrow": prepare_tomorrow}
    mvd_suggested = bool(
        mode != "mvd" and ((plan or {}).get("energy") in (1, 2) or capacity_min < 60))

    # ---- blocks ----------------------------------------------------------
    block_slots = slots
    if day == today:
        earliest = _ceil_to_5(now)
        block_slots = [(max(s, earliest), e) for s, e in slots
                       if _minutes(e - max(s, earliest)) >= block_min]
    elif day < today:
        block_slots = []

    order = []
    for lane in LANES:
        pick = picks[lane]
        if pick is None or pick["done"]:
            continue
        if lane == "optional" and (optional_paused or mode == "mvd"):
            continue
        entry = {"task": pick["task"], "lane": lane}
        if mode == "mvd" and lane == "academic":
            entry["minutes"] = block_min
        order.append(entry)
    blocks = place_blocks(order, block_slots, settings, capacity_min)

    # ---- wrap-up ("you can stop") -------------------------------------------
    required = [picks[l] for l in ("academic", "commitment") if picks[l] is not None]
    done_count = sum(1 for p in required if p["done"])
    can_stop = bool(required) and done_count == len(required)
    bonus = None
    if can_stop:
        picked_ids = {p["task"]["id"] for p in picks.values() if p}
        for lane in ("optional", "academic", "commitment"):
            if lane == "optional" and optional_paused:
                continue
            candidate = next((i for i in lanes[lane] if i["task"]["id"] not in picked_ids), None)
            if candidate:
                bonus = candidate
                break
    wrap = {"can_stop": can_stop, "done_count": done_count, "total": len(required), "bonus": bonus}

    return {
        "date": day_s,
        "fixed": fixed,
        "prayers": prayer_blocks(day, settings),
        "free_slots": [{"start": fmt_dt(s), "end": fmt_dt(e)} for s, e in slots],
        "free_min": free_min,
        "capacity_min": capacity_min,
        "load": load,
        "suggestions": suggestions,
        "picks": picks,
        "optional_paused": optional_paused,
        "mode": mode,
        "mvd_suggested": mvd_suggested,
        "mvd": mvd,
        "overdue": overdue,
        "blocks": blocks,
        "wrap": wrap,
    }


def _is_its_assessment(task: dict, listed: dict) -> bool:
    """True for the task Compass made to prepare an assessment the list already shows, with the same date: one
    deadline, not two. ``listed`` maps assessment id to due. A study session or a task typed by hand stays."""
    return (task.get("source") == "engine" and task.get("kind") != "study"
            and task.get("due") == listed.get(task.get("assessment_id"), ""))


def upcoming_items(now: datetime, data: dict, days: int = 7, ctx: dict | None = None) -> list[dict]:
    """Assessments and open tasks due within ``days`` days, soonest first."""
    ctx = ctx or build_context(data, now)
    horizon = now + timedelta(days=days)
    archived = _archived_ids(data)
    out = []
    for a in data.get("assessments", []):
        due = _due_of(a)
        running = in_progress(a, now)
        if a.get("course_id") in archived:
            continue
        if a.get("status") == "upcoming" and due is not None and (now <= due <= horizon or running):
            out.append({"source": "assessment", "ref_id": a["id"], "title": a["title"],
                        "due": a["due"], "course_id": a.get("course_id"),
                        "course_code": _course_code(ctx, a.get("course_id")),
                        "kind": a.get("type"), "weight": a.get("weight"),
                        "confirmed": int(a.get("confirmed", 1)), "postponed": int(a.get("postponed", 0)),
                        "in_progress": int(running), "duration_min": a.get("duration_min"),
                        "hours_left": max(0.0, round(_hours_between(due, now), 1))})
    listed = {i["ref_id"]: i["due"] for i in out}
    for t in data.get("tasks", []):
        due = _due_of(t)
        if (_is_open(t) and due is not None and now <= due <= horizon and t.get("course_id") not in archived
                and not _is_its_assessment(t, listed)):
            out.append({"source": "task", "ref_id": t["id"], "title": t["title"],
                        "due": t["due"], "course_id": t.get("course_id"),
                        "course_code": _course_code(ctx, t.get("course_id")),
                        "kind": t.get("kind"), "category": t.get("category"),
                        "hours_left": round(_hours_between(due, now), 1)})
    out.sort(key=lambda i: (i["due"], i["source"], i["ref_id"]))
    return out


def past_due_assessments(now: datetime, data: dict, ctx: dict | None = None) -> list[dict]:
    """Assessments still marked ``upcoming`` that are over (the user has not said whether they were submitted or
    missed), oldest first: a deadline once ``due`` has passed, an exam once it has ended (``exam_end``). Archived
    courses are left out, and so are postponed exams (D18): their old date is not the date they happen on."""
    ctx = ctx or build_context(data, now)
    out = []
    for a in data.get("assessments", []):
        due = _due_of(a)
        if a.get("status") != "upcoming" or due is None or exam_end(a) >= now or a.get("postponed"):
            continue
        course = ctx["courses"].get(a.get("course_id"))
        if course is None or course.get("archived") or not is_study(course):
            continue
        out.append({"assessment_id": a["id"], "course_id": a.get("course_id"),
                    "course_code": course["code"], "title": a["title"], "type": a.get("type"),
                    "due": a["due"], "weight": a.get("weight")})
    out.sort(key=lambda r: (r["due"], r["assessment_id"]))
    return out


def today_payload(day: date, now: datetime, data: dict) -> dict:
    """``GET /api/today``: suggest_day plus plan, upcoming items and per-course risk."""
    ctx = build_context(data, now)
    payload = suggest_day(day, now, data, ctx)
    payload["plan"] = (data.get("day_plans") or {}).get(fmt_date(day))
    payload["upcoming"] = upcoming_items(now, data, 7, ctx)
    payload["past_due_assessments"] = past_due_assessments(now, data, ctx)
    payload["risk"] = risk_table(data, now, ctx)
    payload["now"] = fmt_dt(now)
    payload["is_today"] = day == logical_date(now, data.get("settings", {}))
    return payload


# --------------------------------------------------------------------------
# Rescheduling
# --------------------------------------------------------------------------

def _planned_load(data: dict, exclude_task_id) -> tuple[dict, dict]:
    """(count, minutes) of open tasks planned per date, including day-plan pins."""
    settings = data.get("settings", {})
    block_min = int(setting(settings, "block_min"))
    cap = int(setting(settings, "block_max")) * MAX_BLOCKS_PER_TASK
    tasks = data.get("tasks", [])
    by_id = _by_id(tasks)
    counted: dict[str, set] = {}
    minutes: dict[str, int] = {}

    def add(day_s: str, task: dict):
        ids = counted.setdefault(day_s, set())
        if task["id"] in ids or task["id"] == exclude_task_id:
            return
        ids.add(task["id"])
        minutes[day_s] = minutes.get(day_s, 0) + _clamp(
            int(task.get("estimate_min") or block_min), block_min, cap)

    for t in tasks:
        if _is_open(t) and t.get("planned_date"):
            add(t["planned_date"], t)
    for day_s, plan in (data.get("day_plans") or {}).items():
        for lane in LANES:
            task = by_id.get(plan.get(f"{lane}_task_id"))
            if task is not None and _is_open(task):
                add(day_s, task)
    counts = {d: len(ids) for d, ids in counted.items()}
    return counts, minutes


def rethink_fields(count: int) -> dict:
    """Fields describing the state after ``count`` reschedules. From the third move on
    the task needs a rethink and gets calm options instead of another move."""
    needs = count >= RETHINK_AFTER
    return {
        "reschedule_count": count,
        "needs_rethink": needs,
        "message": (f"This has been moved {count} times. That is useful information, not a "
                    "failure. Consider changing the plan.") if needs else None,
        "options": [
            {"action": "split", "label": "Split it into a smaller first step"},
            {"action": "drop", "label": "Drop it for now"},
            {"action": "ask_for_help", "label": "Ask someone for help or an extension"},
        ] if needs else [],
    }


def reschedule(task: dict, today: date, data: dict) -> dict:
    """Pick a realistic new planned date for a missed or postponed task.

    Walks forward from tomorrow and takes the first day that has fewer than three
    planned priorities and enough spare capacity for the task, not after the due
    date when possible. Never stacks a catch-up day.

    Returns ``{date, reschedule_count, needs_rethink, flag, message, options}``;
    ``flag`` is None, ``no_fit_before_due`` (nothing fits on or before the due date, so
    the date is today), ``past_due`` (already overdue, so the next fit is used) or
    ``no_capacity`` (nothing fits soon, tomorrow is returned).
    ``needs_rethink`` is true from the third reschedule on and then offers
    split / drop / ask for help.
    """
    settings = data.get("settings", {})
    block_min = int(setting(settings, "block_min"))
    cap = int(setting(settings, "block_max")) * MAX_BLOCKS_PER_TASK
    cost = _clamp(int(task.get("estimate_min") or block_min), block_min, cap)
    count = int(task.get("reschedule_count") or 0) + 1

    counts, minutes = _planned_load(data, task.get("id"))
    due = _due_of(task)
    tomorrow = today + timedelta(days=1)
    horizon_end = tomorrow + timedelta(days=RESCHEDULE_HORIZON_DAYS)
    last_day = horizon_end
    capped_by_due = False
    flag = None
    if due is not None:
        if due.date() < today:
            flag = "past_due"
        elif due.date() <= horizon_end:
            last_day, capped_by_due = due.date(), True

    def fits(d: date) -> bool:
        d_s = fmt_date(d)
        if counts.get(d_s, 0) >= MAX_PRIORITIES_PER_DAY:
            return False
        _, capacity = day_capacity(d, data)
        return capacity - minutes.get(d_s, 0) >= cost

    chosen = None
    d = tomorrow
    while d <= last_day:
        if fits(d):
            chosen = d
            break
        d += timedelta(days=1)

    if chosen is None:
        if capped_by_due:
            chosen, flag = today, "no_fit_before_due"
        else:
            chosen, flag = tomorrow, "no_capacity"

    result = {"date": fmt_date(chosen), "flag": flag, **rethink_fields(count)}
    if result["message"] is None and flag == "no_fit_before_due":
        result["message"] = "Nothing fits before the due date. Keep it small today, or ask for more time."
    elif result["message"] is None and flag == "past_due":
        result["message"] = "Already past its due date. Moved to the next day with room."
    return result


def next_recurrence(task: dict, today: date) -> dict | None:
    """Fields for the next instance of a weekly-recurring task, or None.

    The next date is the first ``recur_dow`` strictly after the later of the finished
    instance's own date (due, else planned) and today.
    """
    if task.get("recur") != "weekly" or task.get("recur_dow") is None:
        return None
    base = today
    own = _due_of(task)
    if own is not None:
        base = max(base, own.date())
    elif task.get("planned_date"):
        base = max(base, parse_date(task["planned_date"]))
    nxt = rc.next_dow_after(base, int(task["recur_dow"]))
    new = {k: v for k, v in task.items()
           if k not in ("id", "created_at", "updated_at", "completed_at")}
    new.update(status="todo", reschedule_count=0, planned_date=fmt_date(nxt))
    if own is not None:
        new["due"] = fmt_dt(datetime.combine(nxt, own.time()))
    return new


# --------------------------------------------------------------------------
# Assessment -> priority task
# --------------------------------------------------------------------------

EXAM_TYPES = ("exam", "midterm", "final")
SUBMISSION_TYPES = ("assignment", "lab_report", "project")
TASK_ASSESSMENT_TYPES = ("quiz", "exam", "midterm", "final", "assignment", "lab_report",
                         "project", "presentation")


def assessment_wants_task(assessment: dict) -> bool:
    """True if an assessment should have a linked ``engine`` task: it is still upcoming,
    has a due date and is a graded type worth preparing for."""
    return (assessment.get("status") == "upcoming" and bool(assessment.get("due"))
            and assessment.get("type") in TASK_ASSESSMENT_TYPES)


def assessment_task_title(assessment: dict) -> str:
    verb = "Finish" if assessment.get("type") in SUBMISSION_TYPES else "Prepare"
    return f"{verb}: {assessment['title']}"


def assessment_task_fields(assessment: dict) -> dict:
    """Fields of the task created for an assessment (see ``assessment_wants_task``).

    Title "Prepare: <title>" (exam, midterm, final, quiz, presentation) or
    "Finish: <title>" (assignment, lab_report, project). Kind exam_prep, or assignment
    for submissions. Consequence 5 for weight >= 20 or exam/midterm/final, else 4.
    Estimate 50 min for exams, 30 for quizzes, 60 for everything else.
    """
    kind_type = assessment.get("type")
    weight = assessment.get("weight")
    exam = kind_type in EXAM_TYPES
    if exam:
        estimate = 50
    elif kind_type == "quiz":
        estimate = 30
    else:
        estimate = 60
    return {
        "title": assessment_task_title(assessment),
        "category": "academic",
        "course_id": assessment.get("course_id"),
        "assessment_id": assessment["id"],
        "kind": "assignment" if kind_type in SUBMISSION_TYPES else "exam_prep",
        "due": assessment.get("due"),
        "consequence": 5 if (exam or (weight is not None and weight >= 20)) else 4,
        "estimate_min": estimate,
        "source": "engine",
    }


# --------------------------------------------------------------------------
# Flashcards (SM-2)
# --------------------------------------------------------------------------

#: Compass grade (0 again, 1 hard, 2 good, 3 easy) -> SM-2 quality 0..5.
SM2_QUALITY = {0: 1, 1: 3, 2: 4, 3: 5}


def sm2(card: dict, grade: int, today: date) -> dict:
    """Apply one SM-2 review. Returns the updated ease, interval_days, reps, lapses, due.

    Grade 0 (again) is a lapse: repetitions reset and the card stays due today so the
    review session can show it again. Grades 1-3 map to SM-2 quality 3, 4 and 5; the
    ease factor never drops below 1.3 and the interval always grows.
    """
    if grade not in SM2_QUALITY:
        raise ValueError("grade must be 0, 1, 2 or 3")
    q = SM2_QUALITY[grade]
    ease = float(card.get("ease") or 2.5)
    reps = int(card.get("reps") or 0)
    interval = int(card.get("interval_days") or 0)
    lapses = int(card.get("lapses") or 0)

    if grade == 0:
        if reps > 0:
            lapses += 1
        reps, interval = 0, 0
    else:
        ease = max(1.3, ease + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
        if reps == 0:
            interval = 1
        elif reps == 1:
            interval = 6
        else:
            interval = max(interval + 1, round(interval * ease))
        reps += 1
    return {
        "ease": round(ease, 4),
        "interval_days": interval,
        "reps": reps,
        "lapses": lapses,
        "due": fmt_date(today + timedelta(days=interval)),
    }


# --------------------------------------------------------------------------
# Weekly stats and review
# --------------------------------------------------------------------------

def _counts_as_block(session: dict) -> bool:
    return bool(session.get("completed")) or int(session.get("minutes") or 0) >= 20


def _target_state(count: int, target) -> str:
    low, high = (target[0], target[-1]) if isinstance(target, (list, tuple)) and target else (0, 0)
    if count < low:
        return "below"
    if count > high:
        return "above"
    return "in_range"


def week_stats(week_start_date, data: dict, now: datetime | None = None) -> dict:
    """Focus time, session targets, task outcomes and attendance for a Sunday-based week.

    "Missed" tasks are open tasks whose due date fell inside the week and has passed;
    "rescheduled" are open tasks moved at least once and touched this week.
    """
    ws = parse_date(week_start_date)
    we = ws + timedelta(days=6)
    now = now or datetime.combine(we, time(23, 59))
    settings = data.get("settings", {})
    targets = setting(settings, "weekly_targets")
    tasks_by_id = _by_id(data.get("tasks", []))
    courses = _by_id(data.get("courses", []))

    sessions = []
    for f in data.get("focus_sessions", []):
        try:
            started = parse_dt(f["started_at"])
        except (KeyError, ValueError):
            continue
        if ws <= logical_date(started, settings) <= we:
            sessions.append(f)

    by_category: dict[str, int] = {}
    by_course: dict = {}
    for f in sessions:
        minutes = int(f.get("minutes") or 0)
        cat = f.get("category") or "other"
        by_category[cat] = by_category.get(cat, 0) + minutes
        if f.get("course_id") is not None:
            by_course[f["course_id"]] = by_course.get(f["course_id"], 0) + minutes

    def count(pred) -> int:
        return sum(1 for f in sessions if _counts_as_block(f) and pred(f))

    career = settings.get("career")
    habit = (career.get("habit") if isinstance(career, dict) else None) or {}
    habit_name = str(habit.get("name") or "").strip().lower()

    def is_habit(text: str) -> bool:
        return bool(habit_name) and habit_name in text.lower()

    def habit_text(f: dict) -> str:
        task = tasks_by_id.get(f.get("task_id")) or {}
        return f"{task.get('title') or ''} {task.get('notes') or ''} {f.get('note') or ''}"

    habit_sessions = [f for f in sessions if _counts_as_block(f) and f.get("category") != "academic"
                      and is_habit(habit_text(f))]
    linked = {f.get("task_id") for f in habit_sessions if f.get("task_id") is not None}
    done_habit_tasks = sum(
        1 for t in data.get("tasks", [])
        if t.get("status") == "done" and t.get("category") != "academic"
        and _logical_in(t.get("completed_at"), ws, we, settings)
        and is_habit(f"{t.get('title') or ''} {t.get('notes') or ''}") and t["id"] not in linked)
    counts = {
        "academic_blocks": count(lambda f: f.get("category") == "academic"),
        "club_blocks": count(lambda f: f.get("category") == "club"),
        "skill_sessions": len(habit_sessions) + done_habit_tasks,
    }
    target_report = {key: {"count": n, "target": list(targets.get(key, [0, 0])),
                           "state": _target_state(n, targets.get(key, [0, 0]))}
                     for key, n in counts.items()}
    planning_minutes = sum(
        int(f.get("minutes") or 0) for f in sessions
        if (tasks_by_id.get(f.get("task_id")) or {}).get("kind") == "planning")

    done = missed = rescheduled = 0
    for t in data.get("tasks", []):
        if t.get("status") == "done" and _logical_in(t.get("completed_at"), ws, we, settings):
            done += 1
        due = _due_of(t)
        if _is_open(t) and due is not None and ws <= due.date() <= we and due < now:
            missed += 1
        if _is_open(t) and int(t.get("reschedule_count") or 0) > 0 and _logical_in(t.get("updated_at"), ws, we, settings):
            rescheduled += 1

    attendance = {"present": 0, "absent": 0, "late": 0, "excused": 0}
    for a in data.get("attendance", []):
        if _date_in(a.get("date"), ws, we) and a.get("status") in attendance:
            attendance[a["status"]] += 1

    return {
        "week_start": fmt_date(ws),
        "week_end": fmt_date(we),
        "focus": {
            "total_min": sum(by_category.values()),
            "sessions": len(sessions),
            "by_category": by_category,
            "by_course": sorted(
                ({"course_id": cid, "code": (courses.get(cid) or {}).get("code"), "minutes": m}
                 for cid, m in by_course.items()),
                key=lambda r: (-r["minutes"], r["course_id"])),
        },
        "targets": target_report,
        "planning": {"minutes": planning_minutes, "target": targets.get("planning_min", 15)},
        "tasks": {"done": done, "missed": missed, "rescheduled": rescheduled},
        "attendance": attendance,
    }


def _is_late_night(started: datetime, sleep_time: time) -> bool:
    t = started.time()
    cutoff = time(5, 0)
    if sleep_time < cutoff:
        return sleep_time <= t < cutoff
    return t >= sleep_time or t < cutoff


REVIEW_QUESTION_FACTS = {
    "q1": "at_risk_courses", "q2": "unresolved", "q3": "next_week_deadlines",
    "q4": "research_due", "q5": "president_decisions", "q6": "delegable",
    "q7": "sleep_proxy", "q8": "stats",
}


def review_prefill(week_start_date, data: dict, now: datetime | None = None) -> dict:
    """Facts that sit beside the eight weekly review questions (q1..q8 map to
    ``question_facts``)."""
    ws = parse_date(week_start_date)
    we = ws + timedelta(days=6)
    now = now or datetime.combine(we, time(23, 59))
    settings = data.get("settings", {})
    ctx = build_context(data, now)
    risks = risk_table(data, now, ctx)
    courses = ctx["courses"]

    at_risk = [{"course_id": r["course_id"], "code": r["code"], "level": r["level"],
                "reasons": r["reasons"]} for r in risks if r["level"] in ("critical", "high")]
    needs_audit = [r["code"] for r in risks if r["level"] == "unknown"]

    dn = [{"course_id": r["course_id"], "code": r["code"], "dn_warnings": r["dn_warnings"]}
          for r in risks if r["dn_warnings"]]
    missed = []
    not_taken = _non_study_ids(data)
    for a in data.get("assessments", []):
        if a.get("status") != "missed" or a.get("course_id") in not_taken:
            continue
        unresolved = (a.get("recoverable") in ("unknown", "pending")
                      or (a.get("recoverable") == "yes" and not (a.get("recovery_action") or "").strip()))
        if unresolved:
            missed.append({"assessment_id": a["id"], "course_id": a.get("course_id"),
                           "code": _course_code(ctx, a.get("course_id")), "title": a["title"],
                           "due": a["due"], "recoverable": a.get("recoverable")})

    nxt_start, nxt_end = we + timedelta(days=1), we + timedelta(days=7)
    archived = _archived_ids(data)
    tasks = [t for t in data.get("tasks", []) if t.get("course_id") not in archived]
    deadlines = []
    for a in data.get("assessments", []):
        if (a.get("status") == "upcoming" and a.get("course_id") not in archived
                and _date_in(a.get("due"), nxt_start, nxt_end)):
            deadlines.append({"source": "assessment", "ref_id": a["id"], "title": a["title"],
                              "due": a["due"], "course_code": _course_code(ctx, a.get("course_id")),
                              "weight": a.get("weight")})
    listed = {d["ref_id"]: d["due"] for d in deadlines}
    for t in tasks:
        if (_is_open(t) and t.get("category") == "academic" and _date_in(t.get("due"), nxt_start, nxt_end)
                and not _is_its_assessment(t, listed)):
            deadlines.append({"source": "task", "ref_id": t["id"], "title": t["title"],
                              "due": t["due"], "course_code": _course_code(ctx, t.get("course_id")),
                              "weight": None})
    deadlines.sort(key=lambda d: (d["due"], d["source"], d["ref_id"]))

    research = [{"ref_id": t["id"], "title": t["title"], "due": t.get("due")}
                for t in tasks
                if _is_open(t) and t.get("category") == "research"
                and (_due_of(t) is None or _due_of(t).date() <= nxt_end)]
    president = [{"ref_id": d["id"], "title": d["title"], "status": d.get("status"),
                  "due": d.get("due"), "portfolio": d.get("portfolio")}
                 for d in data.get("decisions", [])
                 if d.get("needs_president") and d.get("status") in ("open", "waiting")]
    delegable_tasks = [{"ref_id": t["id"], "title": t["title"], "category": t.get("category")}
                       for t in tasks
                       if _is_open(t) and not t.get("owner") and t.get("category") in ("club", "personal", "competition")
                       and int(t.get("consequence") or 2) <= 3 and not t.get("recur") == "weekly"]
    delegable_decisions = [{"ref_id": d["id"], "title": d["title"]}
                           for d in data.get("decisions", [])
                           if d.get("status") == "open" and not d.get("needs_president")
                           and not d.get("owner_id")]

    sleep_time = parse_hm(setting(settings, "sleep_time"))
    late = []
    for f in data.get("focus_sessions", []):
        try:
            started = parse_dt(f["started_at"])
        except (KeyError, ValueError):
            continue
        if ws <= logical_date(started, settings) <= we and _is_late_night(started, sleep_time):
            late.append({"started_at": f["started_at"], "minutes": int(f.get("minutes") or 0)})

    return {
        "week_start": fmt_date(ws),
        "week_end": fmt_date(we),
        "question_facts": dict(REVIEW_QUESTION_FACTS),
        "at_risk_courses": {"courses": at_risk, "needs_audit": needs_audit},
        "unresolved": {"dn": dn, "missed": missed},
        "next_week_deadlines": deadlines[:3],
        "research_due": research,
        "president_decisions": president,
        "delegable": {"tasks": delegable_tasks, "decisions": delegable_decisions},
        "sleep_proxy": {"late_sessions": len(late), "minutes": sum(x["minutes"] for x in late),
                        "sessions": late, "sleep_time": setting(settings, "sleep_time")},
        "stats": week_stats(ws, data, now),
    }


# --------------------------------------------------------------------------
# Opportunity gate
# --------------------------------------------------------------------------

def opportunity_gate(opp: dict, data: dict, now: datetime) -> dict:
    """Should a new opportunity be accepted now?

    decline_recommended: a course is critical/high and the opportunity is big (> 5 h)
        or only a weak fit (goal_fit < 4).
    wait: academics are unstable (a critical/high course, or courses not audited yet)
        and the deadline is not near (within 7 days).
    accept_ok: otherwise.
    """
    ctx = build_context(data, now)
    active = [c for c in data.get("courses", []) if not c.get("archived") and is_study(c)]
    levels = [ctx["risk"][c["id"]]["level"] for c in active]
    shaky = [c["code"] for c in active if ctx["risk"][c["id"]]["level"] in ("critical", "high")]
    unaudited = [c["code"] for c in active if ctx["risk"][c["id"]]["level"] == "unknown"]

    hours = opp.get("est_hours")
    fit = opp.get("goal_fit")
    big = hours is not None and hours > 5
    weak = fit is not None and fit < 4
    deadline = None
    if opp.get("deadline"):
        try:
            deadline = parse_date(opp["deadline"])
        except ValueError:
            deadline = None
    near = deadline is not None and (deadline - logical_date(now, data.get("settings", {}))).days <= 7

    reasons = []
    if shaky:
        reasons.append("Courses at risk: " + ", ".join(shaky))
    if unaudited:
        reasons.append(f"{len(unaudited)} course(s) not audited yet")
    if hours is not None:
        reasons.append(f"Needs about {hours:g} h")
    if fit is not None:
        reasons.append(f"Goal fit {fit}/5")
    if opp.get("conflicts"):
        reasons.append("Possible conflicts: " + str(opp["conflicts"]))
    if deadline is not None:
        reasons.append(f"Deadline {fmt_date(deadline)}" + (" (soon)" if near else ""))

    if shaky and (big or weak):
        verdict = "decline_recommended"
        reasons.append("Grades come first while a course is at risk, and this is "
                       + ("a big time commitment" if big else "not a strong fit"))
    elif (shaky or unaudited) and not near:
        verdict = "wait"
        reasons.append("Academics are not settled yet and there is no deadline pressure, so wait")
    else:
        verdict = "accept_ok"
        if not levels:
            reasons.append("No courses to protect")
        elif shaky or unaudited:
            reasons.append("The deadline is close and the commitment is small, so it is workable")
        else:
            reasons.append("Academics look stable")
    return {"verdict": verdict, "reasons": reasons}


# --------------------------------------------------------------------------
# Reminders
# --------------------------------------------------------------------------

def lead_key_for_assessment(kind: str | None) -> str:
    if kind in ("exam", "midterm", "final"):
        return "exam"
    if kind == "quiz":
        return "quiz"
    if kind in ("assignment", "lab_report", "project", "presentation"):
        return "assignment"
    return "default"


def lead_key_for_event(kind: str | None) -> str:
    if kind in ("lecture", "lab", "teaching"):
        return "lecture"
    if kind == "exam":
        return "exam"
    return "default"


def leads_for(settings: dict, key: str) -> list[int]:
    leads = setting(settings, "reminder_leads") or {}
    chosen = leads[key] if key in leads else leads.get("default")     # [] means "no reminders"
    return [int(m) for m in (chosen or [])]


def reminders(now: datetime, hours: float, data: dict) -> list[dict]:
    """Reminders for things that are still ahead of ``now``.

    One entry per (item, lead). An entry is listed when its fire time is on or before
    ``now + hours`` and the item has not happened yet. ``fired`` is true once the fire
    time has passed. Sorted by fire time.
    """
    settings = data.get("settings", {})
    horizon = now + timedelta(hours=hours)
    ctx = build_context(data, now)
    out: list[dict] = []

    def add(source: str, rtype: str, ref_key: str, ref_id, title: str, due: datetime,
            leads: list[int], course_id, text_prefix: str):
        for lead in leads:
            fire = due - timedelta(minutes=lead)
            if fire > horizon:
                continue
            out.append({
                "key": f"{ref_key}:{lead}", "source": source, "type": rtype, "ref_id": ref_id,
                "title": title, "due": fmt_dt(due), "fire_at": fmt_dt(fire), "lead_min": lead,
                "fired": fire <= now, "course_id": course_id,
                "course_code": _course_code(ctx, course_id),
                "text": f"{text_prefix}: {title}",
            })

    postponed = set()                       # D18: the old date is not reminded about
    archived = _archived_ids(data)          # an archived course's work is not reminded about either
    for a in data.get("assessments", []):
        if a.get("course_id") in archived:
            continue
        due = _due_of(a)
        if a.get("status") == "upcoming" and a.get("postponed"):
            postponed.add(a["id"])
            continue
        if a.get("status") != "upcoming" or due is None or due < now:
            continue
        key = lead_key_for_assessment(a.get("type"))
        add("assessment", key, f"assessment:{a['id']}", a["id"], a["title"], due,
            leads_for(settings, key), a.get("course_id"), (a.get("type") or "deadline").replace("_", " ").title())

    for t in data.get("tasks", []):
        due = _due_of(t)
        if not _is_open(t) or due is None or due < now or t.get("course_id") in archived:
            continue
        if t.get("assessment_id") in postponed and t.get("kind") != "study":
            continue                        # "Prepare: ..." is due on the old date; study sessions have their own day
        add("task", "task", f"task:{t['id']}", t["id"], t["title"], due,
            leads_for(settings, "default"), t.get("course_id"), "Task due")

    max_lead = max([0] + [m for v in (setting(settings, "reminder_leads") or {}).values() for m in v])
    last_day = (horizon + timedelta(minutes=max_lead)).date()
    not_taken = _non_study_ids(data)
    for occ in rc.expand_events(data.get("events", []), logical_date(now, settings), last_day,
                                setting(settings, "term_end")):
        if not occ.get("confirmed", 1) or occ.get("course_id") in archived:
            continue
        start = parse_dt(occ["start"])
        if occ.get("all_day"):
            start = datetime.combine(start.date(), parse_hm(setting(settings, "wake_time")))
            leads = [0]
        else:
            leads = None
        if start < now:
            continue
        if occ.get("kind") in ("lecture", "lab") and occ.get("course_id") not in not_taken:
            if not occ.get("required"):
                continue
            rtype, prefix = "attendance", "Class starts"
        else:
            rtype, prefix = "event", "Coming up"
        if leads is None:
            leads = leads_for(settings, lead_key_for_event(occ.get("kind")))
        add("event", rtype, occ["key"], occ["event_id"], occ["title"], start, leads,
            occ.get("course_id"), prefix)

    out.sort(key=lambda r: (r["fire_at"], r["key"]))
    return out


# --------------------------------------------------------------------------
# Calendar
# --------------------------------------------------------------------------

def calendar_items(range_start: date, range_end: date, data: dict, now: datetime) -> list[dict]:
    """Events (expanded), assessments and dated tasks between two dates, inclusive.

    Item keys: key, source (event|assessment|task), ref_id, title, start, end,
    all_day, category, course_id, kind, confirmed, required, attendance, plus
    course_code, color and status.
    """
    settings = data.get("settings", {})
    ctx = build_context(data, now)
    att_map = {(a["event_id"], a["date"]): a["status"] for a in data.get("attendance", [])}
    items: list[dict] = []

    occurrences = rc.expand_events(data.get("events", []), range_start, range_end,
                                   setting(settings, "term_end"), include_skipped=True)
    for occ in _shown_occurrences(occurrences, data, now):
        course = ctx["courses"].get(occ.get("course_id"))
        items.append({
            "key": occ["key"], "source": "event", "ref_id": occ["event_id"],
            "date": occ["date"], "recurring": int(bool(occ.get("recurring"))),
            "skipped": occ["skipped"], "moved": occ["moved"],
            "original_start": occ.get("original_start"), "original_end": occ.get("original_end"),
            "exception_note": occ.get("exception_note", ""),
            "title": occ["title"], "start": occ["start"], "end": occ["end"],
            "all_day": int(bool(occ.get("all_day"))), "category": occ.get("category"),
            "course_id": occ.get("course_id"), "kind": occ.get("kind"),
            "confirmed": int(bool(occ.get("confirmed", 1))), "required": int(bool(occ.get("required"))),
            "attendance": att_map.get((occ["event_id"], occ["date"])),
            "course_code": course["code"] if course else None,
            "color": course["color"] if course else None,
            "status": None, "location": occ.get("location"),
        })

    archived = _archived_ids(data)
    for a in data.get("assessments", []):
        if a.get("course_id") in archived or not _date_in(a.get("due"), range_start, range_end):
            continue
        course = ctx["courses"].get(a.get("course_id"))
        items.append({
            "key": f"assessment:{a['id']}", "source": "assessment", "ref_id": a["id"],
            "title": a["title"], "start": a["due"], "end": a["due"], "all_day": 0,
            "category": "academic", "course_id": a.get("course_id"), "kind": a.get("type"),
            "confirmed": int(a.get("confirmed", 1)), "required": 0, "attendance": None,
            "course_code": course["code"] if course else None,
            "color": course["color"] if course else None,
            "status": a.get("status"), "weight": a.get("weight"), "postponed": int(a.get("postponed", 0)),
        })

    for t in data.get("tasks", []):
        course = ctx["courses"].get(t.get("course_id"))
        if t.get("status") == "dropped" or (course and course.get("archived") and _is_open(t)):
            continue                        # done work of an archived course stays as the record
        base = {
            "source": "task", "ref_id": t["id"], "title": t["title"],
            "category": t.get("category"), "course_id": t.get("course_id"), "kind": t.get("kind"),
            "confirmed": 1, "required": 0, "attendance": None,
            "course_code": course["code"] if course else None,
            "color": course["color"] if course else None, "status": t.get("status"),
        }
        due = _due_of(t)
        if due is not None and range_start <= due.date() <= range_end:
            items.append(dict(base, key=f"task:{t['id']}:due", start=t["due"], end=t["due"],
                              all_day=0, phase="due"))
        planned = t.get("planned_date")
        if planned and _date_in(planned, range_start, range_end) \
                and not (due is not None and due.date() == parse_date(planned)):
            items.append(dict(base, key=f"task:{t['id']}:planned", start=f"{planned}T00:00",
                              end=f"{planned}T23:59", all_day=1, phase="planned"))

    items.sort(key=lambda i: (i["start"], i["source"], i["ref_id"]))
    return items


# --------------------------------------------------------------------------
# Onboarding checklist
# --------------------------------------------------------------------------

ONBOARDING_ITEMS = [
    ("lecture_times", "Add your courses and their class times", "#/courses"),
    ("deadlines", "Add upcoming deadlines (or import a calendar .ics)", "#/settings?section=data"),
    ("dn_absences", "Set absence limits and record absences so far", "#/triage"),
    ("grades", "Record current grades or standing", "#/triage"),
    ("sleep_focus", "Check your sleep, wake and focus hours", "#/settings"),
    ("club_people", "Add your club or organisation contacts", "#/club"),
]


def default_onboarding() -> dict:
    return {"items": [{"key": k, "label": label, "link": link, "done": False}
                      for k, label, link in ONBOARDING_ITEMS], "dismissed": False}


def onboarding_status(stored: dict | None, data: dict) -> dict:
    """The "Start here" checklist: stored flags OR what the data already shows. Only the flags are read from what is
    stored; labels and links are always Compass's own, so a hand-made database cannot put a link on the page."""
    stored = stored if isinstance(stored, dict) else {}          # any shape at all must still give a checklist
    saved_items = stored.get("items")
    base = {i["key"]: i for i in (saved_items if isinstance(saved_items, list) else [])
            if isinstance(i, dict) and isinstance(i.get("key"), str)}
    courses = data.get("courses", [])
    auto = {
        # source_uid: a calendar file may list each class on its own date instead of as a weekly series.
        "lecture_times": any((e.get("recurrence") == "weekly" or e.get("source_uid")) and e.get("kind") in ("lecture", "lab")
                             for e in data.get("events", [])),
        # The "other" role adds deadlines as dated tasks (its item reads "Add a task with a due date").
        "deadlines": bool(data.get("assessments")) or (
            data.get("settings", {}).get("role") == "other" and any(t.get("due") for t in data.get("tasks", []))),
        "dn_absences": any(c.get("absences_baseline") is not None or c.get("absence_limit") is not None
                           for c in courses if is_study(c)),
        "grades": any(c.get("standing") not in (None, "unknown") or c.get("current_grade") is not None
                      for c in courses),
        "club_people": len(data.get("people", [])) >= 2,
    }
    items = []
    has_course = any(is_study(c) and not c.get("archived") for c in courses)
    for key, label, link in ONBOARDING_ITEMS:
        if key == "deadlines" and has_course:     # Triage has the form to type one; it is empty without courses
            link = "#/triage"
        saved = base.get(key, {})
        marked = bool(saved.get("done"))
        items.append({"key": key, "label": label, "link": link,
                      "done": marked or auto.get(key, False), "auto": auto.get(key, False)})
    done = sum(1 for i in items if i["done"])
    dismissed = bool(stored.get("dismissed"))
    return {"items": items, "done_count": done, "total": len(items),
            "complete": dismissed or done == len(items), "dismissed": dismissed}
