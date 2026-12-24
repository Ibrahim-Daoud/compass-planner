"""app/moodlesync.py: mapping, the snapshot, the diff, apply / undo, idempotency, and the runs.

Moodle is a fake (tests/moodle_sync_support.py) that answers from the anonymised fixtures in tests/fixtures/moodle, so
nothing here reaches the network, the Credential Manager or ~/.compass.
"""

import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import fixture_seed

from app import actions, api, db, icsio, moodle, moodlesync as ms
from tests.moodle_sync_support import (XBC, BHV, EC, ENG, FIXTURES, NOW, SW610, SW612, SW612L, SW614, SW614L, SURVEYS,
                                       FakeClient, course_id, fixture, new_database)

EXPECTED_MAPPING = {BHV: ["BHV 650"], EC: ["EC 605", "EC 605 L"], ENG: ["ENG 602"], SW610: ["SW 610"], SW612: ["SW 612"],
                    SW612L: ["SW 612 L"], SW614: ["SW 614"], SW614L: ["SW 614 L"], XBC: [], SURVEYS: []}


class SyncCase(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.now = NOW
        self.fake = FakeClient()

    # ---- helpers -------------------------------------------------------------------
    def cid(self, code):
        return course_id(self.conn, code)

    def assessment(self, code, title, due, **kw):
        fields = dict(course_id=self.cid(code), type="assignment", title=title, due=due)
        with self.conn:
            return db.insert_row(self.conn, "assessments", {**fields, **kw}, self.now)

    def update(self, aid, **kw):
        with self.conn:
            return db.update_row(self.conn, "assessments", aid, kw, self.now)

    def sync(self, fake=None, now=None):
        return ms.sync_once(self.conn, fake or self.fake, now or self.now)

    def items(self, res):
        """The proposal's rows, checked again against Compass: {row key: item}."""
        if not res["proposal_id"]:
            return {}
        return {i["key"]: i for i in actions.proposal_items(self.conn, self.now, res["proposal_id"])}

    def meta(self, res):
        return {r["key"]: r for r in res["diff"]["rows"]}

    def apply(self, res, keys=None, only_checked=False):
        its = self.items(res)
        chosen = keys if keys is not None else [k for k, i in its.items() if i["checked"] or not only_checked]
        with self.conn:
            return actions.apply_proposal(self.conn, self.now, res["proposal_id"], [{"key": k, "checked": True} for k in chosen])

    def undo(self, log_id):
        with self.conn:
            return actions.undo_log(self.conn, self.now, log_id)

    def assessments(self):
        return {r["title"]: dict(r) for r in self.conn.execute("SELECT * FROM assessments")}

    def kinds(self, res):
        return sorted(r["kind"] for r in res["diff"]["rows"])

    def link_sw614(self, **kw):
        """The 15 Oct hand-loaded assessment that Moodle's 'Problem Sheet 1 submission' is."""
        return self.assessment("SW 614", "SW 614 Problem Sheet 1", "2027-10-16T23:57", **kw)

    def moodle_item(self, key):
        found = self.conn.execute("SELECT * FROM moodle_items WHERE key = ?", (key,)).fetchone()
        return dict(found) if found else None


# --------------------------------------------------------------------------
class HelperTests(unittest.TestCase):
    def test_codes_in_moodle_names(self):
        self.assertEqual(ms.codes_in("SW 612 - A1/B1 (Fall 27-28)"), ["SW 612"])
        self.assertEqual(ms.codes_in("SW 612 L - A1/A2/A3/B1/B2 (Fall 27-28)"), ["SW 612 L"])
        self.assertEqual(ms.codes_in("EC 605 + L (F2027)"), ["EC 605", "EC 605 L"])
        self.assertEqual(ms.codes_in("EC 605 + L - Organic Chemistry (Fall 2027)"), ["EC 605", "EC 605 L"])
        self.assertEqual(ms.codes_in("BHV 650 - A1 (Fall 27-28)"), ["BHV 650"])
        self.assertEqual(ms.codes_in("SW614 Lab"), ["SW 614 L"])
        self.assertEqual(ms.codes_in("ENG602"), ["ENG 602"])
        self.assertEqual(ms.codes_in("XBC - Skills Bootcamp"), [])
        self.assertEqual(ms.codes_in("Example Student Surveys"), [])
        self.assertEqual(ms.codes_in(""), [])
        self.assertEqual(ms.codes_in(None), [])

    def test_the_real_courses_map_by_code(self):
        courses = new_database_courses()
        got = {mc["id"]: [courses[i]["code"] for i in ms.auto_map(mc, list(courses.values()))]
               for mc in fixture("enrolled_courses")["courses"]}
        self.assertEqual(got, EXPECTED_MAPPING)

    def test_an_odd_name_falls_back_to_a_code_anywhere_in_it(self):
        courses = list(new_database_courses().values())
        ids = ms.auto_map({"shortname": "Hydraulics (SW 612)", "fullname": "Intro"}, courses)
        self.assertEqual([next(c for c in courses if c["id"] == i)["code"] for i in ids], ["SW 612"])
        self.assertEqual(ms.auto_map({"shortname": "Chemistry 101", "fullname": "Chemistry"}, courses), [])

    def test_an_archived_course_is_never_a_target(self):
        courses = list(new_database_courses().values())
        for c in courses:
            if c["code"] == "SW 612":
                c["archived"] = 1
        self.assertEqual(ms.auto_map({"shortname": "SW 612 - A1", "fullname": ""}, courses), [])

    def test_the_combined_course_splits_lab_items_from_the_rest(self):
        courses = new_database_courses()
        ec, lab = next(c["id"] for c in courses.values() if c["code"] == "EC 605"), next(c["id"] for c in courses.values() if c["code"] == "EC 605 L")
        both = [ec, lab]
        for name, expected in [("Lab 6 Spectra - Sunday Section", lab), ("Lab 1 Distillation Submission", lab), ("Lab Glassware Checklist", lab),
                               ("lab 2", lab), ("EC 605 Lab 3", lab), ("Assignment 2", ec), ("Problem Sheet 1", ec),
                               ("Laboratory safety quiz", ec), ("Collaboration", ec), ("", ec)]:
            self.assertEqual(ms.route_course(name, both, courses), expected, name)
        self.assertEqual(ms.route_course("Lab 1", [ec], courses), ec)
        self.assertIsNone(ms.route_course("Lab 1", [], courses))
        self.assertIsNone(ms.route_course("Lab 1", [99999], courses))

    def test_names(self):
        self.assertEqual(ms.section_of("Lab 6 - Thursday Section"), ("Lab 6", "thu"))
        self.assertEqual(ms.section_of("Lab 4 Chromatography - Sunday section"), ("Lab 4 Chromatography", "sun"))
        self.assertEqual(ms.section_of("Lab 6"), ("Lab 6", None))
        self.assertEqual(ms.clean_name("Lab 5 Esters - Sunday section"), "Lab 5 Esters")
        self.assertEqual(ms.clean_name("Lab 1 Distillation Submission"), "Lab 1 Distillation")
        self.assertEqual(ms.clean_name("Problem Sheet 1 submission"), "Problem Sheet 1")
        self.assertEqual(ms.clean_name("Lab 0 Orientation - Click here for the handout"), "Lab 0 Orientation")
        self.assertEqual(ms.clean_name("Lab Glassware Checklist"), "Lab Glassware Checklist")
        self.assertEqual(ms.clean_name("Submission"), "Submission")
        self.assertEqual(ms.clean_name("  Quiz   2 "), "Quiz 2")

    def test_name_score(self):
        self.assertEqual(ms.name_score("SW 614 Problem Sheet 1", "Problem Sheet 1 submission", "SW 614"), 1.0)
        self.assertEqual(ms.name_score("SW 612 Quiz 3", "Quiz 3", "SW 612"), 1.0)
        self.assertEqual(ms.name_score("EC 605 L Lab 5 Esters Report", "Lab 5 Esters - Sunday section", "EC 605 L"), 1.0)        # "report" is noise
        self.assertEqual(ms.name_score("EC 605 L Lab 5 Esters Part A", "Lab 5 Esters - Sunday section", "EC 605 L"), 0.85)
        self.assertEqual(ms.name_score("EC 605 L Lab 5 Esters", "Lab 6 Spectra - Sunday Section", "EC 605 L"), 0.0)     # numbers must agree
        self.assertEqual(ms.name_score("SW 612 Quiz 3", "Quiz 4", "SW 612"), 0.0)
        self.assertEqual(ms.name_score("Midterm", "Quiz", "SW 612"), ms.name_score("Midterm", "Quiz", "SW 612"))
        self.assertLess(ms.name_score("Midterm", "Quiz", ""), 0.8)
        self.assertEqual(ms.name_score("", "Quiz", ""), 0.0)

    def test_match_quality(self):
        self.assertTrue(ms.match_quality(1.0, 0))
        self.assertTrue(ms.match_quality(1.0, 72))
        self.assertFalse(ms.match_quality(1.0, 73))
        self.assertTrue(ms.match_quality(0.85, 24))
        self.assertFalse(ms.match_quality(0.85, 25))
        self.assertFalse(ms.match_quality(0.5, 1))

    def test_local_time(self):
        self.assertEqual(ms.local_dt(1822222800), "2027-09-29T16:00")           # the pinned test zone is UTC+3
        self.assertIsNone(ms.local_dt(0))
        self.assertIsNone(ms.local_dt(None))
        self.assertIsNone(ms.local_dt("x"))

    def test_guess_type(self):
        self.assertEqual(ms.guess_type("quiz", "BHV 650 Demand Theory Midterm 1"), "midterm")
        self.assertEqual(ms.guess_type("quiz", "Quiz 3"), "quiz")
        self.assertEqual(ms.guess_type("assign", "Seminar Response"), "assignment")
        self.assertEqual(ms.guess_type("assign", "Lab 5"), "lab_report")
        self.assertEqual(ms.guess_type("assign", "Term Project"), "project")
        self.assertEqual(ms.guess_type("event", "Something"), "other")


def new_database_courses():
    conn = new_database()
    try:
        return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM courses")}
    finally:
        conn.close()


# --------------------------------------------------------------------------
class MappingTests(SyncCase):
    def courses(self):
        return db.select_rows(self.conn, "courses")

    def resolve(self):
        with self.conn:
            return ms.resolve_mapping(self.conn, self.now, fixture("enrolled_courses")["courses"], self.courses())

    def test_the_real_courses_are_mapped_and_saved(self):
        mapping = self.resolve()
        codes = {c["id"]: c["code"] for c in self.courses()}
        self.assertEqual({k: [codes[i] for i in v["course_ids"]] for k, v in mapping.items()}, EXPECTED_MAPPING)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_courses").fetchone()[0], 10)
        self.assertEqual(self.conn.execute("SELECT SUM(confirmed) FROM moodle_courses").fetchone()[0], 0)

    def test_mapping_needed_lists_what_could_not_be_matched(self):
        self.resolve()
        need = ms.mapping_needed(self.conn)
        self.assertEqual({n["moodle_id"] for n in need}, {XBC, SURVEYS})
        self.assertEqual(next(n for n in need if n["moodle_id"] == XBC)["name"], "XBC - Skills Bootcamp")

    def test_ignoring_a_course_clears_it_and_the_choice_sticks(self):
        self.resolve()
        with self.conn:
            ms.set_course_mapping(self.conn, self.now, XBC, {"course_ids": [], "ignored": True})
            ms.set_course_mapping(self.conn, self.now, SURVEYS, {"ignored": True})
        self.assertEqual(ms.mapping_needed(self.conn), [])
        mapping = self.resolve()                                    # another check does not undo it
        self.assertTrue(mapping[XBC]["ignored"] and mapping[SURVEYS]["ignored"])
        states = {c["moodle_id"]: c["state"] for c in ms.list_courses(self.conn)}
        self.assertEqual(states[XBC], "ignored")
        self.assertEqual(states[SW612], "mapped")

    def test_a_chosen_mapping_is_kept_even_when_the_code_says_otherwise(self):
        self.resolve()
        with self.conn:
            ms.set_course_mapping(self.conn, self.now, SW612, {"course_ids": [self.cid("SW 610")], "ignored": False})
        self.assertEqual(self.resolve()[SW612]["course_ids"], [self.cid("SW 610")])
        row = next(c for c in ms.list_courses(self.conn) if c["moodle_id"] == SW612)
        self.assertEqual((row["codes"], row["confirmed"]), (["SW 610"], True))

    def test_an_unmatched_course_is_tried_again_until_the_user_decides(self):
        self.resolve()
        with self.conn:
            db.insert_row(self.conn, "courses", {"code": "XBC 100", "title": "Bootcamp"}, self.now)
        self.assertEqual(self.resolve()[XBC]["course_ids"], [])        # "XBC - ..." has no number, still no code
        # a changed name from Moodle is picked up and mapped on the next check
        changed = [{**c, "shortname": "XBC 100 - Bootcamp"} if c["id"] == XBC else c for c in fixture("enrolled_courses")["courses"]]
        with self.conn:
            mapping = ms.resolve_mapping(self.conn, self.now, changed, self.courses())
        self.assertEqual(len(mapping[XBC]["course_ids"]), 1)

    def test_an_archived_course_drops_out_of_the_mapping(self):
        self.resolve()
        with self.conn:
            self.conn.execute("UPDATE courses SET archived = 1 WHERE code = 'SW 612'")
        self.assertEqual(self.resolve()[SW612]["course_ids"], [])
        self.assertIn(SW612, {n["moodle_id"] for n in ms.mapping_needed(self.conn)})

    def test_setting_a_mapping_is_checked(self):
        self.resolve()
        with self.assertRaises(db.NotFound):
            ms.set_course_mapping(self.conn, self.now, 424242, {"ignored": True})
        for body, fragment in [({"course_ids": "x"}, "course_ids"), ({"course_ids": [True]}, "course_ids"),
                               ({"course_ids": [1, 2, 3, 4, 5]}, "course_ids"), ({"ignored": "yes"}, "ignored"),
                               ({"course_ids": [99999]}, "no course")]:
            with self.assertRaises(db.ValidationError, msg=body) as ctx:
                ms.set_course_mapping(self.conn, self.now, XBC, body)
            self.assertIn(fragment, str(ctx.exception).lower())
        with self.conn:
            self.conn.execute("UPDATE courses SET archived = 1 WHERE code = 'SW 610'")
        with self.assertRaises(db.ValidationError) as ctx:
            ms.set_course_mapping(self.conn, self.now, XBC, {"course_ids": [self.cid("SW 610")]})
        self.assertIn("archived", str(ctx.exception))


# --------------------------------------------------------------------------
class SnapshotTests(SyncCase):
    def snapshot(self, fake=None, **kw):
        fake = fake or self.fake
        state = ms.load_state(self.conn, self.now)

        def resolve(courses):
            with self.conn:
                return ms.resolve_mapping(self.conn, self.now, courses, state["courses"])
        snap = ms.fetch_snapshot(fake, resolve=resolve, today=state["today"], now=self.now, **kw)
        return snap

    def test_only_allowlisted_read_only_functions_are_called(self):
        self.snapshot()
        used = set(self.fake.functions())
        self.assertLessEqual(used, moodle.ALLOWED_FUNCTIONS)
        self.assertEqual(self.fake.functions()[0], "core_webservice_get_site_info")
        self.assertFalse([f for f in used if f.startswith("local_")])      # standard Moodle only
        for forbidden in ("mod_forum_get_forum_discussions", "mod_forum_get_forums_by_courses"):
            self.assertNotIn(forbidden, used)               # attendance is not synced; forums are a later step

    def test_the_source_calls_nothing_off_the_list(self):
        source = Path(ms.__file__).read_text(encoding="utf-8")
        called = set(re.findall(r'"((?:core|mod|gradereport|local|tool)_[a-z_]+)"', source))
        self.assertTrue(called)
        self.assertLessEqual(called, moodle.ALLOWED_FUNCTIONS)
        self.assertNotIn("wsfunction", source)               # no way around moodle.Client
        self.assertNotIn("urlopen", source)

    def test_ignored_and_unmapped_courses_are_never_asked_about(self):
        self.snapshot()
        wanted = self.fake.calls_of("mod_assign_get_assignments")[0]["courseids"]
        self.assertEqual(sorted(wanted), sorted(EXPECTED_MAPPING.keys() - {XBC, SURVEYS}))
        self.assertEqual(sorted(p["courseid"] for p in self.fake.calls_of("gradereport_user_get_grade_items")), sorted(wanted))
        self.assertEqual(self.fake.calls_of("mod_quiz_get_quizzes_by_courses")[0]["courseids"], wanted)

    def test_items_come_from_assignments_and_quizzes(self):
        snap = self.snapshot()
        kinds = {k.split(":")[0] for k in snap.items}
        self.assertEqual(kinds, {"assign", "quiz"})
        self.assertEqual(len([k for k in snap.items if k.startswith("assign:")]), 31)
        self.assertEqual(len([k for k in snap.items if k.startswith("quiz:")]), 1)
        self.assertEqual(snap.hidden, 4)                     # modules Moodle would not show (the other section)
        item = snap.items["assign:31029"]
        self.assertEqual((item["title"], item["due"], item["moodle_course"]), ("Lab 6 Spectra", "2027-10-17T14:00", EC))
        quiz = snap.items["quiz:5101"]
        self.assertEqual((quiz["due"], quiz["status"], quiz["score"], quiz["max_score"]), ("2027-09-29T16:00", "graded", 86.0, 100.0))

    def test_only_recent_work_is_asked_about(self):
        self.snapshot()
        asked = {p["assignid"] for p in self.fake.calls_of("mod_assign_get_submission_status")}
        self.assertIn(31031, asked)                          # SW 614 Problem Sheet 1, due yesterday
        self.assertIn(31029, asked)
        self.assertNotIn(31006, asked)                       # Lab 1, due 6 Sep: history
        self.assertNotIn(31002, asked)
        self.assertEqual({p["quizid"] for p in self.fake.calls_of("mod_quiz_get_user_attempts")}, {5101})
        for params in self.fake.calls_of("mod_assign_get_submission_status"):
            self.assertEqual(params["userid"], 4242)         # the id Moodle gave in site_info

    def test_a_linked_open_item_is_asked_about_however_old(self):
        self.snapshot(open_keys={"assign:31006"})
        asked = {p["assignid"] for p in self.fake.calls_of("mod_assign_get_submission_status")}
        self.assertIn(31006, asked)

    def test_a_graded_item_is_not_asked_about_again(self):
        self.snapshot(graded_keys={"assign:31031", "quiz:5101"})
        asked = {p["assignid"] for p in self.fake.calls_of("mod_assign_get_submission_status")}
        self.assertNotIn(31031, asked)
        self.assertEqual(self.fake.calls_of("mod_quiz_get_user_attempts"), [])

    def test_submission_states(self):
        fake = FakeClient(statuses={31031: "submitted", 31029: "draft", 31025: "new"})
        snap = self.snapshot(fake)
        self.assertEqual(snap.items["assign:31031"]["status"], "submitted")
        self.assertEqual(snap.items["assign:31029"]["status"], "upcoming")        # a draft is not handed in
        self.assertEqual(snap.items["assign:31025"]["status"], "upcoming")
        self.assertIsNone(snap.items["assign:31006"]["status"])                  # not asked: unknown, not "upcoming"

    def test_a_graded_assignment_takes_its_grade_from_the_submission(self):
        fake = FakeClient(statuses={31031: "graded"})
        item = self.snapshot(fake).items["assign:31031"]
        self.assertEqual((item["status"], item["score"], item["max_score"]), ("graded", 81.0, 100.0))

    def test_the_gradebook_wins_for_a_graded_item(self):
        fake = FakeClient(statuses={31031: "submitted"})
        fake.handlers["gradereport_user_get_grade_items"] = lambda p: {"usergrades": [{"courseid": p["courseid"], "gradeitems": (
            [{"itemtype": "mod", "itemmodule": "assign", "iteminstance": 31031, "graderaw": 88.5, "grademax": 100,
              "gradeishidden": False}] if p["courseid"] == SW614 else [])}]}
        item = self.snapshot(fake).items["assign:31031"]
        self.assertEqual((item["status"], item["score"], item["max_score"]), ("graded", 88.5, 100.0))

    def test_a_hidden_grade_is_ignored(self):
        fake = FakeClient(statuses={31031: "submitted"})
        fake.handlers["gradereport_user_get_grade_items"] = lambda p: {"usergrades": [{"courseid": p["courseid"], "gradeitems": (
            [{"itemtype": "mod", "itemmodule": "assign", "iteminstance": 31031, "graderaw": 88.5, "grademax": 100,
              "gradeishidden": True}] if p["courseid"] == SW614 else [])}]}
        self.assertEqual(self.snapshot(fake).items["assign:31031"]["status"], "submitted")

    def test_a_quiz_with_a_finished_attempt_is_submitted_and_an_open_one_is_not(self):
        fake = FakeClient()
        fake.handlers["gradereport_user_get_grade_items"] = lambda p: {"usergrades": [{"courseid": p["courseid"], "gradeitems": []}]}
        self.assertEqual(self.snapshot(fake).items["quiz:5101"]["status"], "submitted")
        attempts = fixture("quiz_attempts")
        attempts["attempts"][0]["state"] = "inprogress"
        fake = FakeClient()
        fake.handlers["gradereport_user_get_grade_items"] = lambda p: {"usergrades": [{"courseid": p["courseid"], "gradeitems": []}]}
        fake.handlers["mod_quiz_get_user_attempts"] = attempts
        self.assertEqual(self.snapshot(fake).items["quiz:5101"]["status"], "upcoming")

    def test_an_extension_moves_the_due_date(self):
        status = fixture("submission_status_submitted")
        status["lastattempt"]["extensionduedate"] = 1823899600        # later than 16 Oct 23:57
        fake = FakeClient(statuses={31031: status})
        item = self.snapshot(fake).items["assign:31031"]
        self.assertEqual(item["due"], ms.local_dt(1823899600))
        self.assertEqual(item["extension"], "2027-10-16T23:57")
        earlier = fixture("submission_status_submitted")
        earlier["lastattempt"]["extensionduedate"] = 1819449600        # before the due date: ignored
        self.assertEqual(self.snapshot(FakeClient(statuses={31031: earlier})).items["assign:31031"]["due"], "2027-10-16T23:57")

    def test_an_assignment_without_a_date_is_not_a_deadline(self):
        fake = FakeClient()
        fake.add_assignment(SW614, 70001, "Reading list", 0)
        snap = self.snapshot(fake)
        self.assertNotIn("assign:70001", snap.items)
        self.assertEqual(snap.undated, 1)

    def test_the_cut_off_date_stands_in_for_a_missing_due_date(self):
        fake = FakeClient()
        fake.add_assignment(SW614, 70002, "Late project", 0, cutoffdate=1823899600)
        self.assertEqual(self.snapshot(fake).items["assign:70002"]["due"], ms.local_dt(1823899600))

    def test_calendar_events_add_what_the_lists_do_not_have(self):
        fake = FakeClient()
        fake.handlers["core_calendar_get_action_events_by_timesort"] = fixture("calendar_events")
        snap = self.snapshot(fake)
        event = snap.items["event:900001"]
        self.assertEqual((event["title"], event["moodle_course"], event["kind"]), ("Project survey", SW610, "event"))     # "closes" is dropped
        self.assertNotIn("event:900002", snap.items)          # an assignment: comes from the assignment list
        self.assertNotIn("event:900003", snap.items)          # an "opens" marker
        params = fake.calls_of("core_calendar_get_action_events_by_timesort")[0]
        self.assertEqual(params["limitnum"], 50)
        self.assertEqual(params["timesortto"] - params["timesortfrom"], (14 + 60) * 86400)

    def test_calendar_paging_follows_the_last_id(self):
        page = {"events": [{"id": n, "name": f"Thing {n}", "modulename": "choice", "timesort": 1823899600,
                            "course": {"id": SW610}} for n in range(50)], "firstid": 0, "lastid": 49}
        rest = {"events": [{"id": 60, "name": "Last", "modulename": "choice", "timesort": 1823899600, "course": {"id": SW610}}],
                "firstid": 60, "lastid": 60}
        fake = FakeClient()
        fake.handlers["core_calendar_get_action_events_by_timesort"] = lambda p: rest if p.get("aftereventid") == 49 else page
        snap = self.snapshot(fake)
        self.assertEqual(len([k for k in snap.items if k.startswith("event:")]), 51)
        self.assertEqual(len(fake.calls_of("core_calendar_get_action_events_by_timesort")), 2)

    def test_course_totals(self):
        snap = self.snapshot()
        self.assertEqual(snap.course_grades[SW612], 72.45)
        self.assertEqual(snap.course_grades[EC], 88.36)
        self.assertNotIn(BHV, snap.course_grades)             # "-" means no total yet
        self.assertNotIn(17052, snap.course_grades)           # a course that is not mapped

    # ---- sections: "<X> - <Day> section" pairs ------------------------------------------------
    def section_pair(self, mine_status, other_status):
        fake = FakeClient(statuses={70011: mine_status, 70012: other_status})
        due = 1824449600
        fake.add_assignment(EC, 70011, "Lab 9 - Sunday section", due)
        fake.add_assignment(EC, 70012, "Lab 9 - Thursday Section", due)
        return fake

    def no_access(self, status):
        out = copy.deepcopy(fixture(status))
        out["lastattempt"].update(canedit=False, cansubmit=False)
        return out

    def test_the_section_you_can_submit_to_is_kept(self):
        snap = self.snapshot(self.section_pair("new", self.no_access("submission_status_new")))
        self.assertIn("assign:70011", snap.items)
        self.assertNotIn("assign:70012", snap.items)
        self.assertEqual(snap.other_section, 1)
        self.assertFalse(snap.items["assign:70011"]["unclear"])

    def test_the_section_you_submitted_to_is_kept_even_when_closed(self):
        snap = self.snapshot(self.section_pair(self.no_access("submission_status_submitted"), self.no_access("submission_status_new")))
        self.assertEqual({k for k in snap.items if k in ("assign:70011", "assign:70012")}, {"assign:70011"})

    def test_two_sections_you_could_both_use_are_kept_and_flagged(self):
        snap = self.snapshot(self.section_pair("new", "new"))
        self.assertTrue(snap.items["assign:70011"]["unclear"] and snap.items["assign:70012"]["unclear"])
        self.assertEqual(snap.other_section, 0)

    def test_two_sections_neither_of_which_is_yours_are_flagged_too(self):
        snap = self.snapshot(self.section_pair(self.no_access("submission_status_new"), self.no_access("submission_status_new")))
        self.assertTrue(snap.items["assign:70011"]["unclear"])

    def test_a_single_section_is_just_an_item(self):
        snap = self.snapshot()
        item = snap.items["assign:31029"]                      # "Lab 6 Spectra - Sunday Section": the Thursday one is hidden by Moodle
        self.assertEqual(item["section_day"], "sun")
        self.assertFalse(item["unclear"])
        self.assertEqual(snap.other_section, 0)

    # ---- failures --------------------------------------------------------------------------
    def test_one_failing_function_is_listed_and_the_rest_still_count(self):
        fake = FakeClient()
        original = fake.handlers["gradereport_user_get_grade_items"]

        def grades(params):
            if params["courseid"] == SW612:
                raise moodle.MoodleError("Moodle refused gradereport_user_get_grade_items (nopermissions).", "nopermissions", 502)
            return original(params)
        fake.handlers["gradereport_user_get_grade_items"] = grades
        snap = self.snapshot(fake)
        self.assertEqual(len(snap.errors), 1)
        self.assertEqual((snap.errors[0]["function"], snap.errors[0]["what"]), ("gradereport_user_get_grade_items", f"grades:{SW612}"))
        self.assertEqual(snap.items["quiz:5101"]["status"], "graded")      # BHV's grades still came through

    def test_a_failed_list_is_marked_incomplete_so_nothing_looks_gone(self):
        fake = FakeClient()
        fake.handlers["mod_quiz_get_quizzes_by_courses"] = moodle.MoodleError("Moodle refused it.", "x", 502)
        snap = self.snapshot(fake)
        self.assertFalse(snap.complete[BHV]["quiz"])
        self.assertTrue(snap.complete[BHV]["assign"])
        self.assertEqual(snap.errors[0]["what"], "quizzes")

    def test_an_expired_key_stops_the_check(self):
        fake = FakeClient()
        fake.handlers["mod_assign_get_assignments"] = moodle.KeyExpired()
        with self.assertRaises(moodle.KeyExpired):
            self.snapshot(fake)

    def test_no_network_stops_the_check(self):
        fake = FakeClient()
        fake.handlers["mod_quiz_get_quizzes_by_courses"] = moodle.Unreachable()
        with self.assertRaises(moodle.Unreachable):
            self.snapshot(fake)

    def test_an_odd_answer_does_not_crash_it(self):
        fake = FakeClient()
        fake.handlers["mod_assign_get_assignments"] = ["not", "a", "dict"]
        fake.handlers["gradereport_overview_get_course_grades"] = None
        fake.handlers["core_calendar_get_action_events_by_timesort"] = {"events": [None, 3, {"id": 1}]}
        snap = self.snapshot(fake)
        self.assertEqual([k for k in snap.items if k.startswith("assign:")], [])

    def test_a_site_answer_without_a_user_is_an_error(self):
        fake = FakeClient()
        fake.handlers["core_webservice_get_site_info"] = {"sitename": "x"}
        with self.assertRaises(moodle.MoodleError):
            self.snapshot(fake)

    def test_with_nothing_mapped_it_stops_after_the_course_list(self):
        fake = FakeClient()
        fake.handlers["core_course_get_enrolled_courses_by_timeline_classification"] = {"courses": [
            {"id": 4101, "shortname": "XBC", "fullname": "XBC - Bootcamp"}]}
        snap = self.snapshot(fake)
        self.assertEqual(snap.items, {})
        self.assertEqual(fake.functions(), ["core_webservice_get_site_info", "core_course_get_enrolled_courses_by_timeline_classification"])

    def test_the_progress_callback_hears_each_step(self):
        heard = []
        self.snapshot(progress=heard.append)
        self.assertEqual(heard[0], "Reading your courses")
        self.assertIn("Reading grades (8 of 8)", heard)
        self.assertTrue(any(h.startswith("Reading what you handed in (") for h in heard))


# --------------------------------------------------------------------------
class DiffTests(SyncCase):
    def test_nothing_is_applied_by_a_check(self):
        link = self.link_sw614()
        before = {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("assessments", "tasks", "courses", "events")}
        grades = [c["current_grade"] for c in db.select_rows(self.conn, "courses")]
        res = self.sync()
        after = {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before}
        self.assertEqual(before, after)
        self.assertEqual([c["current_grade"] for c in db.select_rows(self.conn, "courses")], grades)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_items").fetchone()[0], 0)
        self.assertEqual(db.get_row(self.conn, "assessments", link["id"])["status"], "upcoming")
        status = self.conn.execute("SELECT status FROM assistant_log WHERE id = ?", (res["proposal_id"],)).fetchone()[0]
        self.assertEqual(status, "pending")
        self.assertGreater(len(res["diff"]["rows"]), 0)

    def test_the_real_probe_data_on_a_clean_database(self):
        res = self.sync()
        d = res["diff"]
        self.assertEqual(d["counts"], {"new": 20, "link": 0, "changed": 0, "submitted": 0, "graded": 0, "total": 3, "all": 23})
        self.assertEqual(d["history"], 12)
        self.assertEqual(d["hidden"], 4)
        self.assertEqual({m["moodle_id"] for m in d["mapping_needed"]}, {XBC, SURVEYS})
        self.assertEqual(res["errors"], [])
        self.assertEqual(d["gone"], [])

    def test_new_deadline_fields(self):
        res = self.sync()
        its = self.items(res)
        lab6 = its["assign:31029:add"]
        self.assertEqual(lab6["fields"]["course_id"], self.cid("EC 605 L"))             # the lab half of "EC 605 + L"
        self.assertEqual((lab6["fields"]["type"], lab6["fields"]["title"]), ("lab_report", "EC 605 L Lab 6 Spectra"))
        self.assertEqual((lab6["fields"]["date"], lab6["fields"]["time"]), ("2027-10-17", "14:00"))
        self.assertTrue(lab6["checked"])
        self.assertEqual(lab6["notes"], ["Also adds a task: Finish: EC 605 L Lab 6 Spectra (60 min)"])
        a2 = its["assign:31023:add"]
        self.assertEqual(a2["fields"]["course_id"], self.cid("EC 605"))                 # the lecture half
        quiz = its["quiz:5101:add"]
        self.assertEqual(quiz["fields"]["type"], "midterm")
        self.assertEqual((quiz["fields"]["status"], quiz["fields"]["score"], quiz["fields"]["max_score"]), ("graded", 86.0, 100.0))
        self.assertTrue(quiz["checked"])
        self.assertEqual(quiz["summary"], "Add midterm: BHV 650 Demand Theory Midterm 1, Wed 29 Sep 16:00, graded 86/100")

    def test_work_that_is_past_due_and_not_handed_in_starts_unchecked(self):
        res = self.sync()
        row = self.items(res)["assign:31023:add"]                                       # Assignment 2, due 10 Oct, status "new"
        self.assertFalse(row["checked"])
        self.assertIn("Past due, and Moodle shows nothing handed in.", row["warnings"])

    def test_work_handed_in_early_is_added_as_submitted(self):
        fake = FakeClient(statuses={31029: "submitted"})                                # Lab 6, due tomorrow
        row = self.items(self.sync(fake))["assign:31029:add"]
        self.assertEqual(row["fields"]["status"], "submitted")
        self.assertTrue(row["checked"])
        self.assertNotIn("Past due, and Moodle shows nothing handed in.", row["warnings"])
        self.assertEqual(row["notes"], [])                                              # nothing left to do, so no task

    def test_work_handed_in_and_past_its_date_is_history(self):
        plain = self.sync()
        fake = FakeClient(statuses={31023: "submitted", 31025: "submitted"})            # Assignment 2 and Lab 5, both past
        res = self.sync(fake)
        self.assertEqual(res["diff"]["history"], plain["diff"]["history"] + 2)
        keys = {r["item"] for r in res["diff"]["rows"]}
        self.assertNotIn("assign:31023", keys)
        self.assertNotIn("assign:31025", keys)
        self.assertEqual(res["diff"]["counts"]["new"], plain["diff"]["counts"]["new"] - 2)

    def test_graded_work_is_recorded_even_when_it_is_past(self):
        row = self.items(self.sync(FakeClient(statuses={31023: "graded"})))["assign:31023:add"]
        self.assertEqual((row["fields"]["status"], row["fields"]["score"]), ("graded", 81.0))
        self.assertTrue(row["checked"])

    def test_older_items_are_history_not_proposals(self):
        res = self.sync()
        keys = {r["item"] for r in res["diff"]["rows"]}
        self.assertNotIn("assign:31006", keys)                 # 6 Sep
        self.assertNotIn("assign:31002", keys)
        self.assertIn("assign:31014", keys)                    # 25 Sep: exactly 21 days ago, still shown

    def test_section_pairs_become_one_item(self):
        fake = FakeClient(statuses={70011: "new", 70012: SectionStatus.closed()})
        fake.add_assignment(EC, 70011, "Lab 9 - Sunday section", 1824449600)
        fake.add_assignment(EC, 70012, "Lab 9 - Thursday Section", 1824449600)
        res = self.sync(fake)
        keys = {r["item"] for r in res["diff"]["rows"]}
        self.assertIn("assign:70011", keys)
        self.assertNotIn("assign:70012", keys)
        self.assertEqual(res["diff"]["other_section"], 1)

    def test_an_unclear_pair_asks_instead_of_choosing(self):
        fake = FakeClient(statuses={70011: "new", 70012: "new"})
        fake.add_assignment(EC, 70011, "Lab 9 - Sunday section", 1824449600)
        fake.add_assignment(EC, 70012, "Lab 9 - Thursday Section", 1824449600)
        its = self.items(self.sync(fake))
        for key in ("assign:70011:add", "assign:70012:add"):
            self.assertFalse(its[key]["checked"], key)
            self.assertTrue(any("two sections" in w for w in its[key]["warnings"]), key)

    # ---- linking what you already have ----------------------------------------------------------
    def test_a_hand_loaded_assessment_is_offered_as_a_link_not_a_duplicate(self):
        a = self.link_sw614()
        res = self.sync(FakeClient(statuses={31031: "submitted"}))
        its = self.items(res)
        self.assertNotIn("assign:31031:add", its)
        link = its["assign:31031:link"]
        self.assertEqual(link["op"], "link_moodle_item")
        self.assertEqual(link["fields"]["target"], {"source": "assessment", "id": a["id"]})
        self.assertEqual(link["summary"], "Link Moodle “Problem Sheet 1 submission” to SW 614 Problem Sheet 1")
        self.assertTrue(link["checked"])
        self.assertEqual(res["diff"]["counts"]["link"], 1)
        self.assertEqual(self.meta(res)["assign:31031:link"]["group"], "link")
        status = its["assign:31031:status"]
        self.assertEqual(status["summary"], "SW 614 Problem Sheet 1: submitted")
        self.assertTrue(status["checked"])

    def test_a_link_records_what_already_agrees(self):
        self.link_sw614()
        res = self.sync(FakeClient(statuses={31031: "submitted"}))
        self.apply(res, keys=["assign:31031:link"])
        seen = json.loads(self.moodle_item("assign:31031")["last_seen"])
        self.assertEqual(seen["title"], "SW 614 Problem Sheet 1")
        self.assertEqual(seen["due"], "2027-10-16T23:57")
        self.assertNotIn("status", seen)                       # the submitted row was not ticked: still to be proposed
        again = self.sync(FakeClient(statuses={31031: "submitted"}))
        self.assertEqual(self.kinds(again).count("status"), 1)

    def test_numbers_must_agree_to_link(self):
        self.assessment("EC 605 L", "EC 605 L Lab 5", "2027-10-17T14:00", type="lab_report")      # Moodle's Lab 6 is due then
        its = self.items(self.sync())
        self.assertNotIn("assign:31029:link", its)
        add = its["assign:31029:add"]
        self.assertFalse(add["checked"])                                                         # the plain duplicate check still speaks up
        self.assertTrue(any("Already in Compass" in w for w in add["warnings"]))

    def test_a_close_title_a_few_hours_off_links_and_asks_about_the_date(self):
        a = self.assessment("SW 614", "SW 614 Problem Sheet 1", "2027-10-17T10:00")
        its = self.items(self.sync(FakeClient()))
        self.assertIn("assign:31031:link", its)
        change = its["assign:31031:change"]
        self.assertEqual(change["fields"]["target"]["id"], a["id"])
        self.assertEqual((change["fields"]["date"], change["fields"]["time"]), ("2027-10-16", "23:57"))
        self.assertFalse(change["checked"])
        self.assertIn("You may have set this date yourself.", change["warnings"])

    def test_a_far_away_date_does_not_link(self):
        self.assessment("SW 614", "SW 614 Problem Sheet 1", "2027-10-24T23:57")
        its = self.items(self.sync())
        self.assertNotIn("assign:31031:link", its)
        self.assertIn("assign:31031:add", its)

    def test_a_compass_assessment_links_to_only_one_moodle_item(self):
        self.assessment("EC 605", "EC 605 Assignment 2", "2027-10-10T23:59")
        fake = FakeClient()
        fake.add_assignment(EC, 70020, "Assignment 2 resubmission", 1823198340 + 3600)    # 10 Oct 23:59 + 1 h
        its = self.items(self.sync(fake))
        self.assertEqual(len([k for k in its if k.endswith(":link")]), 1)

    # ---- changes since the last look --------------------------------------------------------------
    def linked(self, statuses=None):
        """Link and fully catch up the SW 614 assignment, then return the assessment."""
        a = self.link_sw614()
        fake = FakeClient(statuses=statuses or {31031: "submitted"})
        self.apply(self.sync(fake))
        return a, fake

    def test_a_second_check_after_applying_everything_proposes_nothing(self):
        self.link_sw614()
        res = self.sync(FakeClient(statuses={31031: "submitted"}))
        self.apply(res)                                         # every row, including the unchecked ones
        again = self.sync(FakeClient(statuses={31031: "submitted"}))
        self.assertEqual(again["diff"]["rows"], [])
        self.assertIsNone(again["proposal_id"])
        self.assertEqual(again["diff"]["counts"]["all"], 0)

    def test_after_applying_only_the_checked_rows_only_the_rest_comes_back(self):
        res = self.sync()
        its = self.items(res)
        left = sorted(k for k, i in its.items() if not i["checked"])
        self.apply(res, only_checked=True)
        again = self.sync()
        self.assertEqual(sorted(r["key"] for r in again["diff"]["rows"]), left)

    def test_moodle_moves_a_due_date(self):
        a, _ = self.linked()
        fake = FakeClient(statuses={31031: "submitted"})
        fake.edit_assignments(lambda x, c: x.update(duedate=x["duedate"] + 3 * 86400) if x["id"] == 31031 else None)
        res = self.sync(fake)
        its = self.items(res)
        self.assertEqual(self.kinds(res), ["change"])
        row = its["assign:31031:change"]
        self.assertEqual((row["fields"]["date"], row["fields"]["time"]), ("2027-10-19", "23:57"))
        self.assertEqual(row["summary"], "SW 614 Problem Sheet 1: due Sat 16 Oct 23:57 to Tue 19 Oct 23:57")
        self.assertTrue(row["checked"])                         # you had not touched it
        self.apply(res)
        self.assertEqual(db.get_row(self.conn, "assessments", a["id"])["due"], "2027-10-19T23:57")
        self.assertEqual(self.sync(fake)["diff"]["rows"], [])

    def test_a_date_you_edited_is_left_alone_while_moodle_stays_put(self):
        a, fake = self.linked()
        self.update(a["id"], due="2027-10-18T09:00")
        self.assertEqual(self.sync(fake)["diff"]["rows"], [])

    def test_a_date_you_edited_is_offered_unchecked_when_moodle_moves_it_too(self):
        a, _ = self.linked()
        self.update(a["id"], due="2027-10-18T09:00")
        fake = FakeClient(statuses={31031: "submitted"})
        fake.edit_assignments(lambda x, c: x.update(duedate=x["duedate"] + 86400) if x["id"] == 31031 else None)
        row = self.items(self.sync(fake))["assign:31031:change"]
        self.assertFalse(row["checked"])
        self.assertIn("You changed this date yourself.", row["warnings"])

    def test_a_rename_on_moodle_is_proposed_and_a_hand_made_title_is_not_overwritten(self):
        a, _ = self.linked()
        fake = FakeClient(statuses={31031: "submitted"})
        fake.edit_assignments(lambda x, c: x.update(name="Problem Sheet 1 final") if x["id"] == 31031 else None)
        row = self.items(self.sync(fake))["assign:31031:change"]
        self.assertTrue(row["checked"])
        self.assertIn('renamed "SW 614 Problem Sheet 1" to "SW 614 Problem Sheet 1 final"', row["summary"])
        # now the title was edited by hand and Moodle renames it again
        self.update(a["id"], title="SW 614 A1 (mine)")
        fake.edit_assignments(lambda x, c: x.update(name="Problem Sheet 1 final v2") if x["id"] == 31031 else None)
        row = self.items(self.sync(fake))["assign:31031:change"]
        self.assertFalse(row["checked"])
        self.assertIn("You changed the title yourself.", row["warnings"])

    def test_a_hand_made_title_is_not_touched_when_moodle_did_not_rename(self):
        a, fake = self.linked()
        self.update(a["id"], title="SW 614 A1 (mine)")
        self.assertEqual(self.sync(fake)["diff"]["rows"], [])

    # ---- submitted and graded ---------------------------------------------------------------------
    def test_submitted_on_moodle_is_proposed_for_an_upcoming_item(self):
        a = self.assessment("SW 614", "SW 614 Problem Sheet 1", "2027-10-16T23:57")
        self.apply(self.sync(), keys=["assign:31031:link"])
        its = self.items(self.sync(FakeClient(statuses={31031: "submitted"})))
        self.assertEqual(its["assign:31031:status"]["fields"]["status"], "submitted")
        self.apply(self.sync(FakeClient(statuses={31031: "submitted"})), keys=["assign:31031:status"])
        row = db.get_row(self.conn, "assessments", a["id"])
        self.assertEqual(row["status"], "submitted")
        self.assertEqual(self.conn.execute("SELECT status FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0], "done")

    def test_nothing_is_proposed_when_compass_is_already_ahead_or_equal(self):
        for mine in ("submitted", "graded", "excused"):
            with self.subTest(mine=mine):
                self.setUp()
                self.link_sw614(status=mine)
                its = self.items(self.sync(FakeClient(statuses={31031: "submitted"})))
                self.assertNotIn("assign:31031:status", its)

    def test_submitted_on_moodle_but_missed_in_compass_is_offered_unchecked(self):
        self.link_sw614(status="missed")
        row = self.items(self.sync(FakeClient(statuses={31031: "submitted"})))["assign:31031:status"]
        self.assertFalse(row["checked"])
        self.assertIn("Compass has this as missed.", row["warnings"])

    def test_a_grade_is_proposed_with_score_and_maximum(self):
        a = self.link_sw614(status="submitted")
        res = self.sync(FakeClient(statuses={31031: "graded"}))
        row = self.items(res)["assign:31031:status"]
        self.assertEqual(row["summary"], "SW 614 Problem Sheet 1: graded 81/100")
        self.assertEqual(row["fields"]["status"], "graded")
        self.assertTrue(row["checked"])
        self.assertEqual(res["diff"]["counts"]["graded"], 1)
        self.apply(res, keys=["assign:31031:link", "assign:31031:status"])
        self.assertEqual({k: self.assessments()["SW 614 Problem Sheet 1"][k] for k in ("status", "score", "max_score")},
                         {"status": "graded", "score": 81.0, "max_score": 100.0})
        again = self.sync(FakeClient(statuses={31031: "graded"}))
        self.assertNotIn("assign:31031", {r["item"] for r in again["diff"]["rows"]})
        self.assertTrue(a["id"])

    def test_graded_with_the_same_numbers_is_nothing_new(self):
        self.link_sw614(status="graded", score=81, max_score=100)
        its = self.items(self.sync(FakeClient(statuses={31031: "graded"})))
        self.assertNotIn("assign:31031:status", its)

    def test_a_missing_maximum_is_filled_in(self):
        self.link_sw614(status="graded", score=81)
        row = self.items(self.sync(FakeClient(statuses={31031: "graded"})))["assign:31031:status"]
        self.assertEqual(row["fields"]["max_score"], 100.0)
        self.assertTrue(row["checked"])

    def test_a_different_grade_in_compass_is_flagged(self):
        self.link_sw614(status="graded", score=70, max_score=100)
        row = self.items(self.sync(FakeClient(statuses={31031: "graded"})))["assign:31031:status"]
        self.assertFalse(row["checked"])                         # first look: Compass has 70, Moodle says 81
        self.assertIn("Compass has 70/100 now.", row["warnings"])

    def test_a_grade_you_typed_stays_while_moodle_does_not_change(self):
        a = self.link_sw614(status="submitted")
        self.apply(self.sync(FakeClient(statuses={31031: "graded"})))
        self.update(a["id"], score=75)
        self.assertEqual(self.sync(FakeClient(statuses={31031: "graded"}))["diff"]["rows"], [])

    def test_a_regrade_on_moodle_is_proposed(self):
        self.link_sw614(status="submitted")
        self.apply(self.sync(FakeClient(statuses={31031: "graded"})))
        fake = FakeClient()          # a graded item is not asked about again; the gradebook is what shows a regrade
        fake.handlers["gradereport_user_get_grade_items"] = lambda p: {"usergrades": [{"courseid": p["courseid"], "gradeitems": (
            [{"itemtype": "mod", "itemmodule": "assign", "iteminstance": 31031, "graderaw": 80, "grademax": 100,
              "gradeishidden": False}] if p["courseid"] == SW614 else [])}]}
        row = self.items(self.sync(fake))["assign:31031:status"]
        self.assertNotIn(31031, [p["assignid"] for p in fake.calls_of("mod_assign_get_submission_status")])
        self.assertEqual(row["summary"], "SW 614 Problem Sheet 1: graded 80/100")
        self.assertTrue(row["checked"])                          # Compass still has what Moodle gave last time

    def test_moodle_never_takes_a_status_back(self):
        self.link_sw614(status="graded", score=60, max_score=100)
        its = self.items(self.sync(FakeClient(statuses={31031: "new"})))
        self.assertNotIn("assign:31031:status", its)

    # ---- items that vanished ----------------------------------------------------------------------------
    def test_an_item_gone_from_moodle_is_shown_never_deleted(self):
        a, _ = self.linked()
        fake = FakeClient()
        fake.drop_assignment(31031)
        res = self.sync(fake)
        self.assertEqual(res["diff"]["gone"], [])                # it is submitted: nothing to worry about
        self.update(a["id"], status="upcoming")
        res = self.sync(fake)
        self.assertEqual(res["diff"]["gone"], [{"key": "assign:31031", "title": "SW 614 Problem Sheet 1"}])
        self.assertEqual(db.get_row(self.conn, "assessments", a["id"])["title"], "SW 614 Problem Sheet 1")
        self.assertNotIn("delete", " ".join(r["op"] for r in res["diff"]["rows"]))

    def test_nothing_looks_gone_when_the_list_failed(self):
        a, _ = self.linked()
        self.update(a["id"], status="upcoming")
        fake = FakeClient()
        fake.drop_assignment(31031)
        fake.handlers["mod_assign_get_assignments"] = moodle.MoodleError("Moodle refused it.", "x", 502)
        res = self.sync(fake)
        self.assertEqual(res["diff"]["gone"], [])
        self.assertEqual(res["errors"][0]["what"], "assignments")

    # ---- course totals and attendance -----------------------------------------------------------------------
    def test_course_totals_start_unchecked_with_a_warning(self):
        res = self.sync()
        its = self.items(res)
        row = its["course:4105:total"]
        self.assertEqual(row["summary"], "SW 612: course total 72.45")
        self.assertFalse(row["checked"])
        self.assertIn("Moodle's total counts work that isn't graded yet, so it can look low.", row["warnings"])
        self.assertNotIn("course:4103:total", its)               # EC 605 + L has one total for two courses
        self.assertTrue(any("one total for both" in n for n in res["diff"]["notes"]))
        self.assertEqual(res["diff"]["counts"]["total"], 3)

    def test_a_total_that_matches_or_was_already_seen_is_not_proposed(self):
        with self.conn:
            self.conn.execute("UPDATE courses SET current_grade = 72.45 WHERE code = 'SW 612'")
        self.assertNotIn("course:4105:total", self.items(self.sync()))
        res = self.sync()
        self.apply(res, keys=["course:4106:total"])
        self.assertNotIn("course:4106:total", self.items(self.sync()))
        with self.conn:
            self.conn.execute("UPDATE courses SET current_grade = 50 WHERE code = 'SW 612 L'")
        self.assertNotIn("course:4106:total", self.items(self.sync()))      # Moodle did not change it: your number stays

    def test_attendance_is_not_synced_and_the_diff_says_so(self):
        res = self.sync()
        self.assertIn(ms.ATTENDANCE_NOTE, res["diff"]["notes"])
        self.assertEqual(ms.ATTENDANCE_NOTE, "Attendance isn't available through Moodle's app service; Compass keeps your own marks.")
        self.assertFalse([f for f in self.fake.functions() if "attendance" in f or f.startswith("local_")])
        self.assertFalse({r["op"] for r in res["diff"]["rows"]} & {"mark_attendance", "set_mode"})
        baselines = [c["absences_baseline"] for c in db.select_rows(self.conn, "courses")]
        self.apply(res)
        self.assertEqual([c["absences_baseline"] for c in db.select_rows(self.conn, "courses")], baselines)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

    def test_only_the_planned_kinds_of_change_are_ever_proposed(self):
        a = self.link_sw614()
        fake = FakeClient(statuses={31031: "graded"})
        fake.handlers["core_calendar_get_action_events_by_timesort"] = fixture("calendar_events")
        ops = {r["op"] for r in self.sync(fake)["diff"]["rows"]}
        self.assertLessEqual(ops, {"add_assessment", "link_moodle_item", "update_assessment", "set_course"})
        self.assertTrue(a["id"])

    def test_calendar_events_are_proposed_as_new_deadlines(self):
        fake = FakeClient()
        fake.handlers["core_calendar_get_action_events_by_timesort"] = fixture("calendar_events")
        its = self.items(self.sync(fake))
        row = its["event:900001:add"]
        self.assertEqual(row["fields"]["course_id"], self.cid("SW 610"))
        self.assertEqual(row["fields"]["title"], "SW 610 Project survey")


class SectionStatus:
    @staticmethod
    def closed():
        out = fixture("submission_status_new")
        out["lastattempt"].update(canedit=False, cansubmit=False)
        return out


# --------------------------------------------------------------------------
class ApplyAndUndoTests(SyncCase):
    def test_apply_creates_the_assessments_and_their_tasks_through_the_shared_log(self):
        res = self.sync(FakeClient(statuses={31031: "submitted", 31029: "new"}))
        applied = self.apply(res, only_checked=True)
        self.assertTrue(applied["undo_available"])
        log = self.conn.execute("SELECT kind, status, engine FROM assistant_log WHERE id = ?", (applied["log_id"],)).fetchone()
        self.assertEqual(tuple(log), ("moodle", "applied", "moodle"))
        titles = set(self.assessments())
        self.assertIn("EC 605 L Lab 6 Spectra", titles)
        self.assertIn("BHV 650 Demand Theory Midterm 1", titles)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks WHERE title = 'Finish: EC 605 L Lab 6 Spectra'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks WHERE assessment_id = ?",
                                           (self.assessments()["BHV 650 Demand Theory Midterm 1"]["id"],)).fetchone()[0], 0)
        self.assertEqual(self.moodle_item("assign:31029")["assessment_id"], self.assessments()["EC 605 L Lab 6 Spectra"]["id"])
        self.assertEqual(self.moodle_item("quiz:5101")["moodle_course_id"], BHV)

    def test_a_second_check_after_applying_every_row_proposes_nothing(self):
        self.link_sw614()
        res = self.sync(FakeClient(statuses={31031: "graded", 31029: "submitted"}))
        self.apply(res)
        again = self.sync(FakeClient(statuses={31031: "graded", 31029: "submitted"}))
        self.assertEqual(again["diff"]["rows"], [])
        self.assertIsNone(again["proposal_id"])

    def test_undo_removes_everything_the_apply_made(self):
        a = self.link_sw614()
        before_tasks = self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        res = self.sync(FakeClient(statuses={31031: "graded"}))
        applied = self.apply(res)
        undone = self.undo(applied["log_id"])
        self.assertEqual(undone["kept"], [])
        self.assertEqual(set(self.assessments()), {"SW 614 Problem Sheet 1"})
        row = db.get_row(self.conn, "assessments", a["id"])
        self.assertEqual((row["status"], row["score"], row["max_score"]), ("upcoming", None, None))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], before_tasks)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_items").fetchone()[0], 0)
        self.assertEqual([c["current_grade"] for c in db.select_rows(self.conn, "courses")], [None] * 9)
        self.assertEqual(self.conn.execute("SELECT status FROM assistant_log WHERE id = ?", (applied["log_id"],)).fetchone()[0], "undone")
        # and the next check proposes the same things again
        again = self.sync(FakeClient(statuses={31031: "graded"}))
        self.assertEqual(sorted(again["diff"]["counts"].items()), sorted(res["diff"]["counts"].items()))

    def test_undo_keeps_what_was_edited_after_the_apply(self):
        res = self.sync()
        applied = self.apply(res, keys=["assign:31029:add", "assign:31031:add"])
        lab6 = self.assessments()["EC 605 L Lab 6 Spectra"]
        self.update(lab6["id"], notes="started it")
        undone = self.undo(applied["log_id"])
        self.assertEqual(len(undone["undone"]), 1)
        self.assertEqual(len(undone["kept"]), 1)
        self.assertIn("EC 605 L Lab 6 Spectra was edited after this", undone["kept"][0]["reason"])
        self.assertIn("EC 605 L Lab 6 Spectra", self.assessments())
        self.assertIsNotNone(self.moodle_item("assign:31029"))             # still linked, because it still exists
        self.assertIsNone(self.moodle_item("assign:31031"))

    def test_apply_is_all_or_nothing(self):
        res = self.sync()
        with self.conn:
            self.conn.execute("UPDATE courses SET archived = 1 WHERE code = 'SW 614'")
        with self.assertRaises(db.ValidationError) as ctx:
            self.apply(res, keys=["assign:31029:add", "assign:31031:add"])
        self.assertIn("Nothing was changed", str(ctx.exception))
        self.assertEqual(self.assessments(), {})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_items").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT status FROM assistant_log WHERE id = ?", (res["proposal_id"],)).fetchone()[0], "pending")

    def test_a_proposal_can_only_be_applied_once(self):
        res = self.sync()
        self.apply(res, keys=["assign:31029:add"])
        with self.assertRaises(actions.Conflict):
            self.apply(res, keys=["assign:31031:add"])

    def test_a_new_check_replaces_the_pending_proposal(self):
        first = self.sync()
        second = self.sync()
        states = dict(self.conn.execute("SELECT id, status FROM assistant_log WHERE kind = 'moodle'").fetchall())
        self.assertEqual(states[first["proposal_id"]], "dismissed")
        self.assertEqual(states[second["proposal_id"]], "pending")

    def test_an_edit_in_the_preview_cannot_smuggle_in_a_different_item(self):
        res = self.sync()
        with self.conn:
            with self.assertRaises(db.ValidationError):
                actions.apply_proposal(self.conn, self.now, res["proposal_id"], [{"key": "assign:1:add", "checked": True}])

    def test_the_course_total_is_applied_and_undone_with_the_rest(self):
        res = self.sync()
        applied = self.apply(res, keys=["course:4105:total"])
        self.assertEqual(self.conn.execute("SELECT current_grade FROM courses WHERE code = 'SW 612'").fetchone()[0], 72.45)
        self.undo(applied["log_id"])
        self.assertIsNone(self.conn.execute("SELECT current_grade FROM courses WHERE code = 'SW 612'").fetchone()[0])


# --------------------------------------------------------------------------
class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = api.App(Path(self.tmp.name) / "compass.db", clock=lambda: NOW, backups_dir=Path(self.tmp.name) / "b")
        fixture_seed.startup(self.app, make_backup=False)
        self.app.sync_inline = True
        self.fake = FakeClient()
        self.app.moodle_client = lambda: self.fake
        self.conn = self.app.connect()
        self.addCleanup(self.conn.close)
        db.set_meta(self.conn, "moodle_auto_add", "0")      # these tests are about the proposal; test_moodleauto.py is about D14
        db.set_meta(self.conn, "moodle_hide_past", "0")  # the fixtures are mostly past (test_v3_postpone.py has it on)
        self.conn.commit()

    def run_sync(self):
        started = ms.start_sync(self.app, background=False)
        return started, ms.get_run(self.conn, NOW, started["run_id"])

    def test_a_check_runs_and_the_run_holds_the_diff(self):
        started, run = self.run_sync()
        self.assertTrue(started["started"])
        self.assertEqual(run["status"], "ok")
        self.assertEqual(run["progress"], "Done")
        self.assertEqual(run["errors"], [])
        self.assertEqual(run["proposal_status"], "pending")
        diff = run["diff"]
        self.assertEqual([g["id"] for g in diff["groups"]], ["new", "total"])
        self.assertEqual(diff["counts"]["new"], len(diff["groups"][0]["rows"]))
        first = diff["groups"][0]["rows"][0]
        self.assertEqual(set(first), {"key", "item", "kind", "op", "name", "course_code", "due", "summary", "warnings", "notes",
                                      "error", "checked", "fields"})
        self.assertIn(ms.ATTENDANCE_NOTE, diff["notes"])
        self.assertGreater(len(diff["mapping_needed"]), 0)
        self.assertGreater(len(self.fake.calls), 10)

    def test_a_check_that_is_running_is_joined_not_doubled(self):
        with self.conn:
            run_id, created = ms.start_run(self.conn, NOW)
        self.assertTrue(created)
        with self.conn:
            again, created = ms.start_run(self.conn, NOW)
        self.assertEqual((again, created), (run_id, False))
        started = ms.start_sync(self.app, background=False)
        self.assertEqual(started, {"run_id": run_id, "started": False})
        self.assertEqual(self.fake.calls, [])                  # nothing was fetched for the joined request

    def test_a_check_left_running_by_a_closed_compass_is_closed(self):
        with self.conn:
            run_id, _ = ms.start_run(self.conn, NOW)
            self.assertEqual(ms.close_stale_runs(self.conn, NOW), 0)
            self.assertEqual(ms.close_stale_runs(self.conn, NOW.replace(hour=15, minute=11)), 1)
        run = ms.get_run(self.conn, NOW, run_id)
        self.assertEqual(run["status"], "error")
        self.assertIn("closed before this check finished", run["errors"][0]["message"])
        with self.conn:
            new_id, created = ms.start_run(self.conn, NOW.replace(hour=15, minute=11))
        self.assertTrue(created)
        self.assertNotEqual(new_id, run_id)

    def test_only_the_last_thirty_runs_are_kept(self):
        for _ in range(35):
            with self.conn:
                run_id, _ = ms.start_run(self.conn, NOW)
                self.conn.execute("UPDATE moodle_runs SET status = 'ok' WHERE id = ?", (run_id,))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_runs").fetchone()[0], 30)

    def test_an_expired_key_makes_an_error_run_in_plain_words(self):
        self.fake.handlers["mod_assign_get_assignments"] = moodle.KeyExpired()
        _, run = self.run_sync()
        self.assertEqual(run["status"], "error")
        self.assertEqual(run["errors"][0]["message"], "Your Moodle key expired. Get a new one (2 min).")
        self.assertIsNone(run["diff"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments WHERE title LIKE '%Lab 6%'").fetchone()[0], 0)

    def test_no_network_makes_an_error_run(self):
        self.fake.handlers["core_webservice_get_site_info"] = moodle.Unreachable()
        _, run = self.run_sync()
        self.assertEqual(run["errors"][0]["message"], "Moodle didn't answer. Nothing was changed.")

    def test_an_unexpected_failure_is_a_calm_error_not_a_traceback(self):
        self.fake.handlers["mod_assign_get_assignments"] = lambda p: 1 / 0
        with self.assertLogs("compass.moodle", level="ERROR"):
            _, run = self.run_sync()
        self.assertEqual(run["status"], "error")
        self.assertIn("stopped unexpectedly", run["errors"][0]["message"])
        self.assertNotIn("Traceback", json.dumps(run))
        self.assertNotIn("division", json.dumps(run))

    def test_not_connected_is_an_error_run(self):
        self.app.moodle_client = None
        with mock.patch.object(moodle, "stored_token", return_value=None):
            _, run = self.run_sync()
        self.assertEqual(run["status"], "error")
        self.assertIn("isn't connected", run["errors"][0]["message"])

    def test_default_client_uses_the_stored_key_and_never_shows_it(self):
        with mock.patch.object(moodle, "stored_token", return_value="0123456789abcdef0123456789abcdef"):
            client = ms.default_client()
        self.assertIsInstance(client, moodle.Client)
        self.assertNotIn("0123456789abcdef", repr(client))

    def test_a_partial_failure_is_in_the_run_and_the_rest_of_the_diff_shows(self):
        self.fake.handlers["mod_quiz_get_quizzes_by_courses"] = moodle.MoodleError("Moodle refused it.", "x", 502)
        _, run = self.run_sync()
        self.assertEqual(run["status"], "ok")
        self.assertEqual(run["errors"], [{"function": "mod_quiz_get_quizzes_by_courses", "what": "quizzes", "message": "Moodle refused it."}])
        self.assertGreater(run["diff"]["counts"]["new"], 5)

    def test_apply_run_applies_the_ticked_rows_and_closes_the_proposal(self):
        started, run = self.run_sync()
        keys = [r["key"] for g in run["diff"]["groups"] for r in g["rows"] if r["checked"]]
        res = ms.apply_run(self.conn, NOW, started["run_id"], keys[:2])
        self.conn.commit()
        self.assertEqual(len(res["applied"]), 2)
        after = ms.get_run(self.conn, NOW, started["run_id"])
        self.assertEqual(after["proposal_status"], "applied")
        self.assertEqual(after["diff"]["groups"], [])
        self.assertEqual(after["diff"]["counts"], run["diff"]["counts"])

    def test_apply_run_is_checked(self):
        started, run = self.run_sync()
        with self.assertRaises(db.ValidationError):
            ms.apply_run(self.conn, NOW, started["run_id"], "all")
        with self.assertRaises(db.ValidationError):
            ms.apply_run(self.conn, NOW, started["run_id"], [])
        with self.assertRaises(db.ValidationError):
            ms.apply_run(self.conn, NOW, started["run_id"], ["nope"])
        with self.assertRaises(db.NotFound):
            ms.apply_run(self.conn, NOW, 4242, [])
        with self.assertRaises(db.NotFound):
            ms.get_run(self.conn, NOW, 4242)

    def test_an_empty_check_has_nothing_to_apply(self):
        self.run_sync()
        ms.apply_run(self.conn, NOW, 1, [r["key"] for r in ms.get_run(self.conn, NOW, 1)["diff"]["groups"][0]["rows"]])
        self.conn.commit()
        started, run = self.run_sync()                       # everything is applied now, only the unticked rows remain
        with self.conn:
            self.conn.execute("UPDATE assistant_log SET status = 'dismissed'")
        # a check where Moodle has nothing at all
        self.fake.handlers["mod_assign_get_assignments"] = {"courses": [], "warnings": []}
        self.fake.handlers["mod_quiz_get_quizzes_by_courses"] = {"quizzes": []}
        self.fake.handlers["gradereport_overview_get_course_grades"] = {"grades": []}
        started, run = self.run_sync()
        self.assertEqual(run["diff"]["groups"], [])
        self.assertIsNone(run["proposal_id"])
        with self.assertRaises(actions.Conflict):
            ms.apply_run(self.conn, NOW, started["run_id"], ["x"])

    def test_the_status_extras(self):
        extra = ms.status_extra(self.conn, NOW)
        self.assertEqual(extra, {"last_check": None, "last_apply": None, "pending": {}, "mapping_needed": False})
        started, run = self.run_sync()
        extra = ms.status_extra(self.conn, NOW)
        self.assertEqual(extra["last_check"], "2027-10-16T15:00")
        self.assertEqual(extra["pending"]["new"], run["diff"]["counts"]["new"])
        self.assertTrue(extra["mapping_needed"])
        ms.apply_run(self.conn, NOW, started["run_id"], [run["diff"]["groups"][0]["rows"][0]["key"]])
        self.conn.commit()
        extra = ms.status_extra(self.conn, NOW)
        self.assertEqual(extra["pending"], {})                # applied: nothing is waiting
        self.assertEqual(extra["last_apply"], "2027-10-16T15:00")
        for m in ms.mapping_needed(self.conn):
            with self.conn:
                ms.set_course_mapping(self.conn, NOW, m["moodle_id"], {"ignored": True})
        self.assertFalse(ms.status_extra(self.conn, NOW)["mapping_needed"])

    def test_a_real_background_check_finishes(self):
        import time
        self.app.sync_inline = False
        started = ms.start_sync(self.app, background=True)
        for _ in range(200):
            if ms.get_run(self.conn, NOW, started["run_id"])["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(ms.get_run(self.conn, NOW, started["run_id"])["status"], "ok")


# --------------------------------------------------------------------------
class FixtureTests(unittest.TestCase):
    """The committed fixtures are anonymised: they keep shapes and course ids, and nothing personal."""

    def files(self):
        return sorted(FIXTURES.glob("*.json"))

    def test_there_are_fixtures(self):
        names = {p.name for p in self.files()}
        for need in ("site_info.json", "assignments.json", "enrolled_courses.json", "submission_status_graded.json",
                     "quizzes.json", "grade_items_4110.json", "calendar_empty.json"):
            self.assertIn(need, names)

    def test_no_key_no_address_and_a_fake_person(self):
        for path in self.files():
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"\b[0-9a-f]{32}\b", text), f"{path.name}: looks like a key")
            self.assertIsNone(re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), f"{path.name}: has an e-mail address")
            self.assertNotIn("wstoken", text)
            self.assertNotIn("token=", text.lower())
            self.assertNotIn("privatetoken", text.lower())
            json.loads(text)
        info = fixture("site_info")
        self.assertEqual((info["fullname"], info["userid"]), ("Test Student", 4242))
        items = fixture("grade_items_4110")["usergrades"][0]
        self.assertEqual((items["userfullname"], items["userid"], items["useridnumber"]), ("Test Student", 4242, "202400000"))
        status = fixture("submission_status_graded")
        self.assertEqual(status["lastattempt"]["submission"]["userid"], 4242)
        self.assertEqual(fixture("quiz_attempts")["attempts"][0]["userid"], 4242)
        names = [f["filename"] for plugin in status["lastattempt"]["submission"]["plugins"]
                 for area in plugin.get("fileareas", []) for f in area["files"]]
        self.assertTrue(names and all(n.startswith("student_file") for n in names))
        self.assertEqual(fixture("assignments")["courses"][3]["assignments"][0]["intro"], "<p>Intro removed from this test fixture.</p>")

    def test_fixture_course_ids_match_the_mapping(self):
        self.assertEqual({c["id"] for c in fixture("enrolled_courses")["courses"]}, set(EXPECTED_MAPPING))

    def test_the_raw_probe_is_not_in_the_repository(self):
        root = FIXTURES.parent.parent.parent
        for name in ("index.json", "core_webservice_get_site_info.json", "mod_assign_get_assignments.json"):
            self.assertFalse(list(root.rglob(name)) and any("probe" in str(p).lower() for p in root.rglob(name)), name)

    def test_the_fixture_builder_renumbers_every_id_consistently(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("moodle_fixtures", root_of("tools") / "moodle_fixtures.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        real = {"a.json": {"courses": [{"id": 900, "assignments": [{"id": 70000, "cmid": 80000, "course": 900,
                                                                     "duedate": 1829103900}]}]},
                "b.json": [{"courseid": 500, "iteminstance": 70000}]}
        out = module.renumber(real, [900, 500])
        self.assertEqual(out["a.json"]["courses"][0],
                         {"id": 4102, "assignments": [{"id": 31001, "cmid": 31002, "course": 4102, "duedate": 1829103900}]})
        self.assertEqual(out["b.json"], [{"courseid": 4101, "iteminstance": 31001}])

    def test_the_fixture_builder_refuses_to_write_real_values(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("moodle_fixtures", root_of("tools") / "moodle_fixtures.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        secrets = ["Some Real Name", "7654"]
        self.assertEqual(module.leaks({"a.json": {"x": "hello"}}, secrets), [])
        self.assertTrue(module.leaks({"a.json": {"x": "some real name here"}}, secrets))
        self.assertTrue(module.leaks({"a.json": {"x": 7654}}, secrets))
        self.assertEqual(module.leaks({"a.json": {"x": 1829103900}}, secrets), [])          # a timestamp containing the digits
        self.assertTrue(module.leaks({"a.json": {"x": "0123456789abcdef0123456789abcdef"}}, []))
        self.assertTrue(module.leaks({"a.json": {"x": "me@example.com"}}, []))

    def test_the_fixture_builder_replaces_names_dates_and_grades(self):
        import importlib.util
        import random
        spec = importlib.util.spec_from_file_location("moodle_fixtures", root_of("tools") / "moodle_fixtures.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        stamp = 1700000000
        answers = {
            "core_webservice_get_site_info": {"sitename": "Orchid Academy", "siteurl": "https://orchid.example.org",
                                              "fullname": "Ada Byron", "firstname": "Ada", "lastname": "Byron",
                                              "username": "abyron", "userid": 778899},
            "core_course_get_enrolled_courses_by_timeline_classification": {"courses": [
                {"id": 500, "shortname": "ZZZ 900 L", "fullname": "Basket Weaving Lab", "startdate": stamp,
                 "coursecategory": "School of Baskets"}]},
            "mod_assign_get_assignments": {"courses": [{"id": 500, "shortname": "ZZZ 900 L", "fullname": "Basket Weaving Lab",
                "assignments": [{"id": 70000, "cmid": 80000, "course": 500, "duedate": stamp, "grade": 10,
                                 "name": "Lab willow knots submission - Monday section"}]}]},
            "mod_assign_get_submission_status": {
                "lastattempt": {"submission": {"assignment": 70000, "userid": 778899, "timecreated": stamp}},
                "feedback": {"grade": {"grade": "3.12500", "userid": 778899, "grader": 5}, "gradefordisplay": "3.13"}},
            "mod_quiz_get_quizzes_by_courses": {"quizzes": [{"id": 600, "course": 500, "name": "Willow Midterm", "sumgrades": 20}]},
            "mod_quiz_get_user_attempts": {"attempts": [{"id": 601, "quiz": 600, "sumgrades": 3.125, "timestart": stamp}]},
            "gradereport_user_get_grade_items": {"usergrades": [{"courseid": 500, "userfullname": "Ada Byron", "gradeitems": [
                {"id": 700, "itemname": "Willow Midterm", "itemmodule": "quiz", "iteminstance": 600, "graderaw": 3.125,
                 "gradeformatted": "3.13", "grademax": 100, "feedback": "Lovely willow", "rank": 3}]}]},
            "gradereport_overview_get_course_grades": {"grades": [{"courseid": 500, "grade": "3.13", "rawgrade": "3.12500"}]},
            "core_calendar_get_action_events_by_timesort": {"events": [{"name": "Willow fair"}]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in answers.items():
                (Path(tmp) / f"{name}.json").write_text(json.dumps(content), encoding="utf-8")
            files, secrets = module.build(Path(tmp), random.Random(1))
        text = json.dumps(files)
        for real in ("Willow", "willow", "Basket", "ZZZ", "Orchid", "orchid", "Byron", "3.12", "3.13", str(stamp)):
            self.assertNotIn(real, text)
        self.assertEqual(module.leaks(files, secrets), [])
        (a,) = files["assignments.json"]["courses"][0]["assignments"]
        self.assertEqual(a["name"], "Lab 1 submission - Monday section")
        self.assertEqual(files["assignments.json"]["courses"][0]["shortname"], "CRS 101 L")
        moved = a["duedate"] - stamp
        self.assertTrue(moved and moved % (7 * 86400) == 0)
        self.assertEqual(files["quiz_attempts.json"]["attempts"][0]["timestart"] - stamp, moved)
        self.assertEqual(files["quizzes.json"]["quizzes"][0]["name"], "Midterm 1")


def root_of(name):
    return Path(__file__).resolve().parent.parent / name


if __name__ == "__main__":
    unittest.main()
