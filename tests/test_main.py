import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import compass_main
from app import api, instance, server

from tests.test_instance import serve_other, use_secret


class QuitServer:
    """A real Compass that stops when /api/quit arrives, like the real one."""

    def __init__(self, case, db_file):
        self.app = api.App(db_file)
        self.app.secret = instance.read_secret()
        self.httpd = server.make_server(self.app, 0)
        self.port = self.httpd.server_address[1]
        self.app.request_stop = lambda: threading.Timer(0.1, self.httpd.shutdown).start()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        case.addCleanup(self.close)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class QuitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        use_secret(self, self.tmp.name)
        # The PC running the tests may have a real Compass open: its instance name must not decide anything here.
        self.held = mock.patch.object(compass_main.instance, "held", return_value=False).start()
        self.addCleanup(mock.patch.stopall)

    def _quit_quietly(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = compass_main.quit_running(wait=0, **kwargs)
        return code, out.getvalue()

    def test_quit_fails_when_compass_keeps_answering(self):
        with mock.patch.object(compass_main._NO_PROXY, "open"), \
                mock.patch.object(compass_main.instance, "probe", return_value={"app": "compass"}):
            code, out = self._quit_quietly(port=8767)
        self.assertEqual(code, 1)
        self.assertIn("still running", out)

    def test_a_refused_request_does_not_mean_not_running(self):
        refused = urllib.error.HTTPError("u", 409, "no", {}, None)
        with mock.patch.object(compass_main._NO_PROXY, "open", side_effect=refused), \
                mock.patch.object(compass_main.instance, "probe", return_value={"app": "compass"}):
            code, out = self._quit_quietly(port=8767)
        self.assertEqual(code, 1)
        self.assertNotIn("not running", out)

    def test_quit_fails_while_the_process_still_holds_the_instance_name(self):
        self.held.return_value = True                          # the port has closed, the program has not ended
        with mock.patch.object(compass_main._NO_PROXY, "open"), \
                mock.patch.object(compass_main.instance, "find_running", return_value=8767), \
                mock.patch.object(compass_main.instance, "probe", return_value=None):
            self.assertEqual(self._quit_quietly()[0], 1)

    def test_quit_fails_when_compass_is_there_but_never_answers(self):
        self.held.return_value = True
        with mock.patch.object(compass_main._NO_PROXY, "open") as opened, \
                mock.patch.object(compass_main.instance, "find_running", return_value=None):
            code, out = self._quit_quietly()
        self.assertEqual(code, 1)
        self.assertNotIn("not running", out)
        opened.assert_not_called()

    def test_quit_waits_for_a_compass_that_is_still_starting(self):
        self.held.side_effect = [True, False]                  # held while starting, free after it has quit
        with mock.patch.object(compass_main._NO_PROXY, "open") as opened, \
                mock.patch.object(compass_main.instance, "find_running", side_effect=[None, 8767]), \
                mock.patch.object(compass_main.instance, "probe", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(compass_main.quit_running(wait=5), 0)
        opened.assert_called_once()

    def test_quit_stops_the_running_instance_by_port(self):
        srv = QuitServer(self, Path(self.tmp.name) / "a.db")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = compass_main.main(["--quit", "--port", str(srv.port)])
        self.assertEqual(code, 0)
        self.assertIn("closed", out.getvalue())
        srv.thread.join(5)
        self.assertFalse(srv.thread.is_alive())

    def test_quit_finds_the_port_from_the_port_file(self):
        srv = QuitServer(self, Path(self.tmp.name) / "a.db")
        with mock.patch.dict("os.environ", {"COMPASS_HOME": self.tmp.name}):
            instance.write_port(srv.port)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(compass_main.main(["--quit"]), 0)
        srv.thread.join(5)
        self.assertFalse(srv.thread.is_alive())

    def test_quit_when_nothing_runs_is_not_an_error(self):
        with mock.patch.object(compass_main.instance, "find_running", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(compass_main.main(["--quit"]), 0)
        self.assertIn("not running", out.getvalue())

    def test_quit_sends_the_compass_header(self):
        seen = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(request, timeout=None):
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["header"] = request.get_header("X-compass")
            return Resp()

        with mock.patch.object(compass_main._NO_PROXY, "open", fake_open), \
                mock.patch.object(compass_main.instance, "probe", side_effect=[{"app": "compass"}, None]), \
                contextlib.redirect_stdout(io.StringIO()):
            compass_main.quit_running(8767)
        self.assertEqual(seen, {"url": "http://127.0.0.1:8767/api/quit", "method": "POST", "header": "1"})

    def test_quit_never_posts_to_a_port_that_is_not_compass(self):
        other = serve_other(self)
        with mock.patch.object(compass_main._NO_PROXY, "open") as opened,                 contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(compass_main.main(["--quit", "--port", str(other)]), 0)
        opened.assert_not_called()
        self.assertIn("not running", out.getvalue())


class HeldTests(unittest.TestCase):
    NAME = r"Local\CompassApp-test-held-%d" % os.getpid()

    @unittest.skipUnless(sys.platform == "win32", "named mutexes are Windows")
    def test_it_sees_the_name_without_taking_it(self):
        self.assertFalse(instance.held(self.NAME))
        mutex = instance.acquire(self.NAME)
        self.addCleanup(mutex.release)
        self.assertTrue(instance.held(self.NAME))
        mutex.release()
        self.assertFalse(instance.held(self.NAME))             # asking did not keep the name alive

    def test_elsewhere_nothing_is_held(self):
        with mock.patch.object(instance.sys, "platform", "linux"):
            self.assertFalse(instance.held(self.NAME))


class RoutingTests(unittest.TestCase):
    def test_default_runs_the_server_and_enables_ollama(self):
        with mock.patch("app.server.main", return_value=0) as run, \
                mock.patch("app.ollama.enable_autostart") as autostart:
            self.assertEqual(compass_main.main([]), 0)
        run.assert_called_once_with([])
        autostart.assert_called_once()

    def test_background_port_and_db_pass_through(self):
        with mock.patch("app.server.main", return_value=0) as run, mock.patch("app.ollama.enable_autostart"):
            compass_main.main(["--background", "--port", "9001", "--db", "x.db"])
        run.assert_called_once_with(["--port", "9001", "--background", "--db", "x.db"])

    def test_quit_and_moodle_link_do_not_start_the_server_or_ollama(self):
        with mock.patch("app.server.main") as run, mock.patch("app.ollama.enable_autostart") as autostart, \
                mock.patch.object(compass_main, "quit_running", return_value=0):
            compass_main.main(["--quit"])
        run.assert_not_called()
        autostart.assert_not_called()


class MoodleLinkTests(unittest.TestCase):
    LINK = "moodlemobile://token=QUJDRA=="

    def test_posts_the_link_to_the_running_instance_via_the_result_file(self):
        seen = {}

        class Handler:
            pass

        with tempfile.TemporaryDirectory() as tmp:
            result = Path(tmp) / "r.json"
            srv = QuitServer(self, Path(tmp) / "a.db")
            module = compass_main._load_moodle_link()
            real_report = module.report

            def report(ok, message, result_file):
                seen["called"] = (ok, message)
                real_report(ok, message, str(result))

            with mock.patch.object(compass_main, "_load_moodle_link", return_value=module), \
                    mock.patch.object(module, "report", report), \
                    mock.patch.object(compass_main.instance, "find_running", return_value=srv.port):
                code = compass_main.main(["--moodle-link", self.LINK])
            self.assertEqual(code, 1)                      # no Moodle passport open, so Compass refuses it
            self.assertFalse(seen["called"][0])
            self.assertIn("ok", json.loads(result.read_text()))
            self.assertNotIn("QUJDRA", result.read_text())     # the key is never written anywhere

    def test_a_wrong_link_sends_nothing(self):
        module = compass_main._load_moodle_link()
        with mock.patch.object(compass_main, "_load_moodle_link", return_value=module), \
                mock.patch.object(module, "report"), mock.patch.object(module, "send") as send, \
                mock.patch.object(compass_main.instance, "find_running", return_value=None):
            self.assertEqual(compass_main.main(["--moodle-link", "https://evil.test/"]), 2)
        send.assert_not_called()

    def test_without_a_verified_compass_the_key_is_not_sent_anywhere(self):
        module = compass_main._load_moodle_link()
        with mock.patch.object(compass_main, "_load_moodle_link", return_value=module), \
                mock.patch.object(module, "send") as send, mock.patch.object(module, "report") as report, \
                mock.patch.object(compass_main.instance, "find_running", return_value=None):
            self.assertEqual(compass_main.main(["--moodle-link", self.LINK]), 1)
        send.assert_not_called()
        self.assertFalse(report.call_args[0][0])

    def test_a_link_cannot_smuggle_other_flags(self):
        """Only the one argument after --moodle-link counts; --quit / --port / --cleanup in the rest are ignored."""
        with mock.patch.object(compass_main, "moodle_link", return_value=0) as run, \
                mock.patch.object(compass_main, "quit_running") as quit_, \
                mock.patch.object(compass_main, "cleanup") as clean, mock.patch("app.server.main") as serve:
            compass_main.main(["--moodle-link", self.LINK, "--quit", "--port", "1", "--cleanup"])
            compass_main.main(["--quit", "--moodle-link", self.LINK])
            compass_main.main(["--moodle-link=" + self.LINK, "--quit"])
        self.assertEqual([c.args for c in run.call_args_list], [(self.LINK,)] * 3)
        quit_.assert_not_called()
        clean.assert_not_called()
        serve.assert_not_called()

    def test_the_link_helper_does_not_use_a_proxy(self):
        module = compass_main._load_moodle_link()
        with mock.patch("urllib.request.urlopen") as plain, \
                mock.patch.object(module._NO_PROXY, "open", side_effect=OSError("down")) as direct:
            ok, _ = module.send(self.LINK, 8765)
        self.assertFalse(ok)
        direct.assert_called_once()
        plain.assert_not_called()


class WindowlessTests(unittest.TestCase):
    def test_parsing_does_not_crash_without_a_console(self):
        with mock.patch.object(compass_main.sys, "stdout", None), mock.patch.object(compass_main.sys, "stderr", None):
            ours, rest = compass_main._parse(["--port", "nope"])
            self.assertIsNone(ours.port)
            self.assertEqual(rest, ["--port", "nope"])
            compass_main._say("hello")              # no crash when stdout is None


if __name__ == "__main__":
    unittest.main()
