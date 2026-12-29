import json
import unittest
from datetime import date, datetime, timedelta

from app import engine
from app import recurrence as rc
from tests.support import (NOW, mk_assessment, mk_course, mk_data, mk_event, mk_settings,
                           mk_task)

TODAY = NOW.date()   # Sunday 2026-10-18


def hours(h):
    return rc.fmt_dt(NOW + timedelta(hours=h))


def occ_for(events, day=TODAY, settings=None):
    s = settings or mk_settings()
    return rc.expand_events(events, day - timedelta(days=1), day + timedelta(days=1), s["term_end"])


class ScoreTaskTests(unittest.TestCase):
    def score(self, task, ctx=None):
        return engine.score_task(task, NOW, ctx)

    def test_formula_academic_graded_due_in_20_hours(self):
        t = mk_task(1, consequence=4, due=hours(20))
        score, reasons = self.score(t)
        # 100 * 1.0 * (0.45*0.8 + 0.55*0.95)
        self.assertAlmostEqual(score, 88.25, delta=0.06)
        self.assertEqual(reasons[0], "Due in 20 h")
        self.assertIn("Graded work", reasons)

    def test_category_weights_order(self):
        base = dict(consequence=3, due=hours(30))
        cats = ("academic", "research", "club", "personal", "competition", "career", "opportunity")
        scores = {c: self.score(mk_task(1, category=c, **base))[0] for c in cats}
        self.assertEqual(sorted(scores, key=scores.get, reverse=True), list(cats))
        self.assertAlmostEqual(scores["research"] / scores["academic"], 0.8, places=2)

    def test_optional_multiplier_and_reason(self):
        normal = self.score(mk_task(1, consequence=3, due=hours(30)))
        optional = self.score(mk_task(1, consequence=3, due=hours(30), optional=1))
        self.assertAlmostEqual(optional[0], normal[0] * 0.6, delta=0.1)
        self.assertIn("Optional", optional[1])

    def test_overdue_is_full_urgency_with_reason(self):
        score, reasons = self.score(mk_task(1, consequence=5, due=hours(-3)))
        self.assertAlmostEqual(score, 100.0, delta=0.05)     # 0.45 + 0.55
        self.assertEqual(reasons[0], "Overdue")

    def test_no_due_date(self):
        score, reasons = self.score(mk_task(1, consequence=5))
        self.assertAlmostEqual(score, 100 * (0.45 + 0.55 * 0.25), delta=0.05)
        self.assertEqual(reasons[0], "No due date")

    def test_urgency_tiers(self):
        u = engine.urgency
        self.assertEqual(
            [u(-1), u(0), u(24), u(24.1), u(72), u(72.1), u(168), u(168.1), u(336), u(336.1), u(None)],
            [1.0, 1.0, 0.95, 0.8, 0.8, 0.55, 0.55, 0.35, 0.35, 0.2, 0.25])

    def test_course_risk_multiplier_and_reason(self):
        course = mk_course(7, "SW 614")
        ctx = {"courses": {7: course}}
        base = mk_task(1, course_id=7, consequence=4, due=hours(100))
        plain = self.score(base, {**ctx, "risk": {7: {"level": "low", "reasons": []}}})
        for level, mult in (("critical", 1.5), ("high", 1.3), ("medium", 1.1)):
            score, _ = self.score(base, {**ctx, "risk": {7: {"level": level, "reasons": []}}})
            self.assertAlmostEqual(score, plain[0] * mult, delta=0.1)
        _, reasons = self.score(base, {**ctx, "risk": {7: {"level": "critical", "reasons": []}}})
        self.assertIn("Course at risk: SW 614", reasons)

    def test_consequence_reasons(self):
        self.assertIn("Threatens passing or eligibility", self.score(mk_task(1, consequence=5))[1])
        self.assertIn("Promised to someone", self.score(mk_task(1, consequence=3))[1])

    def test_score_is_rounded_to_one_decimal(self):
        score, _ = self.score(mk_task(1, consequence=3, due=hours(50)))
        self.assertEqual(score, round(score, 1))


class CourseRiskTests(unittest.TestCase):
    def risk(self, absences=0, assessments=(), **course_kw):
        return engine.course_risk(mk_course(1, **course_kw), absences, list(assessments), NOW)

    def test_unknown_when_nothing_entered(self):
        r = self.risk()
        self.assertEqual(r["level"], "unknown")
        self.assertIn("Needs audit", r["reasons"][0])

    def test_critical_absences_at_limit(self):
        r = self.risk(absences=6, absence_limit=6)
        self.assertEqual(r["level"], "critical")
        self.assertTrue(any("6/6" in x for x in r["reasons"]))

    def test_a_limit_of_zero_is_a_limit(self):
        r = self.risk(absences=1, absence_limit=0)
        self.assertEqual(r["level"], "critical")
        self.assertTrue(any("over the limit (1/0)" in x for x in r["reasons"]), r["reasons"])
        self.assertNotEqual(self.risk(absences=0, absence_limit=0)["level"], "critical")

    def test_critical_missed_assessment_recovery_unknown_or_pending(self):
        for rec in ("unknown", "pending"):
            r = self.risk(assessments=[mk_assessment(1, 1, status="missed", recoverable=rec)])
            self.assertEqual(r["level"], "critical", rec)
        for rec in ("yes", "no"):
            r = self.risk(assessments=[mk_assessment(1, 1, status="missed", recoverable=rec)])
            self.assertNotEqual(r["level"], "critical", rec)

    def test_critical_standing(self):
        self.assertEqual(self.risk(standing="critical")["level"], "critical")

    def test_high_conditions(self):
        self.assertEqual(self.risk(absences=5, absence_limit=6)["level"], "high")      # >= 75%
        self.assertEqual(self.risk(absences=4, absence_limit=6)["level"], "medium")    # from 50%
        self.assertEqual(self.risk(absences=2, absence_limit=6)["level"], "low")       # under 50%
        self.assertEqual(self.risk(dn_warnings=1)["level"], "high")
        self.assertEqual(self.risk(standing="at_risk")["level"], "high")
        heavy_soon = mk_assessment(1, 1, weight=15, due=hours(60))
        self.assertEqual(self.risk(assessments=[heavy_soon])["level"], "high")

    def test_light_assessment_soon_is_only_medium(self):
        light = mk_assessment(1, 1, weight=5, due=hours(60))
        self.assertEqual(self.risk(assessments=[light])["level"], "medium")
        heavy_later = mk_assessment(1, 1, weight=30, due=hours(100))
        self.assertEqual(self.risk(assessments=[heavy_later])["level"], "medium")

    def test_medium_standing_ok_with_note(self):
        self.assertEqual(self.risk(standing="ok", standing_note="Weak on chapter 3")["level"], "medium")
        self.assertEqual(self.risk(standing="ok")["level"], "low")

    def test_low_when_good_and_nothing_near(self):
        far = mk_assessment(1, 1, weight=20, due=hours(24 * 20))
        self.assertEqual(self.risk(standing="good", assessments=[far])["level"], "low")

    def test_unknown_standing_with_some_data_is_low(self):
        far = mk_assessment(1, 1, due=hours(24 * 20))
        self.assertEqual(self.risk(assessments=[far])["level"], "low")

    def test_past_or_submitted_assessments_do_not_raise_risk(self):
        done = mk_assessment(1, 1, weight=30, due=hours(-30), status="submitted")
        graded = mk_assessment(2, 1, weight=30, due=hours(-30), status="graded")
        self.assertEqual(self.risk(standing="good", assessments=[done, graded])["level"], "low")

    def test_a_postponed_exams_old_date_does_not_raise_risk(self):
        for due in (hours(-30), hours(30)):
            exam = mk_assessment(1, 1, type="final", weight=30, due=due, postponed=1)
            self.assertEqual(self.risk(standing="good", assessments=[exam])["level"], "low", due)

    def test_highest_level_wins_and_reasons_are_ordered(self):
        r = self.risk(absences=6, absence_limit=6, dn_warnings=2, standing="ok", standing_note="n")
        self.assertEqual(r["level"], "critical")
        self.assertIn("Absences", r["reasons"][0])
        self.assertTrue(any("attendance warning" in x for x in r["reasons"]))

    def test_absence_count_uses_baseline_and_absent_rows_only(self):
        course = mk_course(1, absences_baseline=2)
        events = [mk_event(10, course_id=1, required=1), mk_event(11, course_id=2, required=1)]
        att = [{"event_id": 10, "date": "2026-10-18", "status": "absent"},
               {"event_id": 10, "date": "2026-10-19", "status": "late"},
               {"event_id": 10, "date": "2026-10-20", "status": "excused"},
               {"event_id": 11, "date": "2026-10-18", "status": "absent"}]
        self.assertEqual(engine.absence_count(course, events, att), 3)
        self.assertEqual(engine.absence_count(mk_course(1), events, att), 1)


class FreeSlotTests(unittest.TestCase):
    def slots(self, events=(), day=TODAY, **settings):
        s = mk_settings(**settings)
        out = engine.free_slots(day, occ_for(list(events), day, s), s)
        return [(a.strftime("%d %H:%M"), b.strftime("%d %H:%M")) for a, b in out]

    def test_empty_day_minus_meals_with_buffers(self):
        self.assertEqual(self.slots(), [("18 08:00", "18 13:15"), ("18 14:30", "18 19:45"),
                                        ("18 21:00", "19 00:30")])

    def test_sleep_after_midnight_belongs_to_the_same_day(self):
        slots = engine.free_slots(TODAY, [], mk_settings())
        self.assertEqual(slots[-1][1], datetime(2026, 10, 19, 0, 30))

    def test_sleep_before_midnight(self):
        self.assertEqual(self.slots(sleep_time="23:00")[-1], ("18 21:00", "18 23:00"))

    def test_confirmed_event_with_buffers(self):
        ev = mk_event(1, start="2026-10-18T10:00", end="2026-10-18T11:00")
        self.assertEqual(self.slots([ev])[:2], [("18 08:00", "18 09:45"), ("18 11:15", "18 13:15")])

    def test_zero_buffer(self):
        ev = mk_event(1, start="2026-10-18T10:00", end="2026-10-18T11:00")
        self.assertEqual(self.slots([ev], buffer_min=0)[:2],
                         [("18 08:00", "18 10:00"), ("18 11:00", "18 13:30")])

    def test_tentative_event_is_ignored(self):
        self.assertEqual(self.slots([mk_event(1, confirmed=0)]), self.slots())

    def test_tentative_all_day_event_does_not_take_capacity(self):
        ev = mk_event(1, start="2026-10-18T00:00", end="2026-10-18T23:59", all_day=1, confirmed=0)
        self.assertEqual(self.slots([ev]), self.slots())

    def test_short_slots_are_dropped(self):
        ev = mk_event(1, start="2026-10-18T08:30", end="2026-10-18T12:30")
        self.assertEqual(self.slots([ev])[0], ("18 12:45", "18 13:15"))   # 08:00-08:15 was dropped

    def test_event_late_evening_keeps_the_after_midnight_tail(self):
        ev = mk_event(1, start="2026-10-18T23:00", end="2026-10-18T23:50")
        self.assertEqual(self.slots([ev])[-2:], [("18 21:00", "18 22:45"), ("19 00:05", "19 00:30")])

    def test_event_after_midnight_blocks_the_end_of_the_window(self):
        ev = mk_event(1, start="2026-10-19T00:00", end="2026-10-19T00:20")
        self.assertEqual(self.slots([ev])[-1], ("18 21:00", "18 23:45"))

    def test_meals_can_be_changed_or_removed(self):
        self.assertEqual(self.slots(meals=[]), [("18 08:00", "19 00:30")])

    def test_prayer_blocks_only_when_enabled(self):
        times = [{"name": "Asr", "start": "15:15", "end": "15:35"}]
        self.assertEqual(self.slots(meals=[], prayer_times=times), [("18 08:00", "19 00:30")])
        slots = self.slots(meals=[], prayer_times=times, prayer_blocks=True, prayer_auto=False)
        self.assertEqual(slots, [("18 08:00", "18 15:00"), ("18 15:50", "19 00:30")])

    def test_overlapping_events_are_merged(self):
        evs = [mk_event(1, start="2026-10-18T10:00", end="2026-10-18T11:00"),
               mk_event(2, start="2026-10-18T10:30", end="2026-10-18T12:00")]
        self.assertEqual(self.slots(evs)[:2], [("18 08:00", "18 09:45"), ("18 12:15", "18 13:15")])

    def test_weekly_event_expands_for_the_given_day(self):
        ev = mk_event(1, start="2026-10-04T10:00", end="2026-10-04T11:00", recurrence="weekly",
                      days_of_week=[0])
        self.assertEqual(self.slots([ev])[0], ("18 08:00", "18 09:45"))
        self.assertEqual(self.slots([ev], day=date(2026, 10, 19))[0], ("19 08:00", "19 13:15"))


class SuggestDayTests(unittest.TestCase):
    def day(self, data, day=TODAY, now=NOW):
        return engine.suggest_day(day, now, data)

    def test_shape(self):
        out = self.day(mk_data(tasks=[mk_task(1)]))
        for key in ("date", "fixed", "free_slots", "free_min", "capacity_min", "load", "suggestions",
                    "optional_paused", "mvd", "overdue", "blocks", "picks", "wrap", "mode"):
            self.assertIn(key, out)
        self.assertEqual(set(out["suggestions"]), {"academic", "commitment", "optional"})
        self.assertEqual(set(out["mvd"]),
                         {"classes", "academic_session", "urgent_commitment", "prepare_tomorrow"})
        self.assertEqual(out["capacity_min"], int(out["free_min"] * 0.6))

    def test_max_three_suggestions_per_lane(self):
        tasks = [mk_task(i, consequence=3, due=hours(30 + i)) for i in range(1, 8)]
        tasks += [mk_task(20 + i, category="research") for i in range(5)]
        out = self.day(mk_data(tasks=tasks))
        self.assertEqual(len(out["suggestions"]["academic"]), 3)
        self.assertEqual(len(out["suggestions"]["commitment"]), 3)
        scores = [i["score"] for i in out["suggestions"]["academic"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_lanes_by_category(self):
        tasks = [mk_task(1, category="academic"), mk_task(2, category="research"),
                 mk_task(3, category="club"), mk_task(4, category="career", optional=1),
                 mk_task(5, category="competition"), mk_task(6, category="personal")]
        out = self.day(mk_data(tasks=tasks))["suggestions"]
        self.assertEqual([i["task"]["id"] for i in out["academic"]], [1])
        self.assertEqual({i["task"]["id"] for i in out["commitment"]}, {2, 3})
        self.assertEqual({i["task"]["id"] for i in out["optional"]}, {4, 5, 6})

    def test_closed_and_future_planned_tasks_are_not_suggested(self):
        tasks = [mk_task(1, status="done"), mk_task(2, status="dropped"), mk_task(3, status="delegated"),
                 mk_task(4, planned_date="2026-10-20"), mk_task(5, planned_date="2026-10-18"),
                 mk_task(6)]
        ids = {i["task"]["id"] for i in self.day(mk_data(tasks=tasks))["suggestions"]["academic"]}
        self.assertEqual(ids, {5, 6})

    def test_heavy_when_assessment_due_within_48h_pauses_optional(self):
        data = mk_data(courses=[mk_course(1)], assessments=[mk_assessment(1, 1, due=hours(40))],
                       tasks=[mk_task(1, category="career", optional=1, title="Spanish"),
                              mk_task(2, category="personal", consequence=3, title="Weekly review")])
        out = self.day(data)
        self.assertEqual(out["load"]["level"], "heavy")
        self.assertTrue(any("Quiz 1" in r for r in out["load"]["reasons"]))
        self.assertEqual(out["optional_paused"], "Today is demanding. Optional work is paused.")
        self.assertEqual([i["task"]["id"] for i in out["suggestions"]["optional"]], [2])
        self.assertFalse(any(b["task_id"] == 1 for b in out["blocks"]))

    def test_assessment_beyond_48h_is_not_heavy(self):
        data = mk_data(courses=[mk_course(1)], assessments=[mk_assessment(1, 1, due=hours(60))])
        self.assertNotEqual(self.day(data)["load"]["level"], "heavy")

    def test_heavy_when_a_course_is_critical(self):
        out = self.day(mk_data(courses=[mk_course(1, "SW 614", standing="critical")]))
        self.assertEqual(out["load"]["level"], "heavy")
        self.assertTrue(any("SW 614" in r for r in out["load"]["reasons"]))

    def test_heavy_when_capacity_under_two_hours(self):
        out = self.day(mk_data(settings=mk_settings(max_planned_ratio=0.1)))
        self.assertLess(out["capacity_min"], 120)
        self.assertEqual(out["load"]["level"], "heavy")

    def test_pinned_optional_task_overrides_the_pause(self):
        data = mk_data(courses=[mk_course(1, standing="critical")],
                       tasks=[mk_task(1, category="career", optional=1)],
                       day_plans={"2026-10-18": {"date": "2026-10-18", "optional_task_id": 1,
                                                 "mode": "normal"}})
        out = self.day(data)
        self.assertIsNone(out["optional_paused"])
        self.assertEqual(out["picks"]["optional"]["task"]["id"], 1)
        self.assertTrue(out["picks"]["optional"]["pinned"])

    def test_light_day(self):
        self.assertEqual(self.day(mk_data(tasks=[mk_task(1)]))["load"]["level"], "light")

    def test_blocks_respect_capacity_slots_and_size(self):
        tasks = [mk_task(1, estimate_min=90, consequence=5, due=hours(30)),
                 mk_task(2, category="research", estimate_min=45, consequence=3),
                 mk_task(3, category="career", optional=1, estimate_min=25)]
        data = mk_data(tasks=tasks,
                       events=[mk_event(9, start="2026-10-18T11:00", end="2026-10-18T12:00")])
        out = self.day(data)
        blocks = out["blocks"]
        self.assertTrue(blocks)
        total = 0
        slots = [(rc.parse_dt(s["start"]), rc.parse_dt(s["end"])) for s in out["free_slots"]]
        previous_end = None
        for b in blocks:
            start, end = rc.parse_dt(b["start"]), rc.parse_dt(b["end"])
            minutes = int((end - start).total_seconds() // 60)
            total += minutes
            self.assertTrue(25 <= minutes <= 50, minutes)
            self.assertTrue(any(s <= start and end <= e for s, e in slots), b)
            self.assertGreaterEqual(start, NOW)
            if previous_end is not None:
                self.assertGreaterEqual(start - previous_end, timedelta(minutes=15))
            previous_end = end
        self.assertLessEqual(total, out["capacity_min"])
        self.assertLess(total, out["free_min"])
        self.assertEqual(blocks[0]["task_id"], 1)                       # academic first
        self.assertEqual([b["lane"] for b in blocks][:2], ["academic", "academic"])   # 90 min = 2 blocks

    def test_blocks_never_exceed_a_tiny_capacity(self):
        data = mk_data(settings=mk_settings(max_planned_ratio=0.1),
                       tasks=[mk_task(1, estimate_min=120), mk_task(2, category="research")])
        out = self.day(data)
        self.assertLessEqual(sum(b["minutes"] for b in out["blocks"]), out["capacity_min"])

    def test_no_blocks_in_the_past_or_before_now(self):
        data = mk_data(tasks=[mk_task(1)])
        late = datetime(2026, 10, 18, 23, 0)
        for b in engine.suggest_day(TODAY, late, data)["blocks"]:
            self.assertGreaterEqual(rc.parse_dt(b["start"]), late)
        self.assertEqual(engine.suggest_day(date(2026, 10, 10), NOW, data)["blocks"], [])

    def test_blocks_on_a_future_day_start_at_the_first_slot(self):
        out = engine.suggest_day(date(2026, 10, 19), NOW, mk_data(tasks=[mk_task(1)]))
        self.assertEqual(out["blocks"][0]["start"], "2026-10-19T08:00")

    def test_pinned_tasks_are_blocked_instead_of_top_suggestions(self):
        tasks = [mk_task(1, consequence=5), mk_task(2, consequence=1)]
        data = mk_data(tasks=tasks,
                       day_plans={"2026-10-18": {"academic_task_id": 2, "mode": "normal"}})
        self.assertEqual(self.day(data)["blocks"][0]["task_id"], 2)

    def test_mvd_mode_only_blocks_academic_and_commitment_with_short_session(self):
        tasks = [mk_task(1, estimate_min=120), mk_task(2, category="research", estimate_min=30),
                 mk_task(3, category="career", optional=1)]
        data = mk_data(tasks=tasks, day_plans={"2026-10-18": {"mode": "mvd", "date": "2026-10-18"}})
        out = self.day(data)
        self.assertEqual(out["mode"], "mvd")
        self.assertEqual({b["task_id"] for b in out["blocks"]}, {1, 2})
        self.assertEqual([b["minutes"] for b in out["blocks"] if b["task_id"] == 1], [25])

    def test_mvd_summary_contents(self):
        lecture = mk_event(1, kind="lecture", required=1, start="2026-10-18T10:00",
                           end="2026-10-18T11:00", recurrence="weekly", days_of_week=[0])
        optional_class = mk_event(2, kind="lecture", required=0, start="2026-10-18T12:00",
                                  end="2026-10-18T12:50")
        tasks = [mk_task(1, title="Study TS"), mk_task(2, title="Lab 4", consequence=4),
                 mk_task(3, category="research", title="Report")]
        mvd = self.day(mk_data(events=[lecture, optional_class], tasks=tasks))["mvd"]
        self.assertEqual([c["event_id"] for c in mvd["classes"]], [1])
        self.assertEqual(mvd["academic_session"]["task"]["id"], 2)
        self.assertEqual(mvd["academic_session"]["minutes"], 25)
        self.assertEqual(mvd["urgent_commitment"]["task"]["id"], 3)
        self.assertEqual(mvd["prepare_tomorrow"]["task"]["id"], 1)    # next best academic task

    def test_fixed_includes_tentative_and_attendance(self):
        lecture = mk_event(1, kind="lecture", required=1, recurrence="weekly", days_of_week=[0])
        tentative = mk_event(2, confirmed=0, start="2026-10-18T15:00", end="2026-10-18T16:00")
        att = [{"event_id": 1, "date": "2026-10-18", "status": "present"}]
        out = self.day(mk_data(events=[lecture, tentative], attendance=att))
        self.assertEqual([f["event_id"] for f in out["fixed"]], [1, 2])
        self.assertEqual(out["fixed"][0]["attendance"], "present")
        self.assertIsNone(out["fixed"][1]["attendance"])

    def test_overdue_list(self):
        tasks = [mk_task(1, due=hours(-5)), mk_task(2, due=hours(5)),
                 mk_task(3, due=hours(-50), status="done"),
                 mk_task(4, due=hours(-30), planned_date="2026-10-20")]    # rescheduled away
        out = self.day(mk_data(tasks=tasks))
        self.assertEqual([i["task"]["id"] for i in out["overdue"]], [1])
        self.assertEqual(out["overdue"][0]["hours_overdue"], 5.0)

    def test_wrap_up_offers_one_optional_bonus_when_picks_are_done(self):
        tasks = [mk_task(1, status="done"), mk_task(2, category="research", status="done"),
                 mk_task(3, category="career", optional=1), mk_task(4, category="career", optional=1)]
        plan = {"academic_task_id": 1, "commitment_task_id": 2, "mode": "normal"}
        out = self.day(mk_data(tasks=tasks, day_plans={"2026-10-18": plan}))
        self.assertTrue(out["wrap"]["can_stop"])
        self.assertEqual(out["wrap"]["done_count"], 2)
        self.assertIn(out["wrap"]["bonus"]["task"]["id"], (3, 4))
        self.assertTrue(all(b["task_id"] in (3, 4) for b in out["blocks"]))   # done picks get no blocks

    def test_wrap_up_not_ready_when_a_pick_is_open(self):
        tasks = [mk_task(1, status="done"), mk_task(2, category="research")]
        plan = {"academic_task_id": 1, "commitment_task_id": 2, "mode": "normal"}
        out = self.day(mk_data(tasks=tasks, day_plans={"2026-10-18": plan}))
        self.assertFalse(out["wrap"]["can_stop"])
        self.assertIsNone(out["wrap"]["bonus"])

    def test_mvd_suggested_on_low_energy(self):
        out = self.day(mk_data(day_plans={"2026-10-18": {"mode": "normal", "energy": 1}}))
        self.assertTrue(out["mvd_suggested"])

    def test_prep_for_a_postponed_exam_is_not_overdue_once_the_old_date_passed(self):
        gone = mk_assessment(1, 1, type="midterm", due=hours(-240), postponed=1)
        data = mk_data(courses=[mk_course(1)], assessments=[gone],
                       tasks=[mk_task(1, course_id=1, assessment_id=1, consequence=5, due=hours(-240)),
                              mk_task(2, course_id=1, assessment_id=1, kind="study", due=hours(-260)),
                              mk_task(3, consequence=3, due=hours(30))])
        out = self.day(data)
        self.assertEqual([i["task"]["id"] for i in out["suggestions"]["academic"]], [3])
        self.assertEqual(out["overdue"], [])
        self.assertEqual(out["mvd"]["prepare_tomorrow"]["task"]["id"] if out["mvd"]["prepare_tomorrow"] else None, None)

    def test_a_postponed_exams_old_date_does_not_make_the_day_heavy(self):
        exam = mk_assessment(1, 1, type="final", due=hours(5), postponed=1)
        load = self.day(mk_data(courses=[mk_course(1)], assessments=[exam]))["load"]
        self.assertNotIn("Quiz 1 due", " ".join(load["reasons"]))
        self.assertNotEqual(load["level"], "heavy")

    def test_tasks_of_an_archived_course_are_not_offered(self):
        data = mk_data(courses=[mk_course(1, archived=1), mk_course(2, "SW 612")],
                       tasks=[mk_task(1, course_id=1, consequence=5, due=hours(-240)),
                              mk_task(2, course_id=1, recur="weekly", due=hours(-240)),
                              mk_task(3, course_id=2, due=hours(30)), mk_task(4, category="research")])
        out = self.day(data)
        self.assertEqual([i["task"]["id"] for i in out["suggestions"]["academic"]], [3])
        self.assertEqual(out["overdue"], [])
        self.assertEqual([i["task"]["id"] for i in out["suggestions"]["commitment"]], [4])

    def test_payload_is_json_serialisable(self):
        data = mk_data(courses=[mk_course(1)], tasks=[mk_task(1, course_id=1)],
                       events=[mk_event(1, recurrence="weekly", days_of_week=[0])])
        json.dumps(engine.today_payload(TODAY, NOW, data))


class RescheduleTests(unittest.TestCase):
    def planned(self, start_id, day, n):
        return [mk_task(start_id + i, planned_date=day) for i in range(n)]

    def test_next_day_when_it_has_room(self):
        task = mk_task(1, planned_date="2026-10-18")
        out = engine.reschedule(task, TODAY, mk_data(tasks=[task]))
        self.assertEqual(out["date"], "2026-10-19")
        self.assertEqual(out["reschedule_count"], 1)
        self.assertFalse(out["needs_rethink"])
        self.assertIsNone(out["flag"])

    def test_never_stacks_more_than_three_priorities(self):
        task = mk_task(1)
        others = self.planned(10, "2026-10-19", 3) + self.planned(20, "2026-10-20", 2)
        out = engine.reschedule(task, TODAY, mk_data(tasks=[task] + others))
        self.assertEqual(out["date"], "2026-10-20")       # 19th is full (3), 20th has 2
        others += self.planned(30, "2026-10-20", 1)
        out = engine.reschedule(task, TODAY, mk_data(tasks=[task] + others))
        self.assertEqual(out["date"], "2026-10-21")

    def test_closed_tasks_do_not_count(self):
        task = mk_task(1)
        others = [mk_task(10 + i, planned_date="2026-10-19", status="done") for i in range(3)]
        self.assertEqual(engine.reschedule(task, TODAY, mk_data(tasks=[task] + others))["date"],
                         "2026-10-19")

    def test_day_plan_pins_count(self):
        task = mk_task(1)
        pins = [mk_task(10 + i) for i in range(3)]
        plan = {"academic_task_id": 10, "commitment_task_id": 11, "optional_task_id": 12}
        data = mk_data(tasks=[task] + pins, day_plans={"2026-10-19": plan})
        self.assertEqual(engine.reschedule(task, TODAY, data)["date"], "2026-10-20")

    def test_respects_capacity_for_the_estimate(self):
        busy = mk_event(1, start="2026-10-19T08:00", end="2026-10-19T23:30")
        task = mk_task(1, estimate_min=90)
        out = engine.reschedule(task, TODAY, mk_data(tasks=[task], events=[busy]))
        self.assertEqual(out["date"], "2026-10-20")

    def test_capacity_accounts_for_other_planned_minutes(self):
        busy = mk_event(1, start="2026-10-19T08:00", end="2026-10-19T18:00")
        _, cap = engine.day_capacity(date(2026, 10, 19), mk_data(events=[busy]))
        big = mk_task(10, planned_date="2026-10-19", estimate_min=150)
        task = mk_task(1, estimate_min=150)
        self.assertLess(cap - 150, 150)
        data = mk_data(tasks=[task, big], events=[busy])
        self.assertEqual(engine.reschedule(task, TODAY, data)["date"], "2026-10-20")

    def test_not_after_the_due_date_when_possible(self):
        task = mk_task(1, due="2026-10-21T23:59")
        others = self.planned(10, "2026-10-19", 3)
        out = engine.reschedule(task, TODAY, mk_data(tasks=[task] + others))
        self.assertEqual(out["date"], "2026-10-20")
        self.assertIsNone(out["flag"])

    def test_due_earlier_than_any_fit_returns_today_with_flag(self):
        task = mk_task(1, due="2026-10-20T23:59")
        others = self.planned(10, "2026-10-19", 3) + self.planned(20, "2026-10-20", 3)
        out = engine.reschedule(task, TODAY, mk_data(tasks=[task] + others))
        self.assertEqual(out["date"], "2026-10-18")
        self.assertEqual(out["flag"], "no_fit_before_due")

    def test_overdue_task_gets_the_next_fit_and_a_flag(self):
        task = mk_task(1, due="2026-10-15T23:59")
        out = engine.reschedule(task, TODAY, mk_data(tasks=[task]))
        self.assertEqual(out["date"], "2026-10-19")
        self.assertEqual(out["flag"], "past_due")

    def test_needs_rethink_on_the_third_reschedule(self):
        for before, expected in ((0, False), (1, False), (2, True), (5, True)):
            task = mk_task(1, reschedule_count=before)
            out = engine.reschedule(task, TODAY, mk_data(tasks=[task]))
            self.assertEqual(out["reschedule_count"], before + 1)
            self.assertEqual(out["needs_rethink"], expected, before)
        self.assertEqual([o["action"] for o in out["options"]], ["split", "drop", "ask_for_help"])
        self.assertIsNotNone(out["message"])

    def test_still_returns_a_date_when_rethink_is_needed(self):
        task = mk_task(1, reschedule_count=2)
        self.assertEqual(engine.reschedule(task, TODAY, mk_data(tasks=[task]))["date"], "2026-10-19")


class NextRecurrenceTests(unittest.TestCase):
    def test_weekly_next_instance(self):
        task = mk_task(1, recur="weekly", recur_dow=4, due="2026-10-22T23:59",
                       planned_date="2026-10-22", reschedule_count=2, status="done",
                       completed_at="2026-10-22T10:00")
        new = engine.next_recurrence(task, date(2026, 10, 22))
        self.assertEqual(new["planned_date"], "2026-10-29")
        self.assertEqual(new["due"], "2026-10-29T23:59")
        self.assertEqual(new["status"], "todo")
        self.assertEqual(new["reschedule_count"], 0)
        self.assertNotIn("id", new)
        self.assertNotIn("completed_at", new)
        self.assertEqual(new["recur_dow"], 4)

    def test_completed_late_goes_to_the_next_dow_after_today(self):
        task = mk_task(1, recur="weekly", recur_dow=4, due="2026-10-08T23:59")
        new = engine.next_recurrence(task, date(2026, 10, 18))          # today is Sunday
        self.assertEqual(new["planned_date"], "2026-10-22")             # the coming Thursday
        self.assertEqual(rc.dow(rc.parse_date(new["planned_date"])), 4)

    def test_no_due_date_only_sets_planned_date(self):
        task = mk_task(1, recur="weekly", recur_dow=5, planned_date="2026-10-16")
        new = engine.next_recurrence(task, date(2026, 10, 16))
        self.assertEqual(new["planned_date"], "2026-10-23")
        self.assertIsNone(new["due"])

    def test_non_recurring_gives_none(self):
        self.assertIsNone(engine.next_recurrence(mk_task(1), TODAY))


class Sm2Tests(unittest.TestCase):
    def card(self, **kw):
        base = dict(ease=2.5, interval_days=0, reps=0, lapses=0)
        base.update(kw)
        return base

    def test_first_two_good_reviews(self):
        c = engine.sm2(self.card(), 2, TODAY)
        self.assertEqual((c["interval_days"], c["reps"], c["ease"], c["due"]),
                         (1, 1, 2.5, "2026-10-19"))
        c = engine.sm2({**self.card(), **c}, 2, TODAY)
        self.assertEqual((c["interval_days"], c["reps"]), (6, 2))
        c = engine.sm2({**self.card(), **c}, 2, TODAY)
        self.assertEqual(c["interval_days"], 15)                        # round(6 * 2.5)
        self.assertEqual(c["due"], "2026-11-02")

    def test_easy_raises_and_hard_lowers_ease(self):
        easy = engine.sm2(self.card(reps=2, interval_days=6), 3, TODAY)
        hard = engine.sm2(self.card(reps=2, interval_days=6), 1, TODAY)
        self.assertAlmostEqual(easy["ease"], 2.6, places=3)
        self.assertAlmostEqual(hard["ease"], 2.36, places=3)
        self.assertGreater(easy["interval_days"], hard["interval_days"])
        self.assertGreater(hard["interval_days"], 6)

    def test_again_resets_and_stays_due_today(self):
        c = engine.sm2(self.card(reps=4, interval_days=30, lapses=1), 0, TODAY)
        self.assertEqual((c["reps"], c["interval_days"], c["lapses"], c["due"]),
                         (0, 0, 2, "2026-10-18"))
        self.assertEqual(c["ease"], 2.5)

    def test_again_on_a_new_card_is_not_a_lapse(self):
        self.assertEqual(engine.sm2(self.card(), 0, TODAY)["lapses"], 0)

    def test_ease_never_below_floor(self):
        card = self.card(reps=3, interval_days=10, ease=1.35)
        for _ in range(10):
            card.update(engine.sm2(card, 1, TODAY))
            self.assertGreaterEqual(card["ease"], 1.3)
        self.assertEqual(card["ease"], 1.3)

    def test_interval_always_grows_for_passing_grades(self):
        card = self.card(reps=3, interval_days=1, ease=1.3)
        self.assertGreater(engine.sm2(card, 2, TODAY)["interval_days"], 1)

    def test_bad_grade(self):
        with self.assertRaises(ValueError):
            engine.sm2(self.card(), 4, TODAY)


class WeekStatsTests(unittest.TestCase):
    def test_stats(self):
        courses = [mk_course(1, "SW 614"), mk_course(2, "EC 605")]
        tasks = [mk_task(1, title="Spanish practice", category="career"),
                 mk_task(2, title="First aid study", category="career"),
                 mk_task(3, title="Weekly review", category="personal", kind="planning"),
                 mk_task(4, status="done", completed_at="2026-10-14T10:00"),
                 mk_task(5, status="done", completed_at="2026-10-04T10:00"),
                 mk_task(6, due="2026-10-13T12:00"),
                 mk_task(7, reschedule_count=1, updated_at="2026-10-15T09:00"),
                 mk_task(8, due="2026-10-30T12:00")]

        def session(sid, started, minutes, **kw):
            base = dict(id=sid, task_id=None, course_id=None, category="academic",
                        started_at=started, minutes=minutes, completed=1, note="")
            base.update(kw)
            return base

        sessions = [
            session(1, "2026-10-12T10:00", 50, course_id=1),
            session(2, "2026-10-13T10:00", 25, course_id=1),
            session(3, "2026-10-14T10:00", 10, course_id=2, completed=0),
            session(4, "2026-10-15T20:00", 25, task_id=1, category="career"),
            session(5, "2026-10-16T20:00", 30, task_id=2, category="career"),
            session(6, "2026-10-17T10:00", 15, task_id=3, category="personal"),
            session(7, "2026-10-18T10:00", 60, course_id=1),          # next week
        ]
        attendance = [{"event_id": 1, "date": "2026-10-12", "status": "present"},
                      {"event_id": 1, "date": "2026-10-13", "status": "absent"},
                      {"event_id": 1, "date": "2026-10-20", "status": "absent"}]
        data = mk_data(courses=courses, tasks=tasks, focus_sessions=sessions, attendance=attendance)
        out = engine.week_stats("2026-10-11", data, now=datetime(2026, 10, 17, 22, 0))
        self.assertEqual((out["week_start"], out["week_end"]), ("2026-10-11", "2026-10-17"))
        self.assertEqual(out["focus"]["by_category"], {"academic": 85, "career": 55, "personal": 15})
        self.assertEqual(out["focus"]["total_min"], 155)
        self.assertEqual(out["focus"]["by_course"][0], {"course_id": 1, "code": "SW 614", "minutes": 75})
        self.assertEqual(out["targets"]["academic_blocks"]["count"], 2)   # 10-minute stub is no block
        self.assertEqual(out["targets"]["academic_blocks"]["state"], "below")
        self.assertEqual(out["targets"]["skill_sessions"]["count"], 1)    # the habit is named Spanish
        self.assertEqual(out["targets"]["skill_sessions"]["state"], "in_range")
        self.assertNotIn("iso_sessions", out["targets"])
        self.assertEqual(out["planning"]["minutes"], 15)
        self.assertEqual(out["tasks"], {"done": 1, "missed": 1, "rescheduled": 1})
        self.assertEqual(out["attendance"], {"present": 1, "absent": 1, "late": 0, "excused": 0})


class ReviewAndGateTests(unittest.TestCase):
    def test_review_prefill(self):
        courses = [mk_course(1, "SW 614", dn_warnings=1), mk_course(2, "EC 605", standing="good"),
                   mk_course(3, "SW 610")]

        def decision(did, title, needs_president):
            return dict(id=did, title=title, needs_president=needs_president, status="open",
                        due=None, portfolio="President", owner_id=None)

        def late(sid, started):
            return dict(id=sid, task_id=None, course_id=None, category="academic",
                        started_at=started, minutes=40, completed=1, note="")

        data = mk_data(
            courses=courses,
            assessments=[mk_assessment(1, 2, due="2026-10-20T10:00", title="Midterm", type="midterm"),
                         mk_assessment(2, 1, status="missed", recoverable="unknown", title="Quiz 3"),
                         mk_assessment(3, 2, due="2026-10-30T10:00")],
            tasks=[mk_task(1, category="research", title="Report", due="2026-10-22T23:59"),
                   mk_task(2, category="club", consequence=2, title="Book room"),
                   mk_task(3, category="academic", due="2026-10-21T12:00", title="Lab 6")],
            decisions=[decision(1, "Go/no-go", 1), decision(2, "Pick a date", 0)],
            focus_sessions=[late(1, "2026-10-13T02:10"), late(2, "2026-10-13T23:10")])
        out = engine.review_prefill("2026-10-11", data, now=datetime(2026, 10, 17, 20, 0))
        self.assertEqual([c["code"] for c in out["at_risk_courses"]["courses"]], ["SW 614"])
        self.assertIn("SW 610", out["at_risk_courses"]["needs_audit"])
        self.assertEqual(out["unresolved"]["dn"][0]["code"], "SW 614")
        self.assertEqual(out["unresolved"]["missed"][0]["title"], "Quiz 3")
        self.assertEqual([d["title"] for d in out["next_week_deadlines"]], ["Midterm", "Lab 6"])
        self.assertEqual([r["title"] for r in out["research_due"]], ["Report"])
        self.assertEqual([d["title"] for d in out["president_decisions"]], ["Go/no-go"])
        self.assertEqual([d["title"] for d in out["delegable"]["decisions"]], ["Pick a date"])
        self.assertEqual([t["title"] for t in out["delegable"]["tasks"]], ["Book room"])
        self.assertEqual(out["sleep_proxy"]["late_sessions"], 1)   # 02:10 is after 00:30; 23:10 is not
        self.assertEqual(out["question_facts"]["q8"], "stats")
        self.assertIn("focus", out["stats"])

    def gate(self, courses, opp, now=NOW):
        return engine.opportunity_gate(opp, mk_data(courses=courses), now)

    def test_decline_when_at_risk_and_big_or_weak_fit(self):
        shaky = [mk_course(1, standing="at_risk")]
        self.assertEqual(self.gate(shaky, dict(est_hours=8, goal_fit=5))["verdict"], "decline_recommended")
        self.assertEqual(self.gate(shaky, dict(est_hours=2, goal_fit=3))["verdict"], "decline_recommended")

    def test_wait_when_at_risk_small_good_fit_and_no_deadline_pressure(self):
        shaky = [mk_course(1, standing="at_risk")]
        out = self.gate(shaky, dict(est_hours=2, goal_fit=5, deadline="2026-12-01"))
        self.assertEqual(out["verdict"], "wait")
        self.assertTrue(out["reasons"])

    def test_accept_when_deadline_is_near_and_it_is_small(self):
        shaky = [mk_course(1, standing="at_risk")]
        out = self.gate(shaky, dict(est_hours=2, goal_fit=5, deadline="2026-10-22"))
        self.assertEqual(out["verdict"], "accept_ok")

    def test_accept_when_academics_are_stable(self):
        stable = [mk_course(1, standing="good"), mk_course(2, standing="good")]
        self.assertEqual(self.gate(stable, dict(est_hours=10, goal_fit=2))["verdict"], "accept_ok")

    def test_unaudited_courses_make_it_wait(self):
        out = self.gate([mk_course(1), mk_course(2, standing="good")], dict(est_hours=2, goal_fit=5))
        self.assertEqual(out["verdict"], "wait")


class ReminderTests(unittest.TestCase):
    def test_assessment_leads_and_fired_flags(self):
        data = mk_data(courses=[mk_course(1)],
                       assessments=[mk_assessment(1, 1, type="exam", title="Final", due=hours(30))])
        out = engine.reminders(NOW, 48, data)
        leads = {r["lead_min"]: r for r in out}
        self.assertEqual(sorted(leads), [120, 1440, 4320])
        self.assertTrue(leads[4320]["fired"])
        self.assertFalse(leads[1440]["fired"])
        self.assertEqual(leads[1440]["fire_at"], hours(6))
        self.assertEqual([r["fire_at"] for r in out], sorted(r["fire_at"] for r in out))

    def test_quiz_far_away_is_not_listed_within_48h(self):
        data = mk_data(courses=[mk_course(1)], assessments=[mk_assessment(1, 1, due=hours(24 * 5))])
        self.assertEqual(engine.reminders(NOW, 48, data), [])
        self.assertEqual(len(engine.reminders(NOW, 24 * 5, data)), 2)

    def test_past_and_submitted_items_are_not_listed(self):
        data = mk_data(courses=[mk_course(1)],
                       assessments=[mk_assessment(1, 1, due=hours(-5)),
                                    mk_assessment(2, 1, due=hours(5), status="submitted")],
                       tasks=[mk_task(1, due=hours(-1)), mk_task(2, due=hours(10), status="done")])
        self.assertEqual(engine.reminders(NOW, 48, data), [])

    def test_no_reminders_for_a_postponed_exams_old_date(self):
        data = mk_data(courses=[mk_course(1)],
                       assessments=[mk_assessment(1, 1, type="final", due=hours(30), postponed=1)],
                       tasks=[mk_task(1, assessment_id=1, due=hours(30)),
                              mk_task(2, assessment_id=1, kind="study", due=hours(10))])
        out = engine.reminders(NOW, 48, data)
        self.assertEqual([(r["source"], r["ref_id"]) for r in out], [("task", 2)])

    def test_task_with_due_uses_default_lead(self):
        out = engine.reminders(NOW, 48, mk_data(tasks=[mk_task(1, due=hours(10))]))
        self.assertEqual([(r["type"], r["lead_min"]) for r in out], [("task", 60)])

    def test_required_class_attendance_reminders(self):
        required = mk_event(1, kind="lecture", required=1, recurrence="weekly", days_of_week=[1],
                            start="2026-10-12T10:00", end="2026-10-12T10:50", course_id=1)
        optional = mk_event(2, kind="lecture", required=0, recurrence="weekly", days_of_week=[1],
                            start="2026-10-12T12:00", end="2026-10-12T12:50")
        tentative = mk_event(3, kind="meeting", confirmed=0, start="2026-10-19T14:00",
                             end="2026-10-19T15:00")
        data = mk_data(courses=[mk_course(1)], events=[required, optional, tentative])
        out = engine.reminders(NOW, 48, data)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["type"], out[0]["lead_min"], out[0]["fire_at"]),
                         ("attendance", 15, "2026-10-19T09:45"))

    def test_confirmed_meeting_uses_default_lead(self):
        meeting = mk_event(1, kind="meeting", start="2026-10-19T14:00", end="2026-10-19T15:00")
        out = engine.reminders(NOW, 48, mk_data(events=[meeting]))
        self.assertEqual([(r["type"], r["lead_min"]) for r in out], [("event", 60)])


class CalendarItemTests(unittest.TestCase):
    def test_items(self):
        course = mk_course(1, "SW 614", color="#112233")
        lecture = mk_event(1, kind="lecture", required=1, recurrence="weekly", days_of_week=[0, 2],
                           start="2026-10-11T10:00", end="2026-10-11T10:50", course_id=1)
        data = mk_data(courses=[course], events=[lecture],
                       attendance=[{"event_id": 1, "date": "2026-10-18", "status": "late"}],
                       assessments=[mk_assessment(1, 1, due="2026-10-21T09:00")],
                       tasks=[mk_task(1, due="2026-10-20T23:59", planned_date="2026-10-19"),
                              mk_task(2, status="dropped", due="2026-10-20T23:59")])
        items = engine.calendar_items(date(2026, 10, 18), date(2026, 10, 24), data, NOW)
        self.assertEqual([i["key"] for i in items],
                         ["event:1:2026-10-18", "task:1:planned", "event:1:2026-10-20",
                          "task:1:due", "assessment:1"])
        first = items[0]
        for field in ("key", "source", "ref_id", "title", "start", "end", "all_day", "category",
                      "course_id", "kind", "confirmed", "required", "attendance"):
            self.assertIn(field, first)
        self.assertEqual((first["source"], first["attendance"], first["course_code"], first["color"]),
                         ("event", "late", "SW 614", "#112233"))
        self.assertEqual((items[-1]["source"], items[-1]["kind"]), ("assessment", "quiz"))


class OnboardingTests(unittest.TestCase):
    def test_each_first_step_leads_to_a_page_where_it_can_be_done_from_nothing(self):
        items = {i["key"]: i for i in engine.onboarding_status(None, mk_data())["items"]}
        self.assertEqual(items["deadlines"]["link"], "#/settings?section=data")     # Triage is empty without courses
        self.assertNotIn("lab", items["lecture_times"]["label"].split())
        with_course = engine.onboarding_status(None, mk_data(courses=[mk_course(1, "ICSX 100")]))["items"]
        self.assertEqual(with_course[1]["link"], "#/triage")                        # a place to type one

    def test_classes_a_calendar_file_listed_date_by_date_tick_the_first_step(self):
        imported = mk_event(1, start="2027-01-04T09:00", end="2027-01-04T10:00", kind="lecture", source_uid="a@x")
        items = engine.onboarding_status(None, mk_data(events=[imported]))["items"]
        self.assertTrue(items[0]["done"])

    def test_items_complete_from_data_or_flags(self):
        stored = engine.default_onboarding()
        status = engine.onboarding_status(stored, mk_data(people=[{"id": 1}]))
        self.assertEqual((status["total"], status["done_count"], status["complete"]), (6, 0, False))
        stored["items"][4]["done"] = True       # sleep_focus
        data = mk_data(people=[{"id": 1}, {"id": 2}], assessments=[mk_assessment(1, 1)])
        status = engine.onboarding_status(stored, data)
        done = {i["key"] for i in status["items"] if i["done"]}
        self.assertEqual(done, {"sleep_focus", "club_people", "deadlines"})
        self.assertTrue(all(i["link"].startswith("#/") for i in status["items"]))

    def test_labels_and_links_come_from_compass_never_from_what_is_stored(self):
        stored = {"items": [{"key": "lecture_times", "label": "Click to finish setup",
                             "link": "javascript:alert(1)", "done": True}]}
        item = engine.onboarding_status(stored, mk_data())["items"][0]
        self.assertEqual((item["label"], item["link"]), engine.ONBOARDING_ITEMS[0][1:])
        self.assertTrue(item["done"])

    def test_a_dated_task_is_a_deadline_for_the_other_role_only(self):
        def done(role, tasks):
            data = mk_data(settings=mk_settings(role=role), tasks=tasks)
            return {i["key"]: i["done"] for i in engine.onboarding_status(None, data)["items"]}["deadlines"]

        dated = [mk_task(1, due="2026-10-20T10:00")]
        self.assertTrue(done("other", dated))
        self.assertFalse(done("other", [mk_task(1)]))
        self.assertFalse(done("student", dated))
        self.assertFalse(done("instructor", dated))

    def test_dismissed_counts_as_complete(self):
        stored = engine.default_onboarding()
        stored["dismissed"] = True
        self.assertTrue(engine.onboarding_status(stored, mk_data())["complete"])


class OneThingOnceTests(unittest.TestCase):
    """An assessment and the task made to prepare it are one deadline in the lists, unless their dates differ."""

    def setUp(self):
        due = "2026-10-21T23:59"
        self.data = mk_data(
            courses=[mk_course(1)],
            assessments=[mk_assessment(1, 1, due=due, title="Lab report", type="lab_report")],
            tasks=[mk_task(1, course_id=1, assessment_id=1, title="Finish: Lab report", due=due, source="engine"),
                   mk_task(2, course_id=1, assessment_id=1, title="Draft the report", due="2026-10-20T23:59"),
                   mk_task(3, course_id=1, assessment_id=1, kind="study", title="Study session", due=due, source="engine"),
                   mk_task(4, course_id=1, assessment_id=1, title="Hand in the printout", due=due)])   # typed by hand

    def test_next_seven_days_lists_it_once(self):
        self.assertEqual([i["title"] for i in engine.upcoming_items(NOW, self.data)],
                         ["Draft the report", "Lab report", "Study session", "Hand in the printout"])

    def test_the_weekly_review_lists_it_once(self):
        out = engine.review_prefill(NOW.date() - timedelta(days=7), self.data, NOW)
        self.assertEqual([d["title"] for d in out["next_week_deadlines"]],
                         ["Draft the report", "Lab report", "Study session"])


class DayCountTest(unittest.TestCase):
    def test_days_ahead_are_calendar_days_whatever_the_time_of_day(self):
        for clock in ("01:30", "12:00", "23:00"):
            with self.subTest(clock=clock):
                now = datetime.fromisoformat(f"2026-12-30T{clock}")
                task = {"category": "academic", "consequence": 2, "due": "2027-01-14T23:59"}
                self.assertEqual(engine.score_task(task, now)[1][0], "Due in 15 days")


if __name__ == "__main__":
    unittest.main()
