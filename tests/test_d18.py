"""D18: exam news that acts by itself. Made-up announcement sentences are the fixtures:
an explicit date read by the simple parser, "postponed to next week", the reminder with the new date, "Tuesday 26th",
a midterm pushed twice, one Moodle course for a lecture and its lab, and Ollama that was not running.

Nothing here opens a socket, starts a process or touches ~/.compass: the model is a function, Outlook a fake runner,
Moodle the fixtures, and the Ollama starter takes a fake ``popen``, ``exists``, clock and sleep."""

import contextlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import actions, announce, api, assistant, db, engine, moodledaily, ollama, outlookmail, when
from tests.moodle_sync_support import FakeClient, course_id, new_database
from tests.test_moodledaily import DailyCase
from tests.test_outlookmail import FakeRun, mail

NOW = datetime(2027, 10, 23, 10, 0)            # a Saturday
H = timedelta(hours=1)


def no_model(conn, msg, codes):
    return {"ok": False, "reason": "down"}


def model(*cands):
    return lambda conn, msg, codes: {"ok": True, "candidates": list(cands), "model": "qwen3:8b"}


class Case(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.ids = {code: course_id(self.conn, code) for code in
                    ("EC 605", "EC 605 L", "SW 614", "SW 614 L", "SW 610", "SW 612", "ENG 602")}
        db.write_setting(self.conn, "trusted_email_domains", ["example.edu"])
        self.conn.commit()
        self.n = 0

    def msg(self, text, courses, when_, **over):
        self.n += 1
        base = {"ref": f"forum:{self.n}:1", "kind": "announcement", "trusted": True,
                "course_ids": [self.ids[c] for c in courses], "title": "News", "sender": "A Teacher",
                "when": when_, "text": text}
        base.update(over)
        return base

    def process(self, text, courses, when_, extract=no_model, now=NOW, **over):
        return announce.process(self.conn, now, self.msg(text, courses, when_, **over), extract=extract)

    def exam(self, code, etype, title, due, **over):
        body = {"course_id": self.ids[code], "type": etype, "title": title, "due": due}
        body.update(over)
        row = db.insert_row(self.conn, "assessments", body, NOW)
        self.conn.commit()
        return row

    def row(self, ident):
        return db.get_row(self.conn, "assessments", ident)

    def rows(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM assessments ORDER BY id")]

    def notes(self, kind):
        return [dict(r) for r in self.conn.execute("SELECT * FROM notifications WHERE kind = ?", (kind,))]

    def past_due(self, now=NOW):
        return [p["assessment_id"] for p in engine.past_due_assessments(now, db.load_data(self.conn))]


# --------------------------------------------------------------------------
class ExplicitDate(Case):
    EC = "EC 605: the first midterm exam is set for Wednesday, October 27, 2027, from 11:00 AM to 12:30 PM."

    def test_the_simple_parser_adds_an_explicit_date_with_a_notification_and_undo(self):
        res = self.process(self.EC, ["EC 605", "EC 605 L"], datetime(2027, 10, 20, 9, 0))
        (added,) = res["added"]
        (a,) = self.rows()
        self.assertEqual((a["course_id"], a["type"], a["due"], a["confirmed"]),
                         (self.ids["EC 605"], "midterm", "2027-10-27T11:00", 0))
        (note,) = self.notes("exam_added")
        self.assertIn("EC 605 Midterm 1", note["title"])
        self.assertIn("Wed 27 Oct 11:00", note["body"])
        actions.undo_log(self.conn, NOW, added["log_id"])
        self.assertEqual(self.rows(), [])

    def test_the_model_path_applies_the_same_way(self):
        cand = {"course": "EC 605", "type": "midterm", "title": "Midterm 1", "date": "2027-10-27", "time": "11:00",
                "change": "new", "quote": self.EC, "source": "model"}
        res = self.process(self.EC, ["EC 605", "EC 605 L"], datetime(2027, 10, 20, 9, 0), extract=model(cand))
        self.assertEqual(len(res["added"]), 1)

    def test_an_untrusted_sender_with_an_explicit_date_is_only_a_proposal(self):
        res = self.process(self.EC, ["EC 605"], datetime(2027, 10, 20, 9, 0), trusted=False)
        self.assertEqual(self.rows(), [])
        self.assertIsNotNone(res["proposal_id"])

    def test_a_date_after_the_end_of_term_is_not_applied(self):
        text = "EC 605: the final exam is set for Tuesday, December 28, 2027, from 11:00 AM to 12:30 PM."
        res = self.process(text, ["EC 605"], datetime(2027, 10, 20, 9, 0))
        self.assertEqual(self.rows(), [])
        self.assertIsNotNone(res["proposal_id"])
        view = announce.proposal_view(self.conn, NOW, res["proposal_id"])
        self.assertTrue(any("end of term" in n for n in view["items"][0]["notes"]))

    def test_a_date_that_has_passed_is_not_applied_and_asks_nothing(self):
        text = "We held EC 605 Quiz 2 on Monday, October 18, 2027, from 11:00 AM to 2:00 PM."
        res = self.process(text, ["EC 605"], datetime(2027, 10, 18, 15, 0))
        self.assertEqual((self.rows(), res["status"]), ([], "past"))

    def test_a_relative_date_is_never_applied_as_a_date(self):
        res = self.process("Expect the EC 605 midterm exam next Tuesday at 11:00 AM.", ["EC 605"],
                           datetime(2027, 10, 20, 9, 0))
        self.assertEqual(self.rows(), [])
        self.assertIsNotNone(res["proposal_id"])
        view = announce.proposal_view(self.conn, NOW, res["proposal_id"])
        self.assertTrue(any("spelled out" in n for n in view["items"][0]["notes"]))

    def test_a_move_is_one_row_never_a_second_one(self):
        a = self.exam("EC 605", "midterm", "EC 605 Midterm 1", "2027-10-26T11:00")
        self.process("We have moved the EC 605 first midterm exam to Wednesday, October 27, 2027 at 11:00 AM.",
                     ["EC 605"], datetime(2027, 10, 20, 9, 0))
        (only,) = self.rows()
        self.assertEqual((only["id"], only["due"], only["confirmed"]), (a["id"], "2027-10-27T11:00", 1))

    def test_the_other_graded_types_move_only_when_compass_has_them(self):
        a = self.exam("EC 605", "assignment", "EC 605 Assignment 2", "2027-10-26T23:59")
        text = "Good news: the EC 605 Assignment 2 deadline is moved to Thursday, October 28, 2027."
        self.process(text, ["EC 605"], datetime(2027, 10, 21, 9, 0))
        self.assertEqual(self.row(a["id"])["due"], "2027-10-28T23:59")
        res = self.process("Plan ahead: EC 605 Assignment 3 is due on Friday, October 29, 2027.", ["EC 605"],
                           datetime(2027, 10, 21, 9, 0))
        self.assertEqual(len(self.rows()), 1)                    # a new assignment is Moodle's job, not an email's
        self.assertEqual(res["added"], [])


# --------------------------------------------------------------------------
class PostponedThenMoved(Case):
    POSTPONED = "Heads up, the SW 614Lab midterm exam is postponed to next week"
    REMINDER = "Reminder: we hold the SW 614 Lab midterm exam on Monday, October 25, from 3:30 to 4:30 PM."
    SENT = datetime(2027, 10, 17, 11, 0)
    REMIND = datetime(2027, 10, 21, 9, 0)

    def setUp(self):
        super().setUp()
        self.mid = self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")

    def test_postponed_to_next_week_marks_the_exam_and_adds_nothing(self):
        res = self.process(self.POSTPONED, ["SW 614 L"], self.SENT, now=self.SENT)
        self.assertIsNone(res["proposal_id"])
        (a,) = self.rows()
        self.assertEqual((a["postponed"], a["confirmed"], a["due"]), (1, 0, "2027-10-19T15:30"))
        self.assertEqual(a["source_note"], f"Postponed (17 Oct): '{self.POSTPONED}'")
        self.assertEqual(len(self.notes("exam_postponed")), 1)
        (u,) = announce.inbound(self.conn, NOW)["unconfirmed"]          # listed although its old date has passed
        self.assertEqual((u["change"], u["assessment_id"]), ("postponed", self.mid["id"]))

    def test_a_postponed_exam_is_not_asked_about_in_not_marked_yet(self):
        self.assertEqual(self.past_due(), [self.mid["id"]])             # before: it is in "Not marked yet"
        self.process(self.POSTPONED, ["SW 614 L"], self.SENT, now=self.SENT)
        self.assertEqual(self.past_due(), [])

    def test_the_reminder_with_the_date_moves_it_and_clears_postponed(self):
        self.process(self.POSTPONED, ["SW 614 L"], self.SENT, now=self.SENT)
        res = self.process(self.REMINDER, ["SW 614 L"], self.REMIND, now=self.REMIND)
        (changed,) = res["added"]
        a = self.row(self.mid["id"])
        self.assertEqual((a["due"], a["postponed"], a["confirmed"]), ("2027-10-25T15:30", 0, 1))
        self.assertEqual(len(self.rows()), 1)
        (note,) = self.notes("exam_moved")
        self.assertEqual(note["title"], "SW 614 L Midterm Exam moved to Mon 25 Oct 15:30")
        self.assertEqual(self.past_due(), [])
        actions.undo_log(self.conn, NOW, changed["log_id"])             # one Undo puts the postponed state back
        back = self.row(self.mid["id"])
        self.assertEqual((back["due"], back["postponed"], back["confirmed"]), ("2027-10-19T15:30", 1, 0))

    def test_the_reminder_alone_moves_an_exam_whose_date_passed_unmarked(self):
        res = self.process(self.REMINDER, ["SW 614 L"], self.REMIND)
        self.assertEqual(len(res["added"]), 1)
        (a,) = self.rows()
        self.assertEqual((a["id"], a["due"]), (self.mid["id"], "2027-10-25T15:30"))

    def test_the_reminder_from_the_model_moves_it_too(self):
        cand = {"course": "SW 614 L", "type": "midterm", "title": "Midterm Exam", "date": "2027-10-25", "time": "15:30",
                "change": "new", "quote": self.REMINDER, "source": "model"}
        self.process(self.POSTPONED, ["SW 614 L"], self.SENT, now=self.SENT)
        self.process(self.REMINDER, ["SW 614 L"], self.REMIND, extract=model(cand))
        self.assertEqual(self.row(self.mid["id"])["due"], "2027-10-25T15:30")

    def test_a_manual_new_date_ends_postponed_too(self):
        self.process(self.POSTPONED, ["SW 614 L"], self.SENT, now=self.SENT)
        db.update_row(self.conn, "assessments", self.mid["id"], {"due": "2027-10-26T10:00"}, NOW)
        self.assertEqual(self.row(self.mid["id"])["postponed"], 0)


class OtherCases(Case):
    def test_quiz_2_rescheduled_to_the_next_week_tuesday_26th(self):
        quiz = self.exam("SW 610", "quiz", "SW 610 Quiz 2", "2027-10-19T11:00")
        sent = datetime(2027, 10, 17, 12, 0)                           # a Sunday
        res = self.process("we rescheduled quiz 2 to next week Tuesday 26th", ["SW 610"], sent, now=sent)
        self.assertEqual(len(res["added"]), 1)                         # no course code in the text: SW 610's own forum
        (a,) = self.rows()
        self.assertEqual((a["id"], a["due"], a["confirmed"]), (quiz["id"], "2027-10-26T11:00", 1))
        self.assertEqual(self.past_due(), [])

    def test_a_weekday_that_does_not_fit_the_day_number_is_no_date(self):
        found = when.parse_phrase("quiz on Monday 26th", datetime(2027, 10, 17), {"term_end": "2027-12-16"})
        self.assertEqual(found["dates"], [])

    def test_weekday_and_day_number_without_a_suffix(self):
        found = when.parse_phrase("It is on Tuesday 26 at noon", datetime(2027, 10, 17), {"term_end": "2027-12-16"})
        self.assertEqual([d["date"] for d in found["dates"]], ["2027-10-26"])
        found = when.parse_phrase("Monday 3 quizzes", datetime(2027, 10, 17), {"term_end": "2027-12-16"})
        self.assertEqual([d["text"] for d in found["dates"]], ["Monday"])

    def test_a_midterm_pushed_twice_is_postponed_and_no_guess_becomes_a_date(self):
        mid = self.exam("ENG 602", "midterm", "ENG 602 Midterm", "2027-10-19T10:00")
        first = "We pushed back the ENG 602 midterm exam, probably next Tuesday."
        second = "ENG 602 midterm exam postponed once more, it might be next Sunday."
        self.process(first, ["ENG 602"], datetime(2027, 10, 18, 9, 0))
        a = self.row(mid["id"])
        self.assertEqual((a["postponed"], a["due"]), (1, "2027-10-19T10:00"))
        self.assertIn("probably next Tuesday", a["source_note"])
        self.process(second, ["ENG 602"], datetime(2027, 10, 21, 9, 0))
        a = self.row(mid["id"])
        self.assertEqual((a["postponed"], a["due"], a["confirmed"]), (1, "2027-10-19T10:00", 0))
        self.assertIn("might be next Sunday", a["source_note"])        # the newest message is the one kept
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.past_due(), [])

    def test_a_cancelled_exam_that_will_be_rescheduled_is_a_postponement(self):
        mid = self.exam("SW 612", "midterm", "SW 612 Midterm", "2027-10-25T10:00")
        text = "No SW 612 midterm exam for now: it is cancelled and will be rescheduled."
        res = self.process(text, ["SW 612"], datetime(2027, 10, 21, 9, 0))
        self.assertIsNone(res["proposal_id"])
        self.assertEqual(self.row(mid["id"])["postponed"], 1)


class NewestWins(Case):
    def setUp(self):
        super().setUp()
        self.quiz = self.exam("SW 610", "quiz", "SW 610 Quiz 2", "2027-10-25T11:00")
        self.old = "New slot: SW 610 Quiz 2 is rescheduled to Tuesday, October 26, 2027 at 11:00 AM."
        self.new = "New slot: SW 610 Quiz 2 is rescheduled to Wednesday, October 27, 2027 at 11:00 AM."

    def test_an_older_message_processed_later_does_not_override(self):
        self.process(self.new, ["SW 610"], datetime(2027, 10, 22, 9, 0))
        res = self.process(self.old, ["SW 610"], datetime(2027, 10, 19, 9, 0))
        self.assertEqual(res["status"], "older")
        self.assertEqual(self.row(self.quiz["id"])["due"], "2027-10-27T11:00")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assistant_log WHERE status = 'pending'").fetchone()[0], 0)

    def test_in_order_the_second_one_wins(self):
        self.process(self.old, ["SW 610"], datetime(2027, 10, 19, 9, 0))
        self.process(self.new, ["SW 610"], datetime(2027, 10, 22, 9, 0))
        self.assertEqual(self.row(self.quiz["id"])["due"], "2027-10-27T11:00")

    def test_a_forum_is_processed_oldest_first_whatever_order_moodle_lists_it(self):
        with self.conn:
            self.conn.execute("INSERT INTO moodle_courses (moodle_id, shortname, fullname, course_ids, ignored, confirmed, "
                              "updated_at) VALUES (4104, 'SW610', 'Ecology', ?, 0, 1, '2027-10-16T09:00')",
                              (json.dumps([self.ids["SW 610"]]),))
        client = FakeClient()
        client.handlers["mod_forum_get_forums_by_courses"] = [{"id": 7, "course": 4104, "type": "news"}]
        t_old, t_new = datetime(2027, 10, 19, 9, 0), datetime(2027, 10, 22, 9, 0)
        client.handlers["mod_forum_get_forum_discussions"] = {"discussions": [       # newest first, as Moodle sorts
            {"discussion": 2, "subject": "Quiz 2", "created": int(t_new.timestamp()), "modified": int(t_new.timestamp()),
             "message": f"<p>{self.new}</p>", "userfullname": "T"},
            {"discussion": 1, "subject": "Quiz 2", "created": int(t_old.timestamp()), "modified": int(t_old.timestamp()),
             "message": f"<p>{self.old}</p>", "userfullname": "T"}]}
        out = announce.moodle_posts(self.conn, client, NOW, extract=no_model)
        self.assertEqual(len(out["added"]), 2)
        self.assertEqual(self.row(self.quiz["id"])["due"], "2027-10-27T11:00")

    def test_email_is_processed_oldest_first_too(self):
        outlook = Outlook(self.conn)
        new = mail(1, sender="Pat Morgan", address="t@example.edu", subject="SW 610 Quiz 2", body=self.new)
        old = mail(2, sender="Pat Morgan", address="t@example.edu", subject="SW 610 Quiz 2", body=self.old)
        new["received"], old["received"] = "2027-10-22T09:00:00", "2027-10-19T09:00:00"
        outlook.check([new, old])
        self.assertEqual(self.row(self.quiz["id"])["due"], "2027-10-27T11:00")


def Outlook(conn):
    class _O:
        def check(self, messages, now=NOW):
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('email', ?)",
                         (json.dumps({"enabled": True, "source": "outlook_classic", "days": 3}),))
            conn.commit()
            return outlookmail.check(conn, now, runner=FakeRun(messages), new_outlook=lambda: False, skip_moodle=True,
                                     extract=no_model)
    return _O()


# --------------------------------------------------------------------------
class BeforeNotMarkedYet(Case):
    TEXT = "Heads up, the SW 614Lab midterm exam is postponed to next week"
    SENT = datetime(2027, 10, 17, 11, 0)

    def read_before_the_exam_exists(self):
        """The message was read when Compass had no such exam: it is kept (the sentence), not applied."""
        res = self.process(self.TEXT, ["SW 614 L"], self.SENT, now=self.SENT)
        self.assertIsNone(res["proposal_id"])
        return res

    def test_the_sweep_marks_the_exam_postponed_before_it_is_asked_about(self):
        self.read_before_the_exam_exists()
        mid = self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")
        self.assertEqual(self.past_due(), [mid["id"]])
        done = announce.sweep_postponed(self.conn, NOW)
        self.assertEqual([d["assessment_id"] for d in done], [mid["id"]])
        a = self.row(mid["id"])
        self.assertEqual((a["postponed"], a["due"]), (1, "2027-10-19T15:30"))
        self.assertIn("Postponed (17 Oct)", a["source_note"])
        self.assertEqual(self.past_due(), [])

    def test_the_sweep_uses_the_old_stored_sentence_of_a_proposal_too(self):
        """A message stored before this change: an add proposal whose excerpt is the postponement."""
        msg = self.msg(self.TEXT, ["SW 614 L"], self.SENT, trusted=False)
        with self.conn:
            actions.create_proposal(self.conn, self.SENT, "announcement", "From an announcement",
                                    [{"key": "1", "op": "add_assessment", "said": self.TEXT,
                                      "fields": {"course_id": self.ids["SW 614 L"], "type": "midterm", "title": "Exam",
                                                 "date": "2027-10-24"}}],
                                    engine_name="parser", source=announce._source(msg), source_ref=msg["ref"])
        mid = self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")
        self.assertEqual(len(announce.sweep_postponed(self.conn, NOW)), 1)
        self.assertEqual(self.row(mid["id"])["postponed"], 1)

    def test_nothing_to_find_nothing_changes(self):
        mid = self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")
        self.assertEqual(announce.sweep_postponed(self.conn, NOW), [])
        self.assertEqual(self.row(mid["id"])["postponed"], 0)

    def test_another_course_or_a_message_after_the_exam_is_not_a_match(self):
        self.process("SW 612 midterm exam: postponed to next week", ["SW 612"], self.SENT, now=self.SENT)
        self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")
        late = datetime(2027, 10, 21, 11, 0)
        self.process("SW 614 Lab midterm exam: postponed to next week", ["SW 614 L"], late, now=late)
        self.assertEqual(announce.sweep_postponed(self.conn, NOW), [])

    def test_an_undone_mark_is_not_made_again(self):
        self.read_before_the_exam_exists()
        mid = self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")
        (done,) = announce.sweep_postponed(self.conn, NOW)
        actions.undo_log(self.conn, NOW, done["log_id"])
        self.assertEqual(announce.sweep_postponed(self.conn, NOW), [])
        self.assertEqual(self.row(mid["id"])["postponed"], 0)

    def test_the_email_check_runs_the_sweep_in_the_background(self):
        self.read_before_the_exam_exists()
        mid = self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")
        Outlook(self.conn).check([])
        self.assertEqual(self.row(mid["id"])["postponed"], 1)

    def test_a_get_never_runs_the_sweep_or_outlook(self):
        """/api/today only reads: the exam stays in Not marked yet until a background check has looked."""
        self.read_before_the_exam_exists()
        mid = self.exam("SW 614 L", "midterm", "SW 614 L Midterm Exam", "2027-10-19T15:30")
        self.assertEqual(self.past_due(), [mid["id"]])
        self.assertEqual(self.row(mid["id"])["postponed"], 0)


# --------------------------------------------------------------------------
class CombinedMoodleCourse(Case):
    BOTH = ["EC 605", "EC 605 L"]

    def test_a_post_without_lab_is_the_lecture(self):
        text = "Our first midterm exam is on Wednesday, October 27, 2027 at 11:00 AM."
        self.process(text, self.BOTH, datetime(2027, 10, 20, 9, 0))
        (a,) = self.rows()
        self.assertEqual(a["course_id"], self.ids["EC 605"])

    def test_lab_7_is_the_lab(self):
        text = "There is a Lab 7 quiz on Thursday, October 28, 2027 at 2:00 PM."
        self.process(text, self.BOTH, datetime(2027, 10, 20, 9, 0))
        (a,) = self.rows()
        self.assertEqual((a["course_id"], a["type"]), (self.ids["EC 605 L"], "quiz"))

    def test_the_lab_code_in_the_text_is_the_lab(self):
        text = "We run the EC 605 L quiz on Thursday, October 28, 2027 at 2:00 PM."
        self.process(text, self.BOTH, datetime(2027, 10, 20, 9, 0))
        (a,) = self.rows()
        self.assertEqual(a["course_id"], self.ids["EC 605 L"])

    def test_the_model_leaving_the_course_empty_gets_the_same_rule(self):
        text = "Our first midterm exam is on Wednesday, October 27, 2027 at 11:00 AM."
        cand = {"course": "", "type": "midterm", "title": "Midterm 1", "date": "2027-10-27", "time": "11:00",
                "change": "new", "quote": text, "source": "model"}
        self.process(text, self.BOTH, datetime(2027, 10, 20, 9, 0), extract=model(cand))
        self.assertEqual(self.rows()[0]["course_id"], self.ids["EC 605"])

    def test_two_unrelated_courses_still_need_the_code_in_the_text(self):
        text = "The class midterm exam is on Wednesday, October 27, 2027 at 11:00 AM."
        res = self.process(text, ["SW 612", "SW 614"], datetime(2027, 10, 20, 9, 0))
        self.assertEqual(self.rows(), [])
        self.assertIsNotNone(res["proposal_id"])

    def test_a_code_that_is_not_his_course_is_still_refused(self):
        text = "A CS 999 midterm exam is on Wednesday, October 27, 2027 at 11:00 AM."
        cand = {"course": "CS 999", "type": "midterm", "title": "Midterm", "date": "2027-10-27", "time": "11:00",
                "change": "new", "quote": text, "source": "model"}
        self.process(text, ["SW 610"], datetime(2027, 10, 20, 9, 0), extract=model(cand))
        self.assertEqual(self.rows(), [])


# --------------------------------------------------------------------------
class OllamaStarter(unittest.TestCase):
    EXE = Path("C:/fake/Ollama/ollama.exe")

    def setUp(self):
        self.now = 1000.0
        self.popen_calls = []
        self.alive = False
        self.polls = 0

        def popen(args, **kw):
            self.popen_calls.append((args, kw))

        def sleep(seconds):
            self.now += seconds
            self.polls += 1
            if self.polls >= 3:
                self.alive = self.start_works

        self.start_works = True
        self.make = lambda exists=True, **kw: ollama.Starter(
            exe=self.EXE, popen=popen, exists=lambda p: exists, clock=lambda: self.now, sleep=sleep, **kw)
        self.addCleanup(ollama.disable_autostart)

    def up(self):
        return self.alive

    def test_started_once_hidden_without_a_shell_when_it_is_down(self):
        starter = self.make()
        self.assertTrue(starter.start(self.up))
        ((args, kw),) = self.popen_calls
        self.assertEqual(args, [str(self.EXE), "serve"])
        self.assertFalse(kw["shell"])
        if hasattr(__import__("subprocess"), "CREATE_NO_WINDOW"):
            self.assertTrue(kw["creationflags"] & __import__("subprocess").CREATE_NO_WINDOW)
            self.assertFalse(kw["creationflags"] & __import__("subprocess").DETACHED_PROCESS)

    def test_not_called_when_it_is_already_up(self):
        self.alive = True
        self.assertTrue(self.make().start(self.up))
        self.assertEqual(self.popen_calls, [])

    def test_not_called_when_the_exe_is_missing(self):
        starter = self.make(exists=False)
        self.assertFalse(starter.start(self.up))
        self.assertEqual((self.popen_calls, starter.last_result), ([], "not_installed"))

    def test_waits_at_most_about_twenty_seconds_then_gives_up(self):
        self.start_works = False
        starter = self.make()
        self.assertFalse(starter.start(self.up))
        self.assertLessEqual(self.now - 1000.0, 21.0)
        self.assertEqual((len(self.popen_calls), starter.last_result), (1, "no_answer"))

    def test_one_attempt_per_few_minutes(self):
        self.start_works = False
        starter = self.make()
        starter.start(self.up)
        self.now += 100
        starter.start(self.up)
        self.assertEqual(len(self.popen_calls), 1)
        self.now += 300
        starter.start(self.up)
        self.assertEqual(len(self.popen_calls), 2)

    def test_a_failing_popen_is_calm(self):
        def broken(*a, **k):
            raise OSError("no")
        starter = ollama.Starter(exe=self.EXE, popen=broken, exists=lambda p: True, clock=lambda: 1.0, sleep=lambda s: None)
        self.assertFalse(starter.start(lambda: False))
        self.assertEqual(starter.last_result, "failed")

    def down(self, up=False):
        return {"up": up, "pulled": up, "loaded": False, "models": [], "reason": None if up else "down", "detail": ""}

    def test_status_or_start_needs_autostart_switched_on(self):
        with mock.patch.object(ollama, "status", return_value=self.down()):
            self.assertFalse(ollama.status_or_start("qwen3:8b")["up"])
        self.assertEqual(self.popen_calls, [])                      # no test and no import can start a real Ollama

    def test_status_or_start_starts_when_the_assistant_is_on_and_not_when_off(self):
        ollama.enable_autostart(self.make())
        states = {"up": False}

        def status(*a, **k):
            return self.down(up=states["up"])

        def popen_and_come_up(args, **kw):
            states["up"] = True
        starter = ollama.Starter(exe=self.EXE, popen=lambda *a, **k: (self.popen_calls.append(a), popen_and_come_up(*a, **k)),
                                 exists=lambda p: True, clock=lambda: self.now, sleep=lambda s: None)
        ollama.enable_autostart(starter)
        with mock.patch.object(ollama, "status", side_effect=status):
            self.assertTrue(ollama.status_or_start("qwen3:8b")["up"])
        self.assertEqual(len(self.popen_calls), 1)
        self.popen_calls.clear()
        states["up"] = False
        self.now += 1000
        with mock.patch.object(ollama, "status", side_effect=status):
            self.assertFalse(ollama.status_or_start("qwen3:8b", enabled=False)["up"])       # the assistant setting is off
        self.assertEqual(self.popen_calls, [])

    def test_the_announcement_model_asks_for_a_start_and_the_assistant_setting_gates_it(self):
        conn = new_database()
        self.addCleanup(conn.close)
        starter = self.make()
        ollama.enable_autostart(starter)
        msg = {"when": NOW, "title": "", "sender": "", "text": "x"}
        with mock.patch.object(ollama, "status", return_value=self.down()):
            out = announce.extract_with_model(conn, msg, [])
            self.assertEqual((out["ok"], out["reason"]), (False, "down"))
            self.assertEqual(len(self.popen_calls), 1)
            announce.extract_with_model(conn, msg, [])
            self.assertEqual(len(self.popen_calls), 1)              # not again within the retry time
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('assistant', ?)",
                     (json.dumps({"enabled": False, "model": "qwen3:8b"}),))
        conn.commit()
        self.now += 1000
        with mock.patch.object(ollama, "status", return_value=self.down()):
            self.assertEqual(announce.extract_with_model(conn, msg, [])["reason"], "disabled")
        self.assertEqual(len(self.popen_calls), 1)

    def test_the_tell_box_model_asks_for_a_start(self):
        conn = new_database()
        self.addCleanup(conn.close)
        ollama.enable_autostart(self.make())
        with mock.patch.object(ollama, "status", return_value=self.down()):
            assistant.model_propose(conn, NOW, "add a quiz", "qwen3:8b")
        self.assertEqual(len(self.popen_calls), 1)

    def test_the_server_script_is_the_only_place_that_switches_it_on(self):
        import app.server as server
        source = Path(server.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("enable_autostart"), 1)
        self.assertIn('__name__ == "__main__"', source.split("enable_autostart")[0].rsplit("\n\n", 1)[-1])


# --------------------------------------------------------------------------
class Cadences(DailyCase):
    def test_outlook_every_thirty_minutes(self):
        self.assertEqual(outlookmail.EVERY_MINUTES, 30)

    def test_announcements_due_after_two_hours(self):
        t = datetime(2027, 10, 23, 9, 0)
        self.assertTrue(moodledaily.announce_due(t, None))
        last = {"at": "2027-10-23T09:00", "ok": True}
        self.assertFalse(moodledaily.announce_due(t + timedelta(hours=1, minutes=59), last))
        self.assertTrue(moodledaily.announce_due(t + 2 * H, last))
        failed = {"at": "2027-10-23T09:00", "ok": False}
        self.assertFalse(moodledaily.announce_due(t + timedelta(minutes=29), failed))
        self.assertTrue(moodledaily.announce_due(t + timedelta(minutes=30), failed))

    def test_only_the_forums_are_read_not_a_full_sync(self):
        self.connect_key()
        with self.conn:
            self.conn.execute("INSERT INTO moodle_courses (moodle_id, shortname, fullname, course_ids, ignored, confirmed, "
                              "updated_at) VALUES (4104, 'SW610', 'Ecology', ?, 0, 1, '2027-10-16T09:00')", (json.dumps([1]),))
        self.fake.handlers["mod_forum_get_forums_by_courses"] = []
        first = moodledaily.announcements_tick(self.app)
        self.assertTrue(first["ran"])
        self.assertEqual(self.fake.functions(), ["mod_forum_get_forums_by_courses"])
        self.assertEqual(self.runs(), [])                              # no moodle_runs row: not a check
        self.clock.now += timedelta(hours=1, minutes=59)
        self.assertEqual(moodledaily.announcements_tick(self.app)["why"], "fresh")
        self.clock.now += timedelta(minutes=1)
        self.assertTrue(moodledaily.announcements_tick(self.app)["ran"])
        self.assertEqual(len(self.fake.calls), 2)

    def test_nothing_connected_nothing_read(self):
        self.assertEqual(moodledaily.announcements_tick(self.app), {"ran": False, "why": "not connected"})
        self.assertEqual(self.fake.calls, [])

    def test_a_running_check_is_left_alone(self):
        self.connect_key()
        with self.conn:
            self.conn.execute("INSERT INTO moodle_runs (started_at, status, progress) VALUES (?, 'running', 'x')",
                              ("2027-10-16T14:59",))
        self.assertEqual(moodledaily.announcements_tick(self.app)["why"], "a check is running")

    def test_a_full_daily_check_counts_as_a_read(self):
        self.connect_key()
        self.tick()
        self.assertEqual(moodledaily.announcements_tick(self.app)["why"], "fresh")

    def test_the_loop_calls_both_the_outlook_and_the_announcement_ticks(self):
        self.connect_key()
        seen = []
        with mock.patch.object(outlookmail, "tick", side_effect=lambda app: seen.append("mail")), \
                mock.patch.object(moodledaily, "announcements_tick", side_effect=lambda app: seen.append("news")):
            waits = []
            moodledaily.DailyCheck(self.app, wait=lambda s: waits.append(s) or len(waits) >= 3).run()
        self.assertEqual(seen, ["mail", "news", "mail", "news"])


# --------------------------------------------------------------------------
class TrustedOutlookCourses(Case):
    def test_named_courses_follow_the_lab_rule(self):
        courses = db.select_rows(self.conn, "courses")
        self.assertEqual(outlookmail.named_courses("EC 605 quiz", courses), [self.ids["EC 605"]])
        self.assertEqual(outlookmail.named_courses("EC605L quiz", courses), [self.ids["EC 605 L"]])
        self.assertEqual(outlookmail.named_courses("a quiz", courses), [])


class Migration(unittest.TestCase):
    def test_an_old_database_gets_the_new_columns(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        for version, fn in db.MIGRATIONS[:8]:
            conn.execute("BEGIN")
            fn(conn)
            conn.execute(f"PRAGMA user_version = {version}")
            conn.commit()
        for column in ("postponed", "news_at"):                      # a database made before migration 9 lacks them
            conn.execute(f"ALTER TABLE assessments DROP COLUMN {column}")
        self.assertEqual(db.migrate(conn), db.SCHEMA_VERSION)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(assessments)")}
        self.assertTrue({"postponed", "news_at"} <= cols)


if __name__ == "__main__":
    unittest.main()
