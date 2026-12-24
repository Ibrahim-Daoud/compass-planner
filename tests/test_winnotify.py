"""The Windows side of the exam safety net: toast text, shortcuts and Start with Windows, all against a temp folder.

Nothing here runs PowerShell, shows a toast or touches the registry: the runner and the StartupApproved reader are fakes.
"""

import base64
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath
from unittest import mock

from app import winnotify as w

URL = "http://127.0.0.1:8765/#/today"


class FakeRunner:
    """Stands in for PowerShell. Making a shortcut = writing the file named in COMPASS_LNK."""

    def __init__(self, code=0, why="", make=True, boom=None):
        self.calls = []
        self.code, self.why, self.make, self.boom = code, why, make, boom

    def __call__(self, script, env):
        self.calls.append((script, dict(env)))
        if self.boom:
            raise self.boom
        if self.make and self.code == 0 and "COMPASS_LNK" in env:
            Path(env["COMPASS_LNK"]).write_text("lnk", encoding="utf-8")
        return self.code, self.why


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.launcher = self.root / "app" / "Compass.vbs"
        self.launcher.parent.mkdir()
        self.launcher.write_text("' launcher", encoding="utf-8")
        self.programs = self.root / "Programs"
        self.startup = self.programs / "Startup"
        self.approved = {}
        self.runner = FakeRunner()
        self.shell = self.make()

    def make(self, **kw):
        args = dict(programs=self.programs, startup=self.startup, launcher=self.launcher, runner=self.runner,
                    approved=lambda name: self.approved.get(name), windows=True)
        args.update(kw)
        return w.Shell(**args)


class ToastTests(unittest.TestCase):
    def test_the_toast_xml_is_protocol_activated_and_parses(self):
        root = ET.fromstring(w.toast_xml("SW 612 Quiz 3 is tomorrow at 13:00", "Next study session: Mon 19 Oct.", URL))
        self.assertEqual(root.tag, "toast")
        self.assertEqual(root.get("activationType"), "protocol")
        self.assertEqual(root.get("launch"), URL)
        binding = root.find("visual/binding")
        self.assertEqual(binding.get("template"), "ToastGeneric")
        self.assertEqual([t.text for t in binding.findall("text")],
                         ["SW 612 Quiz 3 is tomorrow at 13:00", "Next study session: Mon 19 Oct."])

    def test_no_second_line_when_there_is_no_body(self):
        root = ET.fromstring(w.toast_xml("Hello", "", URL))
        self.assertEqual(len(root.findall("visual/binding/text")), 1)

    def test_text_is_escaped_so_it_cannot_break_the_xml(self):
        root = ET.fromstring(w.toast_xml('Quiz "A" <b> & more', "it's <ok>", 'http://x/?a=1&b="2"'))
        self.assertEqual(root.find("visual/binding/text").text, 'Quiz "A" <b> & more')
        self.assertEqual(root.get("launch"), 'http://x/?a=1&b="2"')

    def test_the_toast_script_uses_winrt_and_the_app_id_from_the_environment(self):
        s = w.TOAST_SCRIPT
        for needle in ("Windows.UI.Notifications.ToastNotificationManager", "Windows.Data.Xml.Dom.XmlDocument",
                       "$xml.LoadXml($env:COMPASS_TOAST_XML)", "CreateToastNotifier($env:COMPASS_AUMID).Show($toast)"):
            self.assertIn(needle, s)
        self.assertNotIn(w.AUMID, s)                  # the id and the text are never spliced into the script

    def test_powershell_command_encodes_the_script(self):
        cmd = w.powershell_command("Write-Output 'e'")
        self.assertEqual(cmd[0], "powershell.exe")
        for flag in ("-NoProfile", "-NonInteractive", "-EncodedCommand"):
            self.assertIn(flag, cmd)
        self.assertEqual(base64.b64decode(cmd[-1]).decode("utf-16-le"), "Write-Output 'e'")

    def test_the_shortcut_script_sets_the_app_id_through_ipropertystore(self):
        s = w.SHORTCUT_SCRIPT
        for needle in ("IShellLinkW", "IPropertyStore", "IPersistFile", "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3",
                       "key.pid = 5", "[CompassLink]::Make($env:COMPASS_LNK", "$env:COMPASS_AUMID"):
            self.assertIn(needle, s)
        lines = s.splitlines()
        self.assertEqual(len([l for l in lines if l.startswith("'@")]), 1)       # the here-string closes at column 0
        self.assertTrue(any(l.startswith("Add-Type -TypeDefinition @'") for l in lines))
        self.assertEqual(w.AUMID, "Compass.StudyPlanner")


class StartMenuTests(Case):
    def test_it_makes_one_shortcut_carrying_the_app_id(self):
        path = self.shell.create_start_menu()
        self.assertEqual(path, self.programs / "Compass.lnk")
        self.assertTrue(path.is_file())
        script, env = self.runner.calls[0]
        self.assertEqual(script, w.SHORTCUT_SCRIPT)
        self.assertEqual(env["COMPASS_LNK"], str(path))
        self.assertEqual(env["COMPASS_TARGET"], str(self.launcher))
        self.assertEqual(env["COMPASS_AUMID"], "Compass.StudyPlanner")
        self.assertEqual(env["COMPASS_ARGS"], "")
        self.assertEqual(env["COMPASS_DIR"], str(self.launcher.parent))
        self.assertEqual(len(self.runner.calls), 1)

    def test_remove_deletes_only_that_file(self):
        self.shell.create_start_menu()
        other = self.programs / "Other.lnk"
        other.write_text("x", encoding="utf-8")
        self.assertTrue(self.shell.remove_start_menu())
        self.assertFalse(self.shell.start_menu_exists())
        self.assertTrue(other.exists())
        self.assertFalse(self.shell.remove_start_menu())              # already gone: fine

    def test_a_failure_is_a_calm_error(self):
        self.runner.code, self.runner.why = 1, "Add-Type failed"
        with self.assertRaises(w.ShellError) as cm:
            self.shell.create_start_menu()
        self.assertIn("did not create the shortcut", str(cm.exception))
        self.assertIn("Add-Type failed", str(cm.exception))
        self.assertFalse(self.shell.start_menu_exists())

    def test_a_runner_that_made_no_file_is_a_failure(self):
        self.runner.make = False
        with self.assertRaises(w.ShellError):
            self.shell.create_start_menu()


class StartupTests(Case):
    def test_turn_on_makes_one_shortcut_called_compass_in_the_startup_folder(self):
        self.assertEqual(self.shell.startup_state()["state"], "off")
        path = self.shell.create_startup()
        self.assertEqual(path, self.startup / "Compass.lnk")
        self.assertEqual([p.name for p in self.startup.iterdir()], ["Compass.lnk"])
        _, env = self.runner.calls[0]
        self.assertEqual(env["COMPASS_TARGET"], str(self.launcher))
        self.assertEqual(env["COMPASS_ARGS"], "/background")          # starts quietly, no browser tab
        self.assertEqual(env["COMPASS_AUMID"], "")                     # the app id belongs to the Start Menu shortcut only
        state = self.shell.startup_state()
        self.assertEqual((state["state"], state["exists"], state["disabled"]), ("on", True, False))
        self.assertEqual(state["path"], str(path))

    def test_turn_off_deletes_only_that_shortcut(self):
        self.shell.create_startup()
        keep = self.startup / "Something else.lnk"
        keep.write_text("x", encoding="utf-8")
        self.assertTrue(self.shell.remove_startup())
        self.assertEqual(self.shell.startup_state()["state"], "off")
        self.assertTrue(keep.exists())

    def test_disabled_in_task_manager(self):
        self.shell.create_startup()
        self.approved["Compass.lnk"] = bytes([3, 0, 0, 0]) + bytes(8)
        state = self.shell.startup_state()
        self.assertEqual((state["state"], state["exists"], state["disabled"]), ("disabled", True, True))
        self.approved["Compass.lnk"] = bytes([2, 0, 0, 0]) + bytes(8)
        self.assertEqual(self.shell.startup_state()["state"], "on")
        self.approved["Compass.lnk"] = bytes([6, 0, 0, 0]) + bytes(8)
        self.assertEqual(self.shell.startup_state()["state"], "on")

    def test_a_disabled_value_without_a_shortcut_is_just_off(self):
        self.approved["Compass.lnk"] = bytes([3, 0, 0, 0])
        self.assertEqual(self.shell.startup_state()["state"], "off")

    def test_the_value_that_is_read_is_named_like_the_shortcut(self):
        asked = []
        shell = self.make(approved=lambda name: asked.append(name))
        shell.create_startup()
        shell.startup_state()
        self.assertEqual(asked, ["Compass.lnk"])

    def test_approved_values(self):
        self.assertTrue(w.approved_is_disabled(bytes([3, 0, 0, 0])))
        self.assertTrue(w.approved_is_disabled(bytes([7, 0, 0, 0])))
        self.assertFalse(w.approved_is_disabled(bytes([2, 0, 0, 0])))
        self.assertFalse(w.approved_is_disabled(bytes([6, 0, 0, 0])))
        self.assertFalse(w.approved_is_disabled(None))
        self.assertFalse(w.approved_is_disabled(b""))

    def test_unavailable_without_windows_or_the_launcher(self):
        state = self.make(windows=False).startup_state()
        self.assertEqual(state["state"], "unavailable")
        self.assertIn("Windows", state["message"])
        gone = self.make(launcher=self.root / "missing.vbs")
        self.assertEqual(gone.startup_state()["state"], "unavailable")
        with self.assertRaises(w.ShellError):
            gone.create_startup()
        self.assertEqual(self.runner.calls, [])

    def test_the_registry_key_is_the_one_task_manager_uses(self):
        self.assertEqual(w.APPROVED_KEY, r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder")


class ShowToastTests(Case):
    def test_it_needs_the_start_menu_shortcut(self):
        ok, why = self.shell.toast("T", "B", URL)
        self.assertFalse(ok)
        self.assertIn("Start Menu shortcut", why)
        self.assertEqual(self.runner.calls, [])

    def test_it_runs_the_toast_script_with_the_text_in_the_environment(self):
        self.shell.create_start_menu()
        self.runner.calls.clear()
        self.assertEqual(self.shell.toast("Hello & <you>", "Body", URL), (True, ""))
        script, env = self.runner.calls[0]
        self.assertEqual(script, w.TOAST_SCRIPT)
        self.assertEqual(env["COMPASS_AUMID"], "Compass.StudyPlanner")
        root = ET.fromstring(env["COMPASS_TOAST_XML"])
        self.assertEqual(root.get("launch"), URL)
        self.assertEqual(root.find("visual/binding/text").text, "Hello & <you>")

    def test_failures_come_back_as_a_reason_and_never_raise(self):
        self.shell.create_start_menu()
        self.runner.code, self.runner.why = 1, "no toast for you"
        self.assertEqual(self.shell.toast("T", "B", URL), (False, "no toast for you"))
        self.runner.code, self.runner.why = 5, ""
        self.assertEqual(self.shell.toast("T", "B", URL), (False, "PowerShell stopped with code 5"))
        self.runner.boom = OSError("nope")
        self.assertEqual(self.shell.toast("T", "B", URL), (False, "OSError"))

    def test_unavailable_reasons(self):
        self.assertEqual(self.make(windows=False).toast("T", "B", URL), (False, "This needs Windows."))


class DefaultsTests(unittest.TestCase):
    def test_building_a_default_shell_touches_nothing(self):
        shell = w.Shell()
        self.assertEqual(shell.aumid, "Compass.StudyPlanner")
        self.assertEqual(shell.launcher.name, "Compass.vbs")
        if shell.programs:
            self.assertEqual(shell.startup, shell.programs / "Startup")


class FrozenTests(Case):
    """The installed build: shortcuts start Compass.exe itself, with --background."""

    def test_default_launcher_and_args_when_frozen(self):
        with mock.patch.object(w.paths, "frozen", return_value=True),                 mock.patch.object(w.sys, "executable", r"C:\Apps\Compass\Compass.exe"):
            self.assertEqual(w.default_launcher(), Path(r"C:\Apps\Compass\Compass.exe"))
            self.assertEqual(w.startup_args(), "--background")
            self.assertEqual(PureWindowsPath(w.Shell(programs=self.programs, windows=True).launcher).name, "Compass.exe")

    def test_startup_shortcut_gets_the_frozen_argument(self):
        with mock.patch.object(w.paths, "frozen", return_value=True):
            self.shell.create_startup()
        self.assertEqual(self.runner.calls[-1][1]["COMPASS_ARGS"], "--background")

    def test_not_frozen_keeps_the_vbs_launcher(self):
        self.assertEqual(w.default_launcher().name, "Compass.vbs")
        self.assertEqual(w.startup_args(), "/background")


if __name__ == "__main__":
    unittest.main()
