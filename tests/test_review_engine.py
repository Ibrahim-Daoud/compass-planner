"""Regression tests for the reviewed backend defects (engine side)."""

import unittest
from datetime import datetime, timedelta

from app import engine
from app import recurrence as rc
from tests.support import (NOW, mk_assessment, mk_course, mk_data, mk_event, mk_settings,
                           mk_task)

TODAY = NOW.date()      # Sunday 2026-10-18


def hours(h):
    return rc.fmt_dt(NOW + timedelta(hours=h))


def occ_for(events, day=TODAY, settings=None):
    s = settings or mk_settings()
    return rc.expand_events(events, day - timedelta(days=1), day + timedelta(days=1), s["term_end"])


def monday_class(eid=10, **kw):
    base = dict(course_id=1, kind="lecture", required=1, recurrence="weekly", days_of_week=[1],
                start="2026-10-12T10:00", end="2026-10-12T10:50")      # Mondays
    base.update(kw)
    return mk_event(eid, **base)


def absent(event_id, day):
    return {"event_id": event_id, "date": day, "status": "absent"}


class AbsenceCountTests(unittest.TestCase):
    def test_only_required_events_count(self):
        course = mk_course(1, absences_baseline=1)
        events = [monday_class(10), monday_class(11, required=0)]
        att = [absent(10, "2026-10-12"), absent(11, "2026-10-12")]
        self.assertEqual(engine.absence_count(course, events, att), 2)      # baseline + event 10 only

    def test_rows_on_dates_that_are_no_longer_occurrences_do_not_count(self):
        course = mk_course(1)
        att = [absent(10, "2026-10-12"),      # Monday: real
               absent(10, "2026-10-14"),      # Wednesday: the class moved away from Wednesdays
               absent(10, "2026-11-09")]      # after repeat_until
        event = monday_class(10, repeat_until="2026-11-02")
        self.assertEqual(engine.absence_count(course, [event], att), 1)

    def test_rows_return_when_the_class_moves_back(self):
        course = mk_course(1)
        att = [absent(10, "2026-10-14")]
        wed = monday_class(10, days_of_week=[3])
        mon = monday_class(10, days_of_week=[1])
        self.assertEqual(engine.absence_count(course, [wed], att), 1)
        self.assertEqual(engine.absence_count(course, [mon], att), 0)

    def test_rows_before_the_event_starts_or_after_term_end_do_not_count(self):
        course = mk_course(1)
        event = monday_class(10)
        att = [absent(10, "2026-10-05"), absent(10, "2026-10-19"), absent(10, "2026-12-21")]
        self.assertEqual(engine.absence_count(course, [event], att, term_end="2026-12-17"), 1)

    def test_one_off_event_counts_only_on_its_own_date(self):
        course = mk_course(1)
        event = mk_event(10, course_id=1, required=1, start="2026-10-18T10:00", end="2026-10-18T11:00")
        att = [absent(10, "2026-10-18"), absent(10, "2026-10-19")]
        self.assertEqual(engine.absence_count(course, [event], att), 1)

    def test_build_context_uses_the_term_end_setting(self):
        data = mk_data(courses=[mk_course(1, absence_limit=6)], events=[monday_class(10)],
                       attendance=[absent(10, "2026-10-12"), absent(10, "2026-12-21")])
        ctx = engine.build_context(data, NOW)
        self.assertEqual(ctx["risk"][1]["absences"], 1)


class AbsenceRiskTests(unittest.TestCase):
    def level(self, absences, limit):
        return engine.course_risk(mk_course(1, absence_limit=limit), absences, [], NOW)["level"]

    def test_thresholds_for_small_and_large_limits(self):
        table = {
            1: {0: "low", 1: "critical"},
            2: {0: "low", 1: "high", 2: "critical"},
            3: {1: "low", 2: "high", 3: "critical"},
            4: {1: "low", 2: "medium", 3: "high", 4: "critical"},
            6: {2: "low", 3: "medium", 4: "medium", 5: "high", 6: "critical"},
            8: {3: "low", 4: "medium", 5: "medium", 6: "high", 7: "high", 8: "critical"},
            10: {4: "low", 5: "medium", 7: "medium", 8: "high", 10: "critical"},
        }
        for limit, cases in table.items():
            for absences, expected in cases.items():
                self.assertEqual(self.level(absences, limit), expected, f"{absences} of {limit}")

    def test_reason_shows_at_medium_and_high(self):
        medium = engine.course_risk(mk_course(1, absence_limit=6), 4, [], NOW)
        self.assertEqual((medium["level"], medium["reasons"]), ("medium", ["4 of 6 absences used (2 left)"]))
        high = engine.course_risk(mk_course(1, absence_limit=6), 5, [], NOW)
        self.assertEqual((high["level"], high["reasons"]), ("high", ["5 of 6 absences used (1 left)"]))

    def test_critical_keeps_its_own_reason(self):
        r = engine.course_risk(mk_course(1, absence_limit=6), 6, [], NOW)
        self.assertEqual(r["reasons"], ["Absences at the limit (6/6)"])


class PastDueAssessmentTests(unittest.TestCase):
    def test_upcoming_but_past_due_raises_to_high_with_reason(self):
        quiz = mk_assessment(1, 1, title="SW 612 Quiz 3", due=hours(-30))
        r = engine.course_risk(mk_course(1, standing="good"), 0, [quiz], NOW)
        self.assertEqual(r["level"], "high")
        self.assertIn("SW 612 Quiz 3 is past due: mark it submitted or missed", r["reasons"])

    def test_marked_assessments_do_not_count(self):
        rows = [mk_assessment(i, 1, due=hours(-30), status=s)
                for i, s in enumerate(("submitted", "graded", "excused"), 1)]
        self.assertEqual(engine.course_risk(mk_course(1, standing="good"), 0, rows, NOW)["level"], "low")

    def test_does_not_hide_a_critical_level(self):
        quiz = mk_assessment(1, 1, due=hours(-30))
        r = engine.course_risk(mk_course(1, standing="critical"), 0, [quiz], NOW)
        self.assertEqual(r["level"], "critical")

    def test_today_payload_lists_them(self):
        data = mk_data(
            courses=[mk_course(1, "SW 612"), mk_course(2, "OLD 1", archived=1)],
            assessments=[mk_assessment(5, 1, title="SW 612 Quiz 3", due=hours(-30), weight=10),
                         mk_assessment(4, 1, title="Earlier", type="assignment", due=hours(-80)),
                         mk_assessment(6, 1, title="Future", due=hours(30)),
                         mk_assessment(7, 1, title="Done", due=hours(-30), status="submitted"),
                         mk_assessment(8, 2, title="Archived course", due=hours(-30))])
        out = engine.today_payload(TODAY, NOW, data)["past_due_assessments"]
        self.assertEqual([r["assessment_id"] for r in out], [4, 5])             # oldest first
        self.assertEqual(out[1], {"assessment_id": 5, "course_id": 1, "course_code": "SW 612",
                                  "title": "SW 612 Quiz 3", "type": "quiz",
                                  "due": rc.fmt_dt(NOW + timedelta(hours=-30)), "weight": 10})
        self.assertEqual(engine.today_payload(TODAY, NOW, mk_data())["past_due_assessments"], [])


class AllDayCapacityTests(unittest.TestCase):
    def slots(self, events, day=TODAY):
        s = mk_settings()
        return engine.free_slots(day, occ_for(list(events), day, s), s)

    def all_day(self, eid=1, **kw):
        base = dict(start="2026-10-18T00:00", end="2026-10-18T23:59", all_day=1, kind="event",
                    title="Retreat")
        base.update(kw)
        return mk_event(eid, **base)

    def test_confirmed_all_day_removes_the_whole_day(self):
        for kind in ("event", "personal", "work", "course"):
            self.assertEqual(self.slots([self.all_day(kind=kind)]), [], kind)

    def test_tentative_all_day_is_ignored(self):
        self.assertEqual(self.slots([self.all_day(confirmed=0)]), self.slots([]))

    def test_other_kinds_stay_as_they_were(self):
        for kind in ("meeting", "lecture", "exam"):
            self.assertEqual(self.slots([self.all_day(kind=kind)]), self.slots([]), kind)

    def test_multi_day_all_day_covers_each_day_only(self):
        ev = self.all_day(start="2026-10-18T00:00", end="2026-10-19T23:59")
        self.assertEqual(self.slots([ev], TODAY), [])
        self.assertEqual(self.slots([ev], TODAY + timedelta(days=1)), [])
        self.assertNotEqual(self.slots([ev], TODAY + timedelta(days=2)), [])
        self.assertNotEqual(self.slots([ev], TODAY - timedelta(days=1)), [])

    def test_suggest_day_is_heavy_with_the_all_day_reason(self):
        out = engine.suggest_day(TODAY, NOW, mk_data(events=[self.all_day()]))
        self.assertEqual(out["free_slots"], [])
        self.assertEqual((out["free_min"], out["capacity_min"], out["blocks"]), (0, 0, []))
        self.assertEqual(out["load"], {"level": "heavy", "reasons": ["All-day: Retreat"]})

    def test_capacity_of_that_day_is_zero_for_rescheduling(self):
        data = mk_data(events=[self.all_day(start="2026-10-19T00:00", end="2026-10-19T23:59")])
        self.assertEqual(engine.day_capacity(TODAY + timedelta(days=1), data), (0, 0))


class ReminderLeadTests(unittest.TestCase):
    def test_empty_list_means_no_reminders(self):
        leads = {"exam": [60], "quiz": [], "default": [30]}
        settings = mk_settings(reminder_leads=leads)
        self.assertEqual(engine.leads_for(settings, "quiz"), [])
        self.assertEqual(engine.leads_for(settings, "exam"), [60])
        self.assertEqual(engine.leads_for(settings, "assignment"), [30])      # missing key: default

    def test_lectures_with_no_leads_make_no_reminders(self):
        settings = mk_settings(reminder_leads={"lecture": [], "default": [60]})
        lecture = monday_class(10, start="2026-10-19T10:00", end="2026-10-19T10:50")
        data = mk_data(settings=settings, courses=[mk_course(1)], events=[lecture])
        self.assertEqual(engine.reminders(NOW, 48, data), [])


class AssessmentTaskFieldTests(unittest.TestCase):
    def fields(self, **kw):
        return engine.assessment_task_fields(mk_assessment(7, 3, title="SW 612 Quiz 3", **kw))

    def test_quiz(self):
        f = self.fields(type="quiz", weight=5, due="2026-10-25T10:00")
        self.assertEqual(f, {"title": "Prepare: SW 612 Quiz 3", "category": "academic", "course_id": 3,
                             "assessment_id": 7, "kind": "exam_prep", "due": "2026-10-25T10:00",
                             "consequence": 4, "estimate_min": 30, "source": "engine"})

    def test_exams_are_consequence_5_and_50_minutes(self):
        for kind in ("exam", "midterm", "final"):
            f = self.fields(type=kind)
            self.assertEqual((f["consequence"], f["estimate_min"], f["kind"], f["title"][:8]),
                             (5, 50, "exam_prep", "Prepare:"), kind)

    def test_submissions_use_finish_and_assignment_kind(self):
        for kind in ("assignment", "lab_report", "project"):
            f = self.fields(type=kind)
            self.assertEqual((f["title"], f["kind"], f["estimate_min"], f["consequence"]),
                             ("Finish: SW 612 Quiz 3", "assignment", 60, 4), kind)

    def test_weight_of_20_raises_consequence(self):
        self.assertEqual(self.fields(type="quiz", weight=20)["consequence"], 5)
        self.assertEqual(self.fields(type="quiz", weight=19.9)["consequence"], 4)

    def test_presentation_is_prepared(self):
        f = self.fields(type="presentation")
        self.assertEqual((f["title"][:8], f["estimate_min"]), ("Prepare:", 60))

    def test_which_assessments_want_a_task(self):
        self.assertTrue(engine.assessment_wants_task(mk_assessment(1, 1, type="project")))
        self.assertFalse(engine.assessment_wants_task(mk_assessment(1, 1, type="other")))
        self.assertFalse(engine.assessment_wants_task(mk_assessment(1, 1, status="submitted")))


class WeekStatsDoneTaskTests(unittest.TestCase):
    WEEK = "2026-10-11"
    NOW_END = datetime(2026, 10, 17, 22, 0)

    def stats(self, tasks, sessions=()):
        data = mk_data(tasks=list(tasks), focus_sessions=list(sessions))
        return engine.week_stats(self.WEEK, data, now=self.NOW_END)["targets"]

    def session(self, sid, task_id, minutes=30, started="2026-10-14T20:00", **kw):
        base = dict(id=sid, task_id=task_id, course_id=None, category="career", started_at=started,
                    minutes=minutes, completed=1, note="")
        base.update(kw)
        return base

    def test_done_habit_tasks_count(self):
        tasks = [mk_task(1, title="Spanish practice session", category="career", status="done",
                         completed_at="2026-10-14T21:00"),
                 mk_task(2, title="First aid reading", category="career", status="done",
                         completed_at="2026-10-15T21:00")]
        out = self.stats(tasks)
        self.assertEqual(out["skill_sessions"]["count"], 1)

    def test_not_counted_when_wrong_week_category_status_or_title(self):
        tasks = [mk_task(1, title="Spanish a", category="career", status="done", completed_at="2026-10-04T21:00"),
                 mk_task(2, title="Spanish b", category="academic", status="done", completed_at="2026-10-14T21:00"),
                 mk_task(3, title="Spanish c", category="career", status="todo"),
                 mk_task(4, title="Decision on training", category="career", status="done",
                         completed_at="2026-10-14T21:00"),       # does not mention the habit
                 mk_task(5, title="spanish lowercase", category="career", status="done",
                         completed_at="2026-10-14T21:00")]
        out = self.stats(tasks)
        self.assertEqual(out["skill_sessions"]["count"], 1)

    def test_session_and_its_done_task_are_one_session(self):
        task = mk_task(1, title="Spanish practice", category="career", status="done",
                       completed_at="2026-10-14T21:00")
        out = self.stats([task], [self.session(1, 1)])
        self.assertEqual(out["skill_sessions"]["count"], 1)

    def test_unlinked_session_and_done_task_are_two(self):
        task = mk_task(1, title="Spanish practice", category="career", status="done",
                       completed_at="2026-10-14T21:00")
        out = self.stats([task], [self.session(1, None, note="spanish lab")])
        self.assertEqual(out["skill_sessions"]["count"], 2)

    def test_short_unfinished_session_does_not_hide_the_done_task(self):
        task = mk_task(1, title="Spanish practice", category="career", status="done",
                       completed_at="2026-10-14T21:00")
        out = self.stats([task], [self.session(1, 1, minutes=5, completed=0)])
        self.assertEqual(out["skill_sessions"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
