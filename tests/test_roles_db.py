"""Schema 14: container kinds, the new event and task kinds, and the role and term settings."""

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from app import actions, dataops, db, engine, runway
from app.db import ValidationError
from tests import support  # noqa: F401  (pins the time zone)

NOW = datetime(2026, 10, 18, 9, 0)


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.migrate(self.conn)

    def add(self, table, **data):
        return db.insert_row(self.conn, table, data, NOW)


class EnumTests(Base):
    def test_container_kinds_and_the_term_column(self):
        self.assertEqual(engine.STUDY_KINDS + engine.TEACHING_KINDS + engine.WORK_KINDS,
                         ("lecture", "lab", "teaching", "project", "area"))
        for kind in ("lecture", "lab", "teaching", "project", "area"):
            row = self.add("courses", code=f"X {kind}", title="X", kind=kind)
            self.assertEqual((row["kind"], row["term"]), (kind, ""))
            self.assertEqual(engine.is_study(row), kind in ("lecture", "lab"))
        self.assertTrue(engine.is_study({}))                      # the default kind is a lecture
        with self.assertRaises(ValidationError):
            self.add("courses", code="X", title="X", kind="seminar")

    def test_event_and_task_kinds(self):
        for kind in ("teaching", "office_hours"):
            event = self.add("events", title="X", kind=kind, start="2026-10-19T10:00", end="2026-10-19T11:00")
            self.assertEqual((event["kind"], event["required"]), (kind, 0))
        for kind in ("exam_setting", "grading"):
            self.assertEqual(self.add("tasks", title="X", category="academic", kind=kind)["kind"], kind)


class SettingTests(Base):
    def test_defaults(self):
        s = db.get_settings(self.conn)
        self.assertEqual((s["role"], s["hidden_pages"], s["term_name"], s["term_start"], s["past_terms"]),
                         ("student", [], "", "", []))

    def test_valid_values_are_stored(self):
        past = [{"name": "Fall 2026", "start": "", "end": "2026-12-17", "closed_at": "2026-12-24T09:00"}]
        s = db.set_settings(self.conn, {"role": "instructor", "hidden_pages": ["triage", "study", "triage"],
                                        "term_name": "  Spring 2027 ", "term_start": "2027-01-10",
                                        "past_terms": past})
        self.assertEqual((s["role"], s["hidden_pages"], s["term_name"], s["term_start"], s["past_terms"]),
                         ("instructor", ["triage", "study"], "Spring 2027", "2027-01-10", past))

    def test_bad_values_are_refused(self):
        term = {"name": "Fall", "start": "", "end": "2026-12-17", "closed_at": "2026-12-24T09:00"}
        for key, value in (("role", "admin"), ("hidden_pages", "study"), ("hidden_pages", ["today"]),
                           ("term_name", "x" * 61), ("term_start", "soon"), ("past_terms", {}),
                           ("past_terms", ["Fall"]), ("past_terms", [dict(term, end="soon")]),
                           ("past_terms", [dict(term, name="")]), ("past_terms", [dict(term, closed_at="")]),
                           ("past_terms", [term] * 61)):
            with self.subTest(key=key, value=str(value)[:40]), self.assertRaises(ValidationError):
                db.set_settings(self.conn, {key: value})

    def test_restore_keeps_the_new_settings_and_drops_bad_ones(self):
        db.set_settings(self.conn, {"role": "other", "hidden_pages": ["study"]})
        db.write_setting(self.conn, "past_terms", "nonsense")
        self.assertEqual(dataops.clean_settings(self.conn), ["past_terms"])
        self.assertEqual(db.get_settings(self.conn)["role"], "other")


class NonStudyContainerTests(Base):
    """A taught course, a project and an area: dates and reminders, but nothing about attending or preparing."""

    def setUp(self):
        super().setUp()
        self.lec = self.add("courses", code="CS 101", title="Programming")
        self.taught = self.add("courses", code="CS 500", title="Seminar", kind="teaching", absence_limit=3,
                               absences_baseline=3, dn_warnings=2, standing="critical")
        self.project = self.add("courses", code="LAB", title="Lab project", kind="project", standing="critical")

    def exam(self, course, due="2026-10-28T10:00", **kw):
        return self.add("assessments", course_id=course["id"], type="midterm", title="Midterm", due=due, **kw)

    def tasks(self):
        return db.select_rows(self.conn, "tasks")

    def data(self):
        return db.load_data(self.conn)

    def preview(self, op, **fields):
        log_id = actions.create_proposal(self.conn, NOW, "tell", "said", [{"op": op, "fields": fields}])
        return actions.proposal_items(self.conn, NOW, log_id)[0]

    def test_a_teaching_exam_creates_no_task_and_no_runway(self):
        a = self.exam(self.taught)
        self.assertEqual(self.tasks(), [])
        self.assertEqual(runway.unplanned(self.conn, NOW), [])
        self.assertIsNone(runway.summary(self.conn, a["id"]))
        for change in ({"due": "2026-10-29T10:00"}, {"status": "graded"}, {"status": "upcoming"}):
            db.update_row(self.conn, "assessments", a["id"], change, NOW)
        self.assertEqual(self.tasks(), [])

    def test_moving_an_exam_to_a_taught_course_removes_its_study_sessions(self):
        a = self.exam(self.lec)
        self.assertTrue([t for t in self.tasks() if t["kind"] == "study"])
        db.update_row(self.conn, "assessments", a["id"], {"course_id": self.taught["id"]}, NOW)
        self.assertEqual([t for t in self.tasks() if t["kind"] == "study"], [])
        self.assertIsNone(runway.summary(self.conn, a["id"]))

    def open_engine_tasks(self):
        return [t["title"] for t in self.tasks() if t["source"] == "engine" and t["status"] != "done"]

    def test_moving_an_exam_between_courses_moves_the_prepare_task_with_it(self):
        a = self.exam(self.lec)
        db.update_row(self.conn, "assessments", a["id"], {"course_id": self.taught["id"]}, NOW)
        self.assertEqual(self.open_engine_tasks(), [])
        db.update_row(self.conn, "assessments", a["id"], {"course_id": self.lec["id"]}, NOW)
        self.assertEqual(self.open_engine_tasks(), ["Prepare: Midterm"])

    def test_a_course_that_stops_being_taken_loses_its_open_engine_tasks(self):
        a = self.exam(self.lec)
        done = [t for t in self.tasks() if t["kind"] == "study"][0]
        db.update_row(self.conn, "tasks", done["id"], {"status": "done"}, NOW)
        mine = self.add("tasks", title="Write it", category="academic", course_id=self.lec["id"])
        db.update_row(self.conn, "courses", self.lec["id"], {"title": "Renamed"}, NOW)
        self.assertTrue(self.open_engine_tasks())
        db.update_row(self.conn, "courses", self.lec["id"], {"kind": "teaching"}, NOW)
        self.assertEqual(self.open_engine_tasks(), [])
        self.assertIsNone(runway.summary(self.conn, a["id"]))
        self.assertEqual({t["id"] for t in self.tasks()}, {done["id"], mine["id"]})

    def test_no_risk_row_and_no_not_marked_yet(self):
        self.exam(self.taught, due="2026-10-10T10:00")
        self.exam(self.taught, due="2026-10-11T10:00", status="missed")
        self.exam(self.lec, due="2026-10-12T10:00")
        data = self.data()
        self.assertEqual([r["code"] for r in engine.risk_table(data, NOW)], ["CS 101"])
        self.assertEqual([r["course_code"] for r in engine.past_due_assessments(NOW, data)], ["CS 101"])
        today = engine.suggest_day(NOW.date(), NOW, data)
        self.assertFalse([r for r in today["load"]["reasons"] if "critical" in r])
        self.assertEqual(engine.review_prefill("2026-10-18", data, NOW)["unresolved"]["missed"], [])
        verdict = engine.opportunity_gate({"title": "x", "est_hours": 10, "goal_fit": 1}, data, NOW)
        self.assertNotIn("CS 500", " ".join(verdict["reasons"]))

    def test_a_teaching_exam_still_shows_in_calendar_countdown_and_reminders(self):
        a = self.exam(self.taught, due="2026-10-19T10:00")
        data = self.data()
        self.assertEqual([i["ref_id"] for i in engine.upcoming_items(NOW, data)], [a["id"]])
        items = engine.calendar_items(NOW.date(), date(2026, 10, 25), data, NOW)
        self.assertEqual([i["ref_id"] for i in items], [a["id"]])
        self.assertIn(a["id"], [r["ref_id"] for r in engine.reminders(NOW, 48, data) if r["source"] == "assessment"])

    def test_classes_i_teach_never_count_as_attendance(self):
        common = dict(start="2026-10-19T10:00", end="2026-10-19T11:00", required=1)
        self.add("events", title="Taught", course_id=self.taught["id"], kind="teaching", **common)
        self.add("events", title="Old kind", course_id=self.taught["id"], kind="lecture", **common)
        self.add("events", title="Mine", course_id=self.lec["id"], kind="lecture", **common)
        db.write_setting(self.conn, "reminder_leads", {"lecture": [15], "default": [60]})
        found = {r["title"]: (r["type"], r["lead_min"])
                 for r in engine.reminders(NOW, 48, self.data()) if r["source"] == "event"}
        self.assertEqual(found, {"Taught": ("event", 15), "Old kind": ("event", 15), "Mine": ("attendance", 15)})

    def test_attendance_is_refused(self):
        event = self.add("events", title="Taught", course_id=self.taught["id"], kind="lecture",
                         start="2026-10-12T10:00", end="2026-10-12T11:00")
        keys = {"event_id": event["id"], "date": "2026-10-12"}
        with self.assertRaises(ValidationError):
            db.upsert_row(self.conn, "attendance", keys, {"status": "absent"}, NOW)
        item = self.preview("mark_attendance", target={"type": "event", "id": event["id"]}, date="2026-10-12",
                            status="absent")
        self.assertIn("no attendance", item["error"])
        self.assertEqual(db.select_rows(self.conn, "attendance"), [])

    def test_skipping_a_class_i_teach_says_nothing_about_absences(self):
        for course, expected in ((self.lec, 1), (self.taught, 0)):
            event = self.add("events", title="Class", course_id=course["id"], kind="lecture", required=1,
                             recurrence="weekly", days_of_week=[1], start="2026-10-19T10:00", end="2026-10-19T11:00")
            item = self.preview("skip_occurrence", target={"type": "event", "id": event["id"]}, date="2026-10-19")
            self.assertEqual(item["notes"].count(actions.ABSENCE_NOTE), expected, item)

    def test_the_preview_promises_no_task_or_study_sessions(self):
        for course, expected in ((self.lec, True), (self.taught, False)):
            item = self.preview("add_assessment", course_id=course["id"], type="midterm", title="Midterm",
                                date="2026-10-28")
            self.assertIsNone(item["error"])
            self.assertEqual(any(n.startswith("Also ") for n in item["notes"]), expected, item["notes"])

    def test_start_here_ignores_absence_limits_of_taught_courses(self):
        def done(data):
            return {i["key"]: i["done"] for i in engine.onboarding_status(None, data)["items"]}["dn_absences"]
        self.assertFalse(done(self.data()))
        db.update_row(self.conn, "courses", self.lec["id"], {"absence_limit": 4}, NOW)
        self.assertTrue(done(self.data()))


class BackupPrefixTests(unittest.TestCase):
    def test_each_prefix_is_named_and_pruned_on_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "live.db"
            conn = db.connect(source)
            db.migrate(conn)
            db.insert_row(conn, "courses", {"code": "X", "title": "Y"}, NOW)
            conn.commit()
            conn.close()
            out = Path(folder) / "backups"
            kept = db.backup_database(source, out, NOW, keep=2, prefix="before-upgrade")
            for day in range(1, 5):
                db.backup_database(source, out, NOW.replace(day=day), keep=2)
                db.backup_database(source, out, NOW.replace(day=day), keep=3, prefix="before-term")
            names = sorted(p.name for p in out.iterdir())
            self.assertEqual(kept.name, "before-upgrade-20261018-090000.db")
            self.assertEqual([n.rsplit("-", 2)[0] for n in names],
                             ["before-term"] * 3 + ["before-upgrade"] + ["compass"] * 2)


if __name__ == "__main__":
    unittest.main()
