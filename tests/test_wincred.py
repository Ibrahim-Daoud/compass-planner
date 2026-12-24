"""Windows Credential Manager wrapper (V3-DESIGN 3.3, 6). Uses a throwaway target, deleted in tearDown."""

import sys
import unittest
import uuid
from unittest import mock

from app import wincred


class TargetGuardTests(unittest.TestCase):
    """These run everywhere: the target name is checked before the API is touched."""

    def test_only_compass_targets(self):
        for bad in ("", "Git:https://github.com", "compass/Moodle", "Compass", "Compass/" + "x" * 300, None, 5):
            with self.subTest(bad=bad):
                with self.assertRaises(wincred.WinCredError):
                    wincred.read(bad)
                with self.assertRaises(wincred.WinCredError):
                    wincred.write(bad, "secret")
                with self.assertRaises(wincred.WinCredError):
                    wincred.delete(bad)

    def test_not_windows_raises(self):
        # Pretend to be a non-Windows system and use the real functions: they refuse before any Windows API is called.
        from tests import REAL_WINCRED
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(wincred, "available", REAL_WINCRED["available"]):
            self.assertFalse(wincred.available())
            with self.assertRaises(wincred.WinCredError):
                REAL_WINCRED["read"]("Compass/Moodle")


@unittest.skipUnless(sys.platform == "win32", "Windows Credential Manager only")
class RoundTripTests(unittest.TestCase):
    def setUp(self):
        # The suite fakes wincred globally (tests/__init__.py). These tests check the real ctypes code, but only for
        # throwaway "Compass-test-..." targets: any other target goes to the fake, never to the real store.
        from tests import GLOBAL_CRED_STORE, REAL_WINCRED

        def only_test_targets(name):
            def call(target, *args, **kwargs):
                if not str(target).startswith("Compass-test-"):
                    return getattr(GLOBAL_CRED_STORE, name)(target, *args, **kwargs)
                return REAL_WINCRED[name](target, *args, **kwargs)
            return call
        for name in ("read", "write", "delete"):
            patch = mock.patch.object(wincred, name, only_test_targets(name))
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(wincred, "available", REAL_WINCRED["available"])
        patch.start()
        self.addCleanup(patch.stop)
        self.target = f"Compass-test-{uuid.uuid4().hex}"

    def tearDown(self):
        try:
            wincred.delete(self.target)
        except wincred.WinCredError:
            pass

    def test_write_read_delete(self):
        self.assertIsNone(wincred.read(self.target))
        wincred.write(self.target, "tok-123")
        self.assertEqual(wincred.read(self.target), "tok-123")
        self.assertTrue(wincred.delete(self.target))
        self.assertIsNone(wincred.read(self.target))
        self.assertFalse(wincred.delete(self.target))

    def test_overwrite_replaces(self):
        wincred.write(self.target, "first")
        wincred.write(self.target, "second value")
        self.assertEqual(wincred.read(self.target), "second value")

    def test_unicode_and_url(self):
        text = "https://moodle.example.edu/calendar/export_execute.php?userid=1&authtoken=abc&x=ال"
        wincred.write(self.target, text)
        self.assertEqual(wincred.read(self.target), text)

    def test_empty_and_too_long_are_refused(self):
        with self.assertRaises(wincred.WinCredError):
            wincred.write(self.target, "")
        with self.assertRaises(wincred.WinCredError):
            wincred.write(self.target, "x" * (wincred.MAX_CHARS + 1))
        self.assertIsNone(wincred.read(self.target))

    def test_longest_allowed_value(self):
        text = "y" * wincred.MAX_CHARS
        wincred.write(self.target, text)
        self.assertEqual(wincred.read(self.target), text)

    def test_missing_credential(self):
        self.assertIsNone(wincred.read(self.target))
        self.assertFalse(wincred.delete(self.target))


if __name__ == "__main__":
    unittest.main()
