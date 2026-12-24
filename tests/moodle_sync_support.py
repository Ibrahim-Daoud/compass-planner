"""A fake Moodle for the sync tests: the anonymised fixtures in tests/fixtures/moodle answer through the same
``call(function, params)`` interface as ``moodle.Client``, and the allowlist is enforced the same way.

No test using this opens a socket: the fake never touches ``moodle._urlopen``.
"""

import copy
import json
from datetime import datetime
from pathlib import Path

from app import db, moodle
from tests import fixture_seed

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "moodle"
TERM_END = "2027-12-16"                      # the last day of the term the fixtures are in
NOW = datetime(2027, 10, 16, 15, 0)         # a Saturday afternoon, local time

# Moodle course ids of the fixtures.
BHV, EC, ENG, SW610, SW612, SW612L, SW614, SW614L = 4110, 4103, 4108, 4104, 4105, 4106, 4109, 4107
XBC, SURVEYS = 4101, 4102


def fixture(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def empty_grade_items(course_id: int) -> dict:
    return {"usergrades": [{"courseid": course_id, "userid": 4242, "gradeitems": []}], "warnings": []}


class FakeClient:
    """Answers like Moodle. ``statuses`` maps an assignment id to the name of a submission_status fixture (or a dict).
    Anything can be replaced: ``fake.handlers[function] = payload | callable(params) | an exception to raise``."""

    def __init__(self, statuses=None):
        self.calls: list[tuple[str, dict]] = []
        self.statuses = {31006: "graded", **(statuses or {})}
        self.assignments = fixture("assignments")
        self.handlers = {
            "core_webservice_get_site_info": fixture("site_info"),
            "core_course_get_enrolled_courses_by_timeline_classification": fixture("enrolled_courses"),
            "core_calendar_get_action_events_by_timesort": fixture("calendar_empty"),
            "mod_assign_get_assignments": self._assignments,
            "mod_assign_get_submission_status": self._status,
            "mod_quiz_get_quizzes_by_courses": fixture("quizzes"),
            "mod_quiz_get_user_attempts": fixture("quiz_attempts"),
            "gradereport_user_get_grade_items": self._grade_items,
            "gradereport_overview_get_course_grades": fixture("course_grades"),
        }

    # ---- the interface of moodle.Client -----------------------------------------
    def call(self, function, params=None):
        moodle.check_allowed(function)                      # the real client's rule: nothing off the list
        params = dict(params or {})
        self.calls.append((function, params))
        handler = self.handlers.get(function)
        if handler is None:
            raise moodle.MoodleError(f"Moodle refused {function} (nohandler).", "nohandler", 502)
        if isinstance(handler, Exception):
            raise handler
        return copy.deepcopy(handler(params) if callable(handler) else handler)

    # ---- helpers ---------------------------------------------------------------
    def _assignments(self, params):
        wanted = set(params.get("courseids") or [])
        data = copy.deepcopy(self.assignments)
        data["courses"] = [c for c in data["courses"] if c["id"] in wanted]
        return data

    def _status(self, params):
        found = self.statuses.get(params["assignid"], "new")
        if isinstance(found, Exception):
            raise found
        return found if isinstance(found, dict) else fixture(f"submission_status_{found}")

    def _grade_items(self, params):
        if params["courseid"] == BHV:
            return fixture("grade_items_4110")
        return empty_grade_items(params["courseid"])

    def functions(self):
        return [f for f, _ in self.calls]

    def calls_of(self, function):
        return [p for f, p in self.calls if f == function]

    def edit_assignments(self, change):
        """Change the assignment list: ``change(assignment dict, course dict)`` may edit in place."""
        for course in self.assignments["courses"]:
            for a in course["assignments"]:
                change(a, course)

    def add_assignment(self, course_id, assignment_id, name, duedate, **extra):
        course = next(c for c in self.assignments["courses"] if c["id"] == course_id)
        course["assignments"].append({
            "id": assignment_id, "cmid": assignment_id + 500000, "course": course_id, "name": name, "nosubmissions": 0,
            "submissiondrafts": 0, "duedate": duedate, "allowsubmissionsfromdate": duedate - 86400 * 7, "grade": 100,
            "timemodified": 0, "cutoffdate": 0, "gradingduedate": 0, "teamsubmission": 0, "maxattempts": -1,
            "markingworkflow": 0, "intro": "", "introformat": 1, "introattachments": [], **extra})

    def drop_assignment(self, assignment_id):
        for course in self.assignments["courses"]:
            course["assignments"] = [a for a in course["assignments"] if a["id"] != assignment_id]


def new_database():
    """A migrated in-memory database with the nine courses of the seed and nothing else."""
    conn = db.connect(":memory:")
    db.migrate(conn)
    with conn:
        fixture_seed.seed(conn, NOW)
        for table in ("tasks", "assessments", "events", "day_plans", "people", "decisions"):
            conn.execute(f"DELETE FROM {table}")
        db.write_setting(conn, "term_end", TERM_END)
        db.set_meta(conn, "moodle_hide_past", "0")     # the probe data is mostly past; tests/test_v3_postpone.py has it on
    return conn


def course_id(conn, code):
    return conn.execute("SELECT id FROM courses WHERE code = ?", (code,)).fetchone()[0]
