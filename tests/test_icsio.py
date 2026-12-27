import time
import unittest
from datetime import date, datetime

from app import icsio
from tests.support import NOW, mk_assessment, mk_course, mk_data, mk_event, mk_settings, mk_task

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
        for uid in ("compass-task-aaaa", "compass-event-bbbb-20261020", "compass-assessment-cccc"):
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
              "RRULE:FREQ=WEEKLY;COUNT=14")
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
