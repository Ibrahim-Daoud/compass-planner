"""One-click Moodle connect: the per-user link handler (app/linkhandler.py), the helper script
(tools/moodle_link.py) and the /api/moodle/handler routes. Registry tests use a throwaway
``compass-test-<uuid>`` scheme and always delete it; the real ``moodlemobile`` key is never touched."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import compass_main
from app import instance, linkhandler
from tests.test_api import ApiCase
from tests.test_instance import serve_compass, use_secret

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("moodle_link", ROOT / "tools" / "moodle_link.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

LINK = "moodlemobile://token=c2lnOjo6dG9rZW4="


@unittest.skipUnless(linkhandler.available(), "Windows registry only")
class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.scheme = f"compass-test-{uuid.uuid4().hex[:12]}"
        self.cmd = linkhandler.command(extra=("--scheme", self.scheme))

    def tearDown(self):
        import winreg
        base = f"{linkhandler.CLASSES}\\{self.scheme}"
        for sub in (r"shell\open\command", r"shell\open", "shell", "DefaultIcon", ""):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{base}\\{sub}" if sub else base)
            except OSError:
                pass

    def test_off_until_registered_then_on_and_current(self):
        self.assertEqual(linkhandler.status(self.scheme, self.cmd),
                         {"available": True, "on": False, "current": False, "other_app": False})
        st = linkhandler.register(self.scheme, self.cmd)
        self.assertEqual(st, {"available": True, "on": True, "current": True, "other_app": False})
        found = linkhandler._read(self.scheme)
        self.assertEqual(found["description"], linkhandler.DESCRIPTION)
        self.assertTrue(found["command"].endswith('"%1"'))
        self.assertIn(str(linkhandler.SCRIPT), found["command"])

    def test_register_twice_is_harmless(self):
        linkhandler.register(self.scheme, self.cmd)
        self.assertTrue(linkhandler.register(self.scheme, self.cmd)["current"])

    def test_a_moved_copy_is_reported_stale(self):
        linkhandler.register(self.scheme, self.cmd)
        st = linkhandler.status(self.scheme, linkhandler.command(Path("D:/elsewhere/moodle_link.py")))
        self.assertEqual((st["on"], st["current"]), (True, False))

    def test_unregister_removes_everything_and_is_idempotent(self):
        linkhandler.register(self.scheme, self.cmd)
        self.assertFalse(linkhandler.unregister(self.scheme)["on"])
        self.assertFalse(linkhandler._read(self.scheme)["exists"])
        self.assertFalse(linkhandler.unregister(self.scheme)["on"])

    def test_another_apps_key_is_never_changed_or_removed(self):
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, f"{linkhandler.CLASSES}\\{self.scheme}") as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:Moodle desktop")
        self.assertTrue(linkhandler.status(self.scheme, self.cmd)["other_app"])
        with self.assertRaises(linkhandler.HandlerError):
            linkhandler.register(self.scheme, self.cmd)
        with self.assertRaises(linkhandler.HandlerError):
            linkhandler.unregister(self.scheme)
        self.assertEqual(linkhandler._read(self.scheme)["description"], "URL:Moodle desktop")


class FakeCompass:
    """A tiny stand-in for POST /api/moodle/connect that records what it received. ``proves``: answer the health
    check the way a real Compass of this user does; without it, it is just some program on the port."""

    def __init__(self, status=200, body=None, proves=True):
        received = self.received = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                challenge = self.path.partition("challenge=")[2]
                health = {"ok": True, "app": "compass"}
                if proves:
                    health["proof"] = instance.proof(instance.read_secret(), self.server.server_address[1], challenge)
                payload = json.dumps(health).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                received.append({"path": self.path, "x": self.headers.get("X-Compass"),
                                 "body": json.loads(self.rfile.read(length))})
                payload = json.dumps(body or {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class ToolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        use_secret(self, self.home)              # never the user's own data folder, or their running Compass

    def run_script(self, *argv):
        """The script the way Windows runs it: its own process, from some other folder."""
        out = self.home / "result.json"
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "moodle_link.py"), "--result-file", str(out), *argv],
                              cwd=self.home, env={**os.environ, "COMPASS_HOME": str(self.home)},
                              capture_output=True, timeout=30)
        return done.returncode, json.loads(out.read_text(encoding="utf-8"))

    def test_the_script_finds_the_running_compass_by_itself(self):
        port = serve_compass(self, self.home / "a.db")
        instance.write_port(port)
        code, result = self.run_script(LINK)
        self.assertEqual((code, result["ok"]), (1, False))
        self.assertNotEqual(result["message"], tool.NOT_RUNNING)        # Compass's own answer: no sign-in was open

    def test_the_script_sends_nothing_when_compass_is_not_found(self):
        (self.home / "compass.secret").unlink()                            # so nothing can prove itself
        self.assertEqual(self.run_script(LINK), (1, {"ok": False, "message": tool.NOT_RUNNING}))

    def test_without_a_port_the_key_goes_to_the_compass_that_was_found(self):
        with FakeCompass(body={"message": "ok"}) as fake, \
                mock.patch.object(tool.instance, "find_running", return_value=fake.port):
            self.assertEqual(self.run_tool(LINK)[0], 0)
        self.assertEqual(len(fake.received), 1)
        with mock.patch.object(tool.instance, "find_running", return_value=None), \
                mock.patch.object(tool, "send") as send:
            self.assertEqual(self.run_tool(LINK), (1, {"ok": False, "message": tool.NOT_RUNNING}))
        send.assert_not_called()

    def test_a_port_that_cannot_prove_it_is_compass_gets_nothing(self):
        with FakeCompass(proves=False) as fake:
            code, result = self.run_tool("--port", str(fake.port), LINK)
        self.assertEqual((code, result), (1, {"ok": False, "message": tool.NOT_RUNNING}))
        self.assertEqual(fake.received, [])

    def test_the_installed_app_takes_nothing_but_a_link_from_the_link(self):
        """``--moodle-link`` is followed by whatever the browser sent, here the name of an option."""
        said = []
        with mock.patch.object(compass_main, "_load_moodle_link", return_value=tool), \
                mock.patch.object(tool, "report", lambda ok, message, result_file: said.append((ok, result_file))):
            code = compass_main.main(["--moodle-link", f"--result-file={self.home / 'planted.json'}"])
        self.assertEqual((code, said), (2, [(False, None)]))            # report is replaced: no message box

    def test_flags_cannot_be_abbreviated(self):
        self.assertIsNone(tool.parse_args(["--po", "1", LINK]).port)

    def run_tool(self, *argv):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "result.json"
            code = tool.main([*argv[:-1], "--result-file", str(out), argv[-1]])
            return code, json.loads(out.read_text(encoding="utf-8"))

    def test_passes_the_link_to_compass_and_reports_success(self):
        with FakeCompass(body={"connected": True, "message": "Connected as Test Student (user 4242)."}) as fake:
            code, result = self.run_tool("--port", str(fake.port), LINK)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"ok": True, "message": "Connected as Test Student (user 4242)."})
        self.assertEqual(fake.received, [{"path": "/api/moodle/connect", "x": "1", "body": {"link": LINK}}])

    def test_reports_compasss_own_error(self):
        with FakeCompass(status=400, body={"error": "That attempt timed out after 10 minutes. Press Open Moodle again."}) as fake:
            code, result = self.run_tool("--port", str(fake.port), LINK)
        self.assertEqual((code, result["ok"]), (1, False))
        self.assertIn("timed out", result["message"])

    def test_compass_not_running(self):
        with FakeCompass() as fake:
            port = fake.port
        code, result = self.run_tool("--port", str(port), LINK)
        self.assertEqual((code, result), (1, {"ok": False, "message": tool.NOT_RUNNING}))

    def test_other_links_are_dropped_without_sending(self):
        with FakeCompass() as fake:
            for bad in ("https://example.com/?token=x", "moodlemobilex://token=x", "", "moodlemobile://" + "a" * 5000):
                code, result = self.run_tool("--port", str(fake.port), bad)
                self.assertEqual((code, result["ok"]), (2, False), bad[:30])
        self.assertEqual(fake.received, [])

    def test_the_link_is_never_printed(self):
        with FakeCompass(status=400, body={"error": "Moodle did not accept that key."}) as fake, \
                mock.patch("sys.stdout") as out, mock.patch("sys.stderr") as err:
            self.run_tool("--port", str(fake.port), LINK)
        written = "".join(str(c) for c in out.mock_calls + err.mock_calls)
        self.assertNotIn("c2lnOjo6dG9rZW4", written)

    def test_the_slash_windows_adds_is_removed(self):
        with FakeCompass(body={"message": "ok"}) as fake:
            self.run_tool("--port", str(fake.port), LINK + "/")
        self.assertEqual(fake.received[0]["body"]["link"], LINK)

    def test_a_real_trailing_slash_in_the_key_is_kept(self):
        self.assertEqual(tool.clean("moodlemobile://token=ab/c"), "moodlemobile://token=ab/c")
        self.assertEqual(tool.clean("moodlemobile://token=abcd/"), "moodlemobile://token=abcd")
        self.assertEqual(tool.clean("moodlemobile://token=abc/"), "moodlemobile://token=abc/")

    def test_custom_scheme_for_the_setup_check(self):
        with FakeCompass(body={"message": "ok"}) as fake:
            code, _ = self.run_tool("--scheme", "compass-test-x", "--port", str(fake.port), "compass-test-x://token=abc")
        self.assertEqual(code, 0)


class HandlerRouteTests(ApiCase):
    OFF = {"available": True, "on": False, "current": False, "other_app": False}
    ON = {"available": True, "on": True, "current": True, "other_app": False}

    def test_status_set_up_and_turn_off(self):
        with mock.patch.object(linkhandler, "status", return_value=self.OFF):
            self.assertEqual(self.ok(self.get("/api/moodle/handler")), self.OFF)
        with mock.patch.object(linkhandler, "register", return_value=self.ON) as reg:
            self.assertEqual(self.ok(self.post("/api/moodle/handler", {})), self.ON)
        reg.assert_called_once_with()
        with mock.patch.object(linkhandler, "unregister", return_value=self.OFF):
            self.assertEqual(self.ok(self.delete("/api/moodle/handler")), self.OFF)

    def test_refusals_are_409_with_a_plain_message(self):
        err = linkhandler.HandlerError("Another app already opens Moodle links on this computer, so Compass left it alone.")
        with mock.patch.object(linkhandler, "register", side_effect=err):
            self.rejects(self.post("/api/moodle/handler", {}), 409, "another app")
        with mock.patch.object(linkhandler, "unregister", side_effect=PermissionError("denied")):
            self.rejects(self.delete("/api/moodle/handler"), 409, "did not let compass")

    def test_writes_need_the_compass_header(self):
        with mock.patch.object(linkhandler, "register") as reg:
            status, _, _ = self.request("POST", "/api/moodle/handler", {}, write_header=False)
        self.assertEqual(status, 403)
        reg.assert_not_called()


class FrozenCommandTests(unittest.TestCase):
    def test_frozen_command_runs_the_exe_with_moodle_link(self):
        with mock.patch.object(linkhandler.paths, "frozen", return_value=True),                 mock.patch.object(linkhandler.sys, "executable", r"C:\Apps\Compass\Compass.exe"):
            self.assertEqual(linkhandler.command(), r'"C:\Apps\Compass\Compass.exe" --moodle-link "%1"')

    def test_not_frozen_keeps_pythonw_and_the_script(self):
        cmd = linkhandler.command()
        self.assertIn("moodle_link.py", cmd)
        self.assertTrue(cmd.endswith('"%1"'))
        self.assertNotIn("--moodle-link", cmd)

    def test_the_link_cannot_add_options(self):
        """Windows pastes the link into the command, so a quote in it could end the argument and start an option."""
        with mock.patch.object(linkhandler.paths, "frozen", return_value=False):
            cmd = linkhandler.command(extra=("--scheme", "compass-test-x"))
        self.assertTrue(cmd.endswith(' --scheme compass-test-x -- "%1"'), cmd)
        args = tool.parse_args(["--", LINK, "--result-file", "elsewhere.json"])
        self.assertEqual((args.link, args.result_file, args.port), (LINK, None, None))


if __name__ == "__main__":
    unittest.main()
