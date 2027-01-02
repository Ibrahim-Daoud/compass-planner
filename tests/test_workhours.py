"""Work hours: workplaces, sessions, the running timer, importing a backup and the CSV file."""

import csv
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from app import api, dataops, db, localtime, workhours
from tests import support  # noqa: F401  (pins the time zone)

NOW = datetime(2026, 11, 3, 9, 0)          # a Tuesday

VERSION_1_TABLES = {"courses", "events", "attendance", "assessments", "tasks", "day_plans", "focus_sessions", "people",
                    "decisions", "flashcards", "reviews", "opportunities", "resources", "settings", "meta"}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.now = NOW
        self.app = self.open_app()

    def open_app(self):
        app = api.App(self.tmp / "compass.db", clock=lambda: self.now, backups_dir=self.tmp / "backups")
        app.startup(make_backup=False)
        return app

    def raw(self, method, path, body=None):
        payload = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        return api.handle(self.app, method, path, {"X-Compass": "1"}, payload)

    def call(self, method, path, body=None):
        response = self.raw(method, path, body)
        return response.status, json.loads(response.body)

    def ok(self, method, path, body=None):
        status, out = self.call(method, path, body)
        self.assertIn(status, (200, 201), out)
        return out

    def refused(self, method, path, body=None, status=400):
        got, out = self.call(method, path, body)
        self.assertEqual(got, status, out)
        return out["error"]

    def place(self, **kw):
        data = {"name": "Harbor Lab", "projects": ["Pump rig", "Paperwork"]}
        data.update(kw)
        return self.ok("POST", "/api/work/workplaces", data)

    def add(self, place, **kw):
        data = {"workplace_id": place["id"], "day": "2026-11-02", "project": "Pump rig"}
        data.update(kw)
        if "hours" not in data:
            data.setdefault("start", "09:00")
            data.setdefault("end", "12:00")
        return self.ok("POST", "/api/work/sessions", data)

    def sessions(self, place):
        return self.ok("GET", f"/api/work/workplaces/{place['id']}/sessions")

    def overview(self):
        return self.ok("GET", "/api/work")


class MigrationTests(Base):
    def test_the_new_tables_do_not_change_what_a_backup_must_hold(self):
        self.assertEqual(dataops.REQUIRED_TABLES, VERSION_1_TABLES)
        self.assertEqual(db.SCHEMA_VERSION, 16)

    def test_a_backup_from_before_work_hours_still_restores(self):
        old = self.tmp / "old.db"
        conn = db.connect(old)
        db.migrate(conn)
        for name in ("work_timer", "work_sessions", "workplaces"):
            conn.execute(f"DROP TABLE {name}")
        conn.execute("PRAGMA user_version = 15")
        conn.commit()
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.close()
        self.assertEqual(self.raw("POST", "/api/restore", old.read_bytes()).status, 200)
        self.assertEqual(self.overview()["workplaces"], [])
        self.place()

    def test_a_backup_carries_workplaces_sessions_and_the_running_timer(self):
        place = self.place(rate=12.5, weekly_limit=10, days_off=[5])
        self.add(place)
        self.ok("POST", "/api/work/timer/start", {"workplace_id": place["id"], "project": "Paperwork"})
        backup = self.raw("GET", "/api/backup/download").body
        self.ok("DELETE", "/api/work/timer")
        self.ok("DELETE", f"/api/work/workplaces/{place['id']}?force=1")
        self.assertEqual(self.raw("POST", "/api/restore", backup).status, 200)
        out = self.overview()
        self.assertEqual([(w["name"], w["rate"], w["weekly_limit"], w["days_off"], w["minutes"]) for w in out["workplaces"]],
                         [("Harbor Lab", 12.5, 10.0, [5], 180)])
        self.assertEqual(out["timer"]["project"], "Paperwork")


class ModuleTests(Base):
    def test_off_by_default_and_old_installs_do_not_get_it_switched_on(self):
        conn = self.app.connect()
        self.addCleanup(conn.close)
        self.assertIs(db.get_settings(conn)["modules"]["work"], False)
        with conn:
            db.insert_row(conn, "courses", {"code": "CS 101", "title": "Programming"}, NOW)
            conn.execute("DELETE FROM settings WHERE key = 'setup_done'")     # as before the setup wizard
            self.assertTrue(dataops.adopt_existing(conn))
        modules = db.get_settings(conn)["modules"]
        self.assertEqual((modules["work"], modules["club"]), (False, True))


class WorkplaceTests(Base):
    def test_create_and_change(self):
        place = self.place(projects=["  Pump   rig ", "pump rig", "", "Paperwork"], days_off=[6, 5, 5])
        self.assertEqual(place["projects"], ["Pump rig", "Paperwork"])
        self.assertEqual(place["days_off"], [5, 6])
        self.assertIsNone(place["weekly_limit"])
        self.assertIsNone(place["rate"])
        out = self.ok("PATCH", f"/api/work/workplaces/{place['id']}", {"weekly_limit": 12, "rate": 8, "projects": []})
        self.assertEqual((out["weekly_limit"], out["rate"], out["projects"]), (12.0, 8.0, []))
        out = self.ok("PATCH", f"/api/work/workplaces/{place['id']}", {"weekly_limit": None, "rate": None})
        self.assertEqual((out["weekly_limit"], out["rate"]), (None, None))

    def test_bad_values_are_refused(self):
        for data in ({"name": "  "}, {}, {"name": "x" * 81}, {"name": "A", "rate": 0}, {"name": "A", "rate": -1},
                     {"name": "A", "weekly_limit": 0}, {"name": "A", "weekly_limit": 169}, {"name": "A", "days_off": [7]},
                     {"name": "A", "projects": "Pump"}, {"name": "A", "projects": ["x" * 61]},
                     {"name": "A", "projects": [str(i) for i in range(41)]}, {"name": "A", "nonsense": 1}):
            with self.subTest(data=data):
                self.refused("POST", "/api/work/workplaces", data)
        self.assertEqual(self.overview()["workplaces"], [])

    def test_removing_one_with_sessions_never_drops_hours_unasked(self):
        place = self.place()
        self.add(place)
        error = self.refused("DELETE", f"/api/work/workplaces/{place['id']}", status=409)
        self.assertIn("1 session", error)
        self.assertIn("3h 00m", error)
        self.assertEqual(len(self.sessions(place)), 1)
        self.ok("PATCH", f"/api/work/workplaces/{place['id']}", {"archived": True})
        self.assertEqual(self.overview()["workplaces"][0]["minutes"], 180)
        self.ok("DELETE", f"/api/work/workplaces/{place['id']}?force=1")
        self.assertEqual(self.overview()["workplaces"], [])

    def test_an_empty_one_is_removed_at_once(self):
        place = self.place()
        self.ok("DELETE", f"/api/work/workplaces/{place['id']}")
        self.refused("GET", f"/api/work/workplaces/{place['id']}/sessions", status=404)

    def test_a_running_timer_blocks_removing_and_archiving(self):
        place = self.place()
        self.ok("POST", "/api/work/timer/start", {"workplace_id": place["id"]})
        self.refused("DELETE", f"/api/work/workplaces/{place['id']}?force=1", status=409)
        self.refused("PATCH", f"/api/work/workplaces/{place['id']}", {"archived": True}, status=409)
        self.assertIsNotNone(self.overview()["timer"])

    def test_removing_a_project_keeps_the_hours_under_its_name(self):
        place = self.place()
        self.add(place)
        self.ok("PATCH", f"/api/work/workplaces/{place['id']}", {"projects": ["Paperwork"]})
        self.assertEqual(self.sessions(place)[0]["project"], "Pump rig")


class SessionTests(Base):
    def test_times_and_a_break(self):
        row = self.add(self.place(), start="09:00", end="12:30", break_min=30, note="  Bled the line ")
        self.assertEqual((row["day"], row["start"], row["end"], row["minutes"], row["break_min"], row["note"]),
                         ("2026-11-02", "2026-11-02T09:00", "2026-11-02T12:30", 180, 30, "Bled the line"))

    def test_an_end_before_the_start_is_the_next_day(self):
        row = self.add(self.place(), start="22:00", end="01:30")
        self.assertEqual((row["day"], row["end"], row["minutes"]), ("2026-11-02", "2026-11-03T01:30", 210))

    def test_a_night_over_the_new_year_and_over_a_clock_change(self):
        place = self.place()
        row = self.add(place, day="2026-12-31", start="22:00", end="02:00")
        self.assertEqual((row["day"], row["end"], row["minutes"]), ("2026-12-31", "2027-01-01T02:00", 240))
        with localtime.pinned(support.us_eastern()):
            self.assertEqual(self.add(place, day="2026-10-31", start="22:00", end="06:00")["minutes"], 9 * 60)
            self.assertEqual(self.add(place, day="2026-03-07", start="22:00", end="06:00")["minutes"], 7 * 60)

    def test_hours_only(self):
        row = self.add(self.place(), hours=2.5)
        self.assertEqual((row["start"], row["end"], row["minutes"], row["break_min"]), (None, None, 150, 0))

    def test_bad_sessions_are_refused(self):
        place = self.place()
        base = {"workplace_id": place["id"], "day": "2026-11-02"}
        for extra in ({}, {"start": "09:00"}, {"end": "10:00"}, {"start": "09:00", "end": "09:00"},
                      {"start": "09:00", "end": "10:00", "break_min": 60}, {"start": "9am", "end": "10:00"},
                      {"start": "09:00", "end": "10:00", "hours": 1}, {"hours": 0}, {"hours": 25}, {"hours": True},
                      {"hours": 1, "break_min": -5}, {"hours": 1, "day": "soon"}, {"hours": 1, "workplace_id": 999},
                      {"hours": 1, "minutes": 5}, {"hours": 1, "note": "x" * 501}, {"hours": 1, "project": "x" * 61}):
            with self.subTest(extra=extra):
                status, out = self.call("POST", "/api/work/sessions", {**base, **extra})
                self.assertIn(status, (400, 404), out)
        self.assertEqual(self.sessions(place), [])

    def test_a_note_edit_keeps_the_measured_minutes(self):
        place = self.place()
        conn = self.app.connect()
        with conn:          # as the timer or an import writes it: the minutes are not exactly end minus start
            row = db.insert_row(conn, "work_sessions", {
                "workplace_id": place["id"], "day": "2026-11-02", "start": "2026-11-02T09:00",
                "end": "2026-11-02T10:00", "minutes": 61}, NOW)
        conn.close()
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}",
                      {"day": "2026-11-02", "start": "09:00", "end": "10:00", "break_min": 0, "note": "kept"})
        self.assertEqual((out["minutes"], out["note"]), (61, "kept"))
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", {"end": "11:00"})
        self.assertEqual((out["minutes"], out["start"]), (120, "2026-11-02T09:00"))
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", {"day": "2026-11-01"})
        self.assertEqual((out["day"], out["start"], out["end"], out["minutes"]),
                         ("2026-11-01", "2026-11-01T09:00", "2026-11-01T11:00", 120))

    def stored(self, place, **kw):
        """A session as the timer or an import writes it, where the minutes need not equal end minus start."""
        conn = self.app.connect()
        with conn:
            row = db.insert_row(conn, "work_sessions", {"workplace_id": place["id"], "day": "2026-11-02", **kw}, NOW)
        conn.close()
        return row

    def form(self, row, **kw):
        """Everything the edit form sends, changed or not."""
        return {"day": row["day"], "project": row["project"], "note": row["note"],
                "start": row["start"] and row["start"][11:], "end": row["end"] and row["end"][11:],
                "break_min": row["break_min"] if row["start"] else None,
                "hours": None if row["start"] else round(row["minutes"] / 60, 2), **kw}

    def test_moving_the_day_keeps_the_measured_minutes_and_the_length(self):
        place = self.place()
        for start, end, minutes, moved in (
                ("2026-11-02T09:00", "2026-11-02T10:00", 61, "2026-12-31T10:00"),
                ("2026-11-02T22:00", "2026-11-03T02:00", 200, "2027-01-01T02:00"),
                ("2026-11-02T09:00", "2026-11-04T10:00", 2000, "2027-01-02T10:00"),        # imported, over a day
                ("2026-11-02T09:00", "2026-11-03T09:00", 1440, "2027-01-01T09:00")):
            with self.subTest(end=end):
                row = self.stored(place, start=start, end=end, minutes=minutes)
                out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", self.form(row, day="2026-12-31"))
                self.assertEqual((out["day"], out["start"][:10], out["end"], out["minutes"]),
                                 ("2026-12-31", "2026-12-31", moved, minutes))

    def test_a_new_break_on_a_session_over_a_day_long_keeps_its_days(self):
        row = self.stored(self.place(), start="2026-11-02T09:00", end="2026-11-04T10:00", minutes=2940)
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", self.form(row, break_min=60))
        self.assertEqual((out["end"], out["minutes"], out["break_min"]), ("2026-11-04T10:00", 2880, 60))
        self.refused("PATCH", f"/api/work/sessions/{row['id']}", {"break_min": 1440.5})
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", {"break_min": None})
        self.assertEqual((out["minutes"], out["break_min"]), (2940, 0))

    def test_a_new_break_over_the_repeated_hour_keeps_the_time_that_passed(self):
        """The wall times of such a session can be read two ways: the measured minutes say which one it was."""
        place = self.place()
        with localtime.pinned(support.us_eastern()):                     # 01:00-02:00 happens twice on 1 Nov 2026
            for start, end, minutes, had, want in (
                    ("01:30", "02:30", 60, 0, 10),          # the second 01:30
                    ("00:30", "01:20", 110, 0, 60),         # the second 01:20
                    ("00:30", "01:20", 100, 10, 0),
                    ("00:30", "02:30", 180, 0, 15)):        # a whole night over it
                with self.subTest(start=start, end=end, had=had, want=want):
                    row = self.stored(place, day="2026-11-01", start=f"2026-11-01T{start}", end=f"2026-11-01T{end}",
                                      minutes=minutes, break_min=had)
                    out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", self.form(row, break_min=want))
                    self.assertEqual((out["minutes"], out["break_min"]), (minutes + had - want, want))

    def test_a_note_can_be_changed_on_imported_hours_longer_than_a_day(self):
        row = self.stored(self.place(), minutes=2000, break_min=20)
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", self.form(row, note="kept", day="2026-11-05"))
        self.assertEqual((out["note"], out["day"], out["minutes"], out["break_min"]), ("kept", "2026-11-05", 2000, 20))
        self.refused("PATCH", f"/api/work/sessions/{row['id']}", self.form(row, hours=30))

    def test_new_times_on_a_session_over_a_day_long_keep_its_end_date(self):
        """The form has no end date, so the stored one stays: no days are cut off."""
        place = self.place()
        row = self.stored(place, start="2026-11-02T09:00", end="2026-11-04T10:00", minutes=2940)
        path = f"/api/work/sessions/{row['id']}"
        out = self.ok("PATCH", path, self.form(row, start="08:00"))
        self.assertEqual((out["start"], out["end"], out["minutes"]), ("2026-11-02T08:00", "2026-11-04T10:00", 3000))
        out = self.ok("PATCH", path, self.form(out, end="07:00", day="2026-11-09"))
        self.assertEqual((out["start"], out["end"], out["minutes"]), ("2026-11-09T08:00", "2026-11-11T07:00", 2820))
        day_long = self.stored(place, start="2026-11-02T09:00", end="2026-11-03T09:00", minutes=1440)
        out = self.ok("PATCH", f"/api/work/sessions/{day_long['id']}", self.form(day_long, start="08:00"))
        self.assertEqual((out["end"], out["minutes"]), ("2026-11-03T09:00", 1500))

    def test_new_times_never_cut_more_than_a_day_of_minutes_unsaid(self):
        """Imported minutes need not fit their times: with no end date to keep, the edit is refused."""
        place = self.place()
        for times in ({"start": "2026-11-02T09:00", "end": "2026-11-02T17:00"}, {}):
            with self.subTest(times=times):
                row = self.stored(place, minutes=2000, **times)
                path = f"/api/work/sessions/{row['id']}"
                self.assertIn("33h 20m", self.refused("PATCH", path, self.form(row, start="10:00", end="12:00", hours=None)))
                self.assertEqual(next(s for s in self.sessions(place) if s["id"] == row["id"]), row)
                out = self.ok("PATCH", path, {"start": "", "end": "", "hours": 2})      # said outright: allowed
                self.assertEqual(out["minutes"], 120)

    def test_minutes_beyond_what_the_stored_times_hold_are_never_worked_out_again(self):
        place = self.place()
        for start, end, minutes, change in (
                ("2026-11-02T09:00", "2026-11-03T10:00", 3000, {"start": "08:00"}),        # a day long, and still short
                ("2026-11-02T09:00", "2026-11-02T17:00", 2000, {"break_min": 30})):
            with self.subTest(change=change):
                row = self.stored(place, start=start, end=end, minutes=minutes)
                self.refused("PATCH", f"/api/work/sessions/{row['id']}", self.form(row, **change))
                self.assertEqual(next(s for s in self.sessions(place) if s["id"] == row["id"]), row)

    def test_hours_only_survive_the_forms_two_decimals(self):
        place = self.place()
        for minutes in range(1, 121):
            row = self.stored(place, minutes=minutes)
            self.assertEqual(self.ok("PATCH", f"/api/work/sessions/{row['id']}", self.form(row))["minutes"], minutes)

    def test_editing_can_switch_between_times_and_hours(self):
        place = self.place()
        row = self.add(place)
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", {"start": "", "end": "", "hours": 1.25})
        self.assertEqual((out["start"], out["minutes"]), (None, 75))
        out = self.ok("PATCH", f"/api/work/sessions/{row['id']}", {"start": "08:00", "end": "09:00"})
        self.assertEqual((out["start"], out["minutes"]), ("2026-11-02T08:00", 60))

    def test_delete_and_undo_bring_back_the_same_record(self):
        place = self.place()
        row = self.add(place, note="keep me", break_min=15)
        gone = self.ok("DELETE", f"/api/work/sessions/{row['id']}")["session"]
        self.assertEqual(self.sessions(place), [])
        back = self.ok("POST", "/api/work/sessions/restore", gone)
        fields = ("day", "start", "end", "minutes", "break_min", "project", "note", "import_key")
        self.assertEqual([back[f] for f in fields], [row[f] for f in fields])


class TimerTests(Base):
    def setUp(self):
        super().setUp()
        self.workplace = self.place()

    def start(self, **kw):
        return self.ok("POST", "/api/work/timer/start", {"workplace_id": self.workplace["id"], "project": "Pump rig", **kw})

    def later(self, **kw):
        self.now += timedelta(**kw)

    def stop(self, **kw):
        return self.ok("POST", "/api/work/timer/stop", kw)

    def test_break_time_is_not_counted(self):
        self.start()
        self.later(minutes=60)
        self.assertTrue(self.ok("POST", "/api/work/timer/pause")["paused"])
        self.later(minutes=15)
        state = self.overview()["timer"]
        self.assertEqual((state["worked_sec"], state["break_sec"], state["paused"]), (3600, 900, True))
        self.ok("POST", "/api/work/timer/resume")
        self.later(minutes=30)
        row = self.stop(note="done")
        self.assertEqual((row["minutes"], row["break_min"], row["start"], row["end"], row["note"], row["project"]),
                         (90, 15, "2026-11-03T09:00", "2026-11-03T10:45", "done", "Pump rig"))
        self.assertIsNone(self.overview()["timer"])

    def test_only_one_timer(self):
        self.start()
        self.refused("POST", "/api/work/timer/start", {"workplace_id": self.workplace["id"]}, status=409)

    def test_it_survives_a_restart(self):
        self.start()
        self.later(hours=2)
        self.app = self.open_app()
        self.assertEqual(self.overview()["timer"]["worked_sec"], 7200)
        self.assertEqual(self.stop()["minutes"], 120)

    def test_forgot_to_stop_counts_only_the_breaks_before_the_end(self):
        self.start()                                                    # 09:00
        for minutes in (60, 10, 180, 30):                               # break 10:00-10:10 and 13:10-13:40
            self.later(minutes=minutes)
            state = self.overview()["timer"]
            self.ok("POST", "/api/work/timer/" + ("resume" if state["paused"] else "pause"))
        self.later(hours=5)
        row = self.stop(ended_at="2026-11-03T12:00")
        self.assertEqual((row["minutes"], row["break_min"], row["end"]), (170, 10, "2026-11-03T12:00"))

    def test_stopping_during_a_break_ends_where_the_break_began(self):
        self.start()
        self.later(minutes=45)
        self.ok("POST", "/api/work/timer/pause")
        self.later(hours=3)
        row = self.stop(ended_at="2026-11-03T11:00")
        self.assertEqual((row["minutes"], row["end"]), (45, "2026-11-03T09:45"))

    def test_a_bad_end_is_refused_and_the_timer_keeps_running(self):
        self.start()
        self.later(minutes=30)
        for ended_at in ("2026-11-03T08:00", "2026-11-03T09:00", "2026-11-03T12:00", "noonish"):
            with self.subTest(ended_at=ended_at):
                self.refused("POST", "/api/work/timer/stop", {"ended_at": ended_at})
        self.assertIsNotNone(self.overview()["timer"])
        self.assertEqual(self.sessions(self.workplace), [])

    def test_over_a_day_needs_the_real_end(self):
        self.start()
        self.later(hours=30)
        self.assertIn("24 hours", self.refused("POST", "/api/work/timer/stop", {}))
        self.assertEqual(self.stop(ended_at="2026-11-03T17:00")["minutes"], 480)

    def test_it_counts_on_the_day_it_started(self):
        self.now = datetime(2026, 11, 3, 23, 30)
        self.start()
        self.later(hours=2)
        row = self.stop()
        self.assertEqual((row["day"], row["end"], row["minutes"]), ("2026-11-03", "2026-11-04T01:30", 120))

    def test_real_time_passes_across_a_clock_change(self):
        zone = support.us_eastern()                                     # clocks go back at 02:00 on 1 Nov 2026
        with localtime.pinned(zone):
            self.now = datetime(2026, 11, 1, 0, 30)
            self.start()
            self.now = datetime(2026, 11, 1, 3, 30)                     # four real hours later
            self.assertEqual(self.stop()["minutes"], 240)

    def test_a_change_of_time_zone_does_not_change_the_time_worked(self):
        self.start()                                                    # 09:00 at UTC+3
        self.later(minutes=30)
        self.ok("POST", "/api/work/timer/pause")
        with localtime.pinned(localtime.FixedZone(0)):                  # then on to UTC
            self.now = datetime(2026, 11, 3, 6, 45)                     # 09:45 where it started
            state = self.overview()["timer"]
            self.assertEqual((state["worked_sec"], state["break_sec"]), (1800, 900))
            self.ok("POST", "/api/work/timer/resume")
            self.later(minutes=30)
            row = self.stop()
        self.assertEqual((row["day"], row["start"], row["end"], row["minutes"], row["break_min"]),
                         ("2026-11-03", "2026-11-03T06:00", "2026-11-03T07:15", 60, 15))

    def at_eastern(self, *utc):
        """Move to a UTC instant. The app's clock gives the wall time, which alone cannot tell the repeated hour."""
        self.real = datetime(*utc)
        self.now = localtime.from_utc(self.real)

    def test_the_repeated_hour_is_counted_once(self):
        us = support.us_eastern()                                       # 01:00-02:00 happens twice on 1 Nov 2026

        class Folded(support.RuleZone):
            def offset_from_local(self, wall):
                if wall.fold and self.end + self.std <= wall < self.end + self.dst:
                    return self.std
                return super().offset_from_local(wall)

        zone = Folded(-5, -4, us.start, us.end)
        with localtime.pinned(zone), mock.patch.object(localtime, "now_utc", lambda: self.real):
            for begun, over, minutes, times in (((6, 30), (7, 30), 60, ("01:30", "02:30")),      # second 01:30
                                                ((4, 30), (6, 20), 110, ("00:30", "01:20")),     # ends in the repeat
                                                ((5, 50), (6, 20), 30, (None, None))):           # would read backwards
                with self.subTest(begun=begun, over=over):
                    self.at_eastern(2026, 11, 1, *begun)
                    self.start()
                    self.at_eastern(2026, 11, 1, *over)
                    self.assertEqual(self.overview()["timer"]["worked_sec"], minutes * 60)
                    row = self.stop()
                    self.assertEqual((row["minutes"], row["start"] and row["start"][11:], row["end"] and row["end"][11:]),
                                     (minutes, *times))
            with self.subTest("an end time typed in, which cannot say which of the two it is"):
                self.at_eastern(2026, 11, 1, 6, 30)                     # the second 01:30
                self.start()
                self.at_eastern(2026, 11, 1, 8, 0)
                row = self.stop(ended_at="2026-11-01T01:50")
                self.assertEqual((row["start"], row["end"], row["minutes"]), ("2026-11-01T01:30", "2026-11-01T01:50", 20))

    def test_a_timer_started_by_version_1_1_0_still_runs(self):
        conn = self.app.connect()
        with conn:
            db.insert_row(conn, "work_timer", {"workplace_id": self.workplace["id"], "started_at": "2026-11-03T08:00:00",
                                               "breaks": [["2026-11-03T08:30:00", None]]}, NOW)
        conn.close()
        state = self.overview()["timer"]
        self.assertEqual((state["worked_sec"], state["break_sec"], state["started_at"]),
                         (1800, 1800, "2026-11-03T08:00:00"))
        self.ok("POST", "/api/work/timer/resume")
        self.later(minutes=30)
        row = self.stop(started_at="2026-11-03T08:00:00")
        self.assertEqual((row["start"], row["end"], row["minutes"], row["break_min"]),
                         ("2026-11-03T08:00", "2026-11-03T09:30", 60, 30))

    def test_a_change_of_time_zone_keeps_the_day_the_work_started(self):
        self.now = datetime(2026, 11, 3, 1, 0)                          # at UTC+3
        self.start()
        with localtime.pinned(localtime.FixedZone(0)):                  # there, it began the evening before
            self.now = datetime(2026, 11, 2, 23, 0)
            row = self.stop()
        self.assertEqual((row["day"], row["start"], row["end"], row["minutes"]), ("2026-11-03", None, None, 60))

    def test_discard_saves_nothing(self):
        self.start()
        self.later(hours=1)
        self.ok("DELETE", "/api/work/timer")
        self.assertIsNone(self.overview()["timer"])
        self.assertEqual(self.sessions(self.workplace), [])

    def test_nothing_to_act_on_without_a_timer(self):
        for path in ("pause", "resume", "stop"):
            self.refused("POST", f"/api/work/timer/{path}", {}, status=409)
        self.refused("POST", "/api/work/timer/start", {"workplace_id": 999}, status=404)

    def test_no_timer_at_an_archived_workplace(self):
        self.ok("PATCH", f"/api/work/workplaces/{self.workplace['id']}", {"archived": True})
        self.refused("POST", "/api/work/timer/start", {"workplace_id": self.workplace["id"]}, status=409)

    def test_two_stops_at_the_same_moment_save_one_session(self):
        self.start()
        self.later(hours=1)
        real, answers, threads = workhours._timer_row, [], []

        def slow(conn):
            timer = real(conn)
            if not threads:             # the first stop has read the timer: now the second one arrives
                threads.append(threading.Thread(target=lambda: answers.append(self.call("POST", "/api/work/timer/stop", {}))))
                threads[0].start()
                threads[0].join(0.5)
            return timer

        with mock.patch.object(workhours, "_timer_row", slow):
            answers.append(self.call("POST", "/api/work/timer/stop", {}))
            threads[0].join()
        self.assertEqual(sorted(status for status, _ in answers), [201, 409])
        self.assertEqual(len(self.sessions(self.workplace)), 1)

    def test_a_page_left_open_cannot_end_a_newer_timer(self):
        seen = self.start()["started_at"]
        self.later(hours=1)
        self.stop(started_at=seen)
        self.start(project="Paperwork")
        self.later(hours=1)
        error = self.refused("POST", "/api/work/timer/stop", {"started_at": seen, "note": "old"}, status=409)
        self.assertIn("another timer", error)
        self.refused("DELETE", f"/api/work/timer?started_at={quote(seen)}", status=409)
        self.assertEqual(self.overview()["timer"]["project"], "Paperwork")
        self.ok("DELETE", f"/api/work/timer?started_at={quote(self.overview()['timer']['started_at'])}")
        self.assertIsNone(self.overview()["timer"])
        self.ok("DELETE", f"/api/work/timer?started_at={quote(seen)}")         # already gone: nothing to refuse

    def test_every_way_to_say_archived_is_refused_while_the_timer_runs(self):
        self.start()
        for value in (True, 1, "1", "true", " TRUE "):
            with self.subTest(value=value):
                self.refused("PATCH", f"/api/work/workplaces/{self.workplace['id']}", {"archived": value}, status=409)
        self.assertEqual(self.overview()["workplaces"][0]["archived"], 0)
        self.ok("PATCH", f"/api/work/workplaces/{self.workplace['id']}", {"archived": False, "name": "Harbor"})

    def test_a_timer_stopped_at_once_says_why_nothing_is_saved(self):
        self.start()
        self.later(seconds=20)
        self.assertIn("less than a minute", self.refused("POST", "/api/work/timer/stop", {}))
        self.assertIsNotNone(self.overview()["timer"])

    def test_forgot_to_stop_during_a_break(self):
        """09:00 start, break 10:00-10:10, second break from 11:00 and never resumed."""
        for ended_at, minutes, brk, end in (("2026-11-03T15:00", 110, 10, "11:00"), ("2026-11-03T10:30", 80, 10, "10:30"),
                                            ("2026-11-03T10:05", 60, 5, "10:05"), (None, 110, 10, "11:00")):
            with self.subTest(ended_at=ended_at):
                self.now = NOW
                self.start()
                for wait, path in ((60, "pause"), (10, "resume"), (50, "pause")):
                    self.later(minutes=wait)
                    self.ok("POST", f"/api/work/timer/{path}")
                self.later(hours=30)
                row = self.stop(ended_at=ended_at)
                self.assertEqual((row["minutes"], row["break_min"], row["end"][11:]), (minutes, brk, end))


class ImportTests(Base):
    BACKUP = {
        "profile": {"projects": ["Pump rig", "Field visits"], "rate": 20, "active": None},
        "entries": [
            {"id": "a", "start": "2026-10-04T06:00:00.123Z", "end": "2026-10-04T09:00:00.456Z", "mins": 150,
             "project": "Pump rig", "note": "first", "breakMins": 30},
            {"start": "2026-10-05T09:00:00.000Z", "end": "2026-10-05T09:00:00.000Z", "mins": 120,
             "project": "Paperwork", "note": "", "noTimes": True},
            {"start": "2026-10-05T09:00:00.000Z", "end": "2026-10-05T09:00:00.000Z", "mins": 120,
             "project": "Paperwork", "note": "", "noTimes": True},
        ],
    }

    def load(self, place, backup=None):
        return self.ok("POST", f"/api/work/workplaces/{place['id']}/import", self.BACKUP if backup is None else backup)

    def test_hours_projects_and_rate_come_across(self):
        place = self.place(projects=["pump rig"])
        out = self.load(place)
        self.assertEqual((out["added"], out["skipped"], out["minutes"]), (3, 0, 390))
        first = self.sessions(place)[0]
        self.assertEqual((first["day"], first["start"], first["end"], first["minutes"], first["break_min"], first["note"]),
                         ("2026-10-04", "2026-10-04T09:00", "2026-10-04T12:00", 150, 30, "first"))
        self.assertEqual([s["start"] for s in self.sessions(place)][1:], [None, None])
        saved = self.overview()["workplaces"][0]
        self.assertEqual((saved["projects"], saved["rate"], saved["minutes"]),
                         (["pump rig", "Field visits", "Paperwork"], 20.0, 390))

    def test_twice_adds_nothing(self):
        place = self.place()
        self.load(place)
        out = self.load(place)
        self.assertEqual((out["added"], out["skipped"]), (0, 3))
        self.assertEqual(len(self.sessions(place)), 3)

    def test_an_undone_delete_is_still_known_to_the_next_import(self):
        place = self.place()
        self.load(place)
        row = self.sessions(place)[0]
        gone = self.ok("DELETE", f"/api/work/sessions/{row['id']}")["session"]
        self.ok("POST", "/api/work/sessions/restore", gone)
        self.assertEqual(self.load(place)["added"], 0)

    def test_a_deleted_session_stays_deleted_when_the_backup_is_read_again(self):
        place = self.place()
        self.load(place)
        twin = self.sessions(place)[1]                                  # one of two equal entries
        self.ok("DELETE", f"/api/work/sessions/{twin['id']}")
        self.app = self.open_app()                                      # remembered in the data file
        out = self.load(place)
        self.assertEqual((out["added"], out["skipped"], out["deleted"], out["minutes"]), (0, 2, 1, 0))
        self.assertEqual(len(self.sessions(place)), 2)

    def test_undo_forgets_that_it_was_deleted(self):
        place = self.place()
        self.load(place)
        row = self.sessions(place)[0]
        gone = self.ok("DELETE", f"/api/work/sessions/{row['id']}")["session"]
        self.ok("POST", "/api/work/sessions/restore", gone)
        out = self.load(place)
        self.assertEqual((out["skipped"], out["deleted"]), (3, 0))

    def test_removing_a_workplace_leaves_nothing_that_blocks_a_later_import(self):
        place, other = self.place(), self.place(name="Reef Desk")
        for where in (place, other):
            self.load(where)
            self.ok("DELETE", f"/api/work/sessions/{self.sessions(where)[0]['id']}")
        self.ok("DELETE", f"/api/work/workplaces/{other['id']}?force=1")
        again = self.place(name="Reef Desk")
        self.assertEqual(again["id"], other["id"])                      # the number is given out again
        self.assertEqual(self.load(again)["added"], 3)
        self.assertEqual(self.load(place)["deleted"], 1)                # the other workplace still remembers

    def test_a_newer_backup_adds_only_what_is_new(self):
        place = self.place()
        self.load(place)
        newer = {"entries": self.BACKUP["entries"] + [self.BACKUP["entries"][1]]}
        self.assertEqual(self.load(place, newer)["added"], 1)

    def test_a_rate_already_set_stays(self):
        place = self.place(rate=9)
        self.load(place)
        self.assertEqual(self.overview()["workplaces"][0]["rate"], 9.0)

    def test_a_bad_file_changes_nothing(self):
        place = self.place()
        good = self.BACKUP["entries"][0]
        for bad in ({}, {"entries": "no"}, {"entries": [good, {"mins": 5}]}, {"entries": [good, {**good, "mins": -1}]},
                    {"entries": [good, {**good, "start": "soon"}]}, {"entries": [good, {**good, "mins": "lots"}]},
                    {"entries": [good, 7]}):
            with self.subTest(bad=bad):
                self.refused("POST", f"/api/work/workplaces/{place['id']}/import", bad)
        self.assertEqual(self.sessions(place), [])
        self.assertEqual(self.overview()["workplaces"][0]["projects"], ["Pump rig", "Paperwork"])

    def test_it_says_when_the_file_still_had_a_timer_running(self):
        place = self.place()
        out = self.load(place, {"profile": {"active": {"start": "2026-10-04T06:00:00Z"}}, "entries": []})
        self.assertIn("timer", out["warning"])

    def test_the_marks_on_imported_sessions_never_change(self):
        """Version 1.1.0 stored these. Another way to work them out would add every session again."""
        place = self.place()
        self.load(place)
        conn = self.app.connect()
        self.addCleanup(conn.close)
        self.assertEqual([r[0] for r in conn.execute("SELECT import_key FROM work_sessions ORDER BY id")], [
            "ae5f382764f8e2832ff583dc9bff9ac0-1", "1b57f5b85e04b97676adebdbd96f2efb-1",
            "1b57f5b85e04b97676adebdbd96f2efb-2"])

    def entry(self, **kw):
        return {"start": "2026-10-04T06:00:00.000Z", "end": "2026-10-04T08:00:00.000Z", "mins": 120,
                "project": "Pump rig", "note": "", **kw}

    def test_a_rate_too_small_to_keep_does_not_stop_the_import(self):
        for rate in (0.001, 0, -4, "20", True, 1e300, None):
            with self.subTest(rate=rate):
                place = self.place()
                self.assertEqual(self.load(place, {"profile": {"rate": rate}, "entries": [self.entry()]})["added"], 1)
                self.assertIsNone(next(w for w in self.overview()["workplaces"] if w["id"] == place["id"])["rate"])

    def test_a_session_over_the_repeated_hour_is_not_an_end_before_the_start(self):
        with localtime.pinned(support.us_eastern()):          # 01:50 summer time to 01:20 winter time: 30 minutes
            place = self.place()
            out = self.load(place, {"entries": [self.entry(start="2026-11-01T05:50:00Z", end="2026-11-01T06:20:00Z", mins=30)]})
            self.assertEqual((out["added"], out["warning"]), (1, ""))
            row = self.sessions(place)[0]
            self.assertEqual((row["day"], row["start"], row["end"], row["minutes"]), ("2026-11-01", None, None, 30))

    def test_hours_without_the_no_times_mark_are_still_only_hours(self):
        place = self.place()
        self.load(place, {"entries": [self.entry(end="2026-10-04T06:00:00.000Z")]})
        row = self.sessions(place)[0]
        self.assertEqual((row["start"], row["end"], row["minutes"]), (None, None, 120))

    def test_a_project_keeps_the_spelling_of_the_workplace(self):
        place = self.place(projects=["pump rig"])
        self.load(place, {"entries": [self.entry(), self.entry(project="Crane"), self.entry(project="CRANE")]})
        self.assertEqual(sorted(s["project"] for s in self.sessions(place)), ["Crane", "Crane", "pump rig"])
        self.assertEqual(self.overview()["workplaces"][0]["projects"], ["pump rig", "Crane"])

    def test_minutes_that_do_not_fit_the_times_are_kept_and_said(self):
        place = self.place()
        backup = {"entries": [self.entry(), self.entry(mins=121), self.entry(mins=90, breakMins=30), self.entry(mins=600),
                              self.entry(mins=45, noTimes=True)]}
        out = self.load(place, backup)
        self.assertEqual((out["added"], out["minutes"]), (5, 976))
        self.assertIn("1 session has minutes", out["warning"])
        self.assertEqual(self.load(place, backup)["warning"], "")

    def test_a_note_too_long_to_keep_whole_is_said(self):
        place = self.place()
        out = self.load(place, {"entries": [self.entry(note="x" * 501), self.entry(note="y" * 500)]})
        self.assertIn("1 note was cut", out["warning"])

    def test_half_a_character_does_not_stop_the_import(self):
        place = self.place()
        raw = json.dumps({"entries": [self.entry(note="cut \ud83d", project="P\ud83d")]}).encode()
        response = self.raw("POST", f"/api/work/workplaces/{place['id']}/import", raw)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(self.sessions(place)[0]["note"], "cut ?")

    def test_a_refusal_names_the_entry_and_what_is_wrong(self):
        place = self.place()
        path = f"/api/work/workplaces/{place['id']}/import"
        for change, words in (({"start": "soon"}, "date"), ({"start": None}, "date"), ({"start": "2026-02-30T06:00:00Z"}, "date"),
                              ({"start": 1760000000000}, "date"), ({"start": "0001-01-01T00:00:00Z"}, "date"),
                              ({"end": ""}, "date"), ({"end": "2026-10-04T05:00:00Z"}, "ends before"),
                              ({"mins": -1}, "minutes"), ({"mins": 10081}, "minutes"), ({"mins": "120"}, "minutes"),
                              ({"mins": None}, "minutes"), ({"mins": True}, "minutes"), ({"mins": float("nan")}, "minutes"),
                              ({"breakMins": -5}, "break"), ({"breakMins": "x"}, "break")):
            with self.subTest(change=change):
                error = self.refused("POST", path, {"entries": [self.entry(), self.entry(**change)]})
                self.assertIn("Entry 2", error)
                self.assertIn(words, error)
        self.assertEqual(self.sessions(place), [])

    def test_a_failure_halfway_leaves_nothing_behind(self):
        place = self.place()
        real, calls = db.insert_row, []

        def failing(conn, name, *args, **kw):
            calls.append(name)
            if len(calls) == 3:
                raise sqlite3.OperationalError("disk I/O error")
            return real(conn, name, *args, **kw)

        with mock.patch.object(db, "insert_row", failing):
            self.assertEqual(self.call("POST", f"/api/work/workplaces/{place['id']}/import", self.BACKUP)[0], 500)
        self.assertEqual(self.sessions(place), [])
        self.assertEqual(self.overview()["workplaces"][0]["projects"], ["Pump rig", "Paperwork"])
        self.assertEqual(self.load(place)["added"], 3)

    def test_the_most_entries_one_file_may_hold(self):
        place = self.place()
        entries = [self.entry()] * 50
        with mock.patch.object(workhours, "MAX_IMPORT_ENTRIES", 50):       # the real limit takes seconds
            self.assertEqual(self.load(place, {"entries": entries})["added"], 50)
            self.assertEqual(self.load(place, {"entries": entries})["added"], 0)
            error = self.refused("POST", f"/api/work/workplaces/{place['id']}/import", {"entries": entries + [self.entry()]})
        self.assertIn("51 entries", error)


class CsvTests(Base):
    def test_one_line_per_session_oldest_first(self):
        place = self.place(name="Harbor Lab")
        self.add(place, day="2026-11-03", hours=1, note="=SUM(A1)")
        self.add(place, day="2026-11-02", break_min=10, note='said "stop", left')
        response = self.raw("GET", f"/api/work/workplaces/{place['id']}/export.csv")
        self.assertEqual(response.status, 200)
        self.assertIn("harbor-lab", response.headers["Content-Disposition"])
        self.assertTrue(response.body.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(response.body.decode("utf-8-sig").split("\r\n"), [
            "Date,Start,End,Project,Note,Break minutes,Minutes worked,Hours worked",
            '2026-11-02,09:00,12:00,Pump rig,"said ""stop"", left",10,170,2.8333',
            "2026-11-03,,,Pump rig,'=SUM(A1),0,60,1.0000",
            ""])

    def test_any_text_comes_back_whole_and_never_as_a_formula(self):
        place = self.place(name="\u0645\u062e\u062a\u0628\u0631")
        notes = ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "  =1", "a,b;\"c\"", "one\ntwo\r\nthree\rfour", "\u0645\u0644\u0627\u062d\u0638\u0629\u060c \u0637\u0648\u064a\u0644\u0629",
                 "5-3", "'quoted"]
        for note in notes:
            self.add(place, hours=1, note=note, project="=P")
        response = self.raw("GET", f"/api/work/workplaces/{place['id']}/export.csv")
        self.assertIn(f'filename="work-hours-{place["id"]}.csv"', response.headers["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(response.body.decode("utf-8-sig"), newline="")))[1:]
        self.assertEqual([r[4] for r in rows], [("'" if n.strip()[0] in "=+-@" else "") + n.strip() for n in notes])
        self.assertEqual({(r[3], len(r)) for r in rows}, {("'=P", 8)})


if __name__ == "__main__":
    unittest.main()
