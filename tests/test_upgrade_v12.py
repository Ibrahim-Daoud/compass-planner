"""Upgrading a populated version 12 or 13 database keeps every row and setting; its backup restores."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from app import dataops, db
from tests import support  # noqa: F401  (pins the time zone)

FIXTURE = Path(__file__).parent / "fixtures" / "schema12.sql"
NOW = datetime(2026, 10, 18, 9, 0)


def load(path, version):
    """The fixture as a database file of the given schema version (12 and 13 have the same tables)."""
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(FIXTURE.read_text(encoding="utf-8"))
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
    finally:
        conn.close()


def dump(conn):
    """Every row of every table, without the columns versions 14 and 15 add or the (empty) tables 15 and 16 add."""
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT IN "
                                        "('export_keys', 'workplaces', 'work_sessions', 'work_timer') ORDER BY name")]
    out = {}
    for name in names:
        rows = [{k: r[k] for k in r.keys() if (name, k) not in (("courses", "term"), ("events", "source_uid"))}
                for r in conn.execute(f"SELECT * FROM {name}")]
        out[name] = sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))
    return out


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def open(self, path):
        conn = db.connect(path)
        self.addCleanup(conn.close)
        return conn

    def test_every_row_and_setting_survives(self):
        for version in (12, 13):
            with self.subTest(version=version):
                path = self.folder / f"v{version}.db"
                load(path, version)
                conn = self.open(path)
                self.assertNotIn("term", {r[1] for r in conn.execute("PRAGMA table_info(courses)")})
                before = dump(conn)
                stored = db.get_settings(conn)
                self.assertEqual(db.migrate(conn), db.SCHEMA_VERSION)
                self.assertEqual(dump(conn), before)
                self.assertEqual(db.get_settings(conn), stored)
                self.assertEqual({r["term"] for r in conn.execute("SELECT term FROM courses")}, {""})
                s = db.get_settings(conn)
                self.assertEqual((s["role"], s["hidden_pages"], s["term_name"], s["term_start"], s["past_terms"]),
                                 ("student", [], "", "", []))
                self.assertEqual(s["term_end"], "2026-12-17")

    def test_migration_14_can_run_twice(self):
        path = self.folder / "v13.db"
        load(path, 13)
        conn = self.open(path)
        db.migrate(conn)
        db._migration_14(conn)
        self.assertEqual([r[1] for r in conn.execute("PRAGMA table_info(courses)")].count("term"), 1)

    def test_events_gain_an_empty_source_uid_once(self):
        path = self.folder / "v14.db"
        load(path, 13)
        conn = self.open(path)
        conn.execute("INSERT INTO events (title, category, kind, start, end, all_day, recurrence, location, notes, "
                     "confirmed, required, created_at, updated_at) VALUES ('e', '', 'event', '2026-10-20T10:00', "
                     "'2026-10-20T11:00', 0, 'none', '', '', 1, 0, '2026-10-01T08:00', '2026-10-01T08:00')")
        conn.commit()
        db.migrate(conn)
        db._migration_15(conn)
        self.assertEqual([r[1] for r in conn.execute("PRAGMA table_info(events)")].count("source_uid"), 1)
        self.assertEqual({r[0] for r in conn.execute("SELECT source_uid FROM events")}, {None})

    def test_a_version_12_backup_restores(self):
        backup = self.folder / "old.db"
        load(backup, 12)
        live = self.folder / "live.db"
        conn = self.open(live)
        db.migrate(conn)
        dataops.restore(live, self.folder / "backups", backup.read_bytes(), NOW)
        self.assertEqual(db.get_user_version(conn), db.SCHEMA_VERSION)
        self.assertEqual(db.get_settings(conn)["role"], "student")
        self.assertEqual([c["code"] for c in db.select_rows(conn, "courses")], ["CS 101", "CS 101 L", "MA 100"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
