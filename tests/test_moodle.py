"""app/moodle.py: allowlist, REST client, launch-link decoding, connect flow, storage (V3-DESIGN 3.2-3.4, 6).

No real network: ``moodle._urlopen`` is replaced and ``NoNetwork`` rejects any outside connection.
"""

import logging
import re
import unittest
import urllib.error
from unittest import mock

from app import moodle
from tests.moodle_support import (PASSPORT, PRIVATE_TOKEN, SITE_INFO, TOKEN, FakeCredStore, FakeMoodle, FakeResponse,
                                  NoNetwork, http_error, make_link)


class AllowlistTests(unittest.TestCase):
    def test_exact_list(self):
        self.assertEqual(len(moodle.ALLOWED_FUNCTIONS), 11)
        for name in ("core_webservice_get_site_info", "mod_assign_get_assignments",
                     "mod_forum_get_forum_discussions"):
            self.assertIn(name, moodle.ALLOWED_FUNCTIONS)

    def test_site_plugin_functions_are_refused(self):
        """Only standard Moodle: a site's own ``local_`` plugin function is never allowed."""
        self.assertFalse([n for n in moodle.ALLOWED_FUNCTIONS if n.startswith("local_")])
        with self.assertRaises(moodle.NotAllowed):
            moodle.check_allowed("local_example_get_attendance")

    def test_every_allowed_function_is_a_getter(self):
        """A cheap guard against someone adding a write: names must be getters and never a view/mark/submit."""
        for name in moodle.ALLOWED_FUNCTIONS:
            with self.subTest(name=name):
                self.assertRegex(name, r"_get_")
                self.assertNotRegex(name, r"_view_|mark_|submit|add_|create_|delete_|update_|send_|save_|set_|remove_|call_external")

    def test_anything_else_raises_before_any_network_call(self):
        bad = ["mod_assign_submit_for_grading", "mod_assign_save_submission", "mod_forum_add_discussion",
               "mod_forum_add_discussion_post", "mod_forum_mark_posts_read", "core_calendar_create_calendar_events",
               "core_message_send_instant_messages", "tool_mobile_call_external_functions", "mod_quiz_save_attempt",
               "mod_assign_view_assign", "mod_attendance_add_attendance", "core_user_update_users",
               "gradereport_user_view_grade_report", "mod_forum_get_forum_discussion_posts",   # reads, but not listed
               "core_webservice_get_site_info ", "CORE_WEBSERVICE_GET_SITE_INFO", "", None, 7, ["core_webservice_get_site_info"]]
        fake = FakeMoodle()
        with NoNetwork(urlopen=fake):
            client = moodle.Client(TOKEN, gap=0)
            for function in bad:
                with self.subTest(function=function):
                    with self.assertRaises(moodle.NotAllowed):
                        client.call(function)
                    with self.assertRaises(moodle.NotAllowed):
                        client.call(function, {"courseid": 1})
        self.assertEqual(fake.requests, [])

    def test_check_allowed_returns_the_name(self):
        self.assertEqual(moodle.check_allowed("mod_quiz_get_quizzes_by_courses"), "mod_quiz_get_quizzes_by_courses")


class ParamTests(unittest.TestCase):
    def test_flatten(self):
        self.assertEqual(moodle.flatten_params({"courseids": [1, 2], "options": {"a": True, "b": [5]}, "x": None, "n": "t"}),
                         [("courseids[0]", "1"), ("courseids[1]", "2"), ("options[a]", "1"), ("options[b][0]", "5"),
                          ("n", "t")])
        self.assertEqual(moodle.flatten_params(None), [])

    def test_reserved_names_are_refused(self):
        for key in ("wstoken", "wsfunction", "moodlewsrestformat"):
            with self.assertRaises(ValueError):
                moodle.flatten_params({key: "x"})


class ClientTests(unittest.TestCase):
    def client(self, **kw):
        return moodle.Client(TOKEN, gap=0, **kw)

    def test_request_shape_and_token_only_in_the_body(self):
        fake = FakeMoodle({"core_webservice_get_site_info": SITE_INFO})
        with NoNetwork(urlopen=fake):
            data = self.client().call("core_webservice_get_site_info")
        self.assertEqual(data["userid"], 4242)
        (req,) = fake.requests
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["url"], "https://moodle.example.edu/webservice/rest/server.php")
        self.assertNotIn(TOKEN, req["url"])
        self.assertNotIn(TOKEN, " ".join(f"{k}{v}" for k, v in req["headers"].items()))
        self.assertEqual(req["params"], {"wstoken": TOKEN, "wsfunction": "core_webservice_get_site_info",
                                         "moodlewsrestformat": "json"})
        self.assertEqual(req["timeout"], moodle.TIMEOUT)

    def test_params_are_sent_in_moodle_form(self):
        fake = FakeMoodle({"mod_assign_get_assignments": {"courses": []}})
        with NoNetwork(urlopen=fake):
            self.client().call("mod_assign_get_assignments", {"courseids": [4110, 4103]})
        self.assertEqual(fake.requests[0]["params"]["courseids[1]"], "4103")

    def test_a_list_answer_is_fine(self):
        fake = FakeMoodle({"mod_quiz_get_user_attempts": {"attempts": []},
                           "gradereport_overview_get_course_grades": {"grades": [], "warnings": []}})
        with NoNetwork(urlopen=fake):
            self.assertEqual(self.client().call("gradereport_overview_get_course_grades"), {"grades": [], "warnings": []})

    def test_invalid_token_becomes_the_expiry_message(self):
        fake = FakeMoodle({"core_webservice_get_site_info": {"exception": "moodle_exception", "errorcode": "invalidtoken",
                                                             "message": f"Invalid token - token not found {TOKEN}"}})
        with NoNetwork(urlopen=fake):
            with self.assertRaises(moodle.KeyExpired) as ctx:
                self.client().call("core_webservice_get_site_info")
        self.assertEqual(ctx.exception.message, "Your Moodle key expired. Get a new one (2 min).")
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_other_moodle_error_names_the_code_only(self):
        fake = FakeMoodle({"gradereport_overview_get_course_grades": {"exception": "webservice_access_exception",
                                                             "errorcode": "accessexception",
                                                             "message": f"secret text {TOKEN}"}})
        with NoNetwork(urlopen=fake):
            with self.assertRaises(moodle.MoodleError) as ctx:
                self.client().call("gradereport_overview_get_course_grades")
        self.assertEqual(ctx.exception.code, "accessexception")
        self.assertIn("accessexception", ctx.exception.message)
        self.assertNotIn(TOKEN, ctx.exception.message)
        self.assertNotIn("secret text", ctx.exception.message)

    def test_no_network_message(self):
        for error in (urllib.error.URLError("dns"), TimeoutError("slow"), ConnectionResetError("reset")):
            with self.subTest(error=type(error).__name__):
                with NoNetwork(urlopen=FakeMoodle(error=error)):
                    with self.assertRaises(moodle.Unreachable) as ctx:
                        self.client().call("core_webservice_get_site_info")
                self.assertEqual(ctx.exception.message, "Moodle didn't answer. Nothing was changed.")

    def test_http_error(self):
        with NoNetwork(urlopen=FakeMoodle(error=http_error(503))):
            with self.assertRaises(moodle.MoodleError) as ctx:
                self.client().call("core_webservice_get_site_info")
        self.assertIn("503", ctx.exception.message)
        self.assertIn("Nothing was changed", ctx.exception.message)

    def test_garbage_and_oversize_answers(self):
        garbage = mock.Mock(side_effect=lambda req, timeout: FakeResponse(b"<html>login</html>"))
        with NoNetwork(urlopen=garbage):
            with self.assertRaises(moodle.MoodleError) as ctx:
                self.client().call("core_webservice_get_site_info")
        self.assertEqual(ctx.exception.code, "badjson")
        huge = mock.Mock(side_effect=lambda req, timeout: FakeResponse(b" " * (moodle.MAX_RESPONSE_BYTES + 5)))
        with NoNetwork(urlopen=huge):
            with self.assertRaises(moodle.MoodleError) as ctx:
                self.client().call("core_webservice_get_site_info")
        self.assertEqual(ctx.exception.code, "toolarge")

    def test_redirects_are_refused(self):
        self.assertIsNone(moodle._NoRedirect().redirect_request(mock.Mock(), None, 302, "Found", {}, "http://evil.example/"))

    def test_https_only(self):
        for base in ("http://moodle.example.edu", "ftp://x.example", "moodle.example.edu", "https://user:pw@x.example"):
            with self.subTest(base=base):
                with self.assertRaises(ValueError):
                    moodle.Client(TOKEN, base_url=base)
        self.assertEqual(moodle.Client(TOKEN, base_url="https://moodle.example/path/").base_url, "https://moodle.example/path")

    def test_token_is_required(self):
        for bad in ("", "  ", None):
            with self.assertRaises(ValueError):
                moodle.Client(bad)

    def test_repr_hides_the_token(self):
        c = self.client()
        self.assertNotIn(TOKEN, repr(c))
        self.assertNotIn(TOKEN, str(c))
        self.assertNotIn(TOKEN, f"{c!r} {c}")

    def test_calls_are_spaced(self):
        slept = []
        fake = FakeMoodle({"core_webservice_get_site_info": SITE_INFO})
        with NoNetwork(urlopen=fake):
            c = moodle.Client(TOKEN, gap=0.2, sleep=slept.append)
            c.call("core_webservice_get_site_info")
            self.assertEqual(slept, [])
            c.call("core_webservice_get_site_info")
            c.call("core_webservice_get_site_info")
        self.assertEqual(slept, [0.2, 0.2])

    def test_logs_never_contain_the_token(self):
        fake = FakeMoodle({"core_webservice_get_site_info": SITE_INFO,
                           "mod_assign_get_assignments": {"exception": "x", "errorcode": "invalidtoken", "message": TOKEN}})
        with NoNetwork(urlopen=fake):
            with self.assertLogs("compass.moodle", level=logging.DEBUG) as logs:
                self.client().call("core_webservice_get_site_info")
                with self.assertRaises(moodle.KeyExpired):
                    self.client().call("mod_assign_get_assignments")
            with self.assertLogs("compass.moodle", level=logging.DEBUG) as logs2:
                with NoNetwork(urlopen=FakeMoodle(error=http_error(500))):
                    with self.assertRaises(moodle.MoodleError):
                        self.client().call("core_webservice_get_site_info")
        for line in logs.output + logs2.output:
            self.assertNotIn(TOKEN, line)


class LaunchLinkTests(unittest.TestCase):
    def test_launch_url(self):
        url = moodle.launch_url(PASSPORT)
        self.assertEqual(url, f"https://moodle.example.edu/admin/tool/mobile/launch.php?service=moodle_mobile_app"
                              f"&passport={PASSPORT}&urlscheme=moodlemobile")

    def test_passports_are_random(self):
        seen = {moodle.new_passport() for _ in range(50)}
        self.assertEqual(len(seen), 50)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{16}", p) for p in seen))

    def test_good_link(self):
        self.assertEqual(moodle.decode_launch_link(make_link(), PASSPORT), TOKEN)

    def test_private_token_is_dropped(self):
        token = moodle.decode_launch_link(make_link(private=PRIVATE_TOKEN), PASSPORT)
        self.assertEqual(token, TOKEN)
        self.assertNotEqual(token, PRIVATE_TOKEN)

    def test_forms_people_actually_paste(self):
        link = make_link(private=PRIVATE_TOKEN)
        for pasted in (f"  {link}\n", f'"{link}"', f"Location: {link}", make_link(pad=False), make_link(quote=True),
                       make_link(private=PRIVATE_TOKEN, pad=False, quote=True)):
            with self.subTest(pasted=pasted[:40]):
                self.assertEqual(moodle.decode_launch_link(pasted, PASSPORT), TOKEN)

    def test_urlsafe_alphabet(self):
        # a signature/token pair whose base64 has + or /: search a few passports until one does
        for i in range(400):
            passport = f"p{i}"
            link = make_link(passport=passport, private=PRIVATE_TOKEN)
            if "+" in link or "/" in link:
                head, data = link.split("token=")
                swapped = head + "token=" + data.replace("+", "-").replace("/", "_")
                self.assertEqual(moodle.decode_launch_link(swapped, passport), TOKEN)
                return
        self.fail("no passport produced + or /")

    def test_wrong_passport(self):
        with self.assertRaises(moodle.LinkError) as ctx:
            moodle.decode_launch_link(make_link(passport="someone-else"), PASSPORT)
        self.assertIn("different attempt", ctx.exception.message)
        self.assertNotIn(TOKEN, ctx.exception.message)

    def test_wrong_site_root(self):
        with self.assertRaises(moodle.LinkError):
            moodle.decode_launch_link(make_link(root="https://evil.example"), PASSPORT)

    def test_malformed(self):
        import base64
        def enc(text):
            return "moodlemobile://token=" + base64.b64encode(text.encode()).decode()
        sig = moodle.signature(PASSPORT)
        cases = {
            "empty": "", "blank": "   ", "none": None, "number": 5,
            "other scheme": "https://moodle.example.edu/?token=abc",
            "no payload": "moodlemobile://token=",
            "not base64": "moodlemobile://token=!!!!",
            "one part": enc("justonepart"),
            "four parts": enc(f"{sig}:::{TOKEN}:::{PRIVATE_TOKEN}:::extra"),
            "empty token": enc(f"{sig}::: "),
            "short token": enc(f"{sig}:::abc"),
            "token with junk": enc(f"{sig}:::{TOKEN[:10]}!!{TOKEN[12:]}"),
            "not utf-8": "moodlemobile://token=" + base64.b64encode(b"\xff\xfe\xfd:::\xff").decode(),
            "truncated": make_link()[:-40],
        }
        for name, link in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(moodle.LinkError) as ctx:
                    moodle.decode_launch_link(link, PASSPORT)
                self.assertNotIn(TOKEN, ctx.exception.message)


class ConnectTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.connector = moodle.Connector(clock=lambda: self.now[0])
        self.fake = FakeMoodle({"core_webservice_get_site_info": SITE_INFO})

    def make_client(self, token):
        return moodle.Client(token, gap=0)

    def begin(self):
        out = self.connector.begin()
        passport = re.search(r"passport=([0-9a-f]+)", out["launch_url"]).group(1)
        return out, passport

    def test_begin_returns_a_launch_url(self):
        out, passport = self.begin()
        self.assertTrue(out["launch_url"].startswith("https://moodle.example.edu/admin/tool/mobile/launch.php?"))
        self.assertEqual(out["expires_in"], 600)
        self.assertEqual(len(passport), 16)

    def test_finish_tests_then_stores_the_key(self):
        store = FakeCredStore()
        _, passport = self.begin()
        with NoNetwork(store=store, urlopen=self.fake):
            user = self.connector.finish(make_link(passport=passport, private=PRIVATE_TOKEN), self.make_client)
        self.assertEqual(user["user"], "Test Student")
        self.assertEqual(user["userid"], 4242)
        self.assertEqual(moodle.connected_message(user), "Connected as Test Student (user 4242).")
        self.assertEqual(store.items, {"Compass/Moodle": TOKEN, "Compass/MoodleHost": "https://moodle.example.edu"})                 # token only, no private token
        self.assertEqual(self.fake.functions, ["core_webservice_get_site_info"])
        self.assertEqual(self.fake.requests[0]["params"]["wstoken"], TOKEN)

    def test_a_link_works_once(self):
        _, passport = self.begin()
        with NoNetwork(urlopen=self.fake):
            self.connector.finish(make_link(passport=passport), self.make_client)
            with self.assertRaises(moodle.LinkError) as ctx:
                self.connector.finish(make_link(passport=passport), self.make_client)
        self.assertIn("Open Moodle first", ctx.exception.message)

    def test_without_begin(self):
        with NoNetwork(urlopen=self.fake):
            with self.assertRaises(moodle.LinkError) as ctx:
                self.connector.finish(make_link(), self.make_client)
        self.assertIn("Open Moodle first", ctx.exception.message)
        self.assertEqual(self.fake.requests, [])

    def test_passport_expires_after_ten_minutes(self):
        _, passport = self.begin()
        self.now[0] += 601
        with NoNetwork(urlopen=self.fake):
            with self.assertRaises(moodle.LinkError) as ctx:
                self.connector.finish(make_link(passport=passport), self.make_client)
        self.assertIn("timed out", ctx.exception.message)
        self.assertEqual(self.fake.requests, [])

    def test_still_valid_at_ten_minutes(self):
        _, passport = self.begin()
        self.now[0] += 600
        with NoNetwork(urlopen=self.fake):
            self.connector.finish(make_link(passport=passport), self.make_client)

    def test_wrong_passport_stores_nothing_and_can_retry(self):
        store = FakeCredStore()
        _, passport = self.begin()
        with NoNetwork(store=store, urlopen=self.fake):
            with self.assertRaises(moodle.LinkError):
                self.connector.finish(make_link(passport="old-attempt"), self.make_client)
            self.assertEqual(store.items, {})
            self.assertEqual(self.fake.requests, [])
            self.connector.finish(make_link(passport=passport), self.make_client)       # the right one still works
        self.assertIn("Compass/Moodle", store.items)

    def test_a_new_begin_replaces_the_old_passport(self):
        _, first = self.begin()
        _, second = self.begin()
        with NoNetwork(urlopen=self.fake):
            with self.assertRaises(moodle.LinkError):
                self.connector.finish(make_link(passport=first), self.make_client)
            self.connector.finish(make_link(passport=second), self.make_client)

    def test_moodle_rejects_the_key(self):
        store = FakeCredStore()
        _, passport = self.begin()
        fake = FakeMoodle({"core_webservice_get_site_info": {"exception": "e", "errorcode": "invalidtoken", "message": "x"}})
        with NoNetwork(store=store, urlopen=fake):
            with self.assertRaises(moodle.LinkError) as ctx:
                self.connector.finish(make_link(passport=passport), self.make_client)
        self.assertIn("did not accept", ctx.exception.message)
        self.assertEqual(store.items, {})

    def test_network_down_stores_nothing(self):
        store = FakeCredStore()
        _, passport = self.begin()
        with NoNetwork(store=store, urlopen=FakeMoodle(error=urllib.error.URLError("down"))):
            with self.assertRaises(moodle.Unreachable):
                self.connector.finish(make_link(passport=passport), self.make_client)
        self.assertEqual(store.items, {})

    def test_odd_site_info_stores_nothing(self):
        store = FakeCredStore()
        _, passport = self.begin()
        with NoNetwork(store=store, urlopen=FakeMoodle({"core_webservice_get_site_info": {"fullname": "No id"}})):
            with self.assertRaises(moodle.MoodleError):
                self.connector.finish(make_link(passport=passport), self.make_client)
        self.assertEqual(store.items, {})

    def test_storage_unavailable_is_reported_before_any_call(self):
        store = FakeCredStore(available=False)
        _, passport = self.begin()
        with NoNetwork(store=store, urlopen=self.fake):
            with self.assertRaises(moodle.StorageError) as ctx:
                self.connector.finish(make_link(passport=passport), self.make_client)
        self.assertIn("switched off", ctx.exception.message)
        self.assertEqual(self.fake.requests, [])

    def test_site_user_defaults(self):
        self.assertEqual(moodle.site_user({"userid": 3})["user"], "your Moodle account")
        for bad in (None, [], {}, {"userid": "3"}, {"userid": True}):
            with self.assertRaises(moodle.MoodleError):
                moodle.site_user(bad)


class StorageTests(unittest.TestCase):
    def test_token_round_trip(self):
        store = FakeCredStore()
        with NoNetwork(store=store):
            self.assertFalse(moodle.has_token())
            moodle.save_token(TOKEN)
            self.assertTrue(moodle.has_token())
            self.assertEqual(moodle.stored_token(), TOKEN)
            self.assertTrue(moodle.forget_token())
            self.assertFalse(moodle.forget_token())
            self.assertIsNone(moodle.stored_token())

    def test_failures_become_storage_errors_with_no_plain_text_fallback(self):
        store = FakeCredStore(fail=True)
        with NoNetwork(store=store):
            for fn in (moodle.stored_token, moodle.has_token, moodle.forget_token, moodle.has_calendar_url,
                       moodle.forget_calendar_url, lambda: moodle.save_token(TOKEN)):
                with self.assertRaises(moodle.StorageError):
                    fn()
        self.assertEqual(store.items, {})

    def test_calendar_url_validation(self):
        good = "https://moodle.example.edu/calendar/export_execute.php?userid=4242&authtoken=abc123&preset_what=all&preset_time=recentupcoming"
        self.assertEqual(moodle.validate_calendar_url(f"  {good}\n"), good)
        self.assertEqual(moodle.validate_calendar_url(f'"{good}"'), good)
        bad = ["", None, "http://moodle.example.edu/calendar/export_execute.php?authtoken=a",
               "https://evil.example/calendar/export_execute.php?authtoken=a",
               "https://moodle.example.edu.evil.example/calendar/export_execute.php?authtoken=a",
               "https://moodle.example.edu/other.php?authtoken=a",
               "https://moodle.example.edu/calendar/export_execute.php?userid=1",
               "https://moodle.example.edu/calendar/export_execute.php?authtoken=" + "a" * 700]
        for url in bad:
            with self.subTest(url=str(url)[:50]):
                with self.assertRaises(moodle.LinkError):
                    moodle.validate_calendar_url(url)

    def test_calendar_url_is_stored_like_the_key(self):
        store = FakeCredStore()
        url = "https://moodle.example.edu/calendar/export_execute.php?userid=1&authtoken=zzz"
        with NoNetwork(store=store):
            moodle.save_calendar_url(url)
            self.assertTrue(moodle.has_calendar_url())
            self.assertEqual(moodle.stored_calendar_url(), url)
            with self.assertRaises(moodle.LinkError):
                moodle.save_calendar_url("https://moodle.example.edu/nothing")
            self.assertEqual(store.items, {"Compass/MoodleCalendar": url})
            self.assertTrue(moodle.forget_calendar_url())
            self.assertFalse(moodle.has_calendar_url())


if __name__ == "__main__":
    unittest.main()
