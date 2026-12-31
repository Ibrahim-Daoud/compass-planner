"""Schema version 3 (still part of the chain): the assistant log table, the upgrade from version 2, retention and settings."""

import json
import sqlite3
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta
from pathlib import Path

from app import actions, api, db
from tests import fixture_seed

NOW = datetime(2026, 10, 16, 10, 0)


@mock.patch("app.runway.sync_assessment", lambda *a, **k: None)      # the runway table only exists from schema 7
def v2_database(conn):
    """A database exactly as version 2 left it, filled with data (the seed plus extras)."""
    db._migration_1(conn)
    db._migration_2(conn)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    with conn:
        fixture_seed.seed(conn, NOW)
        conn.execute("DELETE FROM settings WHERE key = 'assistant'")     # a v2 database has no such setting
        course = conn.execute("SELECT id FROM courses WHERE code = 'SW 612'").fetchone()[0]
        quiz = db.insert_row(conn, "assessments", {"course_id": course, "type": "quiz", "title": "Quiz 3",
                                                   "due": "2026-10-19T13:00", "weight": 5}, NOW)
        event = db.insert_row(conn, "events", {"title": "SW 612 Lecture", "course_id": course, "kind": "lecture",
                                               "start": "2026-10-12T10:00", "end": "2026-10-12T10:50",
                                               "recurrence": "weekly", "days_of_week": [1, 3]}, NOW)
        db.insert_row(conn, "attendance", {"event_id": event["id"], "date": "2026-10-14", "status": "absent"}, NOW)
        db.insert_row(conn, "day_plans", {"date": "2026-10-16", "mode": "mvd", "note": "Tired"}, NOW)
        db.insert_row(conn, "focus_sessions", {"started_at": "2026-10-15T20:00", "minutes": 25}, NOW)
        db.insert_row(conn, "flashcards", {"deck": "SW 612", "front": "ER", "back": "Entity-relationship"}, NOW)
        db.set_meta(conn, "note", "kept")
    return quiz


def table_names(conn):
    return sorted(r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))


def dump(conn, names):
    # settings rows that migration 10 rewrites on purpose (see tests/test_career_club.py) are left out
    skip = " WHERE key NOT IN ('career', 'weekly_targets')"
    return {n: [tuple(r) for r in conn.execute(f"SELECT * FROM {n}{skip if n == 'settings' else ''} ORDER BY 1, 2")]
            for n in names}


class MigrationThreeTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def test_the_migration_chain(self):
        self.assertEqual(db.SCHEMA_VERSION, 16)
        self.assertEqual([v for v, _ in db.MIGRATIONS], [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16])

    def test_upgrading_a_v2_database_keeps_every_row(self):
        v2_database(self.conn)
        old_tables = table_names(self.conn)
        old_sql = {r[0]: r[1] for r in self.conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        before = dump(self.conn, old_tables)
        self.assertEqual(db.get_user_version(self.conn), 2)
        self.assertNotIn("assistant_log", old_tables)

        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)

        self.assertEqual(db.get_user_version(self.conn), db.SCHEMA_VERSION)
        self.assertEqual(dump(self.conn, old_tables), before)                  # nothing lost or changed
        new_sql = {r[0]: r[1] for r in self.conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        for name, sql in old_sql.items():
            self.assertEqual(new_sql[name], sql, name)                         # old tables untouched
        self.assertEqual(table_names(self.conn), sorted(old_tables + ["assistant_log", "moodle_courses", "moodle_items", "moodle_runs", "event_exceptions", "notifications", "runway", "export_keys", "workplaces", "work_sessions", "work_timer"]))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assistant_log").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(db.get_meta(self.conn, "note"), "kept")

    def test_the_upgraded_database_works_for_the_new_features(self):
        quiz = v2_database(self.conn)
        db.migrate(self.conn)
        self.assertEqual(db.get_settings(self.conn)["assistant"],
                         {"enabled": True, "model": "qwen3:8b", "submit_on_pause": False})
        log = actions.create_proposal(self.conn, NOW, "tell", "submitted the quiz", [
            {"op": "mark_assessment", "fields": {"target": quiz["id"], "status": "submitted"}}])
        self.assertEqual(actions.apply_proposal(self.conn, NOW, log, [{"key": "1", "checked": True}])["log_id"], log)
        self.assertEqual(db.get_row(self.conn, "assessments", quiz["id"])["status"], "submitted")
        self.assertEqual(len(actions.undo_log(self.conn, NOW, log)["undone"]), 1)
        self.assertEqual(db.get_row(self.conn, "assessments", quiz["id"])["status"], "upcoming")

    def test_migrating_again_changes_nothing(self):
        v2_database(self.conn)
        db.migrate(self.conn)
        tables = table_names(self.conn)
        before = dump(self.conn, tables)
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)
        self.assertEqual(dump(self.conn, tables), before)

    def test_a_v1_database_goes_straight_to_the_current_version(self):
        db._migration_1(self.conn)
        self.conn.execute("ALTER TABLE assessments DROP COLUMN import_title")
        self.conn.execute("ALTER TABLE assessments DROP COLUMN import_due")
        self.conn.execute("PRAGMA user_version = 1")
        self.conn.commit()
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)
        self.assertIn("assistant_log", table_names(self.conn))

    def test_a_fresh_database_has_the_table(self):
        db.migrate(self.conn)
        columns = {r[1]: (r[2], r[3], r[5]) for r in self.conn.execute("PRAGMA table_info(assistant_log)")}
        self.assertEqual(set(columns), {"id", "created_at", "kind", "text", "engine", "model", "ms", "status",
                                        "source_ref", "source", "proposal", "applied", "undo", "applied_at",
                                        "undone_at"})
        self.assertEqual(columns["id"][2], 1)                       # primary key
        for required in ("created_at", "kind", "text", "status"):
            self.assertEqual(columns[required][1], 1, required)     # NOT NULL

    def test_defaults_and_source_ref_is_unique(self):
        db.migrate(self.conn)
        self.conn.execute("INSERT INTO assistant_log (created_at) VALUES ('2026-10-16T10:00')")
        row = self.conn.execute("SELECT kind, text, status FROM assistant_log").fetchone()
        self.assertEqual(tuple(row), ("tell", "", "pending"))
        for _ in range(2):                                          # NULL refs never collide
            self.conn.execute("INSERT INTO assistant_log (created_at, source_ref) VALUES ('2026-10-16T10:00', NULL)")
        self.conn.execute("INSERT INTO assistant_log (created_at, source_ref) VALUES ('2026-10-16T10:00', 'email:1')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO assistant_log (created_at, source_ref) VALUES ('2026-10-16T10:00', 'email:1')")

    def test_the_new_table_is_not_exposed_through_generic_crud(self):
        self.assertNotIn("assistant_log", db.COLLECTIONS)
        self.assertNotIn("assistant_log", db.TABLES)

    def test_a_failed_migration_rolls_back(self):
        v2_database(self.conn)
        original = db.MIGRATIONS

        def broken(conn):
            conn.execute("CREATE TABLE half_done (x)")
            raise RuntimeError("boom")

        db.MIGRATIONS = [*original[:2], (3, broken)]
        try:
            with self.assertRaises(RuntimeError):
                db.migrate(self.conn)
        finally:
            db.MIGRATIONS = original
        self.assertEqual(db.get_user_version(self.conn), 2)
        self.assertNotIn("half_done", table_names(self.conn))


class StartupUpgradeTests(unittest.TestCase):
    def backups(self, tmp):
        return sorted((Path(tmp) / "backups").glob("*.db"))

    def test_startup_backs_up_a_v2_file_then_upgrades_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "compass.db"
            conn = db.connect(path)
            v2_database(conn)
            conn.close()
            app = api.App(path, clock=lambda: NOW, backups_dir=Path(tmp) / "backups")
            info = app.startup()
            self.assertEqual((info["schema_version"], info["seeded"]), (db.SCHEMA_VERSION, False))
            versions = []
            for copy in self.backups(tmp):
                c = sqlite3.connect(str(copy))
                try:
                    versions.append(c.execute("PRAGMA user_version").fetchone()[0])
                finally:
                    c.close()
            self.assertEqual(sorted(versions), [2, db.SCHEMA_VERSION])         # a copy of the old file, and the new one
            conn = db.connect(path)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0], 9)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 1)
            finally:
                conn.close()

    def test_a_new_or_current_database_gets_only_the_normal_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = api.App(Path(tmp) / "compass.db", clock=lambda: NOW, backups_dir=Path(tmp) / "backups")
            app.startup()
            self.assertEqual(len(self.backups(tmp)), 1)
            app.startup()
            self.assertEqual(len(self.backups(tmp)), 2)

    def test_startup_without_backups_makes_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "compass.db"
            conn = db.connect(path)
            v2_database(conn)
            conn.close()
            api.App(path, clock=lambda: NOW, backups_dir=Path(tmp) / "backups").startup(make_backup=False)
            self.assertFalse((Path(tmp) / "backups").exists())


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.migrate(self.conn)

    def add(self, created, status):
        return self.conn.execute("INSERT INTO assistant_log (created_at, status) VALUES (?, ?)",
                                 (created, status)).lastrowid

    def test_ninety_days_exactly(self):
        edge = (NOW - timedelta(days=90)).strftime("%Y-%m-%dT%H:%M")
        just_over = (NOW - timedelta(days=90, minutes=1)).strftime("%Y-%m-%dT%H:%M")
        keep = self.add(edge, "applied")
        self.add(just_over, "applied")
        self.assertEqual(db.purge_assistant_log(self.conn, NOW), 1)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT id FROM assistant_log")], [keep])

    def test_pending_survives_and_every_other_status_goes(self):
        old = "2026-01-01T00:00"
        ids = {s: self.add(old, s) for s in ("pending", "applied", "dismissed", "undone")}
        self.assertEqual(db.purge_assistant_log(self.conn, NOW), 3)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT id FROM assistant_log")], [ids["pending"]])


class AssistantSettingTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.migrate(self.conn)

    def test_default_and_merge(self):
        self.assertEqual(db.get_settings(self.conn)["assistant"],
                         {"enabled": True, "model": "qwen3:8b", "submit_on_pause": False})
        out = db.set_settings(self.conn, {"assistant": {"submit_on_pause": True}})
        self.assertEqual(out["assistant"], {"enabled": True, "model": "qwen3:8b", "submit_on_pause": True})
        stored = json.loads(self.conn.execute("SELECT value FROM settings WHERE key = 'assistant'").fetchone()[0])
        self.assertEqual(stored, out["assistant"])

    def test_model_name_is_trimmed(self):
        out = db.set_settings(self.conn, {"assistant": {"model": "  qwen3.5:4b "}})
        self.assertEqual(out["assistant"]["model"], "qwen3.5:4b")

    def test_bad_values(self):
        for bad in ({"model": 5}, {"model": " "}, {"model": "x" * 81}, {"enabled": 1}, {"submit_on_pause": "no"},
                    {"host": "10.0.0.1"}, [], "qwen3:8b"):
            with self.assertRaises(db.ValidationError, msg=bad):
                db.set_settings(self.conn, {"assistant": bad})

    def test_the_defaults_are_not_shared_between_calls(self):
        db.get_settings(self.conn)["assistant"]["model"] = "changed"
        self.assertEqual(db.get_settings(self.conn)["assistant"]["model"], "qwen3:8b")
        db.set_settings(self.conn, {"assistant": {"model": "other"}})
        self.assertEqual(db.DEFAULT_ASSISTANT["model"], "qwen3:8b")


class BuildRecordTests(unittest.TestCase):
    """``build_record`` is ``insert_row`` without the insert: same checks, same result."""

    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.migrate(self.conn)

    def test_matches_what_insert_stores(self):
        body = {"title": "Workshop", "kind": "lecture", "start": "2026-10-22T10:00", "end": "2026-10-22T11:00"}
        record = db.build_record("events", body, NOW)
        stored = db.insert_row(self.conn, "events", body, NOW)
        for key, value in record.items():
            self.assertEqual(stored[key], value, key)
        self.assertEqual(record["required"], 1)

    def test_same_errors_as_insert(self):
        for table, body in (("events", {"title": "x", "start": "2026-10-22T11:00", "end": "2026-10-22T10:00"}),
                            ("tasks", {"title": "x"}), ("assessments", {"title": "x", "due": "2026-10-22"}),
                            ("tasks", {"title": "x", "category": "academic", "bogus": 1})):
            with self.assertRaises(db.ValidationError) as built:
                db.build_record(table, body, NOW)
            with self.assertRaises(db.ValidationError) as inserted:
                db.insert_row(self.conn, table, body, NOW)
            self.assertEqual(str(built.exception), str(inserted.exception))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    def test_does_not_write(self):
        db.build_record("tasks", {"title": "x", "category": "academic"}, NOW)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
