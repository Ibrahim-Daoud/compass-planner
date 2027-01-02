"""First-run setup: profile settings, Moodle address, backup download and restore, upgrade adoption."""

import http.client
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from app import api, dataops, db, icsio, moodle, seed
from tests import TEST_BASE
from tests.support import damage_a_page
from tests.test_api import ApiCase
from tests.test_upgrade_v12 import load

NOW = datetime(2026, 10, 18, 9, 0)


def memory_db():
    conn = db.connect(":memory:")
    db.migrate(conn)
    return conn


class DamagedDataTests(unittest.TestCase):
    def test_the_page_is_told_until_a_good_copy_is_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "compass.db"
            app = api.App(path, clock=lambda: NOW)
            app.startup()
            conn = app.connect()
            with conn:
                db.insert_row(conn, "courses", {"code": "X", "title": "Y"}, NOW)    # something worth keeping
            conn.close()
            app.startup()
            good = dataops.snapshot_bytes(path)
            self.assertIs(app.damaged, False)
            damage_a_page(path)
            app.startup()
            self.assertIs(app.damaged, True)
            conn = app.connect()
            try:
                body = api.h_bootstrap(api.Request(app, "GET", "/api/bootstrap", {}, {}, b"", conn))
                self.assertIs(body["data_damaged"], True)
                self.assertIs(body["good_backup"], True)
                self.assertEqual(body["backups_dir"], str(app.backups_dir))
                saved = api.h_backup(api.Request(app, "POST", "/api/backup", {}, {}, b"", conn))
                self.assertIs(saved["damaged"], True)
                for copy in app.backups_dir.glob("compass-*.db"):
                    copy.unlink()
                body = api.h_bootstrap(api.Request(app, "GET", "/api/bootstrap", {}, {}, b"", conn))
                self.assertIs(body["good_backup"], False)          # only damaged- copies: promise nothing
                api.h_restore(api.Request(app, "POST", "/api/restore", {}, {}, good, conn))
            finally:
                conn.close()
            self.assertIs(app.damaged, False)


class ProfileSettingTests(unittest.TestCase):
    def setUp(self):
        self.conn = memory_db()
        self.addCleanup(self.conn.close)

    def test_new_settings_have_empty_defaults(self):
        s = db.get_settings(self.conn)
        self.assertEqual((s["profile_name"], s["university"], s["student_id"], s["programme"], s["moodle_url"]),
                         ("", "", "", "", ""))
        self.assertIs(s["setup_done"], False)
        self.assertEqual(s["modules"], {"club": False, "career": False, "research": False, "prayer": False, "work": False})

    def test_text_settings_are_trimmed_and_limited(self):
        s = db.set_settings(self.conn, {"profile_name": "  Sam   Lee ", "programme": "Year 2 Computer Science"})
        self.assertEqual((s["profile_name"], s["programme"]), ("Sam Lee", "Year 2 Computer Science"))
        with self.assertRaises(db.ValidationError):
            db.set_settings(self.conn, {"profile_name": "x" * 200})
        with self.assertRaises(db.ValidationError):
            db.set_settings(self.conn, {"university": 5})

    def test_moodle_url(self):
        ok = db.set_settings(self.conn, {"moodle_url": "https://Moodle.Example.edu/"})["moodle_url"]
        self.assertEqual(ok, "https://moodle.example.edu")
        self.assertEqual(db.set_settings(self.conn, {"moodle_url": "https://x.example.edu/moodle/"})["moodle_url"],
                         "https://x.example.edu/moodle")
        self.assertEqual(db.set_settings(self.conn, {"moodle_url": ""})["moodle_url"], "")
        for bad in ("http://moodle.example.edu", "moodle.example.edu", "https://", "https://localhost",
                    "https://u:p@moodle.example.edu", "https://moodle.example.edu/?a=1", 5):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.set_settings(self.conn, {"moodle_url": bad})

    def test_modules(self):
        s = db.set_settings(self.conn, {"modules": {"club": True}})
        self.assertEqual(s["modules"], {"club": True, "career": False, "research": False, "prayer": False, "work": False})
        for bad in ({"club": "yes"}, {"gym": True}, [], "club"):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.set_settings(self.conn, {"modules": bad})

    def test_setup_done_is_a_bool(self):
        self.assertIs(db.set_settings(self.conn, {"setup_done": True})["setup_done"], True)
        with self.assertRaises(db.ValidationError):
            db.set_settings(self.conn, {"setup_done": "yes"})

    def test_term_end_can_be_cleared(self):
        db.set_settings(self.conn, {"term_end": "2027-01-10"})
        self.assertEqual(db.set_settings(self.conn, {"term_end": ""})["term_end"], "")


class MoodleAddressTests(unittest.TestCase):
    def tearDown(self):
        moodle.set_base_url(TEST_BASE)

    def test_nothing_works_until_an_address_is_set(self):
        moodle.set_base_url("")
        with self.assertRaises(moodle.NotConfigured) as ctx:
            moodle.Client("0123456789abcdef0123456789abcdef")
        self.assertIn("Settings", ctx.exception.message)
        with self.assertRaises(moodle.NotConfigured):
            moodle.launch_url("abc")
        with self.assertRaises(moodle.NotConfigured):
            moodle.validate_calendar_url(TEST_BASE + "/calendar/export_execute.php?authtoken=a")

    def test_the_configured_address_is_the_default(self):
        moodle.set_base_url("https://lms.example.org")
        self.assertEqual(moodle.Client("0123456789abcdef0123456789abcdef").base_url, "https://lms.example.org")
        self.assertTrue(moodle.launch_url("abc").startswith("https://lms.example.org/admin/tool/mobile/launch.php?"))

    def test_a_site_under_a_path(self):
        moodle.set_base_url("https://lms.example.org/moodle")
        url = "https://lms.example.org/moodle/calendar/export_execute.php?userid=1&authtoken=zz"
        self.assertEqual(moodle.validate_calendar_url(url), url)
        self.assertTrue(moodle.launch_url("abc").startswith("https://lms.example.org/moodle/admin/tool/"))


class DataOpsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "compass.db"
        self.backups = self.root / "backups"
        conn = db.connect(self.db_path)
        db.migrate(conn)
        with conn:
            seed.seed(conn, NOW)
            db.insert_row(conn, "courses", {"code": "CS 101", "title": "Intro"}, NOW)
        conn.close()

    def count(self, path=None):
        conn = sqlite3.connect(str(path or self.db_path))
        try:
            return conn.execute("SELECT count(*) FROM courses").fetchone()[0]
        finally:
            conn.close()

    def test_snapshot_is_a_complete_database(self):
        data = dataops.snapshot_bytes(self.db_path)
        copy = self.root / "copy.db"
        copy.write_bytes(data)
        self.assertEqual(self.count(copy), 1)
        self.assertEqual(dataops.check_database(copy), db.SCHEMA_VERSION)

    def test_a_snapshot_holds_nothing_of_a_deleted_record(self):
        conn = db.connect(self.db_path)
        with conn:
            task = db.insert_row(conn, "tasks", {"title": "GONE-TITLE " * 3, "category": "personal",
                                                 "notes": "GONE-NOTE " * 200}, NOW)
        with conn:
            db.delete_row(conn, "tasks", task["id"])
        conn.close()
        data = dataops.snapshot_bytes(self.db_path)
        self.assertNotIn(b"GONE-TITLE", data)
        self.assertNotIn(b"GONE-NOTE", data)

    def test_restore_works_when_the_temp_folder_has_a_hash_or_percent_in_its_path(self):
        backup = dataops.snapshot_bytes(self.db_path)
        for name in ("A#1", "50%41"):
            with self.subTest(name=name):
                folder = self.root / name
                folder.mkdir()
                with mock.patch.object(dataops.tempfile, "tempdir", str(folder)):
                    self.assertTrue(dataops.restore(self.db_path, self.backups, backup, NOW)["restored"])
                self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name.startswith(("A", "50"))),
                                 sorted(n for n in ("A#1", "50%41") if (self.root / n).is_dir()))   # no stray file

    def test_restore_replaces_data_and_keeps_a_safety_copy(self):
        backup = dataops.snapshot_bytes(self.db_path)
        conn = db.connect(self.db_path)
        with conn:
            db.insert_row(conn, "courses", {"code": "CS 202", "title": "More"}, NOW)
        conn.close()
        self.assertEqual(self.count(), 2)
        out = dataops.restore(self.db_path, self.backups, backup, NOW)
        self.assertTrue(out["restored"])
        self.assertEqual(self.count(), 1)
        safety = Path(out["safety_copy"])
        self.assertTrue(safety.is_file())
        self.assertEqual(self.count(safety), 2)           # the copy holds what was there before

    def test_restore_refuses_junk_and_changes_nothing(self):
        for name, content in (("text", b"hello"), ("empty", b""), ("truncated", b"SQLite format 3\x00" + b"\x00" * 50)):
            with self.subTest(name):
                with self.assertRaises(dataops.RestoreError) as ctx:
                    dataops.restore(self.db_path, self.backups, content, NOW)
                self.assertNotIn("SQLite database", str(ctx.exception))      # said in the user's words
        self.assertEqual(self.count(), 1)
        self.assertFalse(self.backups.exists() and list(self.backups.glob("compass-*.db")))

    def test_restore_over_a_data_file_too_damaged_to_copy_says_so(self):
        backup = dataops.snapshot_bytes(self.db_path)
        broken = b"not a database " * 100
        for suffix in ("-wal", "-shm"):
            Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
        self.db_path.write_bytes(broken)
        with self.assertRaises(dataops.RestoreError) as ctx:
            dataops.restore(self.db_path, self.backups, backup, NOW)
        self.assertIn("too damaged", str(ctx.exception))
        self.assertEqual(self.db_path.read_bytes(), broken)

    def test_restore_refuses_another_sqlite_database(self):
        other = self.root / "other.db"
        c = sqlite3.connect(str(other))
        c.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        c.commit()
        c.close()
        with self.assertRaises(dataops.RestoreError) as ctx:
            dataops.restore(self.db_path, self.backups, other.read_bytes(), NOW)
        self.assertIn("not a Compass database", str(ctx.exception))
        self.assertEqual(self.count(), 1)

    def test_restore_refuses_a_newer_schema(self):
        newer = self.root / "newer.db"
        newer.write_bytes(dataops.snapshot_bytes(self.db_path))
        c = sqlite3.connect(str(newer))
        c.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
        c.commit()
        c.close()
        with self.assertRaises(dataops.RestoreError) as ctx:
            dataops.restore(self.db_path, self.backups, newer.read_bytes(), NOW)
        self.assertIn("newer version", str(ctx.exception))

    def _hostile(self, sql):
        path = self.root / "hostile.db"
        path.write_bytes(dataops.snapshot_bytes(self.db_path))
        c = sqlite3.connect(str(path))
        c.executescript(sql)
        c.commit()
        c.close()
        return path.read_bytes()

    def test_restore_refuses_user_version_zero(self):
        content = self._hostile("PRAGMA user_version = 0;")
        with self.assertRaises(dataops.RestoreError):
            dataops.restore(self.db_path, self.backups, content, NOW)
        self.assertEqual(self.count(), 1)

    def test_restore_refuses_hostile_triggers_and_views(self):
        for name, sql in (("trigger", "CREATE TRIGGER evil AFTER INSERT ON courses BEGIN DELETE FROM courses; END;"),
                          ("view", "CREATE VIEW evil AS SELECT 1"),
                          ("table", "CREATE TABLE evil (x)")):
            with self.subTest(name):
                with self.assertRaises(dataops.RestoreError) as ctx:
                    dataops.restore(self.db_path, self.backups, self._hostile(sql), NOW)
                self.assertIn("never creates", str(ctx.exception))
                self.assertEqual(self.count(), 1)

    def refused(self, content):
        with self.assertRaises(dataops.RestoreError) as ctx:
            dataops.restore(self.db_path, self.backups, content, NOW)
        self.assertIn("refused", str(ctx.exception))
        self.assertEqual(self.count(), 1)
        conn = sqlite3.connect(str(self.db_path))
        try:
            self.assertEqual(conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'view')"
                                          " OR name LIKE '%evil%'").fetchall(), [])
        finally:
            conn.close()

    def _rewrite(self, table, old, new):
        """SQL that edits a table's stored definition in place, as a hand-made file can."""
        q = lambda text: text.replace("'", "''")
        return (f"PRAGMA writable_schema = ON; UPDATE sqlite_master SET sql = replace(sql, '{q(old)}', '{q(new)}')"
                f" WHERE name = '{table}'; PRAGMA writable_schema = RESET;")

    def test_restore_refuses_triggers_and_views_whatever_their_name(self):
        body = "AFTER INSERT ON courses BEGIN DELETE FROM courses; END"
        rename = ("PRAGMA writable_schema = ON; UPDATE sqlite_master SET name = '{0}', sql = replace(sql, 'evilxx',"
                  " '{0}') WHERE name = 'evilxx';")
        cases = {"looks internal to LIKE": f"CREATE TRIGGER sqliteXevil {body};",
                 "a view that looks internal": "CREATE VIEW sqliteXevil AS SELECT 1;"}
        for name in ("sqlite_evil", "sqlite_sequence", "sqlite_stat1", "sqlite_autoindex_courses_9"):
            cases[name] = f"CREATE TRIGGER evilxx {body};" + rename.format(name)
        for name, sql in cases.items():
            with self.subTest(name):
                self.refused(self._hostile(sql))

    def test_restore_refuses_a_trigger_before_migrating(self):
        old = self.root / "old.db"
        load(old, 12)
        conn = sqlite3.connect(str(old))
        conn.executescript(f"UPDATE tasks SET category = '{db.OLD_CLUB_NAME}';"
                           "CREATE TRIGGER evil AFTER UPDATE ON tasks BEGIN SELECT RAISE(ABORT, 'ran'); END;")
        conn.commit()
        conn.close()
        with self.assertRaises(dataops.RestoreError) as ctx:
            dataops.restore(self.db_path, self.backups, old.read_bytes(), NOW)
        self.assertIn("never creates", str(ctx.exception))

    def test_restore_refuses_tables_that_are_not_the_shape_compass_makes(self):
        portfolio = "portfolio TEXT NOT NULL DEFAULT ''"
        cases = {
            "other columns": "DROP TABLE flashcards; CREATE TABLE flashcards (x);",
            "a table is missing": "DROP TABLE assistant_log;",
            "an extra column": "ALTER TABLE courses ADD COLUMN extra TEXT;",
            "a column is missing": "ALTER TABLE courses DROP COLUMN crn;",
            "a renamed column": "ALTER TABLE courses RENAME COLUMN crn TO other;",
            "another type": self._rewrite("decisions", portfolio, "portfolio BLOB NOT NULL DEFAULT ''"),
            "nullable": self._rewrite("decisions", portfolio, "portfolio TEXT DEFAULT ''"),
            "a check": self._rewrite("decisions", portfolio, portfolio + " CHECK (0)"),
            "a conflict clause": self._rewrite("decisions", "portfolio TEXT NOT NULL",
                                               "portfolio TEXT NOT NULL ON CONFLICT REPLACE"),
            "a cascade": self._rewrite("decisions", portfolio, portfolio + " REFERENCES people(id) ON DELETE CASCADE"),
            "another index": "DROP INDEX idx_tasks_planned; CREATE UNIQUE INDEX idx_tasks_planned ON tasks(category);",
            "an index is missing": "DROP INDEX idx_assessments_uid;",
        }
        # A quote inside a comment or a quoted name must not hide the constraint that follows it.
        hidden = {"block comments": "/*'*/ CHECK (0) /*'*/", "line comments": "-- '\n CHECK (0) -- '\n"}
        for first, last in (('"', '"'), ("`", "`"), ("[", "]")):
            hidden[f"names in {first}{last}"] = (f"CONSTRAINT {first}a'{last} CHECK (0)"
                                                 f" CONSTRAINT {first}b'{last} NOT NULL")
        for name, text in hidden.items():
            cases[f"a check between {name}"] = self._rewrite("decisions", portfolio, f"{portfolio} {text}")
        for name, sql in cases.items():
            with self.subTest(name):
                self.refused(self._hostile(sql))

    def test_restore_accepts_what_upgrades_and_sqlite_leave_behind(self):
        cases = {
            "columns added later sit at the end": "ALTER TABLE courses DROP COLUMN term;"
                "ALTER TABLE courses ADD COLUMN term TEXT NOT NULL DEFAULT '';",
            "an older default": self._rewrite("decisions", "portfolio TEXT NOT NULL DEFAULT ''",
                                              "portfolio TEXT NOT NULL DEFAULT 'President'"),
            "planner statistics": "ANALYZE;",
        }
        for name, sql in cases.items():
            with self.subTest(name):
                self.assertTrue(dataops.restore(self.db_path, self.backups, self._hostile(sql), NOW)["restored"])

    def test_restore_of_an_old_file_with_a_bad_checklist_drops_it(self):
        old = self.root / "old.db"
        load(old, 12)
        conn = sqlite3.connect(str(old))
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('onboarding', '{\"items\": [1]}')")
        conn.commit()
        conn.close()
        dataops.restore(self.db_path, self.backups, old.read_bytes(), NOW)
        conn = db.connect(self.db_path)
        try:
            self.assertEqual(db.get_settings(conn)["onboarding"], db.SETTING_DEFAULTS["onboarding"])
        finally:
            conn.close()

    NETWORK = [r"\\host\share", "//host/share", r" \\host\share\notes", "/\\host\\share", r"\\?\UNC\host\share",
               r"\??\UNC\host\share"]
    LOCAL = [r"D:\Courses", "C:/Courses", "/home/x/courses", r"Z:\mapped"]

    def test_restore_clears_network_folders_but_keeps_local_ones(self):
        conn = db.connect(self.db_path)
        with conn:
            for n, path in enumerate(self.NETWORK + self.LOCAL):
                db.insert_row(conn, "courses", {"code": f"N {n}", "title": "t"}, NOW)
                conn.execute("UPDATE courses SET folder_path = ? WHERE code = ?", (path, f"N {n}"))
            db.insert_row(conn, "courses", {"code": "BLOB", "title": "t"}, NOW)
            conn.execute("UPDATE courses SET folder_path = ? WHERE code = 'BLOB'", (rb"\\host\share",))
            db.write_setting(conn, "allowed_roots", self.NETWORK + self.LOCAL)
        conn.close()
        out = dataops.restore(self.db_path, self.backups, dataops.snapshot_bytes(self.db_path), NOW)
        conn = db.connect(self.db_path)
        try:
            folders = {r["code"]: r["folder_path"] for r in conn.execute("SELECT code, folder_path FROM courses")}
            self.assertEqual([folders[f"N {n}"] for n in range(len(self.NETWORK) + len(self.LOCAL))],
                             [""] * len(self.NETWORK) + self.LOCAL)
            self.assertEqual(folders["BLOB"], "")
            self.assertEqual(db.get_settings(conn)["allowed_roots"], self.LOCAL)
        finally:
            conn.close()
        self.assertIn("network folder", out["message"])

    def test_network_folders_can_still_be_set_by_hand_and_a_plain_restore_says_nothing_about_them(self):
        conn = db.connect(self.db_path)
        with conn:
            self.assertEqual(db.set_settings(conn, {"allowed_roots": [r"\\nas\share"]})["allowed_roots"], [r"\\nas\share"])
            db.set_settings(conn, {"allowed_roots": []})
        conn.close()
        out = dataops.restore(self.db_path, self.backups, dataops.snapshot_bytes(self.db_path), NOW)
        self.assertNotIn("network", out["message"])

    def test_restore_revalidates_settings(self):
        content = self._hostile(
            "INSERT OR REPLACE INTO settings(key, value) VALUES ('wake_time', '\"nonsense\"'),"
            " ('moodle_url', '\"http://evil.example\"'), ('mystery', '1');")
        dataops.restore(self.db_path, self.backups, content, NOW)
        conn = db.connect(self.db_path)
        try:
            keys = {r[0] for r in conn.execute("SELECT key FROM settings")}
            self.assertNotIn("mystery", keys)
            self.assertNotIn("moodle_url", keys)
            self.assertEqual(db.get_settings(conn)["wake_time"], db.SETTING_DEFAULTS["wake_time"])
        finally:
            conn.close()

    def test_a_failed_restore_leaves_the_live_database_untouched(self):
        # an old-schema file that cannot be migrated: nothing may reach the live file
        content = self._hostile("PRAGMA user_version = 1; DROP TABLE assessments;")
        with self.assertRaises(dataops.RestoreError):
            dataops.restore(self.db_path, self.backups, content, NOW)
        self.assertEqual(self.count(), 1)
        conn = sqlite3.connect(str(self.db_path))
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
            conn.execute("SELECT count(*) FROM assessments")
        finally:
            conn.close()

    def test_adopt_existing_install(self):
        conn = db.connect(self.db_path)
        with conn:
            conn.execute("DELETE FROM settings WHERE key IN ('setup_done', 'modules')")
            self.assertTrue(dataops.adopt_existing(conn))
        s = db.get_settings(conn)
        self.assertIs(s["setup_done"], True)
        self.assertEqual([k for k, on in s["modules"].items() if not on], ["work"])   # Work hours came later: stays off
        with conn:
            self.assertFalse(dataops.adopt_existing(conn))      # once stored, never again
        conn.close()

    def test_adopt_does_nothing_for_an_empty_database(self):
        conn = memory_db()
        with conn:
            self.assertFalse(dataops.adopt_existing(conn))
        self.assertIs(db.get_settings(conn)["setup_done"], False)
        conn.close()


class BackupApiTests(ApiCase):
    def test_download_is_a_database_attachment(self):
        status, _, resp = self.get("/api/backup/download")
        self.assertEqual(status, 200)
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        self.assertEqual(resp.getheader("Content-Type"), "application/octet-stream")

    def test_download_then_restore_round_trip(self):
        conn = self.app.connect()
        before = conn.execute("SELECT count(*) FROM courses").fetchone()[0]
        conn.close()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/api/backup/download")
        data = c.getresponse().read()
        c.close()
        self.assertTrue(data.startswith(b"SQLite format 3"))
        self.ok(self.post("/api/courses", {"code": "NEW 1", "title": "Added later"}), 201)
        status, body, _ = self.request("POST", "/api/restore", raw=data,
                                       headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["restored"])
        conn = self.app.connect()
        after = conn.execute("SELECT count(*) FROM courses").fetchone()[0]
        conn.close()
        self.assertEqual(after, before)
        self.assertTrue(Path(body["safety_copy"]).is_file())

    def test_restore_rejects_a_bad_file_with_400(self):
        status, body, _ = self.request("POST", "/api/restore", raw=b"not a database",
                                       headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_restore_needs_the_compass_header(self):
        status, _, _ = self.request("POST", "/api/restore", raw=b"x", write_header=False)
        self.assertEqual(status, 403)

    def test_setting_the_moodle_address_configures_the_client(self):
        try:
            self.ok(self.patch("/api/settings", {"moodle_url": "https://lms.example.org"}))
            self.assertEqual(moodle.base_url_configured(), "https://lms.example.org")
            status, _, _ = self.patch("/api/settings", {"moodle_url": "http://lms.example.org"})
            self.assertEqual(status, 400)
        finally:
            self.ok(self.patch("/api/settings", {"moodle_url": TEST_BASE}))


class NoTermEndTests(unittest.TestCase):
    def test_export_works_without_a_term_end(self):
        conn = memory_db()
        with conn:
            db.insert_row(conn, "events", {"title": "Lecture", "start": "2026-10-19T10:00", "end": "2026-10-19T11:00",
                                           "recurrence": "weekly", "days_of_week": [1]}, NOW)
        text = icsio.export_ics(db.load_data(conn), NOW)
        self.assertGreater(text.count("BEGIN:VEVENT"), 10)
        conn.close()


if __name__ == "__main__":
    unittest.main()
