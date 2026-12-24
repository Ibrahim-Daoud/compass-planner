"""The daily Moodle check: when it runs (an injected clock, no sleeping), what it records when Moodle can't be read,
that it never blocks a request or overlaps another check, the Today card's data, and the notification records.

Moodle is the fixtures through ``FakeClient``; the credential store is a dict; nothing opens a socket.
"""

import contextlib
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app import actions, api, db, moodle, moodledaily, notify
from app import moodlesync as ms
from tests.moodle_support import TOKEN, FakeCredStore, NoNetwork
from tests.moodle_sync_support import NOW, TERM_END, FakeClient, fixture, new_database
from tests.test_moodlesync_api import SyncApiCase
from tests import fixture_seed

H = timedelta(hours=1)
M = timedelta(minutes=1)
T0 = datetime(2027, 10, 16, 9, 0)


class DecideTests(unittest.TestCase):
    """``decide(now, started_at, last_ok, last_try, last_code, connected_at)`` is pure."""

    def go(self, now, **kw):
        kw.setdefault("started_at", T0)
        kw.setdefault("last_ok", None)
        return moodledaily.decide(now, **kw)

    def test_never_checked_runs(self):
        self.assertEqual(self.go(T0), (True, "never checked"))

    def test_at_startup_a_check_older_than_20_hours_runs(self):
        old = T0 - 20 * H - M
        self.assertEqual(self.go(T0, last_ok=old), (True, "due"))

    def test_at_startup_a_check_younger_than_20_hours_waits(self):
        self.assertEqual(self.go(T0, last_ok=T0 - 19 * H), (False, "fresh"))
        self.assertEqual(self.go(T0, last_ok=T0 - 20 * H + M), (False, "fresh"))
        self.assertEqual(self.go(T0, last_ok=T0 - 20 * H), (True, "due"))

    def test_after_a_check_made_by_this_run_the_next_is_24_hours_later(self):
        done = T0 + 5 * M
        self.assertEqual(self.go(done + 23 * H + 59 * M, last_ok=done), (False, "fresh"))
        self.assertEqual(self.go(done + 24 * H, last_ok=done), (True, "due"))

    def test_a_restart_uses_the_20_hour_rule_again(self):
        done = T0 + 5 * M
        restarted = done + 21 * H
        self.assertEqual(self.go(restarted + M, started_at=restarted, last_ok=done), (True, "due"))

    def test_offline_is_retried_after_30_minutes(self):
        ok = T0 - 30 * H
        tried = T0
        self.assertEqual(self.go(tried + 29 * M, last_ok=ok, last_try=tried, last_code="unreachable"), (False, "retry later"))
        self.assertEqual(self.go(tried + 30 * M, last_ok=ok, last_try=tried, last_code="unreachable"), (True, "due"))

    def test_an_expired_key_waits_6_hours(self):
        ok = T0 - 30 * H
        kw = dict(last_ok=ok, last_try=T0, last_code="invalidtoken")
        self.assertEqual(self.go(T0 + 5 * H, **kw), (False, "retry later"))
        self.assertEqual(self.go(T0 + 6 * H, **kw), (True, "due"))

    def test_a_new_key_is_tried_at_once(self):
        kw = dict(last_ok=T0 - 30 * H, last_try=T0, last_code="invalidtoken", connected_at=T0 + M)
        self.assertEqual(self.go(T0 + 2 * M, **kw), (True, "reconnected"))
        self.assertEqual(self.go(T0 + 2 * M, **{**kw, "connected_at": T0 - M}), (False, "retry later"))

    def test_a_failure_before_the_last_good_check_is_forgotten(self):
        self.assertEqual(self.go(T0, last_ok=T0 - 25 * H, last_try=T0 - 26 * H, last_code="unreachable"), (True, "due"))

    def test_an_unconnected_first_check_that_failed_waits_too(self):
        self.assertEqual(self.go(T0 + 10 * M, last_try=T0, last_code="unreachable"), (False, "retry later"))


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class DailyCase(unittest.TestCase):
    """A real App on a temporary database, a dict for the Credential Manager and a fixture Moodle."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock(NOW)
        self.app = api.App(Path(self.tmp.name) / "compass.db", clock=self.clock, backups_dir=Path(self.tmp.name) / "b")
        fixture_seed.startup(self.app, make_backup=False)
        with contextlib.closing(self.app.connect()) as conn, conn:
            db.write_setting(conn, "term_end", TERM_END)
            db.set_meta(conn, "moodle_hide_past", "0")  # the fixtures are mostly past (test_v3_postpone.py has it on)
        self.fake = FakeClient()
        self.app.moodle_client = lambda: self.fake
        self.store = FakeCredStore()
        net = NoNetwork(store=self.store)
        net.__enter__()
        self.addCleanup(net.__exit__, None, None, None)
        self.started = NOW
        self.conn = self.app.connect()
        self.addCleanup(self.conn.close)

    def connect_key(self):
        self.store.items["Compass/Moodle"] = TOKEN
        self.store.items["Compass/MoodleHost"] = "https://moodle.example.edu"

    def tick(self, started=None):
        return moodledaily.tick(self.app, started or self.started)

    def runs(self):
        return [dict(r) for r in self.conn.execute("SELECT id, status, finished_at, errors FROM moodle_runs ORDER BY id")]

    def card(self, via="key"):
        return moodledaily.card(self.conn, self.clock.now, via=via, connected_at=moodledaily._connected_at(self.conn))


class TickTests(DailyCase):
    def test_nothing_connected_does_nothing_and_records_nothing(self):
        out = self.tick()
        self.assertEqual((out["ran"], out["why"]), (False, "not connected"))
        self.assertEqual(self.runs(), [])
        self.assertEqual(self.fake.calls, [])

    def test_an_unreadable_credential_store_is_skipped_quietly(self):
        self.connect_key()
        self.store.fail = True
        out = self.tick()
        self.assertEqual((out["ran"], out["why"]), (False, "not connected"))
        self.assertEqual(self.runs(), [])

    def test_a_connected_first_start_runs_a_check_and_adds_what_is_new(self):
        self.connect_key()
        out = self.tick()
        self.assertEqual((out["ran"], out["via"], out["why"]), (True, "key", "never checked"))
        self.assertEqual([r["status"] for r in self.runs()], ["ok"])
        self.assertGreater(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)

    def test_it_then_waits_for_24_hours_while_running(self):
        self.connect_key()
        self.tick()
        calls = len(self.fake.calls)
        self.clock.now = NOW + 23 * H + 59 * M
        self.assertEqual(self.tick()["why"], "fresh")
        self.assertEqual(len(self.fake.calls), calls)
        self.clock.now = NOW + 24 * H
        self.assertTrue(self.tick()["ran"])
        self.assertEqual([r["status"] for r in self.runs()], ["ok", "ok"])

    def test_a_restart_after_more_than_20_hours_checks_at_once(self):
        self.connect_key()
        self.tick()
        self.clock.now = NOW + 21 * H
        self.assertTrue(self.tick(started=self.clock.now)["ran"])

    def test_a_manual_check_counts_as_todays_check(self):
        self.connect_key()
        ms.start_sync(self.app, background=False)
        self.clock.now = NOW + 2 * H
        self.assertEqual(self.tick()["why"], "fresh")

    def test_offline_is_recorded_and_retried_later(self):
        self.connect_key()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.Unreachable()
        out = self.tick()
        self.assertTrue(out["ran"])
        run = self.runs()[0]
        self.assertEqual(run["status"], "error")
        error = json.loads(run["errors"])[0]
        self.assertEqual((error["code"], error["message"]), ("unreachable", "Moodle didn't answer. Nothing was changed."))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)
        self.clock.now = NOW + 20 * M
        self.assertEqual(self.tick()["why"], "retry later")
        self.fake.handlers["core_webservice_get_site_info"] = fixture("site_info")
        self.clock.now = NOW + 31 * M
        self.assertTrue(self.tick()["ran"])
        self.assertEqual([r["status"] for r in self.runs()], ["error", "ok"])

    def test_an_expired_key_is_recorded_with_the_reason_and_not_hammered(self):
        self.connect_key()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.KeyExpired()
        self.tick()
        run = self.runs()[0]
        self.assertEqual(json.loads(run["errors"])[0]["code"], "invalidtoken")
        self.clock.now = NOW + 5 * H
        self.assertEqual(self.tick()["why"], "retry later")
        self.clock.now = NOW + 6 * H
        self.assertTrue(self.tick()["ran"])

    def test_a_new_key_ends_the_wait_at_once(self):
        self.connect_key()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.KeyExpired()
        self.tick()
        self.clock.now = NOW + 10 * M
        db.set_meta(self.conn, "moodle_connection", json.dumps({"connected_at": "2027-10-16T15:05"}))
        self.conn.commit()
        self.fake.handlers["core_webservice_get_site_info"] = fixture("site_info")
        out = self.tick()
        self.assertEqual((out["ran"], out["why"]), (True, "reconnected"))

    def test_a_check_that_is_already_running_is_joined_not_doubled(self):
        self.connect_key()
        with self.conn:
            run_id, created = ms.start_run(self.conn, NOW)
        self.assertTrue(created)
        out = self.tick()
        self.assertEqual((out["ran"], out["why"], out["run_id"]), (False, "already running", run_id))
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_runs").fetchone()[0], 1)

    def test_with_auto_add_switched_off_the_daily_check_only_proposes(self):
        self.connect_key()
        db.set_meta(self.conn, "moodle_auto_add", "0")
        self.conn.commit()
        self.tick()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)


class ThreadTests(DailyCase):
    def test_the_loop_waits_then_checks_then_waits_again(self):
        self.connect_key()
        waits = []

        def wait(seconds):
            waits.append(seconds)
            return len(waits) >= 3              # stop at the third wait
        daily = moodledaily.DailyCheck(self.app, tick_seconds=600, start_delay=20, wait=wait)
        daily.run()
        self.assertEqual(waits, [20, 600, 600])
        self.assertEqual([r["status"] for r in self.runs()], ["ok"])      # the second tick found it fresh

    def test_stopping_during_the_first_wait_checks_nothing(self):
        self.connect_key()
        daily = moodledaily.DailyCheck(self.app, wait=lambda seconds: True)
        daily.run()
        self.assertEqual(self.runs(), [])

    def test_a_bad_tick_does_not_end_the_loop(self):
        self.connect_key()
        calls, waits = [], []
        original = moodledaily.tick

        def broken(app, started):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return original(app, started)
        moodledaily.tick = broken
        self.addCleanup(setattr, moodledaily, "tick", original)
        with self.assertLogs("compass.moodle", level="ERROR"):
            moodledaily.DailyCheck(self.app, wait=lambda s: waits.append(s) or len(waits) >= 3).run()
        self.assertEqual(len(calls), 2)
        self.assertEqual([r["status"] for r in self.runs()], ["ok"])

    def test_it_runs_in_its_own_daemon_thread(self):
        self.connect_key()
        done = threading.Event()
        count = []

        def wait(seconds):
            count.append(seconds)
            if len(count) == 2:
                done.set()
                return True
            return False
        daily = moodledaily.DailyCheck(self.app, start_delay=0, wait=wait).start()
        self.assertTrue(daily.thread.daemon)
        self.assertTrue(done.wait(10))
        daily.thread.join(10)
        self.assertEqual([r["status"] for r in self.runs()], ["ok"])

    def test_stop_ends_a_waiting_thread(self):
        daily = moodledaily.DailyCheck(self.app, start_delay=3600).start()
        daily.stop()
        daily.thread.join(10)
        self.assertFalse(daily.thread.is_alive())

    def test_the_clock_of_a_new_run_is_taken_at_creation(self):
        self.clock.now = NOW + 3 * H
        self.assertEqual(moodledaily.DailyCheck(self.app).started_at, NOW + 3 * H)


class CardTests(DailyCase):
    def test_nothing_connected_has_no_card(self):
        card = self.card(via=None)
        self.assertEqual((card["visible"], card["state"]), (False, "off"))

    def test_connected_but_never_checked_is_quiet(self):
        card = self.card()
        self.assertEqual((card["visible"], card["state"], card["last_check"]), (False, "ok", None))

    def test_after_a_check_it_shows_what_was_added_and_what_is_left_to_review(self):
        self.connect_key()
        self.tick()
        card = self.card()
        self.assertTrue(card["visible"])
        self.assertEqual(card["state"], "ok")
        self.assertEqual(card["last_check"], "2027-10-16T15:00")
        self.assertEqual(card["added"]["count"], 2)
        self.assertEqual(card["added"]["items"][0]["title"], "SW 614 Problem Sheet 1")
        self.assertTrue(card["added"]["undo_available"])
        self.assertEqual(card["review"]["count"], 21)
        self.assertEqual(card["review"]["run_id"], card["run_id"])

    def test_undo_takes_the_added_part_off_the_card(self):
        self.connect_key()
        self.tick()
        log_id = self.card()["added"]["log_id"]
        actions.undo_log(self.conn, NOW, log_id)
        self.conn.commit()
        card = self.card()
        self.assertIsNone(card["added"])
        self.assertIsNotNone(card["review"])

    def test_a_quiet_check_the_next_morning_does_not_hide_yesterdays_additions(self):
        self.connect_key()
        self.tick()
        self.clock.now = NOW + 24 * H
        self.tick()
        card = self.card()
        self.assertEqual(card["added"]["count"], 2)
        self.clock.now = NOW + 49 * H
        self.assertIsNone(self.card()["added"])

    def test_dismissing_hides_it_until_a_check_has_something_new(self):
        self.connect_key()
        self.tick()
        run_id = self.card()["run_id"]
        moodledaily.dismiss(self.conn, run_id)
        self.conn.commit()
        self.assertFalse(self.card()["visible"])
        self.fake.add_assignment(4107, 72000, "Lab 9", int(datetime(2027, 10, 29, 12).replace(tzinfo=ms.LOCAL_TZ).timestamp()))
        self.clock.now = NOW + 24 * H
        self.tick()
        card = self.card()
        self.assertTrue(card["visible"])
        self.assertEqual([a["title"] for a in card["added"]["items"]], ["SW 614 L Lab 9"])
        self.assertGreater(card["run_id"], run_id)

    def test_dismissing_never_goes_backwards(self):
        self.assertEqual(moodledaily.dismiss(self.conn, 7), 7)
        self.assertEqual(moodledaily.dismiss(self.conn, 3), 7)
        for bad in (None, "x", True, -1, 1.5):
            with self.assertRaises(db.ValidationError):
                moodledaily.dismiss(self.conn, bad)

    def test_putting_the_review_aside_removes_the_review_line(self):
        self.connect_key()
        self.tick()
        pid = self.card()["review"]["proposal_id"]
        actions.dismiss_proposal(self.conn, pid)
        self.conn.commit()
        card = self.card()
        self.assertIsNone(card["review"])
        self.assertIsNotNone(card["added"])

    def test_offline_is_a_calm_state(self):
        self.connect_key()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.Unreachable()
        self.tick()
        card = self.card()
        self.assertEqual((card["visible"], card["state"]), (True, "offline"))
        self.assertEqual(card["message"], "Moodle didn't answer. Nothing was changed.")
        self.assertIsNone(card["last_check"])

    def test_an_expired_key_says_so(self):
        self.connect_key()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.KeyExpired()
        self.tick()
        card = self.card()
        self.assertEqual((card["visible"], card["state"]), (True, "expired"))
        self.assertIn("expired", card["message"])

    def test_reconnecting_clears_the_expired_state(self):
        self.connect_key()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.KeyExpired()
        self.tick()
        db.set_meta(self.conn, "moodle_connection", json.dumps({"connected_at": "2027-10-16T16:00"}))
        self.conn.commit()
        card = self.card()
        self.assertEqual((card["visible"], card["state"]), (False, "ok"))

    def test_offline_after_a_good_check_still_shows_the_good_part(self):
        self.connect_key()
        self.tick()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.Unreachable()
        self.clock.now = NOW + 24 * H
        self.tick()
        card = self.card()
        self.assertEqual(card["state"], "offline")
        self.assertEqual(card["last_check"], "2027-10-16T15:00")
        self.assertEqual(card["added"]["count"], 2)

    def test_a_dismissed_offline_notice_stays_hidden(self):
        self.connect_key()
        self.fake.handlers["core_webservice_get_site_info"] = moodle.Unreachable()
        self.tick()
        moodledaily.dismiss(self.conn, self.card()["run_id"])
        self.conn.commit()
        self.assertFalse(self.card()["visible"])


class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)

    def rows(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM notifications ORDER BY id")]

    def test_a_notification_is_recorded_and_not_shown_yet(self):
        nid = notify.notify("Added 2 deadlines from Moodle", "EC 605 L Lab 7 (Sun 24 Oct)", "moodle_added", "log:4",
                            conn=self.conn, now=NOW)
        self.assertEqual(self.rows(), [{"id": nid, "created_at": "2027-10-16T15:00", "kind": "moodle_added",
                                        "title": "Added 2 deadlines from Moodle", "body": "EC 605 L Lab 7 (Sun 24 Oct)",
                                        "ref": "log:4", "shown_at": None, "result": None}])

    def test_the_table_shape(self):
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(notifications)")]
        self.assertEqual(cols, ["id", "created_at", "kind", "title", "body", "ref", "shown_at", "result"])

    def test_ref_is_optional_and_text_is_kept_short(self):
        notify.notify("T" * 300, "B " * 400, "x", conn=self.conn, now=NOW)
        row = self.rows()[0]
        self.assertIsNone(row["ref"])
        self.assertLessEqual(len(row["title"]), notify.MAX_TITLE)
        self.assertLessEqual(len(row["body"]), notify.MAX_BODY)

    def test_it_rolls_back_with_the_caller(self):
        with contextlib.suppress(RuntimeError):
            with self.conn:
                notify.notify("a", "b", "x", conn=self.conn, now=NOW)
                raise RuntimeError("stop")
        self.assertEqual(self.rows(), [])

    def test_a_long_batch_names_three_and_counts_the_rest(self):
        added = [{"assessment_id": n, "title": f"SW 614 Lab {n}", "type": "lab_report", "due": "2027-10-24T23:59"}
                 for n in range(1, 6)]
        from app import moodleauto
        moodleauto.announce(self.conn, NOW, 9, added)
        first = self.rows()[0]
        self.assertEqual(first["title"], "Added 5 deadlines from Moodle")
        self.assertEqual(first["body"], "SW 614 Lab 1 (Sun 24 Oct), SW 614 Lab 2 (Sun 24 Oct), SW 614 Lab 3 (Sun 24 Oct) and 2 more")
        self.assertEqual(len(self.rows()), 1)                  # lab reports are not exams

    def test_exams_midterms_finals_and_quizzes_each_get_one(self):
        from app import moodleauto
        added = [{"assessment_id": n, "title": f"BHV 650 {t}", "type": t, "due": "2027-11-01T10:00"}
                 for n, t in enumerate(("exam", "midterm", "final", "quiz", "assignment"), 1)]
        moodleauto.announce(self.conn, NOW, 9, added)
        titles = [r["title"] for r in self.rows()]
        self.assertEqual(titles[1:], ["New exam: BHV 650 exam", "New midterm: BHV 650 midterm",
                                      "New final exam: BHV 650 final", "New quiz: BHV 650 quiz"])


class CardRouteTests(SyncApiCase):
    """The same card through the HTTP routes, with the live background check running beside a request."""

    def setUp(self):
        super().setUp()
        with contextlib.closing(self.app.connect()) as conn:
            with conn:
                conn.execute("DELETE FROM meta WHERE key IN ('moodle_auto_add', 'moodle_card_dismissed')")

    def test_the_card_route_when_nothing_is_connected(self):
        self.store.items.clear()
        card = self.ok(self.get("/api/moodle/daily"))
        self.assertEqual((card["visible"], card["state"], card["via"]), (False, "off", None))

    def test_a_manual_check_shows_on_the_card_and_dismiss_hides_it(self):
        self.check()
        card = self.ok(self.get("/api/moodle/daily"))
        self.assertTrue(card["visible"])
        self.assertEqual(card["added"]["count"], 1)                  # Sunday morning: only Lab 6 is still ahead
        self.assertEqual(card["added"]["items"][0]["title"], "EC 605 L Lab 6 Spectra")
        log = self.ok(self.get("/api/assistant/log"))
        mine = [entry for entry in log if entry["id"] == card["added"]["log_id"]][0]
        self.assertEqual((mine["kind"], mine["status"], mine["undo_available"]), ("moodle", "applied", True))
        undone = self.ok(self.post(f"/api/assistant/undo/{card['added']['log_id']}"))
        self.assertEqual(len(undone["undone"]), 1)
        self.assertIsNone(self.ok(self.get("/api/moodle/daily"))["added"])
        self.ok(self.post("/api/moodle/daily/dismiss", {"run_id": card["run_id"]}))
        self.assertFalse(self.ok(self.get("/api/moodle/daily"))["visible"])
        self.rejects(self.post("/api/moodle/daily/dismiss", {"run_id": "x"}), 400)

    def test_the_card_never_calls_moodle(self):
        self.check()
        calls = len(self.fake_client.calls)
        self.ok(self.get("/api/moodle/daily"))
        self.assertEqual(len(self.fake_client.calls), calls)

    def test_a_request_is_answered_while_the_daily_check_is_busy(self):
        gate, entered = threading.Event(), threading.Event()
        site = self.fake_client.handlers["core_webservice_get_site_info"]

        def slow(params):
            entered.set()
            gate.wait(20)
            return site
        self.fake_client.handlers["core_webservice_get_site_info"] = slow
        self.app.sync_inline = False
        daily = moodledaily.DailyCheck(self.app, start_delay=0, wait=lambda s: True if entered.is_set() else False)
        daily.start()
        try:
            self.assertTrue(entered.wait(10))
            status = self.ok(self.get("/api/moodle/status"))          # answered while the check is mid-way
            self.assertTrue(status["connected"])
            running = self.conn_runs()
            self.assertEqual(running, ["running"])
            # a manual press during the check joins it instead of starting a second one
            joined = self.ok(self.post("/api/moodle/sync"))
            self.assertFalse(joined["started"])
        finally:
            gate.set()
            daily.thread.join(20)
        self.assertEqual(self.conn_runs(), ["ok"])

    def conn_runs(self):
        with contextlib.closing(self.app.connect()) as conn:
            return [r[0] for r in conn.execute("SELECT status FROM moodle_runs ORDER BY id")]


if __name__ == "__main__":
    unittest.main()
