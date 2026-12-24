"""Terms: what a new term would archive, the rollover itself and when Compass asks."""

import unittest
from datetime import date, datetime
from unittest import mock

from app import db, engine, icsio, moodlesync, terms
from app import recurrence as rc
from app.db import ValidationError
from tests import support  # noqa: F401  (pins the time zone)

NOW = datetime(2026, 12, 24, 9, 0)
TODAY = NOW.date()


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        db.migrate(self.conn)
        db.set_settings(self.conn, {"term_name": "Fall 2026", "term_start": "2026-09-06", "term_end": "2026-12-17"})
        self.lec = self.add("courses", code="CS 101", title="Programming", absence_limit=6)
        self.lab = self.add("courses", code="CS 101 L", title="Programming Lab", kind="lab")
        self.taught = self.add("courses", code="CS 500", title="Seminar", kind="teaching")
        self.project = self.add("courses", code="LAB", title="Lab project", kind="project")
        self.area = self.add("courses", code="HOME", title="Household", kind="area")

    def add(self, table, **data):
        return db.insert_row(self.conn, table, data, NOW)

    def weekly(self, title, course=None, **kw):
        base = dict(title=title, course_id=course and course["id"], recurrence="weekly", days_of_week=[1],
                    start="2026-09-07T10:00", end="2026-09-07T11:00")
        base.update(kw)
        return self.add("events", **base)


class PreviewTests(Base):
    def test_current_and_suggested(self):
        p = terms.preview(self.conn, TODAY)
        self.assertEqual(p["current"], {"name": "Fall 2026", "start": "2026-09-06", "end": "2026-12-17"})
        self.assertEqual(p["suggested"], {"old_name": "Fall 2026", "old_end": "2026-12-17"})
        self.assertEqual(terms.preview(self.conn, TODAY, "2026-12-10")["suggested"]["old_end"], "2026-12-10")
        db.set_settings(self.conn, {"term_name": "", "term_end": ""})
        self.assertEqual(terms.preview(self.conn, TODAY)["suggested"],
                         {"old_name": "Term ending 2026-12-24", "old_end": "2026-12-24"})
        with self.assertRaises(ValidationError):
            terms.preview(self.conn, TODAY, "soon")

    def test_containers_with_their_work_and_the_default_choice(self):
        self.add("courses", code="OLD", title="Old", archived=1)
        self.add("tasks", title="Read", category="academic", course_id=self.project["id"])
        self.add("tasks", title="Done", category="academic", course_id=self.project["id"], status="done")
        self.add("assessments", course_id=self.taught["id"], type="final", title="Final", due="2027-01-05T10:00")
        self.add("assessments", course_id=self.taught["id"], type="quiz", title="Past", due="2026-11-01T10:00")
        rows = {c["code"]: c for c in terms.preview(self.conn, TODAY)["containers"]}
        self.assertEqual({k: v["archive"] for k, v in rows.items()},
                         {"CS 101": True, "CS 101 L": True, "CS 500": True, "LAB": False, "HOME": False})
        self.assertEqual((rows["LAB"]["open_tasks"], rows["CS 500"]["open_tasks"]), (1, 0))
        self.assertEqual(rows["CS 500"]["upcoming"], [{"title": "Final", "due": "2027-01-05T10:00"}])
        self.assertEqual((rows["CS 500"]["id"], rows["CS 500"]["kind"], rows["CS 500"]["title"]),
                         (self.taught["id"], "teaching", "Seminar"))

    def test_loose_events_are_running_weekly_events_without_a_container(self):
        gym = self.weekly("Gym")
        self.weekly("Ended", repeat_until="2026-10-01")
        self.weekly("Class", self.lec)
        self.add("events", title="One off", start="2026-12-30T10:00", end="2026-12-30T11:00")
        self.assertEqual(terms.preview(self.conn, TODAY)["loose_events"], [{"id": gym["id"], "title": "Gym"}])


class PromptTests(unittest.TestCase):
    def test_a_week_after_the_last_day(self):
        s = {"role": "student", "term_end": "2026-12-17"}
        self.assertFalse(terms.prompt_due(s, date(2026, 12, 23)))
        self.assertTrue(terms.prompt_due(s, date(2026, 12, 24)))
        self.assertTrue(terms.prompt_due(dict(s, role="instructor"), date(2027, 3, 1)))

    def test_never_without_an_end_date_or_for_other_roles(self):
        self.assertFalse(terms.prompt_due({"role": "student", "term_end": ""}, TODAY))
        self.assertFalse(terms.prompt_due({"role": "other", "term_end": "2026-01-01"}, TODAY))


class RolloverTests(Base):
    """Fall 2026 ends on 17 December; Spring 2027 runs from 10 January."""

    def setUp(self):
        super().setUp()
        self.klass = self.weekly("Lecture", self.lec, kind="lecture")
        self.lab_class = self.weekly("Lab class", self.lab, kind="lab", repeat_until="2026-12-10")
        self.meeting = self.weekly("Project meeting", self.project)
        self.gym = self.weekly("Gym")
        self.job = self.weekly("Old job")
        self.earlier = self.add("courses", code="MA 100", title="Calculus", archived=1)
        self.forgotten = self.weekly("Calculus", self.earlier)

    def body(self, **kw):
        body = {"old_name": "Fall 2026", "old_end": "2026-12-17", "name": "Spring 2027", "start": "2027-01-10",
                "end": "2027-05-13", "archive_ids": [self.lec["id"], self.lab["id"], self.taught["id"]],
                "end_event_ids": [self.job["id"]]}
        body.update(kw)
        return body

    def event(self, event):
        return db.get_row(self.conn, "events", event["id"])

    def course(self, course):
        return db.get_row(self.conn, "courses", course["id"])

    def snapshot(self):
        return "\n".join(self.conn.iterdump())

    def test_the_containers_are_archived_and_the_new_term_starts(self):
        result = terms.rollover(self.conn, NOW, self.body())
        self.assertEqual(result, {"archived": [self.lec["id"], self.lab["id"], self.taught["id"]], "capped_events": 3,
                                  "current": {"name": "Spring 2027", "start": "2027-01-10", "end": "2027-05-13"}})
        for course in (self.lec, self.lab, self.taught):
            row = self.course(course)
            self.assertEqual((row["archived"], row["term"]), (1, "Fall 2026"))
        self.assertEqual((self.course(self.project)["archived"], self.course(self.project)["term"]), (0, ""))
        self.assertEqual(self.course(self.earlier)["term"], "")
        s = db.get_settings(self.conn)
        self.assertEqual(s["past_terms"], [{"name": "Fall 2026", "start": "2026-09-06", "end": "2026-12-17",
                                            "closed_at": "2026-12-24T09:00"}])

    def test_weekly_events_are_capped(self):
        terms.rollover(self.conn, NOW, self.body())
        self.assertEqual([self.event(e)["repeat_until"] for e in
                          (self.klass, self.lab_class, self.forgotten, self.job, self.meeting, self.gym)],
                         ["2026-12-17", "2026-12-10", "2026-12-17", "2026-12-17", None, None])

    def test_an_event_is_never_capped_before_it_starts(self):
        late = self.weekly("Make-up class", self.lec, start="2026-12-28T10:00", end="2026-12-28T11:00")
        terms.rollover(self.conn, NOW, self.body())
        self.assertEqual(self.event(late)["repeat_until"], "2026-12-28")

    def test_nothing_of_an_archived_course_happens_after_the_old_term(self):
        terms.rollover(self.conn, NOW, self.body())
        data = db.load_data(self.conn)
        gone = {self.lec["id"], self.lab["id"], self.taught["id"], self.earlier["id"]}
        monday = date(2027, 1, 11)
        when = datetime(2027, 1, 11, 7, 0)
        fixed = [o["title"] for o in engine.suggest_day(monday, when, data)["fixed"]]
        self.assertEqual(sorted(fixed), ["Gym", "Project meeting"])
        calendar = engine.calendar_items(date(2026, 12, 18), date(2027, 5, 13), data, when)
        self.assertFalse(gone & {i["course_id"] for i in calendar})
        self.assertFalse({r["course_id"] for r in engine.reminders(when, 200, data)} & gone)
        after = {}                                          # title -> has a date after the old term
        for block in icsio.export_ics(data, when).split("BEGIN:VEVENT")[1:]:
            fields = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
            title = fields["SUMMARY"]
            after[title] = after.get(title, False) or fields["DTSTART"][:8] > "20261217"
        self.assertEqual({k for k, v in after.items() if v}, {"Gym", "Project meeting"})

    def test_an_archived_course_is_hidden_from_the_calendar_and_the_export(self):
        self.add("assessments", course_id=self.lec["id"], type="midterm", title="Old midterm", due="2026-10-12T10:00")
        extra = self.add("events", title="Make-up", course_id=self.lec["id"], kind="lecture",
                         start="2027-01-18T10:00", end="2027-01-18T11:00")
        self.add("tasks", title="Open report", category="academic", course_id=self.lec["id"], due="2027-01-20T10:00")
        self.add("attendance", event_id=self.klass["id"], date="2026-12-14", status="absent")
        terms.rollover(self.conn, NOW, self.body())
        data = db.load_data(self.conn)
        items = engine.calendar_items(date(2026, 9, 1), date(2027, 5, 31), data, NOW)
        titles = {i["title"] for i in items}
        self.assertFalse({"Old midterm", "Make-up", "Open report"} & titles)
        past = [i for i in items if i["title"] == "Lecture" and i["date"] == "2026-12-14"]
        self.assertEqual([i["attendance"] for i in past], ["absent"])
        for scope in ("all", "academic"):
            text = icsio.export_ics(data, NOW, scope)
            for title in ("Old midterm", "Make-up", "Open report", "SUMMARY:Lecture", "CS 101"):
                self.assertNotIn(title, text, scope)
        self.assertEqual(db.get_row(self.conn, "events", extra["id"])["title"], "Make-up")

    def test_a_one_off_class_of_an_archived_course_is_not_on_today_or_reminded(self):
        self.add("events", title="Make-up", course_id=self.lec["id"], kind="lecture", required=1,
                 start="2027-01-18T10:00", end="2027-01-18T11:00")
        terms.rollover(self.conn, NOW, self.body())
        data = db.load_data(self.conn)
        when = datetime(2027, 1, 18, 7, 0)
        self.assertNotIn("Make-up", [o["title"] for o in engine.suggest_day(when.date(), when, data)["fixed"]])
        self.assertNotIn("Make-up", [r["title"] for r in engine.reminders(when, 24, data)])

    def test_past_attendance_and_absences_are_unchanged(self):
        for day, status in (("2026-12-07", "absent"), ("2026-12-14", "present"), ("2026-12-17", "absent")):
            self.add("attendance", event_id=self.klass["id"], date=day, status=status)
        def count():
            data = db.load_data(self.conn)
            return (engine.absence_count(self.course(self.lec), data["events"], data["attendance"],
                                         data["settings"]["term_end"]), data["attendance"])
        db.update_row(self.conn, "events", self.klass["id"], {"days_of_week": [1, 4]}, NOW)   # 17 December is a Thursday
        before = count()
        self.assertEqual(before[0], 2)
        terms.rollover(self.conn, NOW, self.body())
        self.assertEqual(count(), before)

    def test_the_same_code_can_be_added_again_and_moodle_maps_to_it(self):
        def mapping(mid, ids, ignored=0):
            self.conn.execute("INSERT INTO moodle_courses (moodle_id, shortname, fullname, course_ids, ignored, "
                              "updated_at) VALUES (?, 'CS101', 'CS 101', ?, ?, '2026-09-01T08:00')",
                              (mid, str(ids), ignored))
        mapping(1, [self.lec["id"], self.lab["id"]])
        mapping(2, [self.lec["id"], self.project["id"]])
        mapping(3, [])
        terms.rollover(self.conn, NOW, self.body())
        ignored = dict(self.conn.execute("SELECT moodle_id, ignored FROM moodle_courses").fetchall())
        self.assertEqual(ignored, {1: 1, 2: 0, 3: 0})
        self.assertEqual([m["moodle_id"] for m in moodlesync.mapping_needed(self.conn)], [3])
        new = self.add("courses", code="CS 101", title="Programming again")
        out = moodlesync.resolve_mapping(self.conn, NOW, [{"id": 9, "shortname": "CS101", "fullname": "CS 101"}],
                                         db.select_rows(self.conn, "courses"))
        self.assertEqual(out[9], {"course_ids": [new["id"]], "ignored": False})

    def test_the_user_can_keep_a_course_and_archive_a_project(self):
        result = terms.rollover(self.conn, NOW, self.body(archive_ids=[self.project["id"]], end_event_ids=[]))
        self.assertEqual(result["archived"], [self.project["id"]])
        self.assertIsNone(self.event(self.klass)["repeat_until"])
        self.assertEqual(self.event(self.meeting)["repeat_until"], "2026-12-17")
        days = [o["date"] for o in rc.expand_events([self.event(self.klass)], date(2027, 5, 10), date(2027, 5, 31),
                                                    db.get_settings(self.conn)["term_end"])]
        self.assertEqual(days, ["2027-05-10"])

    def test_a_blank_old_name_gets_one(self):
        terms.rollover(self.conn, NOW, self.body(old_name="  "))
        self.assertEqual(self.course(self.lec)["term"], "Term ending 2026-12-17")
        self.assertEqual(db.get_settings(self.conn)["past_terms"][0]["name"], "Term ending 2026-12-17")

    def test_history_is_newest_first_and_at_most_sixty(self):
        old = [{"name": f"T{i}", "start": "", "end": "2000-01-01", "closed_at": "2000-01-01T00:00"} for i in range(60)]
        db.set_settings(self.conn, {"past_terms": old})
        terms.rollover(self.conn, NOW, self.body())
        past = db.get_settings(self.conn)["past_terms"]
        self.assertEqual((len(past), past[0]["name"], past[1]["name"], past[-1]["name"]), (60, "Fall 2026", "T0", "T58"))

    def test_the_overview_counts_the_archived_containers(self):
        terms.rollover(self.conn, NOW, self.body())
        o = terms.overview(self.conn, TODAY)
        self.assertEqual(o["current"]["name"], "Spring 2027")
        self.assertEqual([(p["name"], p["count"]) for p in o["past"]], [("Fall 2026", 3)])
        self.assertFalse(o["prompt"])
        self.assertTrue(terms.overview(self.conn, date(2027, 5, 20))["prompt"])

    def test_a_failure_midway_changes_nothing(self):
        before = self.snapshot()
        with mock.patch.object(db, "set_settings", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                terms.rollover(self.conn, NOW, self.body())
        self.assertEqual(self.snapshot(), before)

    def test_bad_requests_are_refused_before_anything_changes(self):
        before = self.snapshot()
        bad = [{"old_end": "2027-01-10"}, {"start": "2027-05-13"}, {"end": "2027-01-01"}, {"start": "soon"},
               {"old_end": None}, {"name": " "}, {"name": 5}, {"name": "x" * 61}, {"old_name": "x" * 61},
               {"archive_ids": "1"}, {"archive_ids": [999]}, {"archive_ids": [True]},
               {"archive_ids": [self.earlier["id"]]}, {"end_event_ids": [999]},
               {"end_event_ids": [self.klass["id"]]}, {"end_event_ids": None}]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValidationError):
                terms.rollover(self.conn, NOW, self.body(**change))
        with self.assertRaises(ValidationError):
            terms.rollover(self.conn, NOW, None)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
