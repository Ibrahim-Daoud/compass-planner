"""Exam news from announcements and pasted text (V3-DESIGN 4.1, 4.2, D15): the filter, the checks that decide between
"added as unconfirmed" and "proposal", seen-once, Undo, the Moodle forum read and the Today data.

The model is a function the tests pass in; nothing opens a socket and no real database is touched."""

import json
import unittest
from datetime import timedelta

from app import actions, announce, db, moodle
from tests.moodle_sync_support import NOW, FakeClient, course_id, new_database

POSTED = NOW - timedelta(hours=2)
QUOTE = "Quiz 3 is now on Monday 18 October at 1 pm."
TEXT = f"Hi all, {QUOTE} Have your university card with you."


def candidate(**over):
    base = {"course": "SW 612", "type": "quiz", "title": "Quiz 3", "date": "2027-10-18", "time": "13:00",
            "change": "new", "quote": QUOTE, "source": "model"}
    base.update(over)
    return base


def model(*cands):
    return lambda conn, msg, codes: {"ok": True, "candidates": list(cands), "model": "qwen3:8b"}


def no_model(conn, msg, codes):
    return {"ok": False, "reason": "down"}


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.sw612 = course_id(self.conn, "SW 612")
        self.n = 0

    def msg(self, **over):
        self.n += 1
        base = {"ref": f"forum:{self.n}:1", "kind": "announcement", "trusted": True, "course_ids": [self.sw612],
                "title": "Quiz 3", "sender": "Dr. Sam Taylor", "when": POSTED, "text": TEXT}
        base.update(over)
        return base

    def run_one(self, cand=None, **over):
        return announce.process(self.conn, NOW, self.msg(**over), extract=model(cand or candidate()))

    def rows(self, sql="SELECT * FROM assessments"):
        return [dict(r) for r in self.conn.execute(sql)]


class CourseForTests(unittest.TestCase):
    def test_lab_text_does_not_vouch_for_the_lecture_when_the_lab_is_its_own_course(self):
        courses = [{"id": 1, "code": "SW 614"}, {"id": 2, "code": "SW 614 L"}, {"id": 3, "code": "CS 101"}]
        course, problem = announce._course_for({"course": "SW 614"}, courses, [], "SW 614 Lab exam on Monday")
        self.assertEqual((course["id"], problem), (1, "SW 614 is not written in the message"))
        course, problem = announce._course_for({"course": "CS 101"}, courses, [], "CS 101 Lab exam on Monday")
        self.assertEqual((course["id"], problem), (3, None))          # no lab course: the lab is part of CS 101


class TextTests(unittest.TestCase):
    def test_html_becomes_plain_lines(self):
        self.assertEqual(announce.strip_html("<p>Quiz&nbsp;3 on <b>Monday</b></p><p>Bring ID</p><script>x()</script>"),
                         "Quiz 3 on Monday\nBring ID")

    def test_the_keyword_filter_is_pinned(self):
        for word in ("exam", "Quiz", "quizzes", "midterm", "final", "test", "deadline", "due", "moved", "postponed",
                     "rescheduled", "cancelled", "canceled"):
            self.assertTrue(announce.relevant(f"The {word} is here"), word)
        self.assertFalse(announce.relevant("Welcome back, slides are on Moodle", "Week 7"))

    def test_a_quote_must_be_in_the_message_word_for_word(self):
        self.assertTrue(announce.quote_in(QUOTE, TEXT))
        self.assertTrue(announce.quote_in("quiz 3 is now on monday 18 october at 1 pm", TEXT.replace(" ", "  ")))
        self.assertFalse(announce.quote_in("Quiz 3 is on Tuesday 19 October", TEXT))
        self.assertFalse(announce.quote_in("", TEXT))


class VerifiedTests(Case):
    def test_a_verified_exam_is_added_unconfirmed_with_its_quote_and_a_notification(self):
        res = self.run_one()
        self.assertEqual(res["status"], "done")
        (a,) = self.rows()
        self.assertEqual((a["confirmed"], a["due"], a["type"], a["source_note"]), (0, "2027-10-18T13:00", "quiz", QUOTE))
        self.assertIn("Quiz 3", a["title"])
        (note,) = self.rows("SELECT * FROM notifications WHERE kind = 'exam_added'")
        self.assertIn("New quiz found", note["title"])
        self.assertIn(QUOTE, note["body"])
        (log,) = self.rows("SELECT * FROM assistant_log WHERE engine = 'inbound-auto'")
        self.assertEqual((log["status"], log["kind"]), ("applied", "announcement"))
        self.assertEqual(res["added"][0]["assessment_id"], a["id"])

    def test_the_same_post_is_never_read_twice(self):
        msg = self.msg()
        announce.process(self.conn, NOW, msg, extract=model(candidate()))
        again = announce.process(self.conn, NOW, msg, extract=model(candidate()))
        self.assertEqual(again["status"], "seen")
        self.assertEqual(len(self.rows()), 1)

    def test_an_edited_post_is_read_again(self):
        announce.process(self.conn, NOW, self.msg(ref="forum:9:1"), extract=no_model)
        res = announce.process(self.conn, NOW, self.msg(ref="forum:9:2"), extract=model(candidate()))
        self.assertNotEqual(res["status"], "seen")

    def test_undo_takes_it_out_and_it_does_not_come_back(self):
        msg = self.msg()
        res = announce.process(self.conn, NOW, msg, extract=model(candidate()))
        actions.undo_log(self.conn, NOW, res["added"][0]["log_id"])
        self.assertEqual(self.rows(), [])
        self.assertEqual(announce.process(self.conn, NOW, msg, extract=model(candidate()))["status"], "seen")

    def test_only_exam_kinds_are_added_by_themselves(self):
        res = self.run_one(candidate(type="other", title="Assignment 2"))
        self.assertIsNotNone(res["proposal_id"])
        self.assertEqual(self.rows(), [])

    def test_the_automatic_adds_are_capped_per_run(self):
        left = [0]
        res = announce.process(self.conn, NOW, self.msg(), extract=model(candidate()), auto_left=left)
        self.assertEqual(res["added"], [])
        self.assertIsNotNone(res["proposal_id"])


class ProposalTests(Case):
    def assert_proposed(self, res, why):
        self.assertEqual(self.rows(), [], "nothing is added")
        self.assertEqual(res["status"], "done")
        self.assertIsNotNone(res["proposal_id"])
        self.assertTrue(any(why in r for r in res["reasons"]), res["reasons"])
        view = announce.proposal_view(self.conn, NOW, res["proposal_id"])
        self.assertTrue(view["items"] and not any(r["checked"] for r in view["items"]))
        self.assertEqual(view["source"]["kind"], "announcement")
        return view

    def test_a_date_the_quote_does_not_say_is_only_proposed(self):
        res = self.run_one(candidate(date="2027-10-19"))
        view = self.assert_proposed(res, "the model said 2027-10-19")
        self.assertEqual(view["items"][0]["fields"]["date"], "2027-10-18")      # the code's reading of the quote
        self.assertTrue(any("19" in n for n in view["items"][0]["notes"]))

    def test_a_weekday_beside_a_later_date_is_only_a_check(self):
        quote = "The SW 612 midterm is moved to Tuesday 26 October."
        res = self.run_one(candidate(type="midterm", title="Midterm", date="2027-10-26", time="", quote=quote), text=quote)
        self.assertEqual(len(res["added"]), 1)                                   # Tuesday 26 Oct is a Tuesday: verified
        self.assertEqual(self.rows()[0]["due"], "2027-10-26T23:59")

    def test_a_weekday_that_disagrees_with_the_date_is_not_trusted(self):
        quote = "Quiz 3 is on Monday 19 October."
        res = self.run_one(candidate(date="2027-10-19", quote=quote), text=quote)
        self.assert_proposed(res, "exactly one date")

    def test_a_quote_that_is_not_in_the_message(self):
        res = self.run_one(candidate(quote="Quiz 3 is now on Monday 18 October at 2 pm."))
        self.assert_proposed(res, "isn't in the message")

    def test_an_untrusted_sender(self):
        res = self.run_one(trusted=False)
        self.assert_proposed(res, "can't be verified")

    def test_a_date_in_the_past(self):
        quote = "Quiz 3 was on 11 October 2027."
        res = self.run_one(candidate(date="2027-10-11", quote=quote), text=quote)
        self.assertEqual(self.rows(), [])
        self.assertEqual((res["status"], res["proposal_id"]), ("past", None))     # a day gone by asks nothing (18 Oct)

    def test_after_the_end_of_term(self):
        quote = "Final exam is on 19 December 2027."
        res = self.run_one(candidate(type="final", title="Final", date="2027-12-19", quote=quote), text=quote)
        self.assertEqual(self.rows(), [])
        self.assertIsNotNone(res["proposal_id"])

    def test_a_course_the_post_is_not_about(self):
        res = self.run_one(candidate(course="SW 614"))
        self.assert_proposed(res, "is not a course")

    def test_an_unknown_course(self):
        res = self.run_one(candidate(course="CS 999"))
        self.assertEqual(self.rows(), [])
        self.assertIsNotNone(res["proposal_id"])

    def test_the_parser_adds_too_when_every_check_passes(self):
        """D18: the 'parser can't auto-add' condition is gone."""
        res = announce.process(self.conn, NOW, self.msg(), extract=no_model)
        self.assertIsNone(res["proposal_id"])
        (a,) = self.rows()
        self.assertEqual((a["due"], a["confirmed"], a["type"]), ("2027-10-18T13:00", 0, "quiz"))

    def test_the_parser_with_a_relative_date_only_proposes(self):
        text = "Quiz 3 will be next Monday at 1 pm."
        res = announce.process(self.conn, NOW, self.msg(text=text), extract=no_model)
        self.assertEqual(self.rows(), [])
        self.assertIsNotNone(res["proposal_id"])
        view = announce.proposal_view(self.conn, NOW, res["proposal_id"])
        self.assertEqual((view["items"][0]["fields"]["date"], view["engine"]), ("2027-10-18", "parser"))

    def test_a_cancellation_is_a_note_not_a_change(self):
        quote = "Quiz 3 on Monday 18 October is cancelled."
        res = self.run_one(candidate(change="cancelled", quote=quote), text=quote)
        self.assertIsNone(res["proposal_id"])
        self.assertEqual(self.rows(), [])
        self.assertEqual(len(self.rows("SELECT * FROM notifications WHERE kind = 'inbound_note'")), 1)

    def test_a_proposal_can_be_applied_and_then_is_a_normal_confirmed_item(self):
        res = self.run_one(trusted=False)
        actions.apply_proposal(self.conn, NOW, res["proposal_id"], [{"key": "1", "checked": True}])
        (a,) = self.rows()
        self.assertEqual(a["confirmed"], 1)


class ExistingTests(Case):
    def add(self, **over):
        body = {"course_id": self.sw612, "type": "quiz", "title": "SW 612 Quiz 3", "due": "2027-10-18T13:00"}
        body.update(over)
        return db.insert_row(self.conn, "assessments", body, NOW)

    def test_what_moodle_already_has_on_that_date_is_left_alone(self):
        self.add()
        res = self.run_one()
        self.assertEqual(res["status"], "known")
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows("SELECT * FROM notifications WHERE kind = 'exam_added'"), [])

    def test_a_moved_date_is_a_proposal_to_change_the_existing_one(self):
        a = self.add(due="2027-10-25T13:00")
        res = self.run_one()
        self.assertEqual(self.rows()[0]["due"], "2027-10-25T13:00")
        view = announce.proposal_view(self.conn, NOW, res["proposal_id"])
        (row,) = view["items"]
        self.assertEqual(row["op"], "update_assessment")
        self.assertEqual(row["fields"]["target"], {"source": "assessment", "id": a["id"]})
        self.assertFalse(row["checked"])

    def test_a_different_numbered_quiz_is_not_the_same_item(self):
        self.add(title="SW 612 Quiz 2", due="2027-10-25T13:00")
        res = self.run_one()
        self.assertEqual(len(res["added"]), 1)


class PasteTests(Case):
    def test_a_long_text_is_a_paste(self):
        self.assertFalse(announce.is_paste("short"))
        self.assertTrue(announce.is_paste("word " * 120))

    def test_pasted_text_gives_unchecked_rows_and_adds_nothing(self):
        out = announce.interpret_paste(self.conn, NOW, TEXT + " " + "x" * 600, extract=model(candidate()))
        self.assertEqual(self.rows(), [])
        self.assertEqual(out["source"]["title"], "Pasted text")
        self.assertTrue(out["can_apply"])
        self.assertFalse(out["items"][0]["checked"])
        self.assertEqual(out["items"][0]["said"], QUOTE)

    def test_pasted_text_with_nothing_in_it_says_so(self):
        out = announce.interpret_paste(self.conn, NOW, "Hello everyone. " * 60, extract=model())
        self.assertFalse(out["can_apply"])
        self.assertIn("no exam", out["reply"])

    def test_the_limit(self):
        with self.assertRaises(db.ValidationError):
            announce.clean_paste("a" * 4001)


class ForumTests(Case):
    def setUp(self):
        super().setUp()
        with self.conn:
            self.conn.execute("INSERT INTO moodle_courses (moodle_id, shortname, fullname, course_ids, ignored, confirmed, "
                              "updated_at) VALUES (4105, 'SW612', 'Hydraulics', ?, 0, 1, '2027-10-16T09:00')",
                              (json.dumps([self.sw612]),))
        self.client = FakeClient()
        stamp = int(POSTED.timestamp())
        self.posts = [
            {"discussion": 501, "name": "Quiz 3", "subject": "Quiz 3", "timemodified": stamp,
             "message": f"<p>{TEXT}</p>", "userfullname": "Sam Taylor"},
            {"discussion": 502, "name": "Welcome", "subject": "Welcome", "timemodified": stamp,
             "message": "<p>Slides are on Moodle.</p>", "userfullname": "Sam Taylor"},
            {"discussion": 503, "name": "Old", "subject": "Old quiz", "timemodified": stamp - 40 * 86400,
             "message": f"<p>{TEXT}</p>", "userfullname": "Sam Taylor"}]
        self.client.handlers["mod_forum_get_forums_by_courses"] = [
            {"id": 7, "course": 4105, "type": "news", "name": "Announcements"},
            {"id": 8, "course": 4105, "type": "general", "name": "Chat"}]
        self.client.handlers["mod_forum_get_forum_discussions"] = lambda p: {"discussions": self.posts}

    def test_posts_become_adds_and_the_rest_is_skipped(self):
        out = announce.moodle_posts(self.conn, self.client, NOW, extract=model(candidate()))
        self.assertEqual(out["posts"], 2)                       # the 40-day-old post is not read
        self.assertEqual(len(out["added"]), 1)
        self.assertEqual(self.client.calls_of("mod_forum_get_forum_discussions")[0]["forumid"], 7)   # only "news"
        (a,) = self.rows()
        self.assertEqual(a["confirmed"], 0)
        again = announce.moodle_posts(self.conn, self.client, NOW, extract=model(candidate()))
        self.assertEqual(again["added"], [])
        self.assertEqual(len(self.rows()), 1)

    def test_an_error_is_reported_not_raised(self):
        self.client.handlers["mod_forum_get_forums_by_courses"] = moodle.Unreachable()
        out = announce.moodle_posts(self.conn, self.client, NOW)
        self.assertEqual(out["posts"], 0)
        self.assertTrue(out["errors"])

    def test_nothing_is_read_when_no_course_is_followed(self):
        with self.conn:
            self.conn.execute("DELETE FROM moodle_courses")
        self.assertEqual(announce.moodle_posts(self.conn, self.client, NOW)["posts"], 0)
        self.assertEqual(self.client.calls, [])


class InboundTests(Case):
    def test_today_data(self):
        self.run_one()
        self.run_one(trusted=False, cand=candidate(date="2027-10-19", quote="Quiz 3 is on Tuesday 19 October."),
                     text="Quiz 3 is on Tuesday 19 October.")
        data = announce.inbound(self.conn, NOW)
        (u,) = data["unconfirmed"]
        self.assertEqual((u["course_code"], u["quote"], u["source"]), ("SW 612", QUOTE, "announcement"))
        self.assertIsNotNone(u["log_id"])
        (p,) = data["proposals"]
        self.assertEqual((p["kind"], p["count"]), ("announcement", 1))


if __name__ == "__main__":
    unittest.main()
