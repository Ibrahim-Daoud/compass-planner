"""HTTP routes for connecting Moodle (V3-DESIGN 3.8) and the rule that the key never leaves the server.

Moodle is mocked (``moodle._urlopen``) and the Credential Manager is a dict, so nothing here reaches the network
or the real credential store.
"""

import contextlib
import io
import logging
import re
import urllib.error

from app import moodle
from tests.moodle_support import (PASSPORT, PRIVATE_TOKEN, SITE_INFO, TOKEN, FakeCredStore, FakeMoodle, NoNetwork,
                                  make_link)
from tests.test_api import ApiCase

CAL_SECRET = "calendar-secret-9f8e7d"
CAL_URL = f"https://moodle.example.edu/calendar/export_execute.php?userid=4242&authtoken={CAL_SECRET}"
STATUS_KEYS = {"available", "message", "connected", "user", "userid", "connected_at", "last_check", "last_apply",
               "pending", "mapping_needed", "fallback_ics", "needs_reconnect"}


class MoodleApiCase(ApiCase):
    def setUp(self):
        self.store = FakeCredStore()
        self.fake = FakeMoodle({"core_webservice_get_site_info": SITE_INFO})
        self.net = NoNetwork(store=self.store, urlopen=self.fake)
        self.net.__enter__()
        self.addCleanup(self.net.__exit__, None, None, None)
        with contextlib.closing(self.app.connect()) as conn:       # a clean slate for the details kept in the database
            with conn:
                conn.execute("DELETE FROM meta WHERE key = 'moodle_connection'")

    def start(self):
        body = self.ok(self.post("/api/moodle/connect/start"))
        return body, re.search(r"passport=([0-9a-f]+)", body["launch_url"]).group(1)

    def connect(self, **kw):
        _, passport = self.start()
        return self.post("/api/moodle/connect", {"link": make_link(passport=passport, **kw)})

    def db_bytes(self):
        out = b""
        for suffix in ("", "-wal", "-shm"):
            path = self.app.db_path.with_name(self.app.db_path.name + suffix)
            if path.exists():
                out += path.read_bytes()
        return out


class StatusAndStartTests(MoodleApiCase):
    def test_status_when_not_connected(self):
        body = self.ok(self.get("/api/moodle/status"))
        self.assertEqual(set(body), STATUS_KEYS)
        self.assertTrue(body["available"])
        self.assertFalse(body["connected"])
        self.assertIsNone(body["user"])
        self.assertFalse(body["fallback_ics"])
        self.assertEqual(body["pending"], {})
        self.assertEqual(self.fake.requests, [])             # status never calls Moodle

    def test_status_when_the_credential_manager_is_unavailable(self):
        self.store.fail = True
        body = self.ok(self.get("/api/moodle/status"))
        self.assertFalse(body["available"])
        self.assertFalse(body["connected"])
        self.assertIn("switched off", body["message"])

    def test_start_gives_a_launch_link(self):
        body, passport = self.start()
        self.assertEqual(set(body), {"launch_url", "expires_in"})
        self.assertTrue(body["launch_url"].startswith("https://moodle.example.edu/admin/tool/mobile/launch.php?"))
        self.assertIn("service=moodle_mobile_app", body["launch_url"])
        self.assertIn("urlscheme=moodlemobile", body["launch_url"])
        self.assertEqual(len(passport), 16)
        self.assertEqual(self.fake.requests, [])             # building the link makes no request

    def test_start_when_storage_is_unavailable(self):
        self.store.is_available = False
        self.rejects(self.post("/api/moodle/connect/start"), 409, "switched off")


class ConnectTests(MoodleApiCase):
    def test_connect_end_to_end(self):
        body = self.ok(self.connect(private=PRIVATE_TOKEN))
        self.assertEqual(body, {"connected": True, "user": "Test Student", "userid": 4242,
                                "message": "Connected as Test Student (user 4242)."})
        self.assertEqual(self.store.items, {"Compass/Moodle": TOKEN, "Compass/MoodleHost": "https://moodle.example.edu"})
        self.assertEqual(self.fake.functions, ["core_webservice_get_site_info"])
        status = self.ok(self.get("/api/moodle/status"))
        self.assertTrue(status["connected"])
        self.assertEqual(status["user"], "Test Student")
        self.assertEqual(status["userid"], 4242)
        self.assertEqual(status["connected_at"], "2026-10-18T09:00")

    def test_the_key_is_not_in_the_database(self):
        self.ok(self.connect(private=PRIVATE_TOKEN))
        data = self.db_bytes()
        self.assertNotIn(TOKEN.encode(), data)
        self.assertNotIn(PRIVATE_TOKEN.encode(), data)

    def test_connect_without_start(self):
        self.rejects(self.post("/api/moodle/connect", {"link": make_link()}), 400, "open moodle first")
        self.assertEqual(self.store.items, {})

    def test_wrong_passport(self):
        self.start()
        self.rejects(self.post("/api/moodle/connect", {"link": make_link(passport="stale")}), 400, "different attempt")
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.fake.requests, [])

    def test_bad_links(self):
        self.start()
        for link in ("", "hello", "moodlemobile://token=!!!", None, 12):
            with self.subTest(link=link):
                self.rejects(self.post("/api/moodle/connect", {"link": link}), 400)
        self.rejects(self.post("/api/moodle/connect", {}), 400)
        self.assertEqual(self.store.items, {})

    def test_moodle_does_not_answer(self):
        _, passport = self.start()
        self.fake.error = urllib.error.URLError("down")
        self.rejects(self.post("/api/moodle/connect", {"link": make_link(passport=passport)}), 502, "didn't answer")
        self.assertEqual(self.store.items, {})
        self.fake.error = None
        self.ok(self.post("/api/moodle/connect", {"link": make_link(passport=passport)}))      # same link, second try

    def test_moodle_rejects_the_key(self):
        _, passport = self.start()
        self.fake.handlers["core_webservice_get_site_info"] = {"exception": "e", "errorcode": "invalidtoken", "message": "m"}
        self.rejects(self.post("/api/moodle/connect", {"link": make_link(passport=passport)}), 400, "did not accept")
        self.assertEqual(self.store.items, {})

    def test_credential_manager_failure_stores_nothing(self):
        _, passport = self.start()
        self.store.fail = True
        self.rejects(self.post("/api/moodle/connect", {"link": make_link(passport=passport)}), 409, "switched off")
        self.assertEqual(self.store.items, {})
        self.store.fail, self.store.is_available = False, False                  # unavailable up front: no call at all
        self.fake.requests.clear()
        self.rejects(self.post("/api/moodle/connect", {"link": make_link(passport=passport)}), 409, "switched off")
        self.assertEqual(self.fake.requests, [])

    def test_reconnect_replaces_the_key(self):
        self.ok(self.connect())
        newer = "ffffffffffffffffffffffffffffffff"
        self.ok(self.connect(token=newer))
        self.assertEqual(self.store.items, {"Compass/Moodle": newer, "Compass/MoodleHost": "https://moodle.example.edu"})


class DisconnectAndFallbackTests(MoodleApiCase):
    def test_disconnect_forgets_the_key(self):
        self.ok(self.connect())
        self.assertEqual(self.ok(self.delete("/api/moodle/connect")), {"connected": False, "forgotten": True})
        self.assertEqual(self.store.items, {})
        status = self.ok(self.get("/api/moodle/status"))
        self.assertFalse(status["connected"])
        self.assertIsNone(status["user"])

    def test_disconnect_when_not_connected(self):
        self.assertEqual(self.ok(self.delete("/api/moodle/connect")), {"connected": False, "forgotten": False})

    def test_disconnect_closes_a_half_finished_connect(self):
        _, passport = self.start()
        self.ok(self.delete("/api/moodle/connect"))
        self.rejects(self.post("/api/moodle/connect", {"link": make_link(passport=passport)}), 400, "open moodle first")

    def test_calendar_fallback(self):
        self.assertEqual(self.ok(self.request("PUT", "/api/moodle/fallback", {"url": CAL_URL})), {"fallback_ics": True})
        self.assertEqual(self.store.items, {"Compass/MoodleCalendar": CAL_URL})
        self.assertTrue(self.ok(self.get("/api/moodle/status"))["fallback_ics"])
        self.assertNotIn(CAL_SECRET.encode(), self.db_bytes())
        self.assertEqual(self.ok(self.delete("/api/moodle/fallback")), {"fallback_ics": False, "forgotten": True})
        self.assertFalse(self.ok(self.get("/api/moodle/status"))["fallback_ics"])
        self.assertEqual(self.ok(self.delete("/api/moodle/fallback"))["forgotten"], False)

    def test_calendar_fallback_works_without_a_key(self):
        self.ok(self.request("PUT", "/api/moodle/fallback", {"url": CAL_URL}))
        status = self.ok(self.get("/api/moodle/status"))
        self.assertTrue(status["fallback_ics"])
        self.assertFalse(status["connected"])

    def test_bad_calendar_links(self):
        for url in ("", None, "https://example.com/calendar/export_execute.php?authtoken=a",
                    "https://moodle.example.edu/calendar/export_execute.php"):
            with self.subTest(url=url):
                self.rejects(self.request("PUT", "/api/moodle/fallback", {"url": url}), 400)
        self.assertEqual(self.store.items, {})

    def test_forgetting_the_key_keeps_the_calendar_link(self):
        self.ok(self.connect())
        self.ok(self.request("PUT", "/api/moodle/fallback", {"url": CAL_URL}))
        self.ok(self.delete("/api/moodle/connect"))
        self.assertEqual(self.store.items, {"Compass/MoodleCalendar": CAL_URL})


class GuardTests(MoodleApiCase):
    def test_writes_need_the_header_and_a_local_origin(self):
        for method, path, body in (("POST", "/api/moodle/connect/start", {}), ("POST", "/api/moodle/connect", {"link": "x"}),
                                   ("DELETE", "/api/moodle/connect", None), ("PUT", "/api/moodle/fallback", {"url": CAL_URL}),
                                   ("DELETE", "/api/moodle/fallback", None)):
            with self.subTest(path=path, method=method):
                self.rejects(self.request(method, path, body, write_header=False), 403, "X-Compass")
                self.rejects(self.request(method, path, body, headers={"Origin": "http://evil.example"}), 403, "cross-origin")
        self.assertEqual(self.store.items, {})

    def test_wrong_methods(self):
        self.rejects(self.get("/api/moodle/connect"), 405)
        self.rejects(self.post("/api/moodle/status"), 405)
        self.rejects(self.get("/api/moodle/connect/start"), 405)
        self.rejects(self.get("/api/moodle/fallback"), 405)
        self.rejects(self.get("/api/moodle/nothing"), 404)

    def test_only_what_the_connect_flow_needs_is_called(self):
        self.ok(self.connect())
        self.ok(self.get("/api/moodle/status"))
        self.assertEqual(self.fake.functions, ["core_webservice_get_site_info"])


class SecretsTests(MoodleApiCase):
    """With a key and a calendar link stored, no response, log line or captured output contains them."""

    SECRETS = (TOKEN, PRIVATE_TOKEN, CAL_SECRET, PASSPORT)

    def test_nothing_leaks(self):
        records = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        grab = Grab(logging.DEBUG)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(grab)
        root.setLevel(logging.DEBUG)
        out, err = io.StringIO(), io.StringIO()
        bodies = []
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                bodies.append(self.connect(private=PRIVATE_TOKEN))
                bodies.append(self.request("PUT", "/api/moodle/fallback", {"url": CAL_URL}))
                self.assertEqual(self.store.items["Compass/Moodle"], TOKEN)
                for path in ("/api/moodle/status", "/api/bootstrap", "/api/settings", "/api/health", "/api/assistant/status",
                             "/api/assistant/log", "/api/today", "/api/courses", "/api/moodle/connect",
                             "/api/moodle/nothing"):
                    bodies.append(self.get(path))
                # error paths: bad link, wrong passport, no answer, rejected key, storage failure, bad JSON, bad header
                self.start()
                bodies.append(self.post("/api/moodle/connect", {"link": make_link(passport="stale", private=PRIVATE_TOKEN)}))
                bodies.append(self.post("/api/moodle/connect", {"link": "moodlemobile://token=" + TOKEN}))
                bodies.append(self.post("/api/moodle/connect", raw=b"{not json " + TOKEN.encode()))
                bodies.append(self.request("PUT", "/api/moodle/fallback", {"url": CAL_URL + "&x=" + CAL_SECRET, "extra": TOKEN}))
                bodies.append(self.request("PUT", "/api/moodle/fallback", {"url": "https://evil.example/?authtoken=" + CAL_SECRET}))
                bodies.append(self.post("/api/moodle/connect", {"link": TOKEN}, write_header=False))
                for state in ("down", "invalid", "storage"):
                    _, passport = self.start()
                    link = make_link(passport=passport, private=PRIVATE_TOKEN)
                    if state == "down":
                        self.fake.error = urllib.error.URLError(f"cannot reach {TOKEN}")
                    elif state == "invalid":
                        self.fake.error = None
                        self.fake.handlers["core_webservice_get_site_info"] = {
                            "exception": "e", "errorcode": "invalidtoken", "message": f"bad token {TOKEN}"}
                    else:
                        self.fake.handlers["core_webservice_get_site_info"] = SITE_INFO
                        self.store.fail = True
                    bodies.append(self.post("/api/moodle/connect", {"link": link}))
                    self.store.fail = False
                self.fake.error = None
                bodies.append(self.delete("/api/moodle/connect"))
                bodies.append(self.get("/api/moodle/status"))
        finally:
            root.removeHandler(grab)
            root.setLevel(old_level)
        self.assertGreater(len(bodies), 15)
        for status, body, resp in bodies:
            blob = repr(body) + repr(resp.getheaders())
            for secret in self.SECRETS:
                self.assertNotIn(secret, blob, f"{status}: {blob[:200]}")
        everything = "\n".join(records) + out.getvalue() + err.getvalue()
        for secret in self.SECRETS:
            self.assertNotIn(secret, everything)
        self.assertNotIn(TOKEN.encode(), self.db_bytes())
        self.assertNotIn(CAL_SECRET.encode(), self.db_bytes())

    def test_status_never_has_a_key_field(self):
        self.ok(self.connect())
        body = self.ok(self.get("/api/moodle/status"))
        for key in body:
            self.assertNotRegex(key, r"token|key|secret|url|link")


if __name__ == "__main__":
    import unittest
    unittest.main()


class AddressChangeTests(MoodleApiCase):
    def tearDown(self):
        self.patch("/api/settings", {"moodle_url": "https://moodle.example.edu"})

    def test_key_is_never_sent_to_another_address(self):
        self.connect()
        self.assertTrue(moodle.has_token())
        # The key belongs to the old site: even if the credential survives, it is not returned for a new address.
        moodle.set_base_url("https://evil.example.net")
        self.assertIsNone(moodle.stored_token())
        self.assertFalse(moodle.has_token())
        self.assertTrue(moodle.token_needs_reconnect())
        moodle.set_base_url("https://moodle.example.edu")
        self.assertIsNotNone(moodle.stored_token())

    def test_changing_the_address_forgets_the_key(self):
        self.connect()
        self.assertTrue(moodle.has_token())
        self.ok(self.patch("/api/settings", {"moodle_url": "https://other.example.org"}))
        self.assertIsNone(self.store.items.get(moodle.TOKEN_TARGET))
        body = self.ok(self.get("/api/moodle/status"))
        self.assertFalse(body["connected"])


class RestoreAddressTests(MoodleApiCase):
    def test_restoring_a_file_with_another_moodle_address_forgets_the_key(self):
        from app import dataops
        self.connect()
        self.assertTrue(moodle.has_token())
        path = self.app.db_path.with_name("other-moodle.db")
        path.write_bytes(dataops.snapshot_bytes(self.app.db_path))
        import sqlite3
        c = sqlite3.connect(str(path))
        c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('moodle_url', '\"https://other.example.org\"')")
        c.commit()
        c.close()
        try:
            self.ok(self.post("/api/restore", raw=path.read_bytes()))
            self.assertIsNone(self.store.items.get(moodle.TOKEN_TARGET))
        finally:
            self.ok(self.patch("/api/settings", {"moodle_url": "https://moodle.example.edu"}))
            path.unlink()
