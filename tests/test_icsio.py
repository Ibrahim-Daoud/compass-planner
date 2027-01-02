import time
import unittest
from datetime import date, datetime, timedelta

from app import icsio, localtime
from tests.support import NOW, mk_assessment, mk_course, mk_data, mk_event, mk_settings, mk_task, us_eastern

CRLF = "\r\n"


def physical_lines(text):
    assert text.endswith(CRLF)
    return text[:-2].split(CRLF)


def logical_lines(text):
    """Unfold a generated calendar (continuation lines start with one space)."""
    out = []
    for line in physical_lines(text):
        if line.startswith(" "):
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def components(text):
    """Split into VEVENT blocks (lists of logical lines)."""
    blocks, current = [], None
    for line in logical_lines(text):
        if line == "BEGIN:VEVENT":
            current = []
        elif line == "END:VEVENT":
            blocks.append(current)
            current = None
        elif current is not None:
            current.append(line)
    return blocks


class TextHelperTests(unittest.TestCase):
    def test_escape_and_unescape_round_trip(self):
        raw = "Lab 4, part 1; back\\slash\nsecond line"
        escaped = icsio.escape_text(raw)
        self.assertEqual(escaped, "Lab 4\\, part 1\\; back\\\\slash\\nsecond line")
        self.assertEqual(icsio.unescape_text(escaped), raw)
        self.assertEqual(icsio.unescape_text("a\\Nb"), "a\nb")

    def test_fold_limits_octets_and_keeps_characters_whole(self):
        line = "SUMMARY:" + "م" * 100          # 2-byte characters
        folded = icsio.fold_line(line)
        parts = folded.split(CRLF)
        self.assertGreater(len(parts), 1)
        for i, part in enumerate(parts):
            self.assertLessEqual(len(part.encode("utf-8")), 75)
            if i:
                self.assertTrue(part.startswith(" "))
        self.assertEqual("".join(p if i == 0 else p[1:] for i, p in enumerate(parts)), line)

    def test_short_lines_untouched(self):
        self.assertEqual(icsio.fold_line("SUMMARY:Hi"), "SUMMARY:Hi")

    def test_exactly_75_octets_not_folded(self):
        line = "X" * 75
        self.assertEqual(icsio.fold_line(line), line)
        self.assertEqual(len(icsio.fold_line("X" * 76).split(CRLF)), 2)


class ExportTests(unittest.TestCase):
    def data(self):
        course = mk_course(1, "SW 614")
        lecture = mk_event(12, title="SW 614 Lecture", kind="lecture", required=1, course_id=1,
                           recurrence="weekly", days_of_week=[0, 2], location="Room B-204",
                           start="2026-10-18T10:00", end="2026-10-18T10:50")
        workshop = mk_event(13, title="Games Evening", kind="event", all_day=1, confirmed=0,
                            start="2026-10-22T00:00", end="2026-10-22T23:59")
        return mk_data(
            settings=mk_settings(term_end="2026-10-27"), courses=[course], events=[lecture, workshop],
            assessments=[mk_assessment(5, 1, title="Quiz, 2; scheduling", type="quiz",
                                       due="2026-10-25T12:00", weight=10),
                         mk_assessment(6, 1, title="Old", status="graded"),
                         mk_assessment(7, 1, title="Moodle one", due="2026-10-26T12:00",
                                       uid="9988@moodle.example")],
            tasks=[mk_task(3, title="Write report", due="2026-10-23T23:59", notes="Chapter 2"),
                   mk_task(4, title="No due"), mk_task(8, title="Done", due="2026-10-23T10:00", status="done")])

    def export(self, scope="all"):
        return icsio.export_ics(self.data(), NOW, scope)

    def test_structure_and_line_rules(self):
        text = self.export()
        self.assertTrue(text.startswith("BEGIN:VCALENDAR" + CRLF))
        self.assertTrue(text.endswith("END:VCALENDAR" + CRLF))
        self.assertNotIn("\n", text.replace(CRLF, ""))        # only CRLF line endings
        for line in physical_lines(text):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        lines = logical_lines(text)
        self.assertIn("VERSION:2.0", lines)
        self.assertTrue(any(l.startswith("PRODID:") for l in lines))
        depth = []
        for line in lines:
            if line.startswith("BEGIN:"):
                depth.append(line[6:])
            elif line.startswith("END:"):
                self.assertEqual(depth.pop(), line[4:])
        self.assertEqual(depth, [])

    def test_every_event_has_required_properties(self):
        for block in components(self.export()):
            names = {l.split(":", 1)[0].split(";")[0] for l in block}
            self.assertTrue({"UID", "DTSTAMP", "DTSTART", "SUMMARY"} <= names, block)

    def test_uids_are_stable_and_unique(self):
        first = [l for b in components(self.export()) for l in b if l.startswith("UID:")]
        second = [l for b in components(self.export()) for l in b if l.startswith("UID:")]
        self.assertEqual(first, second)
        self.assertEqual(len(first), len(set(first)))
        self.assertIn("UID:compass-event-12-20261020@compass.local", first)
        self.assertIn("UID:compass-assessment-5@compass.local", first)
        self.assertIn("UID:compass-task-3@compass.local", first)
        self.assertIn("UID:9988@moodle.example", first)       # an imported UID is preserved

    def test_weekly_event_expanded_within_term_with_utc_times(self):
        blocks = [b for b in components(self.export()) if "UID:compass-event-12-20261020@compass.local" in b]
        block = blocks[0]
        self.assertIn("DTSTART:20261020T070000Z", block)       # 10:00 Riyadh = 07:00 UTC
        self.assertIn("DTEND:20261020T075000Z", block)
        self.assertIn("LOCATION:Room B-204", block)
        self.assertIn("CATEGORIES:SW 614", block)
        dates = sorted(l.split("-")[3].split("@")[0] for b in components(self.export()) for l in b
                       if l.startswith("UID:compass-event-12-"))
        self.assertEqual(dates, ["20261018", "20261020", "20261025", "20261027"])

    def test_alarms_use_reminder_leads(self):
        lecture = [b for b in components(self.export()) if "UID:compass-event-12-20261020@compass.local" in b][0]
        self.assertEqual([l for l in lecture if l.startswith("TRIGGER")], ["TRIGGER:-PT15M"])
        quiz = [b for b in components(self.export()) if "UID:compass-assessment-5@compass.local" in b][0]
        self.assertEqual([l for l in quiz if l.startswith("TRIGGER")], ["TRIGGER:-PT1440M", "TRIGGER:-PT120M"])
        self.assertEqual(quiz.count("BEGIN:VALARM"), quiz.count("END:VALARM"))
        self.assertIn("ACTION:DISPLAY", quiz)

    def test_text_is_escaped(self):
        quiz = [b for b in components(self.export()) if "UID:compass-assessment-5@compass.local" in b][0]
        self.assertIn("SUMMARY:Quiz\\, 2\\; scheduling", quiz)

    def test_all_day_tentative_event(self):
        block = [b for b in components(self.export()) if "SUMMARY:Games Evening" in b][0]
        self.assertIn("DTSTART;VALUE=DATE:20261022", block)
        self.assertIn("DTEND;VALUE=DATE:20261023", block)     # exclusive end
        self.assertIn("STATUS:TENTATIVE", block)
        self.assertNotIn("BEGIN:VALARM", block)

    def test_only_open_dated_items_exported(self):
        summaries = [l for b in components(self.export()) for l in b if l.startswith("SUMMARY:")]
        self.assertIn("SUMMARY:Task: Write report", summaries)
        self.assertNotIn("SUMMARY:Task: No due", summaries)
        self.assertNotIn("SUMMARY:Task: Done", summaries)
        self.assertNotIn("SUMMARY:Old", summaries)

    def test_academic_scope_drops_non_course_events_and_non_academic_tasks(self):
        text = self.export("academic")
        summaries = [l for b in components(text) for l in b if l.startswith("SUMMARY:")]
        self.assertNotIn("SUMMARY:Games Evening", summaries)
        self.assertIn("SUMMARY:SW 614 Lecture", summaries)
        data = self.data()
        data["tasks"].append(mk_task(9, title="Book room", category="club", due="2026-10-23T10:00"))
        self.assertNotIn("SUMMARY:Task: Book room", icsio.export_ics(data, NOW, "academic"))
        self.assertIn("SUMMARY:Task: Book room", icsio.export_ics(data, NOW, "all"))

    def test_bad_scope(self):
        with self.assertRaises(ValueError):
            icsio.export_ics(mk_data(), NOW, "everything")

    def test_empty_data_is_still_valid(self):
        text = icsio.export_ics(mk_data(), NOW)
        self.assertEqual(components(text), [])
        self.assertTrue(text.endswith("END:VCALENDAR" + CRLF))

    def test_long_unicode_summary_survives_folding(self):
        title = "اختبار " * 20
        data = mk_data(courses=[mk_course(1)], assessments=[mk_assessment(1, 1, title=title.strip())])
        text = icsio.export_ics(data, NOW)
        for line in physical_lines(text):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
            line.encode("utf-8").decode("utf-8")
        parsed = icsio.parse_ics(text)
        self.assertEqual(parsed[0]["summary"], title.strip())


MOODLE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Moodle Pty Ltd//Moodle//EN\r\n"
    "BEGIN:VEVENT\r\nUID:1001@moodle.example\r\nSUMMARY:Quiz 2 closes\r\n"
    "DESCRIPTION:<p>SW 614 - Thermal Systems</p><p>scheduling</p>\r\n"
    "DTSTART:20261025T090000Z\r\nDTEND:20261025T090000Z\r\n"
    "CATEGORIES:SW 614 - THERMAL SYSTEMS (2026FALL)\r\n"
    "BEGIN:VALARM\r\nTRIGGER:-PT30M\r\nSUMMARY:ignore me\r\nEND:VALARM\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:1002@moodle.example\r\n"
    "SUMMARY:Lab 4 report for SW61\r\n 2 L is due\r\n"
    "DTSTART;VALUE=DATE:20261030\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:1003@moodle.example\r\nSUMMARY:EC605 Midterm Exam\r\n"
    "DTSTART;TZID=Asia/Riyadh:20261101T140000\r\nDTEND;TZID=Asia/Riyadh:20261101T160000\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:1004@moodle.example\r\nSUMMARY:Reading week trip\r\n"
    "DTSTART:20261105T100000Z\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:1005@moodle.example\r\nSUMMARY:Project proposal opens\r\n"
    "CATEGORIES:BHV 650\r\nDTSTART:20261106T060000Z\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:compass-task-3@compass.local\r\nSUMMARY:Task: mine\r\n"
    "DTSTART:20261106T060000Z\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)

COURSES = [
    mk_course(1, "SW 614"), mk_course(2, "SW 614 L", kind="lab"),
    mk_course(3, "SW 612"), mk_course(4, "SW 612 L", kind="lab"),
    mk_course(5, "EC 605"), mk_course(6, "EC 605 L", kind="lab"),
    mk_course(7, "BHV 650", crn="8109"), mk_course(8, "ENG 602"),
]


def course_of(text, categories=""):
    course = icsio.match_course([categories, text, ""], COURSES)
    return course["code"] if course else None


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.events = icsio.parse_ics(MOODLE)

    def test_event_count_and_alarm_ignored(self):
        self.assertEqual(len(self.events), 6)
        self.assertEqual(self.events[0]["summary"], "Quiz 2 closes")
        self.assertEqual(self.events[0]["categories"], ["SW 614 - THERMAL SYSTEMS (2026FALL)"])

    def test_utc_converted_to_local(self):
        self.assertEqual(self.events[0]["start"], datetime(2026, 10, 25, 12, 0))     # 09:00Z = 12:00 +3
        self.assertFalse(self.events[0]["all_day"])

    def test_folded_lines_and_date_value(self):
        self.assertEqual(self.events[1]["summary"], "Lab 4 report for SW612 L is due")
        self.assertTrue(self.events[1]["all_day"])
        self.assertEqual(self.events[1]["start"], datetime(2026, 10, 30, 0, 0))

    def test_tzid_riyadh_is_local(self):
        self.assertEqual(self.events[2]["start"], datetime(2026, 11, 1, 14, 0))
        self.assertEqual(self.events[2]["end"], datetime(2026, 11, 1, 16, 0))

    def test_tzid_utc_is_converted(self):
        text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x\r\nSUMMARY:a\r\n"
                "DTSTART;TZID=UTC:20261101T100000\r\nEND:VEVENT\r\nEND:VCALENDAR")
        self.assertEqual(icsio.parse_ics(text)[0]["start"], datetime(2026, 11, 1, 13, 0))

    def test_floating_time_is_local(self):
        text = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nSUMMARY:a\nDTSTART:20261101T100000\n"
                "END:VEVENT\nEND:VCALENDAR\n")                      # bare LF also accepted
        self.assertEqual(icsio.parse_ics(text)[0]["start"], datetime(2026, 11, 1, 10, 0))

    def test_duration_and_exclusive_all_day_end(self):
        text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:a\r\nSUMMARY:a\r\nDTSTART:20261101T100000Z\r\n"
                "DURATION:PT1H30M\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:b\r\nSUMMARY:b\r\n"
                "DTSTART;VALUE=DATE:20261101\r\nDTEND;VALUE=DATE:20261103\r\nEND:VEVENT\r\nEND:VCALENDAR")
        a, b = icsio.parse_ics(text)
        self.assertEqual(a["end"], datetime(2026, 11, 1, 14, 30))
        self.assertEqual(b["end"], datetime(2026, 11, 2, 0, 0))     # last day, exclusive end removed

    def test_quoted_parameter_with_colon(self):
        text = ('BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:a\r\nSUMMARY;LANGUAGE="en:US":Hello\r\n'
                'DTSTART:20261101T100000Z\r\nEND:VEVENT\r\nEND:VCALENDAR')
        self.assertEqual(icsio.parse_ics(text)[0]["summary"], "Hello")

    def test_bad_start_is_none(self):
        text = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:a\r\nSUMMARY:a\r\nDTSTART:garbage\r\nEND:VEVENT\r\nEND:VCALENDAR"
        self.assertIsNone(icsio.parse_ics(text)[0]["start"])

    def test_text_unescaped(self):
        text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:a\r\nSUMMARY:A\\, B\\; C\r\n"
                "DESCRIPTION:one\\ntwo\r\nDTSTART:20261101T100000Z\r\nEND:VEVENT\r\nEND:VCALENDAR")
        ev = icsio.parse_ics(text)[0]
        self.assertEqual((ev["summary"], ev["description"]), ("A, B; C", "one\ntwo"))


class MatchingTests(unittest.TestCase):
    def test_lecture_variants(self):
        for text in ("SW 614", "SW614", "sw 614 quiz", "Quiz for SW-614", "SW 614 Lecture 3", "(SW 614)"):
            self.assertEqual(course_of(text), "SW 614", text)

    def test_lab_variants(self):
        for text in ("SW 614 L", "SW614L", "SW 614 Lab report", "SW 614L - Labs", "sw 614 lab"):
            self.assertEqual(course_of(text), "SW 614 L", text)

    def test_lab_and_lecture_are_distinct_for_other_courses(self):
        self.assertEqual(course_of("EC 605 L quiz"), "EC 605 L")
        self.assertEqual(course_of("EC 605 quiz"), "EC 605")
        self.assertEqual(course_of("SW 612 L"), "SW 612 L")
        self.assertEqual(course_of("SW 612"), "SW 612")

    def test_a_lab_is_part_of_the_course_when_there_is_no_lab_course(self):
        courses = [{"id": 1, "code": "CS 101"}, {"id": 2, "code": "BIO 210"}, {"id": 3, "code": "BIO 210 L"},
                   {"id": 4, "code": "PHYS 110"}, {"id": 5, "code": "PHYS 110L", "archived": 1}]

        def found(text):
            course = icsio.match_course([text], courses)
            return course["code"] if course else None

        for text in ("CS 101 Lab", "CS101 L", "cs 101 lab report", "CS 101 quiz"):
            self.assertEqual(found(text), "CS 101", text)
        self.assertEqual(found("PHYS 110 Lab"), "PHYS 110")           # an archived lab course does not count
        self.assertEqual((found("BIO 210 Lab"), found("BIO 210 quiz")), ("BIO 210 L", "BIO 210"))
        self.assertIsNone(found("CS 1010 lab"))

    def test_no_false_positives(self):
        for text in ("ESW 614", "SW 6140", "NSW614", "Reading week", ""):
            self.assertIsNone(course_of(text), text)

    def test_categories_have_priority_over_summary(self):
        self.assertEqual(course_of("Quiz mentioning SW 614", categories="SW 612 - Hydraulics"), "SW 612")

    def test_earliest_mention_in_a_field_wins(self):
        self.assertEqual(course_of("EC 605 homework, not SW 614"), "EC 605")

    def test_crn_fallback_in_categories_only(self):
        self.assertEqual(icsio.match_course(["8109"], COURSES, crn_field="8109")["code"], "BHV 650")
        self.assertIsNone(icsio.match_course(["see 8109 here"], COURSES))

    def test_archived_courses_are_not_matched(self):
        courses = [mk_course(1, "SW 614", archived=1)]
        self.assertIsNone(icsio.match_course(["SW 614"], courses))

    def test_type_guessing(self):
        cases = {"Quiz 2": "quiz", "Midterm Exam": "midterm", "Final Exam": "final", "Exam 1": "exam",
                 "Assignment 3": "assignment", "Homework 2": "assignment", "Lab 4 report": "lab_report",
                 "Lab 5": "lab_report", "Group Project": "project", "Final project": "project",
                 "Team presentation": "presentation", "Reading": "other"}
        for title, expected in cases.items():
            self.assertEqual(icsio.guess_type(title), expected, title)

    def test_title_cleaning(self):
        self.assertEqual(icsio.clean_title("Quiz 2 closes"), "Quiz 2")
        self.assertEqual(icsio.clean_title("Assignment 1 is due"), "Assignment 1")
        self.assertEqual(icsio.clean_title("Lab report due"), "Lab report")
        self.assertEqual(icsio.clean_title("Due diligence notes"), "Due diligence notes")
        self.assertEqual(icsio.clean_title("closes"), "closes")
        self.assertTrue(icsio.is_opening_event("Quiz 2 opens"))
        self.assertFalse(icsio.is_opening_event("Quiz 2 closes"))


class PlanImportTests(unittest.TestCase):
    def plan(self, existing=None, default_course_id=None):
        return icsio.plan_import(icsio.parse_ics(MOODLE), COURSES, existing or {}, default_course_id)

    def test_creates_by_course_type_and_due(self):
        plan = self.plan()
        by_uid = {c["uid"]: c for c in plan["creates"]}
        quiz = by_uid["1001@moodle.example"]
        self.assertEqual((quiz["course_id"], quiz["type"], quiz["title"], quiz["due"]),
                         (1, "quiz", "Quiz 2", "2026-10-25T12:00"))
        self.assertEqual(quiz["notes"], "SW 614 - Thermal Systems scheduling")
        lab = by_uid["1002@moodle.example"]
        self.assertEqual((lab["course_id"], lab["type"], lab["title"], lab["due"]),
                         (4, "lab_report", "Lab 4 report for SW612 L", "2026-10-30T23:59"))
        mid = by_uid["1003@moodle.example"]
        self.assertEqual((mid["course_id"], mid["type"], mid["due"]), (5, "midterm", "2026-11-01T14:00"))

    def test_unmatched_opening_and_own_export_handled(self):
        plan = self.plan()
        self.assertEqual([u["uid"] for u in plan["unmatched"]], ["1004@moodle.example"])
        self.assertEqual(len(plan["creates"]), 3)
        self.assertEqual(plan["skipped"], 2)          # the "opens" marker and Compass's own export

    def test_default_course_takes_unmatched(self):
        plan = self.plan(default_course_id=8)
        self.assertEqual(plan["unmatched"], [])
        self.assertEqual({c["course_id"] for c in plan["creates"]}, {1, 4, 5, 8})

    def test_idempotent_by_uid(self):
        first = self.plan()
        existing = {c["uid"]: {"id": i + 1, "title": c["title"], "due": c["due"]}
                    for i, c in enumerate(first["creates"])}
        again = self.plan(existing)
        self.assertEqual((again["creates"], again["updates"]), ([], []))
        self.assertEqual(again["skipped"], first["skipped"] + len(first["creates"]))

    def test_changed_due_date_updates_only_title_and_due(self):
        first = self.plan()
        existing = {c["uid"]: {"id": i + 1, "title": c["title"], "due": c["due"]}
                    for i, c in enumerate(first["creates"])}
        existing["1001@moodle.example"]["due"] = "2026-10-20T12:00"
        again = self.plan(existing)
        self.assertEqual(len(again["updates"]), 1)
        _, fields = again["updates"][0]
        self.assertEqual(fields, {"due": "2026-10-25T12:00"})

    def test_export_then_import_round_trip(self):
        course = mk_course(1, "SW 614")
        assessment = mk_assessment(1, 1, title="Quiz 2", type="quiz", due="2026-10-25T12:00",
                                   uid="1001@moodle.example")
        text = icsio.export_ics(mk_data(courses=[course], assessments=[assessment]), NOW)
        plan = icsio.plan_import(icsio.parse_ics(text), [course], {})
        self.assertEqual(len(plan["creates"]), 1)
        created = plan["creates"][0]
        self.assertEqual((created["title"], created["due"], created["uid"], created["course_id"]),
                         ("Quiz 2", "2026-10-25T12:00", "1001@moodle.example", 1))

    def test_events_without_uid_get_a_stable_synthetic_one(self):
        text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:SW 614 Quiz 9\r\n"
                "DTSTART:20261101T100000Z\r\nEND:VEVENT\r\nEND:VCALENDAR")
        a = icsio.plan_import(icsio.parse_ics(text), COURSES, {})
        b = icsio.plan_import(icsio.parse_ics(text), COURSES, {})
        self.assertEqual(a["creates"][0]["uid"], b["creates"][0]["uid"])

    def test_missing_start_is_skipped(self):
        text = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:z\r\nSUMMARY:SW 614 Quiz\r\nEND:VEVENT\r\nEND:VCALENDAR"
        plan = icsio.plan_import(icsio.parse_ics(text), COURSES, {})
        self.assertEqual((plan["creates"], plan["skipped"]), ([], 1))


class HostileInputTests(unittest.TestCase):
    """A hand-made .ics must not be able to hang the import. Each case took many seconds (and grew with the square
    or cube of its size) before; the limits are far above what linear code needs."""

    def quickly(self, fn, *args, seconds=1.0):
        start = time.perf_counter()
        out = fn(*args)
        self.assertLess(time.perf_counter() - start, seconds)
        return out

    def test_stripping_tags_from_many_open_brackets(self):
        self.assertEqual(self.quickly(icsio._strip_html, "<" * 60_000), "<" * 60_000)
        self.assertEqual(icsio._strip_html("<p>a <b>b</b></p>\n<br/>c < d"), "a b c < d")

    def test_unfolding_very_many_continuation_lines(self):
        text = "DESCRIPTION:" + ("\r\n " + "y" * 70) * 40_000
        line, = self.quickly(icsio.unfold, text)
        self.assertEqual(len(line), len("DESCRIPTION:") + 70 * 40_000)

    def test_cleaning_a_title_full_of_spaces(self):
        summary = "a" + " " * 1500 + "b"
        self.assertEqual(self.quickly(icsio.clean_title, summary), summary)
        for text, title in (("Quiz 2 - due", "Quiz 2"), ("Quiz 2: is due", "Quiz 2"), ("Quiz 2 -- closes", "Quiz 2 -"),
                            ("Essay   is closing  ", "Essay"), ("Residue", "Residue")):
            self.assertEqual(icsio.clean_title(text), title, text)

    def test_a_long_description_is_cut(self):
        text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:a\r\nSUMMARY:x\r\nDESCRIPTION:" + "z" * 100_000
                + "\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        self.assertEqual(len(icsio.parse_ics(text)[0]["description"]), icsio.MAX_DESCRIPTION)
        self.assertEqual(icsio.MAX_DESCRIPTION, 20_000)


def vevents(*events):
    body = "".join(f"BEGIN:VEVENT{CRLF}{e}{CRLF}END:VEVENT{CRLF}" for e in events)
    return f"BEGIN:VCALENDAR{CRLF}VERSION:2.0{CRLF}{body}END:VCALENDAR{CRLF}"


def plan(text, existing=None):
    return icsio.plan_import(icsio.parse_ics(text), [mk_course(1, "ICSX 100")], existing or {})


class ExportIdTests(unittest.TestCase):
    def test_uids_are_built_from_the_keys_of_this_database(self):
        data = mk_data(tasks=[mk_task(3, due="2026-10-23T23:59")],
                       events=[mk_event(12, start="2026-10-20T10:00", end="2026-10-20T11:00")],
                       assessments=[mk_assessment(5, 1)], courses=[mk_course(1)])
        data["export_keys"] = {"task": {3: "aaaa"}, "event": {12: "bbbb"}, "assessment": {5: "cccc"}}
        text = icsio.export_ics(data, NOW)
        for uid in ("compass-task-aaaa", "compass-event-bbbb", "compass-assessment-cccc"):
            self.assertIn(f"UID:{uid}@compass.local", logical_lines(text))


def vtimezone(tzid, standard, daylight=None):
    """A VTIMEZONE block. Each part is (dtstart, from, to, rrule)."""
    lines = ["BEGIN:VTIMEZONE", f"TZID:{tzid}"]
    for name, part in (("STANDARD", standard), ("DAYLIGHT", daylight)):
        if part is None:
            continue
        start, before, after, rule = part
        lines += [f"BEGIN:{name}", f"DTSTART:{start}", f"TZOFFSETFROM:{before}", f"TZOFFSETTO:{after}"]
        lines += [f"RRULE:{rule}"] if rule else []
        lines.append(f"END:{name}")
    return CRLF.join(lines + ["END:VTIMEZONE"])


NEW_YORK = vtimezone("America/New_York",
                     ("16011104T020000", "-0400", "-0500", "FREQ=YEARLY;BYDAY=1SU;BYMONTH=11"),
                     ("16010311T020000", "-0500", "-0400", "FREQ=YEARLY;BYDAY=2SU;BYMONTH=3"))
SYDNEY = vtimezone("Australia/Sydney",
                   ("19700405T030000", "+1100", "+1000", "FREQ=YEARLY;BYMONTH=4;BYDAY=1SU"),
                   ("19701004T020000", "+1000", "+1100", "FREQ=YEARLY;BYMONTH=10;BYDAY=1SU"))


class TimeZoneTests(unittest.TestCase):
    """The tests run at UTC+3 (tests/support.py)."""

    def starts(self, zone, tzid, *walls, before=True):
        events = [f"BEGIN:VEVENT{CRLF}UID:{i}@x{CRLF}SUMMARY:ICSX 100 Quiz{CRLF}DTSTART;TZID={tzid}:{wall}{CRLF}END:VEVENT"
                  for i, wall in enumerate(walls)]
        blocks = [zone, *events] if before else [*events, zone]
        text = CRLF.join(["BEGIN:VCALENDAR", *[b for b in blocks if b], "END:VCALENDAR", ""])
        parsed = icsio.parse_ics(text)
        return [(e["start"].isoformat(timespec="minutes"), e["zone_unknown"]) for e in parsed]

    def test_both_sides_of_the_spring_and_autumn_changes(self):
        got = self.starts(NEW_YORK, "America/New_York", "20270313T090000", "20270315T090000",
                          "20271106T090000", "20271108T090000")
        self.assertEqual(got, [("2027-03-13T17:00", False), ("2027-03-15T16:00", False),
                               ("2027-11-06T16:00", False), ("2027-11-08T17:00", False)])

    def test_the_hour_of_the_change_itself(self):
        got = self.starts(NEW_YORK, "America/New_York", "20270314T013000", "20270314T030000")
        self.assertEqual(got, [("2027-03-14T09:30", False), ("2027-03-14T10:00", False)])

    def test_a_southern_zone_whose_summer_crosses_the_new_year(self):
        got = self.starts(SYDNEY, "Australia/Sydney", "20270115T090000", "20270715T090000")
        self.assertEqual(got, [("2027-01-15T01:00", False), ("2027-07-15T02:00", False)])

    def test_a_zone_without_daylight_saving_under_a_windows_name_listed_last(self):
        zone = vtimezone("(UTC+01:00) Somewhere, Elsewhere", ("16010101T000000", "+0100", "+0100", ""))
        got = self.starts(zone, '"(UTC+01:00) Somewhere, Elsewhere"', "20270104T090000", before=False)
        self.assertEqual(got, [("2027-01-04T11:00", False)])

    def test_a_rule_that_ended_keeps_its_last_change(self):
        zone = vtimezone("Old/Rule",
                         ("20001029T020000", "+0300", "+0200", "FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU;UNTIL=20101031T000000Z"),
                         ("20000326T020000", "+0200", "+0300", "FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU;UNTIL=20100328T000000Z"))
        self.assertEqual(self.starts(zone, "Old/Rule", "20270715T090000"), [("2027-07-15T10:00", False)])

    def test_the_end_time_and_a_duration_follow_the_start(self):
        text = CRLF.join(["BEGIN:VCALENDAR", NEW_YORK, "BEGIN:VEVENT", "UID:e@x",
                          "DTSTART;TZID=America/New_York:20270104T090000",
                          "DTEND;TZID=America/New_York:20270104T100000", "END:VEVENT", "BEGIN:VEVENT", "UID:d@x",
                          "DTSTART;TZID=America/New_York:20270104T090000", "DURATION:PT30M", "END:VEVENT",
                          "END:VCALENDAR", ""])
        ends = [e["end"].isoformat(timespec="minutes") for e in icsio.parse_ics(text)]
        self.assertEqual(ends, ["2027-01-04T18:00", "2027-01-04T17:30"])

    def test_what_cannot_be_worked_out_keeps_the_written_time_and_says_so(self):
        odd = vtimezone("Odd/Zone", ("19700101T000000", "+0100", "+0100", "FREQ=MONTHLY"))
        broken = vtimezone("Broken/Zone", ("19700101T000000", "+0100", "one", ""))
        for zone, tzid in ((None, "Nowhere/Known"), (odd, "Odd/Zone"), (broken, "Broken/Zone")):
            with self.subTest(tzid=tzid):
                self.assertEqual(self.starts(zone, tzid, "20270104T090000"), [("2027-01-04T09:00", True)])

    def test_the_import_counts_only_what_it_took_in(self):
        out = plan(vevents("UID:a@x\r\nSUMMARY:ICSX 100 Quiz\r\nDTSTART;TZID=Nowhere/Known:20270104T090000",
                           "UID:b@x\r\nSUMMARY:Unrelated\r\nDTSTART;TZID=Nowhere/Known:20270104T090000",
                           "UID:c@x\r\nSUMMARY:ICSX 100 Quiz 2\r\nDTSTART:20270104T090000Z"))
        self.assertEqual((len(out["creates"]), out["unknown_zone"]), (2, 1))


class RepeatingEventTests(unittest.TestCase):
    MASTER = ("UID:r@x\r\nSUMMARY:ICSX 100 Tutorial\r\nDTSTART:20270104T090000\r\n"
              "RRULE:FREQ=MONTHLY;COUNT=14")
    MOVED = "UID:r@x\r\nRECURRENCE-ID:20270111T090000\r\nSUMMARY:ICSX 100 Tutorial\r\nDTSTART:20270112T090000"

    def test_a_series_comes_in_as_one_date_and_is_counted(self):
        out = plan(vevents(self.MASTER, self.MOVED))
        self.assertEqual([c["due"] for c in out["creates"]], ["2027-01-04T09:00"])
        self.assertEqual((out["repeating"], out["changed_instances"], out["skipped"]), (1, 1, 1))

    def test_the_first_date_is_kept_even_when_a_changed_one_is_listed_first(self):
        out = plan(vevents(self.MOVED, self.MASTER))
        self.assertEqual([c["due"] for c in out["creates"]], ["2027-01-04T09:00"])
        self.assertEqual((out["repeating"], out["changed_instances"]), (1, 1))

    def test_instances_without_their_series_also_count_as_repeating(self):
        second = "UID:r@x\r\nRECURRENCE-ID:20270118T090000\r\nSUMMARY:ICSX 100 Tutorial\r\nDTSTART:20270118T090000"
        out = plan(vevents(self.MOVED, second))
        self.assertEqual((len(out["creates"]), out["repeating"], out["changed_instances"]), (1, 1, 1))

    def test_a_cancelled_series_brings_none_of_its_changed_dates(self):
        out = plan(vevents(self.MOVED, self.MASTER + "\r\nSTATUS:CANCELLED"))
        self.assertEqual((out["creates"], out["repeating"], out["cancelled"], out["skipped"]), ([], 0, 1, 2))

    def test_a_cancelled_date_of_a_series_is_a_changed_instance(self):
        out = plan(vevents(self.MASTER, self.MOVED + "\r\nSTATUS:CANCELLED"))
        self.assertEqual((len(out["creates"]), out["changed_instances"], out["cancelled"]), (1, 1, 0))

    def test_importing_again_still_says_so(self):
        row = {"id": 4, "title": "ICSX 100 Tutorial", "due": "2027-01-04T09:00",
               "import_title": "ICSX 100 Tutorial", "import_due": "2027-01-04T09:00"}
        out = plan(vevents(self.MASTER, self.MOVED), {"r@x": row})
        self.assertEqual((out["updates"], out["repeating"], out["changed_instances"]), ([], 1, 1))

    def test_a_series_that_matches_no_course_is_listed_once_and_not_counted(self):
        out = plan(vevents(self.MASTER.replace("ICSX 100 ", ""), self.MOVED.replace("ICSX 100 ", "")))
        self.assertEqual((len(out["unmatched"]), out["repeating"], out["changed_instances"]), (1, 0, 0))


def series(uid="r@x", summary="ICSX 100 Tutorial", start="20270104T090000", rule="FREQ=WEEKLY;COUNT=4",
           end="20270104T100000", extra=""):
    """One weekly VEVENT. 4 January 2027 is a Monday; ``end=""`` makes it a deadline rather than a class."""
    lines = [f"UID:{uid}", f"SUMMARY:{summary}", f"DTSTART:{start}", f"DTEND:{end}" if end else "",
             f"RRULE:{rule}" if rule else "", extra]
    return CRLF.join(x for x in lines if x)


def instance(recurrence_id, start, uid="r@x", summary="ICSX 100 Tutorial", end="", extra=""):
    lines = [f"UID:{uid}", f"RECURRENCE-ID:{recurrence_id}", f"SUMMARY:{summary}", f"DTSTART:{start}",
             f"DTEND:{end}" if end else "", extra]
    return CRLF.join(x for x in lines if x)


def quiz(**kw):
    return series(**{"uid": "q@x", "summary": "ICSX 100 Quiz", "end": "", **kw})


def run(text, existing=None, *, kind="lecture", now=datetime(2027, 1, 1), term_end="", classes=(), courses=None):
    courses = [mk_course(1, "ICSX 100", kind=kind)] if courses is None else courses
    return icsio.plan_import(icsio.parse_ics(text), courses, existing or {}, now=now, term_end=term_end,
                             existing_classes=set(classes))


def dues(out):
    return [c["due"] for c in out["creates"]]


def row(rid, uid, due, title="ICSX 100 Quiz"):
    return {uid: {"id": rid, "course_id": 1, "title": title, "due": due, "import_title": title, "import_due": due}}


class WeeklyClassTests(unittest.TestCase):
    """A timed series with a length that is not a piece of work becomes one weekly event."""

    def one(self, text, **kw):
        out = run(text, **kw)
        self.assertEqual((out["creates"], out["repeating"], len(out["classes"])), ([], 0, 1))
        return out["classes"][0]

    def test_one_weekly_event_for_the_course(self):
        found = self.one(vevents(series(rule="FREQ=WEEKLY;BYDAY=MO,WE;COUNT=6", extra="LOCATION:Room B-204")))
        self.assertEqual(found["uid"], "r@x")
        fields = found["fields"]
        self.assertEqual((fields["title"], fields["course_id"], fields["kind"], fields["location"]),
                         ("ICSX 100 Tutorial", 1, "lecture", "Room B-204"))
        self.assertEqual((fields["start"], fields["end"], fields["recurrence"], fields["days_of_week"],
                          fields["repeat_until"]),
                         ("2027-01-04T09:00", "2027-01-04T10:00", "weekly", [1, 3], "2027-01-20"))
        self.assertEqual(found["exceptions"], {})

    def test_until_and_a_series_with_no_end(self):
        found = self.one(vevents(series(rule="FREQ=WEEKLY;UNTIL=20270118T090000")))
        self.assertEqual(found["fields"]["repeat_until"], "2027-01-18")
        found = self.one(vevents(series(rule="FREQ=WEEKLY;UNTIL=20270117")))
        self.assertEqual(found["fields"]["repeat_until"], "2027-01-11")
        out = run(vevents(series(rule="FREQ=WEEKLY")), term_end="2027-05-06")
        self.assertIsNone(out["classes"][0]["fields"]["repeat_until"])      # the app repeats it to the end of term
        self.assertEqual((out["capped"], out["open_until"]), (0, ""))

    def test_a_class_that_starts_beyond_the_horizon_keeps_all_its_days(self):
        found = self.one(vevents(series(start="20270906T090000", end="20270906T100000",
                                        rule="FREQ=WEEKLY;BYDAY=MO,WE")))
        self.assertEqual(found["fields"]["days_of_week"], [1, 3])

    def test_a_very_long_room_or_title_is_cut_not_refused(self):
        fields = self.one(vevents(series(summary="ICSX 100 Tutorial " + "t" * 30_000,
                                         extra="LOCATION:" + "r" * 30_000)))["fields"]
        self.assertEqual((len(fields["title"]), len(fields["location"])), (500, 500))

    def test_the_kind_follows_the_container(self):
        for kind, expected in (("lab", "lab"), ("teaching", "teaching"), ("project", "work"), ("area", "work")):
            with self.subTest(kind=kind):
                self.assertEqual(self.one(vevents(series()), kind=kind)["fields"]["kind"], expected)

    def test_left_out_cancelled_and_moved_dates_become_one_day_changes(self):
        text = vevents(instance("20270111T090000", "20270112T140000", end="20270112T150000"),
                       series(rule="FREQ=WEEKLY;COUNT=5", extra="EXDATE:20270118T090000"),
                       instance("20270125T090000", "20270125T090000", extra="STATUS:CANCELLED"))
        out = run(text)
        found = out["classes"][0]
        self.assertEqual(found["exceptions"], {"2027-01-11": ("move", "2027-01-12T14:00", "2027-01-12T15:00"),
                                               "2027-01-18": ("skip", None, None),
                                               "2027-01-25": ("skip", None, None)})
        self.assertEqual(found["fields"]["repeat_until"], "2027-02-01")
        self.assertEqual((out["changed_instances"], out["cancelled"], out["skipped"]), (0, 0, 0))

    def test_exdate_forms(self):
        text = vevents(series(extra="EXDATE:20270111T060000Z,20270118T060000Z" + CRLF + "EXDATE;VALUE=DATE:20270125"))
        self.assertEqual(sorted(run(text)["classes"][0]["exceptions"]), ["2027-01-11", "2027-01-18", "2027-01-25"])

    def test_the_last_date_stays_the_end_when_it_is_left_out(self):
        found = self.one(vevents(series(extra="EXDATE:20270125T090000")))
        self.assertEqual((found["fields"]["repeat_until"], list(found["exceptions"])), ("2027-01-25", ["2027-01-25"]))

    def test_dates_the_files_zone_puts_at_another_local_time_are_moved(self):
        """New York changes its clocks on 14 March 2027; the computer (UTC+3) does not."""
        text = CRLF.join(["BEGIN:VCALENDAR", NEW_YORK, "BEGIN:VEVENT", "UID:r@x", "SUMMARY:ICSX 100 Tutorial",
                          "DTSTART;TZID=America/New_York:20270301T100000",
                          "DTEND;TZID=America/New_York:20270301T110000", "RRULE:FREQ=WEEKLY;COUNT=4", "END:VEVENT",
                          "END:VCALENDAR", ""])
        found = self.one(text)
        self.assertEqual((found["fields"]["start"], found["fields"]["days_of_week"], found["fields"]["repeat_until"]),
                         ("2027-03-01T18:00", [1], "2027-03-22"))
        self.assertEqual(found["exceptions"], {"2027-03-15": ("move", "2027-03-15T17:00", "2027-03-15T18:00"),
                                               "2027-03-22": ("move", "2027-03-22T17:00", "2027-03-22T18:00")})

    def test_an_evening_class_far_to_the_west_is_on_the_next_day_here(self):
        text = CRLF.join(["BEGIN:VCALENDAR", NEW_YORK, "BEGIN:VEVENT", "UID:r@x", "SUMMARY:ICSX 100 Tutorial",
                          "DTSTART;TZID=America/New_York:20270104T200000",
                          "DTEND;TZID=America/New_York:20270104T210000",
                          "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4", "END:VEVENT", "END:VCALENDAR", ""])
        found = self.one(text)
        self.assertEqual((found["fields"]["start"], found["fields"]["days_of_week"], found["fields"]["repeat_until"]),
                         ("2027-01-05T04:00", [2, 4], "2027-01-14"))
        self.assertEqual(found["exceptions"], {})

    def test_every_other_week_is_one_event_per_date(self):
        out = run(vevents(series(rule="FREQ=WEEKLY;INTERVAL=2;COUNT=4", extra="EXDATE:20270118T090000")))
        self.assertEqual([(c["uid"], c["fields"]["start"], c["fields"]["end"], c["fields"]["recurrence"])
                          for c in out["classes"]],
                         [("r@x", "2027-01-04T09:00", "2027-01-04T10:00", "none"),
                          ("r@x#20270201", "2027-02-01T09:00", "2027-02-01T10:00", "none"),
                          ("r@x#20270215", "2027-02-15T09:00", "2027-02-15T10:00", "none")])

    def test_a_class_already_in_the_timetable_is_left_alone(self):
        out = run(vevents(series(extra="EXDATE:20270111T090000")), classes=["r@x"])
        self.assertEqual((out["classes"], out["creates"], out["classes_kept"], out["skipped"]), ([], [], 1, 1))
        out = run(vevents(series(rule="FREQ=WEEKLY;INTERVAL=2;COUNT=3")),
                  classes=["r@x", "r@x#20270118", "r@x#20270201"])
        self.assertEqual((out["classes"], out["classes_kept"]), ([], 3))

    def test_one_that_1_0_0_imported_as_a_single_date_is_said_and_not_touched(self):
        out = run(vevents(series()), row(7, "r@x", "2027-01-04T09:00", "ICSX 100 Tutorial"))
        self.assertEqual((len(out["classes"]), out["old_single"], out["updates"], out["remembered"]), (1, 1, [], []))

    def test_a_weekly_lab_session_is_a_class_but_a_weekly_lab_report_is_not(self):
        for title in ("Lab section, ICSX 100", "Laboratory, ICSX 100"):
            with self.subTest(title=title):
                self.assertEqual(self.one(vevents(series(summary=title)))["fields"]["kind"], "lab")
        out = run(vevents(series(summary="Lab report, ICSX 100")))
        self.assertEqual((out["classes"], len(out["creates"])), ([], 4))

    def test_what_is_due_or_has_no_length_is_not_a_class(self):
        for text in (vevents(series(summary="ICSX 100 Homework")), vevents(series(summary="ICSX 100 Essay is due")),
                     vevents(series(end="")), vevents(series(end="20270106T090000"))):
            with self.subTest(text=text):
                out = run(text)
                self.assertEqual((out["classes"], len(out["creates"])), ([], 4))

    def test_a_timetable_listed_date_by_date_is_classes_not_deadlines(self):
        def single(uid, day, summary="ICSX 100 Lecture"):
            return CRLF.join((f"UID:{uid}", f"SUMMARY:{summary}", f"DTSTART:202701{day}T090000", f"DTEND:202701{day}T100000"))

        text = vevents(single("a@x", "04"), single("b@x", "11"), single("c@x", "18", "Moot court, ICSX 100"))
        out = run(text)
        self.assertEqual([(c["uid"], c["fields"]["recurrence"], c["fields"]["start"]) for c in out["classes"]],
                         [("a@x", "none", "2027-01-04T09:00"), ("b@x", "none", "2027-01-11T09:00")])
        self.assertEqual([c["uid"] for c in out["creates"]], ["c@x"])       # seen once: not taken for a class
        again = run(text, classes=["a@x", "b@x"])
        self.assertEqual((again["classes"], again["classes_kept"]), ([], 2))
        lost = run(vevents(single("a@x", "04", "Tutorial"), single("b@x", "11", "Tutorial")))
        self.assertEqual((lost["classes"], [u["uid"] for u in lost["unmatched"]]), ([], ["a@x"]))

    def test_numbered_classes_listed_date_by_date_are_the_same_class(self):
        def single(n, day):
            return CRLF.join((f"UID:{n}@x", f"SUMMARY:ICSX 100 Lecture {n}", f"DTSTART:202701{day}T090000",
                              f"DTEND:202701{day}T100000"))

        out = run(vevents(single(1, "04"), single(2, "11")))
        self.assertEqual((len(out["classes"]), out["creates"]), (2, []))

    def test_deadlines_that_share_a_title_are_not_taken_for_classes(self):
        for title in ("Essay deadline", "Submission", "Submit lab", "Problem sheet", "Reading response", "Coursework",
                      "Essay draft", "Worksheet 3", "Test", "Class test", "Viva", "Hand in", "Lab exam", "Lab quiz",
                      "Lab midterm", "Lab final", "Lab test", "Practical test"):
            with self.subTest(title):
                text = vevents(*(CRLF.join((f"UID:{d}@x", f"SUMMARY:ICSX 100 {title}", f"DTSTART:202701{d}T090000",
                                            f"DTEND:202701{d}T100000")) for d in ("04", "11")))
                out = run(text)
                self.assertEqual((out["classes"], len(out["creates"])), ([], 2))

    def test_a_class_about_written_work_is_still_a_class(self):
        for title in ("Essay workshop", "Problem sheet tutorial", "Testing lecture"):
            with self.subTest(title):
                text = vevents(*(CRLF.join((f"UID:{d}@x", f"SUMMARY:ICSX 100 {title}", f"DTSTART:202701{d}T090000",
                                            f"DTEND:202701{d}T100000")) for d in ("04", "11")))
                out = run(text)
                self.assertEqual((len(out["classes"]), out["creates"]), (2, []))

    def test_a_class_of_no_course_is_listed_once(self):
        out = run(vevents(series(summary="Tutorial"), instance("20270111T090000", "20270112T090000", summary="Tutorial")))
        self.assertEqual((out["classes"], [u["uid"] for u in out["unmatched"]]), ([], ["r@x"]))


class WeeklyDeadlineTests(unittest.TestCase):
    """Any other weekly series is one item for each date."""

    def test_one_item_for_each_date_the_first_under_the_plain_uid(self):
        out = run(vevents(quiz()))
        self.assertEqual([(c["uid"], c["due"], c["title"], c["type"]) for c in out["creates"]],
                         [("q@x", "2027-01-04T09:00", "ICSX 100 Quiz", "quiz"),
                          ("q@x#20270111", "2027-01-11T09:00", "ICSX 100 Quiz", "quiz"),
                          ("q@x#20270118", "2027-01-18T09:00", "ICSX 100 Quiz", "quiz"),
                          ("q@x#20270125", "2027-01-25T09:00", "ICSX 100 Quiz", "quiz")])
        self.assertEqual((out["classes"], out["repeating"], out["skipped"]), ([], 0, 0))

    def test_all_day_dates_are_due_at_the_end_of_the_day(self):
        text = vevents("UID:q@x\r\nSUMMARY:ICSX 100 Quiz\r\nDTSTART;VALUE=DATE:20270104\r\n"
                       "RRULE:FREQ=WEEKLY;UNTIL=20270111")
        self.assertEqual(dues(run(text)), ["2027-01-04T23:59", "2027-01-11T23:59"])

    def test_interval_days_and_the_week_start(self):
        out = run(vevents(quiz(rule="FREQ=WEEKLY;INTERVAL=2;BYDAY=SU,MO;COUNT=4")))
        self.assertEqual([d[:10] for d in dues(out)], ["2027-01-04", "2027-01-10", "2027-01-18", "2027-01-24"])
        out = run(vevents(quiz(rule="FREQ=WEEKLY;INTERVAL=2;BYDAY=SU,MO;WKST=SU;COUNT=4")))
        self.assertEqual([d[:10] for d in dues(out)], ["2027-01-04", "2027-01-17", "2027-01-18", "2027-01-31"])

    def test_until_takes_the_date_it_names(self):
        for until in ("20270118", "20270118T090000", "20270118T060000Z"):
            with self.subTest(until=until):
                self.assertEqual(len(run(vevents(quiz(rule=f"FREQ=WEEKLY;UNTIL={until}")))["creates"]), 3)

    def test_left_out_cancelled_and_moved_dates(self):
        text = vevents(quiz(extra="EXDATE:20270111T090000"),
                       instance("20270118T090000", "20270120T140000", uid="q@x", summary="ICSX 100 Quiz (later)"),
                       instance("20270125T090000", "20270125T090000", uid="q@x", extra="STATUS:CANCELLED"))
        out = run(text)
        self.assertEqual([(c["uid"], c["due"], c["title"]) for c in out["creates"]],
                         [("q@x", "2027-01-04T09:00", "ICSX 100 Quiz"),
                          ("q@x#20270118", "2027-01-20T14:00", "ICSX 100 Quiz (later)")])
        self.assertEqual((out["changed_instances"], out["cancelled_kept"]), (0, 0))

    def test_a_changed_date_the_series_does_not_have_is_counted_as_left_out(self):
        out = run(vevents(quiz(), instance("20270106T090000", "20270107T090000", uid="q@x")))
        self.assertEqual((len(out["creates"]), out["changed_instances"]), (4, 1))

    def test_past_dates_are_not_brought_in_and_are_counted(self):
        out = run(vevents(quiz()), now=datetime(2027, 1, 12))
        self.assertEqual([c["uid"] for c in out["creates"]], ["q@x#20270118", "q@x#20270125"])
        self.assertEqual((out["past_repeats"], out["skipped"]), (2, 2))
        out = run(vevents(quiz()), row(1, "q@x", "2027-01-04T09:00"), now=datetime(2027, 1, 12))
        self.assertEqual((out["past_repeats"], out["skipped"], out["updates"]), (1, 2, []))

    def test_importing_again_changes_nothing(self):
        existing = {}
        for i, c in enumerate(run(vevents(quiz()))["creates"]):
            existing.update(row(i + 1, c["uid"], c["due"], c["title"]))
        again = run(vevents(quiz()), existing)
        self.assertEqual((again["creates"], again["updates"], again["remembered"], again["skipped"]), ([], [], [], 4))

    def test_what_1_0_0_imported_is_matched_and_a_hand_edit_is_kept(self):
        existing = {"q@x": {"id": 9, "course_id": 1, "title": "My own name", "due": "2027-01-05T12:00",
                            "import_title": "ICSX 100 Quiz", "import_due": "2027-01-04T09:00"}}
        out = run(vevents(quiz()), existing)
        self.assertEqual((len(out["creates"]), out["updates"], out["remembered"]), (3, [], []))

    def test_a_cancelled_date_already_here_stays_and_is_said(self):
        out = run(vevents(quiz(extra="EXDATE:20270111T090000")), row(2, "q@x#20270111", "2027-01-11T09:00"))
        self.assertEqual((out["cancelled_kept"], out["updates"], len(out["creates"])), (1, [], 3))

    def test_no_end_date_stops_at_the_end_of_term_or_26_weeks_ahead(self):
        out = run(vevents(quiz(rule="FREQ=WEEKLY")), term_end="2027-01-25")
        self.assertEqual((len(out["creates"]), out["open_until"], out["capped"]), (4, "2027-01-25", 0))
        out = run(vevents(quiz(rule="FREQ=WEEKLY")))
        self.assertEqual((dues(out)[-1][:10], out["open_until"]), ("2027-06-28", "2027-07-02"))
        out = run(vevents(quiz(rule="FREQ=WEEKLY")), term_end="2026-05-01")     # a term that ended before it began
        self.assertEqual(out["open_until"], "2027-07-02")

    def test_an_old_series_with_no_end_still_reaches_today(self):
        out = run(vevents(quiz(start="19900101T090000", rule="FREQ=WEEKLY")), now=datetime(2027, 1, 5))
        self.assertEqual((dues(out)[0], out["capped"]), ("2027-01-11T09:00", 0))

    def test_dates_the_default_course_took_keep_it(self):
        courses = [mk_course(1, "ICSX 100"), mk_course(2, "ICSX 200")]
        existing = row(3, "q@x", "2027-01-04T09:00", "Quiz")
        existing["q@x"]["course_id"] = 2
        out = run(vevents(quiz(summary="Quiz")), existing, courses=courses)
        self.assertEqual(([c["course_id"] for c in out["creates"]], out["unmatched"]), ([2, 2, 2], []))

    def test_a_series_of_no_course_is_listed_once(self):
        out = run(vevents(quiz(summary="Quiz")))
        self.assertEqual((out["creates"], [(u["uid"], u["due"]) for u in out["unmatched"]]),
                         ([], [("q@x", "2027-01-04T09:00")]))

    def test_rules_compass_does_not_follow_stay_one_date(self):
        for rule, extra in (("FREQ=DAILY;COUNT=3", ""), ("FREQ=MONTHLY", ""), ("FREQ=WEEKLY;BYSETPOS=1", ""),
                            ("FREQ=WEEKLY;BYDAY=1MO", ""), ("FREQ=WEEKLY;INTERVAL=0", ""),
                            ("FREQ=WEEKLY;COUNT=x", ""), ("FREQ=WEEKLY;BYDAY=TU", ""),
                            ("FREQ=WEEKLY;COUNT=2", "RDATE:20270301T090000")):
            with self.subTest(rule=rule):
                out = run(vevents(quiz(rule=rule, extra=extra)))
                self.assertEqual((dues(out), out["repeating"]), (["2027-01-04T09:00"], 1))


class HostileSeriesTests(unittest.TestCase):
    def quickly(self, text, seconds=5.0):
        start = time.perf_counter()
        out = run(text)
        self.assertLess(time.perf_counter() - start, seconds)
        return out

    def test_a_huge_count_is_cut_and_said(self):
        for rule in ("FREQ=WEEKLY;COUNT=999999999", "FREQ=WEEKLY;UNTIL=99991231",
                     "FREQ=WEEKLY;BYDAY=SU,MO,TU,WE,TH,FR,SA;UNTIL=21001231"):
            with self.subTest(rule=rule):
                out = self.quickly(vevents(quiz(rule=rule)))
                self.assertEqual((len(out["creates"]), out["capped"]), (icsio.MAX_SERIES_ITEMS, 1))

    def test_very_many_series_stop_at_the_limit_of_one_file(self):
        out = self.quickly(vevents(*[quiz(uid=f"q{i}@x", rule="FREQ=WEEKLY") for i in range(2000)]))
        self.assertEqual(len(out["creates"]), icsio.MAX_FILE_ITEMS)
        self.assertGreater(out["capped"], 0)
        out = self.quickly(vevents(*[series(uid=f"c{i}@x", start="19700105T090000", end="19700105T100000",
                                            rule="FREQ=WEEKLY") for i in range(2000)]))
        self.assertLessEqual(len(out["classes"]), icsio.MAX_FILE_ITEMS)

    def test_a_file_over_the_limit_adds_nothing_more_the_second_time(self):
        text = vevents(*[series(uid=f"c{i}@x") for i in range(icsio.MAX_FILE_ITEMS + 5)])
        first = run(text)
        again = run(text, classes=[c["uid"] for c in first["classes"]])
        self.assertEqual((len(first["classes"]), again["classes"], again["capped"]), (icsio.MAX_FILE_ITEMS, [], 5))

    def test_classes_listed_date_by_date_have_their_own_limit_and_a_second_import_adds_the_rest(self):
        day = datetime(2027, 1, 11, 9)
        events = [series(uid=f"d{i}@x", summary="ICSX 100 Lecture", rule="",
                         start=f"{day + timedelta(days=i):%Y%m%dT%H%M%S}",
                         end=f"{day + timedelta(days=i, hours=1):%Y%m%dT%H%M%S}")
                  for i in range(icsio.MAX_FILE_CLASSES + 5)]
        text = vevents(*events)
        first = run(text)
        self.assertEqual((len(first["classes"]), first["capped_classes"], first["capped"]),
                         (icsio.MAX_FILE_CLASSES, 5, 0))
        again = run(text, classes=[c["uid"] for c in first["classes"]])
        self.assertEqual((len(again["classes"]), again["capped_classes"]), (5, 0))

    def test_an_over_long_fortnightly_class_adds_nothing_more_the_second_time(self):
        text = vevents(series(start="19700105T090000", end="19700105T100000", rule="FREQ=WEEKLY;INTERVAL=2;COUNT=300"))
        first = run(text)
        again = run(text, classes=[c["uid"] for c in first["classes"]])
        self.assertEqual((len(first["classes"]), again["classes"], again["capped"]), (icsio.MAX_SERIES_ITEMS, [], 1))

    def test_series_of_no_course_do_not_use_up_the_limit_of_the_file(self):
        lost = [quiz(uid=f"q{i}@x", summary="Quiz", rule="FREQ=WEEKLY") for i in range(40)]
        out = run(vevents(*lost, quiz()))
        self.assertEqual((len(out["creates"]), len(out["unmatched"]), out["capped"]), (4, 40, 0))

    def test_a_huge_list_of_left_out_dates(self):
        extra = "EXDATE:" + ",".join(["20270111T090000"] * 60_000)
        self.assertEqual(len(self.quickly(vevents(quiz(extra=extra)))["creates"]), 3)

    def test_impossible_lengths_and_intervals(self):
        text = vevents("UID:d@x\r\nSUMMARY:ICSX 100 Tutorial\r\nDTSTART:20270104T090000\r\nDURATION:P999999W\r\n"
                       "RRULE:FREQ=WEEKLY;COUNT=2", quiz(rule="FREQ=WEEKLY;INTERVAL=999999999"))
        self.assertEqual(self.quickly(text)["classes"], [])


class CancelledEventTests(unittest.TestCase):
    def test_a_cancelled_event_is_not_imported(self):
        out = plan(vevents("UID:a@x\r\nSUMMARY:ICSX 100 Exam\r\nSTATUS:CANCELLED\r\nDTSTART:20270201T090000Z",
                           "UID:b@x\r\nSUMMARY:ICSX 100 Quiz\r\nSTATUS:CONFIRMED\r\nDTSTART:20270201T090000Z"))
        self.assertEqual([c["uid"] for c in out["creates"]], ["b@x"])
        self.assertEqual((out["cancelled"], out["skipped"]), (1, 1))

    def test_a_cancellation_does_not_change_what_was_imported_before(self):
        row = {"id": 4, "title": "ICSX 100 Exam", "due": "2027-02-01T12:00", "import_title": "ICSX 100 Exam",
               "import_due": "2027-02-01T12:00"}
        out = plan(vevents("UID:a@x\r\nSUMMARY:ICSX 100 Exam\r\nSTATUS:cancelled\r\nDTSTART:20270301T090000Z"),
                   {"a@x": row})
        self.assertEqual((out["updates"], out["remembered"], out["cancelled"]), ([], [], 1))


if __name__ == "__main__":
    unittest.main()


def by_summary(text, summary):
    return [b for b in components(text) if "SUMMARY:" + summary in b]


def values(block, name):
    return [line.split(":", 1)[1] for line in block if line.split(":", 1)[0].split(";")[0] == name]


class ExportEdgeTests(unittest.TestCase):
    """What a calendar program sees. The tests run at UTC+3."""

    def export(self, **kw):
        return icsio.export_ics(mk_data(courses=[mk_course(1, "ICSX 100")], **kw), NOW)

    def weekly(self, **kw):
        return mk_event(1, title="Class", kind="lecture", course_id=1, recurrence="weekly", days_of_week=[0],
                        start="2026-10-18T10:00", end="2026-10-18T11:00", **kw)

    def starts(self, text):
        return sorted(values(b, "DTSTART")[0] for b in components(text))

    def test_a_class_moved_past_the_end_of_term_is_exported(self):
        event = self.weekly(exceptions={"2026-10-25": {"action": "move", "new_start": "2026-11-05T10:00",
                                                       "new_end": "2026-11-05T11:00"}})
        text = icsio.export_ics(mk_data(settings=mk_settings(term_end="2026-10-27"), courses=[mk_course(1)],
                                        events=[event]), NOW)
        self.assertEqual(self.starts(text), ["20261018T070000Z", "20261105T070000Z"])
        self.assertIn("UID:compass-event-1-20261025@compass.local", logical_lines(text))

    def test_a_class_moved_before_the_first_one_is_exported(self):
        event = self.weekly(repeat_until="2026-10-25",
                            exceptions={"2026-10-18": {"action": "move", "new_start": "2026-10-12T09:00",
                                                       "new_end": "2026-10-12T10:00"}})
        self.assertEqual(self.starts(self.export(events=[event])), ["20261012T060000Z", "20261025T070000Z"])

    def test_a_cancelled_date_is_left_out(self):
        event = self.weekly(repeat_until="2026-11-01", exceptions={"2026-10-25": {"action": "skip"}})
        self.assertEqual(self.starts(self.export(events=[event])), ["20261018T070000Z", "20261101T070000Z"])

    def test_a_one_off_event_keeps_its_uid_when_it_is_moved(self):
        def uid(day):
            event = mk_event(4, title="Talk", start=f"{day}T10:00", end=f"{day}T11:00")
            return values(components(self.export(events=[event]))[0], "UID")[0]
        self.assertEqual(uid("2026-10-20"), "compass-event-4@compass.local")
        self.assertEqual(uid("2026-10-22"), uid("2026-10-20"))

    def test_a_deadline_has_no_dtend(self):
        """RFC 5545: DTEND, where given, is later than DTSTART."""
        text = self.export(assessments=[mk_assessment(1, 1, type="assignment", title="Essay")],
                           tasks=[mk_task(2, title="Read", due="2026-10-20T18:00")])
        for block in components(text):
            self.assertEqual(values(block, "DTEND"), [], block)

    def test_an_exam_lasts_its_length(self):
        text = self.export(assessments=[mk_assessment(1, 1, type="midterm", title="Mid", due="2026-10-25T13:00",
                                                      duration_min=75)])
        block, = by_summary(text, "Mid")
        self.assertEqual((values(block, "DTSTART"), values(block, "DTEND")),
                         (["20261025T100000Z"], ["20261025T111500Z"]))
        self.assertIn("BEGIN:VALARM", block)

    def test_an_exam_with_only_a_date_is_all_day_and_keeps_its_reminders(self):
        text = self.export(assessments=[mk_assessment(1, 1, type="final", title="Fin", due="2026-10-25T23:59")])
        block, = by_summary(text, "Fin")
        self.assertIn("DTSTART;VALUE=DATE:20261025", block)
        self.assertIn("DTEND;VALUE=DATE:20261026", block)
        triggers = [line for line in block if line.startswith("TRIGGER")]
        self.assertTrue(triggers)
        for line in triggers:                                     # before the END of that day, not its midnight start
            self.assertTrue(line.startswith("TRIGGER;RELATED=END:-PT"), line)

    def test_a_postponed_exam_is_not_put_on_its_old_date(self):
        exam = mk_assessment(1, 1, type="midterm", title="Mid", postponed=1)
        tasks = [mk_task(2, title="Prepare: Mid", assessment_id=1, source="engine", kind="exam_prep", due=exam["due"]),
                 mk_task(3, title="Mid: study 1", assessment_id=1, source="engine", kind="study",
                         due="2026-10-20T23:59")]
        summaries = [v for b in components(self.export(assessments=[exam], tasks=tasks)) for v in values(b, "SUMMARY")]
        self.assertEqual(summaries, ["Task: Mid: study 1"])

    def test_a_postponed_exam_does_not_hide_tasks_with_a_date_of_their_own(self):
        exam = mk_assessment(1, 1, type="midterm", title="Mid", postponed=1)
        tasks = [mk_task(2, title="Ask about the new date", assessment_id=1, due="2026-10-20T12:00"),
                 mk_task(3, title="Prepare: Mid", assessment_id=1, source="engine", kind="exam_prep",
                         due="2026-10-19T12:00")]                                     # moved by the user
        summaries = sorted(v for b in components(self.export(assessments=[exam], tasks=tasks))
                           for v in values(b, "SUMMARY"))
        self.assertEqual(summaries, ["Task: Ask about the new date", "Task: Prepare: Mid"])

    def test_the_task_made_for_an_assessment_is_not_a_second_entry(self):
        quiz = mk_assessment(1, 1, title="Quiz A")
        tasks = [mk_task(2, title="Prepare: Quiz A", assessment_id=1, source="engine", kind="exam_prep",
                         due=quiz["due"]),
                 mk_task(3, title="Revise early", assessment_id=1, source="engine", kind="exam_prep",
                         due="2026-10-20T12:00"),                                     # moved: a date of its own
                 mk_task(4, title="My own", assessment_id=1, due=quiz["due"])]
        summaries = sorted(v for b in components(self.export(assessments=[quiz], tasks=tasks))
                           for v in values(b, "SUMMARY"))
        self.assertEqual(summaries, ["Quiz A", "Task: My own", "Task: Revise early"])

    def test_all_day_events_of_one_and_several_days(self):
        events = [mk_event(1, title="One", all_day=1, start="2026-10-20T00:00", end="2026-10-20T23:59"),
                  mk_event(2, title="Three", all_day=1, start="2026-10-20T00:00", end="2026-10-22T23:59"),
                  mk_event(3, title="Midnight", all_day=1, start="2026-10-20T00:00", end="2026-10-21T00:00")]
        text = self.export(events=events)
        for title, end in (("One", "20261021"), ("Three", "20261023"), ("Midnight", "20261021")):
            self.assertIn("DTEND;VALUE=DATE:" + end, by_summary(text, title)[0], title)

    def test_an_event_over_midnight(self):
        event = mk_event(1, title="Night", start="2026-10-20T23:00", end="2026-10-21T01:30")
        block, = components(self.export(events=[event]))
        self.assertEqual((values(block, "DTSTART"), values(block, "DTEND")),
                         (["20261020T200000Z"], ["20261020T223000Z"]))

    def test_weekly_times_follow_daylight_saving(self):
        event = mk_event(1, title="Class", kind="lecture", recurrence="weekly", days_of_week=[0],
                         start="2026-10-25T10:00", end="2026-10-25T11:00", repeat_until="2026-11-08")
        with localtime.pinned(us_eastern()):
            self.assertEqual(self.starts(self.export(events=[event])),
                             ["20261025T140000Z", "20261101T150000Z", "20261108T150000Z"])

    def test_an_end_inside_the_skipped_hour_is_never_before_the_start(self):
        event = mk_event(1, title="Gap", start="2026-03-08T01:50", end="2026-03-08T02:10")
        with localtime.pinned(us_eastern()):
            block, = components(self.export(events=[event]))
        for end in values(block, "DTEND"):
            self.assertGreater(end, values(block, "DTSTART")[0])

    def test_control_characters_never_reach_the_file(self):
        quiz = mk_assessment(1, 1, title="A\x00B\x0bC\x7f", notes="tab\there\x0c", uid="x\r\nBEGIN:VEVENT@y")
        text = self.export(assessments=[quiz])
        self.assertEqual(len(components(text)), 1)
        self.assertIn("SUMMARY:ABC", logical_lines(text))
        self.assertIn("UID:xBEGIN:VEVENT@y", logical_lines(text))
        for line in physical_lines(text):
            self.assertNotRegex(line, r"[\x00-\x08\x0a-\x1f\x7f]")
        self.assertIn("tab\there", "".join(logical_lines(text)))

    def test_arabic_and_emoji_fold_within_75_octets_and_come_back_whole(self):
        title = ("مراجعة الاختبار النهائي، الفصل ٣؛ " * 6 + "\U0001F4DA" * 30).strip()
        text = self.export(assessments=[mk_assessment(1, 1, title=title, notes=title + "\nسطر ثان")])
        for line in physical_lines(text):
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        event, = icsio.parse_ics(text)
        self.assertEqual(event["summary"], title)
        self.assertEqual(event["description"], title + "\nسطر ثان")


class ReimportTests(unittest.TestCase):
    """A Compass export read back."""

    def setUp(self):
        self.course = mk_course(1, "ICSX 100")
        self.assessments = [
            mk_assessment(1, 1, title="Quiz 2", due="2026-10-25T12:00", uid="1@lms.example"),
            mk_assessment(2, 1, title="Final", type="final", due="2026-12-10T23:59", uid="2@lms.example"),
            mk_assessment(3, 1, title="Midterm", type="midterm", due="2026-11-02T13:00", duration_min=75,
                          uid="3@lms.example")]
        self.text = icsio.export_ics(mk_data(courses=[self.course], assessments=self.assessments,
                                             tasks=[mk_task(5, title="Mine", due="2026-10-21T10:00")]), NOW)

    def test_into_a_fresh_database_keeps_times_and_adds_each_once(self):
        first = icsio.plan_import(icsio.parse_ics(self.text), [self.course], {}, now=NOW)
        self.assertEqual({a["uid"]: a["due"] for a in first["creates"]},
                         {a["uid"]: a["due"] for a in self.assessments})
        self.assertEqual((first["classes"], first["own"]), ([], 1))         # the task is Compass's own
        here = {a["uid"]: {**a, "id": n, "import_title": a["title"], "import_due": a["due"]}
                for n, a in enumerate(first["creates"], 1)}
        again = icsio.plan_import(icsio.parse_ics(self.text), [self.course], here, now=NOW)
        self.assertEqual((again["creates"], again["updates"], again["remembered"]), ([], [], []))

    def test_exams_named_like_a_class_do_not_come_back_as_classes(self):
        """An exam has a length in the file, as a class has, but no class of an export is read back."""
        exams = [mk_assessment(n, 1, title=f"Practical {n}", type="midterm", due=f"2026-11-0{n}T10:00", duration_min=20,
                               uid=f"{n}@lms.example") for n in (1, 8)]
        text = icsio.export_ics(mk_data(courses=[self.course], assessments=exams), NOW)
        plan = icsio.plan_import(icsio.parse_ics(text), [self.course], {}, self.course["id"], now=NOW)
        self.assertEqual(([a["due"] for a in plan["creates"]], plan["classes"]),
                         (["2026-11-01T10:00", "2026-11-08T10:00"], []))

    def test_an_export_does_not_count_as_what_the_source_calendar_last_said(self):
        """Else the next import from the source takes back what the user had changed by hand."""
        edited = {**self.assessments[0], "title": "Quiz 2 (chapter 3)", "due": "2026-10-26T12:00",
                  "import_title": "Quiz 2", "import_due": "2026-10-25T12:00"}
        text = icsio.export_ics(mk_data(courses=[self.course], assessments=[edited]), NOW)
        plan = icsio.plan_import(icsio.parse_ics(text), [self.course], {edited["uid"]: edited}, now=NOW)
        self.assertEqual((plan["updates"], plan["remembered"]), ([], []))

    def test_the_same_export_imported_again_leaves_a_later_edit_alone(self):
        first = icsio.plan_import(icsio.parse_ics(self.text), [self.course], {}, now=NOW)
        here = {a["uid"]: {**a, "id": n, "import_title": a["title"], "import_due": a["due"]}
                for n, a in enumerate(first["creates"], 1)}
        here["1@lms.example"].update(title="Quiz 2 (chapter 3)", due="2026-10-26T12:00")
        again = icsio.plan_import(icsio.parse_ics(self.text), [self.course], here, now=NOW)
        self.assertEqual((again["creates"], again["updates"], again["remembered"]), ([], [], []))
        self.assertEqual(again["own"], 4)                 # three assessments already here, one task
