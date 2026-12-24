"""tools/moodle_probe.py with a fake Moodle: plan, redaction, files, and that no network is used."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import moodle
from tests.moodle_support import SITE_INFO, TOKEN, FakeCredStore, FakeMoodle, NoNetwork

PATH = Path(__file__).resolve().parent.parent / "tools" / "moodle_probe.py"
spec = importlib.util.spec_from_file_location("moodle_probe", PATH)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

BODY = "PRIVATE ANNOUNCEMENT TEXT about the midterm"
HANDLERS = {
    "core_webservice_get_site_info": {**SITE_INFO, "userpictureurl": f"https://x.example/pic.php?token={TOKEN}"},
    "core_course_get_enrolled_courses_by_timeline_classification": {"courses": [
        {"id": 4101, "fullname": "XBC Skills Bootcamp", "shortname": "XBC"},
        {"id": 4105, "fullname": "SW 612 - Hydraulic Systems", "shortname": "SW 612 - A1/B1 (Fall 26-27)"}], "nextoffset": 2},
    "core_calendar_get_action_events_by_timesort": {"events": [{"id": 5, "name": "Quiz 3 closes", "timesort": 1}], "firstid": 5},
    "mod_assign_get_assignments": {"courses": [{"id": 4105, "assignments": [{"id": 77, "name": "Lab 4", "duedate": 1}]}]},
    "mod_assign_get_submission_status": {"lastattempt": {"submission": {"status": "new"}}},
    "mod_quiz_get_quizzes_by_courses": {"quizzes": [{"id": 31, "name": "Quiz 3", "timeclose": 1}]},
    "mod_quiz_get_user_attempts": {"attempts": []},
    "gradereport_user_get_grade_items": {"usergrades": [{"gradeitems": [{"itemname": "Quiz 3", "graderaw": 8.5}]}]},
    "gradereport_overview_get_course_grades": {"grades": [{"courseid": 4105, "grade": "87.5"}]},
    "mod_forum_get_forums_by_courses": [{"id": 900, "course": 4105, "type": "news", "name": "Announcements"},
                                        {"id": 901, "course": 4105, "type": "general", "name": "Chat"}],
    "mod_forum_get_forum_discussions": {"discussions": [{"id": 1, "name": "Quiz moved", "message": BODY, "modified": 3}]},
}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class HelperTests(unittest.TestCase):
    def test_the_plan_is_exactly_the_allowlist(self):
        self.assertEqual(sorted(probe.PLAN), sorted(moodle.ALLOWED_FUNCTIONS))
        self.assertEqual(len(set(probe.PLAN)), len(probe.PLAN))
        probe.check_plan()

    def test_shape_has_no_values(self):
        data = {"a": "secret", "b": 5, "c": [{"d": True, "e": None, "f": 1.5}], "g": [], "h": "", "i": {"j": "x"}}
        text = json.dumps(probe.shape(data))
        for value in ("secret", "true", "1.5"):
            self.assertNotIn(value, text)
        self.assertEqual(probe.shape(data), {"a": "str", "b": "int", "c": [1, {"d": "bool", "e": "null", "f": "float"}],
                                             "g": [0], "h": "str(empty)", "i": {"j": "str"}})

    def test_deep_lists_of_objects_are_cut_off_without_crashing(self):
        deep = {"x": 1}
        for _ in range(probe.MAX_DEPTH + 2):
            deep = {"items": [deep, deep]}
        text = json.dumps(probe.shape(deep))                   # the real mod_assign answer crashed here
        self.assertIn("...", text)
        self.assertTrue(probe.shape_lines(deep))

    def test_shape_merges_fields_seen_in_some_items(self):
        data = [{"a": 1, "b": None}, {"a": 2, "b": "x", "c": [1]}]
        self.assertEqual(probe.shape(data), [2, {"a": "int", "b": "str", "c": [1, "int"]}])

    def test_shape_lines(self):
        lines = probe.shape_lines({"courses": [{"id": 1, "name": "x"}], "next": 4, "empty": [], "w": {"z": "y"}})
        self.assertEqual(lines, ["courses: list[1] of", "  id: int", "  name: str", "next: int", "empty: list[0]", "w:", "  z: str"])
        self.assertEqual(probe.shape_lines([1, 2]), ["list[2] of int"])
        self.assertEqual(probe.shape_lines([]), ["list[0]"])

    def test_shape_depth_is_capped(self):
        deep = cur = {}
        for _ in range(20):
            cur["k"] = {}
            cur = cur["k"]
        self.assertIn("...", json.dumps(probe.shape(deep)))

    def test_scrub(self):
        self.assertEqual(probe.scrub(f"a {TOKEN} b {TOKEN}", TOKEN, ""), "a REDACTED b REDACTED")

    def test_in_onedrive(self):
        self.assertTrue(probe.in_onedrive(Path.home() / "OneDrive" / "Documents" / "x"))
        self.assertTrue(probe.in_onedrive(Path("C:/Users/someone/OneDrive - Org/probe")))
        with tempfile.TemporaryDirectory() as tmp:
            sync = Path(tmp) / "Cloud"
            with mock.patch.dict("os.environ", {"OneDrive": str(sync)}):
                self.assertTrue(probe.in_onedrive(sync / "probe"))
                self.assertFalse(probe.in_onedrive(Path(tmp) / "elsewhere" / "probe"))
        self.assertFalse(probe.in_onedrive(Path(tempfile.gettempdir()) / "probe"))

    def test_default_folder_is_local_appdata(self):
        local = str(Path.home() / "AppData" / "Local")
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": local}):
            self.assertEqual(probe.default_out_dir(), Path(local) / "Compass" / "probe")

    def test_params_wait_for_what_they_need(self):
        self.assertIsNone(probe.plan_params("mod_assign_get_submission_status", {}, 0))
        self.assertIsNone(probe.plan_params("mod_forum_get_forum_discussions", {}, 0))
        self.assertEqual(probe.plan_params("mod_quiz_get_user_attempts", {"quiz_id": 3, "userid": 9}, 0),
                         {"quizid": 3, "userid": 9, "status": "all"})
        p = probe.plan_params("core_calendar_get_action_events_by_timesort", {}, 1_000_000)
        self.assertEqual((p["timesortto"] - p["timesortfrom"]) // 86400, 74)

    def test_grade_course_prefers_a_real_class(self):
        courses = [{"id": 1, "fullname": "XBC Bootcamp"}, {"id": 2, "fullname": "SW 612 - Hydraulics"}]
        self.assertEqual(probe.pick_grade_course(courses), 2)
        self.assertEqual(probe.pick_grade_course(courses[:1]), 1)
        self.assertIsNone(probe.pick_grade_course([]))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "probe"
        self.fake = FakeMoodle(dict(HANDLERS))

    def run_all(self):
        lines = []
        with NoNetwork(urlopen=self.fake):
            client = moodle.Client(TOKEN, gap=0)
            results = probe.run_probe(client, 1_800_000_000, self.out, say=lines.append, secrets=(TOKEN,))
        return results, "\n".join(lines)

    def test_each_function_once_in_order(self):
        results, _ = self.run_all()
        self.assertEqual(self.fake.functions, list(probe.PLAN))
        self.assertTrue(all(r["ok"] for r in results))

    def test_nothing_secret_is_printed_or_saved(self):
        _, text = self.run_all()
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(BODY, text)
        self.assertNotIn("Quiz moved", text)           # no message titles either: shape only
        for path in self.out.iterdir():
            self.assertNotIn(TOKEN, path.read_text(encoding="utf-8"))
        self.assertIn("REDACTED", (self.out / "core_webservice_get_site_info.json").read_text(encoding="utf-8"))

    def test_useful_values_are_printed(self):
        _, text = self.run_all()
        self.assertIn("'SW 612 - A1/B1 (Fall 26-27)'", text)
        self.assertIn("forum 900 (course 4105, type news)", text)
        self.assertNotIn("87.5", text)                                  # grade values are never printed

    def test_files(self):
        self.run_all()
        names = {p.name for p in self.out.iterdir()}
        self.assertEqual(names, {f"{f}.json" for f in probe.PLAN} | {"index.json"})
        self.assertEqual(load(self.out / "mod_forum_get_forum_discussions.json")["discussions"][0]["message"], BODY)
        index = load(self.out / "index.json")
        self.assertEqual([i["function"] for i in index], list(probe.PLAN))
        used = next(i for i in index if i["function"] == "mod_forum_get_forum_discussions")["params"]
        self.assertEqual(used["forumid"], 900)

    def test_ids_flow_between_calls(self):
        self.run_all()
        by = {r["params"]["wsfunction"]: r["params"] for r in self.fake.requests}
        self.assertEqual(by["mod_assign_get_submission_status"]["assignid"], "77")
        self.assertEqual(by["mod_assign_get_submission_status"]["userid"], "4242")
        self.assertEqual(by["mod_quiz_get_user_attempts"]["quizid"], "31")
        self.assertEqual(by["gradereport_user_get_grade_items"]["courseid"], "4105")
        self.assertEqual(by["mod_assign_get_assignments"]["courseids[1]"], "4105")

    def test_a_failure_does_not_stop_the_rest(self):
        self.fake.handlers["gradereport_overview_get_course_grades"] = {
            "exception": "webservice_access_exception", "errorcode": "accessexception", "message": f"no {TOKEN}"}
        results, text = self.run_all()
        by = {r["function"]: r for r in results}
        self.assertFalse(by["gradereport_overview_get_course_grades"]["ok"])
        self.assertIn("accessexception", by["gradereport_overview_get_course_grades"]["error"])
        self.assertTrue(by["mod_forum_get_forum_discussions"]["ok"])
        self.assertIn("FAIL  gradereport_overview_get_course_grades", text)
        self.assertNotIn(TOKEN, text)
        self.assertFalse((self.out / "gradereport_overview_get_course_grades.json").exists())

    def test_missing_dependencies_are_skipped_not_called(self):
        self.fake.handlers["mod_assign_get_assignments"] = {"courses": [{"id": 1, "assignments": []}]}
        self.fake.handlers["mod_forum_get_forums_by_courses"] = []
        results, _ = self.run_all()
        by = {r["function"]: r for r in results}
        self.assertIn("skipped", by["mod_assign_get_submission_status"]["error"])
        self.assertIn("skipped", by["mod_forum_get_forum_discussions"]["error"])
        self.assertNotIn("mod_assign_get_submission_status", self.fake.functions)
        self.assertEqual(len(results), 11)

    def test_no_files_when_out_dir_is_none(self):
        with NoNetwork(urlopen=self.fake):
            probe.run_probe(moodle.Client(TOKEN, gap=0), 1_800_000_000, None, say=lambda line: None)
        self.assertFalse(self.out.exists())


class MainTests(unittest.TestCase):
    def main(self, *argv, token=TOKEN):
        out = io.StringIO()
        store = FakeCredStore()
        if token:
            store.items["Compass/Moodle"] = token
            store.items["Compass/MoodleHost"] = "https://moodle.example.edu"
        fake = FakeMoodle(dict(HANDLERS))
        with NoNetwork(store=store, urlopen=fake), contextlib.redirect_stdout(out), mock.patch("time.sleep"):
            code = probe.main(list(argv))
        return code, out.getvalue(), fake

    def test_dry_run_reads_nothing_and_sends_nothing(self):
        with mock.patch.object(moodle, "stored_token", side_effect=AssertionError("read the key")):
            code, text, fake = self.main("--dry-run", token=None)
        self.assertEqual(code, 0)
        self.assertEqual(fake.requests, [])
        self.assertIn("11 read-only functions", text)

    def test_not_connected(self):
        code, text, fake = self.main("--no-save", token=None)
        self.assertEqual(code, 2)
        self.assertIn("not connected", text)
        self.assertEqual(fake.requests, [])

    def test_refuses_onedrive(self):
        code, text, fake = self.main("--out", str(Path.home() / "OneDrive" / "probe"))
        self.assertEqual(code, 2)
        self.assertIn("inside OneDrive", text)
        self.assertEqual(fake.requests, [])

    def test_full_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, text, fake = self.main("--out", str(Path(tmp) / "p"))
            self.assertEqual(code, 0)
            self.assertEqual(fake.functions, list(probe.PLAN))
            self.assertIn("11 of 11 functions answered", text)
            self.assertNotIn(TOKEN, text)
            self.assertTrue((Path(tmp) / "p" / "index.json").exists())


if __name__ == "__main__":
    unittest.main()
