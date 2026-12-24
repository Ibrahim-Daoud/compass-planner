import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import paths


class PathsTests(unittest.TestCase):
    def env(self, **values):
        base = {k: v for k, v in os.environ.items() if k not in ("COMPASS_HOME", "LOCALAPPDATA")}
        base.update(values)
        return mock.patch.dict(os.environ, base, clear=True)

    def test_repo_resources_when_not_frozen(self):
        root = Path(paths.__file__).resolve().parent.parent
        self.assertFalse(paths.frozen())
        self.assertEqual(paths.resource_dir(), root)
        self.assertEqual(paths.web_dir(), root / "web")
        self.assertEqual(paths.tools_dir(), root / "tools")
        self.assertTrue((paths.web_dir() / "index.html").is_file())

    def test_bundle_resources_when_frozen(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", r"C:\bundle", create=True):
            self.assertTrue(paths.frozen())
            self.assertEqual(paths.resource_dir(), Path(r"C:\bundle"))
            self.assertEqual(paths.web_dir(), Path(r"C:\bundle") / "web")

    def test_compass_home_wins(self):
        with tempfile.TemporaryDirectory() as tmp, self.env(COMPASS_HOME=tmp):
            self.assertEqual(paths.data_dir(), Path(tmp))
            self.assertEqual(paths.db_path(), Path(tmp) / "compass.db")
            self.assertEqual(paths.backups_dir(), Path(tmp) / "backups")
            self.assertEqual(paths.log_path(), Path(tmp) / "compass.log")
            self.assertEqual(paths.port_file(), Path(tmp) / "compass.port")

    def test_default_is_localappdata_on_windows(self):
        with tempfile.TemporaryDirectory() as local, tempfile.TemporaryDirectory() as home, \
                self.env(LOCALAPPDATA=local), mock.patch.object(paths.sys, "platform", "win32"), \
                mock.patch.object(Path, "home", return_value=Path(home)):
            self.assertEqual(paths.data_dir(), Path(local) / "Compass")

    def test_legacy_folder_is_kept_when_it_holds_data(self):
        with tempfile.TemporaryDirectory() as local, tempfile.TemporaryDirectory() as home, \
                self.env(LOCALAPPDATA=local), mock.patch.object(paths.sys, "platform", "win32"), \
                mock.patch.object(Path, "home", return_value=Path(home)):
            (Path(home) / ".compass").mkdir()
            (Path(home) / ".compass" / "compass.db").write_bytes(b"x")
            self.assertEqual(paths.data_dir(), Path(home) / ".compass")
            self.assertEqual(paths.backups_dir(), Path(home) / ".compass" / "backups")
            # once the new folder has its own database, that one is used (nothing is moved or merged)
            (Path(local) / "Compass").mkdir()
            (Path(local) / "Compass" / "compass.db").write_bytes(b"y")
            self.assertEqual(paths.data_dir(), Path(local) / "Compass")

    def test_legacy_is_ignored_when_compass_home_is_set(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as home, self.env(COMPASS_HOME=tmp), \
                mock.patch.object(Path, "home", return_value=Path(home)):
            (Path(home) / ".compass").mkdir()
            (Path(home) / ".compass" / "compass.db").write_bytes(b"x")
            self.assertEqual(paths.data_dir(), Path(tmp))

    def test_no_legacy_data_means_the_new_folder(self):
        with tempfile.TemporaryDirectory() as local, tempfile.TemporaryDirectory() as home, \
                self.env(LOCALAPPDATA=local), mock.patch.object(paths.sys, "platform", "win32"), \
                mock.patch.object(Path, "home", return_value=Path(home)):
            (Path(home) / ".compass").mkdir()               # folder but no database
            self.assertEqual(paths.data_dir(), Path(local) / "Compass")

    def test_non_windows_falls_back_to_dot_compass(self):
        with tempfile.TemporaryDirectory() as home, self.env(), mock.patch.object(paths.sys, "platform", "linux"), \
                mock.patch.object(Path, "home", return_value=Path(home)):
            self.assertEqual(paths.data_dir(), Path(home) / ".compass")

    def test_macos_uses_application_support(self):
        with tempfile.TemporaryDirectory() as home, self.env(), mock.patch.object(paths.sys, "platform", "darwin"), \
                mock.patch.object(Path, "home", return_value=Path(home)):
            new = Path(home) / "Library" / "Application Support" / "Compass"
            self.assertEqual(paths.data_dir(), new)
            (Path(home) / ".compass").mkdir()               # data from a source checkout is kept where it is
            (Path(home) / ".compass" / "compass.db").write_bytes(b"x")
            self.assertEqual(paths.data_dir(), Path(home) / ".compass")
            new.mkdir(parents=True)
            (new / "compass.db").write_bytes(b"y")
            self.assertEqual(paths.data_dir(), new)


if __name__ == "__main__":
    unittest.main()
