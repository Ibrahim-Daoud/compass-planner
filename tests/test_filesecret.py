"""The macOS and Linux secret file (app.host.filesecret), the single-instance lock file (app.host.filelock) and how
app.host.posix chooses them."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import instance, wincred
from app.host import filelock, filesecret, posix

ROOT = Path(__file__).resolve().parent.parent
SECRET = "made-up-test-key-0123456789"


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class FileSecretTests(TempCase):
    def setUp(self):
        super().setUp()
        self.path = self.dir / "new folder" / "secrets.json"
        self.store = filesecret.FileSecrets(self.path)

    def test_write_read_replace_delete(self):
        self.assertIsNone(self.store.read("Compass/test"))
        self.store.write("Compass/test", SECRET)
        self.store.write("Compass/other", "ünicode \" \n ✓")
        self.assertEqual(self.store.read("Compass/test"), SECRET)
        self.store.write("Compass/test", "newer")
        self.assertEqual(filesecret.FileSecrets(self.path).read("Compass/test"), "newer")     # it is on disk
        self.assertEqual(self.store.read("Compass/other"), "ünicode \" \n ✓")
        self.assertTrue(self.store.delete("Compass/test"))
        self.assertFalse(self.store.delete("Compass/test"))
        self.assertTrue(self.store.delete("Compass/other"))
        self.assertFalse(self.path.exists())                                        # nothing left to keep
        self.assertEqual(list(self.path.parent.iterdir()), [])                      # no temporary files either

    def test_looking_creates_nothing(self):
        self.assertTrue(self.store.available())
        self.assertIsNone(self.store.read("Compass/test"))
        self.assertFalse(self.store.delete("Compass/test"))
        self.assertFalse(self.path.parent.exists())

    @unittest.skipIf(os.name == "nt", "file modes are a POSIX thing")
    def test_the_file_is_private_from_the_first_byte_and_stays_so(self):
        old = os.umask(0)
        try:
            with mock.patch.object(filesecret.os, "replace", wraps=os.replace) as replace:
                self.store.write("Compass/test", SECRET)
            temporary = replace.call_args.args[0]
            self.assertEqual(Path(temporary).parent, self.path.parent)
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
            os.chmod(self.path, 0o644)
            self.store.write("Compass/test", "newer")
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        finally:
            os.umask(old)

    def test_a_failed_save_keeps_the_old_keys(self):
        self.store.write("Compass/test", SECRET)
        with mock.patch.object(filesecret.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(wincred.WinCredError) as ctx:
                self.store.write("Compass/test", "newer-secret")
        self.assertNotIn("newer-secret", str(ctx.exception))
        self.assertEqual(self.store.read("Compass/test"), SECRET)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["secrets.json"])

    def test_a_damaged_file_is_reported_and_left_alone(self):
        self.path.parent.mkdir(parents=True)
        for damaged in (b"{not json", b"\xff\xfe\x00", b"[1, 2]", json.dumps({"Compass/test": 5}).encode()):
            self.path.write_bytes(damaged)
            for call in (lambda: self.store.read("Compass/test"), lambda: self.store.write("Compass/test", SECRET),
                         lambda: self.store.delete("Compass/test")):
                with self.assertRaisesRegex(wincred.WinCredError, "damaged"):
                    call()
            self.assertEqual(self.path.read_bytes(), damaged)

    def test_only_compass_names_and_real_secrets(self):
        for call in (lambda: self.store.read("git:github.com"), lambda: self.store.write("Other/x", SECRET),
                     lambda: self.store.delete("")):
            with self.assertRaises(wincred.WinCredError):
                call()
        for nothing in ("", None, 5):
            with self.assertRaises(wincred.WinCredError):
                self.store.write("Compass/test", nothing)
        self.assertFalse(self.path.exists())

    def test_it_lives_in_the_data_folder_under_its_own_name(self):
        from app import paths
        with mock.patch.dict(os.environ, {"COMPASS_HOME": str(self.dir)}):
            self.assertEqual(filesecret.FileSecrets().path(), self.dir / "secrets.json")
            self.assertNotEqual(filesecret.FileSecrets().path(), paths.secret_file())


class PosixSecretsTests(TempCase):
    def test_without_a_credential_manager_the_file_is_used(self):
        with mock.patch.dict(os.environ, {"COMPASS_HOME": str(self.dir)}), \
                mock.patch.object(wincred, "available", lambda: False):
            self.assertTrue(posix.secrets.available())
            posix.secrets.write("Compass/test", SECRET)
            self.assertEqual(posix.secrets.read("Compass/test"), SECRET)
            self.assertIn(SECRET, (self.dir / "secrets.json").read_text(encoding="utf-8"))
            self.assertTrue(posix.secrets.delete("Compass/test"))

    def test_with_a_credential_manager_no_file_is_written(self):
        with mock.patch.dict(os.environ, {"COMPASS_HOME": str(self.dir)}), \
                mock.patch.object(wincred, "available", lambda: True), \
                mock.patch.object(wincred, "write") as write:
            posix.secrets.write("Compass/test", SECRET)
        write.assert_called_once_with("Compass/test", SECRET, "Compass")
        self.assertEqual(list(self.dir.iterdir()), [])


HOLD = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from app.host import filelock
lock = filelock.acquire(Path(sys.argv[2]))
print(lock.owned, flush=True)
sys.stdin.read()
"""


@unittest.skipIf(filelock.fcntl is None, "fcntl is macOS and Linux only")
class FileLockTests(TempCase):
    def hold(self, path):
        """A second process that takes the lock and keeps it until its input closes."""
        child = subprocess.Popen([sys.executable, "-I", "-c", HOLD, str(ROOT), str(path)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.stdin.close)
        self.addCleanup(child.wait, 20)
        self.addCleanup(child.kill)
        return child, child.stdout.readline().strip()

    def test_a_second_process_is_refused_until_the_first_ends(self):
        path = self.dir / "data" / "compass.lock"
        child, owned = self.hold(path)
        self.assertEqual(owned, "True")
        self.assertFalse(filelock.acquire(path).owned)
        child.kill()                                    # a crash releases it too
        child.wait(20)
        lock = filelock.acquire(path)
        self.assertTrue(lock.owned)
        self.assertEqual(self.hold(path)[1], "False")
        lock.release()
        lock.release()                                  # twice is harmless
        self.assertEqual(self.hold(path)[1], "True")
        self.assertTrue(path.is_file())                 # kept: deleting it would split the lock

    def test_a_folder_that_cannot_be_made_does_not_block_the_launch(self):
        (self.dir / "file").write_text("x", encoding="ascii")
        self.assertTrue(filelock.acquire(self.dir / "file" / "compass.lock").owned)

    def test_posix_uses_the_lock_file_when_there_is_no_named_mutex(self):
        with mock.patch.dict(os.environ, {"COMPASS_HOME": str(self.dir)}), \
                mock.patch.object(instance, "acquire", lambda: instance.Mutex(True)):
            first = posix.acquire_instance()
            second = posix.acquire_instance()
        self.addCleanup(first.release)
        self.assertEqual((first.owned, second.owned), (True, False))
        self.assertTrue((self.dir / "compass.lock").is_file())


class NoLockNeededTests(TempCase):
    def test_an_answer_from_the_named_mutex_is_passed_on(self):
        for answer in (instance.Mutex(False), instance.Mutex(True, handle=1234)):
            with mock.patch.dict(os.environ, {"COMPASS_HOME": str(self.dir)}), \
                    mock.patch.object(instance, "acquire", lambda: answer):
                self.assertIs(posix.acquire_instance(), answer)
        self.assertEqual(list(self.dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
