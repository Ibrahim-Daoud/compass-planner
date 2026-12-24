"""What the local model is told, and what it may answer (V3-DESIGN 2.2 and 2.3).

* ``SCHEMA``: the JSON schema passed to Ollama as ``format``. One flat action type with an
  ``op`` enum, every other field optional, so the model leaves unused fields out.
* ``SYSTEM_RULES``: the fixed instructions.
* ``build_context``: today, the dates table, the user's courses with nicknames, recent classes, open
  work with ids, prayer times. Compact on purpose: it is read again on every request, and the
  8 GB GPU is also drawing the desktop.
* ``build_messages``: system (rules + context), a few worked examples built from the user's *own* ids
  and dates, then the request. The stable parts come first, so Ollama can reuse its cached
  prompt between requests; the clock and the user's words are last.
* ``parse_output``: the model's text -> a checked ``{reply, question, actions}``.

The model only proposes. ``assistant`` validates every action with ``actions.validate``, and
the date resolver in ``when`` overrules a date the model got wrong (V3-DESIGN 2.4).
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

from app import actions, assistant_rules as rules, db, engine, prayer, when
from app import recurrence as rc

OPS = ("add_assessment", "add_task", "add_event", "mark_attendance", "reschedule", "set_mode",
       "complete_task", "mark_assessment", "what_now", "change_occurrence")
OCCURRENCE_ACTIONS = ("skip", "move")
ACTION_STATUSES = ("absent", "late", "present", "excused", "submitted", "missed")
MODES = ("mvd", "normal")
TARGET_SOURCES = ("task", "event", "assessment")

#: The fields each op reads. Anything else the model adds to an action is dropped, not an error.
OP_FIELDS = {
    "add_assessment": ("course_id", "type", "title", "date", "time", "time_ref", "weight"),
    "add_task": ("title", "course_id", "category", "date", "time", "time_ref", "estimate_min", "kind"),
    "add_event": ("title", "date", "time", "time_ref", "end_time", "all_day", "kind", "category", "course_id", "confirmed"),
    "mark_attendance": ("target", "date", "status"),
    "reschedule": ("target", "date", "time", "time_ref"),
    "set_mode": ("mode", "date"),
    "complete_task": ("target",),
    "mark_assessment": ("target", "status"),
    "what_now": (),
    # One day of a weekly block or class ("skip today's lab"). assistant turns it into skip/move/restore_occurrence
    # through actions.resolve_occurrence, which decides which event the words mean.
    "change_occurrence": ("event_title", "date", "action", "new_start", "new_end"),
}
EVENT_KINDS = ("lecture", "lab", "exam", "meeting", "event", "work", "personal", "course")
MAX_PER_SECTION = {"tasks": 40, "assessments": 25, "events": 15}
TITLE_CHARS = 60


def _action_schema() -> dict:
    """One action. The ORDER of ``properties`` matters: the constrained output can only write them in this
    order, so a field that comes earlier can never follow a later one (``target`` must precede ``status``)."""
    integer, string = {"type": "integer"}, {"type": "string"}
    return {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": list(OPS)},
            "target": {"type": "object",
                       "properties": {"source": {"type": "string", "enum": list(TARGET_SOURCES)}, "id": integer},
                       "required": ["source", "id"]},
            "event_title": string,
            "course_id": integer,
            "type": {"type": "string", "enum": list(db.ASSESSMENT_TYPES)},
            "title": string,
            "date": string,
            "time": string,
            "time_ref": {"type": "string", "enum": list(when.TIME_REFS)},
            "end_time": string,
            "all_day": {"type": "boolean"},
            "weight": {"type": "number"},
            "category": {"type": "string", "enum": list(db.CATEGORIES)},
            "estimate_min": integer,
            "kind": string,
            "confirmed": {"type": "boolean"},
            "status": {"type": "string", "enum": list(ACTION_STATUSES)},
            "mode": {"type": "string", "enum": list(MODES)},
            "action": {"type": "string", "enum": list(OCCURRENCE_ACTIONS)},
            "new_start": string,
            "new_end": string,
            "said": string,
        },
        "required": ["op"],
    }


ACTION_ORDER = tuple(_action_schema()["properties"])


#: The ``format`` sent to Ollama (V3-DESIGN 2.2). Flat on purpose: grammar-constrained output copes
#: with it, where a ``oneOf`` per op would not.
SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "question": {"type": "string"},
        "actions": {"type": "array", "items": _action_schema(), "maxItems": actions.MAX_ACTIONS},
    },
    "required": ["actions"],
}


SYSTEM_RULES = """\
You turn what the user says into proposed changes for their study planner, Compass.
They often dictate, so their words may have no punctuation, fillers ("um", "like") and spoken numbers. When they correct themselves, the correction wins.
You never change anything yourself; they review every change first.
Answer with one JSON object only: {"reply":..., "question":..., "actions":[...]}. Leave out fields that do not apply.

Ops (at most 5 actions):
- add_assessment: graded work (quiz, exam, midterm, final, assignment, lab report, project, presentation). Needs course_id, type, title, date. The title is the short name ("Quiz 3"), without the course code.
- add_task: something they must do that is not graded. Needs title. Optional course_id, date, time, estimate_min (minutes).
- add_event: a meeting, workshop or appointment. Needs title, date and time (or all_day true). Optional end_time.
- mark_attendance: they missed a class or was late. Needs target {"source":"event","id"} from CLASSES, date, status absent or late.
- reschedule: move one task, assessment or one-off event. Needs target {"source","id"} and date. Optional time.
- set_mode: mode "mvd" for a minimum day (wiped, exhausted, survival mode), "normal" to go back. Optional date.
- complete_task: they finished a task. Needs target {"source":"task","id"}.
- mark_assessment: they SAY they handed in, submitted or missed graded work. A new deadline they mention ("due Wednesday") is add_assessment. Needs target {"source":"assessment","id"} and status "submitted" or "missed".
- what_now: they ask what to do now or next. Never rank tasks yourself.
- change_occurrence: skip, move or put back ONE day of a repeating event in EVENTS or a class in CLASSES ("skip today's lab", "no work this saturday", "move today's lab to 5", "skip the SW 612 lecture tomorrow", "put my lab back"). Needs event_title (the title from EVENTS, or for a class the course code from CLASSES), date (the day it normally happens), action "skip", "move" or "restore"; for a move new_start ("HH:MM", or a prayer time like "after_isha") and new_end only if they gave an end.
One action: leave "said" out. Two or more actions: EVERY action must have "said", the words of their sentence it came from.

Rules:
- Propose only what they asked for: one request is one action, and "I missed a class" does not mean a minimum day.
- Use ids only from CONTEXT. "task #7", "event #12" or "assessment #31" in their words is an id from CONTEXT: use it as the target.
- If you cannot tell which item they mean, give no actions and ask one short question in "question".
- Their life has more than courses. category research: research or lab work, "the lab" or "lab work" when no course is named, a named research project or supervisor. club: student club or organisation work, its meetings, events and officers (anything about the club is club, even a dinner). personal: a job or work shift ("work"), family, gym, errands, bank. Courses are academic. Only set course_id when they name a course.
- A time range ("tomorrow from 3 to 6", "two hours tomorrow evening") is a block of time: add_event with time and end_time (kind "work" for lab work or a job), not a task. A deadline ("by Thursday", "due") is a task or an assessment.
- Course nicknames are in COURSES. "<name> lab" is the lab course of that name (its code ends in L).
- Dates: copy them from DATES. "tonight" is today. "Monday", "on Monday" and "next Monday" are the first Monday after today. "Monday after next" is 7 days later. For a class they missed, a weekday is the last day with that class in CLASSES, and with no day given it is the most recent day with that class. Leave date out when they give none.
- Times are 24 hour "HH:MM". "at 1" to "at 7" with no am/pm is the afternoon. "noon" is 12:00. "morning" is 09:00, "afternoon" 14:00, "evening" 19:00, "tonight" 21:00. Leave time out when they give none.
- "after Isha", "before Maghrib", "at Asr", "after Jumu'ah" or "after Friday prayer": set time_ref (after_isha, before_maghrib, at_asr, after_dhuhr) and leave time out. Never work out prayer times yourself.
- Classes (CLASSES) and blocks (EVENTS) repeat weekly; for one day of them use change_occurrence. Skipping a class only changes their plan: it is not attendance, so never add mark_attendance for it.
- If a request is not about their planner (a joke, a general question), give no actions and say in "reply" that you only change their planner.
- Keep "reply" under 20 words, calm, no exclamation marks. Leave it out when you propose actions.\
"""

FULL_DAYS = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
DATE_COUNT = 15              # yesterday and the next 13 days
RECENT_DAYS = 7              # classes looked back over, for "I missed ..."
CLASS_KINDS = ("lecture", "lab", "course")


# --------------------------------------------------------------------------
# Context
# --------------------------------------------------------------------------

def _clip(text, limit: int = TITLE_CHARS) -> str:
    text = " ".join(str(text or "").replace('"', "'").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def course_nicknames(course: dict, by_code: dict) -> list[str]:
    """What a student would call this course, derived from the user's own courses by
    ``assistant_rules.derive_aliases`` (a lab: "<name> lab")."""
    aliases = rules.derive_aliases(list(by_code.values()))
    if course["kind"] == "lab":
        base = by_code.get(re.sub(r"\s*L$", "", course["code"].upper()))
        names = aliases.get(base["code"].upper(), []) if base else []
        return [f"{n} lab" for n in names[:2]]
    return list(aliases.get(course["code"].upper(), []))[:4]


def _day_label(day: date) -> str:
    return f"{when.DAY_NAMES[rc.dow(day)]} {day.day} {when.MONTH_NAMES[day.month - 1]}"


def dates_table(today: date) -> str:
    out = []
    for offset in range(-1, DATE_COUNT - 1):
        day = today + timedelta(days=offset)
        mark = {-1: " (yesterday)", 0: " (today)", 1: " (tomorrow)"}.get(offset, "")
        out.append(f"{_day_label(day)}{mark}={rc.fmt_date(day)}")
    return " | ".join(out)


def class_lines(rctx: "rules.Ctx") -> tuple[str, dict[str, list[tuple[date, dict]]]]:
    """Recent classes, newest day first, with the event id the model must use. Also
    ``{course code: [(day, occurrence)]}`` for the worked examples."""
    lines, by_course = [], {}
    for back in range(RECENT_DAYS + 1):
        day = rctx.today - timedelta(days=back)
        found = []
        for course in rctx.courses:
            for occ in rctx.occurrences(course, day):
                found.append((occ["start"][11:16], course, occ))
                by_course.setdefault(course["code"], []).append((day, occ))
        if found:
            found.sort(key=lambda row: row[0])
            lines.append(f"{rc.fmt_date(day)} {when.DAY_NAMES[rc.dow(day)]}: " + "; ".join(
                f"#{occ['event_id']} {course['code']} {hm}" for hm, course, occ in found))
    return "\n".join(lines) or "none", by_course


def _due_text(value) -> str:
    if not value:
        return ""
    text = str(value)
    return text[:10] if text[11:16] in ("", "23:59") else f"{text[:10]} {text[11:16]}"


def course_lines(rctx: "rules.Ctx") -> str:
    by_code = {c["code"].upper(): c for c in rctx.courses}
    out = []
    for course in rctx.courses:
        names = course_nicknames(course, by_code)
        out.append(f"{course['id']} | {course['code']} | {_clip(course['title'], 45)}"
                   + (f" | also: {', '.join(names)}" if names else ""))
    return "\n".join(out) or "none"


def assessment_lines(rctx: "rules.Ctx") -> str:
    """Upcoming graded work (all of it, nearest first); the cap keeps the prompt short."""
    rows = sorted(rctx.assessments, key=lambda a: a["due"] or "9")[:MAX_PER_SECTION["assessments"]]
    out = []
    for a in rows:
        course = rctx.by_id.get(a["course_id"])
        out.append(f"{a['id']} | {course['code'] if course else '?'} {a['type']} | {_clip(a['title'])} | due {_due_text(a['due'])}")
    return "\n".join(out) or "none"


def task_lines(rctx: "rules.Ctx") -> str:
    """Open tasks, soonest due first (undated last), at most ``MAX_PER_SECTION['tasks']``."""
    rows = sorted(rctx.tasks, key=lambda t: (not t["due"], t["due"] or "", -(t["consequence"] or 0), t["id"]))
    out = []
    for t in rows[:MAX_PER_SECTION["tasks"]]:
        course = rctx.by_id.get(t["course_id"]) if t["course_id"] else None
        due = _due_text(t["due"])
        out.append(f"{t['id']} | {_clip(t['title'])}" + (f" | {course['code']}" if course else "")
                   + (f" | due {due}" if due else ""))
    return "\n".join(out) or "none"


def _schedule(event: dict) -> str:
    days = " ".join(when.DAY_NAMES[int(d)] for d in sorted(event.get("days_of_week") or [], key=int))
    return f"every {days} {event['start'][11:16]}-{event['end'][11:16]}" if days else "every week"


def event_lines(rctx: "rules.Ctx") -> str:
    """One-off events from yesterday to 30 days ahead, and repeating ones that are not classes."""
    start, end = rctx.today - timedelta(days=1), rctx.today + timedelta(days=30)
    out = []
    for e in sorted(rctx.events, key=lambda e: e["start"]):
        if e["kind"] in CLASS_KINDS:
            continue
        if e["recurrence"] == "weekly":
            out.append(f"{e['id']} | {_clip(e['title'])} | repeats {_schedule(e)}")
            continue
        try:
            day = rc.parse_dt(e["start"]).date()
        except ValueError:
            continue
        if start <= day <= end:
            out.append(f"{e['id']} | {_clip(e['title'])} | {rc.fmt_date(day)}" + (" all day" if e["all_day"] else f" {e['start'][11:16]}"))
    return "\n".join(out[:MAX_PER_SECTION["events"]]) or "none"


def prayer_lines(today: date, settings: dict | None = None) -> str:
    """Today's and tomorrow's prayer times, or a note that prayer blocks are off in the user's settings."""
    if settings is not None and not settings.get("prayer_blocks"):
        return "not enabled"
    location = engine.prayer_location(settings or {})
    if location is None:
        return "no location set (do not guess prayer times; the user chooses a city in Settings)"
    method, asr = engine.setting(settings, "prayer_method"), engine.setting(settings, "prayer_asr")
    out = []
    for offset in (0, 1):
        day = today + timedelta(days=offset)
        times = prayer.times_for(day, location, method, asr)
        out.append(f"{when.DAY_NAMES[rc.dow(day)]} {rc.fmt_date(day)}: " + ", ".join(
            f"{name.lower()} {times[name]:%H:%M}" for name in prayer.PRAYERS))
    return "\n".join(out)


def build_context(conn, now: datetime) -> dict:
    """``{text, rctx, by_course}``: the CONTEXT block for the system message, the rules context it
    was built from and the recent classes per course (for the worked examples)."""
    rctx = rules.Ctx(conn, now)
    classes, by_course = class_lines(rctx)
    text = "\n".join([
        "CONTEXT",
        "DATES (copy dates from here):", dates_table(rctx.today),
        "COURSES (id | code | title | also called):", course_lines(rctx),
        "CLASSES, newest first (#event id, course, time):", classes,
        "ASSESSMENTS, graded work not yet handed in (id | course type | title | due):", assessment_lines(rctx),
        "TASKS, open (id | title | course | due):", task_lines(rctx),
        "EVENTS (id | title | when; 'repeats' = every week):", event_lines(rctx),
        "PRAYERS (local time, if enabled):", prayer_lines(rctx.today, rctx.settings),
    ])
    return {"text": text, "rctx": rctx, "by_course": by_course}


# --------------------------------------------------------------------------
# Worked examples, written with the user's own ids and dates
# --------------------------------------------------------------------------

def _json(obj: dict) -> str:
    """A worked answer as the model should write it: fields in schema order, and "said" only when there is
    more than one action (for one, the code uses the whole sentence)."""
    acts = obj.get("actions") or []
    ordered = [{k: a[k] for k in ACTION_ORDER if k in a and not (k == "said" and len(acts) == 1)} for a in acts]
    return json.dumps({**{k: v for k, v in obj.items() if k != "actions"}, "actions": ordered},
                      separators=(",", ":"), ensure_ascii=False)


class _Facts:
    """What the examples need to look up. A lookup that fails returns None and the example is left out."""

    def __init__(self, info: dict, now: datetime):
        self.rctx = info["rctx"]
        self.by_course = info["by_course"]
        self.now = now
        self.by_code = {c["code"].upper(): c for c in self.rctx.courses}

    def day(self, phrase: str) -> str | None:
        found = when.resolve_date(phrase, self.now, self.rctx.settings)
        return rc.fmt_date(found) if found else None

    def nickname(self, course: dict) -> str:
        names = course_nicknames(course, self.by_code)
        return names[0] if names else course["code"]

    def lecture(self, turn: int = 0) -> dict | None:
        """One of the user's lecture courses; different turns give different courses when there are several."""
        lectures = [c for c in self.rctx.courses if c["kind"] == "lecture"]
        return lectures[turn % len(lectures)] if lectures else None

    def recent_lectures(self) -> list[tuple[dict, date, dict]]:
        """``(course, day, occurrence)`` for each lecture course with a recent class, its newest one."""
        return [(c, *self.by_course[c["code"]][0]) for c in self.rctx.courses
                if c["kind"] == "lecture" and c["code"] in self.by_course]

    def tasks(self) -> list[dict]:
        """Open tasks the user wrote, soonest due first."""
        mine = [t for t in self.rctx.tasks if t["source"] != "engine"]
        return sorted(mine, key=lambda t: (not t["due"], t["due"] or "", t["id"]))

    @staticmethod
    def words(title: str, count: int = 3) -> str:
        found = [w for w in re.findall(r"[A-Za-z0-9']+", title.lower()) if w not in ("every", "all", "the", "a", "an", "for", "of")]
        return " ".join(found[:count])


def _shot_quiz(f: _Facts):
    course = f.lecture(0)
    day = f.day("on tuesday")
    if not course or not day:
        return None
    said = f"{f.nickname(course)} quiz on tuesday at two"
    return said, {"actions": [{"op": "add_assessment", "course_id": course["id"], "type": "quiz", "title": "Quiz",
                               "date": day, "time": "14:00", "said": said}]}


def _shot_task_prayer(f: _Facts):
    course = f.lecture(1)
    day = f.day("tomorrow")
    if not course or not day:
        return None
    said = f"remind me to revise {f.nickname(course)} tomorrow after isha for forty five minutes"
    return said, {"actions": [{"op": "add_task", "title": f"Revise {f.nickname(course)}", "course_id": course["id"],
                               "date": day, "time_ref": "after_isha", "estimate_min": 45, "said": said}]}


def _shot_missed_and_wiped(f: _Facts):
    recent = f.recent_lectures()
    if not recent:
        return None
    course, day, occ = recent[0]
    word = {0: "today", 1: "yesterday"}.get((f.rctx.today - day).days)
    word = word or f"on {FULL_DAYS[rc.dow(day)]}"
    first, second = f"i missed {f.nickname(course)} {word}", "and im exhausted"
    return f"{first} {second}", {"actions": [
        {"op": "mark_attendance", "target": {"source": "event", "id": occ["event_id"]}, "date": rc.fmt_date(day),
         "status": "absent", "said": first},
        {"op": "set_mode", "mode": "mvd", "said": second}]}


def _shot_missed(f: _Facts):
    recent = f.recent_lectures()
    older = [row for row in recent if (f.rctx.today - row[1]).days > 1]
    if not older:
        return None
    course, day, occ = next((row for row in older if row[0]["id"] != recent[0][0]["id"]), older[0])
    said = f"i was not in {f.nickname(course)} on {FULL_DAYS[rc.dow(day)]}"
    return said, {"actions": [{"op": "mark_attendance", "target": {"source": "event", "id": occ["event_id"]},
                               "date": rc.fmt_date(day), "status": "absent"}]}


def _shot_due(f: _Facts):
    course = f.lecture(2)
    day = f.day("on wednesday")
    if not course or not day:
        return None
    said = f"{f.nickname(course)} assignment two is due on wednesday"
    return said, {"actions": [{"op": "add_assessment", "course_id": course["id"], "type": "assignment",
                               "title": "Assignment 2", "date": day, "said": said}]}


def _shot_offtopic(f: _Facts):
    return "tell me something funny", {"reply": "I only change your planner.", "actions": []}


def _shot_move(f: _Facts):
    mine = f.tasks()
    day = f.day("on sunday")
    if not mine or not day:
        return None
    task = mine[0]
    said = f"move {f.words(task['title'])} to sunday"
    return said, {"actions": [{"op": "reschedule", "target": {"source": "task", "id": task["id"]}, "date": day,
                               "said": said}]}


def _shot_move_by_id(f: _Facts):
    mine = f.tasks()
    day = f.day("on wednesday")
    if not mine or not day:
        return None
    said = f"push task #{mine[-1]['id']} to wednesday"
    return said, {"actions": [{"op": "reschedule", "target": {"source": "task", "id": mine[-1]["id"]}, "date": day,
                               "said": said}]}


def _shot_done(f: _Facts):
    mine = f.tasks()
    if len(mine) < 2:
        return None
    task = mine[1]
    said = f"done with {f.words(task['title'])}"
    return said, {"actions": [{"op": "complete_task", "target": {"source": "task", "id": task["id"]}, "said": said}]}


def _shot_submitted(f: _Facts):
    rows = sorted(f.rctx.assessments, key=lambda a: a["due"] or "")
    if not rows:
        return None
    a = rows[0]
    course = f.rctx.by_id[a["course_id"]]
    said = f"i submitted the {f.nickname(course)} {a['type'].replace('_', ' ')}"
    return said, {"actions": [{"op": "mark_assessment", "target": {"source": "assessment", "id": a["id"]},
                               "status": "submitted", "said": said}]}


def _shot_event(f: _Facts):
    day = f.day("on thursday")
    if not day:
        return None
    said = "dinner with the team on thursday at seven"
    return said, {"actions": [{"op": "add_event", "title": "Dinner with the team", "date": day, "time": "19:00",
                               "said": said}]}


def _shot_weekly(f: _Facts):
    course = f.lecture(3)
    if not course or course["code"] not in f.by_course:
        return None
    event = next((e for e in f.rctx.events if e.get("course_id") == course["id"] and e["recurrence"] == "weekly"), None)
    day = f.day("tomorrow")
    if not event or not day:
        return None
    said = f"skip {f.nickname(course)} lecture tomorrow"
    return said, {"actions": [{"op": "change_occurrence", "event_title": course["code"], "date": day, "action": "skip",
                               "said": said}]}


def _shot_block(f: _Facts):
    day = f.day("tomorrow")
    if not day:
        return None
    said = "work tomorrow from 3 to 6"
    return said, {"actions": [{"op": "add_event", "title": "Work", "kind": "work", "category": "personal", "date": day,
                               "time": "15:00", "end_time": "18:00", "said": said}]}


def _shot_research(f: _Facts):
    day = f.day("on thursday")
    if not day:
        return None
    said = "write up the lab report notes by thursday"
    return said, {"actions": [{"op": "add_task", "title": "Write up the lab report notes", "category": "research",
                               "date": day, "said": said}]}


def _shot_occurrence(f: _Facts):
    weekly = [e for e in f.rctx.events if e["recurrence"] == "weekly" and e["kind"] not in CLASS_KINDS]
    day = f.day("today")
    if not weekly or not day:
        return None
    event = weekly[0]
    said = f"skip today's {f.words(event['title'], 1)}"
    return said, {"actions": [{"op": "change_occurrence", "event_title": event["title"], "date": day, "action": "skip",
                               "said": said}]}


def _shot_question(f: _Facts):
    return "push it to monday", {"question": "Which one do you want to move?", "actions": []}


def _shot_what_now(f: _Facts):
    return "um what should i do now", {"actions": [{"op": "what_now", "said": "what should i do now"}]}


SHOTS = (_shot_quiz, _shot_task_prayer, _shot_missed_and_wiped, _shot_missed, _shot_due, _shot_move, _shot_move_by_id, _shot_done,
         _shot_submitted, _shot_event, _shot_block, _shot_research, _shot_occurrence, _shot_weekly, _shot_question, _shot_offtopic, _shot_what_now)


def few_shots(info: dict, now: datetime) -> list[dict]:
    """The worked examples as chat messages, in the order of ``SHOTS``."""
    facts = _Facts(info, now)
    messages = []
    for build in SHOTS:
        shot = build(facts)
        if shot:
            messages += [{"role": "user", "content": f'SAID: "{shot[0]}"'},
                         {"role": "assistant", "content": _json(shot[1])}]
    return messages


def user_message(now: datetime, rctx: "rules.Ctx", text: str) -> str:
    return (f"NOW: {when.DAY_NAMES[rc.dow(now.date())]} {rc.fmt_date(now.date())} {now:%H:%M} local time "
            f"(today for Compass is {when.DAY_NAMES[rc.dow(rctx.today)]} {rc.fmt_date(rctx.today)})\n"
            f'SAID: "{text}"')


def build_messages(conn, now: datetime, text: str) -> list[dict]:
    info = build_context(conn, now)
    system = SYSTEM_RULES + "\n\n" + info["text"]
    return [{"role": "system", "content": system}, *few_shots(info, now),
            {"role": "user", "content": user_message(now, info["rctx"], text)}]


# --------------------------------------------------------------------------
# The model's answer
# --------------------------------------------------------------------------

class BadOutput(Exception):
    """The model's text is not JSON, or not the shape ``SCHEMA`` describes."""


def _json_object(content: str) -> dict:
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        value = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise BadOutput("not JSON") from None
        try:
            value = json.loads(text[start:end + 1])
        except ValueError:
            raise BadOutput("not JSON") from None
    if not isinstance(value, dict):
        raise BadOutput("not an object")
    return value


def _text(value, limit: int = 300) -> str | None:
    return " ".join(value.split())[:limit] or None if isinstance(value, str) else None


def parse_output(content: str) -> dict:
    """The model's text as ``{reply, question, actions}``, each action ``{op, fields, said}``.

    Raises ``BadOutput`` for text that is not JSON, an ``actions`` list that is missing or
    malformed, or an ``op`` outside the list. Fields an op does not read are dropped, and
    empty ones (``null``, ``""``) are left out, as ``actions`` does.
    """
    data = _json_object(content)
    raw = data.get("actions")
    if raw is None and "op" in data:
        raw = [data]                                   # a bare action
    if not isinstance(raw, list):
        raise BadOutput("actions: missing")
    out = []
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("op") not in OPS:
            raise BadOutput(f"unknown op: {entry.get('op') if isinstance(entry, dict) else entry!r}")
        op = entry["op"]
        fields = {}
        for key in OP_FIELDS[op]:
            value = entry.get(key)
            if value is None or value == "":
                continue
            fields[key] = value
        allowed_kinds = {"add_event": EVENT_KINDS, "add_task": db.TASK_KINDS}.get(op)
        if "kind" in fields and allowed_kinds and fields["kind"] not in allowed_kinds:
            del fields["kind"]                             # "gym" is not a kind; the default is fine
        target = fields.get("target")
        if "target" in fields and not (isinstance(target, dict) and target.get("source") in TARGET_SOURCES
                                       and isinstance(target.get("id"), int) and not isinstance(target.get("id"), bool)):
            raise BadOutput("target: needs a source and an id")
        said = _text(entry.get("said"))
        out.append({"op": op, "fields": fields, "said": said})
    return {"reply": _text(data.get("reply"), 200), "question": _text(data.get("question"), 200), "actions": out}
