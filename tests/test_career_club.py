"""Generic career and club settings: migration 10 and the validators."""

import json
import unittest
from datetime import datetime

from app import actions, db, engine
from app.db import ValidationError
from tests.support import mk_data, mk_settings, mk_task

OLD_CAREER = {
    "iso": {"status": "self_paced", "price_sar": 4000, "provider": "Example Training Co",
            "live_dates": ["2026-11-15", "2026-11-16"], "live_time": ["18:00", "21:00"],
            "decide_by": "2026-11-08", "notes": "n", "task_ids": [3, 4]},
    "ccna": {"minutes_per_week": 40},
}


def old_database(career=OLD_CAREER, targets=None):
    conn = db.connect(":memory:")
    for version, fn in db.MIGRATIONS:
        if version <= 9:
            fn(conn)
    conn.execute("PRAGMA user_version = 9")
    if career is not None:
        db.write_setting(conn, "career", career)
    db.write_setting(conn, "weekly_targets", targets or {
        "academic_blocks": [5, 8], "ccna_sessions": [1, 2], "iso_sessions": [0, 2], "planning_min": 15})
    conn.commit()
    return conn


class MigrationTenTests(unittest.TestCase):
    def test_old_career_and_targets_are_converted(self):
        conn = old_database()
        self.addCleanup(conn.close)
        self.assertEqual(db.migrate(conn), db.SCHEMA_VERSION)
        s = db.get_settings(conn)
        goal, = s["career"]["goals"]
        self.assertEqual((goal["name"], goal["provider"], goal["cost"], goal["currency"], goal["status"], goal["self_paced"]),
                         ("ISO 27001 Lead Implementer", "Example Training Co", 4000, "SAR", "registered", True))
        self.assertEqual((goal["decide_by"], goal["live_dates"], goal["task_ids"]),
                         ("2026-11-08", ["2026-11-15", "2026-11-16"], [3, 4]))
        self.assertEqual(s["career"]["habit"], {"name": "CCNA", "minutes_per_week": 40})
        self.assertEqual(s["weekly_targets"], {"academic_blocks": [5, 8], "planning_min": 15, "skill_sessions": [1, 2]})

    def test_running_it_twice_changes_nothing(self):
        conn = old_database()
        self.addCleanup(conn.close)
        db.migrate(conn)
        once = db.get_settings(conn)
        db._migration_10(conn)
        self.assertEqual(db.get_settings(conn), once)

    def test_existing_skill_target_wins_and_missing_career_stays_default(self):
        conn = old_database(career=None, targets={"ccna_sessions": [1, 1], "skill_sessions": [2, 3]})
        self.addCleanup(conn.close)
        db.migrate(conn)
        s = db.get_settings(conn)
        self.assertEqual(s["weekly_targets"], {"skill_sessions": [2, 3]})
        self.assertEqual(s["career"], db.DEFAULT_CAREER)

    def test_unusable_stored_career_falls_back_to_the_default(self):
        conn = old_database(career={"iso": {"status": "considering", "live_dates": ["not a date"]}})
        self.addCleanup(conn.close)
        db.migrate(conn)
        self.assertEqual(db.get_settings(conn)["career"], db.DEFAULT_CAREER)


def database_with_the_old_club_name():
    """A version 12 database holding the club category under its old name, including an applied proposal."""
    old = db.OLD_CLUB_NAME
    conn = db.connect(":memory:")
    db.migrate(conn)
    now = datetime(2026, 10, 16, 10, 0)
    with conn:
        log_id = actions.create_proposal(conn, now, "tell", "x",
                                         [{"op": "add_task", "fields": {"title": "Print posters", "category": "club"}}])
        applied = actions.apply_proposal(conn, now, log_id, [{"key": "1", "checked": True}])
        db.insert_row(conn, "events", {"title": "Fair", "category": "club", "start": "2026-10-22T10:00",
                                       "end": "2026-10-22T11:00"}, now)
        db.insert_row(conn, "tasks", {"title": f"About {old}", "category": "personal"}, now)
        db.write_setting(conn, "weekly_targets", {"academic_blocks": [5, 8], f"{old}_blocks": [2, 3]})
        db.write_setting(conn, "onboarding", {"items": [{"key": "club_people", "link": f"#/{old}", "done": True}]})
        for table in ("tasks", "events"):
            conn.execute(f"UPDATE {table} SET category = ? WHERE category = 'club'", (old,))
        for column in ("proposal", "applied", "undo"):
            conn.execute(f"UPDATE assistant_log SET {column} = replace({column}, '\"club\"', ?)", (f'"{old}"',))
    conn.execute("PRAGMA user_version = 12")
    conn.commit()
    return conn, applied


class ClubRenameMigrationTests(unittest.TestCase):
    def setUp(self):
        self.conn, self.applied = database_with_the_old_club_name()
        self.addCleanup(self.conn.close)
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)

    def test_rows_and_the_weekly_target_are_renamed(self):
        self.assertEqual({t["title"]: t["category"] for t in db.select_rows(self.conn, "tasks")},
                         {"Print posters": "club", f"About {db.OLD_CLUB_NAME}": "personal"})     # typed text stays
        self.assertEqual([e["category"] for e in db.select_rows(self.conn, "events")], ["club"])
        self.assertEqual(db.get_settings(self.conn)["weekly_targets"], {"academic_blocks": [5, 8], "club_blocks": [2, 3]})

    def test_the_stored_checklist_link_follows_the_route(self):
        item, = db.get_settings(self.conn)["onboarding"]["items"]
        self.assertEqual((item["link"], item["done"]), ("#/club", True))

    def test_an_apply_from_before_the_upgrade_can_still_be_undone(self):
        out = actions.undo_log(self.conn, datetime(2026, 10, 16, 11, 0), self.applied["log_id"])
        self.assertEqual((len(out["undone"]), out["kept"]), (1, []))

    def test_an_older_database_gets_both_upgrades(self):
        conn = old_database(career=None, targets={f"{db.OLD_CLUB_NAME}_blocks": [1, 2], "ccna_sessions": [1, 1]})
        self.addCleanup(conn.close)
        db.migrate(conn)
        self.assertEqual(db.get_settings(conn)["weekly_targets"], {"club_blocks": [1, 2], "skill_sessions": [1, 1]})


class CareerValidationTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)

    def put(self, career):
        return db.set_settings(self.conn, {"career": career})["career"]

    def test_defaults_are_empty_and_generic(self):
        s = db.get_settings(self.conn)
        self.assertEqual(s["career"], {"goals": [], "habit": {"name": "", "minutes_per_week": 25}})
        self.assertNotIn("SAR", json.dumps(s))

    def test_a_goal_is_filled_in_with_defaults(self):
        out = self.put({"goals": [{"name": "  Spanish   B1 exam "}], "habit": {"name": "Spanish"}})
        g = out["goals"][0]
        self.assertEqual((g["id"], g["name"], g["status"], g["cost"], g["currency"], g["self_paced"], g["live_dates"]),
                         ("g1", "Spanish B1 exam", "considering", None, "", False, []))
        self.assertEqual(out["habit"], {"name": "Spanish", "minutes_per_week": 25})

    def test_bad_values_are_rejected(self):
        for bad in ({"goals": [{"name": ""}]}, {"goals": [{"name": "x", "status": "maybe"}]},
                    {"goals": [{"name": "x", "cost": -1}]}, {"goals": [{"name": "x", "decide_by": "soon"}]},
                    {"goals": [{"name": "x", "live_time": ["9am", "10"]}]},
                    {"goals": [{"name": "x", "id": "a"}, {"name": "y", "id": "a"}]},
                    {"goals": [{"name": "x", "price_sar": 1}]}, {"goals": "x"},
                    {"habit": {"name": "x", "minutes_per_week": 1}}, {"habit": {"label": "x"}},
                    {"unknown": 1}, {"goals": [{"name": "g"}] * 41}):
            with self.assertRaises(ValidationError, msg=bad):
                self.put(bad)

    def test_an_old_shape_sent_by_an_old_client_is_converted(self):
        out = self.put(OLD_CAREER)
        self.assertEqual(out["habit"]["name"], "CCNA")
        self.assertEqual(len(out["goals"]), 1)

    def test_old_weekly_target_keys_are_mapped(self):
        out = db.set_settings(self.conn, {"weekly_targets": {"ccna_sessions": [1, 2], "iso_sessions": [0, 1]}})
        self.assertEqual(out["weekly_targets"], {"skill_sessions": [1, 2]})


class ClubValidationTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)

    def test_default_teams_are_generic(self):
        self.assertEqual(db.get_settings(self.conn)["club"]["teams"], ["Events", "Marketing", "Partnerships", "Finance"])

    def test_teams_are_trimmed_deduplicated_and_limited(self):
        out = db.set_settings(self.conn, {"club": {"teams": [" Events ", "events", "", "Outreach"]}})["club"]
        self.assertEqual(out, {"teams": ["Events", "Outreach"]})
        self.assertEqual(db.set_settings(self.conn, {"club": {"teams": []}})["club"], {"teams": []})
        for bad in ({"teams": "Events"}, {"teams": [1]}, {"teams": [f"t{i}" for i in range(17)]},
                    {"teams": ["x" * 61]}, {"other": []}, []):
            with self.assertRaises(ValidationError, msg=bad):
                db.set_settings(self.conn, {"club": bad})

    def test_a_decision_takes_any_team_name(self):
        now = datetime(2026, 10, 18, 9, 0)
        d = db.insert_row(self.conn, "decisions", {"title": "Venue", "portfolio": "Outreach"}, now)
        self.assertEqual(d["portfolio"], "Outreach")
        self.assertEqual(db.insert_row(self.conn, "decisions", {"title": "Other"}, now)["portfolio"], "")


class HabitCountingTests(unittest.TestCase):
    def stats(self, habit, tasks, sessions=()):
        settings = mk_settings(career={"goals": [], "habit": {"name": habit, "minutes_per_week": 25}})
        data = mk_data(settings=settings, tasks=list(tasks), focus_sessions=list(sessions))
        out = engine.week_stats("2026-10-11", data, now=datetime(2026, 10, 17, 22, 0))
        return out["targets"]["skill_sessions"]["count"]

    def session(self, sid, task_id, **kw):
        base = dict(id=sid, task_id=task_id, course_id=None, category="personal", started_at="2026-10-14T20:00",
                    minutes=30, completed=1, note="")
        base.update(kw)
        return base

    def test_matches_title_or_notes_case_insensitively(self):
        tasks = [mk_task(1, title="Practise PYTHON", category="personal"),
                 mk_task(2, title="Evening reading", notes="some python exercises", category="career")]
        self.assertEqual(self.stats("python", tasks, [self.session(1, 1), self.session(2, 2)]), 2)

    def test_empty_habit_name_counts_nothing(self):
        tasks = [mk_task(1, title="Anything", category="career")]
        self.assertEqual(self.stats("", tasks, [self.session(1, 1, note="x")]), 0)

    def test_course_work_is_not_counted(self):
        tasks = [mk_task(1, title="Python lab report", category="academic")]
        self.assertEqual(self.stats("python", tasks, [self.session(1, 1, category="academic")]), 0)


if __name__ == "__main__":
    unittest.main()
