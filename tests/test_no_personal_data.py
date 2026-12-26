"""Compass is a public app: no tracked file may carry anyone's personal details.

Two layers, both in the normal suite so CI runs them:

* Checks that always run: no tracked database, log or .env file, no real-looking user-profile path, no private key or
  access token, and no e-mail address outside the reserved example and test domains.
* A private list of words. It is never stored in the repository: SHA-256 hashes, one per line, are read from the file
  named by the ``COMPASS_DENYLIST`` environment variable, else from ``tests/personal_denylist.local`` (ignored by git).
  Without one that scan is skipped. A hash is of one lower-case word (letters and digits only; a term of several words
  is joined without spaces).

Allowed on purpose: the LICENSE file (copyright holder) and the public repository address in links."""

import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import GITHUB_REPO

ROOT = Path(__file__).resolve().parent.parent
LOCAL_DENYLIST = ROOT / "tests" / "personal_denylist.local"
ALLOWED_FILES = {"LICENSE"}
# The public GitHub repository address is public by definition, so it may appear in links, in the commit address and in
# the Mac app ID, which carries the owner and the app's name.
_OWNER, _NAME = GITHUB_REPO.lower().split("/")
ALLOWED_PHRASES = (f"{_OWNER}/{_NAME}", f"{_OWNER}@users.noreply.github.com", f"io.github.{_OWNER}.compass")
WORD = re.compile(r"[a-z0-9]+")
LONGEST_RUN = 5
HASH = re.compile(r"[0-9a-f]{64}")

PRIVATE_FILE = re.compile(r"(?:\.db(?:-wal|-shm|-journal)?|\.log|(?:^|/)\.env(?:\.[^/]*)?)$", re.IGNORECASE)
PROFILE_PATH = re.compile(r"(?:[A-Za-z]:[\\/]+Users|(?<![\w.])(?:/[a-z])?/Users|(?<![\w.])/home)[\\/]+([A-Za-z0-9._-]+)")
PLACEHOLDER_USERS = {"a", "default", "example", "me", "name", "public", "runner", "someone", "user", "username", "x",
                     "you"}
SECRETS = tuple(re.compile(p) for p in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\bgh[pousr]_[A-Za-z0-9]{36}", r"\bgithub_pat_[A-Za-z0-9_]{40,}",
    r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}",
    r"\bAKIA[0-9A-Z]{16}\b", r"\bAIza[0-9A-Za-z_-]{35}",
    r"\bxox[abprs]-[0-9A-Za-z-]{20,}"))
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
ALLOWED_DOMAIN = re.compile(r"(?:.+\.)?(?:example(?:\.(?:com|net|org|edu))?|test|invalid|localhost)"
                            r"|users\.noreply\.github\.com|compass\.local")       # the last one: calendar event ids


def tracked_files():
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return [name for name in out.decode("utf-8", "replace").split("\0") if name]


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):                       # UTF-16 text from some Windows tools
        return raw.decode("utf-16", "replace")
    return raw.decode("utf-8-sig", "replace")


def load_denylist():
    """The private set of hashes, or ``None`` when there is no list. A file named by the variable must exist."""
    named = os.environ.get("COMPASS_DENYLIST")
    if not named and not LOCAL_DENYLIST.is_file():
        return None
    hashes = set()
    for number, line in enumerate(read_text(Path(named) if named else LOCAL_DENYLIST).splitlines(), 1):
        line = line.strip().lower()
        if line and not line.startswith("#"):
            if not HASH.fullmatch(line):                            # a plain word here would never match anything
                raise ValueError(f"denylist line {number} is not a SHA-256 hash")
            hashes.add(line)
    return hashes


def digest(word: str) -> str:
    return hashlib.sha256(word.encode()).hexdigest()


def denied_words(text: str, hashes) -> set[str]:
    """The words of ``text``, and runs of neighbouring words joined together, whose hash is listed."""
    text = text.lower().replace("%20", " ")
    for phrase in ALLOWED_PHRASES:
        text = text.replace(phrase, " ")
    words = WORD.findall(text)
    runs = set(words)
    runs.update("".join(words[i:i + size]) for size in range(2, LONGEST_RUN + 1)
                for i in range(len(words) - size + 1) if words[i].isalpha())   # "18 400" is two numbers, not an id
    return {w for w in runs if digest(w) in hashes}


def generic_problems(name: str, text: str) -> list[str]:
    """What the always-on checks find in one tracked file."""
    found = []
    if PRIVATE_FILE.search(name):
        found.append("a database, log or .env file")
    if any(m.group(1).lower() not in PLACEHOLDER_USERS for m in PROFILE_PATH.finditer(text)):
        found.append("a user-profile path")
    if any(p.search(text) for p in SECRETS):
        found.append("a private key or token")
    if any(not ALLOWED_DOMAIN.fullmatch(m.group(1).lower()) for m in EMAIL.finditer(text)):
        found.append("an e-mail address")
    return found


class MatcherTests(unittest.TestCase):
    """With a made-up list: these words mean nothing."""
    HASHES = {digest(w) for w in ("zorblat", "qz312")}

    def test_the_matcher_works(self):
        self.assertEqual(denied_words("Example University, Dr. Lee", self.HASHES), set())
        self.assertEqual(denied_words("written by Zorblat", self.HASHES), {"zorblat"})

    def test_a_term_written_as_several_words_is_caught(self):
        for spelled in ("QZ312", "QZ 312", "QZ-312", "QZ%20312", "qz_312"):
            self.assertEqual(denied_words(f"the {spelled} quiz", self.HASHES), {"qz312"}, spelled)
        self.assertEqual(denied_words("HTTP 312 and QZ 101", self.HASHES), set())
        self.assertEqual(denied_words("31 2 zor", self.HASHES), set())

    def test_the_public_repository_address_is_allowed(self):
        for phrase in ALLOWED_PHRASES:
            hashes = {digest(w) for w in WORD.findall(phrase)}
            self.assertEqual(denied_words(f"see {phrase}.", hashes), set(), phrase)
            self.assertTrue(denied_words(f"see {WORD.findall(phrase)[-1]}.", hashes), phrase)


class DenylistFileTests(unittest.TestCase):
    def load(self, content: str):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "list"
            path.write_text(content, encoding="utf-8")
            with mock.patch.dict(os.environ, {"COMPASS_DENYLIST": str(path)}):
                return load_denylist()

    def test_one_hash_per_line_with_comments_and_blank_lines(self):
        self.assertEqual(self.load(f"# mine\n\n{digest('zorblat').upper()}\n"), {digest("zorblat")})

    def test_a_plain_word_is_refused_without_being_repeated(self):
        with self.assertRaises(ValueError) as caught:
            self.load("zorblat\n")
        self.assertNotIn("zorblat", str(caught.exception))

    def test_a_named_file_that_is_missing_is_an_error_and_no_list_is_none(self):
        missing = ROOT / "tests" / "no-such-list"
        with mock.patch.dict(os.environ, {"COMPASS_DENYLIST": str(missing)}):
            self.assertRaises(OSError, load_denylist)
        with mock.patch.dict(os.environ, {"COMPASS_DENYLIST": ""}), \
                mock.patch.dict(globals(), {"LOCAL_DENYLIST": missing}):
            self.assertIsNone(load_denylist())


class GenericCheckTests(unittest.TestCase):
    """The samples are put together here so that this file passes its own checks."""

    def test_private_files(self):
        for name in ("compass.db", "data/x.db-wal", "server.LOG", ".env", "a/.env.local"):
            self.assertEqual(generic_problems(name, ""), ["a database, log or .env file"], name)
        for name in ("app/db.py", "docs/environment.md", "tests/fixtures/schema12.sql", "a.envelope"):
            self.assertEqual(generic_problems(name, ""), [], name)

    def test_user_profile_paths(self):
        for root in ("C:\\Users\\", "C:\\\\Users\\\\", "D:/Users/", "/Users/", "/c/Users/", "/home/"):
            self.assertEqual(generic_problems("f", f'path = "{root}jsmith42/x"'), ["a user-profile path"], root)
            self.assertEqual(generic_problems("f", f'path = "{root}you/x"'), [], root)
        self.assertEqual(generic_problems("f", "https://example.com/home/page"), [])

    def test_keys_and_tokens(self):
        for sample in ("-----BEGIN RSA " + "PRIVATE KEY-----", "ghp_" + "a1" * 18, "github_pat_" + "a1" * 30,
                       "sk-" + "ant-" + "a1" * 20, "AKIA" + "A1" * 8, "AIza" + "a" * 35, "xoxb-" + "1" * 24):
            self.assertEqual(generic_problems("f", f"key: {sample}"), ["a private key or token"], sample[:6])
        self.assertEqual(generic_problems("f", "task-list-item-with-a-very-long-class-name-here"), [])

    def test_email_addresses(self):
        for address in ("jsmith@" + "gmail.com", "a.b@" + "uni.edu.sa", "x@" + "notexample.edu"):
            self.assertEqual(generic_problems("f", address), ["an e-mail address"], address)
        for address in ("t@example.edu", "c@students.example.org", "a@b.invalid", "me@host.test",
                        "1+me@users.noreply.github.com"):
            self.assertEqual(generic_problems("f", address), [], address)


class NoPersonalDataTests(unittest.TestCase):
    def files(self):
        files = tracked_files()
        if not files:
            self.skipTest("git is not available (or this is not a git checkout)")
        return [name for name in files if name not in ALLOWED_FILES and (ROOT / name).is_file()]

    def test_no_tracked_file_fails_the_generic_checks(self):
        hits = [f"{name}: {', '.join(found)}" for name in self.files()
                if (found := generic_problems(name, read_text(ROOT / name)))]
        self.assertEqual(hits, [], "personal data in tracked files:\n  " + "\n  ".join(hits))

    def test_the_private_denylist_is_absent_from_every_tracked_file(self):
        hashes = load_denylist()
        if not hashes:
            self.skipTest("no private denylist (COMPASS_DENYLIST or tests/personal_denylist.local)")
        hits = []
        for name in self.files():
            found = denied_words(name, hashes) | denied_words(read_text(ROOT / name), hashes)
            if found:
                hits.append(f"{name}: {len(found)} denied word(s)")
        self.assertEqual(hits, [], "personal data in tracked files:\n  " + "\n  ".join(hits))


if __name__ == "__main__":
    unittest.main()
