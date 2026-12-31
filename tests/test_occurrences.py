"""One day of a weekly block (V3-IDEAS 9): the table, expand_events, the engine following it, the three ops,
resolve_occurrence and the API routes. The parser phrases are in tests/test_assistant_rules_life.py."""

import sqlite3
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from app import actions, api, db, engine, icsio
from app import recurrence as rc
from tests import fixture_seed
from tests.support import NOW as SUPPORT_NOW, mk_course, mk_data, mk_event, mk_settings
from tests.test_actions import ActionCase
from tests.test_api import CLOCK, ApiCase


def exc(event_id, day, action="skip", new_start=None, new_end=None, note=""):
    return {"id": 1, "event_id": event_id, "date": day, "action": action, "new_start": new_start,
            "new_end": new_end, "note": note, "created_at": "2026-10-16T10:00", "updated_at": "2026-10-16T10:00"}


def weekly(eid=1, exceptions=None, **kw):
    """A lecture on Sunday and Tuesday 10:00-10:50, required, in course 1."""
    base = dict(course_id=1, kind="lecture", required=1, start="2026-10-11T10:00", end="2026-10-11T10:50",
                recurrence="weekly", days_of_week=[0, 2], title="SW 614 Lecture")
    base.update(kw)
    event = mk_event(eid, **base)
    event["exceptions"] = {d: x for d, x in (exceptions or {}).items()}
    return event


def expand(event, first, last, **kw):
    return rc.expand_events([event], rc.parse_date(first), rc.parse_date(last), "2026-12-31", **kw)


# --------------------------------------------------------------------------
# Migration 5
# --------------------------------------------------------------------------

def v4_database(conn):
    """A database exactly as version 4 left it, with data in it."""
    for fn in (db._migration_1, db._migration_2, db._migration_3, db._migration_4):
        fn(conn)
    conn.execute("PRAGMA user_version = 4")
    conn.commit()
    with conn:
        fixture_seed.seed(conn, datetime(2026, 10, 17, 10, 0))
        course = conn.execute("SELECT id FROM courses WHERE code = 'SW 612'").fetchone()[0]
        db.insert_row(conn, "events", {"title": "SW 612 Lecture", "course_id": course, "kind": "lecture",
                                       "start": "2026-10-11T10:00", "end": "2026-10-11T10:50",
                                       "recurrence": "weekly", "days_of_week": [0, 2]}, SUPPORT_NOW)
        db.set_meta(conn, "note", "kept")


def dump(conn, names):
    # settings rows that migration 10 rewrites on purpose (see tests/test_career_club.py) are left out
    skip = " WHERE key NOT IN ('career', 'weekly_targets')"
    return {n: [tuple(r) for r in conn.execute(f"SELECT * FROM {n}{skip if n == 'settings' else ''} ORDER BY 1, 2")]
            for n in names}


class MigrationFiveTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def tables(self):
        return sorted(r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))

    def test_upgrading_a_v4_database_keeps_every_row(self):
        v4_database(self.conn)
        old = self.tables()
        old_sql = {r[0]: r[1] for r in self.conn.execute("SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        before = dump(self.conn, old)
        self.assertEqual(db.get_user_version(self.conn), 4)
        self.assertNotIn("event_exceptions", old)

        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)

        self.assertEqual(db.get_user_version(self.conn), db.SCHEMA_VERSION)
        self.assertEqual(dump(self.conn, old), before)
        new_sql = {r[0]: r[1] for r in self.conn.execute("SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        for name, sql in old_sql.items():
            self.assertEqual(new_sql[name], sql, name)
        self.assertEqual(self.tables(), sorted(old + ["event_exceptions", "notifications", "runway", "export_keys", "workplaces", "work_sessions", "work_timer"]))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM event_exceptions").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(db.get_meta(self.conn, "note"), "kept")
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)                       # and again changes nothing
        self.assertEqual(dump(self.conn, old), before)

    def test_columns_unique_and_cascade(self):
        db.migrate(self.conn)
        cols = {r[1]: (r[2], r[3]) for r in self.conn.execute("PRAGMA table_info(event_exceptions)")}
        self.assertEqual(set(cols), {"id", "event_id", "date", "action", "new_start", "new_end", "note",
                                     "created_at", "updated_at"})
        self.assertEqual(cols["event_id"][1], 1)
        event = db.insert_row(self.conn, "events", {"title": "Lab", "start": "2026-10-11T10:00", "end": "2026-10-11T11:00",
                                                    "recurrence": "weekly", "days_of_week": [0]}, SUPPORT_NOW)
        insert = ("INSERT INTO event_exceptions (event_id, date, action, created_at, updated_at) "
                  "VALUES (?, ?, ?, 'x', 'x')")
        self.conn.execute(insert, (event["id"], "2026-10-18", "skip"))
        with self.assertRaises(sqlite3.IntegrityError):                  # one change per event and day
            self.conn.execute(insert, (event["id"], "2026-10-18", "skip"))
        with self.assertRaises(sqlite3.IntegrityError):                  # only skip or move
            self.conn.execute(insert, (event["id"], "2026-10-25", "cancel"))
        with self.assertRaises(sqlite3.IntegrityError):                  # the event must exist
            self.conn.execute(insert, (999, "2026-10-25", "skip"))
        db.delete_row(self.conn, "events", event["id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM event_exceptions").fetchone()[0], 0)

    def test_load_data_carries_them_on_the_events(self):
        db.migrate(self.conn)
        event = db.insert_row(self.conn, "events", {"title": "Lab", "start": "2026-10-11T10:00", "end": "2026-10-11T11:00",
                                                    "recurrence": "weekly", "days_of_week": [0]}, SUPPORT_NOW)
        other = db.insert_row(self.conn, "events", {"title": "Job", "start": "2026-10-11T10:00", "end": "2026-10-11T11:00"},
                              SUPPORT_NOW)
        self.conn.execute("INSERT INTO event_exceptions (event_id, date, action, created_at, updated_at) "
                          "VALUES (?, '2026-10-18', 'skip', 'x', 'x')", (event["id"],))
        by_id = {e["id"]: e for e in db.load_data(self.conn)["events"]}
        self.assertEqual(list(by_id[event["id"]]["exceptions"]), ["2026-10-18"])
        self.assertEqual(by_id[other["id"]]["exceptions"], {})
        self.assertNotIn("exceptions", db.require_row(self.conn, "events", event["id"]))   # CRUD rows stay as they were

    def test_startup_backs_up_a_v4_file_then_upgrades_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "compass.db"
            conn = db.connect(path)
            v4_database(conn)
            conn.close()
            app = api.App(path, clock=lambda: CLOCK, backups_dir=Path(tmp) / "backups")
            info = app.startup()
            self.assertEqual(info["schema_version"], db.SCHEMA_VERSION)
            versions = []
            for copy in sorted((Path(tmp) / "backups").glob("*.db")):
                c = sqlite3.connect(str(copy))
                try:
                    versions.append(c.execute("PRAGMA user_version").fetchone()[0])
                finally:
                    c.close()
            self.assertEqual(sorted(versions), [4, db.SCHEMA_VERSION])
            conn = db.connect(path)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0], 9)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
            finally:
                conn.close()


# --------------------------------------------------------------------------
# expand_events
# --------------------------------------------------------------------------

class ExpandTests(unittest.TestCase):
    def test_no_exceptions_changes_nothing(self):
        occs = expand(weekly(), "2026-10-18", "2026-10-25")
        self.assertEqual([o["date"] for o in occs], ["2026-10-18", "2026-10-20", "2026-10-25"])
        self.assertTrue(all(o["moved"] == 0 and o["skipped"] == 0 for o in occs))
        self.assertNotIn("exceptions", occs[0])

    def test_a_skipped_day_disappears(self):
        event = weekly(exceptions={"2026-10-20": exc(1, "2026-10-20")})
        self.assertEqual([o["date"] for o in expand(event, "2026-10-18", "2026-10-25")], ["2026-10-18", "2026-10-25"])

    def test_a_skipped_day_can_be_kept_as_a_ghost(self):
        event = weekly(exceptions={"2026-10-20": exc(1, "2026-10-20", note="away")})
        ghosts = expand(event, "2026-10-20", "2026-10-20", include_skipped=True)
        self.assertEqual(len(ghosts), 1)
        self.assertEqual((ghosts[0]["skipped"], ghosts[0]["moved"], ghosts[0]["start"], ghosts[0]["key"]),
                         (1, 0, "2026-10-20T10:00", "event:1:2026-10-20"))
        self.assertEqual(ghosts[0]["exception_note"], "away")

    def test_a_day_moved_to_another_time(self):
        event = weekly(exceptions={"2026-10-20": exc(1, "2026-10-20", "move", "2026-10-20T17:00", "2026-10-20T17:50")})
        moved = expand(event, "2026-10-20", "2026-10-20")[0]
        self.assertEqual((moved["start"], moved["end"], moved["moved"], moved["skipped"]),
                         ("2026-10-20T17:00", "2026-10-20T17:50", 1, 0))
        self.assertEqual((moved["original_start"], moved["original_end"]), ("2026-10-20T10:00", "2026-10-20T10:50"))
        self.assertEqual((moved["date"], moved["key"]), ("2026-10-20", "event:1:2026-10-20"))

    def test_a_day_moved_to_another_day(self):
        event = weekly(exceptions={"2026-10-20": exc(1, "2026-10-20", "move", "2026-10-22T09:00", "2026-10-22T09:50")})
        self.assertEqual(expand(event, "2026-10-20", "2026-10-20"), [])             # gone from its own day
        found = expand(event, "2026-10-22", "2026-10-22")                           # a window with only the new day
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["start"], found[0]["date"], found[0]["key"]),
                         ("2026-10-22T09:00", "2026-10-20", "event:1:2026-10-20"))   # key and date stay the original's
        self.assertEqual([o["start"] for o in expand(event, "2026-10-18", "2026-10-25")],
                         ["2026-10-18T10:00", "2026-10-22T09:00", "2026-10-25T10:00"])

    def test_a_restore_is_just_no_row(self):
        event = weekly(exceptions={})
        self.assertEqual(len(expand(event, "2026-10-20", "2026-10-20")), 1)

    def test_an_exception_on_a_day_that_is_not_an_occurrence_is_ignored(self):
        event = weekly(exceptions={"2026-10-21": exc(1, "2026-10-21", "move", "2026-10-21T17:00", "2026-10-21T18:00"),
                                   "2026-10-04": exc(1, "2026-10-04")})            # a Wednesday, and before the series began
        self.assertEqual([o["date"] for o in expand(event, "2026-10-01", "2026-10-25")],
                         ["2026-10-11", "2026-10-13", "2026-10-18", "2026-10-20", "2026-10-25"])

    def test_an_unreadable_move_is_ignored(self):
        event = weekly(exceptions={"2026-10-20": exc(1, "2026-10-20", "move", "nonsense", None)})
        self.assertEqual(expand(event, "2026-10-20", "2026-10-20")[0]["start"], "2026-10-20T10:00")

    def test_exceptions_can_come_from_an_argument(self):
        event = weekly()
        found = expand(event, "2026-10-18", "2026-10-25", exceptions={1: {"2026-10-18": exc(1, "2026-10-18")}})
        self.assertEqual([o["date"] for o in found], ["2026-10-20", "2026-10-25"])

    def test_a_one_off_event_ignores_exceptions(self):
        event = mk_event(2, start="2026-10-20T10:00", end="2026-10-20T11:00")
        event["exceptions"] = {"2026-10-20": exc(2, "2026-10-20")}
        self.assertEqual(len(expand(event, "2026-10-20", "2026-10-20")), 1)

    def test_find_occurrence_follows_a_move_to_another_day(self):
        event = weekly(exceptions={"2026-10-20": exc(1, "2026-10-20", "move", "2026-10-23T09:00", "2026-10-23T09:50"),
                                   "2026-10-25": exc(1, "2026-10-25")})
        moved = rc.find_occurrence(event, "2026-10-20")
        self.assertEqual((moved["start"], moved["moved"]), ("2026-10-23T09:00", 1))
        self.assertIsNone(rc.find_occurrence(event, "2026-10-25"))
        self.assertEqual(rc.find_occurrence(event, "2026-10-25", include_skipped=True)["skipped"], 1)
        self.assertIsNone(rc.find_occurrence(event, "2026-10-21"))                  # not an occurrence at all


# --------------------------------------------------------------------------
# The engine follows
# --------------------------------------------------------------------------

DAY = date(2026, 10, 18)            # Sunday


def engine_data(*events, **kw):
    return mk_data(courses=[mk_course(1, "SW 614", absence_limit=6)], events=list(events), **kw)


class EngineFollowsTests(unittest.TestCase):
    def free(self, data, day=DAY):
        return engine.day_capacity(day, data)[0]

    def test_free_time_grows_when_a_class_is_skipped_and_follows_a_move(self):
        plain = engine_data(weekly())
        skipped = engine_data(weekly(exceptions={"2026-10-18": exc(1, "2026-10-18")}))
        moved = engine_data(weekly(exceptions={"2026-10-18": exc(1, "2026-10-18", "move", "2026-10-19T10:00", "2026-10-19T10:50")}))
        self.assertGreater(self.free(skipped), self.free(plain))
        self.assertEqual(self.free(skipped), self.free(moved))
        self.assertLess(self.free(engine_data(weekly(exceptions={"2026-10-18": exc(1, "2026-10-18", "move", "2026-10-19T10:00", "2026-10-19T10:50")})),
                                  date(2026, 10, 19)),
                        self.free(engine_data(weekly(exceptions={"2026-10-18": exc(1, "2026-10-18")})), date(2026, 10, 19)))

    def test_today_lists_a_skipped_class_as_skipped_and_keeps_it_out_of_the_minimum_day(self):
        data = engine_data(weekly(exceptions={"2026-10-18": exc(1, "2026-10-18")}))
        payload = engine.suggest_day(DAY, SUPPORT_NOW, data)
        fixed = payload["fixed"]
        self.assertEqual([(o["skipped"], o["attendance"]) for o in fixed], [(1, None)])
        self.assertEqual(payload["mvd"]["classes"], [])
        plain = engine.suggest_day(DAY, SUPPORT_NOW, engine_data(weekly()))
        self.assertEqual(len(plain["mvd"]["classes"]), 1)
        self.assertGreater(payload["free_min"], plain["free_min"])

    def test_today_shows_a_class_moved_in_from_another_day(self):
        data = engine_data(weekly(exceptions={"2026-10-20": exc(1, "2026-10-20", "move", "2026-10-18T16:00", "2026-10-18T16:50")}))
        today = engine.suggest_day(DAY, SUPPORT_NOW, data)["fixed"]
        self.assertEqual(sorted((o["start"], o["moved"]) for o in today), [("2026-10-18T10:00", 0), ("2026-10-18T16:00", 1)])
        tuesday = engine.suggest_day(date(2026, 10, 20), SUPPORT_NOW, data)["fixed"]
        self.assertEqual(tuesday, [])

    def test_a_skipped_class_cannot_count_as_an_absence_but_a_moved_one_still_does(self):
        absent = [{"event_id": 1, "date": "2026-10-18", "status": "absent"},
                  {"event_id": 1, "date": "2026-10-20", "status": "absent"}]
        course = mk_course(1, "SW 614", absence_limit=6, absences_baseline=1)
        plain = weekly()
        self.assertEqual(engine.absence_count(course, [plain], absent, "2026-12-31"), 3)
        skipped = weekly(exceptions={"2026-10-18": exc(1, "2026-10-18")})
        self.assertEqual(engine.absence_count(course, [skipped], absent, "2026-12-31"), 2)
        moved = weekly(exceptions={"2026-10-20": exc(1, "2026-10-20", "move", "2026-10-23T09:00", "2026-10-23T09:50")})
        self.assertEqual(engine.absence_count(course, [moved], absent, "2026-12-31"), 3)     # the key stays the original day
        self.assertTrue(engine.is_occurrence(moved, "2026-10-20", "2026-12-31"))
        self.assertFalse(engine.is_occurrence(skipped, "2026-10-18", "2026-12-31"))

    def test_reminders_skip_a_skipped_class_and_keep_a_moved_one_stable(self):
        now = datetime(2026, 10, 18, 6, 0)
        base = engine.reminders(now, 48, engine_data(weekly(), settings=mk_settings()))
        keys = {r["key"].rsplit(":", 1)[0] for r in base}
        self.assertIn("event:1:2026-10-18", keys)
        skipped = engine.reminders(now, 48, engine_data(weekly(exceptions={"2026-10-18": exc(1, "2026-10-18")})))
        self.assertNotIn("event:1:2026-10-18", {r["key"].rsplit(":", 1)[0] for r in skipped})
        moved = engine.reminders(now, 48, engine_data(
            weekly(exceptions={"2026-10-18": exc(1, "2026-10-18", "move", "2026-10-18T16:00", "2026-10-18T16:50")})))
        rows = [r for r in moved if r["key"].startswith("event:1:2026-10-18")]
        self.assertTrue(rows)
        self.assertEqual({r["due"] for r in rows}, {"2026-10-18T16:00"})

    def test_the_calendar_marks_ghosts_and_moves(self):
        data = engine_data(weekly(exceptions={
            "2026-10-18": exc(1, "2026-10-18"),
            "2026-10-20": exc(1, "2026-10-20", "move", "2026-10-21T09:00", "2026-10-21T09:50")}))
        items = engine.calendar_items(date(2026, 10, 18), date(2026, 10, 25), data, SUPPORT_NOW)
        events = {i["key"]: i for i in items if i["source"] == "event"}
        ghost, moved, normal = events["event:1:2026-10-18"], events["event:1:2026-10-20"], events["event:1:2026-10-25"]
        self.assertEqual((ghost["skipped"], ghost["moved"], ghost["date"], ghost["recurring"]), (1, 0, "2026-10-18", 1))
        self.assertEqual((moved["moved"], moved["start"], moved["original_start"]),
                         (1, "2026-10-21T09:00", "2026-10-20T10:00"))
        self.assertEqual((normal["skipped"], normal["moved"], normal["original_start"]), (0, 0, None))

    def test_the_ics_export_follows(self):
        data = engine_data(weekly(exceptions={
            "2026-10-18": exc(1, "2026-10-18"),
            "2026-10-20": exc(1, "2026-10-20", "move", "2026-10-21T09:00", "2026-10-21T09:50")}))
        text = icsio.export_ics(data, SUPPORT_NOW, "all")
        self.assertNotIn("compass-event-1-20261018@", text)
        self.assertIn("compass-event-1-20261020@", text)                # the uid keeps the original day
        self.assertIn("20261021T060000Z", text)
        self.assertNotIn("20261020T070000Z", text)


# --------------------------------------------------------------------------
# The ops
# --------------------------------------------------------------------------

class OccurrenceCase(ActionCase):
    """SW 610 lecture, required, Monday and Wednesday 10:00-10:50 (Mon 19 Oct and Wed 21 Oct are ahead)."""

    def setUp(self):
        super().setUp()
        self.lecture = self.weekly_class(required=1)

    def ev(self, event=None):
        return self.target("event", event or self.lecture)

    def target(self, source, row):
        return {"source": source, "id": row["id"]}

    def exceptions(self, event=None):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM event_exceptions WHERE event_id = ? ORDER BY date", ((event or self.lecture)["id"],))]

    def occurrences(self, first="2026-10-19", last="2026-10-26", **kw):
        events = db.with_exceptions(self.conn, db.select_rows(self.conn, "events"))
        return rc.expand_events(events, rc.parse_date(first), rc.parse_date(last), "2026-12-31", **kw)


class SkipTests(OccurrenceCase):
    def test_validate_summary_and_the_absence_note(self):
        result = self.good("skip_occurrence", target=self.ev(), date="2026-10-19")
        self.assertEqual(result["summary"], "Skip SW 610 Lecture, Mon 19 Oct")
        self.assertEqual(result["notes"], ["This counts as an absence in Moodle; Compass only changes your plan."])
        self.assertTrue(result["checked"])
        self.assertEqual(result["normalized"], {"target": self.ev(), "date": "2026-10-19"})
        self.assertEqual(self.check("skip_occurrence", **result["normalized"])["normalized"], result["normalized"])

    def test_no_absence_note_for_an_optional_block(self):
        job = self.insert("events", title="Weekend job", kind="work", start="2026-10-17T16:00", end="2026-10-17T20:00",
                          recurrence="weekly", days_of_week=[6])
        result = self.good("skip_occurrence", target=self.ev(job), date="2026-10-24")
        self.assertEqual(result["notes"], [])
        self.assertEqual(result["summary"], "Skip Weekend job, Sat 24 Oct")

    def test_event_id_works_instead_of_target(self):
        self.good("skip_occurrence", event_id=self.lecture["id"], date="2026-10-19")

    def test_apply_and_undo(self):
        log = self.propose(("skip_occurrence", {"target": self.ev(), "date": "2026-10-19"}))
        applied = self.apply(log)
        self.assertEqual(applied["applied"][0]["ref"]["table"], "event_exceptions")
        self.assertEqual([(r["date"], r["action"]) for r in self.exceptions()], [("2026-10-19", "skip")])
        self.assertEqual([o["date"] for o in self.occurrences(last="2026-10-25")], ["2026-10-21"])
        self.assertEqual(self.row("events", self.lecture["id"])["days_of_week"], [1, 3])      # the series is untouched
        result = self.undo(log)
        self.assertEqual(result["kept"], [])
        self.assertEqual(self.exceptions(), [])
        self.assertEqual([o["date"] for o in self.occurrences(last="2026-10-25")], ["2026-10-19", "2026-10-21"])

    def test_already_skipped_starts_unchecked(self):
        self.apply_one("skip_occurrence", target=self.ev(), date="2026-10-19")
        result = self.good("skip_occurrence", target=self.ev(), date="2026-10-19")
        self.assertFalse(result["checked"])
        self.assertIn("Already skipped.", result["warnings"])

    def test_skipping_a_moved_day_replaces_the_move_and_undo_brings_it_back(self):
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")
        moved = self.exceptions()[0]
        log = self.propose(("skip_occurrence", {"target": self.ev(), "date": "2026-10-19"}))
        self.assertIn("This replaces the change you made to that day.", self.good(
            "skip_occurrence", target=self.ev(), date="2026-10-19")["notes"])
        self.apply(log)
        self.assertEqual(self.exceptions()[0]["action"], "skip")
        self.undo(log)
        back = self.exceptions()
        self.assertEqual((len(back), back[0]["action"], back[0]["new_start"]), (1, "move", "2026-10-19T17:00"))
        self.assertEqual(back[0]["id"], moved["id"])

    def test_errors(self):
        self.bad("skip_occurrence", "doesn't happen on Tue 20 Oct", target=self.ev(), date="2026-10-20")
        self.bad("skip_occurrence", "date: is required", target=self.ev())
        self.bad("skip_occurrence", "target: is required", date="2026-10-19")
        one_off = self.insert("events", title="Workshop", start="2026-10-20T10:00", end="2026-10-20T11:00")
        self.bad("skip_occurrence", "does not repeat every week", target=self.ev(one_off), date="2026-10-20")
        self.bad("skip_occurrence", "no event with id", target=self.ev({"id": 999}), date="2026-10-19")
        self.conn.execute("UPDATE courses SET archived = 1 WHERE id = ?", (self.sw610["id"],))
        self.bad("skip_occurrence", "archived", target=self.ev(), date="2026-10-19")

    def test_a_past_day_is_a_warning(self):
        result = self.good("skip_occurrence", target=self.ev(), date="2026-10-14")
        self.assertIn("Wed 14 Oct is in the past.", result["warnings"])

    def test_undo_keeps_a_row_that_changed_after(self):
        log = self.propose(("skip_occurrence", {"target": self.ev(), "date": "2026-10-19"}))
        self.apply(log)
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")      # a later change
        result = self.undo(log)
        self.assertEqual([k["reason"] for k in result["kept"]],
                         ["SW 610 Lecture on Mon 19 Oct was edited after this, so it was left as it is."])
        self.assertEqual(self.exceptions()[0]["action"], "move")

    def test_undo_when_the_event_was_deleted(self):
        log = self.propose(("skip_occurrence", {"target": self.ev(), "date": "2026-10-19"}))
        self.apply(log)
        db.delete_row(self.conn, "events", self.lecture["id"])
        self.assertEqual(self.count("event_exceptions"), 0)                  # the cascade took them
        result = self.undo(log)
        self.assertIn("was deleted", result["kept"][0]["reason"])

    def test_attendance_on_a_skipped_day_is_refused(self):
        self.apply_one("skip_occurrence", target=self.ev(), date="2026-10-19")
        result = self.bad("mark_attendance", "is skipped on Mon 19 Oct", target=self.ev(), date="2026-10-19",
                          status="absent")
        self.assertFalse(result["ok"])
        self.good("mark_attendance", target=self.ev(), date="2026-10-21", status="absent")


class MoveTests(OccurrenceCase):
    def test_a_new_time_keeps_the_length(self):
        result = self.good("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")
        self.assertEqual(result["summary"], "Move SW 610 Lecture, Mon 19 Oct, to Mon 19 Oct 17:00-17:50")
        self.assertEqual(result["normalized"], {"target": self.ev(), "date": "2026-10-19", "time": "17:00"})
        self.assertEqual(self.check("move_occurrence", **result["normalized"])["normalized"], result["normalized"])
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")
        moved = self.occurrences("2026-10-19", "2026-10-19")[0]
        self.assertEqual((moved["start"], moved["end"], moved["moved"]), ("2026-10-19T17:00", "2026-10-19T17:50", 1))

    def test_both_ends(self):
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00", end_time="19:00")
        moved = self.occurrences("2026-10-19", "2026-10-19")[0]
        self.assertEqual((moved["start"], moved["end"]), ("2026-10-19T17:00", "2026-10-19T19:00"))
        self.bad("move_occurrence", "end_time: must be after the start", target=self.ev(), date="2026-10-19",
                 time="17:00", end_time="16:00")

    def test_another_day_with_the_same_time(self):
        result = self.good("move_occurrence", target=self.ev(), date="2026-10-19", new_date="2026-10-20")
        self.assertEqual(result["normalized"]["new_date"], "2026-10-20")
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", new_date="2026-10-20")
        self.assertEqual(self.occurrences("2026-10-20", "2026-10-20")[0]["start"], "2026-10-20T10:00")
        self.assertEqual([o["start"][:10] for o in self.occurrences("2026-10-19", "2026-10-21")],
                         ["2026-10-20", "2026-10-21"])

    def test_another_day_and_time(self):
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", new_date="2026-10-22", time="09:00",
                       end_time="10:30")
        found = self.occurrences("2026-10-22", "2026-10-22")
        self.assertEqual((found[0]["start"], found[0]["end"], found[0]["date"]),
                         ("2026-10-22T09:00", "2026-10-22T10:30", "2026-10-19"))

    def test_a_prayer_relative_time(self):
        result = self.good("move_occurrence", target=self.ev(), date="2026-10-19", time_ref="after_isha")
        self.assertEqual(result["normalized"]["time_ref"], "after_isha")
        self.assertTrue(any("after Isha" in n for n in result["notes"]))
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time_ref="after_isha")
        self.assertGreater(self.exceptions()[0]["new_start"][11:16], "18:00")

    def test_a_time_or_a_new_day_is_needed(self):
        self.bad("move_occurrence", "time: is required", target=self.ev(), date="2026-10-19")

    def test_no_change_starts_unchecked(self):
        result = self.good("move_occurrence", target=self.ev(), date="2026-10-19", time="10:00")
        self.assertFalse(result["checked"])
        self.assertIn("Already at that time.", result["warnings"])

    def test_warns_about_another_fixed_event(self):
        self.insert("events", title="Team meeting", start="2026-10-19T16:30", end="2026-10-19T17:30")
        result = self.good("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")
        self.assertEqual(result["warnings"], ["Overlaps Team meeting (16:30-17:30)."])
        self.assertTrue(result["checked"])                                    # a warning, not a block
        self.good("move_occurrence", target=self.ev(), date="2026-10-19", time="18:00")

    def test_a_skipped_event_does_not_clash(self):
        other = self.weekly_class(self.sw612, title="SW 612 Lecture", start="2026-10-12T17:00", end="2026-10-12T18:00")
        self.apply_one("skip_occurrence", target=self.ev(other), date="2026-10-19")
        self.assertEqual(self.good("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")["warnings"], [])

    def test_warns_about_a_prayer_block(self):
        db.set_settings(self.conn, {"prayer_blocks": True})
        asr = engine.prayer_blocks(date(2026, 10, 19), db.get_settings(self.conn))
        asr = next(b for b in asr if b["name"] == "Asr")
        start = rc.parse_dt(asr["start"])
        result = self.good("move_occurrence", target=self.ev(), date="2026-10-19", time=f"{start:%H:%M}")
        self.assertTrue(any(w.startswith("Overlaps Asr") for w in result["warnings"]), result["warnings"])

    def test_moving_again_replaces_and_undo_goes_back_one_step(self):
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")
        log = self.propose(("move_occurrence", {"target": self.ev(), "date": "2026-10-19", "time": "18:00"}))
        self.apply(log)
        self.assertEqual(self.exceptions()[0]["new_start"], "2026-10-19T18:00")
        self.assertEqual(self.count("event_exceptions"), 1)
        self.undo(log)
        self.assertEqual(self.exceptions()[0]["new_start"], "2026-10-19T17:00")

    def test_a_moved_class_keeps_its_original_length_when_moved_again(self):
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00", end_time="19:00")
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="12:00")
        moved = self.occurrences("2026-10-19", "2026-10-19")[0]
        self.assertEqual((moved["start"], moved["end"]), ("2026-10-19T12:00", "2026-10-19T12:50"))       # the series length

    def test_undo_and_errors(self):
        log = self.propose(("move_occurrence", {"target": self.ev(), "date": "2026-10-19", "time": "17:00"}))
        self.apply(log)
        self.undo(log)
        self.assertEqual(self.exceptions(), [])
        self.bad("move_occurrence", "doesn't happen on", target=self.ev(), date="2026-10-20", time="17:00")
        self.bad("move_occurrence", "time:", target=self.ev(), date="2026-10-19", time="five")
        self.bad("move_occurrence", "new_date", target=self.ev(), date="2026-10-19", new_date="not a date", time="10:00")

    def test_the_series_end_date_is_respected(self):
        capped = self.weekly_class(self.sw612, title="SW 612 Lecture", repeat_until="2026-10-21")
        self.bad("move_occurrence", "doesn't happen on", target=self.ev(capped), date="2026-10-26", time="10:00")


class RestoreTests(OccurrenceCase):
    def test_restore_a_skipped_day(self):
        self.apply_one("skip_occurrence", target=self.ev(), date="2026-10-19")
        result = self.good("restore_occurrence", target=self.ev(), date="2026-10-19")
        self.assertEqual(result["summary"], "Put SW 610 Lecture back on Mon 19 Oct")
        log = self.propose(("restore_occurrence", {"target": self.ev(), "date": "2026-10-19"}))
        self.apply(log)
        self.assertEqual(self.exceptions(), [])
        self.assertEqual(len(self.occurrences("2026-10-19", "2026-10-19")), 1)
        self.undo(log)
        self.assertEqual([r["action"] for r in self.exceptions()], ["skip"])
        self.assertEqual(self.occurrences("2026-10-19", "2026-10-19"), [])

    def test_restore_a_moved_day(self):
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", new_date="2026-10-22", time="09:00")
        self.apply_one("restore_occurrence", target=self.ev(), date="2026-10-19")
        self.assertEqual(self.occurrences("2026-10-19", "2026-10-19")[0]["start"], "2026-10-19T10:00")
        self.assertEqual(self.occurrences("2026-10-22", "2026-10-22"), [])

    def test_nothing_to_restore(self):
        self.bad("restore_occurrence", "already as usual", target=self.ev(), date="2026-10-19")

    def test_undo_is_kept_when_the_day_was_changed_again(self):
        self.apply_one("skip_occurrence", target=self.ev(), date="2026-10-19")
        log = self.propose(("restore_occurrence", {"target": self.ev(), "date": "2026-10-19"}))
        self.apply(log)
        self.apply_one("move_occurrence", target=self.ev(), date="2026-10-19", time="17:00")
        self.assertIn("edited after this", self.undo(log)["kept"][0]["reason"])

    def test_one_proposal_can_do_several_days_in_one_transaction(self):
        log = self.propose(("skip_occurrence", {"target": self.ev(), "date": "2026-10-19"}),
                           ("skip_occurrence", {"target": self.ev(), "date": "2026-10-21"}),
                           ("restore_occurrence", {"target": self.ev(), "date": "2026-10-26"}))
        with self.assertRaises(db.ValidationError):                         # the last one has nothing to restore
            self.apply(log, total=3)
        self.assertEqual(self.exceptions(), [])


class ResolveTests(OccurrenceCase):
    def setUp(self):
        super().setUp()
        self.sw612_lab_course = self.insert("courses", code="SW 612 L", title="Hydraulics Lab", kind="lab")
        self.lab = self.insert("events", title="SW 612 Lab", course_id=self.sw612_lab_course["id"], kind="lab", required=1,
                               start="2026-10-12T13:00", end="2026-10-12T14:50", recurrence="weekly",
                               days_of_week=[1])
        self.ra = self.insert("events", title="Lab hours", kind="work", start="2026-10-12T15:00", end="2026-10-12T18:00",
                              recurrence="weekly", days_of_week=[1, 4])
        self.job = self.insert("events", title="Weekend job", kind="work", start="2026-10-17T16:00",
                               end="2026-10-17T20:00", recurrence="weekly", days_of_week=[6])
        self.history = self.insert("events", title="History lecture (with travel)", kind="event",
                                   start="2026-10-14T18:30", end="2026-10-14T23:30", recurrence="weekly", days_of_week=[3])
        self.sw612_lecture = self.weekly_class(self.sw612, title="SW 612 Lecture", start="2026-10-12T12:00",
                                               end="2026-10-12T12:50", days_of_week=[1, 3])

    def resolve(self, words, day, action="skip", **kw):
        return actions.resolve_occurrence(self.conn, self.now, words, day, action, **kw)

    def test_lab_means_the_ra_lab_when_no_course_is_named(self):
        found = self.resolve("lab", "2026-10-19")
        self.assertEqual((found["op"], found["event_id"]), ("skip_occurrence", self.ra["id"]))
        self.assertEqual(found["fields"], {"target": {"source": "event", "id": self.ra["id"]}, "date": "2026-10-19"})
        self.assertEqual(found["label"], "Lab hours")

    def test_lab_with_a_course_is_the_course_lab(self):
        found = self.resolve("sw 612 lab", "2026-10-19")
        self.assertEqual(found["event_id"], self.lab["id"])
        self.assertEqual(found["label"], "SW 612 Lab")

    def test_lab_falls_back_to_the_course_lab_when_the_ra_lab_is_not_that_day(self):
        self.conn.execute("UPDATE events SET days_of_week = '[4]' WHERE id = ?", (self.ra["id"],))
        self.assertEqual(self.resolve("lab", "2026-10-19")["event_id"], self.lab["id"])
        self.assertEqual(self.resolve("lab", "2026-10-22")["event_id"], self.ra["id"])

    def test_job_and_work(self):
        for words in ("job", "work", "the job", "my weekend job", "shift"):
            self.assertEqual(self.resolve(words, "2026-10-24")["event_id"], self.job["id"], words)

    def test_lab_work_is_not_the_job(self):
        self.assertEqual(self.resolve("lab work", "2026-10-19")["event_id"], self.ra["id"])

    def test_lecture_with_a_course(self):
        found = self.resolve("sw 610 lecture", "2026-10-19")
        self.assertEqual(found["event_id"], self.lecture["id"])
        self.assertEqual(self.resolve("sw 612 class", "2026-10-21")["event_id"], self.sw612_lecture["id"])

    def test_history_lecture(self):
        found = self.resolve("history lecture", "2026-10-21")
        self.assertEqual(found["event_id"], self.history["id"])
        self.assertEqual(self.resolve("the history lecture", "2026-10-21")["event_id"], self.history["id"])

    def test_two_lectures_ask(self):
        found = self.resolve("lecture", "2026-10-19")
        self.assertIsNone(found["op"])
        self.assertEqual({c["event_id"] for c in found["candidates"]}, {self.lecture["id"], self.sw612_lecture["id"]})
        self.assertEqual(found["candidates"][0]["time"], "10:00-10:50")

    def test_an_event_id_picks_one(self):
        found = self.resolve("lecture", "2026-10-19", event_id=self.sw612_lecture["id"])
        self.assertEqual(found["event_id"], self.sw612_lecture["id"])

    def test_nothing_matches(self):
        found = self.resolve("job", "2026-10-19")
        self.assertEqual(found["reply"], "I don't see a weekly job on Mon 19 Oct.")
        self.assertIsNone(found["op"])
        self.assertEqual(self.resolve("lab", "2026-10-20")["reply"], "I don't see a weekly lab on Tue 20 Oct.")

    def test_filler_words_are_ignored(self):
        self.assertEqual(self.resolve("my lab please", "2026-10-19")["event_id"], self.ra["id"])
        self.assertEqual(self.resolve("going to the lab", "2026-10-19")["event_id"], self.ra["id"])

    def test_move_fields(self):
        found = self.resolve("lab", "2026-10-19", "move", new_time="17:00", new_end="19:00", new_date="2026-10-20")
        self.assertEqual(found["op"], "move_occurrence")
        self.assertEqual(found["fields"], {"target": {"source": "event", "id": self.ra["id"]}, "date": "2026-10-19",
                                           "new_date": "2026-10-20", "time": "17:00", "end_time": "19:00"})
        self.assertTrue(self.check(found["op"], **found["fields"])["ok"])
        ref = self.resolve("lab", "2026-10-19", "move", new_time="after_isha")
        self.assertEqual(ref["fields"]["time_ref"], "after_isha")
        self.assertNotIn("time", ref["fields"])

    def test_restore_needs_a_changed_day(self):
        self.assertIn("skipped or moved", self.resolve("lab", "2026-10-19", "restore")["reply"])
        self.apply_one("skip_occurrence", target=self.ev(self.ra), date="2026-10-19")
        found = self.resolve("lab", "2026-10-19", "restore")
        self.assertEqual((found["op"], found["event_id"]), ("restore_occurrence", self.ra["id"]))

    def test_skip_twice_says_so(self):
        self.apply_one("skip_occurrence", target=self.ev(self.ra), date="2026-10-19")
        self.apply_one("skip_occurrence", target=self.ev(self.job), date="2026-10-24")
        self.assertEqual(self.resolve("job", "2026-10-24")["reply"], "That's already skipped on Sat 24 Oct.")

    def test_a_bad_action(self):
        with self.assertRaises(db.ValidationError):
            self.resolve("lab", "2026-10-19", "cancel")


# --------------------------------------------------------------------------
# The API
# --------------------------------------------------------------------------

class OccurrenceApiCase(ApiCase):
    """CLOCK is Sunday 18 Oct 2026 09:00."""

    def ok(self, result, status=200):
        got, body, _ = result
        self.assertEqual(got, status, body)
        return body

    def weekly_event(self, **kw):
        base = {"title": "SW 610 Lecture", "kind": "lecture", "required": 1, "start": "2026-10-11T10:00",
                "end": "2026-10-11T10:50", "recurrence": "weekly", "days_of_week": [0, 2]}
        return self.ok(self.post("/api/events", {**base, **kw}), 201)

    def occurrences(self, event, first="2026-10-18", last="2026-10-25"):
        items = self.ok(self.get(f"/api/calendar?from={first}&to={last}"))
        return [i for i in items if i["source"] == "event" and i["ref_id"] == event["id"]]


class OccurrenceRouteTests(OccurrenceApiCase):
    def test_skip_then_restore_and_undo_through_the_shared_log(self):
        event = self.weekly_event()
        base = f"/api/events/{event['id']}/occurrences/2026-10-20"
        done = self.ok(self.post(base, {"action": "skip"}))
        self.assertEqual(done["summary"], "Skip SW 610 Lecture, Tue 20 Oct")
        self.assertTrue(done["undo_available"])
        self.assertIn("This counts as an absence in Moodle; Compass only changes your plan.", done["notes"])
        keyed = {i["key"]: i for i in self.occurrences(event)}
        self.assertEqual(keyed[f"event:{event['id']}:2026-10-20"]["skipped"], 1)
        self.assertEqual(keyed[f"event:{event['id']}:2026-10-18"]["skipped"], 0)
        today = self.ok(self.get("/api/today?date=2026-10-20"))
        self.assertEqual([(o["event_id"], o["skipped"]) for o in today["fixed"] if o["event_id"] == event["id"]],
                         [(event["id"], 1)])
        # undo through the assistant route
        undone = self.ok(self.post(f"/api/assistant/undo/{done['log_id']}"))
        self.assertEqual(len(undone["undone"]), 1)
        self.assertEqual({i["skipped"] for i in self.occurrences(event)}, {0})
        # restore with DELETE
        self.ok(self.post(base, {"action": "skip"}))
        back = self.ok(self.request("DELETE", base))
        self.assertEqual(back["summary"], "Put SW 610 Lecture back on Tue 20 Oct")
        self.assertEqual({i["skipped"] for i in self.occurrences(event)}, {0})
        log = self.ok(self.get("/api/assistant/log"))
        self.assertEqual(log[0]["applied"][0]["op"], "restore_occurrence")

    def test_move_to_another_time_and_day(self):
        event = self.weekly_event()
        base = f"/api/events/{event['id']}/occurrences/2026-10-20"
        done = self.ok(self.post(base, {"action": "move", "start": "2026-10-21T17:00", "end": "2026-10-21T18:30"}))
        self.assertEqual(done["summary"], "Move SW 610 Lecture, Tue 20 Oct, to Wed 21 Oct 17:00-18:30")
        moved = [i for i in self.occurrences(event) if i["moved"]][0]
        self.assertEqual((moved["start"], moved["end"], moved["key"], moved["original_start"]),
                         ("2026-10-21T17:00", "2026-10-21T18:30", f"event:{event['id']}:2026-10-20", "2026-10-20T10:00"))
        self.ok(self.post(f"/api/assistant/undo/{done['log_id']}"))
        self.assertEqual({i["moved"] for i in self.occurrences(event)}, {0})
        again = self.ok(self.post(base, {"action": "move", "start": "2026-10-20T17:00"}))        # same length kept
        self.assertIn("17:00-17:50", again["summary"])

    def test_attendance_follows(self):
        event = self.weekly_event()
        self.ok(self.post(f"/api/events/{event['id']}/occurrences/2026-10-20", {"action": "skip"}))
        status, body, _ = self.request("PUT", "/api/attendance", {"event_id": event["id"], "date": "2026-10-20",
                                                                  "status": "absent"})
        self.assertEqual(status, 400)
        self.assertIn("skipped", body["error"])
        self.ok(self.request("PUT", "/api/attendance", {"event_id": event["id"], "date": "2026-10-18",
                                                        "status": "absent"}))

    def test_a_moved_class_still_takes_attendance_on_its_original_date(self):
        event = self.weekly_event()
        self.ok(self.post(f"/api/events/{event['id']}/occurrences/2026-10-20",
                          {"action": "move", "start": "2026-10-23T09:00"}))
        self.ok(self.request("PUT", "/api/attendance", {"event_id": event["id"], "date": "2026-10-20",
                                                        "status": "present"}))

    def test_errors(self):
        event = self.weekly_event()
        base = f"/api/events/{event['id']}/occurrences/2026-10-20"
        self.assertEqual(self.post(base, {"action": "dance"})[0], 400)
        self.assertEqual(self.post(base, {})[0], 400)
        self.assertEqual(self.post(base, {"action": "skip", "colour": "red"})[0], 400)
        self.assertEqual(self.post(base, {"action": "move"})[0], 400)
        self.assertEqual(self.post(base, {"action": "move", "start": "soon"})[0], 400)
        self.assertEqual(self.post(base, {"action": "move", "start": "2026-10-21T10:00", "end": "2026-10-22T10:00"})[0], 400)
        self.assertEqual(self.post(f"/api/events/{event['id']}/occurrences/2026-10-21", {"action": "skip"})[0], 400)
        self.assertEqual(self.post(f"/api/events/{event['id']}/occurrences/2026-13-45", {"action": "skip"})[0], 400)
        self.assertEqual(self.post(f"/api/events/99999/occurrences/2026-10-20", {"action": "skip"})[0], 404)
        self.assertEqual(self.request("DELETE", base)[0], 400)                      # nothing to restore
        one_off = self.ok(self.post("/api/events", {"title": "Workshop", "start": "2026-10-20T10:00",
                                                    "end": "2026-10-20T11:00"}), 201)
        status, body, _ = self.post(f"/api/events/{one_off['id']}/occurrences/2026-10-20", {"action": "skip"})
        self.assertEqual(status, 400)
        self.assertIn("does not repeat", body["error"])
        self.assertEqual(self.request("GET", base)[0], 405)

    def test_needs_the_compass_header(self):
        event = self.weekly_event()
        base = f"/api/events/{event['id']}/occurrences/2026-10-20"
        self.assertEqual(self.request("POST", base, {"action": "skip"}, write_header=False)[0], 403)
        self.assertEqual(self.request("DELETE", base, write_header=False)[0], 403)
        self.assertEqual(self.occurrences(event)[1]["skipped"], 0)

    def test_deleting_the_event_takes_its_changes_along(self):
        event = self.weekly_event()
        self.ok(self.post(f"/api/events/{event['id']}/occurrences/2026-10-20", {"action": "skip"}))
        self.ok(self.request("DELETE", f"/api/events/{event['id']}"))
        conn = self.app.connect()
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM event_exceptions WHERE event_id = ?",
                                          (event["id"],)).fetchone()[0], 0)
        finally:
            conn.close()

    def test_the_series_edit_is_separate(self):
        event = self.weekly_event()
        self.ok(self.post(f"/api/events/{event['id']}/occurrences/2026-10-20", {"action": "skip"}))
        changed = self.ok(self.request("PATCH", f"/api/events/{event['id']}", {"title": "SW 610 Lecture (new room)"}))
        self.assertNotIn("exceptions", changed)
        self.assertEqual(self.occurrences(event)[1]["skipped"], 1)                   # the skip survives a series edit
        self.assertEqual(self.ok(self.get(f"/api/events/{event['id']}"))["days_of_week"], [0, 2])

    def test_reminders_and_export_follow(self):
        event = self.weekly_event(title="Skipped course lecture", start="2026-10-11T22:00", end="2026-10-11T22:50")
        before = self.ok(self.get("/api/reminders?hours=48"))
        self.assertTrue(any(r["key"].startswith(f"event:{event['id']}:2026-10-18") for r in before))
        self.ok(self.post(f"/api/events/{event['id']}/occurrences/2026-10-18", {"action": "skip"}))
        after = self.ok(self.get("/api/reminders?hours=48"))
        self.assertFalse(any(r["key"].startswith(f"event:{event['id']}:2026-10-18") for r in after))
        status, text, _ = self.get("/api/export.ics?scope=all")
        self.assertEqual(status, 200)
        text = text.decode("utf-8") if isinstance(text, bytes) else text
        conn = self.app.connect()
        self.addCleanup(conn.close)
        key = db.export_keys(conn)["event"][event["id"]]
        self.assertNotIn(f"compass-event-{key}-20261018@", text)
        self.assertIn(f"compass-event-{key}-20261020@", text)


if __name__ == "__main__":
    unittest.main()
