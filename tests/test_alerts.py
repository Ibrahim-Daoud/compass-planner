"""The notification loop: which alerts are due, once each, never in the sleep window, never for finished work."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from tests.support import use_legacy_settings
from app import alerts, api, db, notify
from app.recurrence import fmt_dt
from tests import fixture_seed

LONG_AGO = datetime(2026, 10, 1, 9, 0)           # when the assessments were added: before every lead below


class FakeDisplay:
    def __init__(self, ok=True, why=""):
        self.calls, self.ok, self.why = [], ok, why

    def __call__(self, title, body, url):
        self.calls.append((title, body, url))
        return self.ok, self.why

    @property
    def titles(self):
        return [c[0] for c in self.calls]


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        use_legacy_settings(self.conn)
        self.addCleanup(self.conn.close)
        self.course = db.insert_row(self.conn, "courses", {"code": "SW 612", "title": "Hydraulics"}, LONG_AGO)
        db.set_settings(self.conn, {"windows_notifications": True})
        self.show = FakeDisplay()

    def add(self, kind, due, title=None, status="upcoming", created=LONG_AGO):
        return db.insert_row(self.conn, "assessments", {
            "course_id": self.course["id"], "type": kind, "title": title or f"SW 612 {kind.title()}",
            "due": due, "status": status}, created)

    def tick(self, now, display=None):
        return alerts.tick(self.conn, now, display or self.show, port=8765)

    def rows(self, kind="exam_alert"):
        return [dict(r) for r in self.conn.execute("SELECT * FROM notifications WHERE kind = ? ORDER BY id", (kind,))]

    def shown(self):
        return [r for r in self.rows() if r["result"] == "shown"]


class LeadsTests(Case):
    def test_an_exam_alerts_three_days_one_day_and_two_hours_before(self):
        self.add("midterm", "2026-10-21T10:00", "SW 612 Midterm 1")
        self.tick(datetime(2026, 10, 18, 9, 59))
        self.assertEqual(self.show.calls, [])
        self.tick(datetime(2026, 10, 18, 10, 0))
        self.tick(datetime(2026, 10, 19, 9, 0))
        self.tick(datetime(2026, 10, 20, 9, 59))
        self.tick(datetime(2026, 10, 20, 10, 0))
        self.tick(datetime(2026, 10, 21, 8, 0))
        self.assertEqual(self.show.titles, ["SW 612 Midterm 1 is on Wed 21 Oct at 10:00",
                                            "SW 612 Midterm 1 is tomorrow at 10:00",
                                            "SW 612 Midterm 1 is in 2 hours, at 10:00"])
        self.assertTrue(all(c[2] == "http://127.0.0.1:8765/#/today" for c in self.show.calls))

    def test_a_quiz_alerts_one_day_and_two_hours_before_but_not_three_days(self):
        self.add("quiz", "2026-10-21T13:00", "SW 612 Quiz 3")
        self.tick(datetime(2026, 10, 18, 13, 0))
        self.assertEqual(self.show.calls, [])
        self.tick(datetime(2026, 10, 20, 13, 0))
        self.tick(datetime(2026, 10, 21, 11, 0))
        self.assertEqual(self.show.titles, ["SW 612 Quiz 3 is tomorrow at 13:00", "SW 612 Quiz 3 is in 2 hours, at 13:00"])

    def test_an_assignment_alerts_two_days_twelve_hours_and_two_hours_before(self):
        self.add("assignment", "2026-10-22T23:59", "SW 612 Assignment 2")
        for now in (datetime(2026, 10, 20, 23, 59), datetime(2026, 10, 22, 11, 59), datetime(2026, 10, 22, 21, 59)):
            self.tick(now)
        self.assertEqual(self.show.titles, ["SW 612 Assignment 2 is due on Thu 22 Oct at 23:59",
                                            "SW 612 Assignment 2 is due today at 23:59",
                                            "SW 612 Assignment 2 is due in 2 hours, at 23:59"])

    def test_the_course_code_is_added_when_the_title_lacks_it(self):
        self.add("quiz", "2026-10-21T13:00", "Quiz 3")
        self.tick(datetime(2026, 10, 20, 13, 0))
        self.assertEqual(self.show.titles, ["SW 612 Quiz 3 is tomorrow at 13:00"])

    def test_other_kinds_and_lecture_leads_make_no_exam_alert(self):
        self.add("other", "2026-10-19T10:00", "SW 612 Something")
        self.tick(datetime(2026, 10, 19, 9, 0))
        self.assertEqual(self.show.calls, [])

    def test_the_leads_are_the_users_settings(self):
        db.set_settings(self.conn, {"reminder_leads": {"exam": [60], "quiz": [1440, 120], "assignment": [120],
                                                       "lecture": [15], "default": [60]}})
        self.add("midterm", "2026-10-21T10:00")
        self.tick(datetime(2026, 10, 20, 10, 0))
        self.assertEqual(self.show.calls, [])
        self.tick(datetime(2026, 10, 21, 9, 0))
        self.assertEqual(self.show.titles, ["SW 612 Midterm is in 1 hour, at 10:00"])

    def test_the_next_study_session_is_in_the_body(self):
        self.add("midterm", "2026-10-30T10:00", created=datetime(2026, 10, 18, 8, 0))
        self.tick(datetime(2026, 10, 27, 10, 0))
        self.assertRegex(self.show.calls[0][1], r"^Next study session: \w{3} \d+ Oct\.$")


class OnceTests(Case):
    def test_each_alert_is_shown_once(self):
        self.add("quiz", "2026-10-21T13:00")
        for minute in range(5):
            self.tick(datetime(2026, 10, 20, 13, minute))
        self.assertEqual(len(self.show.calls), 1)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ref"], "assessment:1:1440@2026-10-21T13:00")
        self.assertEqual(rows[0]["result"], "shown")
        self.assertIsNotNone(rows[0]["shown_at"])

    def test_a_moved_exam_alerts_again_for_its_new_date(self):
        a = self.add("quiz", "2026-10-21T13:00")
        self.tick(datetime(2026, 10, 20, 13, 0))
        db.update_row(self.conn, "assessments", a["id"], {"due": "2026-10-26T13:00"}, datetime(2026, 10, 20, 14, 0))
        self.tick(datetime(2026, 10, 25, 13, 0))
        self.assertEqual(self.show.titles, ["SW 612 Quiz is tomorrow at 13:00", "SW 612 Quiz is tomorrow at 13:00"])

    def test_only_the_newest_lead_is_shown_when_compass_was_not_running(self):
        self.add("midterm", "2026-10-21T10:00")
        self.tick(datetime(2026, 10, 21, 8, 30))                          # all three leads have come
        self.assertEqual(self.show.titles, ["SW 612 Midterm is in 90 minutes, at 10:00"])
        results = sorted(r["result"] for r in self.rows())
        self.assertEqual(results, ["shown", "skipped", "skipped"])
        self.tick(datetime(2026, 10, 21, 8, 31))
        self.assertEqual(len(self.show.calls), 1)

    def test_an_exam_catches_up_at_any_age_but_an_assignment_only_within_twelve_hours(self):
        self.add("midterm", "2026-10-23T10:00", "SW 612 Midterm")                 # 3d lead came 2026-10-20 10:00
        self.add("assignment", "2026-10-23T10:00", "SW 612 Assignment")           # 2d lead came 2026-10-21 10:00
        self.tick(datetime(2026, 10, 21, 22, 30))                                # 12.5 h later
        self.assertEqual(len(self.show.calls), 1)
        self.assertTrue(self.show.titles[0].startswith("SW 612 Midterm"))
        skipped = [r for r in self.rows() if r["result"] == "skipped"]
        self.assertEqual([r["title"] for r in skipped], ["SW 612 Assignment"])

    def test_a_lead_that_had_passed_when_the_exam_was_added_is_skipped(self):
        created = datetime(2026, 10, 19, 12, 0)
        self.add("midterm", "2026-10-21T10:00", created=created)             # added 46 hours before: 3d lead already gone
        self.tick(datetime(2026, 10, 19, 12, 1))
        self.assertEqual(self.show.calls, [])
        self.assertEqual([r["result"] for r in self.rows()], ["skipped"])
        self.tick(datetime(2026, 10, 20, 10, 0))                              # the 1-day lead still comes
        self.assertEqual(self.show.titles, ["SW 612 Midterm is tomorrow at 10:00"])


class FinishedWorkTests(Case):
    def test_nothing_for_work_that_is_done_or_past(self):
        for status in ("submitted", "graded", "missed", "excused"):
            self.add("quiz", "2026-10-21T13:00", f"SW 612 {status}", status=status)
        self.add("quiz", "2026-10-19T08:00", "SW 612 Past")
        self.tick(datetime(2026, 10, 20, 13, 0))
        self.tick(datetime(2026, 10, 21, 11, 30))
        self.assertEqual(self.show.calls, [])
        self.assertEqual(self.rows(), [])

    def test_submitting_stops_the_later_alerts(self):
        a = self.add("quiz", "2026-10-21T13:00")
        self.tick(datetime(2026, 10, 20, 13, 0))
        db.update_row(self.conn, "assessments", a["id"], {"status": "submitted"}, datetime(2026, 10, 20, 14, 0))
        self.tick(datetime(2026, 10, 21, 11, 0))
        self.assertEqual(len(self.show.calls), 1)


class SleepTests(Case):
    def test_asleep(self):
        settings = {"wake_time": "08:00", "sleep_time": "00:30"}
        self.assertTrue(alerts.asleep(datetime(2026, 10, 18, 0, 30), settings))
        self.assertTrue(alerts.asleep(datetime(2026, 10, 18, 3, 0), settings))
        self.assertFalse(alerts.asleep(datetime(2026, 10, 18, 8, 0), settings))
        self.assertFalse(alerts.asleep(datetime(2026, 10, 18, 0, 29), settings))
        self.assertFalse(alerts.asleep(datetime(2026, 10, 18, 23, 59), settings))
        evening = {"wake_time": "06:00", "sleep_time": "22:30"}
        self.assertTrue(alerts.asleep(datetime(2026, 10, 18, 23, 0), evening))
        self.assertTrue(alerts.asleep(datetime(2026, 10, 18, 5, 59), evening))
        self.assertFalse(alerts.asleep(datetime(2026, 10, 18, 12, 0), evening))

    def test_nothing_is_shown_while_asleep_it_is_shown_at_wake_time(self):
        self.add("midterm", "2026-10-21T09:00")            # the 2-hour lead comes at 07:00
        self.tick(datetime(2026, 10, 20, 9, 0))              # the 1-day lead
        self.show.calls.clear()
        self.conn.execute("DELETE FROM notifications")
        self.conn.commit()
        self.assertEqual(self.tick(datetime(2026, 10, 21, 7, 0))["state"], "asleep")
        self.assertEqual(self.show.calls, [])
        self.assertEqual(self.rows(), [])                    # not even written: the words are made when they are shown
        out = self.tick(datetime(2026, 10, 21, 8, 0))
        self.assertEqual(out["state"], "ok")
        self.assertEqual(self.show.titles, ["SW 612 Midterm is in 1 hour, at 09:00"])

    def test_other_notifications_wait_for_wake_time_too(self):
        notify.notify("New midterm: SW 612 Midterm 2", "Thu 29 Oct 10:00. Added from Moodle.", "exam_added", "assessment:9",
                      conn=self.conn, now=datetime(2026, 10, 18, 2, 0))
        self.conn.commit()
        self.assertEqual(self.tick(datetime(2026, 10, 18, 2, 5))["state"], "asleep")
        self.assertEqual(self.show.calls, [])
        self.tick(datetime(2026, 10, 18, 8, 0))
        self.assertEqual(self.show.titles, ["New midterm: SW 612 Midterm 2"])


class RowsTests(Case):
    def test_rows_from_other_code_are_shown_once_and_stamped(self):
        now = datetime(2026, 10, 18, 9, 0)
        notify.notify("Added 2 deadlines from Moodle", "EC 605 L Lab 7", "moodle_added", "log:4", conn=self.conn, now=now)
        self.conn.commit()
        self.tick(now)
        self.tick(now + timedelta(minutes=1))
        self.assertEqual(self.show.titles, ["Added 2 deadlines from Moodle"])
        row = self.rows("moodle_added")[0]
        self.assertEqual((row["result"], row["shown_at"]), ("shown", "2026-10-18T09:00"))

    def test_old_rows_are_dropped_not_shown(self):
        notify.notify("Old news", "", "moodle_added", "log:1", conn=self.conn, now=datetime(2026, 10, 16, 9, 0))
        self.conn.commit()
        out = self.tick(datetime(2026, 10, 18, 9, 0))
        self.assertEqual(self.show.calls, [])
        self.assertEqual(out["skipped"], 1)
        self.assertEqual(self.rows("moodle_added")[0]["result"], "skipped")

    def test_a_failure_is_recorded_once_and_not_retried(self):
        self.add("quiz", "2026-10-21T13:00")
        bad = FakeDisplay(ok=False, why="The Compass Start Menu shortcut is missing")
        out = self.tick(datetime(2026, 10, 20, 13, 0), bad)
        self.assertEqual((out["shown"], out["failed"]), (0, 1))
        self.tick(datetime(2026, 10, 20, 13, 1), bad)
        self.assertEqual(len(bad.calls), 1)
        self.assertEqual(self.rows()[0]["result"], "failed: The Compass Start Menu shortcut is missing")
        last = alerts.last_result(self.conn)
        self.assertEqual((last["ok"], last["why"]), (False, "The Compass Start Menu shortcut is missing"))
        self.tick(datetime(2026, 10, 21, 11, 0))                             # the next alert works again
        self.assertTrue(alerts.last_result(self.conn)["ok"])

    def test_at_most_four_a_tick_the_rest_follow(self):
        now = datetime(2026, 10, 18, 9, 0)
        for n in range(6):
            notify.notify(f"New quiz {n}", "", "exam_added", f"assessment:{n}", conn=self.conn, now=now)
        self.conn.commit()
        self.tick(now)
        self.assertEqual(len(self.show.calls), 4)
        self.tick(now + timedelta(minutes=1))
        self.assertEqual(len(self.show.calls), 6)

    def test_nothing_happens_while_the_setting_is_off(self):
        db.set_settings(self.conn, {"windows_notifications": False})
        self.add("quiz", "2026-10-21T13:00")
        notify.notify("New quiz", "", "exam_added", "assessment:1", conn=self.conn, now=datetime(2026, 10, 20, 13, 0))
        self.conn.commit()
        out = self.tick(datetime(2026, 10, 20, 13, 0))
        self.assertEqual(out["state"], "off")
        self.assertEqual(self.show.calls, [])
        self.assertEqual(self.rows(), [])
        self.assertIsNone(alerts.last_result(self.conn))

    def test_the_test_button_shows_at_once_even_while_asleep(self):
        result = alerts.send_test(self.conn, datetime(2026, 10, 18, 3, 0), self.show, 8765)
        self.assertTrue(result["ok"])
        self.assertEqual(self.show.titles, ["This is a test from Compass"])
        row = self.rows("test")[0]
        self.assertEqual(row["result"], "shown")
        self.assertEqual([r["kind"] for r in notify.recent(self.conn)], ["test"])
        bad = alerts.send_test(self.conn, datetime(2026, 10, 18, 3, 1), FakeDisplay(False, "nope"), 8765)
        self.assertEqual((bad["ok"], bad["why"]), (False, "nope"))

    def test_recent_leaves_out_skipped_rows(self):
        self.add("midterm", "2026-10-21T10:00")
        self.tick(datetime(2026, 10, 21, 8, 30))
        self.assertEqual(len(notify.recent(self.conn)), 1)


class WordsTests(unittest.TestCase):
    NOW = datetime(2026, 10, 18, 9, 0)

    def test_when_phrase(self):
        p = alerts.when_phrase
        self.assertEqual(p(datetime(2026, 10, 18, 9, 30), self.NOW), "in 30 minutes")
        self.assertEqual(p(datetime(2026, 10, 18, 9, 1), self.NOW), "in 1 minute")
        self.assertEqual(p(datetime(2026, 10, 18, 11, 0), self.NOW), "in 2 hours, at 11:00")
        self.assertEqual(p(datetime(2026, 10, 18, 10, 30), self.NOW), "in 90 minutes, at 10:30")
        self.assertEqual(p(datetime(2026, 10, 18, 15, 0), self.NOW), "today at 15:00")
        self.assertEqual(p(datetime(2026, 10, 19, 13, 0), self.NOW), "tomorrow at 13:00")
        self.assertEqual(p(datetime(2026, 10, 22, 10, 0), self.NOW), "on Thu 22 Oct at 10:00")
        self.assertEqual(p(datetime(2026, 10, 18, 10, 59, 30), self.NOW - timedelta(seconds=10)), "in 2 hours, at 10:59")

    def test_alert_text(self):
        a = {"title": "Quiz 3", "type": "quiz", "due": "2026-10-19T13:00"}
        self.assertEqual(alerts.alert_text(a, "SW 612", self.NOW), ("SW 612 Quiz 3 is tomorrow at 13:00", ""))
        a = {"title": "SW 612 Lab 2", "type": "lab_report", "due": "2026-10-19T23:59"}
        self.assertEqual(alerts.alert_text(a, "SW 612", self.NOW, "2026-10-19"),
                         ("SW 612 Lab 2 is due tomorrow at 23:59", "Next study session: Mon 19 Oct."))


class ServerWiringTests(unittest.TestCase):
    def test_the_background_threads_have_switches(self):
        from app import server
        args = server.parse_args([])
        self.assertEqual((args.no_notify, args.no_daily_check), (False, False))
        args = server.parse_args(["--no-notify", "--no-daily-check"])
        self.assertEqual((args.no_notify, args.no_daily_check), (True, True))


class LoopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock = datetime(2026, 10, 18, 9, 0)
        self.app = api.App(Path(tmp.name) / "t.db", clock=lambda: self.clock)
        fixture_seed.startup(self.app, make_backup=False)
        conn = self.app.connect()
        with conn:
            db.set_settings(conn, {"windows_notifications": True})
            notify.notify("New quiz: SW 612 Quiz 9", "Thu 22 Oct 13:00.", "exam_added", "assessment:1", conn=conn, now=self.clock)
        conn.close()

    def test_the_loop_ticks_with_the_apps_clock_and_a_fake_shell(self):
        class Shell:
            calls = []

            def toast(self, title, body, url):
                self.calls.append((title, url))
                return True, ""

        self.app.shell = Shell()
        self.app.port = 8801
        waits = []
        loop = alerts.NotifyLoop(self.app, tick_seconds=60, start_delay=15,
                                 wait=lambda s: waits.append(s) or len(waits) >= 3)
        loop.run()
        self.assertEqual(waits, [15, 60, 60])
        self.assertEqual(Shell.calls, [("New quiz: SW 612 Quiz 9", "http://127.0.0.1:8801/#/today")])

    def test_stopping_during_the_start_delay_ticks_nothing(self):
        self.app.shell = None
        loop = alerts.NotifyLoop(self.app, wait=lambda s: True)
        loop.run()
        self.assertEqual(loop.once(), {"state": "off"})

    def test_a_bad_tick_does_not_kill_the_loop(self):
        class Shell:
            def toast(self, *a):
                raise RuntimeError("boom")

        self.app.shell = Shell()
        waits = []
        with self.assertLogs("compass.alerts", level="ERROR"):
            alerts.NotifyLoop(self.app, wait=lambda s: waits.append(s) or len(waits) >= 2).run()
        self.assertEqual(len(waits), 2)


if __name__ == "__main__":
    unittest.main()
