"""HTTP routes for checking Moodle (V3-DESIGN 3.8, step 5): sync, runs, apply, courses, status.

Moodle is a fake. Most tests hand the app a fake client; one drives the real ``moodle.Client`` against a fake HTTP layer
to prove the key never leaves the server.
"""

import contextlib
import io
import logging
from datetime import datetime
from unittest import mock

from app import db, moodle
from tests.moodle_support import SITE_INFO, TOKEN
from tests.moodle_sync_support import TERM_END, FakeClient, fixture
from tests.test_moodle_api import MoodleApiCase


class SyncApiCase(MoodleApiCase):
    start_at = datetime(2027, 10, 17, 9, 0)      # in the term of the Moodle fixtures

    def setUp(self):
        super().setUp()
        with contextlib.closing(self.app.connect()) as conn:
            with conn:
                for table in ("moodle_items", "moodle_runs", "moodle_courses", "tasks", "assessments"):
                    conn.execute(f"DELETE FROM {table}")
                conn.execute("DELETE FROM assistant_log")
                db.write_setting(conn, "term_end", TERM_END)
                db.set_meta(conn, "moodle_auto_add", "0")           # these tests are about the proposal; test_moodleauto.py is about D14
                db.set_meta(conn, "moodle_hide_past", "0")          # the fixtures are mostly past (test_v3_postpone.py has it on)
        self.store.items["Compass/Moodle"] = TOKEN                 # connected
        self.store.items["Compass/MoodleHost"] = "https://moodle.example.edu"
        self.fake_client = FakeClient()
        self.app.moodle_client = lambda: self.fake_client
        self.app.sync_inline = True
        self.addCleanup(setattr, self.app, "moodle_client", None)
        self.addCleanup(setattr, self.app, "sync_inline", False)

    def check(self):
        started = self.ok(self.post("/api/moodle/sync"))
        return started, self.ok(self.get(f"/api/moodle/runs/{started['run_id']}"))

    def assessments(self):
        return self.ok(self.get("/api/assessments"))


class SyncRouteTests(SyncApiCase):
    def test_starting_a_check_without_a_key_is_refused_politely(self):
        self.store.items.clear()
        self.rejects(self.post("/api/moodle/sync"), 409, "isn't connected")

    def test_a_check_returns_a_run_and_the_run_holds_the_diff(self):
        started, run = self.check()
        self.assertEqual(started, {"run_id": run["id"], "started": True})
        self.assertEqual(set(run), {"id", "status", "progress", "started_at", "finished_at", "errors", "proposal_id",
                                    "proposal_status", "diff", "auto"})
        self.assertEqual(run["status"], "ok")
        self.assertEqual(run["proposal_status"], "pending")
        self.assertEqual(run["started_at"], "2027-10-17T09:00")
        diff = run["diff"]
        self.assertEqual(set(diff), {"checked_at", "counts", "groups", "gone", "notes", "history", "other_section", "mapping_needed"})
        self.assertEqual([g["id"] for g in diff["groups"]], ["new", "total"])
        self.assertIn("Attendance isn't available through Moodle's app service; Compass keeps your own marks.", diff["notes"])
        row = diff["groups"][0]["rows"][0]
        self.assertEqual(row["op"], "add_assessment")
        self.assertTrue(row["summary"].startswith("Add "))

    def test_a_check_changes_nothing_in_the_planner(self):
        before = self.assessments()
        self.check()
        self.assertEqual(self.assessments(), before)
        self.assertEqual(self.ok(self.get("/api/tasks")), [])

    def test_apply_the_ticked_rows_then_undo_through_the_shared_route(self):
        _, run = self.check()
        rows = [r for g in run["diff"]["groups"] for r in g["rows"]]
        keys = [r["key"] for r in rows if r["checked"]][:3]
        self.assertGreaterEqual(len(keys), 2)
        applied = self.ok(self.post(f"/api/moodle/runs/{run['id']}/apply", {"items": keys}))
        self.assertEqual(set(applied), {"log_id", "applied", "undo_available"})
        self.assertEqual([a["key"] for a in applied["applied"]], keys)
        self.assertTrue(applied["undo_available"])
        self.assertEqual(len(self.assessments()), len(keys))
        log = self.ok(self.get("/api/assistant/log"))[0]
        self.assertEqual((log["id"], log["kind"], log["status"]), (applied["log_id"], "moodle", "applied"))
        after = self.ok(self.get(f"/api/moodle/runs/{run['id']}"))
        self.assertEqual((after["proposal_status"], after["diff"]["groups"]), ("applied", []))
        self.rejects(self.post(f"/api/moodle/runs/{run['id']}/apply", {"items": keys}), 409, "already applied")
        undone = self.ok(self.post(f"/api/assistant/undo/{applied['log_id']}"))
        self.assertEqual(len(undone["undone"]), len(keys))
        self.assertEqual(self.assessments(), [])
        self.assertEqual(self.ok(self.get(f"/api/moodle/runs/{run['id']}"))["proposal_status"], "undone")

    def test_apply_is_validated(self):
        _, run = self.check()
        base = f"/api/moodle/runs/{run['id']}/apply"
        self.rejects(self.post(base, {}), 400, "list of row keys")
        self.rejects(self.post(base, {"items": "all"}), 400, "list of row keys")
        self.rejects(self.post(base, {"items": []}), 400, "nothing was selected")
        self.rejects(self.post(base, {"items": ["nope"]}), 400, "no item with key")
        self.rejects(self.post("/api/moodle/runs/4242/apply", {"items": ["x"]}), 404, "no moodle check")
        self.assertEqual(self.assessments(), [])

    def test_cancel_goes_through_the_assistant_route_and_closes_the_run(self):
        _, run = self.check()
        self.ok(self.post(f"/api/assistant/dismiss/{run['proposal_id']}"))
        again = self.ok(self.get(f"/api/moodle/runs/{run['id']}"))
        self.assertEqual((again["proposal_status"], again["diff"]["groups"]), ("dismissed", []))

    def test_an_unknown_run_is_a_404(self):
        self.rejects(self.get("/api/moodle/runs/4242"), 404, "no moodle check")
        self.assertEqual(self.get("/api/moodle/runs/abc")[0], 404)

    def test_writes_need_the_compass_header(self):
        self.rejects(self.post("/api/moodle/sync", write_header=False), 403, "x-compass")
        self.rejects(self.post("/api/moodle/runs/1/apply", {"items": ["x"]}, write_header=False), 403, "x-compass")
        self.rejects(self.request("PUT", "/api/moodle/courses/1", {"ignored": True}, write_header=False), 403, "x-compass")
        self.rejects(self.post("/api/moodle/sync", headers={"Origin": "http://evil.example"}), 403, "cross-origin")
        self.assertEqual(self.fake_client.calls, [])

    def test_an_expired_key_is_a_run_in_error_not_a_server_error(self):
        self.fake_client.handlers["mod_assign_get_assignments"] = moodle.KeyExpired()
        _, run = self.check()
        self.assertEqual(run["status"], "error")
        self.assertEqual(run["errors"][0]["message"], "Your Moodle key expired. Get a new one (2 min).")
        self.assertIsNone(run["diff"])

    def test_a_check_in_progress_is_joined(self):
        with contextlib.closing(self.app.connect()) as conn:
            with conn:
                conn.execute("INSERT INTO moodle_runs (started_at, status, progress) VALUES ('2027-10-17T08:59', 'running', 'Reading grades (3 of 8)')")
                running = conn.execute("SELECT MAX(id) FROM moodle_runs").fetchone()[0]
        started = self.ok(self.post("/api/moodle/sync"))
        self.assertEqual(started, {"run_id": running, "started": False})
        run = self.ok(self.get(f"/api/moodle/runs/{running}"))
        self.assertEqual((run["status"], run["progress"], run["diff"]), ("running", "Reading grades (3 of 8)", None))
        self.assertEqual(self.fake_client.calls, [])


class CourseRouteTests(SyncApiCase):
    def test_courses_list_after_a_check(self):
        self.assertEqual(self.ok(self.get("/api/moodle/courses")), [])
        self.check()
        courses = self.ok(self.get("/api/moodle/courses"))
        self.assertEqual(len(courses), 10)
        by_id = {c["moodle_id"]: c for c in courses}
        self.assertEqual(by_id[4103]["codes"], ["EC 605", "EC 605 L"])
        self.assertEqual(by_id[4103]["state"], "mapped")
        self.assertEqual(by_id[4101]["state"], "unmapped")
        self.assertEqual(set(by_id[4105]), {"moodle_id", "shortname", "fullname", "course_ids", "codes", "ignored", "confirmed", "state"})

    def test_mapping_can_be_confirmed_changed_and_ignored(self):
        self.check()
        mapped = self.ok(self.request("PUT", "/api/moodle/courses/4101", {"ignored": True}))
        self.assertEqual((mapped["state"], mapped["confirmed"]), ("ignored", True))
        self.ok(self.request("PUT", "/api/moodle/courses/4102", {"course_ids": [], "ignored": True}))
        self.assertFalse(self.ok(self.get("/api/moodle/status"))["mapping_needed"])
        sw610 = next(c for c in self.ok(self.get("/api/courses")) if c["code"] == "SW 610")["id"]
        moved = self.ok(self.request("PUT", "/api/moodle/courses/4102", {"course_ids": [sw610]}))
        self.assertEqual((moved["codes"], moved["state"], moved["ignored"]), (["SW 610"], "mapped", False))

    def test_mapping_is_validated(self):
        self.check()
        self.rejects(self.request("PUT", "/api/moodle/courses/4242", {"ignored": True}), 404, "hasn't seen")
        self.rejects(self.request("PUT", "/api/moodle/courses/4101", {"course_ids": [99999]}), 400, "no course")
        self.rejects(self.request("PUT", "/api/moodle/courses/4101", {"course_ids": "x"}), 400, "course_ids")
        self.rejects(self.request("PUT", "/api/moodle/courses/4101", {"ignored": "yes"}), 400, "ignored")
        self.rejects(self.request("PUT", "/api/moodle/courses/4101", raw=b"[]", headers={"Content-Type": "application/json"}), 400)

    def test_ignoring_a_course_keeps_its_items_out_of_the_next_check(self):
        _, first = self.check()
        self.assertGreater(first["diff"]["counts"]["new"], 0)
        for code_id in (4108,):                                  # ENG 602 has ten assignments
            self.ok(self.request("PUT", f"/api/moodle/courses/{code_id}", {"course_ids": [], "ignored": True}))
        _, second = self.check()
        eng = [r for g in second["diff"]["groups"] for r in g["rows"] if r["course_code"] == "ENG 602"]
        self.assertEqual(eng, [])
        self.assertLess(second["diff"]["counts"]["new"], first["diff"]["counts"]["new"])
        asked = self.fake_client.calls_of("mod_assign_get_assignments")[-1]["courseids"]
        self.assertNotIn(4108, asked)


class StatusTests(SyncApiCase):
    def test_status_before_and_after(self):
        before = self.ok(self.get("/api/moodle/status"))
        self.assertEqual((before["last_check"], before["last_apply"], before["pending"], before["mapping_needed"]),
                         (None, None, {}, False))
        _, run = self.check()
        after = self.ok(self.get("/api/moodle/status"))
        self.assertEqual(after["last_check"], "2027-10-17T09:00")
        self.assertEqual(after["pending"]["new"], run["diff"]["counts"]["new"])
        self.assertEqual(after["pending"]["all"], run["diff"]["counts"]["all"])
        self.assertTrue(after["mapping_needed"])
        key = run["diff"]["groups"][0]["rows"][0]["key"]
        self.ok(self.post(f"/api/moodle/runs/{run['id']}/apply", {"items": [key]}))
        done = self.ok(self.get("/api/moodle/status"))
        self.assertEqual((done["pending"], done["last_apply"]), ({}, "2027-10-17T09:00"))
        self.assertEqual(len(self.fake_client.calls_of("core_webservice_get_site_info")), 1)

    def test_a_status_request_never_calls_moodle(self):
        self.get("/api/moodle/status")
        self.assertEqual(self.fake_client.calls, [])
        self.assertEqual(self.fake.requests, [])


class SecretTests(SyncApiCase):
    """The key is used by the real client here, so every place it could leak is checked."""

    def test_the_key_never_reaches_a_response_a_log_line_or_the_database(self):
        payloads = {
            "core_webservice_get_site_info": SITE_INFO,
            "core_course_get_enrolled_courses_by_timeline_classification": fixture("enrolled_courses"),
            "core_calendar_get_action_events_by_timesort": fixture("calendar_empty"),
            "mod_assign_get_assignments": fixture("assignments"),
            "mod_assign_get_submission_status": fixture("submission_status_submitted"),
            "mod_quiz_get_quizzes_by_courses": fixture("quizzes"),
            "mod_quiz_get_user_attempts": fixture("quiz_attempts"),
            "gradereport_user_get_grade_items": fixture("grade_items_4110"),
            "gradereport_overview_get_course_grades": fixture("course_grades"),
        }
        self.fake.handlers.update(payloads)
        self.app.moodle_client = None                              # the real default: moodle.Client with the stored key
        out = io.StringIO()
        grab = logging.StreamHandler(out)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(grab)
        root.setLevel(logging.DEBUG)
        try:
            with mock.patch.object(moodle, "CALL_GAP", 0):
                started = self.ok(self.post("/api/moodle/sync"))
                bodies = [self.get(f"/api/moodle/runs/{started['run_id']}"), self.get("/api/moodle/status"),
                          self.get("/api/moodle/courses"), self.get("/api/assistant/log")]
                run = bodies[0][1]
                keys = [r["key"] for g in run["diff"]["groups"] for r in g["rows"] if r["checked"]][:2]
                bodies.append(self.post(f"/api/moodle/runs/{run['id']}/apply", {"items": keys}))
        finally:
            root.removeHandler(grab)
            root.setLevel(old_level)
        self.assertEqual(run["status"], "ok", run)
        self.assertTrue(self.fake.requests)
        for request in self.fake.requests:
            self.assertEqual(request["method"], "POST")
            self.assertNotIn(TOKEN, request["url"])               # the key travels in the body only
            self.assertEqual(request["params"]["wstoken"], TOKEN)
        for status, body, _ in bodies:
            self.assertNotIn(TOKEN, str(body))
        self.assertNotIn(TOKEN, out.getvalue())
        self.assertNotIn(TOKEN.encode(), self.db_bytes())
        used = {r["params"]["wsfunction"] for r in self.fake.requests}
        self.assertLessEqual(used, moodle.ALLOWED_FUNCTIONS)
        self.assertFalse([f for f in used if f.startswith("local_")])
