"""Regression tests for the reviewed backend defects: ICS import quirks and /api/open."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import files, icsio
from tests.support import mk_course

COURSES = [
    mk_course(1, "SW 614"), mk_course(2, "SW 614 L", kind="lab"),
    mk_course(3, "SW 612"), mk_course(4, "SW 612 L", kind="lab"),
]


def course_of(text, categories=""):
    course = icsio.match_course([categories, text, ""], COURSES)
    return course["code"] if course else None


def calendar(*events):
    body = "".join(f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT\r\n" for e in events)
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + body + "END:VCALENDAR\r\n"


class LabMatchingTests(unittest.TestCase):
    def test_labs_wording_goes_to_the_lab_course(self):
        self.assertEqual(course_of("SW 612 Labs Report 2"), "SW 612 L")
        self.assertEqual(course_of("SW612 Labs"), "SW 612 L")
        self.assertEqual(course_of("SW 612 Lab Report 2"), "SW 612 L")
        self.assertEqual(course_of("SW 612-Labs: Report"), "SW 612 L")
        self.assertEqual(course_of("SW 612 L Report 2"), "SW 612 L")

    def test_lecture_wording_still_goes_to_the_lecture_course(self):
        self.assertEqual(course_of("SW 612 Quiz 3"), "SW 612")
        self.assertEqual(course_of("SW 612 Lecture notes"), "SW 612")
        self.assertEqual(course_of("SW 612 Labor economics"), "SW 612")       # "Labor" is not "Lab"
        self.assertEqual(course_of("SW 614 Labs Report"), "SW 614 L")

    def test_import_assigns_labs_report_to_the_lab(self):
        ics = calendar("UID:a@x\r\nSUMMARY:SW 612 Labs Report 2\r\nDTSTART:20261101T060000Z")
        plan = icsio.plan_import(icsio.parse_ics(ics), COURSES, {})
        self.assertEqual((plan["creates"][0]["course_id"], plan["creates"][0]["type"]), (4, "lab_report"))


class TypeGuessTests(unittest.TestCase):
    def test_project_wins_over_midterm_and_final(self):
        for title in ("Midterm project", "Mid-term Project report", "Final project", "Project midterm"):
            self.assertEqual(icsio.guess_type(title), "project", title)

    def test_plain_exams_unchanged(self):
        self.assertEqual(icsio.guess_type("Midterm exam"), "midterm")
        self.assertEqual(icsio.guess_type("Final exam"), "final")
        self.assertEqual(icsio.guess_type("Final presentation"), "presentation")


class OutOfRangeTests(unittest.TestCase):
    def starts(self, dtstart):
        ev = icsio.parse_ics(calendar(f"UID:a\r\nSUMMARY:SW 612 Quiz\r\n{dtstart}"))[0]
        return ev["start"]

    def test_years_outside_the_range_have_no_start(self):
        for line in ("DTSTART:99991231T235959Z", "DTSTART:00010101T000000", "DTSTART;VALUE=DATE:19001231",
                     "DTSTART;VALUE=DATE:21010101", "DTSTART:19691231T100000", "DTSTART:21001231T230000Z"):
            self.assertIsNone(self.starts(line), line)

    def test_edges_are_accepted(self):
        self.assertIsNotNone(self.starts("DTSTART;VALUE=DATE:19700101"))
        self.assertIsNotNone(self.starts("DTSTART:21001231T100000"))

    def test_out_of_range_end_is_ignored_not_fatal(self):
        ev = icsio.parse_ics(calendar("UID:a\r\nSUMMARY:x\r\nDTSTART:20261101T100000\r\n"
                                      "DTEND;VALUE=DATE:99991231"))[0]
        self.assertIsNotNone(ev["start"])
        self.assertIsNone(ev["end"])

    def test_import_skips_such_events(self):
        ics = calendar("UID:a\r\nSUMMARY:SW 612 Quiz\r\nDTSTART:99991231T235959Z",
                       "UID:b\r\nSUMMARY:SW 612 Quiz 2\r\nDTSTART:20261101T060000Z")
        plan = icsio.plan_import(icsio.parse_ics(ics), COURSES, {})
        self.assertEqual([c["uid"] for c in plan["creates"]], ["b"])
        self.assertEqual(plan["skipped"], 1)


class ReimportKeepsUserEditsTests(unittest.TestCase):
    ICS = calendar("UID:q@x\r\nSUMMARY:SW 612 Quiz 3 closes\r\nDTSTART:20261101T060000Z")      # 09:00 local

    def existing(self, **over):
        row = {"id": 9, "title": "SW 612 Quiz 3", "due": "2026-11-01T09:00",
               "import_title": "SW 612 Quiz 3", "import_due": "2026-11-01T09:00"}
        row.update(over)
        return {"q@x": row}

    def plan(self, existing, text=None):
        return icsio.plan_import(icsio.parse_ics(text or self.ICS), COURSES, existing)

    def test_unchanged_calendar_changes_nothing(self):
        plan = self.plan(self.existing())
        self.assertEqual((plan["updates"], plan["remembered"], plan["skipped"]), ([], [], 1))

    def test_manual_title_and_due_edits_survive(self):
        plan = self.plan(self.existing(title="My own name", due="2026-11-03T10:00"))
        self.assertEqual((plan["updates"], plan["remembered"]), ([], []))

    def test_calendar_change_updates_the_changed_field_only(self):
        text = calendar("UID:q@x\r\nSUMMARY:SW 612 Quiz 3 closes\r\nDTSTART:20261102T060000Z")
        plan = self.plan(self.existing(title="My own name"), text)
        self.assertEqual(plan["updates"], [(9, {"due": "2026-11-02T09:00"})])
        self.assertEqual(plan["remembered"], [(9, {"import_due": "2026-11-02T09:00"})])

    def test_calendar_rename_overwrites_even_an_edited_title(self):
        text = calendar("UID:q@x\r\nSUMMARY:SW 612 Quiz 3 (new room) closes\r\nDTSTART:20261101T060000Z")
        plan = self.plan(self.existing(title="My own name"), text)
        self.assertEqual(plan["updates"], [(9, {"title": "SW 612 Quiz 3 (new room)"})])

    def test_marker_follows_the_calendar_even_when_the_user_already_matches(self):
        text = calendar("UID:q@x\r\nSUMMARY:SW 612 Quiz 3 closes\r\nDTSTART:20261102T060000Z")
        plan = self.plan(self.existing(due="2026-11-02T09:00"), text)
        self.assertEqual(plan["updates"], [])
        self.assertEqual(plan["remembered"], [(9, {"import_due": "2026-11-02T09:00"})])
        self.assertEqual(plan["skipped"], 1)

    def test_rows_without_markers_fall_back_to_comparing_with_the_current_value(self):
        plan = self.plan(self.existing(import_title=None, import_due=None, due="2026-11-05T09:00"))
        self.assertEqual(plan["updates"], [(9, {"due": "2026-11-01T09:00"})])


class OpenAllowlistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "course"
        self.root.mkdir()
        self.roots = [str(self.root)]

    def touch(self, name):
        path = self.root / name
        path.write_text("x")
        return str(path)

    def open(self, path):
        with mock.patch("os.startfile", create=True) as startfile:
            result = files.open_path(path, self.roots)
            return result, startfile

    def test_allowlisted_types_open(self):
        for ext in (".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".csv", ".txt", ".md",
                    ".html", ".htm", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".zip", ".PDF"):
            path = self.touch("file" + ext)
            _, startfile = self.open(path)
            startfile.assert_called_once()

    def test_everything_else_is_refused(self):
        for name in ("a.exe", "a.bat", "a.cmd", "a.ps1", "a.py", "a.js", "a.lnk", "a.jar", "a.msi",
                     "a.vbs", "a.docm", "a.xlsm", "a.hta", "a.scf", "a.library-ms", "a.new_type", "noext",
                     "a.pdf.exe", "a."):
            path = self.touch(name)
            with mock.patch("os.startfile", create=True) as startfile:
                with self.assertRaises(files.OpenError, msg=name) as ctx:
                    files.open_path(path, self.roots)
                startfile.assert_not_called()
            self.assertEqual(ctx.exception.status, 403, name)
            self.assertIn("scripts", ctx.exception.message)

    def test_folders_open(self):
        (self.root / "sub.exe").mkdir()                  # a folder is a folder whatever its name
        _, startfile = self.open(str(self.root / "sub.exe"))
        startfile.assert_called_once()

    def test_macos_bundles_are_refused_although_they_are_folders(self):
        for name in ("X.app", "Y.APP", "P.prefPane", "W.workflow", "S.saver", "I.pkg", "M.mpkg", "K.kext",
                     "B.bundle", "N.plugin", "Q.qlgenerator", "D.wdgt", "A.action", "V.service"):
            (self.root / name).mkdir()
            for path in (str(self.root / name), str(self.root / name) + os.sep):
                with self.subTest(path=path), mock.patch("os.startfile", create=True) as startfile, \
                        mock.patch.object(files.sys, "platform", "darwin"):
                    with self.assertRaises(files.OpenError) as ctx:
                        files.open_path(path, self.roots)
                    startfile.assert_not_called()
                    self.assertEqual(ctx.exception.status, 403)

    def test_bundle_names_are_ordinary_folders_off_macos(self):
        """Code projects have folders such as Order.Service: only macOS runs them."""
        for name in ("Order.Service", "Motor.Driver", "Shop.Component", "Core.Framework", "web.app"):
            (self.root / name).mkdir()
            for platform in ("win32", "linux"):
                with self.subTest(name=name, platform=platform), \
                        mock.patch.object(files.sys, "platform", platform):
                    _, startfile = self.open(str(self.root / name))
                    startfile.assert_called_once()

    def test_relative_paths_are_refused_before_resolving(self):
        self.touch("notes.pdf")
        old = os.getcwd()
        os.chdir(self.root)
        try:
            for path in ("notes.pdf", "./notes.pdf", "..\\course\\notes.pdf", "sub/../notes.pdf"):
                with mock.patch("os.startfile", create=True) as startfile:
                    with self.assertRaises(files.OpenError, msg=path) as ctx:
                        files.open_path(path, self.roots)
                    startfile.assert_not_called()
                self.assertEqual(ctx.exception.status, 400, path)
                self.assertIn("absolute", ctx.exception.message)
        finally:
            os.chdir(old)

    def test_root_checks_still_apply(self):
        outside = Path(self.tmp.name) / "outside.pdf"
        outside.write_text("x")
        with self.assertRaises(files.OpenError) as ctx:
            files.open_path(str(outside), self.roots)
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(files.OpenError) as ctx:
            files.open_path(str(self.root / "missing.pdf"), self.roots)
        self.assertEqual(ctx.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
