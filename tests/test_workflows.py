"""The release workflow hands out a write token only where something is published, and publishes only after the
tests passed. Read as text: the standard library has no YAML parser."""

import re
import unittest
from pathlib import Path

from app import instance

RELEASE = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")


def jobs(text):
    """``{name: body}`` of the jobs, split on the two-space indented keys under ``jobs:``."""
    parts = re.split(r"^  ([\w-]+):\n", text.split("\njobs:\n", 1)[1], flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def needs(body):
    found = re.search(r"^    needs: \[?([\w, -]+)\]?", body, re.MULTILINE)
    return [n.strip() for n in found.group(1).split(",")] if found else []


class SmokeScriptTests(unittest.TestCase):
    """``packaging/win-smoke.ps1`` installs and uninstalls, so it is only read here, never run."""

    def setUp(self):
        self.script = (Path(__file__).resolve().parent.parent / "packaging" / "win-smoke.ps1").read_text(encoding="utf-8")

    def test_it_tries_the_newest_installer_in_dist(self):
        self.assertRegex(self.script, r"Sort-Object LastWriteTime -Descending \| Select-Object -First 1")

    def test_it_refuses_a_pc_that_uses_compass_before_installing(self):
        install = self.script.index("Start-Process $Setup")
        for guard in ("Test-Path $allUsersKey", r"Compass\compass.db", r".compass\compass.db",
                      '"no Compass data is here'):
            self.assertLess(self.script.index(guard), install, guard)


class InstallerScriptTests(unittest.TestCase):
    """``packaging/compass.iss`` cannot be compiled without Inno Setup: its rules are read as text."""

    def setUp(self):
        self.script = (Path(__file__).resolve().parent.parent / "packaging" / "compass.iss").read_text(encoding="utf-8")

    def section(self, name):
        body = self.script.split(f"\n[{name}]\n", 1)[1].split("\n[", 1)[0]
        return [line for line in body.splitlines() if line and not line.startswith(";")]

    def test_an_upgrade_empties_only_the_old_programs_own_folder(self):
        self.assertEqual(self.section("InstallDelete"),
                         [r'Type: filesandordirs; Name: "{app}\_internal"; Check: IsEarlierCompass'])
        check = self.script.split("function IsEarlierCompass", 1)[1].split("\nend;", 1)[0]
        self.assertIn(r"{app}\{#AppExe}", check)
        self.assertIn(r"{app}\_internal\web\index.html", check)
        self.assertIn(" and ", check)


    def test_an_upgrade_leaves_a_shared_folders_internal_alone(self):
        """Another PyInstaller program in the same folder keeps its files in the same ``_internal``."""
        check = self.script.split("function IsEarlierCompass", 1)[1].split("\nend;", 1)[0]
        self.assertIn("not HasOtherPrograms()", check)
        other = self.script.split("function HasOtherPrograms", 1)[1].split("\nend;", 1)[0]
        for part in (r"{app}\*.exe", "FindNext", "'compass.exe'", "'unins0'"):
            self.assertIn(part, other)

    def test_a_broken_install_is_not_asked_to_quit(self):
        """A failed upgrade leaves Compass.exe without its files: starting it would only show an error box."""
        close = self.script.split("function CloseRunningCompass", 1)[1].split("\nend;", 1)[0]
        guard = close.split("Exec(Exe, '--quit'", 1)[0]
        self.assertIn("CompassHeld() and FileExists(", guard)
        self.assertIn(r"{app}\_internal\web\index.html", guard)

    def test_another_accounts_compass_counts_as_running(self):
        """CheckForMutexes says no when the name may not be opened, as for an install elevated as another account."""
        self.assertNotIn("CheckForMutexes(CompassMutex)", self.script)
        held = self.script.split("function CompassHeld", 1)[1].split("\nend;", 1)[0]
        self.assertIn("OpenMutexW($00100000, False, CompassMutex)", held)     # SYNCHRONIZE, as in app/instance.py
        self.assertIn("DLLGetLastError() = 5", held)                          # ERROR_ACCESS_DENIED
        self.assertEqual((instance.SYNCHRONIZE, instance.ERROR_ACCESS_DENIED), (0x00100000, 5))
        self.assertNotIn("setuponly", self.script)                            # the uninstaller asks too

    def test_the_start_menu_never_replaces_a_shortcut_to_another_program(self):
        """The name is shared with other copies of Compass. What Setup does not create, it does not delete either."""
        icons = [line for line in self.section("Icons") if "{autoprograms}" in line]
        self.assertEqual(len(icons), 2)                          # this install always gets an entry of its own
        self.assertIn(r'"{autoprograms}\{#AppName}";', icons[0])
        self.assertTrue(icons[0].endswith("Check: StartMenuNameFree"), icons[0])
        self.assertIn(r'"{autoprograms}\{#AppName} (installed)";', icons[1])
        self.assertTrue(icons[1].endswith("Check: not StartMenuNameFree"), icons[1])
        check = self.script.split("function StartMenuNameFree", 1)[1].split("\nend;", 1)[0]
        for part in (r"{autoprograms}\{#AppName}.lnk", r"{app}\{#AppExe}", "LoadStringFromFile", "Link.TargetPath"):
            self.assertIn(part, check)

    def test_uninstalling_forgets_the_saved_keys_only_after_a_yes(self):
        self.assertNotIn("--forget-keys", "\n".join(self.section("UninstallRun")))
        ask = self.script.split("if (CurUninstallStep = usUninstall)", 1)[1].split("usPostUninstall", 1)[0]
        for part in ("not UninstallSilent", "MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES", "'--cleanup --forget-keys'"):
            self.assertIn(part, ask)
        self.assertEqual(self.script.count("--forget-keys'"), 1)


    def test_the_desktop_icon_never_replaces_a_shortcut_that_is_there(self):
        """What Setup does not create it does not record, so the uninstaller cannot delete it either."""
        icon = [line for line in self.section("Icons") if "{autodesktop}" in line]
        self.assertEqual(len(icon), 1)
        self.assertIn("Tasks: desktopicon; Check: NoDesktopShortcutYet", icon[0])
        check = self.script.split("function NoDesktopShortcutYet", 1)[1].split("\nend;", 1)[0]
        self.assertIn(r"not FileExists(ExpandConstant('{autodesktop}\{#AppName}.lnk'))", check)


    def test_the_mac_smoke_test_expects_keys_to_need_the_flag(self):
        script = (Path(__file__).resolve().parent.parent / "packaging" / "mac-smoke.sh").read_text(encoding="utf-8")
        kept = script.index('[ -f "$DATA/secrets.json" ] || fail')
        self.assertLess(kept, script.index('"$SERVER" --cleanup --forget-keys'))


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs(RELEASE)
        self.publishing = {name for name, body in self.jobs.items() if re.search(r"gh release (create|upload|edit)", body)}

    def test_the_token_is_read_only_unless_a_job_publishes(self):
        self.assertIn("\npermissions:\n  contents: read\n", RELEASE)
        self.assertEqual(self.publishing, {"release", "mac", "mac-notes"})
        writers = {name for name, body in self.jobs.items() if "\n      contents: write\n" in "\n" + body}
        self.assertEqual(writers, self.publishing)
        self.assertEqual(RELEASE.count("contents: write"), len(self.publishing))

    def test_no_checkout_leaves_the_token_on_disk(self):
        steps = re.findall(r"uses: actions/checkout@\S+[^\n]*\n((?:        [^-\n][^\n]*\n|          [^\n]*\n)*)", RELEASE)
        self.assertEqual(len(steps), RELEASE.count("uses: actions/checkout@"))
        self.assertGreater(len(steps), 0)
        for step in steps:
            self.assertIn("persist-credentials: false", step)

    def test_every_action_is_pinned_to_a_commit(self):
        for ref in re.findall(r"uses: \S+@(\S+)", RELEASE):
            self.assertRegex(ref, r"^[0-9a-f]{40}$")

    def test_tests_pass_before_anything_is_published(self):
        for name, test_job in (("release", "test"), ("mac", "test-mac")):
            with self.subTest(name):
                self.assertIn(test_job, needs(self.jobs[name]))
                self.assertIn("run: python -m unittest discover -s tests", self.jobs[test_job])
                self.assertIn("run: node --test tests/web", self.jobs[test_job])
        self.assertIn("release", needs(self.jobs["mac-notes"]))
        self.assertNotIn("test-mac", needs(self.jobs["release"]))        # a Mac failure never holds back Windows

    def test_the_windows_installer_is_tried_before_it_is_published(self):
        release = self.jobs["release"]
        self.assertIn("run: ./packaging/win-smoke.ps1", release)
        self.assertLess(release.index("./packaging/win-smoke.ps1"), release.index("gh release upload"))

    def test_the_release_page_says_which_file_to_download(self):
        create = next(line for line in self.jobs["release"].splitlines() if "gh release create" in line)
        self.assertIn("--notes $notes", create)
        self.assertIn("--generate-notes", create)
        self.assertIn('Windows: under Assets, download Compass-Setup-$($tag.TrimStart(\'v\')).exe', self.jobs["release"])


if __name__ == "__main__":
    unittest.main()
