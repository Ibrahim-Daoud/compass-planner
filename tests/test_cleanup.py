import tempfile
import unittest
from pathlib import Path
from unittest import mock

import compass_main
from app import cleanup, moodle, winnotify


class FakeCreds:
    def __init__(self, items):
        self.items = dict(items)
        self.deleted = []

    def delete(self, target):
        self.deleted.append(target)
        return self.items.pop(target, None) is not None


class FakeHandler:
    def __init__(self, on=True):
        self.on = on
        self.unregistered = 0

    current = True

    def status(self):
        return {"on": self.on, "current": self.on and self.current}

    def unregister(self):
        self.unregistered += 1
        self.on = False


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "Startup").mkdir()
        self.shell = winnotify.Shell(programs=root, launcher=root / "Compass.exe", windows=True)
        self.exe = str(root / "Compass.exe")
        ours = b"LNK" + self.exe.encode("utf-16-le")          # a .lnk stores its target as UTF-16
        (root / winnotify.SHORTCUT_FILE).write_bytes(ours)
        (root / "Startup" / winnotify.SHORTCUT_FILE).write_bytes(ours)
        (root / "Startup" / "Other.lnk").write_text("x")
        self.root = root

    def test_removes_exactly_what_compass_made(self):
        creds = FakeCreds({moodle.TOKEN_TARGET: "a", moodle.HOST_TARGET: "h", moodle.CALENDAR_TARGET: "c"})
        handler = FakeHandler()
        with mock.patch.object(winnotify, "delete_startup_approved", return_value=True) as approved:
            log = cleanup.run(self.shell, credentials=creds, handler=handler, exe=self.exe, forget_keys=True)
        self.assertEqual(handler.unregistered, 1)
        self.assertFalse((self.root / winnotify.SHORTCUT_FILE).exists())
        self.assertFalse((self.root / "Startup" / winnotify.SHORTCUT_FILE).exists())
        self.assertTrue((self.root / "Startup" / "Other.lnk").exists())          # someone else's shortcut stays
        approved.assert_called_once()
        self.assertEqual(creds.items, {})
        self.assertEqual(sorted(creds.deleted), sorted(cleanup.CREDENTIAL_TARGETS))
        self.assertEqual(len(log), 7)

    def test_the_saved_keys_stay_unless_asked_for(self):
        """Another copy of Compass (portable, or from source) reads the same entries."""
        creds = FakeCreds({moodle.TOKEN_TARGET: "a", moodle.HOST_TARGET: "h", moodle.CALENDAR_TARGET: "c"})
        with mock.patch.object(winnotify, "delete_startup_approved", return_value=True):
            log = cleanup.run(self.shell, credentials=creds, handler=FakeHandler(), exe=self.exe)
        self.assertEqual(creds.deleted, [])
        self.assertEqual(len(creds.items), 3)
        self.assertEqual(len(log), 4)

    def test_another_copys_shortcuts_and_handler_stay(self):
        other = b"LNK" + r"C:\Dev\Compass\pythonw.exe".encode("utf-16-le")
        (self.root / winnotify.SHORTCUT_FILE).write_bytes(other)
        (self.root / "Startup" / winnotify.SHORTCUT_FILE).write_bytes(other)
        handler = FakeHandler()
        handler.current = False                        # Compass's handler, but it points at another copy
        with mock.patch.object(winnotify, "delete_startup_approved", return_value=True) as approved:
            cleanup.run(self.shell, credentials=FakeCreds({}), handler=handler, exe=self.exe)
        self.assertEqual(handler.unregistered, 0)
        self.assertTrue((self.root / winnotify.SHORTCUT_FILE).exists())
        self.assertTrue((self.root / "Startup" / winnotify.SHORTCUT_FILE).exists())
        approved.assert_not_called()

    def test_a_failing_step_does_not_stop_the_others(self):
        creds = FakeCreds({moodle.TOKEN_TARGET: "a"})
        handler = FakeHandler()
        handler.unregister = mock.Mock(side_effect=RuntimeError("belongs to another app"))
        with mock.patch.object(winnotify, "delete_startup_approved", return_value=False):
            log = cleanup.run(self.shell, credentials=creds, handler=handler, exe=self.exe, forget_keys=True)
        self.assertTrue(any("could not remove moodlemobile" in line for line in log))
        self.assertEqual(creds.items, {})

    def test_the_command_runs_it_and_keeps_the_data_folder(self):
        with mock.patch.object(cleanup, "run", return_value=["removed: x"]) as run, \
                mock.patch.object(compass_main, "_say") as say, mock.patch("app.server.main") as serve:
            self.assertEqual(compass_main.main(["--cleanup"]), 0)
        run.assert_called_once_with(forget_keys=False)
        serve.assert_not_called()
        self.assertIn("data folder was kept", say.call_args_list[-1][0][0])

    def test_the_command_forgets_keys_only_with_the_flag(self):
        with mock.patch.object(cleanup, "run", return_value=[]) as run, mock.patch.object(compass_main, "_say"):
            self.assertEqual(compass_main.main(["--cleanup", "--forget-keys"]), 0)
        run.assert_called_once_with(forget_keys=True)


if __name__ == "__main__":
    unittest.main()
