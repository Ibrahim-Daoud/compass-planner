"""Upgrading a database made by Compass 1.0.1 keeps every row; the copy made before the upgrade restores."""

import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from app import api, dataops, db
from tests import support  # noqa: F401  (pins the time zone)

FIXTURE = Path(__file__).parent / "fixtures" / "schema15.sql"
NOW = datetime(2026, 12, 31, 12, 0)


def rows(path, like=None):
    """``{table: (columns, rows)}``; with ``like``, only the tables and columns that it has."""
    conn = sqlite3.connect(str(path))
    try:
        names = like or [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        out = {}
        for name in names:
            columns = like[name][0] if like else [r[1] for r in conn.execute(f"PRAGMA table_info({name})")]
            out[name] = (columns, conn.execute(f"SELECT {', '.join(columns)} FROM {name} ORDER BY rowid").fetchall())
        return out
    finally:
        conn.close()


class UpgradeFrom101Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "compass.db"
        conn = sqlite3.connect(str(self.path))
        conn.executescript(FIXTURE.read_text(encoding="utf-8"))
        conn.execute("PRAGMA user_version = 15")
        conn.close()
        self.old = rows(self.path)

    def app(self, path):
        app = api.App(path, clock=lambda: NOW)
        app.startup()
        return app

    def before_upgrade_copy(self):
        copies = list((self.folder / "backups").glob("before-upgrade-*.db"))
        self.assertEqual(len(copies), 1)
        return copies[0]

    def test_every_table_has_rows_and_keeps_them(self):
        self.assertEqual([name for name, (_, found) in self.old.items() if not found], [])
        self.app(self.path)
        self.assertEqual(rows(self.path, like=self.old), self.old)
        copy = self.before_upgrade_copy()
        self.assertEqual(rows(copy), self.old)
        conn = sqlite3.connect(str(copy))
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 15)

    def test_the_upgraded_database_serves_the_main_pages(self):
        app = self.app(self.path)
        conn = db.connect(self.path)
        self.addCleanup(conn.close)
        self.assertFalse(db.get_settings(conn)["modules"].get("work"))     # Work hours came later: stays off
        for path in ("/api/bootstrap", "/api/today", "/api/calendar?from=2026-12-28&to=2027-01-03", "/api/courses",
                     "/api/tasks", "/api/risk", "/api/stats/week", "/api/work"):
            with self.subTest(path):
                answer = api.handle(app, "GET", path, {})
                self.assertEqual(answer.status, 200, answer.body[:300])


    def test_the_copy_made_before_the_upgrade_restores_into_a_new_install(self):
        self.app(self.path)
        other = self.folder / "new"
        app = self.app(other / "compass.db")
        dataops.restore(app.db_path, app.backups_dir, self.before_upgrade_copy().read_bytes(), NOW)
        now = rows(app.db_path, like=self.old)
        for name, (_, found) in self.old.items():
            if name != "settings":
                self.assertEqual(now[name][1], found, name)
        # A restore re-checks every setting: the checklist keeps its flags only, and Work hours is filled in as off.
        was, got = dict(self.old["settings"][1]), dict(now["settings"][1])
        self.assertEqual({key for key in was if was[key] != got.get(key)}, {"onboarding", "modules"})
        conn = db.connect(app.db_path)
        self.addCleanup(conn.close)
        self.assertFalse(db.get_settings(conn)["modules"]["work"])


if __name__ == "__main__":
    unittest.main()
