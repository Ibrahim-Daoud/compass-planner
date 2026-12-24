"""Exams last: due is the start, duration_min (empty means 2 hours) says when it is over. Also: an archived
course's work stays out of the other places that list it."""

import json
import unittest
from datetime import datetime, timedelta

from app import actions, alerts, db, engine, runway
from tests.support import NOW, mk_assessment, mk_course, mk_data, mk_task


def at(minutes):
    """``NOW`` plus some minutes, as stored."""
    return (NOW + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")


def exam(aid=1, started=30, **kw):
    """An exam that started ``started`` minutes before NOW."""
    base = dict(type="midterm", title="Midterm", due=at(-started), weight=30)
    base.update(kw)
    return mk_assessment(aid, 1, **base)


def data(*assessments, tasks=(), courses=None):
    return mk_data(courses=courses or [mk_course(1)], assessments=list(assessments), tasks=list(tasks))


class ExamEndTests(unittest.TestCase):
    def end(self, **kw):
        return engine.exam_end(mk_assessment(1, 1, **kw))

    def test_an_exam_lasts_two_hours_unless_it_says_otherwise(self):
        for kind in engine.EXAM_TYPES:
            self.assertEqual(self.end(type=kind, due="2026-10-18T09:00"), datetime(2026, 10, 18, 11, 0), kind)
        self.assertEqual(self.end(type="final", due="2026-10-18T09:00", duration_min=90),
                         datetime(2026, 10, 18, 10, 30))

    def test_a_deadline_ends_when_it_is_due(self):
        for kind in ("quiz", "assignment", "lab_report", "project", "other"):
            self.assertEqual(self.end(type=kind, due="2026-10-18T09:00", duration_min=60),
                             datetime(2026, 10, 18, 9, 0), kind)

    def test_an_exam_with_only_a_date_has_no_assumed_length(self):
        self.assertEqual(self.end(type="final", due="2026-10-18T23:59"), datetime(2026, 10, 18, 23, 59))
        self.assertEqual(self.end(type="final", due="2026-10-18T23:59", duration_min=60),
                         datetime(2026, 10, 19, 0, 59))

    def test_in_progress_runs_from_the_start_to_the_end(self):
        one = exam(started=0)
        for minutes, expected in ((-1, False), (0, True), (60, True), (120, True), (121, False)):
            self.assertEqual(engine.in_progress(one, NOW + timedelta(minutes=minutes)), expected, minutes)
        self.assertFalse(engine.in_progress(dict(one, status="submitted"), NOW))
        self.assertFalse(engine.in_progress(dict(one, postponed=1), NOW))


class InProgressTests(unittest.TestCase):
    def past(self, *assessments):
        return [r["assessment_id"] for r in engine.past_due_assessments(NOW, data(*assessments))]

    def test_it_asks_to_be_marked_only_after_it_ends(self):
        self.assertEqual(self.past(exam(started=30)), [])
        self.assertEqual(self.past(exam(started=120)), [])
        self.assertEqual(self.past(exam(started=121)), [1])
        self.assertEqual(self.past(exam(started=90, duration_min=60)), [1])
        self.assertEqual(self.past(exam(started=150, duration_min=180)), [])
        self.assertEqual(self.past(mk_assessment(2, 1, due=at(-1))), [2])          # a quiz deadline, as before

    def test_its_prep_task_is_not_slipped_or_suggested_meanwhile(self):
        prep = mk_task(1, course_id=1, assessment_id=1, consequence=5, due=at(-30), source="engine")
        out = engine.suggest_day(NOW.date(), NOW, data(exam(), tasks=[prep, mk_task(2)]))
        self.assertEqual(out["overdue"], [])
        self.assertEqual([i["task"]["id"] for i in out["suggestions"]["academic"]], [2])
        self.assertIn("Midterm in progress", out["load"]["reasons"])

    def test_the_course_says_in_progress_not_past_due(self):
        row = engine.risk_table(data(exam()), NOW)[0]
        self.assertEqual(row["level"], "high")
        self.assertIn("Midterm is in progress (30% of grade)", row["reasons"])
        self.assertNotIn("past due", " ".join(row["reasons"]))
        self.assertEqual(row["next_due"]["assessment_id"], 1)
        light = engine.risk_table(data(exam(weight=5)), NOW)[0]
        self.assertEqual((light["level"], light["reasons"]), ("medium", ["Midterm is in progress"]))
        after = engine.risk_table(data(exam(started=180)), NOW)[0]
        self.assertIn("Midterm is past due: mark it submitted or missed", after["reasons"])
        self.assertIsNone(after["next_due"])

    def test_the_next_seven_days_still_list_it(self):
        items = engine.upcoming_items(NOW, data(exam(), exam(2, started=180)))
        self.assertEqual([(i["ref_id"], i["in_progress"]) for i in items], [(1, 1)])
        later = engine.upcoming_items(NOW, data(exam(started=-60)))
        self.assertEqual(later[0]["in_progress"], 0)


class ArchivedElsewhereTests(unittest.TestCase):
    def setUp(self):
        self.data = data(
            exam(1, started=-300), mk_assessment(2, 2, type="final", title="Live", due=at(300)),
            tasks=[mk_task(1, course_id=1, due=at(240)), mk_task(2, course_id=2, due=at(240)),
                   mk_task(3, course_id=1, due=at(-240), status="done")],
            courses=[mk_course(1, archived=1), mk_course(2, "SW 612")])

    def test_next_seven_days_and_reminders_leave_it_out(self):
        self.assertEqual({(i["source"], i["ref_id"]) for i in engine.upcoming_items(NOW, self.data)},
                         {("assessment", 2), ("task", 2)})
        keys = {r["key"].rsplit(":", 1)[0] for r in engine.reminders(NOW, 48, self.data)}
        self.assertEqual(keys, {"assessment:2", "task:2"})

    def test_it_does_not_make_the_day_heavy(self):
        self.data["assessments"] = self.data["assessments"][:1]
        reasons = engine.suggest_day(NOW.date(), NOW, self.data)["load"]["reasons"]
        self.assertNotIn("Midterm due", " ".join(reasons))

    def test_the_calendar_keeps_done_work_but_not_exams_or_open_tasks(self):
        day = NOW.date()
        keys = {i["key"] for i in engine.calendar_items(day - timedelta(days=1), day + timedelta(days=1),
                                                        self.data, NOW)}
        self.assertEqual(keys, {"assessment:2", "task:2:due", "task:3:due"})

    def test_the_weekly_review_leaves_it_out(self):
        week = NOW.date() - timedelta(days=7)
        out = engine.review_prefill(week, self.data, NOW)
        self.assertEqual({(d["source"], d["ref_id"]) for d in out["next_week_deadlines"]},
                         {("assessment", 2), ("task", 2)})


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.migrate(self.conn)
        self.course = db.insert_row(self.conn, "courses", {"code": "SW 612", "title": "Hydraulics"}, NOW)["id"]

    def add(self, **over):
        body = {"course_id": self.course, "type": "midterm", "title": "Midterm", "due": at(3000)}
        body.update(over)
        return db.insert_row(self.conn, "assessments", body, NOW)


class LengthColumnTests(DatabaseCase):
    def test_it_is_optional_and_checked(self):
        self.assertIsNone(self.add()["duration_min"])
        self.assertEqual(self.add(duration_min=90)["duration_min"], 90)
        for bad in (0, -5, 2000, "long"):
            with self.assertRaises(db.ValidationError):
                self.add(duration_min=bad)

    def test_an_older_database_gets_the_column_and_keeps_its_rows(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        for version, fn in db.MIGRATIONS[:11]:
            conn.execute("BEGIN")
            fn(conn)
            conn.execute(f"PRAGMA user_version = {version}")
            conn.commit()
        conn.execute("ALTER TABLE assessments DROP COLUMN duration_min")    # a database made before migration 12
        conn.execute("INSERT INTO courses (code, title, kind, color, instructor, crn, dn_warnings, standing, "
                     "folder_path, standing_note, archived, created_at, updated_at) VALUES "
                     "('SW 1', 'x', 'lecture', '#000000', '', '', 0, 'unknown', '', '', 0, 'a', 'a')")
        conn.execute("INSERT INTO assessments (course_id, type, title, due, status, recoverable, recovery_action, "
                     "notes, confirmed, source_note, postponed, created_at, updated_at) VALUES "
                     "(1, 'final', 'Final', '2026-12-23T12:30', 'upcoming', 'unknown', '', '', 1, '', 0, 'a', 'a')")
        conn.commit()
        before = dict(conn.execute("SELECT * FROM assessments").fetchone())
        self.assertEqual(db.migrate(conn), db.SCHEMA_VERSION)
        self.assertEqual(dict(conn.execute("SELECT * FROM assessments").fetchone()), dict(before, duration_min=None))

    def test_an_action_applied_before_the_column_can_still_be_undone(self):
        log_id = actions.create_proposal(self.conn, NOW, "tell", "quiz", [{"op": "add_assessment", "fields": {
            "course_id": self.course, "type": "quiz", "title": "Quiz 9", "date": "2026-10-25"}}])
        applied = actions.apply_proposal(self.conn, NOW, log_id, [{"key": "1", "checked": True}])
        self.assertEqual(len(applied["applied"]), 1)
        stored = json.loads(self.conn.execute("SELECT undo FROM assistant_log WHERE id = ?", (log_id,)).fetchone()[0])
        for record in stored:
            del record["undo"]["after"]["duration_min"]                     # as a version 11 log wrote it
        self.conn.execute("UPDATE assistant_log SET undo = ? WHERE id = ?", (json.dumps(stored), log_id))
        out = actions.undo_log(self.conn, NOW, log_id)
        self.assertEqual(out["kept"], [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)

    def test_no_alert_or_planning_for_an_archived_course(self):
        self.add(due=at(24 * 60))
        self.conn.execute("DELETE FROM runway")                             # as if it was never planned
        self.assertEqual(runway.offer(self.conn, NOW)["count"], 1)
        self.assertEqual(len(alerts.current_leads(db.load_data(self.conn), NOW)), 1)
        db.update_row(self.conn, "courses", self.course, {"archived": 1}, NOW)
        self.assertEqual(runway.offer(self.conn, NOW)["count"], 0)
        self.assertEqual(alerts.current_leads(db.load_data(self.conn), NOW), [])


if __name__ == "__main__":
    unittest.main()
