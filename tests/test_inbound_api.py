"""The routes for exam news (V3-DESIGN 4.6): the Today card data, proposals (pasted text, posted by Claude), the email
check and status, confirming an unconfirmed exam, and the daily Moodle run reading the announcement forums.

The model is switched off in Settings (the parser answers), the Outlook script is a fake, and nothing reaches the network."""

import contextlib
import json
from datetime import datetime, timedelta

from app import announce, moodlesync
from tests.moodle_sync_support import TERM_END
from tests.test_api import ApiCase
from tests.test_outlookmail import QUOTE, FakeRun, mail

PASTE = ("Dear SW 612 students, " + QUOTE + " Please bring your ID and a pen. " + "Good luck to everyone. " * 25).strip()


class InboundCase(ApiCase):
    counter = 0
    start_at = datetime(2027, 10, 17, 9, 0)      # in the term of the Moodle fixtures

    def setUp(self):
        self.ok(self.patch("/api/settings", {"assistant": {"enabled": False}, "email": {"enabled": False},
                                                "trusted_email_domains": ["example.edu"], "term_end": TERM_END}))
        with contextlib.closing(self.app.connect()) as conn:   # the class shares one database: start each test clean
            for table in ("assistant_log", "notifications", "tasks", "assessments"):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM meta WHERE key = 'email_status'")
            conn.execute("UPDATE courses SET instructor = 'Sam Taylor' WHERE code = 'SW 612'")
            self.course = dict(conn.execute("SELECT * FROM courses WHERE code = 'SW 612'").fetchone())
            conn.commit()
        InboundCase.counter += 1

    def tearDown(self):
        self.app.email_runner = None
        self.app.email_new_outlook = None
        self.app.email_inline = False


class PasteTests(InboundCase):
    def test_a_pasted_message_becomes_unchecked_rows_and_changes_nothing(self):
        before = len(self.ok(self.get("/api/assessments")))
        res = self.ok(self.post("/api/assistant/interpret", {"text": PASTE}))
        self.assertEqual(res["source"]["title"], "Pasted text")
        self.assertTrue(res["can_apply"])
        (row,) = res["items"]
        self.assertEqual((row["op"], row["checked"]), ("add_assessment", False))
        self.assertIn(QUOTE, row["said"])
        self.assertEqual(len(self.ok(self.get("/api/assessments"))), before)
        applied = self.ok(self.post("/api/assistant/apply", {"proposal_id": res["proposal_id"],
                                                             "items": [{"key": row["key"], "checked": True}]}))
        self.assertTrue(applied["applied"])
        found = [a for a in self.ok(self.get("/api/assessments")) if a["course_id"] == self.course["id"]]
        self.assertEqual((found[0]["confirmed"], found[0]["due"]), (1, "2027-10-18T13:00"))

    def test_text_over_the_paste_limit_is_refused(self):
        self.rejects(self.post("/api/assistant/interpret", {"text": "x" * 4001}), 400, "4000")


class ProposalTests(InboundCase):
    def body(self, ref=None, **over):
        base = {"kind": "email", "source_ref": ref or f"email:test{InboundCase.counter}",
                "source": {"title": "SW 612 quiz moved", "from": "Dr. W", "date": "2027-10-16T10:00", "excerpt": "Quiz 3 ..."},
                "actions": [{"op": "add_assessment", "said": QUOTE,
                             "fields": {"course_id": self.course["id"], "type": "quiz", "title": "Quiz 3", "date": "2027-10-18",
                                        "time": "13:00", "confirmed": 1}}]}
        base.update(over)
        return base

    def test_claude_can_post_a_proposal_once(self):
        res = self.ok(self.post("/api/proposals", self.body()), 201)
        self.assertFalse(res["items"][0]["checked"])
        self.assertNotIn("confirmed", res["items"][0]["fields"])                 # a proposal never sets it
        self.rejects(self.post("/api/proposals", self.body()), 409)
        listed = self.ok(self.get("/api/proposals?status=pending"))["proposals"]
        self.assertEqual([(p["kind"], p["count"], p["title"]) for p in listed], [("email", 1, "SW 612 quiz moved")])
        one = self.ok(self.get(f"/api/proposals/{res['log_id']}"))
        self.assertEqual(one["source"]["from"], "Dr. W")
        self.assertEqual(len(self.ok(self.get("/api/assessments"))), 0)

    def test_bad_bodies(self):
        self.rejects(self.post("/api/proposals", self.body(source_ref="")), 400, "source_ref")
        self.rejects(self.post("/api/proposals", self.body(actions=[])), 400, "actions")
        self.rejects(self.post("/api/proposals", self.body(actions=[{"op": "what_now"}])), 400, "op")
        self.rejects(self.post("/api/proposals", self.body(kind="tell")), 400, "kind")
        self.rejects(self.get("/api/proposals?status=applied"), 400, "pending")

    def test_dismiss(self):
        res = self.ok(self.post("/api/proposals", self.body()), 201)
        self.ok(self.post(f"/api/proposals/{res['log_id']}/dismiss", {}))
        self.assertEqual(self.ok(self.get("/api/proposals"))["proposals"], [])


class UnconfirmedTests(InboundCase):
    def test_an_unconfirmed_exam_is_listed_and_one_patch_confirms_it(self):
        with contextlib.closing(self.app.connect()) as conn:
            msg = {"ref": f"forum:{InboundCase.counter}:1", "kind": "announcement", "trusted": True, "course_ids": [self.course["id"]],
                   "title": "Quiz 3", "sender": "Dr. W", "when": self.app.now() - timedelta(hours=1), "text": QUOTE}
            extract = lambda c, m, codes: {"ok": True, "model": "x", "candidates": [   # noqa: E731
                {"course": "SW 612", "type": "quiz", "title": "Quiz 3", "date": "2027-10-18", "time": "13:00",
                 "change": "new", "quote": QUOTE, "source": "model"}]}
            res = announce.process(conn, self.app.now(), msg, extract=extract)
        self.assertEqual(len(res["added"]), 1)
        (u,) = self.ok(self.get("/api/inbound"))["unconfirmed"]
        self.assertEqual((u["course_code"], u["quote"], u["source"]), ("SW 612", QUOTE, "announcement"))
        self.ok(self.patch(f"/api/assessments/{u['assessment_id']}", {"confirmed": 1}))
        self.assertEqual(self.ok(self.get("/api/inbound"))["unconfirmed"], [])
        a = self.ok(self.get(f"/api/assessments/{u['assessment_id']}"))
        self.assertEqual((a["confirmed"], a["source_note"]), (1, QUOTE))


class EmailRouteTests(InboundCase):
    def test_status_before_anything(self):
        s = self.ok(self.get("/api/email/status"))
        self.assertEqual((s["enabled"], s["outlook"], s["last_check"], s["pending"]), (False, "unknown", None, 0))

    def test_the_settings_are_checked(self):
        self.rejects(self.patch("/api/settings", {"email": {"days": 99}}), 400, "days")
        self.rejects(self.patch("/api/settings", {"email": {"colour": 1}}), 400, "unknown key")
        self.rejects(self.patch("/api/settings", {"email": {"source": "imap"}}), 400, "outlook_classic")
        self.ok(self.patch("/api/settings", {"email": {"enabled": True, "days": 5}}))
        self.assertEqual(self.ok(self.get("/api/settings"))["email"], {"enabled": True, "source": "outlook_classic", "days": 5})

    def test_trusted_email_domains_are_validated_and_normalised(self):
        self.rejects(self.patch("/api/settings", {"trusted_email_domains": "example.edu"}), 400, "list")
        self.rejects(self.patch("/api/settings", {"trusted_email_domains": ["not a domain"]}), 400, "domain")
        out = self.ok(self.patch("/api/settings", {"trusted_email_domains": ["@Example.EDU", "example.edu", " "]}))
        self.assertEqual(out["trusted_email_domains"], ["example.edu"])

    def test_check_now_reads_the_fake_outlook_and_proposes(self):
        self.app.email_runner = FakeRun([mail(7, sender="A Classmate", address="c@example.edu", subject="A quiz")])
        self.app.email_new_outlook = lambda: False
        self.app.email_inline = True
        self.assertEqual(self.ok(self.post("/api/email/check", {})), {"started": True})
        s = self.ok(self.get("/api/email/status"))
        self.assertEqual((s["outlook"], s["read"], s["proposals"], s["pending"]), ("ready", 1, 1, 1))
        (p,) = self.ok(self.get("/api/inbound"))["proposals"]
        self.assertEqual((p["kind"], p["from"]), ("email", "A Classmate"))
        self.assertEqual(len(self.app.email_runner.calls), 1)

    def test_a_blocked_outlook_shows_why(self):
        self.app.email_runner = FakeRun(code=12)
        self.app.email_new_outlook = lambda: False
        self.app.email_inline = True
        self.ok(self.post("/api/email/check", {}))
        s = self.ok(self.get("/api/email/status"))
        self.assertEqual(s["outlook"], "blocked")
        self.assertIn("permission", s["message"])


class DailyRunTests(InboundCase):
    """The daily Moodle run reads the Announcements forums after the deadlines and reports it in the run."""

    def test_the_run_records_what_the_forums_gave(self):
        from tests.moodle_sync_support import FakeClient
        from tests.moodle_support import FakeCredStore
        store = FakeCredStore()
        store.items["Compass/Moodle"] = "0123456789abcdef0123456789abcdef"      # connected, without the real store
        store.items["Compass/MoodleHost"] = "https://moodle.example.edu"
        for patch in store.patches():
            patch.start()
            self.addCleanup(patch.stop)
        client = FakeClient()
        client.handlers["mod_forum_get_forums_by_courses"] = []
        self.app.moodle_client = lambda: client
        self.app.sync_inline = True
        try:
            res = self.ok(self.post("/api/moodle/sync", {}))
            run = self.ok(self.get(f"/api/moodle/runs/{res['run_id']}"))
        finally:
            self.app.moodle_client = None
            self.app.sync_inline = False
        self.assertEqual(run["status"], "ok")
        with contextlib.closing(self.app.connect()) as conn:
            stored = json.loads(conn.execute("SELECT diff FROM moodle_runs WHERE id = ?", (res["run_id"],)).fetchone()[0])
        self.assertEqual(set(stored["announcements"]), {"posts", "added", "proposals", "errors"})
        self.assertIsInstance(moodlesync.read_announcements, object)
