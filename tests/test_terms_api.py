"""The /api/terms routes."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from app import api, db

NOW = datetime(2026, 12, 24, 10, 0)


class TermsApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.backups = Path(tmp.name) / "backups"
        self.app = api.App(Path(tmp.name) / "compass.db", clock=lambda: NOW, backups_dir=self.backups)
        self.app.startup(make_backup=False)
        conn = self.app.connect()
        with conn:
            db.set_settings(conn, {"term_name": "Fall 2026", "term_start": "2026-09-06", "term_end": "2026-12-17"})
            self.course = db.insert_row(conn, "courses", {"code": "CS 101", "title": "Programming"}, NOW)["id"]
        conn.close()

    def call(self, method, path, body=None):
        response = api.handle(self.app, method, path, {"X-Compass": "1"},
                              b"" if body is None else json.dumps(body).encode())
        return response.status, json.loads(response.body)

    def body(self, **kw):
        body = {"old_name": "Fall 2026", "old_end": "2026-12-17", "name": "Spring 2027", "start": "2027-01-10",
                "end": "2027-05-13", "archive_ids": [self.course], "end_event_ids": []}
        body.update(kw)
        return body

    def test_overview_and_preview(self):
        status, out = self.call("GET", "/api/terms")
        self.assertEqual((status, out["current"]["name"], out["past"], out["prompt"]), (200, "Fall 2026", [], True))
        status, out = self.call("GET", "/api/terms/preview?old_end=2026-12-10")
        self.assertEqual((status, out["suggested"]["old_end"]), (200, "2026-12-10"))
        self.assertEqual([c["id"] for c in out["containers"]], [self.course])

    def test_rollover_backs_up_the_old_term_first(self):
        status, out = self.call("POST", "/api/terms/rollover", self.body())
        self.assertEqual((status, out["archived"], out["current"]["name"]), (200, [self.course], "Spring 2027"))
        backup = Path(out["backup"])
        self.assertEqual(backup.parent, self.backups)
        self.assertTrue(backup.name.startswith("before-term-"))
        conn = db.connect(backup)
        self.assertEqual(db.get_settings(conn)["term_name"], "Fall 2026")
        conn.close()
        self.assertEqual(self.call("GET", "/api/terms")[1]["past"][0]["count"], 1)

    def test_a_bad_request_is_refused_and_nothing_changes(self):
        status, out = self.call("POST", "/api/terms/rollover", self.body(name=" "))
        self.assertEqual(status, 400)
        self.assertIn("name", out["error"])
        self.assertEqual(self.call("GET", "/api/terms")[1]["current"]["name"], "Fall 2026")

    def test_refused_requests_make_no_backup_and_keep_the_undo_copy(self):
        self.assertEqual(self.call("POST", "/api/terms/rollover", self.body())[0], 200)
        copies = sorted(p.name for p in self.backups.glob("before-term-*"))
        self.assertEqual(len(copies), 1)
        later = dict(archive_ids=[])
        refused = [[1], self.body(), self.body(**later, name=" "), self.body(**later, old_name="x" * 61),
                   self.body(**later, start="soon"), self.body(**later, start="2026-12-01"),
                   self.body(**later, end_event_ids=[999]), self.body(**later, old_end="1800-01-01")]
        for body in refused:
            with self.subTest(body=body):
                self.assertEqual(self.call("POST", "/api/terms/rollover", body)[0], 400)
        self.assertEqual(sorted(p.name for p in self.backups.glob("before-term-*")), copies)


if __name__ == "__main__":
    unittest.main()
