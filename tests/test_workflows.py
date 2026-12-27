"""The release workflow hands out a write token only where something is published, and publishes only after the
tests passed. Read as text: the standard library has no YAML parser."""

import re
import unittest
from pathlib import Path

RELEASE = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")


def jobs(text):
    """``{name: body}`` of the jobs, split on the two-space indented keys under ``jobs:``."""
    parts = re.split(r"^  ([\w-]+):\n", text.split("\njobs:\n", 1)[1], flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def needs(body):
    found = re.search(r"^    needs: \[?([\w, -]+)\]?", body, re.MULTILINE)
    return [n.strip() for n in found.group(1).split(",")] if found else []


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
