"""The week_start setting: 0 = Sunday, 1 = Monday."""

import sqlite3
import unittest
from datetime import date, datetime

from app import db, engine, when
from app import recurrence as rc
from tests.support import mk_settings
from tests.test_api import ApiCase


class WeekStartHelperTests(unittest.TestCase):
    def test_recurrence_week_start(self):
        self.assertEqual(rc.week_start(date(2026, 10, 21)), date(2026, 10, 18))        # default Sunday
        self.assertEqual(rc.week_start(date(2026, 10, 21), 1), date(2026, 10, 19))
        self.assertEqual(rc.week_start(date(2026, 10, 18), 1), date(2026, 10, 12))     # a Sunday ends a Monday week
        self.assertEqual(rc.week_start(date(2026, 10, 19), 1), date(2026, 10, 19))

    def test_week_start_of(self):
        self.assertEqual(engine.week_start_of({"week_start": 1}), 1)
        self.assertEqual(engine.week_start_of({"week_start": 0}), 0)
        self.assertEqual(engine.week_start_of({}), 1)                                  # new-install default

    def test_next_week_follows_the_setting(self):
        now = datetime(2026, 10, 16, 22, 0)     # a Friday
        for ws, expected in ((0, "2026-10-18"), (1, "2026-10-19")):
            found = when.parse_phrase("next week", now, mk_settings(week_start=ws))["dates"][0]
            self.assertEqual(found["date"], expected)
        found = when.parse_phrase("Monday next week", now, mk_settings(week_start=1))["dates"][0]
        self.assertEqual(found["date"], "2026-10-19")
        found = when.parse_phrase("Sunday next week", now, mk_settings(week_start=1))["dates"][0]
        self.assertEqual(found["date"], "2026-10-25")

    def test_nudges_start_on_the_fourth_day_of_the_week(self):
        data = {"settings": mk_settings(week_start=1), "tasks": [], "focus_sessions": [], "courses": [], "events": [],
                "assessments": [], "day_plans": {}, "decisions": [], "people": []}
        # Wednesday of a Monday week is the third day: no nudge yet, whatever the targets say.
        self.assertEqual(engine.weekly_nudges(data, datetime(2026, 10, 21, 10, 0)), {})


class SettingValidationTests(unittest.TestCase):
    def test_validator(self):
        v = db.SETTING_VALIDATORS["week_start"]
        self.assertEqual((v(0), v(1)), (0, 1))
        for bad in (2, -1, "1", True, 1.0, None):
            with self.assertRaises(db.ValidationError):
                v(bad)


class MigrationTests(unittest.TestCase):
    def test_fresh_database_gets_monday_from_the_seed(self):
        conn = db.connect(":memory:")
        db.migrate(conn)
        self.assertIsNone(conn.execute("SELECT 1 FROM settings WHERE key='week_start'").fetchone())
        self.assertEqual(db.get_settings(conn)["week_start"], 1)

    def test_existing_database_keeps_sunday(self):
        conn = db.connect(":memory:")
        for version, fn in db.MIGRATIONS[:10]:
            fn(conn)
        conn.execute("PRAGMA user_version = 10")
        db.write_setting(conn, "buffer_min", 10)       # an install that has stored settings
        conn.commit()
        db.migrate(conn)
        self.assertEqual(db.get_settings(conn)["week_start"], 0)

    def test_stored_choice_is_never_overwritten(self):
        conn = db.connect(":memory:")
        for version, fn in db.MIGRATIONS[:10]:
            fn(conn)
        conn.execute("PRAGMA user_version = 10")
        db.write_setting(conn, "week_start", 1)
        conn.commit()
        db.migrate(conn)
        self.assertEqual(db.get_settings(conn)["week_start"], 1)


class ReviewWeekApiTests(ApiCase):
    def test_review_week_must_be_the_configured_start_day(self):
        self.ok(self.patch("/api/settings", {"week_start": 1}))
        self.rejects(self.get("/api/reviews/2026-10-18"), 400, "Monday")
        self.assertEqual(self.ok(self.get("/api/reviews/2026-10-19"))["week_start"], "2026-10-19")
        self.assertEqual(self.ok(self.get("/api/stats/week?start=2026-10-21"))["week_start"], "2026-10-19")
        self.ok(self.patch("/api/settings", {"week_start": 0}))
        self.rejects(self.get("/api/reviews/2026-10-19"), 400, "Sunday")
        self.rejects(self.patch("/api/settings", {"week_start": 3}), 400, "week_start")


if __name__ == "__main__":
    unittest.main()
