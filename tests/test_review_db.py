"""Regression tests for the reviewed backend defects (database side)."""

import unittest
from datetime import date, datetime

from app import db
from app import recurrence as rc

NOW = datetime(2026, 10, 18, 9, 0)
LATER = datetime(2026, 10, 19, 9, 0)


def linked(conn, assessment_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM tasks WHERE assessment_id = ? AND kind != 'study' ORDER BY id", (assessment_id,))]


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)
        self.course = db.insert_row(self.conn, "courses", {"code": "SW 612", "title": "DB"}, NOW)

    def assessment(self, **kw):
        body = {"course_id": self.course["id"], "title": "SW 612 Quiz 3", "type": "quiz",
                "due": "2026-10-25T12:00", **kw}
        return db.insert_row(self.conn, "assessments", body, NOW)

    def update(self, assessment, now=LATER, **kw):
        return db.update_row(self.conn, "assessments", assessment["id"], kw, now)

    def one_task(self, assessment):
        rows = linked(self.conn, assessment["id"])
        self.assertEqual(len(rows), 1, rows)
        return rows[0]


class MigrationUpgradeTests(unittest.TestCase):
    def v1_database(self):
        """A database exactly as version 1 left it (before the import_* columns)."""
        conn = db.connect(":memory:")
        db._migration_1(conn)
        conn.execute("ALTER TABLE assessments DROP COLUMN import_title")
        conn.execute("ALTER TABLE assessments DROP COLUMN import_due")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        self.addCleanup(conn.close)
        return conn

    def raw_assessment(self, conn, title, type_, status="upcoming", uid=None, due="2026-10-25T12:00"):
        cur = conn.execute(
            "INSERT INTO assessments (course_id, type, title, due, status, uid, created_at, updated_at) "
            "VALUES (1, ?, ?, ?, ?, ?, '2026-10-01T08:00', '2026-10-01T08:00')",
            (type_, title, due, status, uid))
        return cur.lastrowid

    def test_version_two_adds_columns_and_backfills_in_place(self):
        conn = self.v1_database()
        conn.execute("INSERT INTO courses (code, title, created_at, updated_at) "
                     "VALUES ('SW 612', 'DB', '2026-10-01T08:00', '2026-10-01T08:00')")
        quiz = self.raw_assessment(conn, "Quiz 3", "quiz", uid="u1@moodle")
        proj = self.raw_assessment(conn, "Project", "project")
        other = self.raw_assessment(conn, "Reading", "other")
        done = self.raw_assessment(conn, "Old quiz", "quiz", status="submitted")
        has_task = self.raw_assessment(conn, "Midterm", "midterm")
        conn.execute("INSERT INTO tasks (title, category, assessment_id, source, created_at, updated_at) "
                     "VALUES ('My own prep', 'academic', ?, 'manual', '2026-10-01T08:00', '2026-10-01T08:00')",
                     (has_task,))
        conn.commit()
        self.assertEqual(db.get_user_version(conn), 1)

        self.assertEqual(db.migrate(conn), db.SCHEMA_VERSION)
        self.assertEqual(db.get_user_version(conn), db.SCHEMA_VERSION)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(assessments)")}
        self.assertTrue({"import_title", "import_due"} <= columns)

        row = db.get_row(conn, "assessments", quiz)
        self.assertEqual((row["import_title"], row["import_due"]), ("Quiz 3", "2026-10-25T12:00"))
        self.assertIsNone(db.get_row(conn, "assessments", proj)["import_title"])    # not imported

        task = linked(conn, quiz)[0]
        self.assertEqual((task["title"], task["source"], task["kind"], task["due"], task["consequence"],
                          task["estimate_min"], task["category"], task["course_id"], task["status"]),
                         ("Prepare: Quiz 3", "engine", "exam_prep", "2026-10-25T12:00", 4, 30,
                          "academic", 1, "todo"))
        self.assertEqual(linked(conn, proj)[0]["title"], "Finish: Project")
        self.assertEqual(linked(conn, other), [])
        self.assertEqual(linked(conn, done), [])
        self.assertEqual([t["source"] for t in linked(conn, has_task)], ["manual"])     # no second one

        count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        self.assertEqual(db.migrate(conn), db.SCHEMA_VERSION)                           # idempotent
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], count)

    def test_fresh_database_is_current_version_without_tasks(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        self.assertEqual(db.migrate(conn), db.SCHEMA_VERSION)
        self.assertEqual(db.SCHEMA_VERSION, 15)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)

    def test_import_columns_are_server_owned(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        db.migrate(conn)
        course = db.insert_row(conn, "courses", {"code": "X 1", "title": "x"}, NOW)
        row = db.insert_row(conn, "assessments", {"course_id": course["id"], "title": "T", "due": "2026-10-25",
                                                  "import_title": "hacked"}, NOW)
        self.assertIsNone(row["import_title"])
        row = db.update_row(conn, "assessments", row["id"], {"import_due": "2026-01-01T00:00"}, NOW)
        self.assertIsNone(row["import_due"])


class LinkedTaskCreationTests(Case):
    def test_graded_types_get_one_task(self):
        for type_ in ("quiz", "exam", "midterm", "final", "assignment", "lab_report", "project",
                      "presentation"):
            a = self.assessment(type=type_, title=f"T {type_}")
            task = self.one_task(a)
            self.assertEqual((task["source"], task["category"], task["course_id"], task["due"], task["status"]),
                             ("engine", "academic", self.course["id"], a["due"], "todo"), type_)

    def test_no_task_for_other_marked_or_dateless(self):
        self.assertEqual(linked(self.conn, self.assessment(type="other")["id"]), [])
        for status in ("submitted", "graded", "missed", "excused"):
            self.assertEqual(linked(self.conn, self.assessment(status=status)["id"]), [], status)

    def test_titles_kinds_numbers(self):
        quiz = self.one_task(self.assessment(type="quiz", weight=5))
        self.assertEqual((quiz["title"], quiz["kind"], quiz["consequence"], quiz["estimate_min"]),
                         ("Prepare: SW 612 Quiz 3", "exam_prep", 4, 30))
        mid = self.one_task(self.assessment(type="midterm", title="Midterm"))
        self.assertEqual((mid["title"], mid["kind"], mid["consequence"], mid["estimate_min"]),
                         ("Prepare: Midterm", "exam_prep", 5, 50))
        proj = self.one_task(self.assessment(type="project", title="Project", weight=25))
        self.assertEqual((proj["title"], proj["kind"], proj["consequence"], proj["estimate_min"]),
                         ("Finish: Project", "assignment", 5, 60))

    def test_ordinary_updates_never_add_a_second_task(self):
        a = self.assessment()
        self.update(a, notes="x")
        self.update(a, due="2026-10-26T12:00")
        self.update(a, weight=10)
        self.assertEqual(len(linked(self.conn, a["id"])), 1)

    def test_a_deleted_task_is_not_recreated_by_an_ordinary_update(self):
        a = self.assessment()
        db.delete_row(self.conn, "tasks", self.one_task(a)["id"])
        self.update(a, due="2026-10-27T12:00")
        self.assertEqual(linked(self.conn, a["id"]), [])

    def test_type_changing_into_a_graded_type_creates_it(self):
        a = self.assessment(type="other")
        self.update(a, type="quiz")
        self.assertEqual(self.one_task(a)["title"], "Prepare: SW 612 Quiz 3")


class LinkedTaskFollowTests(Case):
    def test_due_change_moves_the_task(self):
        a = self.assessment()
        self.update(a, due="2026-10-28")
        self.assertEqual(self.one_task(a)["due"], "2026-10-28T23:59")

    def test_done_task_keeps_its_due(self):
        a = self.assessment()
        task = self.one_task(a)
        db.update_row(self.conn, "tasks", task["id"], {"status": "done"}, NOW)
        self.update(a, due="2026-10-28")
        self.assertEqual(self.one_task(a)["due"], "2026-10-25T12:00")

    def test_submitted_graded_excused_mark_the_task_done(self):
        for status in ("submitted", "graded", "excused"):
            a = self.assessment(title=f"A {status}")
            self.update(a, status=status)
            task = self.one_task(a)
            self.assertEqual((task["status"], task["completed_at"]), ("done", "2026-10-19T09:00"), status)

    def test_missed_drops_the_task(self):
        a = self.assessment()
        self.update(a, status="missed")
        self.assertEqual(self.one_task(a)["status"], "dropped")

    def test_back_to_upcoming_reopens_instead_of_duplicating(self):
        a = self.assessment()
        self.update(a, status="submitted")
        self.update(a, status="upcoming", due="2026-10-30T12:00")
        task = self.one_task(a)
        self.assertEqual((task["status"], task["completed_at"], task["due"]),
                         ("todo", None, "2026-10-30T12:00"))

    def test_title_and_course_follow_unless_the_task_was_renamed(self):
        a = self.assessment()
        other = db.insert_row(self.conn, "courses", {"code": "SW 614", "title": "TS"}, NOW)
        self.update(a, title="SW 612 Quiz 4", course_id=other["id"])
        task = self.one_task(a)
        self.assertEqual((task["title"], task["course_id"]), ("Prepare: SW 612 Quiz 4", other["id"]))
        db.update_row(self.conn, "tasks", task["id"], {"title": "My plan"}, NOW)
        self.update(a, title="SW 612 Quiz 5")
        self.assertEqual(self.one_task(a)["title"], "My plan")

    def test_deleting_the_assessment_deletes_the_open_task_only(self):
        a = self.assessment()
        db.delete_row(self.conn, "assessments", a["id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)

        b = self.assessment(title="B")
        db.update_row(self.conn, "tasks", self.one_task(b)["id"], {"status": "done"}, NOW)
        manual = db.insert_row(self.conn, "tasks", {"title": "mine", "category": "academic",
                                                    "assessment_id": b["id"]}, NOW)
        c = self.assessment(title="C")
        db.delete_row(self.conn, "assessments", b["id"])
        db.delete_row(self.conn, "assessments", c["id"])
        titles = sorted(r["title"] for r in self.conn.execute("SELECT title FROM tasks"))
        self.assertEqual(titles, ["Prepare: B", "mine"])          # history and manual tasks stay
        self.assertIsNone(db.get_row(self.conn, "tasks", manual["id"])["assessment_id"])

    def test_deleting_a_course_deletes_its_open_engine_tasks(self):
        self.assessment()
        db.delete_row(self.conn, "courses", self.course["id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)


class DateRangeTests(Case):
    def test_payload_dates_outside_1970_2100_are_rejected(self):
        bad = ("1969-12-31", "2101-01-01", "0001-01-01", "9999-12-31")
        for value in bad:
            with self.assertRaises(db.ValidationError, msg=value):
                db.insert_row(self.conn, "tasks", {"title": "t", "category": "academic", "due": value}, NOW)
            with self.assertRaises(db.ValidationError, msg=value):
                db.insert_row(self.conn, "tasks", {"title": "t", "category": "academic",
                                                   "due": value + "T10:00"}, NOW)
            with self.assertRaises(db.ValidationError, msg=value):
                db.insert_row(self.conn, "tasks", {"title": "t", "category": "academic",
                                                   "planned_date": value}, NOW)
            with self.assertRaises(db.ValidationError, msg=value):
                db.insert_row(self.conn, "events", {"title": "e", "start": value, "end": "2026-10-20"}, NOW)
        for value in ("1970-01-01", "2100-12-31"):
            db.insert_row(self.conn, "tasks", {"title": "t", "category": "academic", "due": value}, NOW)

    def test_filters_and_settings_reject_them_too(self):
        for key in ("due__lte", "due__gte", "due"):
            with self.assertRaises(db.ValidationError):
                db.select_rows(self.conn, "tasks", {key: "9999-12-31"})
        with self.assertRaises(db.ValidationError):
            db.set_settings(self.conn, {"term_end": "2200-01-01"})

    def test_parsers_raise_value_error(self):
        for fn, value in ((rc.parse_date, "9999-12-31"), (rc.parse_date, "0001-01-01"),
                          (rc.parse_dt, "9999-12-31T23:59"), (rc.parse_dt, "1900-01-01T00:00"),
                          (rc.parse_dt, "0001-01-01T00:00+03:00"), (rc.parse_date, date(2101, 1, 1))):
            with self.assertRaises(ValueError, msg=str(value)):
                fn(value)
        self.assertEqual(rc.parse_date("2100-12-31"), date(2100, 12, 31))


if __name__ == "__main__":
    unittest.main()
