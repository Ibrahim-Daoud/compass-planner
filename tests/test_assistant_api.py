"""HTTP routes of Tell Compass step 1: validate, apply, undo and the log (V3-DESIGN 2.10)."""

import json

from app import actions
from tests.test_api import CLOCK, ApiCase
from tests import fixture_seed


class AssistantCase(ApiCase):
    def course(self, code="SW 612"):
        return self.ok(self.get("/api/courses?code=" + code.replace(" ", "%20")))[0]

    def proposal(self, *items, **kw):
        """Store a pending proposal of (op, fields) pairs, as /interpret will, and return its id."""
        conn = self.app.connect()
        try:
            with conn:
                return actions.create_proposal(conn, CLOCK, kw.pop("kind", "tell"), kw.pop("text", "said"),
                                               [{"op": op, "fields": f} for op, f in items], **kw)
        finally:
            conn.close()

    def apply_all(self, log_id, count, **edits):
        items = [{"key": str(i), "checked": True, **({"fields": edits[str(i)]} if str(i) in edits else {})}
                 for i in range(1, count + 1)]
        return self.post("/api/assistant/apply", {"proposal_id": log_id, "items": items})

    def quiz(self, **over):
        return {"course_id": self.course()["id"], "type": "quiz", "title": "Quiz 3",
                "date": "2026-10-19", "time": "13:00", **over}


class ValidateRouteTests(AssistantCase):
    def test_valid_item(self):
        body = self.ok(self.post("/api/assistant/validate", {"op": "add_assessment", "fields": self.quiz()}))
        self.assertTrue(body["ok"])
        self.assertEqual(body["summary"], "Add quiz: SW 612 Quiz 3, Mon 19 Oct 13:00")
        self.assertEqual(body["normalized"]["date"], "2026-10-19")
        self.assertEqual(set(body), {"op", "ok", "normalized", "summary", "warnings", "notes", "error", "checked"})

    def test_validate_writes_nothing(self):
        before = len(self.ok(self.get("/api/assessments")))
        self.ok(self.post("/api/assistant/validate", {"op": "add_assessment", "fields": self.quiz()}))
        self.ok(self.post("/api/assistant/validate", {"op": "set_mode", "fields": {"mode": "mvd"}}))
        self.assertEqual(len(self.ok(self.get("/api/assessments"))), before)
        self.assertIsNone(self.ok(self.get("/api/dayplans/2026-10-18")))
        self.assertEqual(self.ok(self.get("/api/assistant/log")), [])

    def test_a_bad_item_is_a_200_with_an_error(self):
        body = self.ok(self.post("/api/assistant/validate", {"op": "add_assessment", "fields": self.quiz(type="pop")}))
        self.assertFalse(body["ok"])
        self.assertIn("type: must be one of", body["error"])
        body = self.ok(self.post("/api/assistant/validate", {"op": "teleport", "fields": {}}))
        self.assertIn("Unknown action", body["error"])

    def test_missing_op_is_a_400(self):
        self.rejects(self.post("/api/assistant/validate", {"fields": {}}), 400, "op")
        self.rejects(self.post("/api/assistant/validate", {"op": 5}), 400, "op")
        self.rejects(self.post("/api/assistant/validate", raw=b"not json"), 400)

    def test_fields_default_to_empty(self):
        self.assertTrue(self.ok(self.post("/api/assistant/validate", {"op": "what_now"}))["ok"])

    def test_500_character_cap(self):
        long_title = "x" * 501
        body = self.ok(self.post("/api/assistant/validate", {"op": "add_task", "fields": {"title": long_title}}))
        self.assertFalse(body["ok"])
        self.assertIn("at most 500", body["error"])

    def test_uses_the_logical_day_for_defaults(self):
        body = self.ok(self.post("/api/assistant/validate", {"op": "set_mode", "fields": {"mode": "mvd"}}))
        self.assertEqual(body["normalized"]["date"], "2026-10-18")

    def test_prayer_relative_time_over_http(self):
        fields = self.quiz(time=None, time_ref="after_isha")
        body = self.ok(self.post("/api/assistant/validate", {"op": "add_assessment", "fields": fields}))
        self.assertTrue(body["ok"], body)
        self.assertTrue(body["notes"][0].startswith("after Isha = "))


class SecurityTests(AssistantCase):
    def routes(self):
        return [("POST", "/api/assistant/validate", {"op": "what_now"}),
                ("POST", "/api/assistant/apply", {"proposal_id": 1, "items": []}),
                ("POST", "/api/assistant/undo/1", {}),
                ("DELETE", "/api/assistant/log", None)]

    def test_writes_need_the_compass_header(self):
        for method, path, body in self.routes():
            status, payload, _ = self.request(method, path, body, write_header=False)
            self.assertEqual(status, 403, path)
            self.assertIn("X-Compass", payload["error"])

    def test_foreign_origins_are_rejected(self):
        for method, path, body in self.routes():
            for origin in ("http://evil.example", "null", "http://localhost.evil.example:%d" % self.port):
                status, _, _ = self.request(method, path, body, headers={"Origin": origin})
                self.assertEqual(status, 403, (path, origin))

    def test_unexpected_host_is_rejected(self):
        self.assertEqual(self.get("/api/assistant/log", headers={"Host": "evil.example"})[0], 403)

    def test_own_origin_is_accepted(self):
        status, _, _ = self.request("POST", "/api/assistant/validate", {"op": "what_now"},
                                    headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 200)

    def test_foreign_origin_does_not_apply_anything(self):
        log = self.proposal(("add_task", {"title": "csrf attempt"}))
        status, _, _ = self.request("POST", "/api/assistant/apply",
                                    {"proposal_id": log, "items": [{"key": "1", "checked": True}]},
                                    headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.ok(self.get("/api/tasks?title=csrf%20attempt")), [])

    def test_wrong_methods(self):
        self.assertEqual(self.get("/api/assistant/apply")[0], 405)
        self.assertEqual(self.get("/api/assistant/validate")[0], 405)
        self.assertEqual(self.request("PATCH", "/api/assistant/log", {})[0], 405)
        self.assertEqual(self.get("/api/assistant/undo/1")[0], 405)


class ApplyRouteTests(AssistantCase):
    def test_apply_returns_log_id_refs_and_undo_flag(self):
        log = self.proposal(("add_assessment", self.quiz(title="Apply quiz")),
                            ("set_mode", {"mode": "mvd", "date": "2026-10-19"}))
        body = self.ok(self.apply_all(log, 2))
        self.assertEqual(set(body), {"log_id", "applied", "undo_available"})
        self.assertEqual(body["log_id"], log)
        self.assertTrue(body["undo_available"])
        self.assertEqual([a["key"] for a in body["applied"]], ["1", "2"])
        self.assertEqual(body["applied"][0]["ref"]["table"], "assessments")
        self.assertEqual(self.ok(self.get("/api/dayplans/2026-10-19"))["mode"], "mvd")
        a = self.ok(self.get(f"/api/assessments/{body['applied'][0]['ref']['id']}"))
        self.assertEqual(a["title"], "SW 612 Apply quiz")
        self.assertEqual(len(self.ok(self.get(f"/api/tasks?assessment_id={a['id']}&kind=exam_prep"))), 1)

    def test_what_the_actions_store_equals_what_the_endpoints_store(self):
        # Same input through the action and through the matching endpoint on the same database.
        course = self.course("SW 614")["id"]
        log = self.proposal(
            ("add_assessment", {"course_id": course, "type": "assignment", "title": "HW parity", "date": "2026-10-21",
                                "time": "08:00", "weight": 4}),
            ("add_task", {"title": "Task parity", "course_id": course, "date": "2026-10-21", "time": "08:00",
                          "estimate_min": 40, "kind": "reading"}),
            ("add_event", {"title": "Event parity", "date": "2026-10-21", "time": "08:00", "end_time": "09:30"}))
        applied = self.ok(self.apply_all(log, 3))["applied"]
        endpoint = {
            "assessments": self.ok(self.post("/api/assessments", {
                "course_id": course, "type": "assignment", "title": "HW parity", "due": "2026-10-21T08:00",
                "weight": 4, "status": "upcoming"}), 201),
            "tasks": self.ok(self.post("/api/tasks", {
                "title": "Task parity", "category": "academic", "course_id": course, "due": "2026-10-21T08:00",
                "estimate_min": 40, "kind": "reading", "source": "manual"}), 201),
            "events": self.ok(self.post("/api/events", {
                "title": "Event parity", "kind": "event", "start": "2026-10-21T08:00", "end": "2026-10-21T09:30",
                "recurrence": "none", "confirmed": True, "all_day": False}), 201),
        }
        for entry in applied:
            table, ident = entry["ref"]["table"], entry["ref"]["id"]
            made, expected = self.ok(self.get(f"/api/{table}/{ident}")), endpoint[table]
            ignore = {"id", "created_at", "updated_at", "title", "uid"}
            self.assertEqual({k: v for k, v in made.items() if k not in ignore},
                             {k: v for k, v in expected.items() if k not in ignore}, table)

    def test_complete_and_reschedule_match_the_task_endpoints(self):
        # b goes through the endpoints, a through the actions; the stored rows must agree.
        a = self.new_task(title="Parity A", due="2026-10-30")
        b = self.new_task(title="Parity B", due="2026-10-30")
        self.ok(self.post(f"/api/tasks/{b['id']}/reschedule", {"to_date": "2026-10-22"}))
        self.ok(self.post(f"/api/tasks/{b['id']}/complete"))
        log = self.proposal(("reschedule", {"target": {"source": "task", "id": a["id"]}, "date": "2026-10-22"}),
                            ("complete_task", {"target": {"source": "task", "id": a["id"]}}))
        self.ok(self.apply_all(log, 2))
        ra, rb = self.ok(self.get(f"/api/tasks/{a['id']}")), self.ok(self.get(f"/api/tasks/{b['id']}"))
        for key in ("planned_date", "reschedule_count", "status", "completed_at", "due"):
            self.assertEqual(ra[key], rb[key], key)

    def test_edited_fields_are_validated_again_on_the_server(self):
        log = self.proposal(("add_assessment", self.quiz(title="Edit me")))
        self.rejects(self.apply_all(log, 1, **{"1": {"type": "pop quiz"}}), 400, "Nothing was changed")
        self.assertEqual(self.ok(self.get("/api/assessments?title=SW%20612%20Edit%20me")), [])
        self.ok(self.apply_all(log, 1, **{"1": {"title": "Edited title", "weight": 12}}))
        made = self.ok(self.get("/api/assessments?title=SW%20612%20Edited%20title"))[0]
        self.assertEqual(made["weight"], 12)

    def test_all_or_nothing_over_http(self):
        log = self.proposal(("add_task", {"title": "Should not survive"}),
                            ("add_assessment", self.quiz(title="Nor this")))
        self.rejects(self.apply_all(log, 2, **{"2": {"course_id": 99999}}), 400, "Nothing was changed")
        self.assertEqual(self.ok(self.get("/api/tasks?title=Should%20not%20survive")), [])
        self.assertEqual(self.ok(self.get("/api/assessments?title=Nor%20this")), [])
        self.assertEqual(self.ok(self.apply_all(log, 2))["undo_available"], True)       # still pending, now fine

    def test_applying_twice_is_a_409(self):
        log = self.proposal(("add_task", {"title": "Once only"}))
        self.ok(self.apply_all(log, 1))
        self.rejects(self.apply_all(log, 1), 409, "already applied")
        self.assertEqual(len(self.ok(self.get("/api/tasks?title=Once%20only"))), 1)

    def test_request_errors(self):
        log = self.proposal(("add_task", {"title": "Never"}))
        self.rejects(self.post("/api/assistant/apply", {"items": []}), 400, "proposal_id")
        self.rejects(self.post("/api/assistant/apply", {"proposal_id": "1", "items": []}), 400, "proposal_id")
        self.rejects(self.post("/api/assistant/apply", {"proposal_id": True, "items": []}), 400, "proposal_id")
        self.rejects(self.post("/api/assistant/apply", {"proposal_id": 987654, "items": []}), 404, "proposal")
        self.rejects(self.post("/api/assistant/apply", {"proposal_id": log}), 400, "items")
        self.rejects(self.post("/api/assistant/apply", {"proposal_id": log, "items": [{"key": "7", "checked": True}]}),
                     400, "no item with key 7")
        self.rejects(self.post("/api/assistant/apply", {"proposal_id": log, "items": [{"key": "1", "checked": False}]}),
                     400, "Nothing was selected")

    def test_500_character_cap_on_edits(self):
        log = self.proposal(("add_task", {"title": "Short"}))
        self.rejects(self.apply_all(log, 1, **{"1": {"title": "y" * 501}}), 400, "at most 500")
        self.assertEqual(self.ok(self.get("/api/tasks?title=Short")), [])

    def test_unknown_field_in_an_edit_is_refused(self):
        log = self.proposal(("add_task", {"title": "Strict"}))
        self.rejects(self.apply_all(log, 1, **{"1": {"password": "x"}}), 400, "Unknown field")


class UndoRouteTests(AssistantCase):
    def test_undo_restores_everything(self):
        log = self.proposal(("add_assessment", self.quiz(title="Undo quiz")),
                            ("add_task", {"title": "Undo task"}),
                            ("set_mode", {"mode": "mvd", "date": "2026-10-24"}))
        self.ok(self.apply_all(log, 3))
        body = self.ok(self.post(f"/api/assistant/undo/{log}"))
        self.assertEqual([u["key"] for u in body["undone"]], ["1", "2", "3"])
        self.assertEqual(body["kept"], [])
        self.assertEqual(self.ok(self.get("/api/assessments?title=Undo%20quiz")), [])
        self.assertEqual(self.ok(self.get("/api/tasks?title=Undo%20task")), [])
        self.assertIsNone(self.ok(self.get("/api/dayplans/2026-10-24")))
        self.assertEqual(self.ok(self.get("/api/tasks?source=engine&title=Prepare:%20Undo%20quiz")), [])

    def test_partial_undo_names_what_was_kept_and_why(self):
        log = self.proposal(("add_assessment", self.quiz(title="Partial quiz")),
                            ("add_task", {"title": "Partial task"}))
        applied = self.ok(self.apply_all(log, 2))["applied"]
        self.ok(self.patch(f"/api/assessments/{applied[0]['ref']['id']}", {"weight": 30}))
        body = self.ok(self.post(f"/api/assistant/undo/{log}"))
        self.assertEqual([u["key"] for u in body["undone"]], ["2"])
        self.assertEqual(body["kept"], [{"key": "1", "reason":
                                         "SW 612 Partial quiz was edited after this, so it was left as it is."}])
        self.assertEqual(len(self.ok(self.get("/api/assessments?title=SW%20612%20Partial%20quiz"))), 1)
        self.assertEqual(self.ok(self.get("/api/tasks?title=Partial%20task")), [])

    def test_undo_twice_and_unknown(self):
        log = self.proposal(("add_task", {"title": "Twice"}))
        self.ok(self.apply_all(log, 1))
        self.ok(self.post(f"/api/assistant/undo/{log}"))
        self.rejects(self.post(f"/api/assistant/undo/{log}"), 409, "already undone")
        self.rejects(self.post("/api/assistant/undo/987654"), 404, "proposal")

    def test_undo_a_pending_proposal_is_refused(self):
        log = self.proposal(("add_task", {"title": "Pending"}))
        self.rejects(self.post(f"/api/assistant/undo/{log}"), 409, "pending")

    def test_complete_task_undo_over_http(self):
        t = self.new_task(title="Done then undone")
        log = self.proposal(("complete_task", {"target": {"source": "task", "id": t["id"]}}))
        self.ok(self.apply_all(log, 1))
        self.assertEqual(self.ok(self.get(f"/api/tasks/{t['id']}"))["status"], "done")
        self.ok(self.post(f"/api/assistant/undo/{log}"))
        self.assertEqual(self.ok(self.get(f"/api/tasks/{t['id']}"))["status"], "todo")


class LogRouteTests(AssistantCase):
    def test_log_lists_newest_first_with_a_limit(self):
        before = len(self.ok(self.get("/api/assistant/log?limit=100")))
        ids = []
        for i in range(3):
            log = self.proposal(("add_task", {"title": f"Log {i}"}), text=f"log {i}", engine_name="parser", ms=5)
            self.ok(self.apply_all(log, 1))
            ids.append(log)
        listed = self.ok(self.get("/api/assistant/log?limit=100"))
        self.assertEqual(len(listed), before + 3)
        self.assertEqual([e["id"] for e in listed[:3]], ids[::-1])
        top = listed[0]
        self.assertEqual((top["text"], top["engine"], top["ms"], top["status"], top["undo_available"], top["kind"]),
                         ("log 2", "parser", 5, "applied", True, "tell"))
        self.assertEqual(top["applied"][0]["summary"], "Add task: Log 2")
        self.assertEqual(len(self.ok(self.get("/api/assistant/log?limit=2"))), 2)
        self.assertEqual(len(self.ok(self.get("/api/assistant/log"))), min(20, before + 3))
        for forbidden in ("undo", "proposal"):
            self.assertNotIn(forbidden, top)

    def test_limit_is_validated(self):
        self.rejects(self.get("/api/assistant/log?limit=0"), 400, "limit")
        self.rejects(self.get("/api/assistant/log?limit=101"), 400, "limit")
        self.rejects(self.get("/api/assistant/log?limit=abc"), 400, "limit")

    def test_an_undone_request_shows_as_undone(self):
        log = self.proposal(("add_task", {"title": "Shown undone"}))
        self.ok(self.apply_all(log, 1))
        self.ok(self.post(f"/api/assistant/undo/{log}"))
        entry = [e for e in self.ok(self.get("/api/assistant/log?limit=100")) if e["id"] == log][0]
        self.assertEqual((entry["status"], entry["undo_available"]), ("undone", False))
        self.assertTrue(entry["undone_at"])

    def test_clear_keeps_pending_proposals(self):
        done = self.proposal(("add_task", {"title": "Clear me"}))
        self.ok(self.apply_all(done, 1))
        pending = self.proposal(("add_task", {"title": "Keep me"}))
        body = self.ok(self.delete("/api/assistant/log"))
        self.assertGreaterEqual(body["deleted"], 1)
        self.assertEqual([e["id"] for e in self.ok(self.get("/api/assistant/log?limit=100"))], [pending])
        self.assertEqual(len(self.ok(self.get("/api/tasks?title=Clear%20me"))), 1)      # the work stays
        self.assertEqual(self.ok(self.delete("/api/assistant/log"))["deleted"], 0)
        self.ok(self.apply_all(pending, 1))
        self.ok(self.delete("/api/assistant/log"))


class StartupAndSettingsTests(AssistantCase):
    def test_startup_deletes_requests_older_than_90_days(self):
        conn = self.app.connect()
        try:
            with conn:
                for status, created in (("applied", "2026-07-01T10:00"), ("pending", "2026-07-01T10:00"),
                                        ("applied", "2026-09-01T10:00")):
                    conn.execute("INSERT INTO assistant_log (created_at, kind, text, status) VALUES (?, 'tell', 'x', ?)",
                                 (created, status))
        finally:
            conn.close()
        fixture_seed.startup(self.app, make_backup=False)
        conn = self.app.connect()
        try:
            rows = conn.execute("SELECT created_at, status FROM assistant_log ORDER BY id").fetchall()
        finally:
            conn.close()
        self.assertEqual([(r[0], r[1]) for r in rows], [("2026-07-01T10:00", "pending"), ("2026-09-01T10:00", "applied")])
        self.ok(self.delete("/api/assistant/log"))

    def test_assistant_setting_defaults_and_validation(self):
        settings = self.ok(self.get("/api/settings"))
        self.assertEqual(settings["assistant"], {"enabled": True, "model": "qwen3:8b", "submit_on_pause": False})
        saved = self.ok(self.patch("/api/settings", {"assistant": {"model": "qwen3.5:4b", "submit_on_pause": True}}))
        self.assertEqual(saved["assistant"], {"enabled": True, "model": "qwen3.5:4b", "submit_on_pause": True})
        self.rejects(self.patch("/api/settings", {"assistant": {"model": ""}}), 400, "model")
        self.rejects(self.patch("/api/settings", {"assistant": {"enabled": "yes"}}), 400, "true or false")
        self.rejects(self.patch("/api/settings", {"assistant": {"endpoint": "http://evil"}}), 400, "unknown key")
        self.rejects(self.patch("/api/settings", {"assistant": "qwen"}), 400, "object")
        self.ok(self.patch("/api/settings", {"assistant": {"model": "qwen3:8b", "submit_on_pause": False}}))
        self.assertIn("assistant", self.ok(self.get("/api/bootstrap"))["settings"])


if __name__ == "__main__":
    import unittest
    unittest.main()
