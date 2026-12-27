import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from app import GITHUB_REPO, VERSION, updates

from tests.test_api import ApiCase


class VersionTests(unittest.TestCase):
    def test_parse_and_compare(self):
        self.assertEqual(updates.parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(updates.parse_version("1.0.0"), (1,))
        self.assertIsNone(updates.parse_version("nightly"))
        self.assertTrue(updates.is_newer("v1.10.0", "1.9.9"))
        self.assertTrue(updates.is_newer("1.0.1", "1.0.0"))
        self.assertFalse(updates.is_newer("1.0", "1.0.0"))
        self.assertFalse(updates.is_newer("0.9", "1.0.0"))
        self.assertFalse(updates.is_newer("garbage", "1.0.0"))
        self.assertTrue(updates.is_newer("2.0.0-beta", "1.0.0"))

    def test_the_repo_constant_is_the_real_repository(self):
        self.assertEqual(GITHUB_REPO, "Ibrahim-Daoud/compass-planner")


class _Home:
    def use_temp_home(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"COMPASS_HOME": self.tmp.name})
        patch.start()
        self.addCleanup(patch.stop)


class CheckTests(_Home, unittest.TestCase):
    def setUp(self):
        self.use_temp_home()
        self.calls = []

    def fetch(self, tag="v1.1.0"):
        def run(repo):
            self.calls.append(repo)
            return {"tag": tag, "url": f"https://github.com/{repo}/releases/tag/{tag}"} if tag else None
        return run

    def test_reports_a_newer_release(self):
        out = updates.check(fetch=self.fetch(), now=lambda: 1000.0, current="1.0.0", repo="me/compass")
        self.assertEqual(out["latest"], "1.1.0")
        self.assertTrue(out["available"])
        self.assertEqual(out["url"], "https://github.com/me/compass/releases/tag/v1.1.0")
        self.assertEqual(out["current"], "1.0.0")

    def test_same_version_is_not_available(self):
        out = updates.check(fetch=self.fetch("v1.0.0"), now=lambda: 1.0, current="1.0.0", repo="me/compass")
        self.assertFalse(out["available"])

    def test_cached_for_24_hours(self):
        kw = dict(current="1.0.0", repo="me/compass")
        updates.check(fetch=self.fetch(), now=lambda: 1000.0, **kw)
        updates.check(fetch=self.fetch(), now=lambda: 1000.0 + 23 * 3600, **kw)
        self.assertEqual(len(self.calls), 1)
        out = updates.check(fetch=self.fetch("v1.2.0"), now=lambda: 1000.0 + 25 * 3600, **kw)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(out["latest"], "1.2.0")
        self.assertTrue((Path(self.tmp.name) / updates.CACHE_NAME).is_file())

    def test_a_failed_check_is_silent_and_keeps_the_old_answer(self):
        kw = dict(current="1.0.0", repo="me/compass")
        updates.check(fetch=self.fetch(), now=lambda: 1.0, **kw)
        out = updates.check(fetch=self.fetch(None), now=lambda: 30 * 3600.0, **kw)
        self.assertEqual(out["latest"], "1.1.0")
        updates.check(fetch=self.fetch(None), now=lambda: 30 * 3600.0 + 60, **kw)
        self.assertEqual(len(self.calls), 2)          # not retried within the hour

    def test_failure_with_no_cache_reports_nothing(self):
        out = updates.check(fetch=self.fetch(None), now=lambda: 5.0, current="1.0.0", repo="me/compass")
        self.assertEqual((out["latest"], out["available"]), (None, False))

    def test_placeholder_repo_never_goes_to_the_network(self):
        out = updates.check(fetch=self.fetch(), current="1.0.0", repo="OWNER/compass")
        self.assertEqual(self.calls, [])
        self.assertFalse(out["available"])

    def test_can_be_turned_off(self):
        self.assertTrue(updates.enabled())
        updates.set_enabled(False)
        self.assertFalse(updates.enabled())
        out = updates.check(fetch=self.fetch(), current="1.0.0", repo="me/compass")
        self.assertEqual(self.calls, [])
        self.assertFalse(out["enabled"])
        updates.set_enabled(True)
        self.assertTrue(updates.enabled())

    def test_fetch_latest_uses_the_documented_request_and_swallows_errors(self):
        seen = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return json.dumps({"tag_name": "v2.0.1", "html_url": "https://example.test/r"}).encode()

        def opener(request, timeout):
            seen["url"], seen["timeout"] = request.full_url, timeout
            seen["ua"] = request.get_header("User-agent")
            return Resp()

        with mock.patch("urllib.request.urlopen", opener):
            found = updates.fetch_latest("me/compass")
        self.assertEqual(found, {"tag": "v2.0.1", "url": "https://example.test/r"})
        self.assertEqual(seen["url"], "https://api.github.com/repos/me/compass/releases/latest")
        self.assertEqual((seen["timeout"], seen["ua"]), (5, "Compass-update-check"))
        for boom in (urllib.error.URLError("offline"), OSError("x"), ValueError("y"), TimeoutError()):
            with mock.patch("urllib.request.urlopen", side_effect=boom):
                self.assertIsNone(updates.fetch_latest("me/compass"))


class UpdateApiTests(_Home, ApiCase):
    def setUp(self):
        super().setUp()
        self.use_temp_home()

    def test_nothing_is_asked_of_github_before_setup_is_finished(self):
        self.ok(self.patch("/api/settings", {"setup_done": False}))
        with mock.patch.object(updates, "check") as check, mock.patch("urllib.request.urlopen") as opened:
            out = self.ok(self.get("/api/update"))
            self.ok(self.request("PUT", "/api/update", {"enabled": True}))
        check.assert_not_called()
        opened.assert_not_called()
        self.assertEqual(out, {"current": VERSION, "latest": None, "url": None, "available": False, "enabled": True})
        self.ok(self.patch("/api/settings", {"setup_done": True}))
        with mock.patch.object(updates, "check", return_value=out) as check:
            self.ok(self.get("/api/update"))
        check.assert_called_once_with()

    def test_get_update_shape(self):
        found = {"current": VERSION, "latest": "9.9.9", "url": "https://example.test/r", "available": True,
                 "enabled": True}
        with mock.patch.object(updates, "check", return_value=found):
            self.assertEqual(self.ok(self.get("/api/update")), found)

    def test_default_install_without_a_real_repo_says_nothing_available(self):
        out = self.ok(self.get("/api/update"))
        self.assertEqual(set(out), {"current", "latest", "url", "available", "enabled"})
        self.assertFalse(out["available"])

    def test_it_can_be_switched_off_and_on(self):
        self.assertFalse(self.ok(self.request("PUT", "/api/update", {"enabled": False}))["enabled"])
        self.assertFalse(updates.enabled())
        self.assertTrue(self.ok(self.request("PUT", "/api/update", {"enabled": True}))["enabled"])
        self.rejects(self.request("PUT", "/api/update", {"enabled": "no"}), 400, "enabled")

    def test_health_names_the_app(self):
        out = self.ok(self.get("/api/health"))
        self.assertEqual((out["app"], out["version"]), ("compass", VERSION))


if __name__ == "__main__":
    unittest.main()


class FetchTests(unittest.TestCase):
    def test_network_error_is_silent(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertIsNone(updates.fetch_latest())
