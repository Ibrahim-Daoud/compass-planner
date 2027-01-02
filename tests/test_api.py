"""API tests against the real HTTP server on a free port with a temporary database."""

import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from app import api, db, server
from tests import fixture_seed

CLOCK = datetime(2026, 10, 18, 9, 0)      # Sunday morning, local time


class ApiCase(unittest.TestCase):
    seed_data = True
    start_at = CLOCK

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.web = cls.root / "web"
        (cls.web / "css").mkdir(parents=True)
        (cls.web / "js").mkdir()
        (cls.web / "index.html").write_text("<!doctype html><title>Compass</title>", encoding="utf-8")
        (cls.web / "css" / "app.css").write_text("body{color:#111}", encoding="utf-8")
        (cls.web / "js" / "app.js").write_text("export const x = 1;", encoding="utf-8")
        (cls.web / "js" / "data.json").write_text("{}", encoding="utf-8")
        (cls.web / ".secret").write_text("hidden", encoding="utf-8")
        (cls.root / "outside.txt").write_text("private", encoding="utf-8")
        cls.web_patch = mock.patch.object(server, "WEB_ROOT", cls.web)
        cls.web_patch.start()
        cls.clock = cls.start_at
        cls.app = api.App(cls.root / "test.db", clock=lambda: cls.clock, backups_dir=cls.root / "backups")
        cls.httpd = server.make_server(cls.app, 0)
        cls.port = cls.httpd.server_address[1]
        info = fixture_seed.startup(cls.app)
        assert info["seeded"]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(5)
        cls.web_patch.stop()
        cls.tmp.cleanup()

    # ---- client -------------------------------------------------------------
    def request(self, method, path, body=None, headers=None, raw=None, write_header=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        if write_header and method not in ("GET", "HEAD") and "X-Compass" not in hdrs:
            hdrs["X-Compass"] = "1"
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            payload = resp.read()
        finally:
            conn.close()
        ctype = resp.getheader("Content-Type", "")
        parsed = json.loads(payload) if "json" in ctype and payload else payload.decode("utf-8", "replace")
        return resp.status, parsed, resp

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        if body is None and "raw" not in kw:
            body = {}
        return self.request("POST", path, body, **kw)

    def patch(self, path, body, **kw):
        return self.request("PATCH", path, body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def ok(self, status_body, expected=200):
        status, body, _ = status_body
        self.assertEqual(status, expected, body)
        return body

    def rejects(self, status_body, expected, fragment=""):
        status, body, _ = status_body
        self.assertEqual(status, expected, body)
        self.assertIn("error", body)
        self.assertIn(fragment.lower(), body["error"].lower())
        return body

    def new_course(self, code="XX 101", **kw):
        return self.ok(self.post("/api/courses", {"code": code, "title": code + " title", **kw}), 201)

    def new_task(self, **kw):
        body = {"title": "A task", "category": "academic", **kw}
        return self.ok(self.post("/api/tasks", body), 201)


BAD_ONBOARDING = (None, 1, "text", [1], {"items": 1}, {"items": "ab"}, {"items": [1]}, {"items": [None]},
                  {"items": [{"key": ["x"], "done": True}]}, {"items": [{"done": True}]}, {"items": {"a": 1}})


class FetchSiteTests(ApiCase):
    """A page on another site can make the browser send a plain GET: the whole database would land in Downloads."""

    def test_api_requests_from_another_site_or_port_are_refused(self):
        for site in ("cross-site", "same-site", "Cross-Site"):
            for path in ("/api/backup/download", "/api/export.ics", "/api/bootstrap", "/api/health", "/api/nope"):
                with self.subTest(site=site, path=path):
                    status, _, resp = self.get(path, headers={"Sec-Fetch-Site": site})
                    self.assertEqual(status, 403)
                    self.assertIsNone(resp.getheader("Content-Disposition"))
            with self.subTest(site=site, write=True):
                self.rejects(self.patch("/api/settings", {"profile_name": "x"}, headers={"Sec-Fetch-Site": site}), 403)

    def test_refused_before_a_body_is_read(self):
        # Content-Length says 99 MB but nothing is sent: a server that reads first would hang until the timeout.
        status, _, _ = self.request("POST", "/api/tasks", headers={"Sec-Fetch-Site": "cross-site",
                                                                   "Content-Length": "99999999"}, raw=b"")
        self.assertEqual(status, 403)

    def test_compass_itself_typed_addresses_and_older_browsers_still_work(self):
        for headers in ({"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}, {}):
            with self.subTest(headers=headers):
                self.assertEqual(self.get("/api/backup/download", headers=headers)[0], 200)

    def test_the_page_itself_opens_from_a_link_on_another_site(self):
        for path in ("/", "/js/app.js"):
            self.assertEqual(self.get(path, headers={"Sec-Fetch-Site": "cross-site"})[0], 200, path)


class HealthAndBootstrapTests(ApiCase):
    def test_no_stored_checklist_value_can_break_bootstrap(self):
        for value in BAD_ONBOARDING:
            with self.subTest(value=value):
                conn = self.app.connect()
                try:
                    with conn:
                        db.write_setting(conn, "onboarding", value)
                finally:
                    conn.close()
                status = self.ok(self.get("/api/bootstrap"))["onboarding"]
                self.assertEqual((status["total"], len(status["items"])), (6, 6))

    def test_a_stored_value_nested_too_deeply_to_read_falls_back_to_the_default(self):
        conn = self.app.connect()
        try:
            with conn:
                conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('onboarding', ?)",
                             ("[" * 100_000 + "]" * 100_000,))
                self.assertEqual(len(db.get_settings(conn)["onboarding"]["items"]), 6)
        finally:
            conn.close()
        self.ok(self.get("/api/bootstrap"))

    def test_a_badly_shaped_checklist_is_refused(self):
        for value in (1, [1], {"items": 1}, {"items": [1]}, {"items": [{"key": ["x"]}]},
                      {"items": [{"key": "grades", "done": "yes"}]}, {"items": [], "dismissed": "no"}):
            with self.subTest(value=value):
                self.rejects(self.patch("/api/settings", {"onboarding": value}), 400, "onboarding")

    def test_the_checklist_keeps_only_its_known_keys_and_flags(self):
        sent = {"items": [{"key": "grades", "label": "x", "link": "javascript:alert(1)", "done": True},
                          {"key": "made_up", "done": True}], "dismissed": True, "other": 1}
        saved = self.ok(self.patch("/api/settings", {"onboarding": sent}))["onboarding"]
        self.assertEqual(saved, {"items": [{"key": "grades", "done": True}], "dismissed": True})
    def test_health(self):
        body = self.ok(self.get("/api/health"))
        self.assertEqual(body["ok"], True)
        self.assertIn("version", body)

    def test_bootstrap_shape(self):
        body = self.ok(self.get("/api/bootstrap"))
        self.assertEqual(set(body), {"settings", "courses", "people", "today", "now", "onboarding",
                                     "backups_dir", "data_damaged", "good_backup"})
        self.assertEqual(body["now"], "2026-10-18T09:00")
        self.assertEqual(len(body["courses"]), 9)
        self.assertEqual(body["settings"]["wake_time"], "08:00")
        self.assertEqual(body["today"]["date"], "2026-10-18")
        self.assertEqual(body["onboarding"]["total"], 6)
        self.assertEqual(len(body["onboarding"]["items"]), 6)

    def test_today_shape(self):
        body = self.ok(self.get("/api/today"))
        for key in ("date", "fixed", "free_slots", "free_min", "capacity_min", "load", "suggestions",
                    "optional_paused", "mvd", "overdue", "blocks", "plan", "upcoming", "risk", "picks",
                    "wrap", "mode", "now", "is_today"):
            self.assertIn(key, body)
        self.assertIsNone(body["plan"])
        self.assertEqual(set(body["suggestions"]), {"academic", "commitment", "optional"})
        item = body["suggestions"]["academic"][0]
        self.assertEqual(set(item), {"task", "score", "reasons", "course_code"})
        self.assertTrue(item["reasons"])
        self.assertEqual(len(body["risk"]), 9)
        self.assertEqual(self.ok(self.get("/api/today?date=2026-10-25"))["date"], "2026-10-25")
        self.rejects(self.get("/api/today?date=nonsense"), 400, "date")

    def test_calendar_items_shape_and_range(self):
        items = self.ok(self.get("/api/calendar?from=2026-10-18&to=2026-10-24"))
        keys = {i["source"] for i in items}
        self.assertTrue({"task", "event"} <= keys)
        workshop = [i for i in items if i["source"] == "event"][0]
        for field in ("key", "source", "ref_id", "title", "start", "end", "all_day", "category",
                      "course_id", "kind", "confirmed", "required", "attendance"):
            self.assertIn(field, workshop)
        self.assertEqual((workshop["all_day"], workshop["confirmed"]), (1, 0))
        self.rejects(self.get("/api/calendar?from=2026-10-18&to=2026-10-01"), 400)
        self.rejects(self.get("/api/calendar?from=2020-01-01&to=2026-10-01"), 400, "too long")
        self.assertIsInstance(self.ok(self.get("/api/calendar")), list)

    def test_risk_shape(self):
        rows = self.ok(self.get("/api/risk"))
        self.assertEqual(len(rows), 9)
        for field in ("course_id", "code", "level", "reasons", "absences", "absence_limit", "next_due"):
            self.assertIn(field, rows[0])

    def test_reminders(self):
        rows = self.ok(self.get("/api/reminders?hours=48"))
        self.assertTrue(rows)
        self.assertTrue({"key", "fire_at", "due", "title", "lead_min", "fired"} <= set(rows[0]))
        self.rejects(self.get("/api/reminders?hours=abc"), 400)
        self.rejects(self.get("/api/reminders?hours=100000"), 400)


class CrudTests(ApiCase):
    def test_task_lifecycle(self):
        created = self.new_task(title="Write notes", due="2026-10-20", consequence=4)
        self.assertEqual((created["due"], created["status"], created["source"]), ("2026-10-20T23:59", "todo", "manual"))
        tid = created["id"]
        self.assertEqual(self.ok(self.get(f"/api/tasks/{tid}"))["title"], "Write notes")
        saved = self.ok(self.patch(f"/api/tasks/{tid}", {"status": "doing", "owner": "Robin"}))
        self.assertEqual((saved["status"], saved["owner"]), ("doing", "Robin"))
        listed = self.ok(self.get("/api/tasks?status=doing"))
        self.assertIn(tid, [t["id"] for t in listed])
        self.assertEqual(self.ok(self.delete(f"/api/tasks/{tid}"))["deleted"], True)
        self.rejects(self.get(f"/api/tasks/{tid}"), 404)
        self.rejects(self.patch(f"/api/tasks/{tid}", {"status": "done"}), 404)
        self.rejects(self.delete(f"/api/tasks/{tid}"), 404)

    def test_filters(self):
        course = self.new_course("FILTER 1")
        a = self.new_task(title="filter a", course_id=course["id"])
        self.new_task(title="filter b")
        rows = self.ok(self.get(f"/api/tasks?course_id={course['id']}"))
        self.assertEqual([r["id"] for r in rows], [a["id"]])
        self.assertEqual(len(self.ok(self.get(f"/api/tasks?course_id={course['id']}&status=done"))), 0)
        self.assertEqual(len(self.ok(self.get("/api/tasks?limit=2"))), 2)
        self.rejects(self.get("/api/tasks?bogus=1"), 400, "bogus")
        self.rejects(self.get("/api/tasks?status=weird"), 400, "status")

    def test_scored_tasks(self):
        rows = self.ok(self.get("/api/tasks?scored=1&status=todo"))
        self.assertTrue(all("score" in r and r["reasons"] for r in rows))
        plain = self.ok(self.get("/api/tasks?limit=1"))[0]
        self.assertNotIn("score", plain)
        # score/reasons sent back by a client are ignored on save
        saved = self.ok(self.patch(f"/api/tasks/{rows[0]['id']}", {"score": 1, "reasons": [], "notes": "x"}))
        self.assertEqual(saved["notes"], "x")

    def test_validation_errors_are_400_with_messages(self):
        self.rejects(self.post("/api/tasks", {"category": "academic"}), 400, "title")
        self.rejects(self.post("/api/tasks", {"title": "x", "category": "nope"}), 400, "category")
        self.rejects(self.post("/api/tasks", {"title": "x", "category": "academic", "due": "soon"}), 400, "due")
        self.rejects(self.post("/api/tasks", {"title": "x", "category": "academic", "evil": 1}), 400, "unknown field")
        self.rejects(self.post("/api/tasks", {"title": "x", "category": "academic", "consequence": 9}), 400, "consequence")
        self.rejects(self.post("/api/tasks", {"title": "x", "category": "academic", "course_id": 99999}), 400, "does not exist")
        self.rejects(self.post("/api/tasks", raw=b"{not json", headers={"Content-Type": "application/json"}), 400, "json")
        self.rejects(self.post("/api/tasks", raw=b"[1,2]"), 400, "object")
        self.rejects(self.post("/api/tasks", raw=b""), 400)
        self.rejects(self.post("/api/events", {"title": "x", "start": "2026-10-18T10:00", "end": "2026-10-18T09:00"}), 400, "end")

    def test_events_with_weekly_days_decoded(self):
        ev = self.ok(self.post("/api/events", {
            "title": "SW 614 lecture", "kind": "lecture", "start": "2026-10-18T10:00", "end": "2026-10-18T10:50",
            "recurrence": "weekly", "days_of_week": [2, 0]}), 201)
        self.assertEqual(ev["days_of_week"], [0, 2])
        self.assertEqual((ev["required"], ev["confirmed"]), (1, 1))
        self.assertEqual(self.ok(self.get(f"/api/events/{ev['id']}"))["days_of_week"], [0, 2])
        self.rejects(self.post("/api/events", {"title": "x", "start": "2026-10-18T10:00", "end": "2026-10-18T11:00",
                                            "recurrence": "weekly"}), 400, "days_of_week")
        self.rejects(self.post("/api/events", {"title": "x", "start": "2026-10-18T10:00", "end": "2026-10-18T11:00",
                                            "recurrence": "weekly", "days_of_week": [7]}), 400, "days")

    def test_other_collections(self):
        person = self.ok(self.post("/api/people", {"name": "Test Person", "role": "Director"}), 201)
        decision = self.ok(self.post("/api/decisions", {"title": "Do it", "owner_id": person["id"],
                                                        "needs_president": True}), 201)
        self.assertEqual((decision["needs_president"], decision["portfolio"], decision["status"]),
                         (1, "", "open"))
        kept = self.ok(self.post("/api/decisions", {"title": "x", "portfolio": "Events"}), 201)
        self.assertEqual(kept["portfolio"], "Events")        # any team name: the list lives in settings.club
        opp = self.ok(self.post("/api/opportunities", {"title": "Hackathon", "est_hours": 6, "goal_fit": 4}), 201)
        self.assertEqual(opp["decision"], "pending")
        res = self.ok(self.post("/api/resources", {"title": "Guide", "path": "D:\\x\\guide.html", "kind": "guide"}), 201)
        self.assertEqual(res["kind"], "guide")
        self.assertEqual(self.ok(self.get("/api/resources"))[0]["id"], res["id"])

    def test_assessment_and_cascade(self):
        course = self.new_course("CASC 1")
        a = self.ok(self.post("/api/assessments", {"course_id": course["id"], "title": "Quiz 1", "due": "2026-10-30",
                                                   "type": "quiz", "weight": 5}), 201)
        self.assertEqual((a["due"], a["status"], a["recoverable"]), ("2026-10-30T23:59", "upcoming", "unknown"))
        self.ok(self.delete(f"/api/courses/{course['id']}"))
        self.rejects(self.get(f"/api/assessments/{a['id']}"), 404)

    def test_unknown_routes_and_methods(self):
        self.rejects(self.get("/api/nothing"), 404, "not found")
        self.rejects(self.request("PUT", "/api/tasks/1", {"title": "x"}), 405)
        self.rejects(self.request("DELETE", "/api/health"), 405)
        self.rejects(self.get("/api/tasks/abc"), 404)

    def test_settings(self):
        s = self.ok(self.get("/api/settings"))
        self.assertEqual(s["buffer_min"], 15)
        s = self.ok(self.patch("/api/settings", {"buffer_min": 10, "theme": "dark"}))
        self.assertEqual((s["buffer_min"], s["theme"]), (10, "dark"))
        self.assertEqual(self.ok(self.get("/api/settings"))["buffer_min"], 10)
        self.rejects(self.patch("/api/settings", {"buffer_min": "lots"}), 400, "buffer_min")
        self.rejects(self.patch("/api/settings", {"nope": 1}), 400, "unknown setting")
        self.ok(self.patch("/api/settings", {"buffer_min": 15, "theme": "auto"}))


class TaskActionTests(ApiCase):
    def test_completing_a_weekly_task_creates_the_next_instance(self):
        task = self.new_task(title="Weekly thing", category="research", recur="weekly", recur_dow=4,
                             due="2026-10-22T17:00", planned_date="2026-10-22")
        out = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["completed_at"], "2026-10-18T09:00")
        nxt = out["next_task"]
        self.assertEqual((nxt["status"], nxt["planned_date"], nxt["due"], nxt["recur_dow"], nxt["title"]),
                         ("todo", "2026-10-29", "2026-10-29T17:00", 4, "Weekly thing"))
        again = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertIsNone(again["next_task"])                            # no duplicate instance
        titles = [t for t in self.ok(self.get("/api/tasks?title=Weekly%20thing"))]
        self.assertEqual(len(titles), 2)

    def test_completing_a_normal_task(self):
        task = self.new_task()
        out = self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.assertEqual((out["status"], out["next_task"]), ("done", None))
        self.rejects(self.post("/api/tasks/99999/complete"), 404)

    def test_reschedule_three_times_needs_rethink(self):
        task = self.new_task(title="Stubborn", due="2026-11-30", estimate_min=30)
        first = self.ok(self.post(f"/api/tasks/{task['id']}/reschedule"))
        self.assertEqual(first["reschedule"]["date"], first["planned_date"])
        self.assertEqual((first["reschedule_count"], first["reschedule"]["needs_rethink"]), (1, False))
        second = self.ok(self.post(f"/api/tasks/{task['id']}/miss"))
        self.assertTrue(second["missed"])
        self.assertEqual(second["reschedule_count"], 2)
        third = self.ok(self.post(f"/api/tasks/{task['id']}/reschedule", {"to_date": "2026-10-27"}))
        self.assertEqual((third["planned_date"], third["reschedule_count"]), ("2026-10-27", 3))
        self.assertTrue(third["reschedule"]["needs_rethink"])
        self.assertEqual([o["action"] for o in third["reschedule"]["options"]], ["split", "drop", "ask_for_help"])

    def test_reschedule_never_stacks_more_than_three(self):
        tasks = [self.new_task(title=f"Pile {i}", due="2026-12-01") for i in range(5)]
        dates = [self.ok(self.post(f"/api/tasks/{t['id']}/reschedule"))["planned_date"] for t in tasks]
        counts = {}
        for d in dates:
            counts[d] = counts.get(d, 0) + 1
        self.assertTrue(all(n <= 3 for n in counts.values()), counts)

    def test_reschedule_validation(self):
        task = self.new_task()
        self.rejects(self.post(f"/api/tasks/{task['id']}/reschedule", {"to_date": "someday"}), 400, "date")
        self.ok(self.post(f"/api/tasks/{task['id']}/complete"))
        self.rejects(self.post(f"/api/tasks/{task['id']}/reschedule"), 409, "done")


class DayPlanAttendanceTests(ApiCase):
    def test_day_plan_partial_put(self):
        t = self.new_task(title="Plan me")
        plan = self.ok(self.request("PUT", "/api/dayplans/2026-10-19", {"academic_task_id": t["id"]}))
        self.assertEqual((plan["date"], plan["academic_task_id"], plan["mode"]), ("2026-10-19", t["id"], "normal"))
        plan = self.ok(self.request("PUT", "/api/dayplans/2026-10-19", {"mode": "mvd", "energy": 2}))
        self.assertEqual((plan["academic_task_id"], plan["mode"], plan["energy"]), (t["id"], "mvd", 2))
        self.assertEqual(self.ok(self.get("/api/dayplans/2026-10-19"))["mode"], "mvd")
        today = self.ok(self.get("/api/today?date=2026-10-19"))
        self.assertEqual(today["plan"]["mode"], "mvd")
        self.assertEqual(today["picks"]["academic"]["task"]["id"], t["id"])
        self.rejects(self.request("PUT", "/api/dayplans/not-a-date", {}), 400, "date")
        self.rejects(self.request("PUT", "/api/dayplans/2026-10-19", {"energy": 9}), 400, "energy")
        self.rejects(self.request("PUT", "/api/dayplans/2026-10-19", {"academic_task_id": 99999}), 400)

    def test_attendance_and_risk(self):
        course = self.new_course("ATT 101", absence_limit=4, absences_baseline=2)
        lecture = self.ok(self.post("/api/events", {
            "title": "ATT lecture", "kind": "lecture", "course_id": course["id"],
            "start": "2026-10-18T13:00", "end": "2026-10-18T13:50",
            "recurrence": "weekly", "days_of_week": [0, 1]}), 201)
        row = self.ok(self.request("PUT", "/api/attendance", {"event_id": lecture["id"], "date": "2026-10-18", "status": "absent"}))
        self.assertEqual(row["status"], "absent")
        row = self.ok(self.request("PUT", "/api/attendance", {"event_id": lecture["id"], "date": "2026-10-19", "status": "absent"}))
        # switching a status updates instead of duplicating
        self.ok(self.request("PUT", "/api/attendance", {"event_id": lecture["id"], "date": "2026-10-19", "status": "late"}))
        rows = self.ok(self.get(f"/api/attendance?course_id={course['id']}"))
        self.assertEqual(sorted((r["date"], r["status"]) for r in rows), [("2026-10-18", "absent"), ("2026-10-19", "late")])
        risk = [r for r in self.ok(self.get("/api/risk")) if r["code"] == "ATT 101"][0]
        self.assertEqual((risk["absences"], risk["absence_limit"]), (3, 4))
        self.assertEqual(risk["level"], "high")            # 3/4 = 75% of the limit
        self.ok(self.request("PUT", "/api/attendance", {"event_id": lecture["id"], "date": "2026-10-19", "status": "absent"}))
        risk = [r for r in self.ok(self.get("/api/risk")) if r["code"] == "ATT 101"][0]
        self.assertEqual((risk["absences"], risk["level"]), (4, "critical"))
        calendar = self.ok(self.get("/api/calendar?from=2026-10-18&to=2026-10-19"))
        att = {i["key"]: i["attendance"] for i in calendar if i["source"] == "event" and i["ref_id"] == lecture["id"]}
        self.assertEqual(att, {f"event:{lecture['id']}:2026-10-18": "absent", f"event:{lecture['id']}:2026-10-19": "absent"})
        self.ok(self.delete(f"/api/attendance?event_id={lecture['id']}&date=2026-10-19"))
        self.rejects(self.delete(f"/api/attendance?event_id={lecture['id']}&date=2026-10-19"), 404)

    def test_a_mark_on_a_day_the_class_no_longer_meets_can_still_be_corrected(self):
        lecture = self.ok(self.post("/api/events", {
            "title": "Moved lecture", "kind": "lecture", "start": "2026-10-18T13:00", "end": "2026-10-18T13:50",
            "recurrence": "weekly", "days_of_week": [0]}), 201)
        mark = {"event_id": lecture["id"], "date": "2026-10-18", "status": "absent"}
        self.ok(self.request("PUT", "/api/attendance", mark))
        self.ok(self.request("PATCH", f"/api/events/{lecture['id']}", {"days_of_week": [2]}))
        row = self.ok(self.request("PUT", "/api/attendance", dict(mark, status="excused")))
        self.assertEqual((row["date"], row["status"]), ("2026-10-18", "excused"))
        # a new mark there is still refused: there is no such class
        self.rejects(self.request("PUT", "/api/attendance", dict(mark, date="2026-10-25")), 400, "no occurrence")

    def test_attendance_validation(self):
        lecture = self.ok(self.post("/api/events", {
            "title": "Val lecture", "kind": "lecture", "start": "2026-10-18T13:00", "end": "2026-10-18T13:50",
            "recurrence": "weekly", "days_of_week": [0]}), 201)
        self.rejects(self.request("PUT", "/api/attendance", {"event_id": lecture["id"], "date": "2026-10-20", "status": "present"}), 400, "no occurrence")
        self.rejects(self.request("PUT", "/api/attendance", {"event_id": lecture["id"], "date": "2026-10-18", "status": "maybe"}), 400, "status")
        self.rejects(self.request("PUT", "/api/attendance", {"event_id": 99999, "date": "2026-10-18", "status": "present"}), 404)
        self.rejects(self.request("PUT", "/api/attendance", {"date": "2026-10-18", "status": "present"}), 400, "event_id")


class FocusStatsFlashcardTests(ApiCase):
    def test_focus_session_and_week_stats(self):
        course = self.new_course("FOC 101")
        task = self.new_task(title="Focus task", course_id=course["id"])
        session = self.ok(self.post("/api/focus", {"task_id": task["id"], "minutes": 25, "planned_minutes": 25,
                                                   "completed": True, "started_at": "2026-10-18T08:30"}), 201)
        self.assertEqual((session["category"], session["course_id"], session["completed"]), ("academic", course["id"], 1))
        listed = self.ok(self.get("/api/focus?from=2026-10-18&to=2026-10-18"))
        self.assertIn(session["id"], [s["id"] for s in listed])
        self.assertEqual(self.ok(self.get("/api/focus?from=2026-10-19"))[0:0], [])
        stats = self.ok(self.get("/api/stats/week?start=2026-10-18"))
        for key in ("week_start", "week_end", "focus", "targets", "planning", "tasks", "attendance"):
            self.assertIn(key, stats)
        self.assertGreaterEqual(stats["focus"]["by_category"]["academic"], 25)
        self.assertEqual(stats["week_start"], "2026-10-18")
        # any date in the week gives the same week
        self.assertEqual(self.ok(self.get("/api/stats/week?start=2026-10-21"))["week_start"], "2026-10-18")
        self.rejects(self.post("/api/focus", {"minutes": -5}), 400, "minutes")
        self.rejects(self.post("/api/focus", {"task_id": 99999, "minutes": 5}), 404)
        self.ok(self.delete(f"/api/focus/{session['id']}"))

    def test_flashcards_import_due_review(self):
        out = self.ok(self.post("/api/flashcards/import", {
            "deck": "FLASH 1", "text": "What is a process? | A running program\n\nbad line\nTLB | Cache for page table entries\n |x"}), 201)
        self.assertEqual((out["created"], len(out["skipped"])), (2, 2))
        due = self.ok(self.get("/api/flashcards/due?deck=FLASH%201"))
        self.assertEqual(len(due), 2)
        self.assertEqual(self.ok(self.get("/api/flashcards/due?deck=NOPE")), [])
        decks = {d["deck"]: d for d in self.ok(self.get("/api/flashcards/decks"))}
        self.assertEqual((decks["FLASH 1"]["total"], decks["FLASH 1"]["due"], decks["FLASH 1"]["new"]), (2, 2, 2))
        card = due[0]
        good = self.ok(self.post(f"/api/flashcards/{card['id']}/review", {"grade": 2}))
        self.assertEqual((good["interval_days"], good["reps"], good["due"]), (1, 1, "2026-10-19"))
        good = self.ok(self.post(f"/api/flashcards/{card['id']}/review", {"grade": 2}))
        self.assertEqual((good["interval_days"], good["due"]), (6, "2026-10-24"))
        again = self.ok(self.post(f"/api/flashcards/{card['id']}/review", {"grade": 0}))
        self.assertEqual((again["reps"], again["lapses"], again["due"]), (0, 1, "2026-10-18"))
        self.assertEqual(len(self.ok(self.get("/api/flashcards/due?deck=FLASH%201"))), 2)
        self.rejects(self.post(f"/api/flashcards/{card['id']}/review", {"grade": 5}), 400, "grade")
        self.rejects(self.post(f"/api/flashcards/{card['id']}/review", {}), 400, "grade")
        self.rejects(self.post("/api/flashcards/99999/review", {"grade": 2}), 404)
        self.rejects(self.post("/api/flashcards/import", {"deck": "", "text": "a | b"}), 400, "deck")
        # still available through generic CRUD
        self.assertEqual(self.ok(self.get(f"/api/flashcards/{card['id']}"))["deck"], "FLASH 1")


class ReviewOpportunityTests(ApiCase):
    def test_a_week_that_starts_on_saturday(self):
        before = self.ok(self.get("/api/settings"))["week_start"]
        self.addCleanup(self.patch, "/api/settings", {"week_start": before})
        self.ok(self.patch("/api/settings", {"week_start": 6}))
        self.assertEqual(self.ok(self.get("/api/stats/week?start=2026-10-21"))["week_start"], "2026-10-17")
        self.assertEqual(self.ok(self.get("/api/reviews/2026-10-17"))["week_start"], "2026-10-17")
        self.rejects(self.request("PUT", "/api/reviews/2026-10-18", {}), 400, "saturday")
        self.rejects(self.patch("/api/settings", {"week_start": 3}), 400, "week_start")

    def test_reviews(self):
        blank = self.ok(self.get("/api/reviews/2026-10-11"))
        self.assertEqual((blank["id"], blank["answers"]), (None, {}))
        saved = self.ok(self.request("PUT", "/api/reviews/2026-10-11", {"answers": {"q1": "Tired", "q2": "OK"}, "stop_doing": "Late nights"}))
        self.assertEqual((saved["week_start"], saved["answers"]["q1"], saved["stop_doing"]), ("2026-10-11", "Tired", "Late nights"))
        again = self.ok(self.request("PUT", "/api/reviews/2026-10-11", {"answers": {"q1": "Better"}}))
        self.assertEqual((again["id"], again["answers"], again["stop_doing"]), (saved["id"], {"q1": "Better"}, "Late nights"))
        self.assertEqual(self.ok(self.get("/api/reviews/2026-10-11"))["answers"], {"q1": "Better"})
        self.assertEqual([r["week_start"] for r in self.ok(self.get("/api/reviews"))], ["2026-10-11"])
        self.rejects(self.request("PUT", "/api/reviews/2026-10-12", {}), 400, "sunday")
        self.rejects(self.request("PUT", "/api/reviews/2026-10-11", {"answers": {"q99": "x"}}), 400, "q99")
        self.rejects(self.get("/api/reviews/garbage"), 400)

    def test_prefill(self):
        out = self.ok(self.get("/api/reviews/2026-10-11/prefill"))
        for key in ("at_risk_courses", "unresolved", "next_week_deadlines", "research_due",
                    "president_decisions", "delegable", "sleep_proxy", "stats", "question_facts"):
            self.assertIn(key, out)
        self.assertEqual(len(out["at_risk_courses"]["needs_audit"]), 9)
        self.assertEqual(len(out["president_decisions"]), 1)

    def test_gate(self):
        opp = self.ok(self.post("/api/opportunities", {"title": "Big thing", "est_hours": 10, "goal_fit": 2}), 201)
        out = self.ok(self.post(f"/api/opportunities/{opp['id']}/gate"))
        self.assertIn(out["verdict"], ("accept_ok", "wait", "decline_recommended"))
        self.assertEqual(out["opportunity_id"], opp["id"])
        self.assertTrue(out["reasons"])
        self.rejects(self.post("/api/opportunities/99999/gate"), 404)


class IcsApiTests(ApiCase):
    @staticmethod
    def text(tag, code):
        return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:%s-1@moodle.example\r\n"
                "SUMMARY:Quiz 7 closes\r\nDTSTART:20261029T090000Z\r\nCATEGORIES:%s - Course\r\nEND:VEVENT\r\n"
                "BEGIN:VEVENT\r\nUID:%s-2@moodle.example\r\nSUMMARY:Mystery task\r\nDTSTART:20261030T090000Z\r\n"
                "END:VEVENT\r\nEND:VCALENDAR\r\n") % (tag, code, tag)

    def test_import_is_idempotent_and_updates(self):
        text = self.text("idem", "ICS 777")
        course = self.new_course("ICS 777")
        first = self.ok(self.post("/api/import/ics", {"text": text}))
        self.assertEqual((first["created"], first["updated"], first["skipped"]), (1, 0, 0))
        self.assertEqual([u["uid"] for u in first["unmatched"]], ["idem-2@moodle.example"])
        quiz = self.ok(self.get(f"/api/assessments?course_id={course['id']}"))[0]
        self.assertEqual((quiz["title"], quiz["type"], quiz["due"], quiz["uid"]),
                         ("Quiz 7", "quiz", "2026-10-29T12:00", "idem-1@moodle.example"))
        second = self.ok(self.post("/api/import/ics", {"text": text}))
        self.assertEqual((second["created"], second["updated"], second["skipped"]), (0, 0, 1))
        self.assertEqual(len(self.ok(self.get(f"/api/assessments?course_id={course['id']}"))), 1)
        self.patch(f"/api/assessments/{quiz['id']}", {"status": "graded", "score": 9, "max_score": 10})
        moved = text.replace("20261029T090000Z", "20261030T090000Z")
        third = self.ok(self.post("/api/import/ics", {"text": moved}))
        self.assertEqual((third["created"], third["updated"]), (0, 1))
        kept = self.ok(self.get(f"/api/assessments/{quiz['id']}"))
        self.assertEqual((kept["due"], kept["status"], kept["score"]), ("2026-10-30T12:00", "graded", 9))

    def test_default_course_for_unmatched(self):
        course = self.new_course("ICS 888")
        text = self.text("dflt", "ICS 999")
        out = self.ok(self.post("/api/import/ics", {"text": text, "course_id": course["id"]}))
        self.assertEqual((out["created"], out["unmatched"]), (2, []))
        self.rejects(self.post("/api/import/ics", {"text": text, "course_id": 99999}), 404)

    def test_import_validation(self):
        self.rejects(self.post("/api/import/ics", {"text": "hello"}), 400, "text")
        self.rejects(self.post("/api/import/ics", {}), 400, "text")

    @staticmethod
    def weekly(tag, code):
        """A weekly class (Mondays 09:00) and a weekly quiz (Tuesdays), four times each from 2 November 2026."""
        return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
                "BEGIN:VEVENT\r\nUID:%s-class@x\r\nSUMMARY:%s Tutorial\r\nDTSTART:20261102T090000\r\n"
                "DTEND:20261102T100000\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\nEXDATE:20261109T090000\r\nEND:VEVENT\r\n"
                "BEGIN:VEVENT\r\nUID:%s-class@x\r\nRECURRENCE-ID:20261116T090000\r\nSUMMARY:%s Tutorial\r\n"
                "DTSTART:20261117T140000\r\nDTEND:20261117T150000\r\nEND:VEVENT\r\n"
                "BEGIN:VEVENT\r\nUID:%s-quiz@x\r\nSUMMARY:%s Quiz\r\nDTSTART:20261103T110000\r\n"
                "RRULE:FREQ=WEEKLY;COUNT=4\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n") % (tag, code, tag, code, tag, code)

    def classes_of(self, course):
        return [e for e in self.ok(self.get("/api/events")) if e["course_id"] == course["id"]]

    def test_weekly_series_are_expanded_once(self):
        course = self.new_course("ICS 555")
        text = self.weekly("wk", "ICS 555")
        first = self.ok(self.post("/api/import/ics", {"text": text}))
        self.assertEqual((first["created"], first["classes"], first["repeating"], first["skipped"]), (5, 1, 0, 0))
        event, = self.classes_of(course)
        self.assertEqual((event["recurrence"], event["days_of_week"], event["repeat_until"], event["required"],
                          event["source_uid"]), ("weekly", [1], "2026-11-23", 1, "wk-class@x"))
        shown = [(i["start"], i["source"]) for i in self.ok(self.get("/api/calendar?from=2026-11-01&to=2026-11-28"))
                 if i["course_id"] == course["id"] and i["source"] == "event" and not i.get("skipped")]
        self.assertEqual([s for s, _ in shown], ["2026-11-02T09:00", "2026-11-17T14:00", "2026-11-23T09:00"])
        quizzes = self.ok(self.get(f"/api/assessments?course_id={course['id']}"))
        self.assertEqual([q["due"] for q in quizzes], ["2026-11-03T11:00", "2026-11-10T11:00", "2026-11-17T11:00",
                                                       "2026-11-24T11:00"])

        again = self.ok(self.post("/api/import/ics", {"text": text}))
        self.assertEqual((again["created"], again["updated"], again["classes"], again["classes_kept"]), (0, 0, 0, 1))
        self.assertEqual(len(self.classes_of(course)), 1)
        self.assertEqual(len(self.ok(self.get(f"/api/assessments?course_id={course['id']}"))), 4)

    def test_what_the_user_changed_in_a_class_survives_a_second_import(self):
        course = self.new_course("ICS 556")
        text = self.weekly("kept", "ICS 556")
        self.ok(self.post("/api/import/ics", {"text": text}))
        event, = self.classes_of(course)
        self.patch(f"/api/events/{event['id']}", {"title": "My tutorial", "source_uid": "forged"})
        self.delete(f"/api/events/{event['id']}/occurrences/2026-11-09")        # that day does happen after all
        self.ok(self.post("/api/import/ics", {"text": text}))
        kept, = self.classes_of(course)
        self.assertEqual((kept["title"], kept["source_uid"]), ("My tutorial", "kept-class@x"))
        days = [i["start"][:10] for i in self.ok(self.get("/api/calendar?from=2026-11-08&to=2026-11-14"))
                if i["course_id"] == course["id"] and i["source"] == "event"]
        self.assertEqual(days, ["2026-11-09"])

    def test_export(self):
        status, body, resp = self.get("/api/export.ics?scope=academic")
        self.assertEqual(status, 200)
        self.assertTrue(resp.getheader("Content-Type").startswith("text/calendar"))
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        self.assertTrue(body.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertIn("BEGIN:VALARM", body)
        status, body, _ = self.get("/api/export.ics")
        self.assertEqual(status, 200)
        self.assertIn("compass-event-", body)          # the tentative workshop is in scope=all
        self.rejects(self.get("/api/export.ics?scope=nope"), 400, "scope")

    def test_export_names_stay_and_importing_it_back_adds_nothing(self):
        def uids():
            status, body, _ = self.get("/api/export.ics")
            self.assertEqual(status, 200)
            return body, [line for line in body.split("\r\n") if line.startswith("UID:")]
        text, first = uids()
        self.assertTrue(first)
        self.assertEqual(uids()[1], first)          # the names are kept in the database, not made anew
        tally = self.ok(self.post("/api/import/ics", {"text": text}))
        self.assertEqual((tally["created"], tally["updated"]), (0, 0))


class SecurityTests(ApiCase):
    def test_write_without_header_is_rejected(self):
        status, body, _ = self.request("POST", "/api/tasks", {"title": "x", "category": "academic"}, write_header=False)
        self.assertEqual(status, 403)
        self.assertIn("X-Compass", body["error"])
        for method in ("PATCH", "PUT", "DELETE"):
            self.assertEqual(self.request(method, "/api/tasks/1", {"title": "x"}, write_header=False)[0], 403)
        self.assertEqual(self.request("POST", "/api/tasks", {"title": "x"}, headers={"X-Compass": "0"})[0], 403)

    def test_a_bad_caller_is_refused_before_its_body_is_read(self):
        import socket
        # Content-Length says 99 MB but no body is ever sent: a server that reads first would hang until the timeout.
        evil = "X-Compass: 1\r\nOrigin: http://evil.example\r\n"
        for extra, expected in (("", 403), (evil, 403), ("X-Compass: 1\r\n", 413)):
            with self.subTest(extra=extra):
                head = (f"POST /api/tasks HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n{extra}"
                        "Content-Type: application/json\r\nContent-Length: 99999999\r\n\r\n")
                with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
                    sock.sendall(head.encode())
                    reply = sock.recv(4096).decode("latin-1")
                self.assertIn(f" {expected} ", reply.split("\r\n")[0])

    def test_reads_do_not_need_the_header(self):
        self.assertEqual(self.get("/api/health")[0], 200)

    def test_foreign_origin_is_rejected(self):
        body = {"title": "csrf", "category": "academic"}
        for origin in ("http://evil.example", "https://127.0.0.1:%d" % self.port, "null",
                       "http://127.0.0.1:1", "http://localhost.evil.example:%d" % self.port):
            status, _, _ = self.request("POST", "/api/tasks", body, headers={"Origin": origin})
            self.assertEqual(status, 403, origin)
        self.assertEqual(len(self.ok(self.get("/api/tasks?title=csrf"))), 0)

    def test_own_origins_are_accepted(self):
        body = {"title": "same-origin", "category": "academic"}
        for origin in (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"):
            self.assertEqual(self.request("POST", "/api/tasks", body, headers={"Origin": origin})[0], 201, origin)

    def test_no_cors_headers_and_options_refused(self):
        status, _, resp = self.get("/api/health", headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 200)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        status, _, resp = self.request("OPTIONS", "/api/tasks", write_header=False)
        self.assertEqual(status, 405)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))

    def test_unexpected_host_header_is_rejected(self):
        self.assertEqual(self.get("/api/health", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.get("/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.get("/api/health", headers={"Host": f"localhost:{self.port}"})[0], 200)

    def test_server_binds_loopback_only(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")

    def test_errors_are_json_without_tracebacks(self):
        with mock.patch.object(api, "ROUTES", [("GET", api.re.compile(r"/api/boom"), lambda rq: 1 / 0)]):
            with mock.patch("traceback.print_exc"):
                status, body, _ = self.get("/api/boom")
        self.assertEqual(status, 500)
        self.assertNotIn("Traceback", json.dumps(body))


class OpenTests(ApiCase):
    def setUp(self):
        self.folder = self.root / "allowed"
        (self.folder / "sub").mkdir(parents=True, exist_ok=True)
        self.guide = self.folder / "sub" / "guide.html"
        self.guide.write_text("<p>guide</p>", encoding="utf-8")
        (self.folder / "run.bat").write_text("echo hi", encoding="utf-8")
        self.ok(self.patch("/api/settings", {"allowed_roots": [str(self.folder)]}))
        self.addCleanup(lambda: self.ok(self.patch("/api/settings", {"allowed_roots": ["D:\\Courses"]})))

    def test_open_inside_allowed_root(self):
        with mock.patch("os.startfile", create=True) as startfile:
            out = self.ok(self.post("/api/open", {"path": str(self.guide)}))
            startfile.assert_called_once_with(os.path.realpath(self.guide))
        self.assertEqual(out["opened"], os.path.realpath(self.guide))

    def test_open_rejects_outside_traversal_and_missing(self):
        outside = self.root / "outside.txt"
        sneaky = str(self.folder / ".." / "outside.txt")
        with mock.patch("os.startfile", create=True) as startfile:
            self.rejects(self.post("/api/open", {"path": str(outside)}), 403, "allowed")
            self.rejects(self.post("/api/open", {"path": sneaky}), 403, "allowed")
            self.rejects(self.post("/api/open", {"path": "C:\\Windows\\System32\\calc.exe"}), 403)
            self.rejects(self.post("/api/open", {"path": str(self.folder / "run.bat")}), 403, "scripts")
            self.rejects(self.post("/api/open", {"path": str(self.folder / "nope.pdf")}), 404)
            self.rejects(self.post("/api/open", {}), 400)
            self.rejects(self.post("/api/open", {"path": 5}), 400)
            startfile.assert_not_called()

    def test_course_folder_paths_are_allowed_roots_too(self):
        folder = self.root / "course-folder"
        folder.mkdir(exist_ok=True)
        note = folder / "notes.md"
        note.write_text("x", encoding="utf-8")
        self.new_course("OPEN 1", folder_path=str(folder))
        with mock.patch("os.startfile", create=True) as startfile:
            self.ok(self.post("/api/open", {"path": str(note)}))
            startfile.assert_called_once()

    def test_open_requires_the_header(self):
        with mock.patch("os.startfile", create=True) as startfile:
            status, _, _ = self.request("POST", "/api/open", {"path": str(self.guide)}, write_header=False)
            self.assertEqual(status, 403)
            startfile.assert_not_called()

    def test_scan(self):
        folder = self.root / "scan-folder"
        folder.mkdir(exist_ok=True)
        (folder / "study guide.html").write_text("x", encoding="utf-8")
        (folder / "other.txt").write_text("x", encoding="utf-8")
        course = self.new_course("SCAN 1", folder_path=str(folder))
        files = self.ok(self.get(f"/api/resources/scan?course_id={course['id']}"))
        self.assertEqual([f["name"] for f in files], ["study guide.html"])
        self.assertTrue({"name", "path", "rel", "ext", "size", "modified"} <= set(files[0]))
        self.rejects(self.get("/api/resources/scan"), 400, "course_id")
        self.rejects(self.get("/api/resources/scan?course_id=99999"), 404)
        empty = self.new_course("SCAN 2")
        self.assertEqual(self.ok(self.get(f"/api/resources/scan?course_id={empty['id']}")), [])


class BackupTests(ApiCase):
    def test_backup_endpoint(self):
        out = self.ok(self.post("/api/backup"))
        self.assertTrue(Path(out["path"]).is_file())
        self.assertEqual(Path(out["path"]).parent, self.root / "backups")


class StaticTests(ApiCase):
    def test_index_and_assets(self):
        status, body, resp = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("Compass", body)
        self.assertEqual(resp.getheader("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")
        status, _, resp = self.get("/js/app.js")
        self.assertEqual((status, resp.getheader("Content-Type")), (200, "text/javascript; charset=utf-8"))
        status, _, resp = self.get("/css/app.css")
        self.assertEqual((status, resp.getheader("Content-Type")), (200, "text/css; charset=utf-8"))
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")
        self.assertEqual(self.get("/js/data.json")[2].getheader("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(self.get("/index.html")[0], 200)

    def test_head_request(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("HEAD", "/js/app.js")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.read(), b"")
        self.assertEqual(int(resp.getheader("Content-Length")), len("export const x = 1;"))
        conn.close()

    def test_missing_files(self):
        self.assertEqual(self.get("/js/nope.js")[0], 404)
        self.assertEqual(self.get("/js/")[0], 404)
        self.assertEqual(self.get("/css")[0], 404)

    def test_directory_traversal_is_rejected(self):
        attempts = ["/js/../../outside.txt", "/../outside.txt", "/js/../../app/server.py",
                    "/%2e%2e/outside.txt", "/js/%2e%2e/%2e%2e/outside.txt", "/..%2foutside.txt",
                    "/js/..%5c..%5coutside.txt", "/js\\..\\..\\outside.txt", "/%2e%2e%5coutside.txt",
                    "//outside.txt", "/js/%00.js", "/C:/Windows/win.ini", "/.secret", "/js/./app.js"]
        for path in attempts:
            status, body, _ = self.get(path)
            self.assertIn(status, (400, 403, 404), path)
            self.assertNotIn("private", str(body), path)
            self.assertNotIn("hidden", str(body), path)

    def test_static_rejects_writes(self):
        self.assertEqual(self.request("POST", "/index.html", {})[0], 405)


if __name__ == "__main__":
    unittest.main()
