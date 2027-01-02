import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from app import db
from tests.support import damage_a_page

NOW = datetime(2026, 10, 18, 9, 0)


class DbCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)

    def insert(self, table, **data):
        return db.insert_row(self.conn, table, data, NOW)

    def course(self, code="SW 614"):
        return self.insert("courses", code=code, title=code + " title")


class MigrationTests(DbCase):
    def test_user_version_and_tables(self):
        self.assertEqual(db.get_user_version(self.conn), db.SCHEMA_VERSION)
        names = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for expected in ("settings", "meta", "courses", "events", "attendance", "assessments", "tasks",
                         "day_plans", "focus_sessions", "people", "decisions", "flashcards", "reviews",
                         "opportunities", "resources"):
            self.assertIn(expected, names)

    def test_migrate_is_idempotent(self):
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)

    def test_newer_database_is_refused(self):
        self.conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
        with self.assertRaises(RuntimeError):
            db.migrate(self.conn)

    def test_future_migrations_run_once_in_order(self):
        calls = []
        fake = [*db.MIGRATIONS, (db.SCHEMA_VERSION + 1,
                                 lambda c: (calls.append(1), c.execute("ALTER TABLE people ADD COLUMN phone TEXT")))]
        original, original_version = db.MIGRATIONS, db.SCHEMA_VERSION
        db.MIGRATIONS, db.SCHEMA_VERSION = fake, original_version + 1
        try:
            db.migrate(self.conn)
            db.migrate(self.conn)
        finally:
            db.MIGRATIONS, db.SCHEMA_VERSION = original, original_version
        self.assertEqual(calls, [1])
        self.assertEqual(db.get_user_version(self.conn), original_version + 1)

    def test_pragmas(self):
        self.assertEqual(self.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.connect(Path(tmp) / "x.db")
            try:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            finally:
                conn.close()

    def test_failed_migration_rolls_back(self):
        conn = db.connect(":memory:")
        original = db.MIGRATIONS
        db.MIGRATIONS = [(1, lambda c: (c.execute("CREATE TABLE a (x)"), 1 / 0))]
        try:
            with self.assertRaises(ZeroDivisionError):
                db.migrate(conn)
        finally:
            db.MIGRATIONS = original
        self.assertEqual(db.get_user_version(conn), 0)
        self.assertEqual(conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'a'").fetchone()[0], 0)
        conn.close()


class ValidationTests(DbCase):
    def assertInvalid(self, table, fragment, **data):
        with self.assertRaises(db.ValidationError) as ctx:
            self.insert(table, **data)
        self.assertIn(fragment, str(ctx.exception))

    def test_required_fields(self):
        self.assertInvalid("courses", "title: is required", code="X")
        self.assertInvalid("tasks", "category: is required", title="t")
        self.assertInvalid("tasks", "title", title="  ", category="academic")

    def test_enum_is_checked(self):
        self.assertInvalid("tasks", "category: must be one of", title="t", category="hobby")
        self.assertInvalid("courses", "standing: must be one of", code="X", title="Y", standing="great")

    def test_unknown_fields_are_rejected(self):
        self.assertInvalid("courses", "Unknown field: evil", code="X", title="Y", evil="1")

    def test_server_owned_fields_are_ignored(self):
        row = self.insert("courses", code="X", title="Y", id=99, created_at="2000-01-01T00:00")
        self.assertEqual(row["id"], 1)
        self.assertEqual(row["created_at"], "2026-10-18T09:00")

    def test_numbers_and_ranges(self):
        self.assertInvalid("tasks", "consequence: must be at most 5", title="t", category="academic", consequence=6)
        self.assertInvalid("tasks", "consequence", title="t", category="academic", consequence="high")
        self.assertInvalid("tasks", "whole number", title="t", category="academic", consequence=2.5)
        self.assertInvalid("tasks", "must be a number", title="t", category="academic", estimate_min=True)
        row = self.insert("tasks", title="t", category="academic", consequence="4", estimate_min=30.0)
        self.assertEqual((row["consequence"], row["estimate_min"]), (4, 30))
        self.assertInvalid("courses", "dn_warnings", code="X", title="Y", dn_warnings=-1)
        self.assertInvalid("flashcards", "ease: must be at least 1.3", deck="d", front="f", back="b", ease=1.0)

    def test_booleans(self):
        row = self.insert("tasks", title="t", category="academic", optional=True)
        self.assertEqual(row["optional"], 1)
        self.assertEqual(self.insert("tasks", title="t", category="academic", optional="false")["optional"], 0)
        self.assertInvalid("tasks", "optional: must be true/false", title="t", category="academic", optional="maybe")

    def test_color_pattern(self):
        self.assertInvalid("courses", "color: has an invalid format", code="X", title="Y", color="red")
        self.assertEqual(self.insert("courses", code="X", title="Y", color="#A1b2C3")["color"], "#A1b2C3")

    def test_dates_and_datetimes_are_normalised(self):
        task = self.insert("tasks", title="t", category="academic", due="2026-10-20",
                           planned_date="2026-10-19T08:00")
        self.assertEqual((task["due"], task["planned_date"]), ("2026-10-20T23:59", "2026-10-19"))
        task = self.insert("tasks", title="t", category="academic", due="2026-10-20 14:30:45")
        self.assertEqual(task["due"], "2026-10-20T14:30")
        ev = self.insert("events", title="e", start="2026-10-22", end="2026-10-22", all_day=1)
        self.assertEqual((ev["start"], ev["end"]), ("2026-10-22T00:00", "2026-10-22T23:59"))
        self.assertInvalid("tasks", "due: must be a valid datetime", title="t", category="academic", due="tomorrow")
        self.assertInvalid("tasks", "planned_date: must be a valid date", title="t", category="academic", planned_date="2026-02-30")

    def test_nullable_empty_string_becomes_null(self):
        task = self.insert("tasks", title="t", category="academic", due="", owner="  ")
        self.assertIsNone(task["due"])
        self.assertIsNone(task["owner"])
        self.assertInvalid("tasks", "title", title=None, category="academic")

    def test_foreign_keys(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert("assessments", course_id=999, title="q", due="2026-10-20")

    def test_credits_follow_any_credit_system(self):
        for given, stored in ((7.5, 7.5), ("2.5", 2.5), (30, 30), (6.0, 6)):
            row = self.insert("courses", code=f"C {given}", title="t", credits=given)
            self.assertEqual((row["credits"], type(row["credits"])), (stored, type(stored)), given)
        for bad in (-1, 121, "many"):
            self.assertInvalid("courses", "credits", code="C x", title="t", credits=bad)
        # The column itself is unchanged, so backups from earlier versions still restore.
        column = {r["name"]: r["type"] for r in self.conn.execute("PRAGMA table_info(courses)")}
        self.assertEqual(column["credits"], "INTEGER")

    def test_non_object_body(self):
        with self.assertRaises(db.ValidationError):
            db.insert_row(self.conn, "courses", ["x"], NOW)


class EventTaskRuleTests(DbCase):
    def test_event_end_before_start(self):
        with self.assertRaises(db.ValidationError):
            self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T09:00")

    def test_weekly_requires_days_and_decodes_them(self):
        with self.assertRaises(db.ValidationError):
            self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00", recurrence="weekly")
        row = self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00",
                          recurrence="weekly", days_of_week=[2, 0, 2])
        self.assertEqual(row["days_of_week"], [0, 2])
        self.assertEqual(db.get_row(self.conn, "events", row["id"])["days_of_week"], [0, 2])

    def test_days_of_week_validation(self):
        for bad in ([7], [-1], ["1"], "1", [True], [1.5]):
            with self.assertRaises(db.ValidationError, msg=repr(bad)):
                self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00",
                            recurrence="weekly", days_of_week=bad)

    def test_repeat_until_before_start(self):
        with self.assertRaises(db.ValidationError):
            self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00",
                        recurrence="weekly", days_of_week=[0], repeat_until="2026-10-01")

    def test_non_recurring_clears_weekly_fields(self):
        row = self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00",
                          recurrence="weekly", days_of_week=[0], repeat_until="2026-12-01")
        row = db.update_row(self.conn, "events", row["id"], {"recurrence": "none"}, NOW)
        self.assertIsNone(row["days_of_week"])
        self.assertIsNone(row["repeat_until"])

    def test_class_events_default_to_required_and_academic(self):
        lecture = self.insert("events", title="L", kind="lecture", start="2026-10-18T10:00", end="2026-10-18T11:00")
        meeting = self.insert("events", title="M", kind="meeting", start="2026-10-18T10:00", end="2026-10-18T11:00")
        self.assertEqual((lecture["required"], lecture["category"]), (1, "academic"))
        self.assertEqual((meeting["required"], meeting["category"], meeting["confirmed"]), (0, "", 1))
        optional = self.insert("events", title="L", kind="lecture", required=0,
                               start="2026-10-18T10:00", end="2026-10-18T11:00")
        self.assertEqual(optional["required"], 0)

    def test_weekly_task_infers_recur_dow(self):
        task = self.insert("tasks", title="t", category="research", recur="weekly", due="2026-10-22T23:59")
        self.assertEqual(task["recur_dow"], 4)
        with self.assertRaises(db.ValidationError):
            self.insert("tasks", title="t", category="research", recur="weekly")

    def test_completed_at_follows_status(self):
        task = self.insert("tasks", title="t", category="academic")
        done = db.update_row(self.conn, "tasks", task["id"], {"status": "done", "completed_at": "2000-01-01T00:00"}, NOW)
        self.assertEqual(done["completed_at"], "2026-10-18T09:00")
        reopened = db.update_row(self.conn, "tasks", task["id"], {"status": "todo"}, NOW)
        self.assertIsNone(reopened["completed_at"])

    def test_assessment_uid_is_unique(self):
        c = self.course()
        self.insert("assessments", course_id=c["id"], title="q", due="2026-10-20", uid="abc")
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert("assessments", course_id=c["id"], title="q2", due="2026-10-21", uid="abc")
        self.insert("assessments", course_id=c["id"], title="q3", due="2026-10-21")
        self.insert("assessments", course_id=c["id"], title="q4", due="2026-10-21")     # NULL uids may repeat


class CrudTests(DbCase):
    def test_update_and_not_found(self):
        c = self.course()
        row = db.update_row(self.conn, "courses", c["id"], {"standing": "good", "current_grade": "85.5"},
                            NOW + timedelta(hours=1))
        self.assertEqual((row["standing"], row["current_grade"], row["updated_at"]),
                         ("good", 85.5, "2026-10-18T10:00"))
        self.assertEqual(row["created_at"], "2026-10-18T09:00")
        with self.assertRaises(db.NotFound):
            db.update_row(self.conn, "courses", 999, {"standing": "good"}, NOW)
        with self.assertRaises(db.NotFound):
            db.delete_row(self.conn, "courses", 999)
        with self.assertRaises(db.NotFound):
            db.require_row(self.conn, "courses", 999)

    def test_update_with_nothing_to_change(self):
        c = self.course()
        self.assertEqual(db.update_row(self.conn, "courses", c["id"], {}, NOW), c)

    def test_delete_cascades_and_nulls(self):
        c = self.course()
        self.insert("assessments", course_id=c["id"], title="q", due="2026-10-20")
        self.insert("events", title="e", course_id=c["id"], start="2026-10-18T10:00", end="2026-10-18T11:00")
        t = self.insert("tasks", title="t", category="academic", course_id=c["id"])
        db.delete_row(self.conn, "courses", c["id"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM assessments").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        self.assertIsNone(db.get_row(self.conn, "tasks", t["id"])["course_id"])

    def test_attendance_cascades_with_event(self):
        e = self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00")
        self.insert("attendance", event_id=e["id"], date="2026-10-18", status="present")
        db.delete_row(self.conn, "events", e["id"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM attendance").fetchone()[0], 0)

    def test_upsert(self):
        e = self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00")
        keys = {"event_id": e["id"], "date": "2026-10-18"}
        first = db.upsert_row(self.conn, "attendance", keys, {"status": "late"}, NOW)
        second = db.upsert_row(self.conn, "attendance", keys, {"status": "absent", "note": "sick"}, NOW)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual((second["status"], second["note"]), ("absent", "sick"))
        plan = db.upsert_row(self.conn, "day_plans", {"date": "2026-10-18"}, {"energy": 3}, NOW)
        plan = db.upsert_row(self.conn, "day_plans", {"date": "2026-10-18"}, {"mode": "mvd"}, NOW)
        self.assertEqual((plan["energy"], plan["mode"]), (3, "mvd"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM day_plans").fetchone()[0], 1)

    def test_attendance_unique_constraint(self):
        e = self.insert("events", title="e", start="2026-10-18T10:00", end="2026-10-18T11:00")
        self.insert("attendance", event_id=e["id"], date="2026-10-18", status="present")
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert("attendance", event_id=e["id"], date="2026-10-18", status="absent")

    def test_reviews_answers_json(self):
        row = self.insert("reviews", week_start="2026-10-11", answers={"q1": "ok", "q8": ["a"]})
        self.assertEqual(row["answers"], {"q1": "ok", "q8": ["a"]})
        with self.assertRaises(db.ValidationError):
            self.insert("reviews", week_start="2026-10-18", answers={"q9": "x"})
        self.assertEqual(self.insert("reviews", week_start="2026-10-25")["answers"], {})

    def test_flashcard_defaults(self):
        card = self.insert("flashcards", deck="SW 614", front="f", back="b")
        self.assertEqual((card["ease"], card["interval_days"], card["reps"], card["lapses"], card["due"]),
                         (2.5, 0, 0, 0, "2026-10-18"))


class FilterTests(DbCase):
    def setUp(self):
        super().setUp()
        c = self.course()
        self.c = c
        self.insert("tasks", title="a", category="academic", status="todo", course_id=c["id"], due="2026-10-20T10:00")
        self.insert("tasks", title="b", category="research", status="doing", due="2026-10-25T10:00")
        self.insert("tasks", title="c", category="academic", status="done")

    def titles(self, **filters):
        return [r["title"] for r in db.select_rows(self.conn, "tasks", filters)]

    def test_exact_in_and_null(self):
        self.assertEqual(self.titles(status="todo"), ["a"])
        self.assertEqual(self.titles(status="todo,doing"), ["a", "b"])
        self.assertEqual(self.titles(course_id="null"), ["b", "c"])
        self.assertEqual(self.titles(course_id=str(self.c["id"])), ["a"])
        self.assertEqual(self.titles(category="academic", status="done"), ["c"])

    def test_range_operators(self):
        self.assertEqual(self.titles(due__lte="2026-10-22T00:00"), ["a"])
        self.assertEqual(self.titles(due__gte="2026-10-22"), ["b"])

    def test_default_order_puts_undated_last(self):
        self.assertEqual(self.titles(), ["a", "b", "c"])

    def test_order_and_limit(self):
        rows = db.select_rows(self.conn, "tasks", {}, order="-title", limit=2)
        self.assertEqual([r["title"] for r in rows], ["c", "b"])

    def test_bad_filters_rejected(self):
        for bad in ({"nope": "1"}, {"title; DROP TABLE tasks": "x"}, {"due__like": "x"}, {"status": "weird"}):
            with self.assertRaises(db.ValidationError, msg=bad):
                db.select_rows(self.conn, "tasks", bad)
        with self.assertRaises(db.ValidationError):
            db.select_rows(self.conn, "tasks", {}, order="nope")

    def test_injection_in_values_is_inert(self):
        self.assertEqual(self.titles(title="a' OR '1'='1"), [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM tasks").fetchone()[0], 3)

    def test_json_columns_cannot_be_filtered(self):
        with self.assertRaises(db.ValidationError):
            db.select_rows(self.conn, "events", {"days_of_week": "1"})


class SettingsTests(DbCase):
    def test_defaults(self):
        s = db.get_settings(self.conn)
        self.assertEqual((s["wake_time"], s["sleep_time"], s["buffer_min"], s["max_planned_ratio"]),
                         ("07:30", "23:30", 15, 0.6))
        self.assertEqual(s["review_day"], 0)
        self.assertEqual(s["career"], {"goals": [], "habit": {"name": "", "minutes_per_week": 25}})
        self.assertEqual(s["club"]["teams"][0], "Events")
        self.assertEqual(len(s["onboarding"]["items"]), 6)

    def test_patch_merges_and_persists_json(self):
        s = db.set_settings(self.conn, {"wake_time": "06:45", "meals": [{"name": "Lunch", "start": "13:00", "end": "13:30"}]})
        self.assertEqual(s["wake_time"], "06:45")
        self.assertEqual(db.get_settings(self.conn)["meals"][0]["start"], "13:00")
        self.assertEqual(db.get_settings(self.conn)["sleep_time"], "23:30")

    def test_validation(self):
        bad = [{"wake_time": "8am"}, {"buffer_min": -1}, {"max_planned_ratio": 2}, {"theme": "neon"},
               {"class_days": [9]}, {"term_end": "soon"}, {"unknown_key": 1}, {"prayer_blocks": "yes"},
               {"weekly_targets": {"academic_blocks": [9, 2]}}, {"reminder_leads": {"exam": [60]}},
               {"allowed_roots": "D:\\"}, {"meals": [{"name": "x", "start": "1pm", "end": "2pm"}]},
               {"block_min": 90}]
        for body in bad:
            with self.assertRaises(db.ValidationError, msg=body):
                db.set_settings(self.conn, body)
        with self.assertRaises(db.ValidationError):
            db.set_settings(self.conn, {})
        self.assertEqual(db.get_settings(self.conn)["block_min"], 25)    # nothing partially applied


class BackupTests(unittest.TestCase):
    def test_backup_keeps_newest_14(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.db"
            conn = db.connect(path)
            db.migrate(conn)
            db.insert_row(conn, "courses", {"code": "X", "title": "Y"}, NOW)
            conn.commit()
            conn.close()
            backups = Path(tmp) / "backups"
            made = [db.backup_database(path, backups, NOW + timedelta(seconds=i), keep=14) for i in range(17)]
            files = sorted(p.name for p in backups.glob("compass-*.db"))
            self.assertEqual(len(files), 14)
            self.assertNotIn(made[0].name, files)
            self.assertIn(made[-1].name, files)
            copy = sqlite3.connect(str(made[-1]))
            self.assertEqual(copy.execute("SELECT count(*) FROM courses").fetchone()[0], 1)
            copy.close()

    def test_same_second_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.db"
            conn = db.connect(path)
            db.migrate(conn)
            conn.commit()
            conn.close()
            a = db.backup_database(path, Path(tmp) / "b", NOW)
            b = db.backup_database(path, Path(tmp) / "b", NOW)
            self.assertNotEqual(a, b)

    def test_a_damaged_database_never_pushes_out_a_good_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, backups = Path(tmp) / "c.db", Path(tmp) / "b"
            conn = db.connect(path)
            db.migrate(conn)
            db.insert_row(conn, "courses", {"code": "X", "title": "Y"}, NOW)
            conn.commit()
            conn.close()
            good = {db.backup_database(path, backups, NOW + timedelta(seconds=i)).name for i in range(14)}
            damage_a_page(path)
            made = [db.backup_database(path, backups, NOW + timedelta(minutes=1, seconds=i)) for i in range(20)]
            self.assertEqual({p.name for p in backups.glob("compass-*.db")}, good)
            self.assertTrue(all(p.name.startswith(db.DAMAGED_PREFIX) for p in made))
            self.assertEqual(sorted(p.name for p in backups.glob("damaged-*.db")),
                             sorted(p.name for p in made[-3:]))              # the newest few, for rescue

    def test_an_empty_database_never_pushes_out_a_copy_with_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, backups = Path(tmp) / "c.db", Path(tmp) / "b"
            conn = db.connect(path)
            db.migrate(conn)
            db.write_setting(conn, "setup_done", True)          # settings alone are not the user's records
            conn.commit()
            backups.mkdir()
            good = {f"compass-20260101-0900{i:02d}.db" for i in range(14)}
            for name in good:
                (backups / name).write_bytes(b"copy")
            made = [db.backup_database(path, backups, NOW + timedelta(seconds=i)) for i in range(20)]
            self.assertEqual({p.name for p in backups.glob("compass-*.db")}, good)
            self.assertEqual(sorted(p.name for p in backups.glob("empty-*.db")),
                             sorted(p.name for p in made[-3:]))
            db.insert_row(conn, "courses", {"code": "X", "title": "Y"}, NOW)
            conn.commit()
            conn.close()
            first = db.backup_database(path, backups, NOW + timedelta(minutes=1))
            self.assertTrue(first.name.startswith("compass-"))
            self.assertEqual(len(good - {p.name for p in backups.glob("compass-*.db")}), 1)

    def test_an_empty_copy_is_not_a_good_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, backups = Path(tmp) / "c.db", Path(tmp) / "b"
            conn = db.connect(path)
            db.migrate(conn)
            conn.close()
            self.assertTrue(db.backup_database(path, backups, NOW).name.startswith(db.EMPTY_PREFIX))
            self.assertFalse(db.has_good_backup(backups))

    def test_an_empty_database_still_names_its_upgrade_and_term_copies_as_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, backups = Path(tmp) / "c.db", Path(tmp) / "b"
            conn = db.connect(path)
            db.migrate(conn)
            conn.close()
            made = db.backup_database(path, backups, NOW, keep=5, prefix="before-upgrade")
            self.assertTrue(made.name.startswith("before-upgrade-"))

    def test_a_copy_that_fails_half_way_is_not_left_behind(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, backups = Path(tmp) / "c.db", Path(tmp) / "b"
            path.write_bytes(b"not a database " * 100)
            with self.assertRaises(sqlite3.DatabaseError):
                db.backup_database(path, backups, NOW)
            self.assertEqual(list(backups.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
