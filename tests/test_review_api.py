"""Regression tests for the reviewed backend defects (HTTP API)."""

import threading
from unittest import mock

from tests.test_api import ApiCase

DEFAULT_LEADS = {"exam": [4320, 1440, 120], "quiz": [1440, 120], "assignment": [2880, 720, 120],
                 "lecture": [15], "default": [60]}


class Helpers(ApiCase):
    def put(self, path, body):
        return self.request("PUT", path, body)

    def class_event(self, course, **kw):
        body = {"title": "Lecture", "course_id": course["id"], "kind": "lecture",
                "start": "2026-10-12T10:00", "end": "2026-10-12T10:50",      # a Monday
                "recurrence": "weekly", "days_of_week": [1], **kw}
        return self.ok(self.post("/api/events", body), 201)

    def mark(self, event, day, status="absent"):
        return self.ok(self.put("/api/attendance", {"event_id": event["id"], "date": day, "status": status}))

    def risk_of(self, course):
        return next(r for r in self.ok(self.get("/api/risk")) if r["course_id"] == course["id"])

    def new_assessment(self, course, **kw):
        body = {"course_id": course["id"], "title": "XX Quiz 3", "type": "quiz",
                "due": "2026-10-25T12:00", **kw}
        return self.ok(self.post("/api/assessments", body), 201)

    def tasks_of(self, assessment):
        return self.ok(self.get(f"/api/tasks?assessment_id={assessment['id']}&kind=exam_prep,assignment"))


class AttendanceSafetyTests(Helpers):
    def test_deleting_an_event_with_attendance_is_refused(self):
        course = self.new_course("DEL 1", absence_limit=6)
        event = self.class_event(course)
        self.mark(event, "2026-10-19")
        body = self.rejects(self.delete(f"/api/events/{event['id']}"), 409, "attendance records")
        self.assertIn("archive it instead", body["error"])
        self.assertIn("?force=1", body["error"])
        self.assertEqual(self.risk_of(course)["absences"], 1)                    # nothing was lost
        self.assertEqual(len(self.ok(self.get(f"/api/attendance?event_id={event['id']}"))), 1)

    def test_force_deletes_the_event_with_its_attendance(self):
        course = self.new_course("DEL 2")
        event = self.class_event(course)
        self.mark(event, "2026-10-19")
        self.assertEqual(self.ok(self.delete(f"/api/events/{event['id']}?force=1"))["deleted"], True)
        self.rejects(self.get(f"/api/events/{event['id']}"), 404)
        self.assertEqual(self.ok(self.get(f"/api/attendance?course_id={course['id']}")), [])

    def test_event_without_attendance_deletes_normally(self):
        event = self.class_event(self.new_course("DEL 3"))
        self.assertEqual(self.ok(self.delete(f"/api/events/{event['id']}"))["deleted"], True)
        self.rejects(self.delete(f"/api/events/{event['id']}"), 404)

    def test_deleting_a_course_with_attendance_is_refused_unless_forced(self):
        course = self.new_course("DEL 4", absence_limit=6)
        event = self.class_event(course)
        self.mark(event, "2026-10-19")
        self.rejects(self.delete(f"/api/courses/{course['id']}"), 409, "archive it instead")
        self.assertEqual(self.risk_of(course)["absences"], 1)
        archived = self.ok(self.patch(f"/api/courses/{course['id']}", {"archived": True}))
        self.assertEqual(archived["archived"], 1)                                 # the alternative works
        self.assertEqual(self.ok(self.delete(f"/api/courses/{course['id']}?force=1"))["deleted"], True)
        self.rejects(self.get(f"/api/courses/{course['id']}"), 404)

    def test_course_without_attendance_deletes_and_missing_is_404(self):
        course = self.new_course("DEL 5")
        self.class_event(course)
        self.assertEqual(self.ok(self.delete(f"/api/courses/{course['id']}"))["deleted"], True)
        self.rejects(self.delete(f"/api/courses/{course['id']}"), 404)
        self.rejects(self.delete("/api/courses/999999?force=1"), 404)

    def test_attendance_on_other_courses_does_not_block(self):
        a, b = self.new_course("DEL 6"), self.new_course("DEL 7")
        self.mark(self.class_event(b), "2026-10-19")
        self.ok(self.delete(f"/api/courses/{a['id']}"))

    def test_moving_a_class_stops_old_dates_counting_and_moving_back_restores(self):
        course = self.new_course("MOVE 1", absence_limit=6)
        event = self.class_event(course)
        self.mark(event, "2026-10-19")                         # Monday
        self.assertEqual(self.risk_of(course)["absences"], 1)
        self.ok(self.patch(f"/api/events/{event['id']}", {"days_of_week": [3]}))        # Wednesdays now
        self.assertEqual(self.risk_of(course)["absences"], 0)
        self.assertEqual(len(self.ok(self.get(f"/api/attendance?event_id={event['id']}"))), 1)   # row kept
        self.ok(self.patch(f"/api/events/{event['id']}", {"days_of_week": [1]}))
        self.assertEqual(self.risk_of(course)["absences"], 1)

    def test_shortening_the_repeat_stops_later_dates_counting(self):
        course = self.new_course("MOVE 2", absence_limit=6)
        event = self.class_event(course)
        self.mark(event, "2026-10-19")
        self.mark(event, "2026-10-26")
        self.assertEqual(self.risk_of(course)["absences"], 2)
        self.ok(self.patch(f"/api/events/{event['id']}", {"repeat_until": "2026-10-20"}))
        self.assertEqual(self.risk_of(course)["absences"], 1)

    def test_changing_the_start_date_stops_earlier_dates_counting(self):
        course = self.new_course("MOVE 3", absence_limit=6)
        event = self.class_event(course)
        self.mark(event, "2026-10-19")
        self.ok(self.patch(f"/api/events/{event['id']}",
                           {"start": "2026-10-26T10:00", "end": "2026-10-26T10:50"}))
        self.assertEqual(self.risk_of(course)["absences"], 0)

    def test_only_required_events_count_as_absences(self):
        course = self.new_course("REQ 1", absence_limit=6, absences_baseline=1)
        required = self.class_event(course)
        optional = self.class_event(course, title="Optional review", required=0)
        self.mark(required, "2026-10-19")
        self.mark(optional, "2026-10-19")
        self.assertEqual(self.risk_of(course)["absences"], 2)               # baseline + the required one
        self.ok(self.patch(f"/api/events/{required['id']}", {"required": False}))
        self.assertEqual(self.risk_of(course)["absences"], 1)


class RiskApiTests(Helpers):
    def test_small_limit_warns_early_with_the_reason(self):
        course = self.new_course("RISK 1", absence_limit=3, absences_baseline=2)
        row = self.risk_of(course)
        self.assertEqual((row["level"], row["reasons"]), ("high", ["2 of 3 absences used (1 left)"]))
        self.ok(self.patch(f"/api/courses/{course['id']}", {"absence_limit": 6, "absences_baseline": 4}))
        row = self.risk_of(course)
        self.assertEqual((row["level"], row["reasons"]), ("medium", ["4 of 6 absences used (2 left)"]))

    def test_past_due_assessment_raises_risk_and_shows_on_today(self):
        course = self.new_course("PAST 1", standing="good")
        quiz = self.new_assessment(course, title="PAST 1 Quiz 3", due="2026-10-10T12:00", weight=7)
        row = self.risk_of(course)
        self.assertEqual(row["level"], "high")
        self.assertIn("PAST 1 Quiz 3 is past due: mark it submitted or missed", row["reasons"])
        today = self.ok(self.get("/api/today"))
        mine = [p for p in today["past_due_assessments"] if p["assessment_id"] == quiz["id"]]
        self.assertEqual(mine, [{"assessment_id": quiz["id"], "course_id": course["id"],
                                 "course_code": "PAST 1", "title": "PAST 1 Quiz 3", "type": "quiz",
                                 "due": "2026-10-10T12:00", "weight": 7.0}])
        boot = self.ok(self.get("/api/bootstrap"))
        self.assertIn(quiz["id"], [p["assessment_id"] for p in boot["today"]["past_due_assessments"]])
        self.ok(self.patch(f"/api/assessments/{quiz['id']}", {"status": "submitted"}))
        self.assertNotIn(quiz["id"], [p["assessment_id"] for p in
                                      self.ok(self.get("/api/today"))["past_due_assessments"]])
        self.assertEqual(self.risk_of(course)["level"], "low")

    def test_empty_reminder_lead_list_means_no_reminders(self):
        course = self.new_course("LEAD 1")
        quiz = self.new_assessment(course, due="2026-10-19T12:00")           # 27 h ahead
        key = f"assessment:{quiz['id']}"

        def reminders():
            return [r for r in self.ok(self.get("/api/reminders?hours=72")) if r["key"].startswith(key)]

        self.assertTrue(reminders())
        self.addCleanup(lambda: self.ok(self.patch("/api/settings", {"reminder_leads": DEFAULT_LEADS})))
        self.ok(self.patch("/api/settings", {"reminder_leads": {**DEFAULT_LEADS, "quiz": []}}))
        self.assertEqual(reminders(), [])

    def test_confirmed_all_day_event_removes_the_days_capacity(self):
        self.ok(self.post("/api/events", {"title": "Family wedding", "kind": "personal", "all_day": True,
                                          "start": "2026-10-30", "end": "2026-10-30"}), 201)
        out = self.ok(self.get("/api/today?date=2026-10-30"))
        self.assertEqual((out["free_slots"], out["free_min"], out["capacity_min"]), ([], 0, 0))
        self.assertEqual(out["load"], {"level": "heavy", "reasons": ["All-day: Family wedding"]})
        tentative = self.ok(self.post("/api/events", {"title": "Maybe trip", "kind": "event", "all_day": True,
                                                      "confirmed": False, "start": "2026-10-31",
                                                      "end": "2026-10-31"}), 201)
        self.assertTrue(self.ok(self.get("/api/today?date=2026-10-31"))["free_slots"])
        self.assertEqual(tentative["confirmed"], 0)


class RecurringTaskTests(Helpers):
    def weekly(self, title="Weekly report"):
        return self.new_task(title=title, recur="weekly", due="2026-10-20T10:00")        # Tuesday

    def open_copies(self, title):
        return [t for t in self.ok(self.get("/api/tasks?status=todo,doing")) if t["title"] == title]

    def test_complete_spawns_once_and_double_complete_does_not(self):
        task = self.weekly("Double complete")
        first = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertEqual(first["status"], "done")
        self.assertIsNotNone(first["next_task"])
        second = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertIsNone(second["next_task"])
        self.assertEqual(len(self.open_copies("Double complete")), 1)

    def test_done_todo_done_cycle_does_not_duplicate(self):
        task = self.weekly("Cycle task")
        self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.ok(self.patch(f"/api/tasks/{task['id']}", {"status": "todo"}))
        again = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertIsNone(again["next_task"])
        self.assertEqual(len(self.open_copies("Cycle task")), 1)

    def test_existing_open_twin_blocks_spawning(self):
        task = self.weekly("Has twin")
        self.weekly("Has twin")
        out = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertIsNone(out["next_task"])
        self.assertEqual(len(self.open_copies("Has twin")), 1)

    def test_a_different_weekday_or_category_is_not_a_twin(self):
        task = self.weekly("Not twin")
        self.new_task(title="Not twin", recur="weekly", due="2026-10-21T10:00")        # Wednesday
        self.new_task(title="Not twin", recur="weekly", due="2026-10-20T10:00", category="personal")
        out = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertIsNotNone(out["next_task"])

    def test_patch_done_behaves_like_complete(self):
        task = self.weekly("Patch done")
        out = self.ok(self.patch(f"/api/tasks/{task['id']}", {"status": "done"}))
        self.assertEqual(out["status"], "done")
        self.assertTrue(out["completed_at"])
        nxt = out["next_task"]
        self.assertIsNotNone(nxt)
        self.assertEqual((nxt["status"], nxt["title"], nxt["recur_dow"], nxt["due"]),
                         ("todo", "Patch done", 2, "2026-10-27T10:00"))
        again = self.ok(self.patch(f"/api/tasks/{task['id']}", {"status": "done"}))
        self.assertNotIn("next_task", again)
        self.assertEqual(len(self.open_copies("Patch done")), 1)

    def test_patch_done_with_other_fields_applies_them_first(self):
        task = self.weekly("Patch fields")
        out = self.ok(self.patch(f"/api/tasks/{task['id']}", {"status": "done", "notes": "went well"}))
        self.assertEqual(out["notes"], "went well")
        self.assertEqual(out["next_task"]["notes"], "went well")

    def test_patch_done_on_a_plain_task_has_no_next(self):
        task = self.new_task(title="Plain")
        out = self.ok(self.patch(f"/api/tasks/{task['id']}", {"status": "done"}))
        self.assertEqual((out["status"], out["next_task"]), ("done", None))

    def test_invalid_patch_does_not_complete_anything(self):
        task = self.weekly("Invalid patch")
        self.rejects(self.patch(f"/api/tasks/{task['id']}", {"status": "done", "consequence": 9}), 400)
        self.assertEqual(self.ok(self.get(f"/api/tasks/{task['id']}"))["status"], "todo")
        self.assertEqual(len(self.open_copies("Invalid patch")), 1)
        self.rejects(self.patch("/api/tasks/999999", {"status": "done"}), 404)

    def test_response_can_be_sent_back_unchanged(self):
        task = self.weekly("Echo")
        out = self.ok(self.patch(f"/api/tasks/{task['id']}", {"status": "done"}))
        self.ok(self.patch(f"/api/tasks/{task['id']}", out))

    def test_concurrent_completes_spawn_exactly_one(self):
        task = self.weekly("Concurrent")
        statuses = []

        def go():
            statuses.append(self.post(f"/api/tasks/{task['id']}/complete")[0])

        threads = [threading.Thread(target=go) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertIn(200, statuses)
        self.assertTrue(set(statuses) <= {200, 409}, statuses)
        self.assertEqual(len(self.open_copies("Concurrent")), 1)


class AssessmentTaskApiTests(Helpers):
    def test_creating_an_assessment_creates_one_linked_task(self):
        course = self.new_course("LINK 1")
        quiz = self.new_assessment(course, title="LINK 1 Quiz 3")
        (task,) = self.tasks_of(quiz)
        self.assertEqual((task["title"], task["source"], task["category"], task["course_id"], task["kind"],
                          task["due"], task["consequence"], task["estimate_min"], task["status"]),
                         ("Prepare: LINK 1 Quiz 3", "engine", "academic", course["id"], "exam_prep",
                          "2026-10-25T12:00", 4, 30, "todo"))
        self.ok(self.patch(f"/api/assessments/{quiz['id']}", {"notes": "x"}))
        self.assertEqual(len(self.tasks_of(quiz)), 1)

    def test_types_and_weights(self):
        course = self.new_course("LINK 2")
        final = self.new_assessment(course, title="LINK 2 Final", type="final")
        report = self.new_assessment(course, title="LINK 2 Report", type="lab_report", weight=20)
        reading = self.new_assessment(course, title="LINK 2 Reading", type="other")
        self.assertEqual([(t["consequence"], t["estimate_min"], t["title"]) for t in self.tasks_of(final)],
                         [(5, 50, "Prepare: LINK 2 Final")])
        self.assertEqual([(t["consequence"], t["estimate_min"], t["kind"], t["title"])
                          for t in self.tasks_of(report)],
                         [(5, 60, "assignment", "Finish: LINK 2 Report")])
        self.assertEqual(self.tasks_of(reading), [])

    def test_task_follows_its_assessment(self):
        course = self.new_course("LINK 3")
        quiz = self.new_assessment(course)
        self.ok(self.patch(f"/api/assessments/{quiz['id']}", {"due": "2026-10-27T09:00"}))
        self.assertEqual(self.tasks_of(quiz)[0]["due"], "2026-10-27T09:00")
        self.ok(self.patch(f"/api/assessments/{quiz['id']}", {"status": "submitted"}))
        self.assertEqual(self.tasks_of(quiz)[0]["status"], "done")

        missed = self.new_assessment(course, title="LINK 3 Quiz 4")
        self.ok(self.patch(f"/api/assessments/{missed['id']}", {"status": "missed"}))
        self.assertEqual(self.tasks_of(missed)[0]["status"], "dropped")

        gone = self.new_assessment(course, title="LINK 3 Quiz 5")
        self.ok(self.delete(f"/api/assessments/{gone['id']}"))
        self.assertEqual(self.ok(self.get("/api/tasks?title=Prepare:%20LINK%203%20Quiz%205")), [])

    def test_the_task_reaches_the_priority_list(self):
        course = self.new_course("LINK 4", standing="good")
        quiz = self.new_assessment(course, title="LINK 4 Quiz", due="2026-10-19T10:00", weight=15)
        scored = self.ok(self.get(f"/api/tasks?scored=1&assessment_id={quiz['id']}"))[0]
        self.assertGreater(scored["score"], 60)
        self.assertIn("Graded work", scored["reasons"])
        upcoming = self.ok(self.get("/api/today"))["upcoming"]
        self.assertIn(("task", scored["id"]), [(u["source"], u["ref_id"]) for u in upcoming])

    def test_deleting_a_course_removes_its_open_engine_tasks(self):
        course = self.new_course("LINK 5")
        quiz = self.new_assessment(course)
        self.ok(self.delete(f"/api/courses/{course['id']}"))
        self.assertEqual(self.ok(self.get(f"/api/tasks?assessment_id={quiz['id']}")), [])


class IcsApiTests2(Helpers):
    def ics(self, *events):
        body = "".join(f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT\r\n" for e in events)
        return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + body + "END:VCALENDAR\r\n"

    def do_import(self, text, **kw):
        return self.ok(self.post("/api/import/ics", {"text": text, **kw}))

    def by_uid(self, uid):
        return next(a for a in self.ok(self.get("/api/assessments")) if a["uid"] == uid)

    def linked_tasks(self, uid):
        return [t["title"] for t in self.ok(self.get(f"/api/tasks?assessment_id={self.by_uid(uid)['id']}"))]

    def test_a_past_exam_gets_no_preparation_task_and_is_counted(self):
        self.new_course("ICSX 100")
        out = self.do_import(self.ics(
            "UID:old@x\r\nSUMMARY:ICSX 100 Final Exam\r\nDTSTART:20240110T060000Z",
            "UID:sheet@x\r\nSUMMARY:ICSX 100 Assignment 1\r\nDTSTART:20240112T060000Z",
            "UID:next@x\r\nSUMMARY:ICSX 100 Midterm\r\nDTSTART:20261201T060000Z"))
        self.assertEqual((out["created"], out["past"]), (3, 2))
        self.assertEqual(self.linked_tasks("old@x"), [])
        self.assertEqual(self.linked_tasks("sheet@x"), ["Finish: ICSX 100 Assignment 1"])   # may still be handed in
        self.assertIn("Prepare: ICSX 100 Midterm", self.linked_tasks("next@x"))

    def test_a_past_exam_that_the_calendar_moves_ahead_gets_its_task(self):
        self.new_course("ICSX 100")
        event = "UID:moved@x\r\nSUMMARY:ICSX 100 Final Exam\r\nDTSTART:{}T060000Z"
        self.do_import(self.ics(event.format("20240110")))
        self.assertEqual(self.do_import(self.ics(event.format("20261201")))["updated"], 1)
        self.assertIn("Prepare: ICSX 100 Final Exam", self.linked_tasks("moved@x"))

    def task_uids(self):
        status, body, _ = self.get("/api/export.ics")
        self.assertEqual(status, 200)
        text = body.decode("utf-8") if isinstance(body, bytes) else body
        lines = text.replace("\r\n ", "").split("\r\n")
        uids, uid = {}, None
        for line in lines:
            if line.startswith("UID:"):
                uid = line[4:]
            elif line.startswith("SUMMARY:Task: "):
                uids[line[14:]] = uid
        return uids

    def add_task(self, title):
        return self.new_task(title=title, category="personal", due="2027-03-01")

    def test_an_export_id_is_stable_and_never_given_to_another_task(self):
        first = self.add_task("Zeta first")
        before = self.task_uids()["Zeta first"]
        self.assertEqual(self.task_uids()["Zeta first"], before)
        self.ok(self.delete(f"/api/tasks/{first['id']}"))
        second = self.add_task("Zeta second")
        self.assertEqual(second["id"], first["id"])               # SQLite gives the number out again
        after = self.task_uids()["Zeta second"]
        self.assertNotEqual(after, before)
        self.assertTrue(after.startswith("compass-task-") and after.endswith("@compass.local"), after)

    def event_uid(self, title):
        status, body, _ = self.get("/api/export.ics")
        self.assertEqual(status, 200)
        text = body.decode("utf-8") if isinstance(body, bytes) else body
        for block in text.replace("\r\n ", "").split("BEGIN:VEVENT")[1:]:
            if f"SUMMARY:{title}\r\n" in block:
                return block.split("UID:")[1].split("\r\n")[0]
        self.fail(f"{title} is not in the export")

    def test_a_record_deleted_with_its_course_does_not_hand_on_its_export_id(self):
        def lecture(course):
            return self.ok(self.post("/api/events", {"title": "Zeta lecture", "kind": "lecture",
                                                     "course_id": course["id"], "start": "2026-10-20T09:00",
                                                     "end": "2026-10-20T10:00"}), 201)
        course = self.new_course("ICSX 100")
        first = lecture(course)
        before = self.event_uid("Zeta lecture")
        self.ok(self.delete(f"/api/courses/{course['id']}?force=1"))
        second = lecture(self.new_course("ICSX 101"))
        self.assertEqual(second["id"], first["id"])
        self.assertNotEqual(self.event_uid("Zeta lecture"), before)

    def test_a_task_made_for_an_assessment_does_not_inherit_an_export_id(self):
        old = self.add_task("Zeta old")
        before = self.task_uids()["Zeta old"]
        self.ok(self.delete(f"/api/tasks/{old['id']}"))
        course = self.new_course("ICSX 100")
        self.new_assessment(course, title="Zeta essay", type="assignment")
        self.assertEqual(self.ok(self.get(f"/api/tasks/{old['id']}"))["title"], "Finish: Zeta essay")
        # On its own date it would be the assessment's entry over again, so the export leaves it out; move it.
        self.ok(self.patch(f"/api/tasks/{old['id']}", {"due": "2027-03-02"}))
        self.assertNotEqual(self.task_uids()["Finish: Zeta essay"], before)

    def test_the_result_counts_items_from_a_compass_export(self):
        self.new_course("ICSX 100")
        out = self.do_import(self.ics("UID:compass-task-1@compass.local\r\nSUMMARY:ICSX 100 Essay\r\nDTSTART:20261101T060000Z",
                                      "UID:a@moodle\r\nSUMMARY:ICSX 100 Quiz\r\nDTSTART:20261101T060000Z"))
        self.assertEqual((out["created"], out["skipped"], out["own"]), (1, 1, 1))

    def test_reimport_keeps_manual_edits_but_follows_the_calendar(self):
        self.new_course("ICSX 100")
        ev = "UID:keep1@moodle\r\nSUMMARY:ICSX 100 Quiz 1 closes\r\nDTSTART:20261101T060000Z"
        self.assertEqual(self.do_import(self.ics(ev))["created"], 1)
        row = self.by_uid("keep1@moodle")
        self.assertEqual((row["title"], row["due"], row["import_title"], row["import_due"]),
                         ("ICSX 100 Quiz 1", "2026-11-01T09:00", "ICSX 100 Quiz 1", "2026-11-01T09:00"))
        self.ok(self.patch(f"/api/assessments/{row['id']}", {"title": "Quiz 1 (my name)", "due": "2026-11-03T10:00"}))
        again = self.do_import(self.ics(ev))
        self.assertEqual((again["created"], again["updated"]), (0, 0))
        row = self.by_uid("keep1@moodle")
        self.assertEqual((row["title"], row["due"]), ("Quiz 1 (my name)", "2026-11-03T10:00"))

        moved = "UID:keep1@moodle\r\nSUMMARY:ICSX 100 Quiz 1 closes\r\nDTSTART:20261102T060000Z"
        out = self.do_import(self.ics(moved))
        self.assertEqual(out["updated"], 1)
        row = self.by_uid("keep1@moodle")
        self.assertEqual((row["title"], row["due"], row["import_due"]),
                         ("Quiz 1 (my name)", "2026-11-02T09:00", "2026-11-02T09:00"))
        self.assertEqual(self.tasks_of(row)[0]["due"], "2026-11-02T09:00")           # task followed
        self.assertEqual(self.do_import(self.ics(moved))["updated"], 0)

    def test_import_creates_one_task_per_assessment_even_when_repeated(self):
        self.new_course("ICSX 200")
        ev = "UID:task1@moodle\r\nSUMMARY:ICSX 200 Assignment 2 is due\r\nDTSTART:20261105T060000Z"
        self.do_import(self.ics(ev))
        self.do_import(self.ics(ev))
        row = self.by_uid("task1@moodle")
        (task,) = self.tasks_of(row)
        self.assertEqual((task["title"], task["source"], task["kind"]), ("Finish: ICSX 200 Assignment 2", "engine", "assignment"))

    def test_lab_wording_and_project_type(self):
        self.new_course("ICSX 612")
        lab = self.new_course("ICSX 612 L", kind="lab")
        text = self.ics("UID:lab1@moodle\r\nSUMMARY:ICSX 612 Labs Report 2\r\nDTSTART:20261105T060000Z",
                        "UID:proj1@moodle\r\nSUMMARY:ICSX 612 Midterm Project\r\nDTSTART:20261106T060000Z")
        self.assertEqual(self.do_import(text)["created"], 2)
        self.assertEqual(self.by_uid("lab1@moodle")["course_id"], lab["id"])
        self.assertEqual(self.by_uid("proj1@moodle")["type"], "project")

    def test_out_of_range_dates_in_ics_are_skipped_not_errors(self):
        self.new_course("ICSX 400")
        text = self.ics("UID:far1@moodle\r\nSUMMARY:ICSX 400 Quiz\r\nDTSTART:99991231T235959Z",
                        "UID:old1@moodle\r\nSUMMARY:ICSX 400 Quiz\r\nDTSTART;VALUE=DATE:00010101",
                        "UID:ok1@moodle\r\nSUMMARY:ICSX 400 Quiz 2\r\nDTSTART:20261106T060000Z")
        out = self.do_import(text)
        self.assertEqual((out["created"], out["skipped"]), (1, 2))


class DateRangeApiTests(Helpers):
    def test_query_params_outside_the_range_are_400_not_500(self):
        for path in ("/api/today?date=9999-12-31", "/api/today?date=1969-12-31", "/api/today?date=0001-01-01",
                     "/api/calendar?from=0001-01-01&to=0001-01-02", "/api/calendar?from=2101-01-01&to=2101-01-05",
                     "/api/stats/week?start=2200-01-01", "/api/reviews/2200-01-03",
                     "/api/reviews/2200-01-03/prefill", "/api/dayplans/9999-12-31",
                     "/api/dayplans?from=0001-01-01", "/api/attendance?from=0001-01-01",
                     "/api/focus?to=9999-12-31", "/api/tasks?due__lte=9999-12-31",
                     "/api/tasks?planned_date=0001-01-01", "/api/assessments?due__gte=1900-01-01"):
            status, body, _ = self.get(path)
            self.assertEqual(status, 400, (path, body))
            self.assertIn("error", body)

    def test_edges_of_the_range_work(self):
        self.ok(self.get("/api/today?date=2100-12-31"))
        self.ok(self.get("/api/today?date=1970-01-01"))
        self.ok(self.get("/api/calendar?from=2100-12-25&to=2100-12-31"))
        self.ok(self.get("/api/stats/week?start=2100-12-26"))
        self.ok(self.get("/api/reminders?hours=720"))

    def test_payload_dates_outside_the_range_are_400(self):
        course = self.new_course("RANGE 1")
        event = self.class_event(course)
        self.rejects(self.post("/api/tasks", {"title": "t", "category": "academic", "due": "9999-12-31"}), 400)
        self.rejects(self.post("/api/tasks", {"title": "t", "category": "academic", "planned_date": "1900-01-01"}), 400)
        self.rejects(self.post("/api/assessments", {"course_id": course["id"], "title": "a", "due": "2101-01-01T10:00"}), 400)
        self.rejects(self.patch(f"/api/events/{event['id']}", {"start": "0001-01-01T10:00"}), 400)
        self.rejects(self.patch(f"/api/events/{event['id']}", {"repeat_until": "9999-12-31"}), 400)
        self.rejects(self.post("/api/events", {"title": "e", "start": "2026-10-20", "end": "2200-01-01"}), 400)
        self.rejects(self.put("/api/attendance", {"event_id": event["id"], "date": "3000-01-01", "status": "present"}), 400)
        self.rejects(self.put("/api/dayplans/2101-01-01", {"note": "x"}), 400)
        self.rejects(self.patch("/api/settings", {"term_end": "2200-01-01"}), 400)
        self.rejects(self.post("/api/tasks/1/reschedule", {"to_date": "9999-12-31"}), 400)

    def test_ics_import_with_only_bad_dates_is_not_a_500(self):
        text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:z\r\nSUMMARY:SW 614 Quiz\r\n"
                "DTSTART:99991231T235959Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        out = self.ok(self.post("/api/import/ics", {"text": text}))
        self.assertEqual((out["created"], out["skipped"]), (0, 1))


class OpenAllowlistApiTests(Helpers):
    def setUp(self):
        self.folder = self.root / "allowlist"
        self.folder.mkdir(exist_ok=True)
        for name in ("notes.txt", "run.bat", "tool.exe", "noext", "deck.PPTX"):
            (self.folder / name).write_text("x", encoding="utf-8")
        self.ok(self.patch("/api/settings", {"allowed_roots": [str(self.folder)]}))
        self.addCleanup(lambda: self.ok(self.patch("/api/settings", {"allowed_roots": ["D:\\Courses"]})))

    def test_allowlist_relative_and_folders(self):
        with mock.patch("os.startfile", create=True) as startfile:
            self.ok(self.post("/api/open", {"path": str(self.folder / "notes.txt")}))
            self.ok(self.post("/api/open", {"path": str(self.folder / "deck.PPTX")}))
            self.ok(self.post("/api/open", {"path": str(self.folder)}))
            self.assertEqual(startfile.call_count, 3)
            startfile.reset_mock()
            for name in ("run.bat", "tool.exe", "noext"):
                self.rejects(self.post("/api/open", {"path": str(self.folder / name)}), 403, "scripts")
            self.rejects(self.post("/api/open", {"path": "notes.txt"}), 400, "absolute")
            self.rejects(self.post("/api/open", {"path": "..\\allowlist\\notes.txt"}), 400, "absolute")
            self.rejects(self.post("/api/open", {"path": str(self.root / "outside.txt")}), 403, "allowed")
            startfile.assert_not_called()


if __name__ == "__main__":
    import unittest
    unittest.main()
