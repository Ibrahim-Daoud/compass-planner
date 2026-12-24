"""app.host: every operating system offers the same names, and they reach the modules that do the work."""

import io
import sys
import types
import unittest
from unittest import mock

from app import host, instance, linkhandler, wincred, winnotify
from app.host import macos, posix, windows
from tests.test_api import ApiCase

IMPLEMENTATIONS = (windows, posix, macos)


class InterfaceTests(unittest.TestCase):
    def test_all_three_expose_every_name(self):
        for impl in IMPLEMENTATIONS:
            for name in host.__all__:
                self.assertTrue(hasattr(impl, name), f"{impl.__name__} lacks {name}")

    def test_each_names_its_own_system(self):
        self.assertEqual([impl.OS for impl in IMPLEMENTATIONS], ["windows", "linux", "macos"])
        self.assertEqual(host.OS, {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux"))

    def test_the_errors_are_the_current_classes(self):
        for impl in IMPLEMENTATIONS:
            self.assertIs(impl.ShellError, winnotify.ShellError)
            self.assertIs(impl.SecretError, wincred.WinCredError)
            self.assertIs(impl.HandlerError, linkhandler.HandlerError)

    def test_labels_and_capabilities_have_one_shape(self):
        for impl in IMPLEMENTATIONS:
            self.assertEqual(set(impl.labels()), {"notifications", "startup"})
            can = impl.capabilities()
            self.assertEqual(set(can), {"notifications", "startup", "links", "secrets", "outlook"})
            self.assertTrue(all(isinstance(v, bool) for v in can.values()), can)
        self.assertEqual(windows.labels(), {"notifications": "Windows notifications", "startup": "Start with Windows"})
        for name in ("notifications", "startup", "outlook"):
            self.assertFalse(posix.capabilities()[name])


class AlertsHostTests(ApiCase):
    def test_alerts_says_which_system_it_is_on(self):
        self.assertEqual(self.ok(self.get("/api/alerts"))["host"],
                         {"os": host.OS, "labels": host.labels(), "can": host.capabilities()})


class DelegationTests(unittest.TestCase):
    def test_patches_on_the_existing_modules_still_reach_callers(self):
        for impl in IMPLEMENTATIONS:
            with mock.patch.object(wincred, "read", return_value="x"), \
                    mock.patch.object(linkhandler, "register", return_value={"on": True}), \
                    mock.patch.object(instance, "acquire", return_value="mutex"), \
                    mock.patch("webbrowser.open", return_value=True) as opened:
                self.assertEqual(impl.secrets.read("Compass/test"), "x")
                self.assertEqual(impl.links.register(), {"on": True})
                self.assertEqual(impl.acquire_instance(), "mutex")
                self.assertTrue(impl.open_browser("http://127.0.0.1:1/"))
            opened.assert_called_once_with("http://127.0.0.1:1/")

    def test_windows_opens_files_with_startfile(self):
        with mock.patch("os.startfile", create=True) as startfile:
            windows.open_file("a.pdf")
        startfile.assert_called_once_with("a.pdf")

    def test_linux_opens_files_with_xdg_open(self):
        with mock.patch.object(posix.subprocess, "Popen") as popen:
            posix.open_file("/tmp/a.pdf")
        self.assertEqual(popen.call_args.args[0], ["xdg-open", "/tmp/a.pdf"])

    def test_a_missing_xdg_open_is_an_os_error(self):
        with mock.patch.object(posix.subprocess, "Popen", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(OSError, "xdg-open is not installed"):
                posix.open_file("/tmp/a.pdf")


class TellUserTests(unittest.TestCase):
    def fake_ctypes(self, **box):
        user32 = types.SimpleNamespace(MessageBoxW=mock.Mock(**box))
        return types.SimpleNamespace(windll=types.SimpleNamespace(user32=user32))

    def test_windows_shows_a_message_box(self):
        fake = self.fake_ctypes()
        with mock.patch.dict(sys.modules, {"ctypes": fake}), mock.patch("sys.stderr", io.StringIO()):
            windows.tell_user("Compass", "Hello")
        self.assertEqual(fake.windll.user32.MessageBoxW.call_args.args[1:3], ("Hello", "Compass"))

    def test_never_raises(self):
        fake = self.fake_ctypes(side_effect=OSError("no desktop"))
        with mock.patch.dict(sys.modules, {"ctypes": fake}), mock.patch("sys.stderr", None):
            windows.tell_user("Compass", "Hello")
            posix.tell_user("Compass", "Hello")

    def test_linux_says_it_on_stderr(self):
        with mock.patch("sys.stderr", io.StringIO()) as err:
            posix.tell_user("Compass", "Hello")
        self.assertEqual(err.getvalue(), "Compass: Hello\n")


if __name__ == "__main__":
    unittest.main()
