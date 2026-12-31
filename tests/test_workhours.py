"""Work hours: workplaces, sessions, the running timer, importing a backup and the CSV file."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app import api, dataops, db, localtime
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
            '2026-11-02,09:00,12:00,Pump rig,"said ""stop"", left",10,170,2.83',
            "2026-11-03,,,Pump rig,'=SUM(A1),0,60,1.00",
            ""])


if __name__ == "__main__":
    unittest.main()
