r"""Manual eval of the local model behind Tell Compass (V3-DESIGN 6 and 7, step 3). The maintainer runs it; it picks D1.

    python tools\assistant_eval.py                       # both models from D1, then the parser, on the same phrases
    python tools\assistant_eval.py --model qwen3:8b      # one model (repeat --model for more)
    python tools\assistant_eval.py --list                # print the phrases and what each should become, no model call
    python tools\assistant_eval.py --verbose --json out.json

What it does:
  * builds a scratch in-memory planner (example courses, a weekly timetable, graded work and tasks) on a fixed
    clock, Fri 16 Oct 2026 10:00, so the expected dates are fixed. It never opens ~/.compass;
  * says each phrase the way Win+H would give it (no punctuation, fillers, words for numbers, nicknames);
  * for each model, asks it through app.assistant.model_propose (the same prompt, schema and date/time
    checks as the app), then validates every action with app.actions.validate. A phrase is correct only when the
    actions are exactly the expected ones, every field named in the expectation matches, and nothing else was proposed;
  * also scores the rule parser on the same phrases, and "chain": what the app would show (model first, then the
    parser when the model fails or has nothing).

Only talks to Ollama on 127.0.0.1:11434 (app.ollama refuses any other host). It does not pull, delete or change models.

D1 pass mark (V3-DESIGN 6): at least 90% fully correct, nothing wrong that the preview would not catch, and p95
under 4 s once loaded. The smaller model wins a tie.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import actions, assistant, assistant_prompt, assistant_rules, db, ollama   # noqa: E402

NOW = datetime(2026, 10, 16, 10, 0)          # Friday morning, local time
DEFAULT_MODELS = ("qwen3:8b", "qwen3.5:4b")
PASS_ACCURACY = 0.90
PASS_P95_SECONDS = 4.0


# --------------------------------------------------------------------------
# The scratch planner
# --------------------------------------------------------------------------

#: code, title, kind, instructor: made-up example courses (the nicknames the phrases use come from the titles)
COURSES = (
    ("ENG 602", "Modern Poetry and Visual Culture", "lecture", "Dr. Lee"),
    ("EC 605", "Organic Chemistry", "lecture", "Dr. Rivera"),
    ("EC 605 L", "Organic Chemistry Lab", "lab", "Dr. Kim"),
    ("SW 610", "Marine Ecology and Conservation", "lecture", "Dr. Morgan"),
    ("SW 612", "Hydraulic Control Systems", "lecture", "Dr. Taylor"),
    ("SW 612 L", "Hydraulic Control Systems Lab", "lab", "Dr. Shah"),
    ("SW 614", "Thermal Systems", "lecture", "Dr. Taylor"),
    ("SW 614 L", "Thermal Systems Lab", "lab", "Dr. Ortiz"),
    ("BHV 650", "Consumer Behavior", "lecture", "Dr. Chen"),
)
#: code, days (0 = Sunday), start, end, kind
TIMETABLE = (
    ("SW 610", [0, 2, 5], "10:00", "10:50", "lecture"),
    ("SW 612", [1, 3], "10:00", "10:50", "lecture"),
    ("SW 612 L", [3], "13:00", "14:50", "lab"),
    ("SW 614", [0, 2], "11:00", "11:50", "lecture"),
    ("SW 614 L", [5], "13:00", "14:50", "lab"),
    ("EC 605", [1, 3], "09:00", "09:50", "lecture"),
    ("EC 605 L", [2], "15:00", "16:50", "lab"),
    ("ENG 602", [0, 2, 4], "12:00", "12:50", "lecture"),
    ("BHV 650", [0, 3], "14:00", "14:50", "lecture"),
)
#: code, type, title, due, weight
ASSESSMENTS = (
    ("SW 612", "quiz", "Quiz 3", "2026-10-19T13:00", None),
    ("SW 614", "assignment", "Assignment 2", "2026-10-22T23:59", 10),
    ("SW 614", "quiz", "Quiz 2", "2026-10-14T13:00", None),
    ("SW 612 L", "lab_report", "Lab 5", "2026-10-21T23:59", None),
    ("EC 605 L", "lab_report", "Lab 6", "2026-10-25T23:59", None),
    ("ENG 602", "presentation", "Presentation 1", "2026-10-28T10:00", 15),
    ("BHV 650", "exam", "Online Exam 2", "2026-10-30T10:00", 20),
)
#: Repeating blocks that are not classes: title, days (0 = Sunday), start, end, category
WEEKLY_BLOCKS = (
    ("Lab hours", [0, 2], "14:00", "16:00", "research"),
    ("Weekend job", [6], "10:00", "16:00", "personal"),
)
TASKS = (
    ("Read chapter 4 of the textbook", "academic", "EC 605", "2026-10-20T23:59", "reading"),
    ("Email Dr. Lee the lab results", "research", None, "2026-10-18T23:59", "admin"),
    ("Print the poster for the club fair", "club", None, "2026-10-21T23:59", "admin"),
    ("Confirm the venue for the club design workshop (22 Oct)", "club", None, "2026-10-19T23:59", "admin"),
    ("Weekly progress report", "research", None, "2026-10-22T23:59", "deliverable"),
    ("Certification study session (20-30 min)", "career", None, None, "study"),
    ("Audit missed work and the next deadline of every course", "academic", None, "2026-10-17T23:59", "recovery"),
)
#: title, category, date: one-off all-day events
EVENTS = (
    ("Club Design Workshop", "club", "2026-10-22"),
)


#: The example student studies Sunday to Thursday and sleeps late; the app's own defaults are neutral.
EXAMPLE_SETTINGS = {"wake_time": "08:00", "sleep_time": "00:30", "class_days": [0, 1, 2, 3, 4],
                    "term_end": "2026-12-17", "review_day": 6,
                    "weekly_targets": {"academic_blocks": [5, 8], "club_blocks": [2, 3], "skill_sessions": [1, 1],
                                       "planning_min": 15}}


def seed_example(conn, now: datetime = NOW) -> dict:
    """Fill ``conn`` with the example settings, courses, one-off events and tasks; returns ``{code: course row}``."""
    with conn:
        for key, value in {**db.SETTING_DEFAULTS, **EXAMPLE_SETTINGS}.items():
            db.write_setting(conn, key, value)
        for code, title, kind, instructor in COURSES:
            db.insert_row(conn, "courses", {"code": code, "title": title, "kind": kind, "instructor": instructor,
                                            "standing": "unknown"}, now)
    course = {c["code"]: c for c in db.select_rows(conn, "courses")}
    with conn:
        for title, category, day in EVENTS:
            db.insert_row(conn, "events", {"title": title, "category": category, "kind": "event", "all_day": 1,
                                           "start": f"{day}T00:00", "end": f"{day}T23:59"}, now)
        for title, category, code, due, kind in TASKS:
            db.insert_row(conn, "tasks", {"title": title, "category": category, "kind": kind,
                                          "source": "manual", **({"due": due} if due else {}),
                                          **({"course_id": course[code]["id"]} if code else {})}, now)
    return course


def build_fixture(now: datetime = NOW):
    """``(conn, refs)``: an in-memory planner and a lookup for the ids the phrases name."""
    conn = db.connect(":memory:")
    db.migrate(conn)
    course = seed_example(conn, now)
    with conn:
        for code, days, start, end, kind in TIMETABLE:
            db.insert_row(conn, "events", {
                "title": f"{code} {kind.title()}", "course_id": course[code]["id"], "kind": kind,
                "start": "2026-10-11T" + start, "end": "2026-10-11T" + end, "recurrence": "weekly",
                "days_of_week": days}, now)
        for code, kind, title, due, weight in ASSESSMENTS:
            row = {"course_id": course[code]["id"], "type": kind, "title": f"{code} {title}", "due": due}
            if weight is not None:
                row["weight"] = weight
            db.insert_row(conn, "assessments", row, now)
        for title, days, start, end, category in WEEKLY_BLOCKS:
            db.insert_row(conn, "events", {
                "title": title, "kind": "work", "category": category, "start": "2026-10-11T" + start,
                "end": "2026-10-11T" + end, "recurrence": "weekly", "days_of_week": days}, now)
    return conn, Refs(conn)


class Refs:
    """Ids by name, so a phrase can say "the workshop task" without a hard-coded number."""

    def __init__(self, conn):
        self.conn = conn
        self.courses = {c["code"]: c["id"] for c in db.select_rows(conn, "courses")}

    def find(self, table: str, column: str, needle: str, **where) -> int:
        clause = "".join(f" AND {k} = ?" for k in where)
        row = self.conn.execute(f"SELECT id FROM {table} WHERE {column} LIKE ?{clause} ORDER BY id LIMIT 1",
                                (f"%{needle}%", *where.values())).fetchone()
        if row is None:
            raise LookupError(f"{table}.{column} ~ {needle}")
        return row[0]

    def task(self, needle: str) -> int:
        return self.find("tasks", "title", needle)

    def assessment(self, needle: str) -> int:
        return self.find("assessments", "title", needle)

    def event(self, needle: str) -> int:
        return self.find("events", "title", needle)


# --------------------------------------------------------------------------
# The phrases
# --------------------------------------------------------------------------
# Each is (what the user says, what it should become). An expected action is {op, ...fields} compared to the
# VALIDATED action: course (a code), type, date, time, time_ref, end_time, status, mode, weight, minutes,
# all_day, title_has (any of these words), target (kind, name). "none" means no change may be proposed,
# "question" means it must ask, "refuse" means nothing that could be applied (the weekly class rule).

def T(name):
    return ("task", name)


def A(name):
    return ("assessment", name)


def E(name):
    return ("event", name)


def phrases(R: Refs) -> list[dict]:
    def say(text, *expect, **kw):
        return {"say": text, "expect": list(expect), **kw}

    def klass(code, day):
        """The event of the weekly class ``code`` (the ``TIMETABLE`` row) as an event target."""
        return ("event", f"{code} {'Lab' if code.endswith(' L') else 'Lecture'}")

    ref_task = R.task("Print the poster")
    ref_assessment = R.assessment("Assignment 2")
    ref_event = R.event("SW 612 Lecture")
    return [
        # ---- graded work
        say("chemistry quiz next monday at one", {"op": "add_assessment", "course": "EC 605", "type": "quiz", "date": "2026-10-19", "time": "13:00"}),
        say("uh i have a hydraulics exam on the twenty fifth of october at ten", {"op": "add_assessment", "course": "SW 612", "type": "exam", "date": "2026-10-25", "time": "10:00"}),
        say("TS lab report is due thursday end of day", {"op": "add_assessment", "course": "SW 614 L", "type": "lab_report", "date": "2026-10-22", "time": "23:59"}),
        say("consumer midterm monday after next at nine", {"op": "add_assessment", "course": "BHV 650", "type": "midterm", "date": "2026-10-26", "time": "09:00"}),
        say("english presentation on the twenty eighth of october", {"op": "add_assessment", "course": "ENG 602", "type": "presentation", "date": "2026-10-28"}),
        say("marine ecology quiz tomorrow at three", {"op": "add_assessment", "course": "SW 610", "type": "quiz", "date": "2026-10-17", "time": "15:00"}),
        say("SW six twelve assignment due next wednesday", {"op": "add_assessment", "course": "SW 612", "type": "assignment", "date": "2026-10-21"}),
        say("chemistry lab quiz tuesday at 2 pm", {"op": "add_assessment", "course": "EC 605 L", "type": "quiz", "date": "2026-10-20", "time": "14:00"}),
        say("hydraulics lab report due sunday before maghrib", {"op": "add_assessment", "course": "SW 612 L", "type": "lab_report", "date": "2026-10-18", "time_ref": "before_maghrib"}),
        say("bhv six fifty project is worth fifteen percent due the thirtieth of october", {"op": "add_assessment", "course": "BHV 650", "type": "project", "date": "2026-10-30", "weight": 15}),
        # ---- tasks
        say("remind me to study thermal systems tomorrow after isha", {"op": "add_task", "course": "SW 614", "date": "2026-10-17", "time_ref": "after_isha"}),
        say("add a task read chapter five of chemistry by thursday", {"op": "add_task", "course": "EC 605", "date": "2026-10-22", "title_has": ["chapter"]}),
        say("i need to email doctor lee about the report on sunday", {"op": "add_task", "date": "2026-10-18", "category": "research", "title_has": ["email", "lee"]}),
        say("todo buy filament for the workshop", {"op": "add_task", "title_has": ["filament"]}),
        say("study hydraulics for an hour on monday at 7 pm", {"op": "add_task", "course": "SW 612", "date": "2026-10-19", "time": "19:00", "minutes": 60}),
        say("revise marine ecology tonight after maghrib for forty five minutes", {"op": "add_task", "course": "SW 610", "date": "2026-10-16", "time_ref": "after_maghrib", "minutes": 45}),
        # ---- events
        say("workshop with the dean on tuesday at four", {"op": "add_event", "date": "2026-10-20", "time": "16:00", "title_has": ["workshop", "dean"]}),
        say("dinner with the club team on saturday at eight pm", {"op": "add_event", "date": "2026-10-17", "time": "20:00", "category": "club", "title_has": ["dinner"]}),
        say("meeting with doctor lee thursday from ten to eleven", {"op": "add_event", "date": "2026-10-22", "time": "10:00", "end_time": "11:00", "category": "research", "title_has": ["meeting", "lee"]}),
        say("i have a dentist appointment tomorrow at nine", {"op": "add_event", "date": "2026-10-17", "time": "09:00", "title_has": ["dentist"]}),
        say("club board meeting after maghrib on wednesday", {"op": "add_event", "date": "2026-10-21", "time_ref": "after_maghrib", "category": "club", "title_has": ["board", "club"]}),
        # ---- work that is not a course
        say("job on saturday from two to six", {"op": "add_event", "kind": "work", "date": "2026-10-17", "time": "14:00", "end_time": "18:00"}),
        say("two hours of lab work tomorrow evening", {"op": "add_event", "kind": "work", "date": "2026-10-17", "time": "19:00", "end_time": "21:00"}),
        say("remind me to send the lab update to doctor lee by thursday", {"op": "add_task", "category": "research", "date": "2026-10-22", "title_has": ["lab", "lee", "update"]}),
        say("club directors meeting on monday at six", {"op": "add_event", "category": "club", "date": "2026-10-19", "time": "18:00"}),
        say("gym tomorrow from five to six", {"op": "add_event", "category": "personal", "date": "2026-10-17", "time": "17:00", "end_time": "18:00"}),
        say("buy groceries by saturday", {"op": "add_task", "category": "personal", "date": "2026-10-17", "title_has": ["grocer"]}),
        say("skip todays lab", {"op": "change_occurrence", "event_title": "Lab hours", "action": "skip", "date": "2026-10-16"}),
        say("no job this saturday", {"op": "change_occurrence", "event_title": "Weekend job", "action": "skip", "date": "2026-10-17"}),
        say("move todays lab to five", {"op": "change_occurrence", "event_title": "Lab hours", "action": "move", "date": "2026-10-16", "new_start": "17:00"}),
        # ---- missed and late
        say("i missed marine ecology today", {"op": "mark_attendance", "target": klass("SW 610", None), "date": "2026-10-16", "status": "absent"}),
        say("uh i missed the TS lab today", {"op": "mark_attendance", "target": klass("SW 614 L", None), "date": "2026-10-16", "status": "absent"}),
        say("i skipped hydraulics on wednesday", {"op": "mark_attendance", "target": klass("SW 612", None), "date": "2026-10-14", "status": "absent"}),
        say("i was late to chemistry on wednesday", {"op": "mark_attendance", "target": klass("EC 605", None), "date": "2026-10-14", "status": "late"}),
        say("missed chemistry monday", {"op": "mark_attendance", "target": klass("EC 605", None), "date": "2026-10-12", "status": "absent"}),
        say("i was absent from english yesterday", {"op": "mark_attendance", "target": klass("ENG 602", None), "date": "2026-10-15", "status": "absent"}),
        # ---- move
        say("move the workshop task to sunday", {"op": "reschedule", "target": T("Confirm the venue"), "date": "2026-10-18"}),
        say("push the hydraulics quiz to tuesday", {"op": "reschedule", "target": A("SW 612 Quiz 3"), "date": "2026-10-20"}),
        say("move the club workshop to the twenty ninth", {"op": "reschedule", "target": E("Club Design"), "date": "2026-10-29"}, or_question=True),
        say("reschedule the TS assignment to next thursday at eleven", {"op": "reschedule", "target": A("Assignment 2"), "date": "2026-10-22", "time": "11:00"}),
        say(f"move task #{ref_task} to 2026-10-18", {"op": "reschedule", "target": T("Print the poster"), "date": "2026-10-18"}, ref=True),
        say("move marine ecology lecture to wednesday", refuse=True),
        # ---- minimum day
        say("im wiped minimum day", {"op": "set_mode", "mode": "mvd"}),
        say("i am exhausted today survival mode", {"op": "set_mode", "mode": "mvd"}),
        say("ok back to normal tomorrow", {"op": "set_mode", "mode": "normal", "date": "2026-10-17"}),
        say("make sunday a minimum day", {"op": "set_mode", "mode": "mvd", "date": "2026-10-18"}),
        # ---- done with
        say("done with the workshop task", {"op": "complete_task", "target": T("Confirm the venue")}),
        say("i finished the weekly report", {"op": "complete_task", "target": T("Weekly progress report")}),
        say("um done with the certification session", {"op": "complete_task", "target": T("Certification")}),
        say(f"done with task #{ref_task}", {"op": "complete_task", "target": T("Print the poster")}, ref=True),
        # ---- submitted and missed work
        say("i submitted the thermal systems assignment", {"op": "mark_assessment", "target": A("Assignment 2"), "status": "submitted"}),
        say("handed in the hydraulics lab report", {"op": "mark_assessment", "target": A("SW 612 L Lab 5"), "status": "submitted"}),
        say("i missed the TS quiz", {"op": "mark_assessment", "target": A("SW 614 Quiz 2"), "status": "missed"}),
        say(f"submitted assessment #{ref_assessment}", {"op": "mark_assessment", "target": A("Assignment 2"), "status": "submitted"}, ref=True),
        # ---- what now
        say("what now", {"op": "what_now"}),
        say("uh what should i do right now", {"op": "what_now"}),
        say("whats next", {"op": "what_now"}),
        # ---- more than one thing
        say("chemistry quiz monday at one and i missed marine ecology today",
            {"op": "add_assessment", "course": "EC 605", "type": "quiz", "date": "2026-10-19", "time": "13:00"},
            {"op": "mark_attendance", "target": klass("SW 610", None), "date": "2026-10-16", "status": "absent"}),
        say("im wiped and move the workshop task to sunday", {"op": "set_mode", "mode": "mvd"},
            {"op": "reschedule", "target": T("Confirm the venue"), "date": "2026-10-18"}),
        say("done with the workshop task and what should i do next", {"op": "complete_task", "target": T("Confirm the venue")}, {"op": "what_now"}),
        say("hydraulics quiz tuesday at two and english presentation thursday at ten",
            {"op": "add_assessment", "course": "SW 612", "type": "quiz", "date": "2026-10-20", "time": "14:00"},
            {"op": "add_assessment", "course": "ENG 602", "type": "presentation", "date": "2026-10-22", "time": "10:00"}),
        # ---- unclear, so it should ask or do nothing
        say("move it to sunday", question=True),
        say("push the quiz to monday", question=True),
        say("tell me a joke", none=True),
    ]


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def _target(R: Refs, spec) -> dict:
    kind, name = spec
    finder = {"task": R.task, "assessment": R.assessment, "event": R.event}[kind]
    return {"source": kind, "id": finder(name)}


def _matches(R: Refs, want: dict, checked: dict) -> list[str]:
    """What differs between an expected action and a validated one (empty: they agree)."""
    if not checked["ok"]:
        return [f"invalid: {checked['error']}"]
    got, problems = checked["normalized"], []
    if checked["op"] != want["op"]:
        return [f"op {checked['op']} (wanted {want['op']})"]
    for key, value in want.items():
        if key == "op":
            continue
        if key == "course":
            ok = got.get("course_id") == R.courses[value]
        elif key == "target":
            ok = got.get("target") == _target(R, value)
        elif key in ("event_title", "action", "new_start", "category", "kind") and want["op"] == "change_occurrence":
            ok = (got.get(key) or "").lower() == value.lower() if isinstance(value, str) else got.get(key) == value
        elif key == "title_has":
            ok = any(w in (got.get("title") or "").lower() for w in value)
        elif key == "minutes":
            ok = got.get("estimate_min") == value
        elif key == "weight":
            ok = got.get("weight") is not None and float(got["weight"]) == float(value)
        else:
            ok = got.get(key) == value
        if not ok:
            problems.append(f"{key}={got.get('course_id') if key == 'course' else got.get(key)!r} (wanted {value!r})")
    if "time" not in want and "time_ref" not in want and want["op"] == "add_event" and not got.get("all_day") and not got.get("time"):
        problems.append("no time")
    return problems


def coming_check(item: dict) -> dict:
    """A request for one day of a weekly event is no change yet: compare its fields as the model gave them."""
    return {"op": item["op"], "ok": True, "normalized": item["fields"], "error": None}


def score(R: Refs, case: dict, items: list[dict], question, conn, now, coming=None) -> dict:
    """``{correct, op_correct, problems}`` for the items one engine proposed."""
    items = list(items) + list(coming or [])
    checked = [coming_check(i) if i["op"] == assistant.COMING_SOON_OP else actions.validate(i["op"], i["fields"], conn, now)
               for i in items]
    ops = sorted(i["op"] for i in items)
    if case.get("none"):
        correct = not items
        return {"correct": correct, "op_correct": correct, "problems": [] if correct else [f"proposed {ops}"]}
    if case.get("question"):
        correct = bool(question) and not items
        return {"correct": correct, "op_correct": correct, "problems": [] if correct else [f"proposed {ops or 'nothing'}"]}
    if case.get("refuse"):
        applicable = [c for c in checked if c["ok"]]
        correct = not applicable
        return {"correct": correct, "op_correct": correct, "problems": [] if correct else [f"proposed {ops}"]}
    if case.get("or_question") and question and not items:        # a task and an event both fit: asking is a good answer
        return {"correct": True, "op_correct": True, "problems": []}
    wanted = case["expect"]
    op_correct = ops == sorted(w["op"] for w in wanted)
    if len(items) != len(wanted):
        return {"correct": False, "op_correct": op_correct, "problems": [f"{len(items)} actions: {ops} (wanted {len(wanted)})"]}
    left, problems = list(checked), []
    for want in wanted:
        best = None
        for c in left:
            diff = _matches(R, want, c)
            if best is None or len(diff) < len(best[1]):
                best = (c, diff)
            if not diff:
                break
        left.remove(best[0])
        problems += [f"{want['op']}: {d}" for d in best[1]]
    return {"correct": not problems, "op_correct": op_correct, "problems": problems}


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(pct / 100 * len(ordered) + 0.5)) - 1))]


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------

def run_parser(conn, R, cases, now) -> dict:
    rows = []
    for case in cases:
        started = time.perf_counter()
        parsed = assistant_rules.parse(case["say"], conn, now)
        ms = (time.perf_counter() - started) * 1000
        rows.append({"say": case["say"], "ms": ms, **score(R, case, parsed["items"], parsed["question"], conn, now),
                     "got": [i["op"] for i in parsed["items"]] or (["question"] if parsed["question"] else [])})
    return summarize("parser", rows)


def run_model(model, conn, R, cases, now, verbose=False) -> dict:
    state = ollama.status(model)
    if not state["up"]:
        return {"label": model, "error": f"Ollama is not answering ({state['detail']})"}
    if not state["pulled"]:
        return {"label": model, "error": f"{model} is not pulled (ollama pull {model})"}
    started = time.perf_counter()
    warm = assistant.model_propose(conn, now, "what now", model, state={**state, "loaded": False})
    load_s = time.perf_counter() - started
    state["loaded"] = True
    rows, chain_rows, raw_rows, prompt_tokens = [], [], [], []
    for number, case in enumerate(cases, 1):
        started = time.perf_counter()
        attempt = assistant.model_propose(conn, now, case["say"], model, state=state)
        wall = (time.perf_counter() - started) * 1000
        if attempt["ok"]:
            result = attempt["result"]
            scored = score(R, case, result["items"], result["question"], conn, now, result["coming"])
            raw = attempt["raw"]
            raw_scored = score(R, case, [i for i in raw if i["op"] != assistant.COMING_SOON_OP], result["question"], conn, now,
                               [i for i in raw if i["op"] == assistant.COMING_SOON_OP])
            got = [i["op"] for i in result["items"] + result["coming"]] or (["question"] if result["question"] else ["nothing"])
            prompt_tokens.append(attempt["prompt_tokens"])
        else:
            scored = raw_scored = {"correct": False, "op_correct": False, "problems": [f"model failed: {attempt['reason']} {attempt['detail']}"]}
            got = [attempt["reason"]]
        rows.append({"say": case["say"], "ms": wall, "attempts": attempt.get("attempts"), "got": got, **scored})
        with mock.patch.object(assistant, "model_propose", lambda *a, **k: attempt):
            engine_name, _, chained = assistant._propose(conn, now, case["say"])
        raw_rows.append({"say": case["say"], "ms": wall, **raw_scored})
        chain_score = score(R, case, chained["items"], chained["question"], conn, now, chained.get("coming"))
        chain_rows.append({"say": case["say"], "ms": wall, "engine": engine_name, **chain_score})
        if verbose:
            mark = "ok " if scored["correct"] else "BAD"
            print(f"  {number:2d} {mark} {wall / 1000:5.2f}s  {case['say']}" + ("" if scored["correct"] else f"   -> {scored['problems']}"), flush=True)
    out = summarize(model, rows)
    out["chain"] = summarize("chain", chain_rows)
    out["raw"] = summarize("raw", raw_rows)
    out["load_s"] = load_s if warm["ok"] else None
    out["prompt_tokens"] = int(statistics.median(prompt_tokens)) if prompt_tokens else None
    out["parser_used"] = sum(1 for r in chain_rows if r["engine"] == "parser")
    return out


def summarize(label: str, rows: list[dict]) -> dict:
    times = [r["ms"] / 1000 for r in rows]
    return {"label": label, "n": len(rows), "correct": sum(r["correct"] for r in rows),
            "op_correct": sum(r["op_correct"] for r in rows),
            "accuracy": sum(r["correct"] for r in rows) / len(rows) if rows else 0.0,
            "median_s": statistics.median(times) if times else 0.0, "p95_s": percentile(times, 95),
            "wrong": [{"say": r["say"], "got": r.get("got"), "problems": r["problems"]} for r in rows if not r["correct"]]}


def verdict(result: dict) -> str:
    if "error" in result:
        return "not run"
    ok = result["accuracy"] >= PASS_ACCURACY and result["p95_s"] <= PASS_P95_SECONDS
    return "PASS" if ok else "fail"


def report(results: list[dict]) -> None:
    print()
    print(f"{'engine':<14}{'correct':>10}{'accuracy':>10}{'ops only':>10}{'median':>9}{'p95':>8}  verdict")
    for r in results:
        if "error" in r:
            print(f"{r['label']:<14}  {r['error']}")
            continue
        print(f"{r['label']:<14}{r['correct']:>6}/{r['n']:<3}{r['accuracy']:>9.0%}{r['op_correct']:>7}/{r['n']:<2}"
              f"{r['median_s']:>8.2f}s{r['p95_s']:>7.2f}s  {verdict(r) if r['label'] != 'parser' else '-'}")
        if "chain" in r:
            c = r["chain"]
            print(f"{'  chain':<14}{c['correct']:>6}/{c['n']:<3}{c['accuracy']:>9.0%}   (parser answered {r['parser_used']} of {c['n']})")
            w = r["raw"]
            print(f"{'  model only':<14}{w['correct']:>6}/{w['n']:<3}{w['accuracy']:>9.0%}   (before the code's date, time, course and type checks)")
    for r in results:
        if "error" in r:
            continue
        extra = f", load {r['load_s']:.1f} s, prompt {r['prompt_tokens']} tokens" if r.get("load_s") else ""
        print(f"\n{r['label']}: wrong on {len(r['wrong'])}{extra}")
        for w in r["wrong"]:
            print(f"  - {w['say']!r}\n      got {w['got']}  {w['problems']}")
    passed = [r for r in results if r["label"] != "parser" and "error" not in r and verdict(r) == "PASS"]
    print()
    if passed:
        smaller = min(passed, key=lambda r: _size(r["label"]))
        print(f"D1: keep {smaller['label']} (it passes; the smaller model wins a tie).")
    else:
        print("D1: no model reached the pass mark. Keep the better one with the parser as the safety net, or fix the prompt.")


def _size(model: str) -> float:
    found = re.search(r":(\d+(?:\.\d+)?)b", model)
    return float(found.group(1)) if found else 99.0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Score the local model (and the rule parser) on dictated requests.")
    parser.add_argument("--model", action="append", help="model to test (repeat for more); default: the two from D1")
    parser.add_argument("--list", action="store_true", help="print the phrases and stop")
    parser.add_argument("--verbose", action="store_true", help="print one line per phrase")
    parser.add_argument("--limit", type=int, help="only the first N phrases")
    parser.add_argument("--json", help="also write the full results to this file")
    parser.add_argument("--no-parser", action="store_true", help="skip the rule parser")
    args = parser.parse_args(argv)

    conn, R = build_fixture()
    cases = phrases(R)[:args.limit] if args.limit else phrases(R)
    if args.list:
        for n, case in enumerate(cases, 1):
            want = "ask a question" if case.get("question") else "nothing" if case.get("none") else \
                "no applicable change" if case.get("refuse") else " + ".join(w["op"] for w in case["expect"])
            print(f"{n:2d}. {case['say']}  ->  {want}")
        print(f"\n{len(cases)} phrases, clock {NOW:%a %Y-%m-%d %H:%M}")
        return 0

    models = args.model or list(DEFAULT_MODELS)
    results = []
    for model in models:
        print(f"{model}: {len(cases)} phrases ...", flush=True)
        results.append(run_model(model, conn, R, cases, NOW, args.verbose))
    if not args.no_parser:
        results.append(run_parser(conn, R, cases, NOW))
    report(results)
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2), encoding="utf-8")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
