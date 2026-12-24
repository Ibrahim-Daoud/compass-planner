"""The alerts and runway routes: Windows notifications, Start with Windows, the test button, the one-time plan."""

from datetime import datetime
from unittest import mock

from app import db, winnotify
from tests.test_api import ApiCase
from tests.test_winnotify import FakeRunner


class AlertsCase(ApiCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.approved = {}
        cls.runner = FakeRunner()
        cls.shell = winnotify.Shell(programs=cls.root / "Programs", startup=cls.root / "Programs" / "Startup",
                                    launcher=cls.root / "Compass.vbs", runner=cls.runner,
                                    approved=lambda name: cls.approved.get(name), windows=True)
        (cls.root / "Compass.vbs").write_text("' launcher", encoding="utf-8")
        cls.app.shell = cls.shell

    def setUp(self):
        self.runner.calls.clear()
        self.runner.code, self.runner.why, self.runner.make, self.runner.boom = 0, "", True, None
        self.approved.clear()
        self.app.shell = self.shell
        self.shell.remove_start_menu()
        self.shell.remove_startup()
        self.ok(self.patch("/api/settings", {"windows_notifications": False}))

    def status(self):
        return self.ok(self.get("/api/alerts"))


class StatusTests(AlertsCase):
    def test_the_shape_before_anything_is_turned_on(self):
        s = self.status()
        self.assertEqual(set(s), {"windows", "startup", "recent", "runway", "host"})
        self.assertEqual(s["windows"], {"enabled": False, "available": True, "shortcut": False, "active": False,
                                        "last": None, "message": ""})
        self.assertEqual((s["startup"]["state"], s["startup"]["exists"]), ("off", False))
        self.assertEqual(s["recent"], [])
        self.assertEqual(s["runway"], {"count": 0, "items": []})

    def test_nothing_is_created_by_reading_the_status(self):
        self.status()
        self.assertEqual(self.runner.calls, [])
        self.assertFalse(self.shell.start_menu_exists())
        self.assertFalse(self.shell.startup_path().exists())

    def test_without_a_shell_everything_says_unavailable(self):
        self.app.shell = None
        s = self.status()
        self.assertEqual(s["startup"]["state"], "unavailable")
        self.assertFalse(s["windows"]["available"])
        self.rejects(self.post("/api/alerts/windows", {"on": True}), 409, "not set up")
        self.rejects(self.post("/api/alerts/startup", {"on": True}), 409, "not set up")
        self.rejects(self.post("/api/alerts/test"), 409, "not set up")

    def test_the_setting_is_validated(self):
        self.rejects(self.patch("/api/settings", {"windows_notifications": "yes"}), 400, "true or false")
        self.assertIs(self.ok(self.get("/api/settings"))["windows_notifications"], False)


class WindowsNotificationsTests(AlertsCase):
    def test_turn_on_makes_the_start_menu_shortcut_and_saves_the_setting(self):
        s = self.ok(self.post("/api/alerts/windows", {"on": True}))
        self.assertTrue(self.shell.start_menu_exists())
        self.assertEqual((s["windows"]["enabled"], s["windows"]["shortcut"], s["windows"]["active"]), (True, True, True))
        self.assertTrue(self.ok(self.get("/api/settings"))["windows_notifications"])
        self.assertEqual(self.runner.calls[0][1]["COMPASS_AUMID"], "Compass.StudyPlanner")
        self.assertFalse(self.shell.startup_path().exists())                 # Start with Windows is a separate switch

    def test_turn_off_removes_it_and_saves_the_setting(self):
        self.ok(self.post("/api/alerts/windows", {"on": True}))
        s = self.ok(self.post("/api/alerts/windows", {"on": False}))
        self.assertFalse(self.shell.start_menu_exists())
        self.assertEqual((s["windows"]["enabled"], s["windows"]["shortcut"], s["windows"]["active"]), (False, False, False))
        self.assertFalse(self.ok(self.get("/api/settings"))["windows_notifications"])

    def test_a_failed_shortcut_leaves_it_off_and_says_why(self):
        self.runner.code, self.runner.why = 1, "Add-Type failed"
        self.rejects(self.post("/api/alerts/windows", {"on": True}), 409, "did not create the shortcut")
        self.assertFalse(self.ok(self.get("/api/settings"))["windows_notifications"])

    def test_on_must_be_true_or_false(self):
        self.rejects(self.post("/api/alerts/windows", {}), 400, "on:")
        self.rejects(self.post("/api/alerts/windows", {"on": "yes"}), 400, "on:")
        self.rejects(self.post("/api/alerts/startup", {"on": 1}), 400, "on:")

    def test_a_failed_toast_makes_it_inactive_so_the_browser_keeps_its_own_reminders(self):
        self.ok(self.post("/api/alerts/windows", {"on": True}))
        self.runner.code, self.runner.why = 1, "no toast"
        body = self.ok(self.post("/api/alerts/test"))
        self.assertEqual(body["test"]["ok"], False)
        self.assertFalse(body["windows"]["active"])
        self.assertEqual(body["windows"]["last"]["why"], "no toast")


class TestButtonTests(AlertsCase):
    def test_the_test_notification_is_shown_and_listed(self):
        self.ok(self.post("/api/alerts/windows", {"on": True}))
        self.runner.calls.clear()
        body = self.ok(self.post("/api/alerts/test"))
        self.assertTrue(body["test"]["ok"])
        script, env = self.runner.calls[0]
        self.assertEqual(script, winnotify.TOAST_SCRIPT)
        self.assertIn("This is a test from Compass", env["COMPASS_TOAST_XML"])
        self.assertIn(f"http://127.0.0.1:{self.port}/#/today", env["COMPASS_TOAST_XML"])
        self.assertEqual([(r["kind"], r["result"]) for r in body["recent"]], [("test", "shown")])
        self.assertTrue(body["windows"]["active"])

    def test_without_the_shortcut_it_says_so(self):
        body = self.ok(self.post("/api/alerts/test"))
        self.assertFalse(body["test"]["ok"])
        self.assertIn("Start Menu shortcut", body["test"]["why"])
        self.assertEqual(self.runner.calls, [])


class StartupTests(AlertsCase):
    def test_turn_on_and_off(self):
        s = self.ok(self.post("/api/alerts/startup", {"on": True}))
        self.assertEqual(s["startup"]["state"], "on")
        self.assertTrue(self.shell.startup_path().is_file())
        self.assertEqual(self.runner.calls[0][1]["COMPASS_ARGS"], "/background")
        self.assertFalse(self.shell.start_menu_exists())
        s = self.ok(self.post("/api/alerts/startup", {"on": False}))
        self.assertEqual(s["startup"]["state"], "off")
        self.assertFalse(self.shell.startup_path().exists())

    def test_disabled_in_task_manager_is_reported_and_not_changed(self):
        self.ok(self.post("/api/alerts/startup", {"on": True}))
        self.approved["Compass.lnk"] = bytes([3, 0, 0, 0]) + bytes(8)
        s = self.status()
        self.assertEqual((s["startup"]["state"], s["startup"]["disabled"], s["startup"]["exists"]), ("disabled", True, True))
        self.assertTrue(self.shell.startup_path().is_file())               # the shortcut is still there
        self.assertEqual(self.approved["Compass.lnk"][0], 3)               # and the approval was only read

    def test_a_failure_is_a_409(self):
        self.runner.make = False
        self.rejects(self.post("/api/alerts/startup", {"on": True}), 409, "did not create the shortcut")
        self.assertEqual(self.status()["startup"]["state"], "off")


class RunwayRouteTests(AlertsCase):
    def old_assessment(self, kind, due, title):
        conn = self.app.connect()
        try:
            with conn, mock.patch("app.runway.sync_assessment", lambda *a, **k: None):
                course = db.select_rows(conn, "courses")[0]
                return db.insert_row(conn, "assessments", {"course_id": course["id"], "type": kind, "title": title,
                                                           "due": due}, datetime(2026, 10, 10, 9, 0))
        finally:
            conn.close()

    def study(self, assessment):
        return self.ok(self.get(f"/api/tasks?assessment_id={assessment['id']}&kind=study&order=planned_date"))

    def test_adding_an_exam_by_hand_plans_the_sessions(self):
        course = self.new_course("RW 101")
        a = self.ok(self.post("/api/assessments", {"course_id": course["id"], "type": "midterm", "title": "RW 101 Midterm",
                                                   "due": "2026-11-05T10:00"}), 201)
        rows = self.study(a)
        self.assertEqual([r["title"] for r in rows], [f"Study for RW 101 Midterm ({n} of 4)" for n in (1, 2, 3, 4)])
        self.assertEqual(rows[-1]["planned_date"], "2026-11-04")
        moved = self.ok(self.patch(f"/api/assessments/{a['id']}", {"due": "2026-11-12T10:00"}))
        self.assertEqual(moved["due"], "2026-11-12T10:00")
        self.assertEqual(self.study(a)[-1]["planned_date"], "2026-11-11")
        self.ok(self.patch(f"/api/assessments/{a['id']}", {"status": "submitted"}))
        self.assertEqual(self.study(a), [])
        self.ok(self.delete(f"/api/assessments/{a['id']}"))

    def test_the_one_time_button(self):
        a = self.old_assessment("final", "2026-11-20T09:00", "SW 612 Old Final")
        b = self.old_assessment("quiz", "2026-10-25T13:00", "SW 612 Old Quiz")
        offer = self.ok(self.get("/api/runway"))
        self.assertIn(a["id"], [i["id"] for i in offer["items"]])
        self.assertEqual(self.status()["runway"]["count"], offer["count"])
        self.assertEqual(self.study(a), [])
        result = self.ok(self.post("/api/runway/plan"))
        self.assertEqual(result["count"], offer["count"])
        self.assertEqual(len(self.study(a)), 5)
        self.assertEqual(len(self.study(b)), 2)
        self.assertEqual(self.ok(self.get("/api/runway"))["count"], 0)
        again = self.ok(self.post("/api/runway/plan"))
        self.assertEqual(again, {"count": 0, "sessions": 0, "items": []})
        self.assertEqual(len(self.study(a)), 5)
