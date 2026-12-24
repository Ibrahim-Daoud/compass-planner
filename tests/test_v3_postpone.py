"""Exam news (D18 follow-up): past dates are not asked about, postponements are understood.

Old messages must not fill Today with dates that have passed, "postponed until further notice" and "will not proceed
this Sunday" are not new exams, "Oct19th" and "next week" must be read correctly, and posts in a lab forum
("SW 612 Midterm Lab Exam" in SW 612 L) belong to the lab course."""

import json
import unittest
from datetime import datetime, timedelta

from app import actions, announce, db, when
from tests.moodle_sync_support import NOW, course_id, new_database
from tests.test_announce import POSTED, candidate, model

MOVED = "Quiz 3 has been postponed to Monday 25 October at 1 pm."


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.sw612 = course_id(self.conn, "SW 612")
        self.n = 0

    def msg(self, text, **over):
        self.n += 1
        base = {"ref": f"forum:{self.n}:1", "kind": "announcement", "trusted": True, "course_ids": [self.sw612],
                "title": "Quiz 3", "sender": "Dr. Sam Taylor", "when": POSTED, "text": text}
        base.update(over)
        return base

    def quiz(self, due="2027-10-18T13:00", **over):
        body = {"course_id": self.sw612, "type": "quiz", "title": "SW 612 Quiz 3", "due": due}
        body.update(over)
        a = db.insert_row(self.conn, "assessments", body, NOW)
        self.conn.commit()
        return a

    def run_one(self, text, cand, **over):
        return announce.process(self.conn, NOW, self.msg(text, **over), extract=model(cand))

    def assessment(self, ident):
        return db.get_row(self.conn, "assessments", ident)

    def pending(self):
        return self.conn.execute("SELECT COUNT(*) FROM assistant_log WHERE status = 'pending'").fetchone()[0]


class PastDates(Base):
    def test_a_message_about_a_date_that_has_passed_asks_nothing(self):
        quote = "Quiz 3 will take place on Thursday 14 October at 1 pm."
        res = self.run_one(quote, candidate(date="2027-10-14", quote=quote))
        self.assertIsNone(res["proposal_id"])
        self.assertEqual(self.pending(), 0)
        self.assertEqual(announce.process(self.conn, NOW, self.msg(quote, ref="forum:1:1"),
                                          extract=model(candidate()))["status"], "seen")

    def test_today_hides_proposals_and_unconfirmed_exams_whose_dates_have_passed(self):
        quote = "Quiz 4 is on Tuesday 19 October."
        self.run_one(quote, candidate(title="Quiz 4", date="2027-10-19", quote=quote), trusted=False)
        later = datetime(2027, 10, 20, 9, 0)
        self.assertEqual(announce.inbound(self.conn, NOW)["proposals"][0]["count"], 1)
        self.assertEqual(announce.inbound(self.conn, later)["proposals"], [])
        self.run_one("Dear all, Quiz 3 is now on Monday 18 October at 1 pm.", candidate())
        self.assertEqual(len(announce.inbound(self.conn, NOW)["unconfirmed"]), 1)
        self.assertEqual(announce.inbound(self.conn, later)["unconfirmed"], [])

    def test_the_daily_read_closes_proposals_that_are_all_in_the_past(self):
        quote = "Quiz 4 is on Tuesday 19 October."
        res = self.run_one(quote, candidate(title="Quiz 4", date="2027-10-19", quote=quote), trusted=False)
        self.assertEqual(announce.dismiss_past(self.conn, datetime(2027, 10, 20, 9, 0)), 1)
        status = self.conn.execute("SELECT status FROM assistant_log WHERE id = ?", (res["proposal_id"],)).fetchone()[0]
        self.assertEqual(status, "dismissed")


class Moves(Base):
    def test_a_verified_move_from_a_teacher_moves_the_exam_and_ends_confirmed_with_one_undo(self):
        a = self.quiz()
        res = self.run_one(f"Dear students, {MOVED}", candidate(date="2027-10-25", change="moved", quote=MOVED))
        after = self.assessment(a["id"])
        self.assertEqual((after["due"], after["confirmed"], after["source_note"]),
                         ("2027-10-25T13:00", 1, f"Moved (16 Oct): '{MOVED}'"))
        self.assertIsNone(res["proposal_id"])
        self.assertEqual(announce.inbound(self.conn, NOW)["unconfirmed"], [])      # nothing to confirm ...
        (u,) = announce.inbound(self.conn, NOW)["recent"]                          # ... but Undo stays within reach
        self.assertEqual((u["assessment_id"], u["change"]), (a["id"], "moved"))
        note = self.conn.execute("SELECT title, body FROM notifications WHERE kind = 'exam_moved'").fetchone()
        self.assertIn("moved", note["title"])
        actions.undo_log(self.conn, NOW, u["log_id"])
        back = self.assessment(a["id"])
        self.assertEqual((back["due"], back["confirmed"]), ("2027-10-18T13:00", 1))

    def test_postponed_words_count_as_a_move_whatever_the_model_said(self):
        a = self.quiz()
        self.run_one(f"Dear students, {MOVED}", candidate(date="2027-10-25", change="new", quote=MOVED))
        self.assertEqual(self.assessment(a["id"])["due"], "2027-10-25T13:00")

    def test_a_written_together_date_is_read(self):
        a = self.quiz()
        quote = "Quiz 3 is rescheduled for Monday Oct25th at 1 pm."
        self.run_one(quote, candidate(date="2027-10-25", change="moved", quote=quote))
        self.assertEqual(self.assessment(a["id"])["due"], "2027-10-25T13:00")

    def test_a_move_from_someone_who_cannot_be_verified_is_still_a_proposal(self):
        a = self.quiz()
        res = self.run_one(MOVED, candidate(date="2027-10-25", change="moved", quote=MOVED), trusted=False)
        self.assertEqual(self.assessment(a["id"])["due"], "2027-10-18T13:00")
        self.assertIsNotNone(res["proposal_id"])

    def test_a_move_of_something_compass_does_not_have_adds_it(self):
        res = self.run_one(MOVED, candidate(date="2027-10-25", change="moved", quote=MOVED))
        (added,) = res["added"]
        self.assertEqual(added["due"], "2027-10-25T13:00")


class PostponedWithoutADate(Base):
    def check_flagged(self, a, quote, res):
        after = self.assessment(a["id"])
        self.assertEqual((after["due"], after["confirmed"], after["postponed"], after["source_note"]),
                         (a["due"], 0, 1, f"Postponed (16 Oct): '{quote}'"))
        self.assertIsNone(res["proposal_id"])
        self.assertEqual(self.pending(), 0)
        self.assertEqual(len(self.conn.execute("SELECT id FROM assessments").fetchall()), 1, "nothing is added")
        (u,) = announce.inbound(self.conn, NOW)["unconfirmed"]
        self.assertEqual(u["change"], "postponed")

    def test_until_further_notice_marks_the_exam_unconfirmed(self):
        a = self.quiz()
        quote = "Quiz 3 has been postponed until further notice."
        for date in ("2027-10-18", ""):                         # the model gives the old date, or none
            with self.subTest(date=date):
                self.conn.execute("UPDATE assessments SET confirmed = 1, source_note = ''")
                self.conn.execute("DELETE FROM assistant_log")
                self.conn.commit()
                res = self.run_one(quote, candidate(date=date, change="moved", quote=quote, time=""))
                self.check_flagged(a, quote, res)

    def test_will_not_proceed_on_a_date_is_not_an_exam_on_that_date(self):
        a = self.quiz()
        quote = "Quiz 3 will not proceed this Monday, October 18, 2027."
        res = self.run_one(quote, candidate(date="2027-10-18", change="new", quote=quote, time=""))
        self.check_flagged(a, quote, res)

    def test_next_week_is_not_a_date(self):
        a = self.quiz()
        quote = "Quiz 3 has been postponed to next week."
        res = self.run_one(quote, candidate(date="2027-10-24", change="moved", quote=quote, time=""))
        self.check_flagged(a, quote, res)


class LabForums(Base):
    def test_a_post_in_the_lab_forum_naming_the_course_code_is_the_lab(self):
        lab = course_id(self.conn, "SW 612 L")
        quote = "Our SW 612 Midterm Lab Exam is set for Tuesday, October 19, 2027, from 3:00 - 4:30 PM."
        res = self.run_one(quote, candidate(course="SW 612", type="exam", title="Midterm Lab Exam", date="2027-10-19",
                                            time="15:00", quote=quote), course_ids=[lab])
        (added,) = res["added"]
        self.assertEqual(self.assessment(added["assessment_id"])["course_id"], lab)


class WhenReadsDatesWrittenTogether(unittest.TestCase):
    def test_oct19th(self):
        found = when.parse_phrase("moved to Tuesday Oct19th in the usual slot.", datetime(2027, 10, 11, 13, 52),
                                  db.get_settings(new_database()))
        self.assertIn("2027-10-19", [d["date"] for d in found["dates"]])
        self.assertNotIn("2027-10-12", [d["date"] for d in announce._one_day(found["dates"])])


if __name__ == "__main__":
    unittest.main()


class MoodleReviewLeavesOutPastItems(unittest.TestCase):
    """The Moodle review must not ask about old lab reports or a graded midterm, at any check."""

    def setUp(self):
        from app import moodlesync
        from tests.moodle_sync_support import FakeClient
        self.ms = moodlesync
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        with self.conn:
            self.conn.execute("DELETE FROM meta WHERE key = 'moodle_hide_past'")      # the default: on
        self.fake = FakeClient()

    def test_it_is_on_by_default(self):
        self.assertTrue(self.ms.hide_past(self.conn))

    def test_no_new_item_whose_date_has_passed_is_proposed(self):
        res = self.ms.sync_once(self.conn, self.fake, NOW)
        stamp = NOW.strftime("%Y-%m-%dT%H:%M")
        rows = res["diff"]["rows"]
        self.assertTrue(rows, "the fixtures still have items ahead")
        self.assertEqual([r["key"] for r in rows if r["kind"] == "add" and r["due"] < stamp], [])
        if res["proposal_id"]:
            items = actions.proposal_items(self.conn, NOW, res["proposal_id"])
            self.assertTrue(all((i["fields"].get("date") or "9") >= stamp[:10] for i in items if i["op"] == "add_assessment"))

    def test_the_past_items_count_as_history(self):
        on = self.ms.sync_once(self.conn, self.fake, NOW)["diff"]["history"]
        conn = new_database()                                                           # switched off
        self.addCleanup(conn.close)
        off = self.ms.sync_once(conn, self.fake, NOW)["diff"]["history"]
        self.assertGreater(on, off)
