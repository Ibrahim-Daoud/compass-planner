"""v2 behaviour: logical day rollover at sleep time, weekly-target nudges, and past-due
assessments shown once on Today."""

import unittest
from datetime import date, datetime, timedelta

from app import engine
from tests.support import mk_assessment, mk_course, mk_data, mk_event, mk_settings, mk_task
from tests.test_api import ApiCase

SAT = date(2026, 10, 17)
SUN = date(2026, 10, 18)
WED = date(2026, 10, 21)
AFTER_MIDNIGHT = datetime(2026, 10, 18, 0, 10)      # Sunday 00:10, still Saturday's night


def at(day: date, hh=10, mm=0) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm)


def dt(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M")


def session(started: datetime, category="academic", minutes=30, **kw):
    base = dict(id=kw.pop("id", 1), task_id=None, course_id=None, category=category,
                started_at=dt(started), minutes=minutes, planned_minutes=minutes,
                completed=1, note="")
    base.update(kw)
    return base


# --------------------------------------------------------------------------
# 1. Logical day
# --------------------------------------------------------------------------

class LogicalDateTests(unittest.TestCase):
    def test_before_sleep_after_midnight_is_still_yesterday(self):
        s = mk_settings()                                   # sleep 00:30, wake 08:00
        self.assertEqual(engine.logical_date(AFTER_MIDNIGHT, s), SAT)
        self.assertEqual(engine.logical_date(datetime(2026, 10, 18, 0, 30), s), SUN)
        self.assertEqual(engine.logical_date(datetime(2026, 10, 18, 0, 45), s), SUN)
        self.assertEqual(engine.logical_date(datetime(2026, 10, 17, 23, 50), s), SAT)

    def test_sleep_before_midnight_rolls_over_at_midnight(self):
        s = mk_settings(sleep_time="23:00", wake_time="07:00")
        self.assertEqual(engine.logical_date(datetime(2026, 10, 17, 23, 30), s), SAT)
        self.assertEqual(engine.logical_date(AFTER_MIDNIGHT, s), SUN)

    def test_bad_settings_fall_back_to_the_calendar_date(self):
        s = mk_settings(sleep_time="", wake_time="08:00")
        self.assertEqual(engine.logical_date(AFTER_MIDNIGHT, s), SUN)

    def test_logical_day_start(self):
        self.assertEqual(engine.logical_day_start(SUN, mk_settings()), datetime(2026, 10, 18, 0, 30))
        self.assertEqual(engine.logical_day_start(SUN, mk_settings(sleep_time="23:30")),
                         datetime(2026, 10, 18, 0, 0))

    def test_today_payload_after_midnight_treats_yesterday_as_today(self):
        data = mk_data(tasks=[mk_task(1)])
        self.assertTrue(engine.today_payload(SAT, AFTER_MIDNIGHT, data)["is_today"])
        self.assertFalse(engine.today_payload(SUN, AFTER_MIDNIGHT, data)["is_today"])

    def test_blocks_continue_until_sleep_on_the_logical_day(self):
        # Sleep at 02:00: at 00:10 Saturday's window still has 110 minutes left.
        data = mk_data(settings=mk_settings(sleep_time="02:00", meals=[]), tasks=[mk_task(1)])
        out = engine.suggest_day(SAT, AFTER_MIDNIGHT, data)
        self.assertTrue(out["blocks"])
        self.assertGreaterEqual(out["blocks"][0]["start"], "2026-10-18T00:10")
        self.assertLessEqual(out["blocks"][-1]["end"], "2026-10-18T02:00")

    def test_week_stats_put_an_after_midnight_session_in_the_previous_week(self):
        data = mk_data(focus_sessions=[session(AFTER_MIDNIGHT, id=1),
                                       session(datetime(2026, 10, 18, 9, 0), id=2)],
                       tasks=[mk_task(1, status="done", completed_at="2026-10-18T00:15")])
        prev = engine.week_stats("2026-10-11", data)
        this = engine.week_stats("2026-10-18", data)
        self.assertEqual(prev["focus"]["sessions"], 1)
        self.assertEqual(prev["tasks"]["done"], 1)
        self.assertEqual(this["focus"]["sessions"], 1)
        self.assertEqual(this["tasks"]["done"], 0)

    def test_review_prefill_stats_use_the_logical_week(self):
        data = mk_data(focus_sessions=[session(AFTER_MIDNIGHT)])
        out = engine.review_prefill("2026-10-11", data)
        self.assertEqual(out["stats"]["focus"]["sessions"], 1)

    def test_reminders_after_midnight_still_reach_the_next_morning(self):
        data = mk_data(events=[mk_event(1, title="Workshop", all_day=1,
                                        start="2026-10-18T00:00", end="2026-10-18T23:59")])
        out = engine.reminders(AFTER_MIDNIGHT, 12, data)
        self.assertEqual([r["fire_at"] for r in out], ["2026-10-18T08:00"])


# --------------------------------------------------------------------------
# 2. Weekly-target nudges
# --------------------------------------------------------------------------

class WeeklyNudgeTests(unittest.TestCase):
    def test_no_nudge_early_in_the_week(self):
        self.assertEqual(engine.weekly_nudges(mk_data(), at(SUN)), {})
        self.assertEqual(engine.weekly_nudges(mk_data(), at(date(2026, 10, 20))), {})

    def test_below_range_from_wednesday(self):
        nudges = engine.weekly_nudges(mk_data(), at(WED))
        self.assertEqual(nudges["academic"], "Weekly target: 0 of 5-8 academic blocks so far")
        self.assertEqual(nudges["club"], "Weekly target: 0 of 2-3 club blocks so far")

    def test_in_range_gives_no_nudge(self):
        sessions = [session(at(SUN + timedelta(days=i % 3), 9 + i), id=i + 1) for i in range(5)]
        sessions += [session(at(date(2026, 10, 19), 15 + i), category="club", id=10 + i) for i in range(2)]
        self.assertEqual(engine.weekly_nudges(mk_data(focus_sessions=sessions), at(WED)), {})

    def test_wednesday_after_midnight_is_still_tuesday(self):
        self.assertEqual(engine.weekly_nudges(mk_data(), datetime(2026, 10, 21, 0, 10)), {})

    def test_score_boost_and_reason(self):
        task = mk_task(1, category="club", consequence=3, due="2026-10-23T12:00")
        plain, _ = engine.score_task(task, at(WED), {})
        ctx = engine.build_context(mk_data(tasks=[task]), at(WED))
        boosted, reasons = engine.score_task(task, at(WED), ctx)
        self.assertAlmostEqual(boosted, round(plain * engine.NUDGE_BOOST, 1), delta=0.1)
        self.assertIn("Weekly target: 0 of 2-3 club blocks so far", reasons)

    def test_optional_and_other_categories_are_not_boosted(self):
        data = mk_data()
        ctx = engine.build_context(data, at(WED))
        for task in (mk_task(1, category="club", optional=1), mk_task(2, category="research"),
                     mk_task(3, category="career", optional=1)):
            _, reasons = engine.score_task(task, at(WED), ctx)
            self.assertFalse(any(r.startswith("Weekly target") for r in reasons), task)

    def test_nudge_can_lift_club_above_research_in_the_commitment_lane(self):
        # Without a nudge research (weight 0.8) edges out Club (0.65); the 10% boost flips it.
        tasks = [mk_task(1, category="club", consequence=4), mk_task(2, category="research", consequence=3)]
        on_track = [session(at(date(2026, 10, 19), 15 + i), category="club", id=i + 1) for i in range(2)]
        without = engine.suggest_day(WED, at(WED), mk_data(tasks=tasks, focus_sessions=on_track))
        behind = engine.suggest_day(WED, at(WED), mk_data(tasks=tasks))
        self.assertEqual(without["picks"]["commitment"]["task"]["id"], 2)
        self.assertEqual(behind["picks"]["commitment"]["task"]["id"], 1)

    def test_nudges_never_add_priorities_or_planned_time(self):
        tasks = [mk_task(i, consequence=4, estimate_min=120) for i in range(1, 8)]
        tasks += [mk_task(20 + i, category="club", estimate_min=120) for i in range(5)]
        tasks += [mk_task(40 + i, category="career", optional=1, estimate_min=120) for i in range(3)]
        out = engine.suggest_day(WED, at(WED, 8), mk_data(tasks=tasks))
        self.assertTrue(any("Weekly target" in r for r in out["picks"]["academic"]["reasons"]))
        self.assertLessEqual(sum(1 for p in out["picks"].values() if p), engine.MAX_PRIORITIES_PER_DAY)
        for lane in out["suggestions"].values():
            self.assertLessEqual(len(lane), engine.MAX_PRIORITIES_PER_DAY)
        planned = sum((datetime.fromisoformat(b["end"]) - datetime.fromisoformat(b["start"])).seconds // 60
                      for b in out["blocks"])
        self.assertLessEqual(planned, out["capacity_min"])
        self.assertLessEqual(out["capacity_min"], int(out["free_min"] * 0.6))


# --------------------------------------------------------------------------
# 3. Past-due assessments appear once
# --------------------------------------------------------------------------

class PastDueOnceTests(unittest.TestCase):
    NOW = at(SUN, 9)

    def data(self, **kw):
        course = mk_course(1, archived=kw.pop("archived", 0))
        quiz = mk_assessment(1, 1, title="Quiz 3", due="2026-10-18T08:00")
        prep = mk_task(1, title="Prepare: Quiz 3", course_id=1, assessment_id=1,
                       due="2026-10-18T08:00", consequence=4)
        other = mk_task(2, title="Lab sheet", due="2026-10-17T23:59")
        return mk_data(courses=[course], assessments=[quiz], tasks=[prep, other], **kw)

    def test_prep_task_is_only_in_not_marked_yet(self):
        out = engine.today_payload(SUN, self.NOW, self.data())
        self.assertEqual([a["assessment_id"] for a in out["past_due_assessments"]], [1])
        self.assertEqual([i["task"]["id"] for i in out["overdue"]], [2])
        academic = [i["task"]["id"] for i in out["suggestions"]["academic"]]
        self.assertNotIn(1, academic)
        self.assertEqual(out["picks"]["academic"]["task"]["id"], 2)

    def test_still_listed_when_the_assessment_is_not_in_the_card(self):
        data = self.data()
        data["courses"] = []                         # the card skips an assessment with no course
        out = engine.today_payload(SUN, self.NOW, data)
        self.assertEqual(out["past_due_assessments"], [])
        self.assertIn(1, [i["task"]["id"] for i in out["overdue"]])

    def test_an_archived_course_is_in_neither_the_card_nor_the_overdue_list(self):
        out = engine.today_payload(SUN, self.NOW, self.data(archived=1))
        self.assertEqual(out["past_due_assessments"], [])
        self.assertNotIn(1, [i["task"]["id"] for i in out["overdue"]])

    def test_upcoming_assessment_keeps_its_prep_task(self):
        out = engine.today_payload(SUN, at(SAT, 9), self.data())
        self.assertEqual(out["past_due_assessments"], [])
        self.assertIn(1, [i["task"]["id"] for i in out["suggestions"]["academic"]])

    def test_a_pinned_prep_task_still_shows(self):
        plan = {"date": "2026-10-18", "academic_task_id": 1, "commitment_task_id": None,
                "optional_task_id": None, "mode": "normal"}
        out = engine.today_payload(SUN, self.NOW, self.data(day_plans={"2026-10-18": plan}))
        self.assertEqual(out["picks"]["academic"]["task"]["id"], 1)
        self.assertNotIn(1, [i["task"]["id"] for i in out["overdue"]])


# --------------------------------------------------------------------------
# API: the server's "today" is the logical day
# --------------------------------------------------------------------------

class LogicalDayApiTests(ApiCase):
    def tearDown(self):
        type(self).clock = datetime(2026, 10, 18, 9, 0)

    def test_today_and_bootstrap_after_midnight(self):
        type(self).clock = datetime(2026, 10, 19, 0, 10)
        today = self.ok(self.get("/api/today"))
        self.assertEqual(today["date"], "2026-10-18")
        self.assertTrue(today["is_today"])
        self.assertEqual(self.ok(self.get("/api/bootstrap"))["today"]["date"], "2026-10-18")
        self.assertFalse(self.ok(self.get("/api/today?date=2026-10-19"))["is_today"])

    def test_after_sleep_time_it_is_the_new_day(self):
        type(self).clock = datetime(2026, 10, 19, 0, 40)
        self.assertEqual(self.ok(self.get("/api/today"))["date"], "2026-10-19")

    def test_focus_range_is_by_logical_day(self):
        made = []
        for started in ("2026-10-11T00:20", "2026-10-11T09:00", "2026-10-12T00:05", "2026-10-12T00:45"):
            made.append(self.ok(self.post("/api/focus", {"category": "academic", "started_at": started,
                                                          "minutes": 25, "planned_minutes": 25}), 201))
        rows = self.ok(self.get("/api/focus?from=2026-10-11&to=2026-10-11"))
        self.assertEqual(sorted(r["started_at"][:16] for r in rows),
                         ["2026-10-11T09:00", "2026-10-12T00:05"])
        for row in made:
            self.ok(self.delete(f"/api/focus/{row['id']}"))


if __name__ == "__main__":
    unittest.main()
