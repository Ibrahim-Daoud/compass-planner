"""app/actions.py: validate, apply and undo for every op, plus the proposal log."""

import json
import sqlite3
import unittest
from datetime import datetime, timedelta

from tests.support import use_legacy_settings
from app import actions, db, prayer, when
from app import recurrence as rc
from tests.support import riyadh_times

NOW = datetime(2026, 10, 16, 10, 0)          # Friday, local time


class ActionCase(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        use_legacy_settings(self.conn)
        self.addCleanup(self.conn.close)
        self.sw612 = self.insert("courses", code="SW 612", title="Hydraulics")
        self.sw610 = self.insert("courses", code="SW 610", title="Ecology", absence_limit=6)

    # ---- helpers ---------------------------------------------------------------
    def insert(self, table, **fields):
        return db.insert_row(self.conn, table, fields, self.now)

    def row(self, table, pk):
        return db.get_row(self.conn, table, pk)

    def count(self, table, where="1 = 1"):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]

    def check(self, op, **fields):
        return actions.validate(op, fields, self.conn, self.now)

    def good(self, op, **fields):
        result = self.check(op, **fields)
        self.assertTrue(result["ok"], result)
        return result

    def bad(self, op, fragment, **fields):
        result = self.check(op, **fields)
        self.assertFalse(result["ok"], result)
        self.assertFalse(result["checked"])
        self.assertIn(fragment.lower(), result["error"].lower())
        return result

    def propose(self, *items, **kw):
        """Store a proposal of (op, fields) pairs and return its log id."""
        return actions.create_proposal(self.conn, self.now, kw.pop("kind", "tell"), kw.pop("text", "said"),
                                       [{"op": op, "fields": fields} for op, fields in items], **kw)

    def apply(self, log_id, keys=None, edits=None, total=None):
        keys = keys or [str(i) for i in range(1, (total or 1) + 1)]
        selections = [{"key": k, "checked": True, **({"fields": edits[k]} if edits and k in edits else {})}
                      for k in keys]
        return actions.apply_proposal(self.conn, self.now, log_id, selections)

    def apply_one(self, op, **fields):
        return self.apply(self.propose((op, fields)))

    def undo(self, log_id):
        return actions.undo_log(self.conn, self.now, log_id)

    def later(self, **delta):
        self.now = self.now + timedelta(**delta)

    def weekly_class(self, course=None, **kw):
        base = dict(title="SW 610 Lecture", course_id=(course or self.sw610)["id"], kind="lecture",
                    start="2026-10-12T10:00", end="2026-10-12T10:50", recurrence="weekly",
                    days_of_week=[1, 3])                       # Monday and Wednesday
        base.update(kw)
        return self.insert("events", **base)

    def task(self, **kw):
        return self.insert("tasks", **{"title": "Write report", "category": "academic", **kw})

    def assessment(self, **kw):
        return self.insert("assessments", **{"course_id": self.sw612["id"], "type": "quiz", "title": "Quiz 3",
                                             "due": "2026-10-19T13:00", **kw})


# --------------------------------------------------------------------------
# Shapes shared by every op
# --------------------------------------------------------------------------

class SharedRulesTests(ActionCase):
    def test_result_shape(self):
        result = self.good("add_task", title="Read ch 4")
        self.assertEqual(set(result), {"op", "ok", "normalized", "summary", "warnings", "notes", "error",
                                       "checked"})
        self.assertTrue(result["checked"])
        json.dumps(result)                                      # plain data only

    def test_unknown_op(self):
        self.bad("delete_everything", "Unknown action")

    def test_unknown_field_is_an_error(self):
        self.bad("add_task", "Unknown field: colour", title="x", colour="red")

    def test_fields_must_be_an_object(self):
        result = actions.validate("add_task", ["title"], self.conn, self.now)
        self.assertFalse(result["ok"])

    def test_nulls_and_blanks_count_as_missing(self):
        # A model fills every field of the flat schema; unused ones are null or empty.
        result = actions.validate("add_task", dict(op="add_task", title="Read", course_id=None, date=None,
                                                   time="", time_ref=None, weight=None, target=None, said=None),
                                  self.conn, self.now)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["normalized"], {"title": "Read", "category": "personal"})

    def test_text_longer_than_500_characters_is_refused(self):
        self.bad("add_task", "too long", title="x" * 501)
        self.bad("add_task", "too long", title="ok", said="y" * 501)
        self.good("add_task", title="x" * 500)

    def test_normalized_is_accepted_back_unchanged(self):
        cases = [
            ("add_assessment", dict(course_id=self.sw612["id"], type="quiz", title="Quiz 3",
                                    date="2026-10-19", time_ref="after_isha", weight=5)),
            ("add_task", dict(title="Read", course_id=self.sw612["id"], date="2026-10-20", estimate_min=40)),
            ("add_event", dict(title="Workshop", date="2026-10-22", time="10:00", end_time="12:00")),
            ("add_event", dict(title="Away", date="2026-10-22", all_day=True)),
            ("set_mode", dict(mode="mvd")),
            ("what_now", {}),
        ]
        for op, fields in cases:
            first = self.good(op, **fields)
            second = self.good(op, **first["normalized"])
            self.assertEqual(first["normalized"], second["normalized"], op)
            self.assertEqual(first["summary"], second["summary"], op)


# --------------------------------------------------------------------------
# add_assessment
# --------------------------------------------------------------------------

class AddAssessmentTests(ActionCase):
    fields = dict(course_id=0, type="quiz", title="Quiz 3", date="2026-10-19", time="13:00")

    def f(self, **over):
        return {**self.fields, "course_id": self.sw612["id"], **over}

    def test_title_gets_the_course_code_once(self):
        plain = self.good("add_assessment", **self.f(title="Quiz 3"))
        coded = self.good("add_assessment", **self.f(title="sw 612 Quiz 3"))
        self.assertEqual(plain["summary"], "Add quiz: SW 612 Quiz 3, Mon 19 Oct 13:00")
        self.assertEqual(coded["summary"], "Add quiz: sw 612 Quiz 3, Mon 19 Oct 13:00")

    def test_valid(self):
        result = self.good("add_assessment", **self.f(weight=5, said="SW 612 quiz next Monday at 1"))
        self.assertEqual(result["summary"], "Add quiz: SW 612 Quiz 3, Mon 19 Oct 13:00")
        self.assertEqual(result["warnings"], [])
        self.assertIn("Also adds a task: Prepare: SW 612 Quiz 3 (30 min)", result["notes"])
        self.assertEqual(result["normalized"]["weight"], 5)

    def test_title_that_starts_with_the_code_is_not_repeated(self):
        result = self.good("add_assessment", **self.f(title="SW 612 Quiz 3"))
        self.assertEqual(result["summary"], "Add quiz: SW 612 Quiz 3, Mon 19 Oct 13:00")

    def test_default_time_is_end_of_day_and_a_lab_report_says_finish(self):
        result = self.good("add_assessment", **self.f(type="lab_report", title="Lab 5", time=None))
        self.assertEqual(result["summary"], "Add lab report: SW 612 Lab 5, Mon 19 Oct 23:59")
        self.assertEqual(result["normalized"]["time"], "23:59")
        self.assertIn("Finish: SW 612 Lab 5", result["notes"][0])

    def test_apply_creates_the_assessment_and_its_prepare_task(self):
        out = self.apply_one("add_assessment", **self.f(weight=5))
        ref = out["applied"][0]["ref"]
        a = self.row("assessments", ref["id"])
        self.assertEqual((a["course_id"], a["type"], a["title"], a["due"], a["weight"], a["status"]),
                         (self.sw612["id"], "quiz", "SW 612 Quiz 3", "2026-10-19T13:00", 5, "upcoming"))
        task = self.row("tasks", ref["task_id"])
        self.assertEqual((task["title"], task["source"], task["assessment_id"], task["due"]),
                         ("Prepare: SW 612 Quiz 3", "engine", a["id"], "2026-10-19T13:00"))
        self.assertTrue(out["undo_available"])

    def test_undo_removes_both(self):
        log = self.propose(("add_assessment", self.f()))
        self.apply(log)
        out = self.undo(log)
        self.assertEqual(len(out["undone"]), 1)
        self.assertEqual(out["kept"], [])
        self.assertEqual(self.count("assessments"), 0)
        self.assertEqual(self.count("tasks"), 0)

    def test_undo_keeps_an_assessment_edited_after(self):
        log = self.propose(("add_assessment", self.f()))
        ref = self.apply(log)["applied"][0]["ref"]
        self.later(minutes=1)
        db.update_row(self.conn, "assessments", ref["id"], {"title": "Quiz 3 (moved)"}, self.now)
        out = self.undo(log)
        self.assertEqual(out["undone"], [])
        self.assertEqual(out["kept"][0]["reason"], "SW 612 Quiz 3 was edited after this, so it was left as it is.")
        self.assertEqual(self.count("assessments"), 1)

    def test_an_edit_within_the_same_minute_is_still_noticed(self):
        # updated_at only has minute precision, so undo compares the values themselves.
        log = self.propose(("add_assessment", self.f()))
        ref = self.apply(log)["applied"][0]["ref"]
        db.update_row(self.conn, "assessments", ref["id"], {"weight": 20}, self.now)
        self.assertEqual(len(self.undo(log)["kept"]), 1)

    def test_undo_keeps_it_when_its_task_was_worked_on(self):
        log = self.propose(("add_assessment", self.f()))
        ref = self.apply(log)["applied"][0]["ref"]
        self.later(hours=1)
        db.update_row(self.conn, "tasks", ref["task_id"], {"status": "doing"}, self.now)
        out = self.undo(log)
        self.assertIn("task for SW 612 Quiz 3 was changed", out["kept"][0]["reason"])
        self.assertEqual(self.count("assessments"), 1)

    def test_undo_when_it_is_already_gone_counts_as_done(self):
        log = self.propose(("add_assessment", self.f()))
        ref = self.apply(log)["applied"][0]["ref"]
        db.delete_row(self.conn, "assessments", ref["id"])
        out = self.undo(log)
        self.assertEqual((len(out["undone"]), out["kept"]), (1, []))

    def test_warnings(self):
        past = self.good("add_assessment", **self.f(date="2026-10-10"))
        self.assertEqual(past["warnings"], ["Sat 10 Oct is in the past."])
        self.assertTrue(past["checked"])
        far = self.good("add_assessment", **self.f(date="2027-03-01"))
        self.assertIn("more than 120 days away", far["warnings"][0])
        self.assertIn("after the end of term (Thu 17 Dec)", far["warnings"][1])
        midnight = self.good("add_assessment", **self.f(time="00:00"))
        self.assertEqual(midnight["warnings"], ["Due at 00:00 (midnight). Did you mean 23:59?"])

    def test_term_end_comes_from_settings(self):
        db.set_settings(self.conn, {"term_end": "2026-11-01"})
        result = self.good("add_assessment", **self.f(date="2026-11-05"))
        self.assertEqual(result["warnings"], ["Thu 5 Nov is after the end of term (Sun 1 Nov)."])

    def test_duplicate_starts_unchecked(self):
        self.assessment()
        result = self.good("add_assessment", **self.f(time="09:00"))
        self.assertFalse(result["checked"])
        self.assertEqual(result["warnings"], ["Already in Compass: SW 612 Quiz 3, Mon 19 Oct 13:00"])
        other_type = self.good("add_assessment", **self.f(type="exam"))
        self.assertTrue(other_type["checked"])
        other_day = self.good("add_assessment", **self.f(date="2026-10-20"))
        self.assertTrue(other_day["checked"])

    def test_errors(self):
        self.bad("add_assessment", "course_id: is required", type="quiz", title="x", date="2026-10-19")
        self.bad("add_assessment", "no course with id 999", **self.f(course_id=999))
        self.bad("add_assessment", "type: is required", **{k: v for k, v in self.f().items() if k != "type"})
        self.bad("add_assessment", "title: is required", **{k: v for k, v in self.f().items() if k != "title"})
        self.bad("add_assessment", "date: is required", **{k: v for k, v in self.f().items() if k != "date"})
        self.bad("add_assessment", "type: must be one of", **self.f(type="pop quiz"))
        self.bad("add_assessment", "weight", **self.f(weight=150))
        self.bad("add_assessment", "date: must be a date", **self.f(date="next monday"))
        self.bad("add_assessment", "time: must be a time", **self.f(time="1pm"))
        self.bad("add_assessment", "date: must be a date", **self.f(date="2150-01-01"))
        self.bad("add_assessment", "course_id: must be a whole number", **self.f(course_id="SW 612"))

    def test_archived_course_is_refused(self):
        db.update_row(self.conn, "courses", self.sw612["id"], {"archived": True}, self.now)
        self.bad("add_assessment", "SW 612 is archived", **self.f())

    def test_prayer_relative_deadline_uses_the_adhan_for_before(self):
        day = rc.parse_date("2026-10-19")
        maghrib = riyadh_times(day)["Maghrib"]
        result = self.good("add_assessment", **self.f(time=None, time_ref="before_maghrib"))
        self.assertEqual(result["normalized"]["time_ref"], "before_maghrib")
        self.assertNotIn("time", result["normalized"])
        self.assertIn(f"{maghrib:%H:%M}", result["summary"])
        self.assertTrue(result["notes"][0].startswith(f"before Maghrib = {maghrib:%H:%M} (Maghrib "))
        out = self.apply_one("add_assessment", **self.f(time=None, time_ref="before_maghrib"))
        self.assertEqual(self.row("assessments", out["applied"][0]["ref"]["id"])["due"],
                         f"2026-10-19T{maghrib:%H:%M}")

    def test_explicit_time_beats_a_reference(self):
        result = self.good("add_assessment", **self.f(time="13:00", time_ref="after_isha"))
        self.assertEqual(result["normalized"]["time"], "13:00")
        self.assertNotIn("time_ref", result["normalized"])

    def test_bad_time_reference(self):
        self.bad("add_assessment", "time_ref", **self.f(time=None, time_ref="after_sunrise"))


# --------------------------------------------------------------------------
# add_task
# --------------------------------------------------------------------------

class AddTaskTests(ActionCase):
    def test_defaults_personal_or_academic_with_a_course(self):
        self.assertEqual(self.good("add_task", title="Call dad")["normalized"]["category"], "personal")
        with_course = self.good("add_task", title="Read ch 4", course_id=self.sw612["id"])
        self.assertEqual(with_course["normalized"]["category"], "academic")
        explicit = self.good("add_task", title="Poster", category="club")
        self.assertEqual(explicit["normalized"]["category"], "club")

    def test_apply_matches_what_the_endpoint_would_store(self):
        out = self.apply_one("add_task", title="Read ch 4", course_id=self.sw612["id"], date="2026-10-20",
                             time="17:00", estimate_min=40, kind="reading")
        t = self.row("tasks", out["applied"][0]["ref"]["id"])
        self.assertEqual((t["title"], t["category"], t["course_id"], t["due"], t["estimate_min"], t["kind"],
                          t["source"], t["status"], t["notes"], t["assessment_id"]),
                         ("Read ch 4", "academic", self.sw612["id"], "2026-10-20T17:00", 40, "reading",
                          "manual", "todo", "", None))

    def test_date_only_means_end_of_day(self):
        result = self.good("add_task", title="x", date="2026-10-20")
        self.assertEqual(result["summary"], "Add task: x, due Tue 20 Oct 23:59")
        no_due = self.good("add_task", title="x")
        self.assertEqual(no_due["summary"], "Add task: x")

    def test_time_needs_a_date(self):
        self.bad("add_task", "date: is required with a time", title="x", time="17:00")
        self.bad("add_task", "date: is required with time_ref", title="x", time_ref="after_isha")

    def test_prayer_relative_task_time(self):
        a = riyadh_times(rc.parse_date("2026-10-20"))["Asr"]
        result = self.good("add_task", title="Pray then read", date="2026-10-20", time_ref="before_asr")
        self.assertIn((a - timedelta(minutes=15)).strftime("%H:%M"), result["summary"])

    def test_duplicate_open_task_starts_unchecked(self):
        self.task(title="Write report")
        result = self.good("add_task", title="write REPORT")
        self.assertFalse(result["checked"])
        self.assertEqual(result["warnings"], ["Already in Compass: Write report"])
        done = self.task(title="Old one", status="done")
        self.assertTrue(self.good("add_task", title="Old one")["checked"])

    def test_errors_and_warnings(self):
        self.bad("add_task", "title: is required")
        self.bad("add_task", "category: must be one of", title="x", category="fun")
        self.bad("add_task", "estimate_min", title="x", estimate_min=0)
        self.bad("add_task", "no course with id 77", title="x", course_id=77)
        self.assertEqual(self.good("add_task", title="x", date="2026-10-01")["warnings"], ["Thu 1 Oct is in the past."])

    def test_undo(self):
        log = self.propose(("add_task", {"title": "Call dad"}))
        ref = self.apply(log)["applied"][0]["ref"]
        self.assertEqual(self.undo(log)["kept"], [])
        self.assertIsNone(self.row("tasks", ref["id"]))

    def test_undo_keeps_a_task_completed_since(self):
        log = self.propose(("add_task", {"title": "Call dad"}))
        ref = self.apply(log)["applied"][0]["ref"]
        self.later(hours=2)
        t = self.row("tasks", ref["id"])
        actions.complete_task(self.conn, self.now, rc.parse_date("2026-10-16"), t)
        out = self.undo(log)
        self.assertEqual(out["kept"][0]["reason"], "Call dad was edited after this, so it was left as it is.")
        self.assertEqual(self.row("tasks", ref["id"])["status"], "done")


# --------------------------------------------------------------------------
# add_event
# --------------------------------------------------------------------------

class AddEventTests(ActionCase):
    def test_default_length_is_one_hour(self):
        result = self.good("add_event", title="Workshop", date="2026-10-22", time="10:00")
        self.assertEqual(result["summary"], "Add event: Workshop, Thu 22 Oct 10:00-11:00")
        self.assertEqual(result["normalized"]["kind"], "event")

    def test_apply_stores_a_one_off_confirmed_event(self):
        out = self.apply_one("add_event", title="Workshop", date="2026-10-22", time="10:00", end_time="12:30",
                             course_id=self.sw612["id"], kind="meeting")
        e = self.row("events", out["applied"][0]["ref"]["id"])
        self.assertEqual((e["title"], e["kind"], e["start"], e["end"], e["recurrence"], e["confirmed"],
                          e["all_day"], e["course_id"], e["days_of_week"]),
                         ("Workshop", "meeting", "2026-10-22T10:00", "2026-10-22T12:30", "none", 1, 0,
                          self.sw612["id"], None))

    def test_all_day_and_tentative(self):
        out = self.apply_one("add_event", title="Away", date="2026-10-22", all_day=True, confirmed=False)
        e = self.row("events", out["applied"][0]["ref"]["id"])
        self.assertEqual((e["start"], e["end"], e["all_day"], e["confirmed"]),
                         ("2026-10-22T00:00", "2026-10-22T23:59", 1, 0))

    def test_lecture_kind_counts_as_required_like_the_api(self):
        out = self.apply_one("add_event", title="Make-up lecture", date="2026-10-22", time="10:00",
                             kind="lecture", course_id=self.sw610["id"])
        e = self.row("events", out["applied"][0]["ref"]["id"])
        self.assertEqual((e["required"], e["category"]), (1, "academic"))

    def test_prayer_relative_start_keeps_the_reference(self):
        result = self.good("add_event", title="Dinner", date="2026-10-22", time_ref="after_isha")
        self.assertEqual(result["normalized"]["time_ref"], "after_isha")
        self.assertNotIn("end_time", result["normalized"])          # derived, so it follows the date
        isha = riyadh_times(rc.parse_date("2026-10-22"))["Isha"] + timedelta(minutes=30)
        self.assertIn(isha.strftime("%H:%M"), result["summary"])

    def test_errors(self):
        self.bad("add_event", "time: is required", title="x", date="2026-10-22")
        self.bad("add_event", "end_time: must be after", title="x", date="2026-10-22", time="10:00", end_time="09:00")
        self.bad("add_event", "date: is required", title="x", time="10:00")
        self.bad("add_event", "kind: must be one of", title="x", date="2026-10-22", time="10:00", kind="party")
        self.bad("add_event", "all_day: must be true or false", title="x", date="2026-10-22", all_day="maybe")

    def test_duplicate_starts_unchecked(self):
        self.insert("events", title="Workshop", start="2026-10-22T09:00", end="2026-10-22T10:00")
        result = self.good("add_event", title="workshop", date="2026-10-22", time="10:00")
        self.assertFalse(result["checked"])
        self.assertEqual(result["warnings"], ["Already in Compass: Workshop, Thu 22 Oct"])

    def test_undo_and_the_attendance_guard(self):
        log = self.propose(("add_event", {"title": "Make-up", "date": "2026-10-22", "time": "10:00"}))
        ref = self.apply(log)["applied"][0]["ref"]
        self.assertEqual(self.undo(log)["kept"], [])
        self.assertIsNone(self.row("events", ref["id"]))
        # With attendance on it, the event stays.
        log = self.propose(("add_event", {"title": "Make-up", "date": "2026-10-22", "time": "10:00"}))
        ref = self.apply(log)["applied"][0]["ref"]
        self.insert("attendance", event_id=ref["id"], date="2026-10-22", status="present")
        out = self.undo(log)
        self.assertEqual(out["kept"][0]["reason"], "Make-up has attendance marked, so it was left as it is.")


# --------------------------------------------------------------------------
# mark_attendance
# --------------------------------------------------------------------------

class MarkAttendanceTests(ActionCase):
    def setUp(self):
        super().setUp()
        self.event = self.weekly_class(required=1)

    def fields(self, **over):
        return {"target": {"source": "event", "id": self.event["id"]}, "date": "2026-10-14",
                "status": "absent", **over}

    def test_valid_with_the_absence_count(self):
        result = self.good("mark_attendance", **self.fields())
        self.assertEqual(result["summary"], "Mark absent: SW 610 Lecture, Wed 14 Oct")
        self.assertEqual(result["notes"], ["SW 610: 1 of 6 absences after this (5 left)."])
        self.assertEqual(result["warnings"], [])

    def test_count_includes_earlier_absences_and_the_baseline(self):
        db.update_row(self.conn, "courses", self.sw610["id"], {"absences_baseline": 3}, self.now)
        self.insert("attendance", event_id=self.event["id"], date="2026-10-12", status="absent")
        result = self.good("mark_attendance", **self.fields())
        self.assertEqual(result["notes"], ["SW 610: 5 of 6 absences after this (1 left)."])

    def test_over_the_limit_is_stated_plainly(self):
        db.update_row(self.conn, "courses", self.sw610["id"], {"absences_baseline": 6}, self.now)
        result = self.good("mark_attendance", **self.fields())
        self.assertEqual(result["notes"], ["SW 610: 7 of 6 absences after this (0 left), over the limit."])

    def test_present_makes_no_absence_note(self):
        self.assertEqual(self.good("mark_attendance", **self.fields(status="late"))["notes"], [])

    def test_target_may_be_a_bare_id(self):
        result = self.good("mark_attendance", **self.fields(target=self.event["id"]))
        self.assertEqual(result["normalized"]["target"], {"source": "event", "id": self.event["id"]})

    def test_apply_equals_the_endpoint_and_undo_deletes_a_new_mark(self):
        log = self.propose(("mark_attendance", self.fields(status="late")))
        ref = self.apply(log)["applied"][0]["ref"]
        mark = self.row("attendance", ref["id"])
        self.assertEqual((mark["event_id"], mark["date"], mark["status"], mark["note"]),
                         (self.event["id"], "2026-10-14", "late", ""))
        self.assertEqual(self.undo(log)["kept"], [])
        self.assertEqual(self.count("attendance"), 0)

    def test_replacing_a_mark_warns_and_undo_restores_the_old_one(self):
        old = self.insert("attendance", event_id=self.event["id"], date="2026-10-14", status="late", note="traffic")
        result = self.good("mark_attendance", **self.fields())
        self.assertEqual(result["warnings"], ["This replaces the existing mark: late."])
        self.assertTrue(result["checked"])
        log = self.propose(("mark_attendance", self.fields()))
        self.apply(log)
        self.assertEqual(self.row("attendance", old["id"])["status"], "absent")
        self.undo(log)
        restored = self.row("attendance", old["id"])
        self.assertEqual((restored["status"], restored["note"]), ("late", "traffic"))

    def test_same_mark_again_starts_unchecked(self):
        self.insert("attendance", event_id=self.event["id"], date="2026-10-14", status="absent")
        result = self.good("mark_attendance", **self.fields())
        self.assertFalse(result["checked"])
        self.assertEqual(result["warnings"], ["Already marked absent."])

    def test_undo_keeps_a_mark_changed_since(self):
        log = self.propose(("mark_attendance", self.fields()))
        ref = self.apply(log)["applied"][0]["ref"]
        db.update_row(self.conn, "attendance", ref["id"], {"status": "excused"}, self.now)
        out = self.undo(log)
        self.assertEqual(out["kept"][0]["reason"],
                         "SW 610 Lecture on Wed 14 Oct was edited after this, so it was left as it is.")
        self.assertEqual(self.row("attendance", ref["id"])["status"], "excused")

    def test_errors(self):
        self.bad("mark_attendance", "has no class on Thu 15 Oct", **self.fields(date="2026-10-15"))
        self.bad("mark_attendance", "No event with id 999", **self.fields(target=999))
        self.bad("mark_attendance", "status: must be one of", **self.fields(status="sick"))
        self.bad("mark_attendance", "status: is required", **{k: v for k, v in self.fields().items() if k != "status"})
        self.bad("mark_attendance", "target: is required", date="2026-10-14", status="absent")
        self.bad("mark_attendance", "target: source must be event",
                 **self.fields(target={"source": "task", "id": 1}))
        self.bad("mark_attendance", "date: must be a date", **self.fields(date="yesterday"))

    def test_a_class_that_ended_has_no_later_occurrence(self):
        db.update_row(self.conn, "events", self.event["id"], {"repeat_until": "2026-10-13"}, self.now)
        self.bad("mark_attendance", "has no class on", **self.fields())

    def test_archived_course_is_refused(self):
        db.update_row(self.conn, "courses", self.sw610["id"], {"archived": True}, self.now)
        self.bad("mark_attendance", "SW 610 is archived", **self.fields())


# --------------------------------------------------------------------------
# reschedule
# --------------------------------------------------------------------------

class RescheduleTests(ActionCase):
    def target(self, source, row):
        return {"source": source, "id": row["id"]}

    # ---- tasks ---------------------------------------------------------------------
    def test_task_summary_and_apply(self):
        t = self.task(due="2026-10-25T23:59")
        result = self.good("reschedule", target=self.target("task", t), date="2026-10-20")
        self.assertEqual(result["summary"], "Move task to Tue 20 Oct: Write report")
        out = self.apply_one("reschedule", target=self.target("task", t), date="2026-10-20")
        moved = self.row("tasks", t["id"])
        self.assertEqual((moved["planned_date"], moved["reschedule_count"], moved["due"]),
                         ("2026-10-20", 1, "2026-10-25T23:59"))
        self.assertEqual(out["applied"][0]["ref"], {"table": "tasks", "id": t["id"]})

    def test_task_apply_is_the_same_as_the_endpoint_helper(self):
        a, b = self.task(title="A"), self.task(title="B")
        self.apply_one("reschedule", target=self.target("task", a), date="2026-10-20")
        actions.reschedule_task(self.conn, self.now, rc.parse_date("2026-10-16"), b, target="2026-10-20")
        ra, rb = self.row("tasks", a["id"]), self.row("tasks", b["id"])
        for key in ("planned_date", "reschedule_count", "status", "due"):
            self.assertEqual(ra[key], rb[key], key)

    def test_task_undo_restores_the_date_and_count(self):
        t = self.task(planned_date="2026-10-17", reschedule_count=1)
        log = self.propose(("reschedule", {"target": self.target("task", t), "date": "2026-10-21"}))
        self.apply(log)
        self.assertEqual(self.row("tasks", t["id"])["reschedule_count"], 2)
        self.assertEqual(self.undo(log)["kept"], [])
        back = self.row("tasks", t["id"])
        self.assertEqual((back["planned_date"], back["reschedule_count"]), ("2026-10-17", 1))

    def test_task_undo_restores_no_planned_date(self):
        t = self.task()
        log = self.propose(("reschedule", {"target": self.target("task", t), "date": "2026-10-21"}))
        self.apply(log)
        self.undo(log)
        self.assertIsNone(self.row("tasks", t["id"])["planned_date"])

    def test_task_after_its_due_date_warns(self):
        t = self.task(due="2026-10-19T23:59")
        result = self.good("reschedule", target=self.target("task", t), date="2026-10-22")
        self.assertEqual(result["warnings"], ["That is after its due date (Mon 19 Oct)."])

    def test_task_third_move_adds_the_calm_note(self):
        t = self.task(reschedule_count=2)
        result = self.good("reschedule", target=self.target("task", t), date="2026-10-22")
        self.assertIn("That is useful information, not a failure", result["notes"][0])

    def test_task_errors(self):
        done = self.task(status="done")
        self.bad("reschedule", "already done", target=self.target("task", done), date="2026-10-22")
        self.bad("reschedule", "No task with id 999", target={"source": "task", "id": 999}, date="2026-10-22")
        t = self.task()
        self.bad("reschedule", "date: is required", target=self.target("task", t))
        self.bad("reschedule", "target: is required", date="2026-10-22")

    def test_task_same_day_starts_unchecked(self):
        t = self.task(planned_date="2026-10-22")
        self.assertFalse(self.good("reschedule", target=self.target("task", t), date="2026-10-22")["checked"])

    def test_task_undo_kept_when_changed_since(self):
        t = self.task()
        log = self.propose(("reschedule", {"target": self.target("task", t), "date": "2026-10-21"}))
        self.apply(log)
        self.later(minutes=5)
        db.update_row(self.conn, "tasks", t["id"], {"title": "Write the report"}, self.now)
        out = self.undo(log)
        self.assertEqual(out["kept"][0]["reason"], "Write report was edited after this, so it was left as it is.")
        self.assertEqual(self.row("tasks", t["id"])["planned_date"], "2026-10-21")

    # ---- assessments ----------------------------------------------------------------
    def test_assessment_keeps_its_time_and_its_task_follows(self):
        a = self.assessment()
        task_id = self.conn.execute("SELECT id FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0]
        result = self.good("reschedule", target=self.target("assessment", a), date="2026-10-21")
        self.assertEqual(result["summary"], "Move SW 612 Quiz 3 to Wed 21 Oct 13:00")
        self.apply_one("reschedule", target=self.target("assessment", a), date="2026-10-21")
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-21T13:00")
        self.assertEqual(self.row("tasks", task_id)["due"], "2026-10-21T13:00")

    def test_assessment_with_a_new_time(self):
        a = self.assessment()
        self.apply_one("reschedule", target=self.target("assessment", a), date="2026-10-21", time="09:30")
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-21T09:30")

    def test_assessment_undo(self):
        a = self.assessment()
        task_id = self.conn.execute("SELECT id FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0]
        log = self.propose(("reschedule", {"target": self.target("assessment", a), "date": "2026-10-21"}))
        self.apply(log)
        self.assertEqual(self.undo(log)["kept"], [])
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-19T13:00")
        self.assertEqual(self.row("tasks", task_id)["due"], "2026-10-19T13:00")

    def test_assessment_checks(self):
        a = self.assessment()
        self.assertFalse(self.good("reschedule", target=self.target("assessment", a), date="2026-10-19")["checked"])
        mid = self.good("reschedule", target=self.target("assessment", a), date="2026-10-22", time="00:00")
        self.assertIn("midnight", mid["warnings"][0])
        done = self.assessment(title="Old", status="submitted")
        self.bad("reschedule", "already submitted", target=self.target("assessment", done), date="2026-10-22")

    # ---- events -------------------------------------------------------------------
    def test_one_off_event_moves_by_the_same_length(self):
        e = self.insert("events", title="Workshop", start="2026-10-22T10:00", end="2026-10-22T12:30")
        result = self.good("reschedule", target=self.target("event", e), date="2026-10-29")
        self.assertEqual(result["summary"], "Move Workshop to Thu 29 Oct 10:00")
        self.apply_one("reschedule", target=self.target("event", e), date="2026-10-29", time="14:00")
        moved = self.row("events", e["id"])
        self.assertEqual((moved["start"], moved["end"]), ("2026-10-29T14:00", "2026-10-29T16:30"))

    def test_one_off_event_undo(self):
        e = self.insert("events", title="Workshop", start="2026-10-22T10:00", end="2026-10-22T12:30")
        log = self.propose(("reschedule", {"target": self.target("event", e), "date": "2026-10-29"}))
        self.apply(log)
        self.undo(log)
        back = self.row("events", e["id"])
        self.assertEqual((back["start"], back["end"]), ("2026-10-22T10:00", "2026-10-22T12:30"))

    def test_all_day_event_keeps_its_span(self):
        e = self.insert("events", title="Away", start="2026-10-22T00:00", end="2026-10-22T23:59", all_day=1)
        self.apply_one("reschedule", target=self.target("event", e), date="2026-10-24")
        moved = self.row("events", e["id"])
        self.assertEqual((moved["start"], moved["end"]), ("2026-10-24T00:00", "2026-10-24T23:59"))

    def test_a_plain_reschedule_of_a_weekly_class_points_to_the_one_day_ops(self):
        lecture = self.weekly_class()
        result = self.bad("reschedule", "repeats every week", target=self.target("event", lecture),
                          date="2026-10-21")
        self.assertEqual(result["error"], "SW 610 Lecture repeats every week. To change one day, say which day "
                                          "(skip or move that day); to change every week, edit the schedule on "
                                          "the Calendar page.")
        self.assertEqual(self.count("events"), 1)

    def test_a_one_off_class_can_be_moved(self):
        make_up = self.insert("events", title="Make-up lecture", kind="lecture", course_id=self.sw610["id"],
                              start="2026-10-20T10:00", end="2026-10-20T10:50")
        self.good("reschedule", target=self.target("event", make_up), date="2026-10-21")

    def test_prayer_relative_event_time(self):
        e = self.insert("events", title="Workshop", start="2026-10-22T10:00", end="2026-10-22T11:00")
        isha = riyadh_times(rc.parse_date("2026-10-29"))["Isha"] + timedelta(minutes=30)
        result = self.good("reschedule", target=self.target("event", e), date="2026-10-29", time_ref="after_isha")
        self.assertEqual(result["summary"], f"Move Workshop to Thu 29 Oct {isha:%H:%M}")

    def test_target_source_must_be_known(self):
        self.bad("reschedule", "target: source must be", target={"source": "decision", "id": 1}, date="2026-10-22")


# --------------------------------------------------------------------------
# set_mode
# --------------------------------------------------------------------------

class SetModeTests(ActionCase):
    def test_default_date_is_the_logical_day(self):
        self.now = datetime(2026, 10, 18, 0, 10)            # Sunday 00:10, sleep 00:30: still Saturday
        result = self.good("set_mode", mode="mvd")
        self.assertEqual(result["normalized"]["date"], "2026-10-17")
        self.assertEqual(result["summary"], "Make Sat 17 Oct a minimum day")
        self.now = datetime(2026, 10, 18, 0, 40)
        self.assertEqual(self.good("set_mode", mode="mvd")["normalized"]["date"], "2026-10-18")

    def test_apply_and_undo_a_new_day_plan(self):
        log = self.propose(("set_mode", {"mode": "mvd"}))
        out = self.apply(log)
        self.assertEqual(out["applied"][0]["ref"], {"table": "day_plans", "id": "2026-10-16"})
        self.assertEqual(self.row("day_plans", "2026-10-16")["mode"], "mvd")
        self.assertEqual(self.undo(log)["kept"], [])
        self.assertIsNone(self.row("day_plans", "2026-10-16"))

    def test_undo_restores_the_previous_mode_and_keeps_other_plan_data(self):
        self.insert("day_plans", date="2026-10-16", mode="normal", note="Gym day")
        log = self.propose(("set_mode", {"mode": "mvd"}))
        self.apply(log)
        self.undo(log)
        back = self.row("day_plans", "2026-10-16")
        self.assertEqual((back["mode"], back["note"]), ("normal", "Gym day"))

    def test_undo_of_a_row_compass_made_keeps_it_if_the_user_added_to_it(self):
        log = self.propose(("set_mode", {"mode": "mvd"}))
        self.apply(log)
        self.later(minutes=10)
        db.update_row(self.conn, "day_plans", "2026-10-16", {"note": "Tired"}, self.now)
        self.assertEqual(self.undo(log)["kept"], [])
        back = self.row("day_plans", "2026-10-16")
        self.assertEqual((back["mode"], back["note"]), ("normal", "Tired"))

    def test_undo_kept_when_the_mode_was_changed_since(self):
        log = self.propose(("set_mode", {"mode": "mvd"}))
        self.apply(log)
        db.update_row(self.conn, "day_plans", "2026-10-16", {"mode": "normal"}, self.now)
        out = self.undo(log)
        self.assertEqual(out["kept"][0]["reason"],
                         "The plan for Fri 16 Oct was changed after this, so it was left as it is.")

    def test_already_that_mode_starts_unchecked(self):
        self.insert("day_plans", date="2026-10-16", mode="mvd")
        result = self.good("set_mode", mode="mvd")
        self.assertFalse(result["checked"])
        self.assertEqual(result["warnings"], ["Fri 16 Oct is already a minimum day."])
        back = self.good("set_mode", mode="normal")
        self.assertTrue(back["checked"])
        self.assertEqual(back["summary"], "Back to a normal day for Fri 16 Oct")
        self.assertFalse(self.good("set_mode", mode="normal", date="2026-10-20")["checked"])

    def test_errors_and_past_dates(self):
        self.bad("set_mode", "mode: is required")
        self.bad("set_mode", "mode: must be one of", mode="lazy")
        self.assertEqual(self.good("set_mode", mode="mvd", date="2026-10-10")["warnings"],
                         ["Sat 10 Oct is in the past."])


# --------------------------------------------------------------------------
# complete_task and mark_assessment (D7)
# --------------------------------------------------------------------------

class CompleteTaskTests(ActionCase):
    def test_complete_and_undo(self):
        t = self.task()
        log = self.propose(("complete_task", {"target": {"source": "task", "id": t["id"]}}))
        self.assertEqual(self.good("complete_task", target=t["id"])["summary"], "Mark done: Write report")
        self.apply(log)
        done = self.row("tasks", t["id"])
        self.assertEqual((done["status"], done["completed_at"]), ("done", "2026-10-16T10:00"))
        self.assertEqual(self.undo(log)["kept"], [])
        back = self.row("tasks", t["id"])
        self.assertEqual((back["status"], back["completed_at"]), ("todo", None))

    def test_undo_restores_doing(self):
        t = self.task(status="doing")
        log = self.propose(("complete_task", {"target": t["id"]}))
        self.apply(log)
        self.undo(log)
        self.assertEqual(self.row("tasks", t["id"])["status"], "doing")

    def test_weekly_task_spawns_a_copy_and_undo_removes_it(self):
        t = self.task(title="Weekly report", recur="weekly", recur_dow=4, due="2026-10-15T23:59")
        log = self.propose(("complete_task", {"target": t["id"]}))
        ref = self.apply(log)["applied"][0]["ref"]
        spawned = self.row("tasks", ref["next_task_id"])
        self.assertEqual((spawned["status"], spawned["title"], spawned["due"]),
                         ("todo", "Weekly report", "2026-10-22T23:59"))
        self.assertEqual(self.undo(log)["kept"], [])
        self.assertIsNone(self.row("tasks", spawned["id"]))
        self.assertEqual(self.row("tasks", t["id"])["status"], "todo")
        self.assertEqual(self.count("tasks"), 1)

    def test_undo_leaves_everything_if_the_spawned_copy_was_touched(self):
        t = self.task(title="Weekly report", recur="weekly", recur_dow=4, due="2026-10-15T23:59")
        log = self.propose(("complete_task", {"target": t["id"]}))
        ref = self.apply(log)["applied"][0]["ref"]
        self.later(hours=1)
        db.update_row(self.conn, "tasks", ref["next_task_id"], {"status": "doing"}, self.now)
        out = self.undo(log)
        self.assertIn("The next copy of Weekly report was changed", out["kept"][0]["reason"])
        self.assertEqual(self.row("tasks", t["id"])["status"], "done")
        self.assertEqual(self.count("tasks"), 2)

    def test_undo_kept_when_the_task_was_edited_after(self):
        t = self.task()
        log = self.propose(("complete_task", {"target": t["id"]}))
        self.apply(log)
        db.update_row(self.conn, "tasks", t["id"], {"notes": "done early"}, self.now)
        self.assertEqual(len(self.undo(log)["kept"]), 1)
        self.assertEqual(self.row("tasks", t["id"])["status"], "done")

    def test_errors(self):
        done = self.task(status="done")
        self.bad("complete_task", "already done", target=done["id"])
        self.bad("complete_task", "No task with id 999", target=999)
        self.bad("complete_task", "target: is required")
        self.bad("complete_task", "target: source must be task", target={"source": "event", "id": 1})


class MarkAssessmentTests(ActionCase):
    def test_submitted_closes_its_task_and_undo_reopens_it(self):
        a = self.assessment()
        task_id = self.conn.execute("SELECT id FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0]
        result = self.good("mark_assessment", target=a["id"], status="submitted")
        self.assertEqual(result["summary"], "Mark SW 612 Quiz 3 as submitted")
        log = self.propose(("mark_assessment", {"target": a["id"], "status": "submitted"}))
        self.apply(log)
        self.assertEqual(self.row("assessments", a["id"])["status"], "submitted")
        self.assertEqual(self.row("tasks", task_id)["status"], "done")
        self.assertEqual(self.undo(log)["kept"], [])
        self.assertEqual(self.row("assessments", a["id"])["status"], "upcoming")
        self.assertEqual(self.row("tasks", task_id)["status"], "todo")
        self.assertEqual(self.count("tasks", "kind != 'study'"), 1)

    def test_missed_drops_the_task_and_undo_brings_it_back(self):
        a = self.assessment(title="SW 612 lab quiz")
        task_id = self.conn.execute("SELECT id FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0]
        log = self.propose(("mark_assessment", {"target": {"source": "assessment", "id": a["id"]},
                                                "status": "missed"}))
        self.apply(log)
        self.assertEqual(self.row("tasks", task_id)["status"], "dropped")
        self.undo(log)
        self.assertEqual(self.row("tasks", task_id)["status"], "todo")

    def test_warnings(self):
        done = self.assessment(title="Old", status="submitted")
        again = self.good("mark_assessment", target=done["id"], status="submitted")
        self.assertFalse(again["checked"])
        self.assertEqual(again["warnings"], ["Already marked submitted."])
        graded = self.assessment(title="Graded one", status="graded")
        result = self.good("mark_assessment", target=graded["id"], status="missed")
        self.assertEqual(result["warnings"], ["It is currently marked graded."])
        self.assertTrue(result["checked"])

    def test_undo_kept_when_edited_after(self):
        a = self.assessment()
        log = self.propose(("mark_assessment", {"target": a["id"], "status": "submitted"}))
        self.apply(log)
        self.later(minutes=3)
        db.update_row(self.conn, "assessments", a["id"], {"score": 8, "max_score": 10}, self.now)
        out = self.undo(log)
        self.assertEqual(out["kept"][0]["reason"], "SW 612 Quiz 3 was edited after this, so it was left as it is.")
        self.assertEqual(self.row("assessments", a["id"])["status"], "submitted")

    def test_errors(self):
        a = self.assessment()
        self.bad("mark_assessment", "status: must be submitted or missed", target=a["id"], status="graded")
        self.bad("mark_assessment", "status: must be submitted or missed", target=a["id"])
        self.bad("mark_assessment", "No assessment with id 999", target=999, status="missed")


class WhatNowTests(ActionCase):
    def test_read_only(self):
        result = self.good("what_now")
        self.assertEqual(result["summary"], "Show what to do now")
        log = self.propose(("what_now", {}))
        out = self.apply(log)
        self.assertEqual(out["applied"], [{"key": "1", "ref": None}])
        self.assertFalse(out["undo_available"])
        with self.assertRaisesRegex(actions.Conflict, "made no changes"):
            self.undo(log)


# --------------------------------------------------------------------------
# Applying: edits, atomicity, selections
# --------------------------------------------------------------------------

class ApplyTests(ActionCase):
    def three(self):
        return self.propose(
            ("add_task", {"title": "Call dad"}),
            ("add_assessment", {"course_id": self.sw612["id"], "type": "quiz", "title": "Quiz 3",
                                "date": "2026-10-19", "time": "13:00"}),
            ("set_mode", {"mode": "mvd"}))

    def test_apply_only_what_is_checked(self):
        log = self.three()
        out = actions.apply_proposal(self.conn, self.now, log, [
            {"key": "1", "checked": True}, {"key": "2", "checked": False}, {"key": "3", "checked": True}])
        self.assertEqual([a["key"] for a in out["applied"]], ["1", "3"])
        self.assertEqual((self.count("tasks"), self.count("assessments"), self.count("day_plans")), (1, 0, 1))

    def test_items_left_out_are_not_applied(self):
        log = self.three()
        out = actions.apply_proposal(self.conn, self.now, log, [{"key": "2", "checked": True}])
        self.assertEqual([a["key"] for a in out["applied"]], ["2"])

    def test_edited_fields_win_and_null_clears_one(self):
        log = self.three()
        out = actions.apply_proposal(self.conn, self.now, log, [
            {"key": "2", "checked": True, "fields": {"title": "Quiz 4", "time": None, "weight": 7}}])
        a = self.row("assessments", out["applied"][0]["ref"]["id"])
        self.assertEqual((a["title"], a["due"], a["weight"]), ("SW 612 Quiz 4", "2026-10-19T23:59", 7))
        stored = json.loads(self.conn.execute("SELECT proposal FROM assistant_log WHERE id = ?", (log,)).fetchone()[0])
        self.assertEqual(stored["items"][1]["fields"]["title"], "Quiz 4")

    def test_an_edit_can_fix_an_item_that_was_invalid(self):
        log = self.propose(("add_task", {"title": "x", "time": "17:00"}))        # time without a date
        broken = actions.proposal_items(self.conn, self.now, log)[0]
        self.assertIn("date: is required", broken["error"])
        self.assertFalse(broken["checked"])
        actions.apply_proposal(self.conn, self.now, log, [{"key": "1", "checked": True, "fields": {"date": "2026-10-20"}}])
        self.assertEqual(self.row("tasks", 1)["due"], "2026-10-20T17:00")

    def test_all_or_nothing(self):
        t = self.task(title="Other")
        log = self.propose(("add_task", {"title": "First"}),
                           ("complete_task", {"target": t["id"]}))
        db.update_row(self.conn, "tasks", t["id"], {"status": "done"}, self.now)       # closed since the preview
        before = self.count("tasks")
        with self.assertRaises(db.ValidationError) as ctx:
            self.apply(log, total=2)
        self.assertEqual(str(ctx.exception), "Nothing was changed: That task is already done")
        self.assertEqual(self.count("tasks"), before)
        row = self.conn.execute("SELECT status, applied FROM assistant_log WHERE id = ?", (log,)).fetchone()
        self.assertEqual((row[0], row[1]), ("pending", None))

    def test_a_failure_in_the_middle_does_not_leave_a_savepoint_open(self):
        log = self.propose(("add_task", {"title": "x"}), ("add_task", {"title": "y", "time": "17:00"}))
        with self.assertRaises(db.ValidationError):
            self.apply(log, total=2)
        self.assertEqual(self.count("tasks"), 0)
        # The connection is still usable and a later apply works.
        self.apply(self.propose(("add_task", {"title": "z"})))
        self.assertEqual(self.count("tasks"), 1)

    def test_a_proposal_is_applied_once(self):
        log = self.propose(("add_task", {"title": "x"}))
        self.apply(log)
        with self.assertRaises(actions.Conflict) as ctx:
            self.apply(log)
        self.assertEqual(ctx.exception.message, "That proposal was already applied")
        self.assertEqual(self.count("tasks"), 1)

    def test_selection_errors(self):
        log = self.three()
        with self.assertRaisesRegex(db.ValidationError, "Nothing was selected"):
            actions.apply_proposal(self.conn, self.now, log, [{"key": "1", "checked": False}])
        with self.assertRaisesRegex(db.ValidationError, "no item with key 9"):
            actions.apply_proposal(self.conn, self.now, log, [{"key": "9", "checked": True}])
        with self.assertRaisesRegex(db.ValidationError, "appears twice"):
            actions.apply_proposal(self.conn, self.now, log, [{"key": "1", "checked": True}] * 2)
        with self.assertRaisesRegex(db.ValidationError, "must be a list"):
            actions.apply_proposal(self.conn, self.now, log, "all")
        with self.assertRaisesRegex(db.ValidationError, "fields: must be an object"):
            actions.apply_proposal(self.conn, self.now, log, [{"key": "1", "checked": True, "fields": 5}])
        with self.assertRaises(db.NotFound):
            actions.apply_proposal(self.conn, self.now, 999, [])
        self.assertEqual(self.count("tasks"), 0)

    def test_the_log_records_what_was_applied(self):
        log = self.propose(("add_task", {"title": "x"}), text="remind me to x", engine_name="parser", ms=12)
        self.apply(log)
        entry = actions.list_log(self.conn)[0]
        self.assertEqual((entry["id"], entry["status"], entry["text"], entry["engine"], entry["ms"],
                          entry["applied_at"], entry["undo_available"]),
                         (log, "applied", "remind me to x", "parser", 12, "2026-10-16T10:00", True))
        self.assertEqual(entry["applied"][0]["summary"], "Add task: x")
        self.assertNotIn("undo", entry)
        self.assertNotIn("proposal", entry)

    def test_proposal_items_are_checked_again_now(self):
        t = self.task()
        log = self.propose(("complete_task", {"target": t["id"]}))
        self.assertTrue(actions.proposal_items(self.conn, self.now, log)[0]["checked"])
        db.update_row(self.conn, "tasks", t["id"], {"status": "dropped"}, self.now)
        item = actions.proposal_items(self.conn, self.now, log)[0]
        self.assertEqual(item["error"], "That task is already dropped")
        self.assertFalse(item["checked"])


# --------------------------------------------------------------------------
# Undoing a whole request
# --------------------------------------------------------------------------

class UndoTests(ActionCase):
    def applied_three(self):
        a = self.assessment(title="Quiz 9")
        t = self.task()
        log = self.propose(
            ("add_task", {"title": "Call dad"}),
            ("reschedule", {"target": {"source": "assessment", "id": a["id"]}, "date": "2026-10-22"}),
            ("complete_task", {"target": t["id"]}))
        out = self.apply(log, total=3)
        return log, a, t, out

    def test_undo_everything(self):
        log, a, t, _ = self.applied_three()
        out = self.undo(log)
        self.assertEqual([u["key"] for u in out["undone"]], ["1", "2", "3"])
        self.assertEqual(out["kept"], [])
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-19T13:00")
        self.assertEqual(self.row("tasks", t["id"])["status"], "todo")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks WHERE title = 'Call dad'").fetchone()[0], 0)
        entry = actions.list_log(self.conn)[0]
        self.assertEqual((entry["status"], entry["undone_at"], entry["undo_available"]),
                         ("undone", "2026-10-16T10:00", False))

    def test_partial_undo_keeps_what_changed_in_between(self):
        log, a, t, _ = self.applied_three()
        self.later(minutes=7)
        db.update_row(self.conn, "assessments", a["id"], {"weight": 15}, self.now)
        out = self.undo(log)
        self.assertEqual([u["key"] for u in out["undone"]], ["1", "3"])
        self.assertEqual(out["kept"], [{"key": "2",
                                        "reason": "SW 612 Quiz 9 was edited after this, so it was left as it is."}])
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-22T13:00")
        self.assertEqual(self.row("tasks", t["id"])["status"], "todo")
        entry = actions.list_log(self.conn)[0]
        self.assertEqual((entry["status"], entry["undo_available"]), ("applied", True))

    def test_undoing_again_keeps_it_while_it_is_still_different(self):
        log, a, t, _ = self.applied_three()
        db.update_row(self.conn, "assessments", a["id"], {"weight": 15}, self.now)
        self.undo(log)
        self.later(minutes=1)
        db.update_row(self.conn, "assessments", a["id"], {"weight": None}, self.now)    # same values, new stamp
        again = self.undo(log)
        self.assertEqual((again["undone"], [k["key"] for k in again["kept"]]), ([], ["2"]))

    def test_undoing_again_works_once_the_row_is_as_compass_left_it(self):
        log, a, t, _ = self.applied_three()
        db.update_row(self.conn, "assessments", a["id"], {"weight": 15}, self.now)
        self.assertEqual([k["key"] for k in self.undo(log)["kept"]], ["2"])
        db.update_row(self.conn, "assessments", a["id"], {"weight": None}, self.now)     # reverted by hand
        again = self.undo(log)
        self.assertEqual(([u["key"] for u in again["undone"]], again["kept"]), (["2"], []))
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-19T13:00")

    def test_second_undo_completes_when_the_blocker_is_gone(self):
        log, a, t, _ = self.applied_three()
        task_id = self.conn.execute("SELECT id FROM tasks WHERE title = 'Call dad'").fetchone()[0]
        db.update_row(self.conn, "tasks", task_id, {"estimate_min": 90}, self.now)
        first = self.undo(log)
        self.assertEqual([k["key"] for k in first["kept"]], ["1"])
        db.delete_row(self.conn, "tasks", task_id)                       # removed by hand: nothing left to undo
        second = self.undo(log)
        self.assertEqual(([u["key"] for u in second["undone"]], second["kept"]), (["1"], []))
        self.assertEqual(actions.list_log(self.conn)[0]["status"], "undone")
        with self.assertRaisesRegex(actions.Conflict, "already undone"):
            self.undo(log)

    def test_undo_conflicts(self):
        pending = self.propose(("add_task", {"title": "x"}))
        with self.assertRaisesRegex(actions.Conflict, "Nothing to undo: it was pending"):
            self.undo(pending)
        with self.assertRaises(db.NotFound):
            self.undo(999)

    def test_undo_is_atomic_if_something_unexpected_fails(self):
        log, a, t, _ = self.applied_three()
        self.conn.commit()
        original = actions.OPS["add_task"]
        # Items are undone newest first, so the add_task (key 1) goes last and fails.
        actions.OPS["add_task"] = actions.Op(original.check, original.apply, lambda ctx, undo: 1 / 0)
        try:
            with self.assertRaises(ZeroDivisionError):
                self.undo(log)
        finally:
            actions.OPS["add_task"] = original
        self.assertEqual(self.row("tasks", t["id"])["status"], "done")                  # key 3 was rolled back
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-22T13:00")   # and key 2
        self.assertEqual(len(self.undo(log)["undone"]), 3)


# --------------------------------------------------------------------------
# The log table
# --------------------------------------------------------------------------

class LogTests(ActionCase):
    def test_more_than_five_actions_is_refused_for_tell(self):
        items = [("add_task", {"title": f"t{i}"}) for i in range(6)]
        with self.assertRaisesRegex(db.ValidationError, "At most 5"):
            self.propose(*items)
        self.propose(*items, kind="moodle")

    def test_keys_and_kinds(self):
        log = self.propose(("add_task", {"title": "a"}), ("add_task", {"title": "b"}))
        self.assertEqual([i["key"] for i in actions.proposal_items(self.conn, self.now, log)], ["1", "2"])
        with self.assertRaises(db.ValidationError):
            self.propose(("add_task", {"title": "a"}), kind="sms")
        with self.assertRaisesRegex(db.ValidationError, "keys must be different"):
            actions.create_proposal(self.conn, self.now, "moodle", "", [
                {"key": "a", "op": "add_task", "fields": {}}, {"key": "a", "op": "add_task", "fields": {}}])

    def test_the_same_source_is_proposed_once(self):
        self.propose(("add_task", {"title": "a"}), kind="email", source_ref="email:abc")
        with self.assertRaises(sqlite3.IntegrityError):
            self.propose(("add_task", {"title": "a"}), kind="email", source_ref="email:abc")
        self.propose(("add_task", {"title": "a"}), kind="email")            # no ref: no limit
        self.propose(("add_task", {"title": "a"}), kind="email")

    def test_list_newest_first_with_a_limit(self):
        ids = []
        for i in range(4):
            self.later(minutes=1)
            ids.append(self.propose(("add_task", {"title": f"t{i}"}), text=f"t{i}"))
        listed = actions.list_log(self.conn, 3)
        self.assertEqual([e["id"] for e in listed], ids[::-1][:3])

    def test_clear_keeps_pending(self):
        done = self.propose(("add_task", {"title": "a"}))
        self.apply(done)
        pending = self.propose(("add_task", {"title": "b"}))
        self.assertEqual(actions.clear_log(self.conn), 1)
        self.assertEqual([e["id"] for e in actions.list_log(self.conn)], [pending])
        self.assertEqual(self.count("tasks"), 1)                 # history is gone, the work stays

    def test_purge_after_90_days_except_pending(self):
        old_applied = self.propose(("add_task", {"title": "a"}))
        self.apply(old_applied)
        old_pending = self.propose(("add_task", {"title": "b"}))
        old_dismissed = self.propose(("add_task", {"title": "c"}))
        self.conn.execute("UPDATE assistant_log SET status = 'dismissed' WHERE id = ?", (old_dismissed,))
        self.now = NOW + timedelta(days=89, hours=23)
        recent = self.propose(("add_task", {"title": "d"}))
        self.assertEqual(db.purge_assistant_log(self.conn, NOW + timedelta(days=89)), 0)
        self.assertEqual(db.purge_assistant_log(self.conn, NOW + timedelta(days=91)), 2)
        left = {r[0] for r in self.conn.execute("SELECT id FROM assistant_log")}
        self.assertEqual(left, {old_pending, recent})


if __name__ == "__main__":
    unittest.main()
