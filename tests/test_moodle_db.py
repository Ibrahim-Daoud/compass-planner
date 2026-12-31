"""Schema version 4: the Moodle tables (mapping, item links, runs) and the upgrade from version 3."""

import sqlite3
import unittest
from unittest import mock
from datetime import datetime

from app import actions, db
from tests import fixture_seed

NOW = datetime(2026, 10, 17, 10, 0)
NEW_TABLES = ["moodle_courses", "moodle_items", "moodle_runs"]


@mock.patch("app.runway.sync_assessment", lambda *a, **k: None)      # the runway table only exists from schema 7
def v3_database(conn):
    """A database exactly as version 3 left it, with data: the seed, an assessment and one Tell Compass apply."""
    for fn in (db._migration_1, db._migration_2, db._migration_3):
        fn(conn)
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    with conn:
        fixture_seed.seed(conn, NOW)
        course = conn.execute("SELECT id FROM courses WHERE code = 'SW 612'").fetchone()[0]
        db.insert_row(conn, "assessments", {"course_id": course, "type": "quiz", "title": "SW 612 Quiz 3",
                                            "due": "2026-10-19T13:00"}, NOW)
        log = actions.create_proposal(conn, NOW, "tell", "SW 612 quiz 4", [
            {"op": "add_assessment", "fields": {"course_id": course, "type": "quiz", "title": "Quiz 4",
                                                "date": "2026-10-26", "time": "13:00"}}])
        actions.apply_proposal(conn, NOW, log, [{"key": "1", "checked": True}])
        db.set_meta(conn, "note", "kept")


def table_names(conn):
    return sorted(r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))


def dump(conn, names):
    # settings rows that migration 10 rewrites on purpose (see tests/test_career_club.py) are left out
    skip = " WHERE key NOT IN ('career', 'weekly_targets')"
    return {n: [tuple(r) for r in conn.execute(f"SELECT * FROM {n}{skip if n == 'settings' else ''} ORDER BY 1, 2")]
            for n in names}


class MigrationFourTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_version_four_is_current(self):
        self.assertEqual(db.SCHEMA_VERSION, 16)
        self.assertEqual([v for v, _ in db.MIGRATIONS][-1], 16)

    def test_upgrading_a_v3_database_keeps_every_row(self):
        v3_database(self.conn)
        old_tables = table_names(self.conn)
        old_sql = {r[0]: r[1] for r in self.conn.execute("SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        before = dump(self.conn, old_tables)
        self.assertEqual(db.get_user_version(self.conn), 3)
        for name in NEW_TABLES:
            self.assertNotIn(name, old_tables)

        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)

        self.assertEqual(db.get_user_version(self.conn), db.SCHEMA_VERSION)
        self.assertEqual(dump(self.conn, old_tables), before)                       # nothing lost or changed
        new_sql = {r[0]: r[1] for r in self.conn.execute("SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        for name, sql in old_sql.items():
            self.assertEqual(new_sql[name], sql, name)                              # old tables untouched
        self.assertEqual(table_names(self.conn), sorted(old_tables + NEW_TABLES + ["event_exceptions", "notifications", "runway", "export_keys", "workplaces", "work_sessions", "work_timer"]))
        for name in NEW_TABLES:
            self.assertEqual(self.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(db.get_meta(self.conn, "note"), "kept")

    def test_the_upgraded_database_works_with_the_new_ops(self):
        v3_database(self.conn)
        db.migrate(self.conn)
        course = self.conn.execute("SELECT id FROM courses WHERE code = 'SW 614'").fetchone()[0]
        moodle = {"key": "assign:1", "course": 4109, "seen": {"title": "SW 614 Assignment 1"}}
        log = actions.create_proposal(self.conn, NOW, "moodle", "Check Moodle", [
            {"op": "add_assessment", "fields": {"course_id": course, "type": "assignment", "title": "Assignment 1",
                                                "date": "2026-10-20", "time": "23:57", "moodle": moodle}}])
        applied = actions.apply_proposal(self.conn, NOW, log, [{"key": "1", "checked": True}])
        self.assertEqual(self.conn.execute("SELECT key FROM moodle_items").fetchall()[0][0], "assign:1")
        self.assertEqual(len(actions.undo_log(self.conn, NOW, applied["log_id"])["undone"]), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_items").fetchone()[0], 0)

    def test_migrating_again_changes_nothing(self):
        v3_database(self.conn)
        db.migrate(self.conn)
        tables = table_names(self.conn)
        before = dump(self.conn, tables)
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)
        self.assertEqual(dump(self.conn, tables), before)

    def test_a_failed_migration_rolls_back(self):
        v3_database(self.conn)
        original = db.MIGRATIONS

        def broken(conn):
            db._migration_4(conn)
            raise RuntimeError("boom")

        db.MIGRATIONS = [*original[:3], (4, broken)]
        try:
            with self.assertRaises(RuntimeError):
                db.migrate(self.conn)
        finally:
            db.MIGRATIONS = original
        self.assertEqual(db.get_user_version(self.conn), 3)
        for name in NEW_TABLES:
            self.assertNotIn(name, table_names(self.conn))
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)                      # and it can be done properly afterwards

    def test_a_v1_database_goes_straight_to_v4(self):
        db._migration_1(self.conn)
        self.conn.execute("ALTER TABLE assessments DROP COLUMN import_title")
        self.conn.execute("ALTER TABLE assessments DROP COLUMN import_due")
        self.conn.execute("PRAGMA user_version = 1")
        self.conn.commit()
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)
        for name in NEW_TABLES + ["assistant_log"]:
            self.assertIn(name, table_names(self.conn))

    def test_columns_and_defaults(self):
        db.migrate(self.conn)
        cols = lambda t: {r[1]: (r[2], r[3], r[5]) for r in self.conn.execute(f"PRAGMA table_info({t})")}  # noqa: E731
        self.assertEqual(set(cols("moodle_courses")), {"moodle_id", "shortname", "fullname", "course_ids", "ignored",
                                                       "confirmed", "last_seen", "updated_at"})
        self.assertEqual(set(cols("moodle_items")), {"key", "moodle_course_id", "assessment_id", "last_seen", "updated_at"})
        self.assertEqual(set(cols("moodle_runs")), {"id", "started_at", "finished_at", "status", "progress", "diff", "errors"})
        self.conn.execute("INSERT INTO moodle_courses (moodle_id, updated_at) VALUES (1, '2026-10-17T10:00')")
        row = self.conn.execute("SELECT course_ids, ignored, confirmed FROM moodle_courses").fetchone()
        self.assertEqual(tuple(row), ("[]", 0, 0))
        self.conn.execute("INSERT INTO moodle_runs (started_at) VALUES ('2026-10-17T10:00')")
        row = self.conn.execute("SELECT status, progress, errors FROM moodle_runs").fetchone()
        self.assertEqual(tuple(row), ("running", "", "[]"))

    def test_deleting_an_assessment_leaves_the_item_unlinked_and_one_assessment_has_one_item(self):
        db.migrate(self.conn)
        with self.conn:
            fixture_seed.seed(self.conn, NOW)
            course = self.conn.execute("SELECT id FROM courses LIMIT 1").fetchone()[0]
            a = db.insert_row(self.conn, "assessments", {"course_id": course, "type": "quiz", "title": "Q", "due": "2026-10-20T10:00"}, NOW)
            self.conn.execute("INSERT INTO moodle_items (key, assessment_id, updated_at) VALUES ('quiz:1', ?, 'x')", (a["id"],))
        with self.assertRaises(sqlite3.IntegrityError):                 # a second item for the same assessment
            self.conn.execute("INSERT INTO moodle_items (key, assessment_id, updated_at) VALUES ('quiz:2', ?, 'x')", (a["id"],))
        with self.conn:
            db.delete_row(self.conn, "assessments", a["id"])
        row = self.conn.execute("SELECT assessment_id FROM moodle_items WHERE key = 'quiz:1'").fetchone()
        self.assertIsNone(row[0])
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_the_new_tables_are_not_exposed_through_generic_crud(self):
        for name in NEW_TABLES:
            self.assertNotIn(name, db.COLLECTIONS)
            self.assertNotIn(name, db.TABLES)


if __name__ == "__main__":
    unittest.main()
