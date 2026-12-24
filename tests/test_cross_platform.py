"""Compass must start on a machine that is not Windows: Windows-only pieces import lazily or are guarded and say they
are not available. Each check runs in a fresh interpreter that pretends to be Linux with no ``winreg``."""

import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRIPT = textwrap.dedent("""
    import sys
    import argparse, ctypes, http.server, json, logging.handlers, mimetypes, sqlite3, subprocess, threading
    import urllib.request, webbrowser, zipfile           # stdlib first: it needs the real platform to import
    sys.platform = "linux"
    sys.modules["winreg"] = None            # `import winreg` now raises ImportError, as on Linux and macOS
    sys.modules["msvcrt"] = None
    sys.path.insert(0, ROOT)

    import app.api, app.server, compass_main    # the imports must not need Windows
    from app import linkhandler, moodle, outlookmail, wincred, winnotify

    assert linkhandler.available() is False
    assert wincred.available() is False
    assert moodle.storage_available() is True     # not in the Credential Manager: in the private file (host.secrets)
    try:
        wincred.read("Compass/test")
    except Exception as err:
        assert "not available" in str(err), err
    res = outlookmail.run_script(3, 50)
    assert res["ok"] is False and "not available" in res["message"], res
    assert outlookmail.uses_new_outlook() is False
    from app import host
    assert host.OS == "linux", host.OS
    assert host.capabilities() == {"notifications": False, "startup": False, "links": False, "secrets": True,
                                   "outlook": False}, host.capabilities()
    assert host.make_shell().available is False
    print("OK")
""")


class NonWindowsStartupTests(unittest.TestCase):
    def test_modules_import_and_report_unavailable(self):
        code = f"ROOT = {str(ROOT)!r}\n" + SCRIPT
        done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, cwd=str(ROOT))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("OK", done.stdout)


if __name__ == "__main__":
    unittest.main()
