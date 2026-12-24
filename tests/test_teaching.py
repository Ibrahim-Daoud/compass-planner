"""Planning the writing and grading of a taught course's exam, and its route."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from app import api, db, teaching
from app.db import NotFound, ValidationError
from tests import support  # noqa: F401  (pins the time zone)

NOW = datetime(2026, 10, 18, 9, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.migrate(self.conn)
        self.course = self.add("courses", code="CS 101", title="Programming", kind="teaching")["id"]
        self.exam = self.assessment("Midterm", "2026-11-10T10:00")

    def add(self, table, **data):
        return db.insert_row(self.conn, table, data, NOW)

    def assessment(self, title, due, **kw):
        return self.add("assessments", course_id=self.course, title=title, type="midterm", due=due, **kw)["id"]

    def plan(self, exam=None, **body):
        return teaching.plan(self.conn, NOW, exam or self.exam, body)["tasks"]

    def tasks(self):
        return db.select_rows(self.conn, "tasks")

    def dues(self, tasks):
        return [t["due"] for t in tasks]


class PlanTests(Base):
    def test_two_tasks_of_the_course_a_week_each_side(self):
        tasks = self.plan()
        self.assertEqual([(t["title"], t["kind"], t["due"]) for t in tasks],
                         [("Write: Midterm", "exam_setting", "2026-11-03T23:59"),
                          ("Grade: Midterm", "grading", "2026-11-17T23:59")])
        for t in tasks:
            self.assertEqual((t["category"], t["course_id"], t["assessment_id"], t["status"], t["source"]),
                             ("academic", self.course, None, "todo", "manual"))

    def test_planning_twice_gives_two_tasks_and_updates_them(self):
        self.plan(write_min=60, grade_min=180)
        tasks = self.plan(write_by="2026-11-01", grade_by="2026-11-20")
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual(self.dues(tasks), ["2026-11-01T23:59", "2026-11-20T23:59"])
        self.assertEqual([t["estimate_min"] for t in tasks], [60, 180])     # kept when none is sent

    def test_a_repeat_without_dates_keeps_the_dates_chosen_before(self):
        self.plan(write_by="2026-11-01", grade_by="2026-11-20")
        self.assertEqual(self.dues(self.plan(grade_min=90)), ["2026-11-01T23:59", "2026-11-20T23:59"])

    def test_null_leaves_that_job_alone(self):
        tasks = self.plan(write_by=None, grade_by="2026-11-20")
        self.assertEqual([t["title"] for t in tasks], ["Grade: Midterm"])
        with self.assertRaises(ValidationError):
            self.plan(write_by="", grade_by=None)

    def test_a_finished_task_is_not_reopened_and_a_delegated_one_is_not_doubled(self):
        write, grade = self.plan()
        db.update_row(self.conn, "tasks", write["id"], {"status": "done"}, NOW)
        db.update_row(self.conn, "tasks", grade["id"], {"status": "delegated", "owner": "TA"}, NOW)
        tasks = self.plan(write_by=None, grade_by="2026-11-25")
        self.assertEqual([t["id"] for t in tasks], [grade["id"]])
        self.assertEqual(len(self.tasks()), 2)

    def test_two_exams_with_one_title_in_different_courses_stay_apart(self):
        other = self.add("courses", code="CS 102", title="Data", kind="teaching")["id"]
        exam = self.add("assessments", course_id=other, title="Midterm", type="midterm", due="2026-11-12")["id"]
        self.plan()
        self.plan(exam)
        self.assertEqual(len(self.tasks()), 4)

    def test_the_tasks_stay_when_the_exam_moves(self):
        self.plan()
        db.update_row(self.conn, "assessments", self.exam, {"due": "2026-12-01T10:00"}, NOW)
        self.assertEqual(self.dues(self.tasks()), ["2026-11-03T23:59", "2026-11-17T23:59"])


class DefaultDateTests(Base):
    def test_never_in_the_past(self):
        soon = self.assessment("Quiz", "2026-10-21T10:00")
        self.assertEqual(self.dues(self.plan(soon)), ["2026-10-18T23:59", "2026-10-28T23:59"])

    def test_nothing_to_write_once_the_date_has_passed(self):
        sat = self.assessment("Old", "2026-10-01T10:00")
        tasks = self.plan(sat)
        self.assertEqual([(t["title"], t["due"]) for t in tasks], [("Grade: Old", "2026-10-18T23:59")])

    def test_a_postponed_exam_needs_dates_given(self):
        later = self.assessment("Final", "2026-11-10T10:00", postponed=1)
        with self.assertRaises(ValidationError):
            self.plan(later)
        self.assertEqual(len(self.plan(later, grade_by="2027-01-05")), 1)


class RefusalTests(Base):
    def test_only_courses_the_user_teaches(self):
        for kind in ("lecture", "lab", "project", "area"):
            course = self.add("courses", code=kind, title=kind, kind=kind)["id"]
            exam = self.add("assessments", course_id=course, title="X", type="exam", due="2026-11-10")["id"]
            before = len(self.tasks())
            with self.assertRaisesRegex(ValidationError, "not a course you teach"):
                self.plan(exam)
            self.assertEqual(len(self.tasks()), before)

    def test_archived_course_and_unknown_id(self):
        with self.assertRaises(NotFound):
            self.plan(999)
        db.update_row(self.conn, "courses", self.course, {"archived": 1}, NOW)
        with self.assertRaisesRegex(ValidationError, "archived"):
            self.plan()

    def test_bad_values_name_the_field_and_write_nothing(self):
        for body, field in (({"write_min": 0}, "write_min"), ({"grade_min": 1441}, "grade_min"),
                            ({"grade_by": "soon"}, "grade_by"), ({"write_by": "2026-13-01"}, "write_by")):
            with self.assertRaisesRegex(ValidationError, f"^{field}: "):
                self.plan(**body)
            self.assertEqual(self.tasks(), [])
        self.assertEqual([t["estimate_min"] for t in self.plan(write_min=1, grade_min=1440)], [1, 1440])


class RouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = api.App(Path(tmp.name) / "compass.db", clock=lambda: NOW, backups_dir=Path(tmp.name) / "backups")
        self.app.startup(make_backup=False)
        conn = self.app.connect()
        with conn:
            course = db.insert_row(conn, "courses", {"code": "CS 101", "title": "P", "kind": "teaching"}, NOW)["id"]
            self.exam = db.insert_row(conn, "assessments", {"course_id": course, "title": "Midterm", "type": "midterm",
                                                            "due": "2026-11-10"}, NOW)["id"]
        conn.close()

    def call(self, exam, body):
        response = api.handle(self.app, "POST", f"/api/teaching/assessments/{exam}/plan", {"X-Compass": "1"},
                              json.dumps(body).encode())
        return response.status, json.loads(response.body)

    def test_plan_refusal_and_unknown_id(self):
        status, out = self.call(self.exam, {})
        self.assertEqual((status, [t["title"] for t in out["tasks"]]), (200, ["Write: Midterm", "Grade: Midterm"]))
        status, out = self.call(self.exam, {"write_min": 5000})
        self.assertEqual(status, 400)
        self.assertIn("write_min", out["error"])
        self.assertEqual(self.call(999, {})[0], 404)


if __name__ == "__main__":
    unittest.main()
