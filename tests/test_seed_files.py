import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from app import db, engine, files, seed
from tests import fixture_seed
from app import recurrence as rc

NOW = datetime(2026, 10, 18, 9, 0)      # Sunday


def seeded(now=NOW):
    conn = db.connect(":memory:")
    db.migrate(conn)
    fixture_seed.seed(conn, now)
    conn.commit()
    return conn


class PrefixDict:
    """Look tasks up by the start of their title."""

    def __init__(self, rows):
        self.rows = rows

    def __getitem__(self, prefix):
        matches = [r for r in self.rows if r["title"].startswith(prefix)]
        assert len(matches) == 1, (prefix, len(matches))
        return matches[0]


class EmptyStartTests(unittest.TestCase):
    """A new database holds no personal data: only default settings."""

    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)

    def test_nothing_is_inserted(self):
        self.assertTrue(seed.seed(self.conn, NOW))
        tables = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertLessEqual({"courses", "people", "tasks", "decisions", "events"}, tables)
        for table in tables - {"settings", "meta"}:                 # no migration may insert anyone's own rows
            self.assertEqual(self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
        career = db.get_settings(self.conn)["career"]
        self.assertEqual((career["goals"], career["habit"]["name"]), ([], ""))

    def test_defaults_are_neutral(self):
        seed.seed(self.conn, NOW)
        s = db.get_settings(self.conn)
        self.assertEqual((s["profile_name"], s["university"], s["moodle_url"], s["setup_done"]), ("", "", "", False))
        self.assertEqual(s["allowed_roots"], [])
        self.assertEqual(s["term_end"], "")
        self.assertEqual(s["modules"], {"club": False, "career": False, "research": False, "prayer": False, "work": False})
        self.assertEqual(s["class_days"], [1, 2, 3, 4, 5])          # Monday to Friday (0 = Sunday)
        self.assertEqual(s["review_day"], 0)
        self.assertEqual((s["wake_time"], s["sleep_time"]), ("07:30", "23:30"))

    def test_runs_once(self):
        self.assertTrue(seed.seed(self.conn, NOW))
        self.assertFalse(seed.seed(self.conn, NOW))

    def test_the_engine_copes_with_an_empty_database(self):
        seed.seed(self.conn, NOW)
        data = db.load_data(self.conn)
        out = engine.today_payload(NOW.date(), NOW, data)
        self.assertEqual(out["risk"], [])
        self.assertTrue(all(out["suggestions"][lane] == [] for lane in ("academic", "commitment", "optional")))
        onboarding = engine.onboarding_status(data["settings"]["onboarding"], data)
        self.assertEqual((onboarding["done_count"], onboarding["complete"]), (0, False))
        self.assertEqual([i["key"] for i in onboarding["items"]],
                         ["lecture_times", "deadlines", "dn_absences", "grades", "sleep_focus", "club_people"])


class SeedTests(unittest.TestCase):
    """The fixture database the older tests build on (tests/fixture_seed.py), not the app's first run."""

    def setUp(self):
        self.conn = seeded()
        self.addCleanup(self.conn.close)
        self.tasks = PrefixDict(db.select_rows(self.conn, "tasks"))

    def test_counts(self):
        for table, count in (("courses", 9), ("people", 1), ("tasks", 10), ("decisions", 2), ("events", 1)):
            self.assertEqual(self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], count, table)

    def test_courses(self):
        courses = db.select_rows(self.conn, "courses")
        by_code = {c["code"]: c for c in courses}
        self.assertEqual(set(by_code), {"ENG 602", "EC 605", "EC 605 L", "SW 610", "SW 612", "SW 612 L",
                                        "SW 614", "SW 614 L", "BHV 650"})
        self.assertEqual(by_code["SW 614"]["crn"], "8107")
        self.assertEqual(by_code["SW 614"]["instructor"], "Dr Example Four")
        self.assertEqual(by_code["SW 612 L"]["folder_path"], "D:\\Courses\\SW 612\\SW 612 Labs")
        self.assertEqual(by_code["SW 614 L"]["folder_path"], "D:\\Courses\\SW 614\\Labs")
        self.assertEqual(by_code["EC 605 L"]["kind"], "lab")
        self.assertEqual(by_code["EC 605 L"]["credits"], 1)
        self.assertTrue(all(c["standing"] == "unknown" for c in courses))
        self.assertIsNone(by_code["SW 614"]["absences_baseline"])
        self.assertEqual(len({c["color"] for c in courses}), 9)

    def test_relative_dates_come_from_the_given_day(self):
        triage = self.tasks["Academic triage"]
        self.assertEqual((triage["due"], triage["planned_date"], triage["consequence"], triage["kind"]),
                         ("2026-10-19T23:59", "2026-10-18", 5, "recovery"))
        self.assertEqual(self.tasks["List every a"]["due"], "2026-10-19T23:59")
        report = self.tasks["Weekly progress report"]
        self.assertEqual((report["recur"], report["recur_dow"], report["planned_date"], report["category"]),
                         ("weekly", 4, "2026-10-22", "research"))
        self.assertEqual(rc.dow(rc.parse_date(report["planned_date"])), 4)
        spanish = self.tasks["Spanish practice"]
        self.assertEqual((spanish["optional"], spanish["recur_dow"], spanish["planned_date"], spanish["estimate_min"]),
                         (1, 5, "2026-10-23", 25))
        review = self.tasks["Weekly review"]
        self.assertEqual((review["recur_dow"], review["planned_date"], review["estimate_min"]),
                         (6, "2026-10-24", 15))

    def test_dates_move_with_the_calendar(self):
        later = seeded(datetime(2026, 11, 3, 8, 0))             # a Tuesday
        tasks = PrefixDict(db.select_rows(later, "tasks"))
        self.assertEqual(tasks["Academic triage"]["due"], "2026-11-04T23:59")
        self.assertEqual(tasks["Weekly progress report"]["planned_date"], "2026-11-05")
        later.close()

    def test_on_a_matching_weekday_the_recurring_task_is_today(self):
        friday = seeded(datetime(2026, 10, 16, 8, 0))
        spanish = [t for t in db.select_rows(friday, "tasks") if t["title"].startswith("Spanish")][0]
        self.assertEqual(spanish["planned_date"], "2026-10-16")
        friday.close()

    def test_fixed_dates_stay_fixed(self):
        self.assertEqual(self.tasks["Confirm Boar"]["due"], "2026-10-19T23:59")
        self.assertEqual(self.tasks["Decide on the first aid course"]["due"], "2026-11-08T23:59")
        event = db.select_rows(self.conn, "events")[0]
        self.assertEqual((event["start"][:10], event["all_day"], event["confirmed"]), ("2026-10-22", 1, 0))

    def test_decisions_and_people(self):
        decisions = {d["title"][:12]: d for d in db.select_rows(self.conn, "decisions")}
        workshop = decisions["Games evenin"]
        self.assertEqual((workshop["needs_president"], workshop["status"], workshop["portfolio"]),
                         (1, "open", "Partnerships"))
        competition = decisions["November bak"]
        person = db.select_rows(self.conn, "people")[0]
        self.assertEqual((person["name"], competition["owner_id"], competition["status"]),
                         ("Example Person", person["id"], "delegated"))

    def test_settings_and_onboarding(self):
        s = db.get_settings(self.conn)
        self.assertEqual(s["allowed_roots"], ["D:\\Courses"])
        keys = [i["key"] for i in s["onboarding"]["items"]]
        self.assertEqual(keys, ["lecture_times", "deadlines", "dn_absences", "grades", "sleep_focus",
                                "club_people"])
        self.assertEqual(s["career"]["goals"], [])

    def test_seeding_runs_once(self):
        self.assertFalse(fixture_seed.seed(self.conn, NOW))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM courses").fetchone()[0], 9)
        self.conn.execute("DELETE FROM courses")
        self.assertFalse(fixture_seed.seed(self.conn, NOW))      # deleting everything does not re-seed
        self.assertEqual(self.conn.execute("SELECT count(*) FROM courses").fetchone()[0], 0)

    def test_engine_runs_on_the_seeded_database(self):
        data = db.load_data(self.conn)
        out = engine.today_payload(NOW.date(), NOW, data)
        self.assertEqual(len(out["suggestions"]["academic"]), 3)
        self.assertEqual(len(out["risk"]), 9)
        self.assertTrue(all(r["level"] == "unknown" for r in out["risk"]))
        top = out["suggestions"]["academic"][0]["task"]
        self.assertEqual(top["consequence"], 5)
        self.assertEqual(out["suggestions"]["commitment"][0]["task"]["category"], "club")
        self.assertEqual(out["load"]["level"], "light")
        onboarding = engine.onboarding_status(data["settings"]["onboarding"], data)
        self.assertEqual((onboarding["done_count"], onboarding["complete"]), (0, False))   # one person is not enough for "club_people"


class FilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "course"
        (self.root / "a" / "b" / "c" / "d").mkdir(parents=True)

    def touch(self, rel, age=0):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def test_scan_extensions_depth_and_order(self):
        self.touch("guide.html", age=300)
        self.touch("notes.pdf", age=100)
        self.touch("a/slides.pptx", age=200)
        self.touch("a/b/old.ppt", age=900)
        self.touch("a/b/c/deep.docx", age=50)          # depth 4: too deep
        self.touch("a/b/readme.md", age=10)
        self.touch("ignore.txt")
        self.touch("script.py")
        self.touch(".hidden/secret.pdf")
        self.touch("~$temp.docx")
        found = files.scan_folder(self.root)
        self.assertEqual([f["rel"] for f in found],
                         ["a/b/readme.md", "notes.pdf", "a/slides.pptx", "guide.html", "a/b/old.ppt"])
        self.assertEqual(found[3]["is_guide"], True)
        self.assertEqual(found[0]["ext"], "md")
        self.assertTrue(found[0]["path"].endswith("readme.md"))

    def test_scan_limit_and_missing_folder(self):
        for i in range(5):
            self.touch(f"f{i}.pdf", age=i)
        self.assertEqual(len(files.scan_folder(self.root, limit=3)), 3)
        self.assertEqual(files.scan_folder(self.root / "nope"), [])
        self.assertEqual(files.scan_folder(""), [])

    def test_is_within(self):
        outside = Path(self.tmp.name) / "other"
        outside.mkdir()
        self.assertTrue(files.is_within(self.root / "a", self.root))
        self.assertTrue(files.is_within(self.root, self.root))
        self.assertFalse(files.is_within(outside, self.root))
        self.assertFalse(files.is_within(self.root / ".." / "other", self.root))
        self.assertFalse(files.is_within(str(self.root) + "-sibling", self.root))   # prefix is not containment
        self.assertTrue(files.is_within(str(self.root).upper(), str(self.root).lower()) or os.name != "nt")

    def test_open_path_rules(self):
        target = self.touch("a/slides.pptx")
        exe = self.touch("a/run.exe")
        roots = [str(self.root)]
        with mock.patch("os.startfile", create=True) as startfile:
            self.assertEqual(files.open_path(str(target), roots), os.path.realpath(target))
            startfile.assert_called_once()
            startfile.reset_mock()
            files.open_path(str(self.root / "a"), roots)                      # folders may be opened
            self.assertEqual(startfile.call_count, 1)
            startfile.reset_mock()
            for path, status in ((str(Path(self.tmp.name)), 403), (str(self.root / ".." / "x.pdf"), 403),
                                 (str(exe), 403), (str(self.root / "missing.pdf"), 404),
                                 ("", 400), ("https://example.com", 400)):
                with self.assertRaises(files.OpenError, msg=path) as ctx:
                    files.open_path(path, roots)
                self.assertEqual(ctx.exception.status, status, path)
            with self.assertRaises(files.OpenError):
                files.open_path(str(target), [])
            startfile.assert_not_called()


if __name__ == "__main__":
    unittest.main()
