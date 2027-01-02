"""app.host.macos with an injected command runner, home folder and program path, so it runs on Windows and Linux."""

import io
import os
import plistlib
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import compass_launcher
from app import cleanup, linkhandler
from app.host import macos
from tests.test_api import ApiCase

ROOT = Path(__file__).resolve().parent.parent
APP = "/Applications/Compass.app/Contents/MacOS/"
SERVER = APP + "CompassServer"


class Runner:
    """Records every command; answers what the test says."""

    def __init__(self, code=0, why="", raises=None):
        self.calls, self.code, self.why, self.raises = [], code, why, raises

    def __call__(self, argv, text=None):
        self.calls.append((argv, text))
        if self.raises:
            raise self.raises
        return self.code, self.why


class HomeCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.plist = self.home / "Library" / "LaunchAgents" / "io.github.ibrahim-daoud.compass.plist"
        self.runner = Runner()

    def shell(self, **kw):
        kw = {"home": self.home, "runner": self.runner, "executable": SERVER, "frozen": True, "macos": True, **kw}
        return macos.Shell(**kw)


class LaunchAgentTests(HomeCase):
    def test_the_plist_starts_the_server_quietly_at_login_and_nothing_else(self):
        shell = self.shell(executable=APP + "Compass")          # the server is named whichever program asks
        self.assertEqual(shell.startup_state()["state"], "off")
        self.assertEqual(shell.create_startup(), self.plist)
        content = plistlib.loads(self.plist.read_bytes())
        log = content.pop("StandardOutPath")
        self.assertEqual(content.pop("StandardErrorPath"), log)
        self.assertTrue(log.endswith("compass.log"))
        self.assertEqual(content, {"Label": "io.github.ibrahim-daoud.compass", "ProgramArguments": [SERVER, "--background"],
                                   "RunAtLoad": True})                          # no KeepAlive: Quit stays quit
        self.assertEqual(shell.startup_state(),
                         {"state": "on", "exists": True, "disabled": False, "path": str(self.plist), "message": ""})
        self.assertEqual([p.name for p in self.plist.parent.iterdir()], [self.plist.name])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.plist.stat().st_mode), 0o644)
        self.assertEqual(self.runner.calls, [])                                 # launchctl is never called
        self.assertTrue(shell.remove_startup())
        self.assertFalse(shell.remove_startup())
        self.assertEqual(shell.startup_state()["state"], "off")

    def test_a_path_with_xml_characters_survives(self):
        program = "/Users/a & b <c>/Applications/Compass.app/Contents/MacOS/CompassServer"
        self.shell(executable=program).create_startup()
        self.assertEqual(plistlib.loads(self.plist.read_bytes())["ProgramArguments"][0], program)

    def test_refused_from_a_translocated_or_mounted_copy(self):
        for folder in ("/private/var/folders/ab/T/AppTranslocation/1F/d/", "/Volumes/Compass/"):
            shell = self.shell(executable=folder + "Compass.app/Contents/MacOS/Compass")
            with self.assertRaisesRegex(macos.ShellError, "Move Compass to Applications first"):
                shell.create_startup()
            self.assertFalse(self.plist.exists())

    def test_from_source_or_elsewhere_it_is_unavailable(self):
        for kw, why in (({"frozen": False}, "source"), ({"macos": False}, "needs macOS")):
            shell = self.shell(**kw)
            state = shell.startup_state()
            self.assertEqual(state["state"], "unavailable")
            self.assertIn(why, state["message"])
            with self.assertRaisesRegex(macos.ShellError, why):
                shell.create_startup()
        self.assertFalse(self.plist.exists())

    def test_a_folder_that_cannot_be_written_is_a_shell_error(self):
        (self.home / "Library").write_text("in the way", encoding="ascii")
        with self.assertRaises(macos.ShellError):
            self.shell().create_startup()


class NotificationTests(HomeCase):
    def test_title_and_body_are_arguments_never_script(self):
        title, body = '-e "quoted" title', 'line one\nsay "boo" & do shell script "rm -rf ~"\0 \\ ✓'
        self.assertEqual(self.shell().toast(title, body, "http://127.0.0.1:8765/#/today"), (True, ""))
        (argv, script), = self.runner.calls
        self.assertEqual(argv, ["/usr/bin/osascript", "-", title, body.replace("\0", "")])
        self.assertEqual(script, macos.NOTIFY_SCRIPT)
        self.assertIn("on run argv", script)
        for piece in ("quoted", "boo", "rm -rf", "127.0.0.1"):
            self.assertNotIn(piece, script)

    def test_a_failure_is_reported_and_never_raised(self):
        self.assertEqual(self.shell(runner=Runner(1, "not allowed")).toast("t", "b", ""), (False, "not allowed"))
        self.assertEqual(self.shell(runner=Runner(2)).toast("t", "b", ""), (False, "osascript stopped with code 2"))
        late = Runner(raises=subprocess.TimeoutExpired("osascript", 30))
        self.assertEqual(self.shell(runner=late).toast("t", "b", ""), (False, "TimeoutExpired"))
        self.assertEqual(self.shell(macos=False).toast("t", "b", ""), (False, "This needs macOS."))

    def test_there_is_no_start_menu_to_miss(self):
        shell = self.shell()
        self.assertTrue(shell.available)
        shell.create_start_menu()
        self.assertTrue(shell.start_menu_exists())
        self.assertIsNone(shell.start_menu_path())
        self.assertFalse(shell.remove_start_menu())
        with self.assertRaises(macos.ShellError):
            self.shell(macos=False).create_start_menu()

    def test_the_real_runner_passes_the_input_and_returns_the_error(self):
        code, why = macos.run([sys.executable, "-I", "-c", "import sys; sys.exit(sys.stdin.read())"], "no such thing")
        self.assertEqual((code, why), (1, "no such thing"))


class LinkTests(unittest.TestCase):
    def test_inside_the_app_the_link_is_declared(self):
        with mock.patch.object(macos.paths, "frozen", return_value=True):
            on = {"available": True, "on": True, "current": True, "other_app": False}
            self.assertEqual((macos.links.available(), macos.links.status(), macos.links.register()), (True, on, on))
            with self.assertRaisesRegex(macos.HandlerError, "built into the Compass app"):
                macos.links.unregister()

    def test_from_source_it_is_the_link_handler_module(self):
        with mock.patch.object(linkhandler, "status", return_value="s"), \
                mock.patch.object(linkhandler, "register", return_value="r"), \
                mock.patch.object(linkhandler, "unregister", return_value="u"), \
                mock.patch.object(linkhandler, "available", return_value=False):
            self.assertEqual((macos.links.available(), macos.links.status(), macos.links.register(),
                              macos.links.unregister()), (False, "s", "r", "u"))


class OtherTests(unittest.TestCase):
    def test_open_file_uses_open_and_says_when_it_fails(self):
        runner = Runner()
        macos.open_file("/tmp/a b.pdf", runner)
        self.assertEqual(runner.calls, [(["/usr/bin/open", "/tmp/a b.pdf"], None)])
        with self.assertRaisesRegex(OSError, "no app knows it"):
            macos.open_file("/tmp/a", Runner(1, "no app knows it"))
        with self.assertRaises(OSError):
            macos.open_file("/tmp/a", Runner(raises=subprocess.TimeoutExpired("open", 30)))

    def test_tell_user_shows_a_dialog_without_waiting_and_never_raises(self):
        started = []
        with mock.patch("sys.stderr", io.StringIO()) as err:
            macos.tell_user("Compass", 'Say "hi"\nagain', lambda argv, text: started.append((argv, text)))
        self.assertEqual(err.getvalue(), 'Compass: Say "hi"\nagain\n')
        self.assertEqual(started, [(["/usr/bin/osascript", "-", "Compass", 'Say "hi"\nagain'], macos.DIALOG_SCRIPT)])
        self.assertIn("giving up after", macos.DIALOG_SCRIPT)
        with mock.patch("sys.stderr", None):
            macos.tell_user("Compass", "Hello", mock.Mock(side_effect=OSError("no osascript")))

    def test_capabilities_keep_start_at_login_for_the_app(self):
        for frozen in (False, True):
            shell = macos.Shell(macos=True, frozen=frozen, home="/nowhere")
            with mock.patch.object(macos, "make_shell", return_value=shell):
                can = macos.capabilities()
            self.assertEqual((can["notifications"], can["startup"], can["secrets"], can["outlook"]),
                             (True, frozen, True, False))


class LauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "data"
        self.patch(mock.patch.dict(os.environ, {"COMPASS_HOME": str(self.data)}))
        self.popen = self.patch(mock.patch.object(compass_launcher.subprocess, "Popen"))
        self.browser = self.patch(mock.patch.object(compass_launcher.host, "open_browser"))
        self.told = self.patch(mock.patch.object(compass_launcher.host, "tell_user"))

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def running(self, *answers):
        self.patch(mock.patch.object(compass_launcher.instance, "find_running", side_effect=answers))

    def test_a_running_compass_is_shown_and_not_started_again(self):
        self.running(8765)
        self.assertEqual(compass_launcher.main([]), 0)
        self.popen.assert_not_called()
        self.browser.assert_called_once_with("http://127.0.0.1:8765/")

    def test_otherwise_the_server_is_started_detached_then_shown(self):
        self.running(None)
        with mock.patch.object(compass_launcher.instance, "wait_for_running", return_value=8766) as wait, \
                mock.patch.object(compass_launcher.paths, "frozen", return_value=True), \
                mock.patch.object(sys, "executable", APP + "Compass"):
            self.assertEqual(compass_launcher.main(["-psn_0_1234", "--quit"]), 0)
        self.assertEqual(self.popen.call_args.args[0], [str(Path(SERVER)), "--background"])
        self.assertTrue(self.popen.call_args.kwargs["start_new_session"])
        self.assertGreater(wait.call_args.kwargs["seconds"], 20)
        self.browser.assert_called_once_with("http://127.0.0.1:8766/")
        self.assertIn("launcher: starting CompassServer", (self.data / "compass.log").read_text(encoding="utf-8"))

    def test_a_server_that_does_not_come_up_is_said_out_loud(self):
        self.running(None, None)
        with mock.patch.object(compass_launcher.instance, "wait_for_running", return_value=None):
            self.assertEqual(compass_launcher.main([]), 1)
        self.popen.side_effect = OSError("not there")
        self.assertEqual(compass_launcher.main([]), 1)
        self.assertEqual(self.told.call_count, 2)
        self.assertIn("compass.log", self.told.call_args.args[1])
        self.browser.assert_not_called()

    def test_a_link_goes_to_the_running_compass_and_nowhere_else(self):
        link = "moodlemobile://token=bWFkZS11cA=="
        with mock.patch.object(compass_launcher.compass_main, "moodle_link", return_value=0) as hand:
            self.assertEqual(compass_launcher.main(["-psn_0_1", link, "--quit"]), 0)
        hand.assert_called_once_with(link)
        self.popen.assert_not_called()
        self.browser.assert_not_called()
        log = (self.data / "compass.log").read_text(encoding="utf-8")
        self.assertIn("Moodle link handled, exit code 0", log)
        self.assertNotIn("bWFkZS11cA", log)

    def test_the_answer_of_the_link_script_is_shown(self):
        self.running(None)                                  # Compass is not running: nothing is sent anywhere
        loader = compass_launcher.compass_main._load_moodle_link
        self.assertEqual(compass_launcher.main(["moodlemobile://token=bWFkZS11cA=="]), 1)
        self.assertIn("isn't running", self.told.call_args.args[1])
        self.assertIs(compass_launcher.compass_main._load_moodle_link, loader)


class SpecTests(unittest.TestCase):
    def test_one_app_two_programs_and_the_link_scheme(self):
        """Run the spec with stand-ins for PyInstaller's classes: what it asks for, not what PyInstaller does."""
        made = {"EXE": [], "COLLECT": [], "BUNDLE": []}

        def record(kind):
            def build(*args, **kw):
                made[kind].append((args, kw))
                return kw.get("name")
            return build

        stand_ins = {kind: record(kind) for kind in made}
        stand_ins["Analysis"] = lambda scripts, **kw: mock.Mock(scripts=scripts)
        stand_ins["PYZ"] = lambda pure: pure
        spec = ROOT / "packaging" / "compass-mac.spec"
        stand_ins["SPECPATH"] = str(spec.parent)
        exec(compile(spec.read_text(encoding="utf-8"), str(spec), "exec"), stand_ins)

        programs = {kw["name"]: (Path(args[1][0]).name, kw["argv_emulation"], kw["console"])
                    for args, kw in made["EXE"]}
        self.assertEqual(programs, {"Compass": ("compass_launcher.py", True, False),
                                    "CompassServer": ("compass_main.py", False, False)})
        self.assertEqual(made["COLLECT"][0][0][0], "Compass")          # first program: the bundle's main one
        bundle = made["BUNDLE"][0][1]
        info = bundle["info_plist"]
        self.assertEqual((bundle["name"], info["CFBundleExecutable"], info["CFBundleIdentifier"], info["LSUIElement"]),
                         ("Compass.app", "Compass", macos.BUNDLE_ID, True))
        self.assertEqual(info["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["moodlemobile"])
        self.assertEqual(compass_launcher.SERVER_NAME, macos.SERVER_NAME)
        self.assertIn("CompassServer", programs)


class Credentials:
    def __init__(self):
        self.deleted = []

    def delete(self, target):
        self.deleted.append(target)
        return True


class CleanupTests(HomeCase):
    def test_cleanup_removes_the_login_item_and_the_saved_keys(self):
        shell, credentials = self.shell(), Credentials()
        shell.create_startup()
        with mock.patch.object(macos.paths, "frozen", return_value=False):
            done = cleanup.run(shell, credentials, macos.links, exe=SERVER, forget_keys=True)
        self.assertFalse(self.plist.exists())
        self.assertEqual(credentials.deleted, list(cleanup.CREDENTIAL_TARGETS))
        self.assertIn("removed: Startup shortcut", done)

    def test_another_copys_login_item_is_left_alone(self):
        shell = self.shell(executable="/Users/x/dev/Compass.app/Contents/MacOS/CompassServer")
        shell.create_startup()
        cleanup.run(shell, Credentials(), macos.links, exe=SERVER)
        self.assertTrue(self.plist.exists())


class AlertsOnMacTests(ApiCase):
    """The Settings > Alerts routes drive the macOS shell the same way they drive the Windows one."""

    def test_notifications_and_start_at_login_through_the_api(self):
        with tempfile.TemporaryDirectory() as home:
            runner = Runner()
            old = self.app.shell
            self.app.shell = macos.Shell(home=home, runner=runner, executable=SERVER, frozen=True, macos=True)
            self.addCleanup(setattr, self.app, "shell", old)
            status = self.ok(self.post("/api/alerts/windows", {"on": True}))
            self.assertEqual((status["windows"]["enabled"], status["windows"]["shortcut"],
                              status["windows"]["active"]), (True, True, True))
            self.assertEqual(self.ok(self.post("/api/alerts/test"))["test"]["ok"], True)
            self.assertEqual(runner.calls[-1][0][:2], ["/usr/bin/osascript", "-"])
            self.assertEqual(self.ok(self.post("/api/alerts/startup", {"on": True}))["startup"]["state"], "on")
            self.assertEqual(self.ok(self.post("/api/alerts/startup", {"on": False}))["startup"]["state"], "off")
            self.ok(self.post("/api/alerts/windows", {"on": False}))


if __name__ == "__main__":
    unittest.main()
