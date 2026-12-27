"""The calendar-link fallback of the daily check (D3): a fake HTTP response, no network, no key.

``moodle._urlopen`` is replaced, so the tests also prove what is asked for (HTTPS, Moodle's host, a timeout) and what
is refused (anything else, redirects, other hosts, big or odd answers).
"""

import contextlib
import json
import tempfile
import unittest
import urllib.error
from datetime import timedelta
from pathlib import Path

from app import actions, api, db, moodle, moodleics
from app import moodlesync as ms
from tests.moodle_support import FakeCredStore, FakeResponse, NoNetwork
from tests.moodle_sync_support import NOW, TERM_END, new_database
from tests import fixture_seed

SECRET = "calendar-secret-9f8e7d"
URL = f"https://moodle.example.edu/calendar/export_execute.php?userid=4242&authtoken={SECRET}"


def ics(*events):
    body = "".join(f"BEGIN:VEVENT\r\nUID:{uid}\r\nSUMMARY:{summary}\r\nCATEGORIES:{cat}\r\nDTSTART:{start}\r\nEND:VEVENT\r\n"
                   for uid, summary, cat, start in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Moodle Pty Ltd//Moodle//EN\r\n{body}END:VCALENDAR\r\n"


LAB7 = ("2001@moodle.example.edu", "Lab 7 is due", "SW 614 L - THERMAL SYSTEMS LAB", "20271024T203000Z")
QUIZ3 = ("2002@moodle.example.edu", "Quiz 3 closes", "SW 612 - HYDRAULIC SYSTEMS", "20271026T070000Z")
OLD = ("2003@moodle.example.edu", "Lab 5 is due", "SW 614 L - THERMAL SYSTEMS LAB", "20271009T200000Z")
TRIP = ("2004@moodle.example.edu", "Reading week trip", "", "20271104T100000Z")
OPENS = ("2005@moodle.example.edu", "Quiz 4 opens", "SW 612 - HYDRAULIC SYSTEMS", "20271031T060000Z")
FEED = ics(LAB7, QUIZ3, OLD, TRIP, OPENS)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)

    def run_import(self, text=FEED, now=NOW):
        out = moodleics.import_new(self.conn, now, text)
        self.conn.commit()
        return out

    def titles(self):
        return [(r["title"], r["due"], r["type"], r["uid"]) for r in self.conn.execute("SELECT * FROM assessments ORDER BY due")]

    def test_new_deadlines_for_known_courses_that_are_ahead_are_added(self):
        diff = self.run_import()
        self.assertEqual(self.titles(), [("SW 614 L Lab 7", "2027-10-24T23:30", "lab_report", LAB7[0]),
                                         ("SW 612 Quiz 3", "2027-10-26T10:00", "quiz", QUIZ3[0])])
        self.assertEqual([a["title"] for a in diff["auto"]["added"]], ["SW 614 L Lab 7", "SW 612 Quiz 3"])
        self.assertEqual(diff["auto"]["held"], {f"ics:{OLD[0]}:add": "past_due"})
        self.assertEqual((diff["source"], diff["unmatched"], diff["changed"]), ("ics", 1, 0))

    def test_it_is_one_log_row_with_an_undo_and_the_usual_notifications(self):
        diff = self.run_import()
        log = self.conn.execute("SELECT * FROM assistant_log WHERE id = ?", (diff["auto"]["log_id"],)).fetchone()
        self.assertEqual((log["kind"], log["engine"], log["status"]), ("moodle", "moodle-auto", "applied"))
        kinds = [r["kind"] for r in self.conn.execute("SELECT kind FROM notifications ORDER BY id")]
        self.assertEqual(kinds, ["moodle_added", "exam_added"])
        res = actions.undo_log(self.conn, NOW, log["id"])
        self.assertEqual((len(res["undone"]), res["kept"]), (2, []))
        self.assertEqual(self.titles(), [])

    def test_tomorrow_the_same_calendar_adds_nothing_again(self):
        self.run_import()
        diff = self.run_import(now=NOW + timedelta(days=1))
        self.assertIsNone(diff["auto"])
        self.assertEqual(len(self.titles()), 2)

    def test_a_changed_date_is_counted_and_not_applied(self):
        self.run_import()
        moved = ics((LAB7[0], LAB7[1], LAB7[2], "20271027T203000Z"), QUIZ3)
        diff = self.run_import(moved, now=NOW + timedelta(days=1))
        self.assertEqual(diff["changed"], 1)
        self.assertEqual(self.titles()[0][1], "2027-10-24T23:30")
        again = self.run_import(moved, now=NOW + timedelta(days=2))
        self.assertEqual(again["changed"], 1)                      # still findable: not remembered as dealt with

    def test_an_undone_item_is_not_added_again(self):
        diff = self.run_import()
        actions.undo_log(self.conn, NOW, diff["auto"]["log_id"])
        self.conn.commit()
        again = self.run_import(now=NOW + timedelta(days=1))
        self.assertIsNone(again["auto"])
        self.assertEqual(self.titles(), [])

    def test_something_you_entered_yourself_is_not_duplicated(self):
        cid = self.conn.execute("SELECT id FROM courses WHERE code = 'SW 614 L'").fetchone()[0]
        db.insert_row(self.conn, "assessments", {"course_id": cid, "type": "lab_report", "title": "My lab",
                                                 "due": "2027-10-24T20:00"}, NOW)
        self.conn.commit()
        diff = self.run_import()
        self.assertEqual([a["title"] for a in diff["auto"]["added"]], ["SW 612 Quiz 3"])
        self.assertEqual(diff["auto"]["held"][f"ics:{LAB7[0]}:add"], "unchecked")

    def test_a_weekly_series_brings_its_deadlines_and_no_timetable(self):
        head = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
        quiz = ("BEGIN:VEVENT\r\nUID:w@x\r\nSUMMARY:SW 612 Quiz\r\nDTSTART:20271019T070000Z\r\n"
                "RRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\n")                    # no end: the term's end stops it
        lecture = ("BEGIN:VEVENT\r\nUID:l@x\r\nSUMMARY:SW 612 Tutorial\r\nDTSTART:20271019T070000Z\r\n"
                   "DTEND:20271019T080000Z\r\nRRULE:FREQ=WEEKLY;COUNT=2\r\nEND:VEVENT\r\n")
        before_events = self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        self.run_import(head + quiz + lecture + "END:VCALENDAR\r\n")
        found = [(t[1], t[3]) for t in self.titles()]
        self.assertEqual((len(found), found[:2], found[-1][0]),
                         (9, [("2027-10-19T10:00", "w@x"), ("2027-10-26T10:00", "w@x#20271026")], "2027-12-14T10:00"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], before_events)

    def test_an_empty_calendar_changes_nothing(self):
        diff = self.run_import(ics())
        self.assertIsNone(diff["auto"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0], 0)


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.answer = FakeResponse(FEED.encode("utf-8"))

        def fake(request, timeout):
            self.asked.append((request.full_url, request.get_method(), timeout, dict(request.header_items())))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        self.store = FakeCredStore()
        net = NoNetwork(store=self.store, urlopen=fake)
        net.__enter__()
        self.addCleanup(net.__exit__, None, None, None)
        self.store.items["Compass/MoodleCalendar"] = URL

    def test_it_fetches_the_stored_link_over_https_with_a_timeout(self):
        text = moodle.fetch_calendar()
        self.assertIn("BEGIN:VCALENDAR", text)
        url, method, timeout, headers = self.asked[0]
        self.assertEqual((url, method, timeout), (URL, "GET", moodle.TIMEOUT))
        self.assertTrue(url.startswith("https://moodle.example.edu/"))
        self.assertNotIn("Authorization", headers)

    def test_only_moodles_own_https_link_is_accepted(self):
        for bad in ("http://moodle.example.edu/calendar/export_execute.php?authtoken=x",
                    "https://evil.example/calendar/export_execute.php?authtoken=x",
                    "https://moodle.example.edu/other.php?authtoken=x",
                    "https://moodle.example.edu/calendar/export_execute.php?userid=1", ""):
            with self.assertRaises(moodle.LinkError):
                moodle.fetch_calendar(bad)
        self.assertEqual(self.asked, [])

    def test_no_stored_link_is_a_calm_error(self):
        self.store.items.clear()
        with self.assertRaises(moodle.LinkError):
            moodle.fetch_calendar()
        self.assertEqual(self.asked, [])

    def test_errors_are_safe_and_never_carry_the_link(self):
        cases = [(urllib.error.HTTPError(URL, 403, "Forbidden", {}, None), "invalidtoken"),
                 (urllib.error.HTTPError(URL, 302, "Found", {}, None), "invalidtoken"),
                 (urllib.error.HTTPError(URL, 503, "Down", {}, None), "http"),
                 (urllib.error.URLError("no route"), "unreachable"),
                 (TimeoutError(), "unreachable"),
                 (FakeResponse(b"<html>please log in</html>"), "invalidtoken"),
                 (FakeResponse(b"x" * (moodle.MAX_CALENDAR_BYTES + 5)), "toolarge")]
        for answer, code in cases:
            self.answer = answer
            with self.assertRaises(moodle.MoodleError) as ctx:
                moodle.fetch_calendar()
            self.assertEqual(ctx.exception.code, code)
            self.assertNotIn(SECRET, ctx.exception.message)


class DailyRunTests(unittest.TestCase):
    """The whole path: no key, a stored link, the daily check fetches and imports."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = api.App(Path(self.tmp.name) / "compass.db", clock=lambda: NOW, backups_dir=Path(self.tmp.name) / "b")
        fixture_seed.startup(self.app, make_backup=False)
        with contextlib.closing(self.app.connect()) as conn, conn:
            db.write_setting(conn, "term_end", TERM_END)
        self.asked = []
        self.feed = FEED

        def fake(request, timeout):
            self.asked.append(request.full_url)
            return FakeResponse(self.feed.encode("utf-8"))
        self.store = FakeCredStore()
        net = NoNetwork(store=self.store, urlopen=fake)
        net.__enter__()
        self.addCleanup(net.__exit__, None, None, None)
        self.store.items["Compass/MoodleCalendar"] = URL
        self.conn = self.app.connect()
        self.addCleanup(self.conn.close)

    def test_the_daily_check_uses_the_link_when_there_is_no_key(self):
        from app import moodledaily
        out = moodledaily.tick(self.app, NOW)
        self.assertEqual((out["ran"], out["via"]), (True, "ics"))
        self.assertEqual(self.asked, [URL])
        run = ms.get_run(self.conn, NOW, out["run_id"])
        self.assertEqual((run["status"], run["auto"]["count"]), ("ok", 2))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 2)
        self.assertEqual(moodledaily.tick(self.app, NOW)["why"], "fresh")
        self.assertEqual(len(self.asked), 1)

    def test_a_key_wins_over_the_link(self):
        from app import moodledaily
        self.store.items["Compass/Moodle"] = "0123456789abcdef0123456789abcdef"
        self.store.items["Compass/MoodleHost"] = "https://moodle.example.edu"
        self.assertEqual(moodledaily.connection(), "key")

    def test_a_dead_link_is_a_recorded_calm_failure(self):
        from app import moodledaily

        def gone(request, timeout):
            raise urllib.error.HTTPError(URL, 403, "Forbidden", {}, None)
        moodle._urlopen = gone          # NoNetwork restores the real one on exit
        out = moodledaily.tick(self.app, NOW)
        self.assertTrue(out["ran"])
        run = ms.get_run(self.conn, NOW, out["run_id"])
        self.assertEqual(run["status"], "error")
        self.assertEqual(run["errors"][0]["code"], "invalidtoken")
        self.assertNotIn(SECRET, json.dumps(run))


if __name__ == "__main__":
    unittest.main()
