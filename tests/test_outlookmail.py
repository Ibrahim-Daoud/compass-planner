"""Reading classic Outlook (V3-DESIGN 4.4): the script is read only, the command is fixed, exit codes become messages, and
mail goes through the same D15 checks as announcements.

No test starts PowerShell or Outlook: the script runner and the registry check are fakes."""

import json
import re
import subprocess
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

from app import announce, db, outlookmail
from tests.moodle_sync_support import NOW, course_id, new_database

QUOTE = "Quiz 3 is now on Monday 18 October at 1 pm."


def candidate(**over):
    base = {"course": "SW 612", "type": "quiz", "title": "Quiz 3", "date": "2027-10-18", "time": "13:00",
            "change": "new", "quote": QUOTE, "source": "model"}
    base.update(over)
    return base


def model(*cands):
    return lambda conn, msg, codes: {"ok": True, "candidates": list(cands), "model": "qwen3:8b"}


def mail(n, sender="Sam Taylor", address="teacher@example.edu", subject="SW 612 Quiz 3", body=f"Hello. {QUOTE}"):
    return {"entry_id": f"ID-{n}", "subject": subject, "sender_name": sender, "sender_email": address,
            "received": (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S"), "body": body}


class FakeRun:
    """Stands in for ``subprocess.run``."""

    def __init__(self, messages=(), code=0, stdout=None, error=None):
        self.calls = []
        self.messages, self.code, self.stdout, self.error = list(messages), code, stdout, error

    def __call__(self, args, **kw):
        self.calls.append((args, kw))
        if self.error:
            raise self.error
        out = self.stdout if self.stdout is not None else json.dumps({"count": len(self.messages), "messages": self.messages})
        return SimpleNamespace(returncode=self.code, stdout=out.encode("utf-8"), stderr=b"")


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.script = outlookmail.SCRIPT.read_text(encoding="utf-8")

    def test_the_script_never_names_an_action_that_changes_mail(self):
        names = ("Send", "Reply", "ReplyAll", "Forward", "Delete", "Move", "Copy", "Save", "SaveAs", "Close", "Display",
                 "MarkAsTask", "SendAndReceive", "SyncObjects", "Quit", "Remove", "Unread", "FlagStatus", "Categories")
        for name in names:
            self.assertIsNone(re.search(rf"\b{name}\b", self.script, re.I), name)

    def test_the_script_sets_no_property_of_a_message(self):
        self.assertIsNone(re.search(r"\$(?:message|item|found|items|inbox|outlook|namespace)\.\w+\s*=[^=]", self.script))

    def test_the_script_reads_the_inbox_only(self):
        self.assertEqual(re.findall(r"GetDefaultFolder\((\d+)\)", self.script), ["6"])
        self.assertIn("param(", self.script)
        self.assertEqual(sorted(re.findall(r"^\s+\[(?:int|switch)\]\$(\w+)", self.script, re.M)), ["CountOnly", "Days", "Max"])


class CommandTests(unittest.TestCase):
    def test_the_command_is_fixed_with_two_integers(self):
        args = outlookmail.command(3, 200)
        self.assertEqual(args[:7], ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                    str(outlookmail.SCRIPT)])
        self.assertEqual(args[7:], ["-Days", "3", "-Max", "200"])
        self.assertEqual(outlookmail.command(1, 5, True)[-1], "-CountOnly")

    def test_other_values_are_refused(self):
        for days, top in ((0, 5), (15, 5), (3, 0), (3, 501), ("3; calc", 5), (True, 5), (3, "5"), (3.5, 5)):
            with self.assertRaises(ValueError, msg=repr((days, top))):
                outlookmail.command(days, top)

    def test_it_runs_without_a_shell_and_with_a_time_limit(self):
        runner = FakeRun()
        self.assertTrue(outlookmail.run_script(3, 200, runner=runner)["ok"])
        _, kw = runner.calls[0]
        self.assertIs(kw["shell"], False)
        self.assertEqual(kw["timeout"], outlookmail.TIMEOUT_SECONDS)

    def test_exit_codes_become_messages(self):
        for code, outcome in ((10, "not_installed"), (11, "no_profile"), (12, "blocked"), (13, "catching_up"), (99, "error")):
            got = outlookmail.run_script(3, 200, runner=FakeRun(code=code))
            self.assertEqual((got["ok"], got["outcome"]), (False, outcome))
            self.assertTrue(got["message"])

    def test_a_timeout_a_missing_powershell_and_bad_output(self):
        slow = FakeRun(error=subprocess.TimeoutExpired("x", 1))
        self.assertEqual(outlookmail.run_script(3, 200, runner=slow)["outcome"], "timeout")
        self.assertEqual(outlookmail.run_script(3, 200, runner=FakeRun(error=FileNotFoundError()))["outcome"], "not_installed")
        self.assertEqual(outlookmail.run_script(3, 200, runner=FakeRun(stdout="not json"))["outcome"], "error")


DOMAINS = ["example.edu"]


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.courses = [{"id": 1, "code": "SW 612", "instructor": "Sam Taylor"},
                        {"id": 2, "code": "SW 614", "instructor": "Sam Taylor"},
                        {"id": 3, "code": "SW 610", "instructor": "Someone Else"},
                        {"id": 4, "code": "ENG 1", "instructor": ""}]

    def test_names_match_across_spellings(self):
        self.assertTrue(outlookmail.names_match("Dr. Sam Taylor", "Sam Taylor"))
        self.assertTrue(outlookmail.names_match("Taylor, Sam", "Sam Taylor"))
        self.assertFalse(outlookmail.names_match("Sam", "Sam Taylor"))
        self.assertFalse(outlookmail.names_match("Sam Khan", "Sam Taylor"))
        self.assertFalse(outlookmail.names_match("", ""))

    def test_a_teacher_is_trusted_and_names_the_courses(self):
        who = outlookmail.classify("Dr. Sam Taylor", "w@example.edu", self.courses, DOMAINS)
        self.assertEqual((who["use"], who["trusted"], who["course_ids"]), (True, True, [1, 2]))

    def test_another_trusted_domain_sender_is_read_but_not_trusted(self):
        who = outlookmail.classify("A Classmate", "c@students.example.edu", self.courses, DOMAINS)
        self.assertEqual((who["use"], who["trusted"]), (True, False))

    def test_with_no_trusted_domain_nobody_is_read(self):
        for domains in (None, []):
            self.assertFalse(outlookmail.classify("Sam Taylor", "w@example.edu", self.courses, domains)["use"])

    def test_a_saved_person_address_is_read_without_a_domain(self):
        who = outlookmail.classify("Sam Taylor", "W@Example.org", self.courses, [], ["w@example.org"])
        self.assertEqual((who["use"], who["trusted"], who["course_ids"]), (True, True, [1, 2]))

    def test_outside_senders_and_lookalikes_are_skipped(self):
        for address in ("x@example.org", "x@example.edu" ".evil.com", "x@not" "example.edu", ""):
            self.assertFalse(outlookmail.classify("Sam Taylor", address, self.courses, DOMAINS)["use"], address)

    def test_moodle_mail_is_trusted_and_skipped_when_the_forums_are_read(self):
        who = outlookmail.classify("Moodle", "noreply@example.edu", self.courses, DOMAINS)
        self.assertEqual((who["use"], who["trusted"], who["moodle"]), (True, True, True))
        raw = mail(1, sender="Moodle", address="noreply@example.edu")
        self.assertIsNone(outlookmail.to_message(raw, self.courses, skip_moodle=True, domains=DOMAINS))
        self.assertIsNotNone(outlookmail.to_message(raw, self.courses, skip_moodle=False, domains=DOMAINS))

    def test_the_message_has_a_hashed_seen_ref(self):
        msg = outlookmail.to_message(mail(1), self.courses, skip_moodle=True, domains=DOMAINS)
        self.assertRegex(msg["ref"], r"^email:[0-9a-f]{32}$")
        self.assertNotIn("ID-1", msg["ref"])
        self.assertEqual(msg["kind"], "email")
        self.assertIsNone(outlookmail.to_message({"subject": "no id"}, self.courses, skip_moodle=True))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.sw612 = course_id(self.conn, "SW 612")
        with self.conn:
            self.conn.execute("UPDATE courses SET instructor = 'Sam Taylor' WHERE code IN ('SW 612', 'SW 614')")
        db.write_setting(self.conn, "trusted_email_domains", DOMAINS)
        self.turn_on()

    def turn_on(self, enabled=True):
        db.put_setting(self.conn, "email", {"enabled": enabled}) if hasattr(db, "put_setting") else \
            self.conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('email', ?)",
                              (json.dumps({"enabled": enabled, "source": "outlook_classic", "days": 3}),))
        self.conn.commit()

    def check(self, runner, **kw):
        kw.setdefault("new_outlook", lambda: False)
        kw.setdefault("skip_moodle", True)
        return outlookmail.check(self.conn, NOW, runner=runner, **kw)

    def assessments(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM assessments")]

    def test_a_teachers_mail_with_an_exam_is_added_unconfirmed(self):
        run = FakeRun([mail(1)])
        record = self.check(run, extract=model(candidate()))
        self.assertEqual((record["outcome"], record["read"], record["added"]), ("ok", 1, 1))
        (a,) = self.assessments()
        self.assertEqual((a["confirmed"], a["source_note"]), (0, QUOTE))
        (note,) = [dict(r) for r in self.conn.execute("SELECT * FROM notifications WHERE kind = 'exam_added'")]
        self.assertIn("an email", note["body"])
        self.assertEqual(self.check(FakeRun([mail(1)]), extract=model(candidate()))["added"], 0)     # seen: not again

    def test_a_classmates_mail_that_names_no_course_is_only_a_proposal(self):
        record = self.check(FakeRun([mail(2, sender="A Classmate", address="c@example.edu", subject="A quiz")]),
                            extract=model(candidate()))
        self.assertEqual((record["added"], record["proposals"]), (0, 1))
        self.assertEqual(self.assessments(), [])

    def test_a_trusted_domain_sender_who_names_one_of_the_users_courses_is_trusted(self):
        """D18: any trusted-domain sender whose message names a course code of the user counts as a source for that course."""
        record = self.check(FakeRun([mail(2, sender="Registrar Office", address="registrar@example.edu",
                                          subject="SW 612 Quiz 3")]), extract=model(candidate()))
        self.assertEqual((record["added"], record["proposals"]), (1, 0))
        (a,) = self.assessments()
        self.assertEqual((a["confirmed"], a["due"]), (0, "2027-10-18T13:00"))

    def test_a_named_course_is_the_only_one_that_sender_can_change(self):
        record = self.check(FakeRun([mail(2, sender="Registrar Office", address="registrar@example.edu",
                                          subject="SW 612 Quiz 3")]), extract=model(candidate(course="SW 614")))
        self.assertEqual((record["added"], record["proposals"]), (0, 1))

    def test_a_mail_naming_the_lecture_does_not_make_its_lab_trusted(self):
        classify = outlookmail.named_courses("SW 614 L Quiz 3", db.select_rows(self.conn, "courses"))
        self.assertEqual(classify, [course_id(self.conn, "SW 614 L")])

    def test_a_lab_without_its_own_course_names_the_course(self):
        courses = [{"id": 1, "code": "CS 101"}]
        self.assertEqual(outlookmail.named_courses("CS 101 Lab moved to Friday", courses), [1])

    def test_outside_mail_is_not_even_read(self):
        record = self.check(FakeRun([mail(3, address="spam@example.org")]), extract=model(candidate()))
        self.assertEqual((record["read"], record["added"], record["proposals"]), (0, 0, 0))

    def test_a_shared_instructor_course_must_be_written_in_the_mail(self):
        record = self.check(FakeRun([mail(4)]), extract=model(candidate(course="SW 614")))
        self.assertEqual(record["added"], 0)             # SW 614 is not written in a mail about SW 612's quiz

    def test_off_means_nothing_runs(self):
        self.turn_on(False)
        run = FakeRun([mail(1)])
        self.assertEqual(self.check(run)["outcome"], "off")
        self.assertEqual(run.calls, [])

    def test_the_new_outlook_stops_the_check_with_a_message(self):
        run = FakeRun([mail(1)])
        record = self.check(run, new_outlook=lambda: True)
        self.assertEqual(record["outcome"], "switched_to_new")
        self.assertEqual(run.calls, [])
        self.assertEqual(outlookmail.status(self.conn, NOW)["outlook"], "switched_to_new")

    def test_a_failed_read_is_recorded_not_raised(self):
        record = self.check(FakeRun(code=12))
        self.assertEqual(record["outcome"], "blocked")
        state = outlookmail.status(self.conn, NOW)
        self.assertEqual((state["outlook"], state["enabled"]), ("blocked", True))
        self.assertIn("permission", state["message"])

    def test_due_every_thirty_minutes_and_only_when_on(self):
        self.assertTrue(outlookmail.due(self.conn, NOW))
        self.check(FakeRun([]))
        self.assertFalse(outlookmail.due(self.conn, NOW + timedelta(minutes=29)))
        self.assertTrue(outlookmail.due(self.conn, NOW + timedelta(minutes=30)))
        self.turn_on(False)
        self.assertFalse(outlookmail.due(self.conn, NOW + timedelta(days=2)))

    def test_status_counts_pending_email_proposals(self):
        self.check(FakeRun([mail(2, sender="A Classmate", address="c@example.edu", subject="A quiz")]), extract=model(candidate()))
        state = outlookmail.status(self.conn, NOW)
        self.assertEqual((state["outlook"], state["pending"], state["read"]), ("ready", 1, 1))


if __name__ == "__main__":
    unittest.main()
