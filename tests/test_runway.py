"""The exam runway (V3-DESIGN D17): study sessions planned before an exam, midterm, final or quiz."""

import unittest
from datetime import datetime, timedelta
from unittest import mock

from app import actions, db, engine, runway
from app.recurrence import fmt_date, fmt_dt

NOW = datetime(2026, 10, 18, 9, 0)           # Sunday morning
D = lambda n: fmt_date(NOW.date() + timedelta(days=n))      # noqa: E731  the date n days from NOW


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)
        self.course = db.insert_row(self.conn, "courses", {"code": "SW 612", "title": "Hydraulics"}, NOW)
        self.other = db.insert_row(self.conn, "courses", {"code": "EC 605", "title": "Chemistry"}, NOW)

    def add(self, kind="midterm", days=12, title=None, hour="10:00", course=None, now=NOW, **kw):
        body = {"course_id": (course or self.course)["id"], "type": kind,
                "title": title or f"SW 612 {kind.title()}", "due": f"{D(days)}T{hour}", **kw}
        return db.insert_row(self.conn, "assessments", body, now)

    def sessions(self, assessment, status=None):
        sql = f"SELECT * FROM tasks WHERE assessment_id = ? AND {db.RUNWAY_TASK} "
        args = [assessment["id"]]
        if status:
            sql += "AND status = ? "
            args.append(status)
        return [dict(r) for r in self.conn.execute(sql + "ORDER BY planned_date, id", args)]

    def dates(self, assessment):
        return [s["planned_date"] for s in self.sessions(assessment)]

    def prepare(self, assessment):
        return [dict(r) for r in self.conn.execute(
            f"SELECT * FROM tasks WHERE assessment_id = ? AND {db.NOT_RUNWAY_TASK}", (assessment["id"],))]

    def update(self, assessment, now=NOW, **kw):
        return db.update_row(self.conn, "assessments", assessment["id"], kw, now)

    def busy_day(self, offset, start="08:00", end="23:59"):
        day = D(offset)
        db.insert_row(self.conn, "events", {"title": "Away", "kind": "event", "start": f"{day}T{start}",
                                            "end": f"{day}T{end}"}, NOW)


class NearestExamTests(Case):
    """Later exams added first must not leave the nearest one with nothing to study from."""

    def later(self, *days):
        return [self.add("final", days=d, title=f"Later {d}") for d in days]

    def per_day(self):
        rows = self.conn.execute(f"SELECT planned_date, COUNT(*) AS n FROM tasks WHERE {db.RUNWAY_TASK} GROUP BY planned_date")
        return {r["planned_date"]: r["n"] for r in rows}

    def test_tomorrows_exam_takes_a_slot_from_the_latest_one(self):
        a, b, c = self.later(5, 6, 7)
        self.assertEqual(self.per_day()[D(0)], 3)                    # today is full before tomorrow's exam is added
        nearest = self.add("final", days=1, title="Tomorrow")
        self.assertEqual(self.dates(nearest), [D(0)])
        self.assertEqual(runway.summary(self.conn, nearest["id"])["planned"], 1)
        self.assertNotIn(D(0), self.dates(c))                        # the latest exam gave up the slot
        self.assertEqual(len(self.dates(a)), 5)
        self.assertEqual(len(self.dates(b)), 5)
        self.assertTrue(all(n <= engine.MAX_PRIORITIES_PER_DAY for n in self.per_day().values()))

    def test_the_displaced_session_moves_to_a_free_day_of_its_own_exam(self):
        a, b, c = self.later(5, 6, 9)                                # the last one has free days left
        self.assertIn(D(0), self.dates(c))
        self.add("final", days=1, title="Tomorrow")
        days = self.dates(c)
        self.assertNotIn(D(0), days)
        self.assertEqual(len(days), 5)
        self.assertEqual(len(set(days)), 5)
        self.assertTrue(all(d < D(9) for d in days))

    def test_displaced_sessions_keep_numbering_in_date_order(self):
        a, b, c = self.later(5, 6, 7)
        self.add("final", days=1, title="Tomorrow")
        total = runway.SESSIONS["final"]
        titles = [s["title"] for s in self.sessions(c)]
        self.assertEqual(titles, [f"Study for Later 7 ({n} of {total})" for n in range(1, len(titles) + 1)])
        self.assertEqual(runway.summary(self.conn, c["id"])["planned"], len(titles))

    def test_a_session_moved_rescheduled_or_pinned_is_never_taken(self):
        a, b, c = self.later(5, 6, 7)
        ids = [self.sessions(x)[0]["id"] for x in (a, b, c)]
        db.update_row(self.conn, "tasks", ids[0], {"due": f"{D(3)}T12:00"}, NOW)            # edited by hand
        self.conn.execute("UPDATE tasks SET reschedule_count = 1 WHERE id = ?", (ids[1],))
        self.conn.execute("INSERT INTO day_plans (date, academic_task_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
                          (D(0), ids[2], fmt_dt(NOW), fmt_dt(NOW)))
        nearest = self.add("final", days=1, title="Tomorrow")
        self.assertEqual(self.sessions(nearest), [])
        self.assertEqual([self.sessions(x)[0]["id"] for x in (a, b, c)], ids)

    def test_an_earlier_exam_is_never_robbed_for_a_later_one(self):
        self.later(5, 6, 7)
        before = self.per_day()
        late = self.add("quiz", days=2, title="Quiz")                # D0 and D1 are its only days; D1 has room
        self.assertEqual(len(self.sessions(late)), 1)
        self.assertEqual(self.per_day()[D(0)], before[D(0)])

    def test_a_later_exam_never_loses_its_only_session(self):
        for n in range(3):
            self.add("quiz", days=1, title=f"Quiz {n}")
        nearest = self.add("final", days=1, title="Tomorrow")
        self.assertEqual(self.sessions(nearest), [])

    def test_nothing_is_moved_when_the_nearest_exam_has_room(self):
        a = self.add("final", days=6, title="Later 6")
        before = self.dates(a)
        nearest = self.add("final", days=1, title="Tomorrow")
        self.assertEqual(self.dates(nearest), [D(0)])
        self.assertEqual(self.dates(a), before)


class CountsAndWindowsTests(Case):
    def test_how_many_sessions_for_each_type(self):
        for kind, expected, days in (("final", 5, 20), ("midterm", 4, 40), ("exam", 4, 60), ("quiz", 2, 80)):
            a = self.add(kind, days=days, title=f"SW 612 {kind}")
            self.assertEqual(len(self.sessions(a)), expected, kind)
        self.assertEqual(runway.SESSIONS, {"final": 5, "midterm": 4, "exam": 4, "quiz": 2})

    def test_other_types_get_none(self):
        for kind in ("assignment", "lab_report", "project", "presentation", "other"):
            a = self.add(kind, days=12, title=f"x {kind}")
            self.assertEqual(self.sessions(a), [], kind)
            self.assertIsNone(runway.summary(self.conn, a["id"]), kind)

    def test_session_fields(self):
        a = self.add("midterm", days=12)
        rows = self.sessions(a)
        self.assertEqual([r["title"] for r in rows], [f"Study for SW 612 Midterm ({n} of 4)" for n in (1, 2, 3, 4)])
        for r in rows:
            self.assertEqual((r["kind"], r["category"], r["source"], r["status"]), ("study", "academic", "engine", "todo"))
            self.assertEqual((r["course_id"], r["assessment_id"], r["estimate_min"]), (self.course["id"], a["id"], 50))
            self.assertEqual(r["due"], f"{r['planned_date']}T23:59")
            self.assertEqual(r["consequence"], 4)
        quiz = self.add("quiz", days=12, title="SW 612 Quiz 1")
        self.assertEqual({r["consequence"] for r in self.sessions(quiz)}, {3})

    def test_the_session_length_is_block_max(self):
        db.set_settings(self.conn, {"block_max": 40})
        a = self.add("quiz", days=12)
        self.assertEqual({r["estimate_min"] for r in self.sessions(a)}, {40})

    def test_a_final_starts_ten_days_before_a_midterm_seven_a_quiz_three(self):
        for kind, window, exam in (("final", 10, 30), ("midterm", 7, 50), ("exam", 7, 70), ("quiz", 3, 90)):
            a = self.add(kind, days=exam, title=f"SW 612 {kind}")
            days = self.dates(a)
            self.assertEqual(days[0], D(exam - window), kind)             # the first session is on the first day
            self.assertEqual(days[-1], D(exam - 1), kind)                 # the last is the day before

    def test_nothing_before_today(self):
        a = self.add("final", days=4, title="SW 612 Final")
        self.assertTrue(all(d >= D(0) for d in self.dates(a)))
        self.assertEqual(self.dates(a), [D(0), D(1), D(2), D(3)])         # four days left for five sessions: one a day

    def test_never_on_or_after_the_exam_day(self):
        a = self.add("midterm", days=12, hour="08:30")
        self.assertTrue(all(d < D(12) for d in self.dates(a)))
        tomorrow = self.add("quiz", days=1, title="SW 612 Quiz 2")
        self.assertEqual(self.dates(tomorrow), [D(0)])
        today = self.add("quiz", days=0, hour="15:00", title="SW 612 Quiz 3")
        self.assertEqual(self.sessions(today), [])
        self.assertEqual(runway.summary(self.conn, today["id"])["planned"], 0)

    def test_sessions_are_spread_not_bunched(self):
        a = self.add("midterm", days=20)
        days = self.dates(a)
        self.assertEqual(days, [D(13), D(15), D(17), D(19)])               # 7 days: the 1st, 3rd, 5th and last
        gaps = [(runway.parse_date(b) - runway.parse_date(x)).days for x, b in zip(days, days[1:])]
        self.assertTrue(all(g >= 1 for g in gaps))
        self.assertEqual(len(set(days)), len(days))                        # at most one a day

    def test_spread_helper(self):
        days = [f"2026-11-{n:02d}" for n in range(1, 8)]
        self.assertEqual(runway.spread(days, 4), ["2026-11-01", "2026-11-03", "2026-11-05", "2026-11-07"])
        self.assertEqual(runway.spread(days, 2), ["2026-11-01", "2026-11-07"])
        self.assertEqual(runway.spread(days, 1), ["2026-11-07"])
        self.assertEqual(runway.spread(days[:3], 5), days[:3])
        self.assertEqual(runway.spread([], 3), [])
        self.assertEqual(runway.spread(days, 0), [])


class CapacityTests(Case):
    def test_a_day_with_no_free_time_is_skipped(self):
        self.busy_day(18, start="08:00", end="23:59")
        a = self.add("midterm", days=20)
        self.assertNotIn(D(18), self.dates(a))
        self.assertEqual(len(self.sessions(a)), 4)

    def test_fewer_sessions_rather_than_an_overloaded_day(self):
        for offset in range(13, 19):                  # the last six days before the exam are taken
            self.busy_day(offset)
        a = self.add("midterm", days=20)
        self.assertEqual(self.dates(a), [D(19)])
        marker = runway.summary(self.conn, a["id"])
        self.assertEqual((marker["wanted"], marker["planned"]), (4, 1))

    def test_a_day_with_three_priorities_is_full(self):
        for n in range(3):
            db.insert_row(self.conn, "tasks", {"title": f"T{n}", "category": "academic", "planned_date": D(19)}, NOW)
        a = self.add("quiz", days=20, title="SW 612 Quiz 1")
        self.assertNotIn(D(19), self.dates(a))
        self.assertEqual(len(self.sessions(a)), 2)

    def test_capacity_left_after_other_planned_work(self):
        db.set_settings(self.conn, {"max_planned_ratio": 0.2})
        day = NOW.date() + timedelta(days=19)
        capacity = engine.day_capacity(day, db.load_data(self.conn))[1]
        self.assertTrue(150 <= capacity < 200, capacity)
        db.insert_row(self.conn, "tasks", {"title": "Big", "category": "academic", "planned_date": D(19),
                                           "estimate_min": 150}, NOW)
        a = self.add("quiz", days=20, title="SW 612 Quiz 1")
        self.assertEqual(self.dates(a), [D(17), D(18)])                   # D(19) has 20 minutes left: no room for 50

    def test_no_day_is_planned_past_sixty_percent(self):
        for kind, days in (("final", 12), ("midterm", 9), ("exam", 9), ("quiz", 5), ("quiz", 6)):
            self.add(kind, days=days, title=f"SW 612 {kind} {days}")
        data = db.load_data(self.conn)
        counts, minutes = engine._planned_load(data, None)
        for day, planned in minutes.items():
            capacity = engine.day_capacity(runway.parse_date(day), data)[1]
            self.assertLessEqual(planned, capacity, day)
            self.assertLessEqual(counts[day], engine.MAX_PRIORITIES_PER_DAY, day)

    def test_today_only_counts_the_time_still_ahead(self):
        late = datetime(2026, 10, 18, 23, 40)
        a = self.add("quiz", days=3, title="SW 612 Quiz 1", now=late)
        self.assertNotIn(D(0), self.dates(a))                              # fifty minutes do not fit before 00:30
        self.assertEqual(self.dates(a), [D(1), D(2)])

    def test_the_sessions_compete_as_normal_academic_tasks(self):
        a = self.add("final", days=8, title="SW 612 Final")
        data = db.load_data(self.conn)
        day = NOW.date() + timedelta(days=1)
        shown = engine.suggest_day(day, NOW, data)["suggestions"]["academic"]
        self.assertLessEqual(len(shown), engine.MAX_PRIORITIES_PER_DAY)
        titles = [s["task"]["title"] for s in shown]
        self.assertTrue(any(t.startswith("Study for SW 612 Final") for t in titles), titles)
        self.assertEqual(len(self.prepare(a)), 1)


class MovingAndCancellingTests(Case):
    def test_moving_the_exam_plans_the_open_sessions_again(self):
        a = self.add("midterm", days=12)
        before = self.dates(a)
        self.update(a, due=f"{D(20)}T10:00")
        after = self.dates(a)
        self.assertEqual(len(after), 4)
        self.assertNotEqual(before, after)
        self.assertTrue(all(d < D(20) and d >= D(13) for d in after), after)
        self.assertEqual([s["title"] for s in self.sessions(a)][0], "Study for SW 612 Midterm (1 of 4)")

    def test_done_sessions_stay_and_count(self):
        a = self.add("midterm", days=12)
        first = self.sessions(a)[0]
        self.conn.execute("UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?", ("2026-10-18T10:00", first["id"]))
        self.update(a, due=f"{D(20)}T10:00")
        rows = self.sessions(a)
        self.assertEqual(len(rows), 4)                                    # 1 done + 3 new
        self.assertEqual(rows[0]["id"], first["id"])
        self.assertEqual(rows[0]["status"], "done")
        titles = sorted(r["title"] for r in rows)
        self.assertEqual(titles, [f"Study for SW 612 Midterm ({n} of 4)" for n in (1, 2, 3, 4)])
        self.assertEqual(len(self.sessions(a, "todo")), 3)

    def test_an_edit_that_does_not_move_it_leaves_the_plan_alone(self):
        a = self.add("midterm", days=12)
        before = [(s["id"], s["planned_date"]) for s in self.sessions(a)]
        self.update(a, weight=30, notes="chapters 1-4")
        self.assertEqual([(s["id"], s["planned_date"]) for s in self.sessions(a)], before)

    def test_a_session_moved_by_hand_stays_where_it_was_put(self):
        a = self.add("midterm", days=12)
        s = self.sessions(a)[1]
        self.conn.execute("UPDATE tasks SET planned_date = ? WHERE id = ?", (D(2), s["id"]))
        self.update(a, weight=10)
        self.assertEqual(self.conn.execute("SELECT planned_date FROM tasks WHERE id = ?", (s["id"],)).fetchone()[0], D(2))

    def test_a_new_title_and_course_are_followed(self):
        a = self.add("midterm", days=12)
        self.update(a, title="SW 612 Midterm 1", course_id=self.other["id"])
        rows = self.sessions(a)
        self.assertEqual([r["title"] for r in rows],
                         [f"Study for SW 612 Midterm 1 ({n} of 4)" for n in (1, 2, 3, 4)])
        self.assertEqual({r["course_id"] for r in rows}, {self.other["id"]})

    def test_a_type_change_plans_for_the_new_type(self):
        a = self.add("quiz", days=12, title="SW 612 Test")
        self.assertEqual(len(self.sessions(a)), 2)
        self.update(a, type="final")
        self.assertEqual(len(self.sessions(a)), 5)
        self.update(a, type="assignment")
        self.assertEqual(self.sessions(a), [])
        self.assertIsNone(runway.summary(self.conn, a["id"]))

    def test_submitted_graded_excused_and_missed_drop_the_open_sessions(self):
        for status in ("submitted", "graded", "excused", "missed"):
            a = self.add("midterm", days=12, title=f"SW 612 {status}")
            self.assertEqual(len(self.sessions(a)), 4)
            self.update(a, status=status)
            self.assertEqual(self.sessions(a), [], status)

    def test_submitting_does_not_mark_sessions_done_and_keeps_the_ones_that_were(self):
        a = self.add("midterm", days=12)
        first = self.sessions(a)[0]
        self.conn.execute("UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?", ("2026-10-18T10:00", first["id"]))
        self.update(a, status="submitted")
        self.assertEqual([s["id"] for s in self.sessions(a)], [first["id"]])
        self.assertEqual([p["status"] for p in self.prepare(a)], ["done"])     # its own task closes as before

    def test_back_to_upcoming_plans_again(self):
        a = self.add("midterm", days=12)
        self.update(a, status="missed")
        self.assertEqual(self.sessions(a), [])
        self.update(a, status="upcoming")
        self.assertEqual(len(self.sessions(a)), 4)

    def test_an_exam_that_is_past_loses_its_open_sessions(self):
        a = self.add("quiz", days=3, title="SW 612 Quiz 1")
        self.assertEqual(len(self.sessions(a)), 2)
        later = NOW + timedelta(days=5)
        self.update(a, now=later, weight=5)
        self.assertEqual(self.sessions(a), [])

    def test_deleting_the_assessment_deletes_the_open_sessions_only(self):
        a = self.add("midterm", days=12)
        first = self.sessions(a)[0]
        self.conn.execute("UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?", ("2026-10-18T10:00", first["id"]))
        db.delete_row(self.conn, "assessments", a["id"])
        left = [dict(r) for r in self.conn.execute("SELECT id, assessment_id, status FROM tasks")]
        self.assertEqual(left, [{"id": first["id"], "assessment_id": None, "status": "done"}])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM runway").fetchone()[0], 0)

    def test_deleting_the_course_deletes_the_sessions(self):
        self.add("midterm", days=12)
        db.delete_row(self.conn, "courses", self.course["id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)


class PrepareTaskTests(Case):
    def test_the_prepare_task_is_untouched_by_planning_and_moving(self):
        a = self.add("midterm", days=12)
        prepare = self.prepare(a)
        self.assertEqual([p["title"] for p in prepare], ["Prepare: SW 612 Midterm"])
        self.update(a, weight=10)
        self.assertEqual(self.prepare(a)[0]["due"], a["due"])
        self.update(a, due=f"{D(20)}T10:00")
        moved = self.prepare(a)
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0]["id"], prepare[0]["id"])
        self.assertEqual(moved[0]["due"], f"{D(20)}T10:00")               # it follows the exam as before
        for s in self.sessions(a):
            self.assertNotEqual(s["due"], f"{D(20)}T10:00")              # the sessions do not

    def test_a_manual_study_task_linked_to_the_exam_is_not_a_session(self):
        a = self.add("midterm", days=12)
        mine = db.insert_row(self.conn, "tasks", {"title": "Past papers", "category": "academic", "kind": "study",
                                                  "assessment_id": a["id"], "planned_date": D(2)}, NOW)
        self.update(a, due=f"{D(20)}T10:00")
        row = db.get_row(self.conn, "tasks", mine["id"])
        self.assertEqual((row["status"], row["planned_date"]), ("todo", D(2)))
        self.update(a, status="missed")
        self.assertEqual(db.get_row(self.conn, "tasks", mine["id"])["status"], "dropped")     # as for any linked task

    def test_back_to_upcoming_reopens_the_prepare_task_not_a_session(self):
        a = self.add("midterm", days=12)
        self.update(a, status="submitted")
        self.assertEqual([p["status"] for p in self.prepare(a)], ["done"])
        self.update(a, status="upcoming")
        self.assertEqual([p["status"] for p in self.prepare(a)], ["todo"])
        self.assertEqual(len(self.sessions(a)), 4)


class ExistingAssessmentsTests(Case):
    def old(self, **kw):
        """An assessment that was there before the runway existed: inserted with planning switched off."""
        with mock.patch("app.runway.sync_assessment", lambda *a, **k: None):
            return self.add(**kw)

    def test_old_assessments_are_not_planned_silently(self):
        a = self.old(kind="midterm", days=12)
        self.update(a, weight=10)
        self.update(a, due=f"{D(14)}T10:00")
        self.assertEqual(self.sessions(a), [])

    def test_the_offer_lists_them_and_the_button_plans_them_once(self):
        a = self.old(kind="midterm", days=12, title="SW 612 Midterm")
        b = self.old(kind="quiz", days=6, title="SW 612 Quiz 1")
        self.old(kind="assignment", days=5, title="SW 612 Assignment 1")
        self.old(kind="midterm", days=-3, title="SW 612 Old midterm", now=NOW - timedelta(days=30))
        offer = runway.offer(self.conn, NOW)
        self.assertEqual((offer["count"], [i["id"] for i in offer["items"]]), (2, [b["id"], a["id"]]))
        self.assertEqual([i["sessions"] for i in offer["items"]], [2, 4])
        result = runway.plan_existing(self.conn, NOW)
        self.assertEqual((result["count"], result["sessions"]), (2, 6))
        self.assertEqual(len(self.sessions(a)), 4)
        self.assertEqual(len(self.sessions(b)), 2)
        self.assertEqual(runway.offer(self.conn, NOW)["count"], 0)
        self.assertEqual(runway.plan_existing(self.conn, NOW), {"count": 0, "sessions": 0, "items": []})
        self.assertEqual(len(self.sessions(a)), 4)                       # not a second set

    def test_after_the_button_the_plan_follows_the_exam(self):
        a = self.old(kind="midterm", days=12)
        runway.plan_existing(self.conn, NOW)
        self.update(a, due=f"{D(20)}T10:00")
        self.assertTrue(all(d >= D(13) for d in self.dates(a)))
        self.assertEqual(len(self.sessions(a)), 4)

    def test_each_exam_sees_the_capacity_the_one_before_took(self):
        for n in range(3):
            self.old(kind="quiz", days=2, title=f"SW 612 Quiz {n}")
        runway.plan_existing(self.conn, NOW)
        counts, _ = engine._planned_load(db.load_data(self.conn), None)
        self.assertTrue(all(c <= engine.MAX_PRIORITIES_PER_DAY for c in counts.values()))


class EveryRouteTests(Case):
    """The runway hangs off the database layer, so every way of adding an assessment gets it."""

    def test_tell_compass_adds_the_exam_with_sessions_and_undo_removes_them(self):
        log = actions.create_proposal(self.conn, NOW, "tell", "quiz", [
            {"op": "add_assessment", "fields": {"course_id": self.course["id"], "type": "midterm",
                                                "title": "Midterm 2", "date": D(12), "time": "10:00"}}])
        result = actions.apply_proposal(self.conn, NOW, log, [{"key": "1", "checked": True}])
        self.assertTrue(result["undo_available"])
        a = db.select_rows(self.conn, "assessments")[0]
        self.assertEqual(len(self.sessions(a)), 4)
        self.assertEqual(len(self.prepare(a)), 1)
        undone = actions.undo_log(self.conn, NOW, log)
        self.assertEqual(undone["kept"], [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM runway").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)

    def test_the_preview_says_sessions_will_be_planned(self):
        checked = actions.validate("add_assessment", {"course_id": self.course["id"], "type": "final", "title": "Final",
                                                       "date": D(12), "time": "09:00"}, self.conn, NOW)
        self.assertIn("Also plans up to 5 study sessions before it", checked["notes"])
        other = actions.validate("add_assessment", {"course_id": self.course["id"], "type": "assignment",
                                                     "title": "A1", "date": D(12)}, self.conn, NOW)
        self.assertFalse([n for n in other["notes"] if "study" in n])

    def test_the_ics_import_plans_too(self):
        from app import icsio
        text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:q1@x\r\nSUMMARY:SW 612 Quiz 5\r\n"
                f"DTSTART:{(NOW + timedelta(days=9)).strftime('%Y%m%d')}T100000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        plan = icsio.plan_import(icsio.parse_ics(text), db.select_rows(self.conn, "courses"), {}, None)
        for fields in plan["creates"]:
            db.insert_row(self.conn, "assessments", fields, NOW)
        a = db.select_rows(self.conn, "assessments")[0]
        self.assertEqual(len(self.sessions(a)), 2)


if __name__ == "__main__":
    unittest.main()
