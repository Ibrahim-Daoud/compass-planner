"""app/assistant.py and its routes: interpret, status, dismiss (Tell Compass step 2)."""

import socket
import unittest
from datetime import datetime, timedelta
from unittest import mock

from app import actions, assistant, db
from tests import fixture_seed
from tests.test_assistant_api import AssistantCase

NOW = datetime(2026, 10, 16, 10, 0)


class InterpretTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)
        with self.conn:
            fixture_seed.seed(self.conn, NOW)

    def interpret(self, text, now=NOW):
        return assistant.interpret(self.conn, now, text)

    def log(self, log_id):
        return self.conn.execute("SELECT * FROM assistant_log WHERE id = ?", (log_id,)).fetchone()

    def count(self, table, where="1 = 1"):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]

    def test_response_shape(self):
        out = self.interpret("SW 612 quiz next monday at 1")
        self.assertEqual(set(out), {"proposal_id", "engine", "label", "model", "ms", "reply", "question", "choices",
                                    "items", "can_apply", "fallback"})
        self.assertEqual((out["engine"], out["label"], out["model"]), ("parser", "Simple parser", None))
        self.assertIsInstance(out["ms"], int)
        item = out["items"][0]
        self.assertEqual(set(item), {"key", "op", "said", "fields", "summary", "warnings", "notes", "error", "checked"})
        self.assertEqual((item["key"], item["op"]), ("1", "add_assessment"))
        self.assertEqual(item["summary"], "Add quiz: SW 612 Quiz, Mon 19 Oct 13:00")
        self.assertTrue(item["checked"])
        self.assertIn('"next monday" = Mon 19 Oct', item["notes"])
        self.assertTrue(out["can_apply"])

    def test_the_proposal_is_stored_pending_and_can_be_applied_and_undone(self):
        out = self.interpret("SW 612 quiz next monday at 1")
        row = self.log(out["proposal_id"])
        self.assertEqual((row["status"], row["kind"], row["engine"], row["text"]),
                         ("pending", "tell", "parser", "SW 612 quiz next monday at 1"))
        applied = actions.apply_proposal(self.conn, NOW, out["proposal_id"], [{"key": "1", "checked": True}])
        self.assertTrue(applied["undo_available"])
        self.assertEqual(self.count("assessments", "title = 'SW 612 Quiz'"), 1)
        actions.undo_log(self.conn, NOW, out["proposal_id"])
        self.assertEqual(self.count("assessments", "title = 'SW 612 Quiz'"), 0)

    def test_nothing_is_written_to_the_planner(self):
        before = [self.count(t) for t in ("tasks", "events", "assessments")]
        self.interpret("SW 612 quiz next monday at 1")
        self.interpret("study chemistry tomorrow after isha for an hour")
        self.assertEqual(before, [self.count(t) for t in ("tasks", "events", "assessments")])

    def test_two_actions(self):
        out = self.interpret("SW 612 quiz next monday at 1 and I'm wiped")
        self.assertEqual([i["op"] for i in out["items"]], ["add_assessment", "set_mode"])
        self.assertEqual([i["key"] for i in out["items"]], ["1", "2"])

    def test_a_question_is_closed_at_once(self):
        out = self.interpret("quiz on monday")
        self.assertIn("Which course", out["question"])
        self.assertTrue(out["choices"])
        self.assertEqual(out["items"], [])
        self.assertFalse(out["can_apply"])
        self.assertEqual(self.log(out["proposal_id"])["status"], "dismissed")

    def test_a_reply_is_closed_at_once(self):
        out = self.interpret("blah blah")
        self.assertIn("didn't catch", out["reply"])
        self.assertEqual(self.log(out["proposal_id"])["status"], "dismissed")

    def test_what_now_gives_the_days_picks_and_no_apply(self):
        out = self.interpret("what should I do now")
        self.assertFalse(out["can_apply"])
        self.assertEqual(self.log(out["proposal_id"])["status"], "dismissed")
        answer = out["answer"]
        self.assertEqual(answer["date"], "2026-10-16")
        self.assertTrue(answer["picks"])
        first = answer["picks"][0]
        self.assertEqual(set(first), {"task_id", "title", "course_code", "category", "due", "lane", "reasons", "minutes"})
        self.assertEqual(db.get_row(self.conn, "tasks", first["task_id"])["title"], first["title"])
        self.assertEqual(first["minutes"], 25)

    def test_what_now_uses_the_logical_day(self):
        out = self.interpret("what's next", now=datetime(2026, 10, 17, 0, 15))
        self.assertEqual(out["answer"]["date"], "2026-10-16")

    def test_stale_pending_proposals_are_closed(self):
        old = self.interpret("SW 612 quiz next monday at 1")["proposal_id"]
        self.interpret("I'm wiped", now=NOW + timedelta(days=2))
        self.assertEqual(self.log(old)["status"], "dismissed")

    def test_other_kinds_are_left_alone_by_the_cleanup(self):
        pid = actions.create_proposal(self.conn, NOW, "moodle", "sync", [{"op": "set_mode", "fields": {"mode": "mvd"}}])
        self.interpret("I'm wiped", now=NOW + timedelta(days=5))
        self.assertEqual(self.log(pid)["status"], "pending")

    def test_text_rules(self):
        for bad in (None, "", "   ", 5, ["x"]):
            with self.assertRaises(db.ValidationError, msg=repr(bad)):
                self.interpret(bad)
        self.interpret("x" * 500)
        self.assertEqual(self.interpret("x" * 501)["source"]["title"], "Pasted text")     # over 500: a pasted message (4.2)
        with self.assertRaises(db.ValidationError) as caught:
            self.interpret("x" * 4001)
        self.assertIn("4000", str(caught.exception))

    def test_more_than_five_actions_are_cut(self):
        text = " and ".join(["I missed SW 610 today", "I'm wiped", "what's next", "sw 612 quiz monday at 1",
                             "sw 614 quiz tuesday at 1", "sw 610 quiz thursday at 1"])
        self.assertLessEqual(len(self.interpret(text)["items"]), actions.MAX_ACTIONS)

    def test_the_engine_seam(self):
        """``_propose`` is the one place an engine plugs in; everything after it is shared."""
        calls = []

        def fake(conn, now, text):
            calls.append(text)
            return "model", "qwen3:8b", {"items": [{"op": "set_mode", "fields": {"mode": "mvd"}, "said": text, "notes": []}],
                                         "reply": "Okay.", "question": None, "choices": []}

        with mock.patch.object(assistant, "_propose", fake):
            out = self.interpret("anything")
        self.assertEqual((out["engine"], out["label"], out["model"], out["reply"]), ("model", "Qwen 8B", "qwen3:8b", "Okay."))
        self.assertEqual(calls, ["anything"])
        self.assertEqual(self.log(out["proposal_id"])["engine"], "model")


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)

    def test_status_with_ollama_blocked(self):
        """tests/__init__ makes the real client see a closed port, so the real answer is "down"."""
        out = assistant.status(self.conn)
        self.assertEqual((out["ollama"], out["engine"], out["pulled"], out["loaded"]), ("down", "parser", False, False))
        self.assertIn("Ollama", out["hint"])
        self.assertEqual(out["model"], "qwen3:8b")
        self.assertTrue(out["enabled"])

    def test_the_tests_open_no_socket_for_the_model(self):
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")), \
             mock.patch.object(socket, "create_connection", side_effect=AssertionError("network used")):
            assistant.status(self.conn)
            assistant.interpret(self.conn, NOW, "I'm wiped")


class InterpretRouteTests(AssistantCase):
    def tell(self, text):
        return self.ok(self.post("/api/assistant/interpret", {"text": text}))

    def test_interpret_then_apply_then_undo(self):
        out = self.tell("SW 612 quiz next monday at 1")
        self.assertEqual(out["engine"], "parser")
        self.assertEqual(out["items"][0]["fields"]["date"], "2026-10-19")
        before = len(self.ok(self.get("/api/assessments")))
        applied = self.ok(self.post("/api/assistant/apply", {"proposal_id": out["proposal_id"],
                                                             "items": [{"key": "1", "checked": True}]}))
        self.assertEqual(len(self.ok(self.get("/api/assessments"))), before + 1)
        self.ok(self.post(f"/api/assistant/undo/{applied['log_id']}"))
        self.assertEqual(len(self.ok(self.get("/api/assessments"))), before)

    def test_text_is_required_and_capped(self):
        self.rejects(self.post("/api/assistant/interpret", {}), 400, "text")
        self.rejects(self.post("/api/assistant/interpret", {"text": "  "}), 400, "text")
        self.rejects(self.post("/api/assistant/interpret", {"text": "x" * 4001}), 400, "4000")
        self.ok(self.post("/api/assistant/interpret", {"text": "x" * 500}))
        self.rejects(self.post("/api/assistant/interpret", raw=b"nope"), 400)

    def test_needs_the_compass_header(self):
        status, _, _ = self.request("POST", "/api/assistant/interpret", {"text": "hi"}, write_header=False)
        self.assertEqual(status, 403)

    def test_status_route(self):
        out = self.ok(self.get("/api/assistant/status"))
        self.assertEqual((out["ollama"], out["engine"]), ("down", "parser"))

    def test_dismiss(self):
        out = self.tell("SW 612 quiz next monday at 1")
        self.assertEqual(self.ok(self.post(f"/api/assistant/dismiss/{out['proposal_id']}")), {"dismissed": True})
        self.rejects(self.post("/api/assistant/apply", {"proposal_id": out["proposal_id"],
                                                        "items": [{"key": "1", "checked": True}]}), 409, "dismissed")
        self.assertEqual(self.ok(self.get("/api/assistant/log"))[0]["status"], "dismissed")

    def test_dismiss_leaves_an_applied_proposal_alone(self):
        out = self.tell("I'm wiped")
        self.ok(self.post("/api/assistant/apply", {"proposal_id": out["proposal_id"], "items": [{"key": "1", "checked": True}]}))
        self.assertEqual(self.ok(self.post(f"/api/assistant/dismiss/{out['proposal_id']}")), {"dismissed": False})
        self.rejects(self.post("/api/assistant/dismiss/99999"), 404)


if __name__ == "__main__":
    unittest.main()
