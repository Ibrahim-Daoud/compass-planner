"""The ops Moodle sync adds to app/actions.py: update_assessment, link_moodle_item, set_course, and the
status / score / Moodle-link fields of add_assessment. Same validate / apply / undo path as Tell Compass."""

import json

from app import actions, db
from tests.test_actions import ActionCase

BLOCK = {"key": "assign:100", "course": 4105, "seen": {"title": "SW 612 Lab 1", "due": "2026-10-20T23:59"}}


class OpCase(ActionCase):
    def assessment(self, **over):
        fields = dict(course_id=self.sw612["id"], type="assignment", title="SW 612 Lab 1", due="2026-10-20T23:59")
        return self.insert("assessments", **{**fields, **over})

    def item(self, key="assign:100"):
        found = self.conn.execute("SELECT * FROM moodle_items WHERE key = ?", (key,)).fetchone()
        return dict(found) if found else None

    def seen(self, key="assign:100"):
        return json.loads(self.item(key)["last_seen"])


class ValidateTests(OpCase):
    def test_every_new_op_accepts_its_own_normalized_fields(self):
        a = self.assessment()
        for op, fields in [
            ("update_assessment", {"target": a["id"], "date": "2026-10-23", "time": "12:00", "status": "graded",
                                   "score": 8, "max_score": 10, "moodle": BLOCK}),
            ("link_moodle_item", {"target": a["id"], "moodle": BLOCK}),
            ("set_course", {"course_id": self.sw612["id"], "current_grade": 72.5, "moodle": {"course": 4105, "seen": {"grade": 72.5}}}),
            ("add_assessment", {"course_id": self.sw612["id"], "type": "lab_report", "title": "Lab 2", "date": "2026-10-19",
                                "time": "10:00", "status": "graded", "score": 9, "max_score": 10,
                                "moodle": {**BLOCK, "key": "assign:101"}}),
        ]:
            first = self.good(op, **fields)
            again = actions.validate(op, first["normalized"], self.conn, self.now)
            self.assertTrue(again["ok"], (op, again))
            self.assertEqual(again["normalized"], first["normalized"], op)
            self.assertEqual(again["summary"], first["summary"], op)

    def test_update_assessment_summary_says_what_changes(self):
        a = self.assessment()
        r = self.good("update_assessment", target=a["id"], date="2026-10-23")
        self.assertEqual(r["summary"], "SW 612 Lab 1: due Tue 20 Oct 23:59 to Fri 23 Oct 23:59")
        self.assertTrue(r["checked"])
        r = self.good("update_assessment", target=a["id"], status="submitted")
        self.assertEqual(r["summary"], "SW 612 Lab 1: submitted")
        r = self.good("update_assessment", target=a["id"], status="graded", score=73, max_score=100)
        self.assertEqual(r["summary"], "SW 612 Lab 1: graded 73/100")
        r = self.good("update_assessment", target=a["id"], title="Lab 1 (final)")
        self.assertIn('renamed "SW 612 Lab 1" to "SW 612 Lab 1 (final)"', r["summary"])

    def test_date_alone_keeps_the_time(self):
        a = self.assessment(due="2026-10-20T14:30")
        r = self.good("update_assessment", target=a["id"], date="2026-10-22")
        self.assertEqual(r["normalized"]["time"], "14:30")

    def test_nothing_to_change_starts_unchecked(self):
        a = self.assessment()
        r = self.good("update_assessment", target=a["id"], date="2026-10-20", time="23:59", status="upcoming")
        self.assertFalse(r["checked"])
        self.assertIn("Compass already has this.", r["warnings"])
        self.assertEqual(r["summary"], "SW 612 Lab 1: already up to date")

    def test_errors(self):
        a = self.assessment()
        self.bad("update_assessment", "no assessment", target=9999, status="submitted")
        self.bad("update_assessment", "target", status="submitted")
        self.bad("update_assessment", "status", target=a["id"], status="done")
        self.bad("update_assessment", "max_score", target=a["id"], status="graded", score=5, max_score=0)
        self.bad("update_assessment", "score", target=a["id"], score="abc")
        self.bad("update_assessment", "date", target=a["id"], time="10:00")
        self.bad("update_assessment", "date", target=a["id"], date="2026-13-40")
        self.bad("update_assessment", "key", target=a["id"], moodle={"key": "forum:3", "seen": {}})
        self.bad("update_assessment", "course", target=a["id"], moodle={"key": "assign:1", "course": "x", "seen": {}})
        self.bad("update_assessment", "plain values", target=a["id"], moodle={"key": "assign:1", "seen": {"x": [1]}})
        self.bad("update_assessment", "short list", target=a["id"], moodle={"key": "assign:1", "seen": {}, "warn": "text"})
        self.bad("update_assessment", "unknown field", target=a["id"], colour="red")

    def test_the_sync_notes_show_on_the_row_and_can_start_it_unchecked(self):
        a = self.assessment()
        block = {**BLOCK, "warn": ["You changed this date yourself."], "uncheck": True}
        r = self.good("update_assessment", target=a["id"], date="2026-10-23", moodle=block)
        self.assertEqual(r["warnings"], ["You changed this date yourself."])
        self.assertFalse(r["checked"])
        r = self.good("update_assessment", target=a["id"], date="2026-10-23", moodle=BLOCK)
        self.assertTrue(r["checked"])

    def test_an_item_cannot_be_linked_twice(self):
        a, b = self.assessment(), self.assessment(title="SW 612 Lab 2")
        self.apply_one("link_moodle_item", target=a["id"], moodle=BLOCK)
        self.bad("link_moodle_item", "already linked", target=b["id"], moodle=BLOCK)
        self.bad("update_assessment", "already linked", target=b["id"], status="submitted", moodle=BLOCK)
        self.bad("link_moodle_item", "different moodle item", target=a["id"], moodle={**BLOCK, "key": "assign:200"})
        self.bad("add_assessment", "already linked", course_id=self.sw612["id"], type="quiz", title="Q", date="2026-10-30",
                 moodle=BLOCK)
        again = self.good("link_moodle_item", target=a["id"], moodle=BLOCK)
        self.assertFalse(again["checked"])
        self.assertIn("Already linked.", again["warnings"])

    def test_link_summary_uses_moodles_own_name(self):
        a = self.assessment()
        r = self.good("link_moodle_item", target=a["id"], moodle={**BLOCK, "label": "Lab 1 Submission"})
        self.assertEqual(r["summary"], "Link Moodle “Lab 1 Submission” to SW 612 Lab 1")
        self.bad("link_moodle_item", "key is required", target=a["id"], moodle={"seen": {}})
        self.bad("link_moodle_item", "moodle: is required", target=a["id"])

    def test_set_course(self):
        r = self.good("set_course", course_id=self.sw612["id"], current_grade=72.45)
        self.assertEqual(r["summary"], "SW 612: course total 72.45")
        self.bad("set_course", "current_grade", course_id=self.sw612["id"])
        self.bad("set_course", "must be at most", course_id=self.sw612["id"], current_grade=1001)
        self.bad("set_course", "number", course_id=self.sw612["id"], current_grade="high")
        self.bad("set_course", "no course", course_id=9999, current_grade=50)
        db.update_row(self.conn, "courses", self.sw612["id"], {"current_grade": 70}, self.now)
        r = self.good("set_course", course_id=self.sw612["id"], current_grade=72.45)
        self.assertIn("Compass has 70 now.", r["warnings"])
        r = self.good("set_course", course_id=self.sw612["id"], current_grade=70)
        self.assertFalse(r["checked"])
        archived = self.insert("courses", code="OLD 101", title="Old", archived=1)
        self.bad("set_course", "archived", course_id=archived["id"], current_grade=50)

    def test_add_assessment_with_a_status(self):
        base = dict(course_id=self.sw612["id"], type="assignment", title="Lab 3", date="2026-09-30", time="12:00")
        r = self.good("add_assessment", **base, status="graded", score=9, max_score=10)
        self.assertEqual(r["summary"], "Add assignment: SW 612 Lab 3, Wed 30 Sep 12:00, graded 9/10")
        self.assertEqual(r["warnings"], [])                       # handed-in work is not "in the past"
        self.assertEqual(r["notes"], [])                          # and gets no task
        r = self.good("add_assessment", **base)
        self.assertIn("Wed 30 Sep is in the past.", r["warnings"])
        moodle_row = self.good("add_assessment", **base, moodle=BLOCK)                # Moodle's dates are not typos
        self.assertEqual(moodle_row["warnings"], [])
        self.bad("add_assessment", "status", **base, status="done")
        self.bad("add_assessment", "max_score", **base, status="graded", score=3, max_score=0)


class ApplyUndoTests(OpCase):
    def test_update_assessment_marks_graded_and_undo_restores(self):
        a = self.assessment()
        task = self.conn.execute("SELECT * FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()
        self.assertEqual(task["status"], "todo")
        log = self.apply_one("update_assessment", target=a["id"], status="graded", score=8, max_score=10, moodle=BLOCK)["log_id"]
        row = self.row("assessments", a["id"])
        self.assertEqual((row["status"], row["score"], row["max_score"]), ("graded", 8, 10))
        self.assertEqual(self.conn.execute("SELECT status FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0], "done")
        self.assertEqual(self.item()["assessment_id"], a["id"])
        self.assertEqual(len(self.undo(log)["undone"]), 1)
        row = self.row("assessments", a["id"])
        self.assertEqual((row["status"], row["score"], row["max_score"]), ("upcoming", None, None))
        self.assertEqual(self.conn.execute("SELECT status FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0], "todo")
        self.assertIsNone(self.item())

    def test_a_due_date_change_moves_the_task_and_undo_moves_it_back(self):
        a = self.assessment()
        log = self.apply_one("update_assessment", target=a["id"], date="2026-10-25", time="09:00")["log_id"]
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-25T09:00")
        self.assertEqual(self.conn.execute("SELECT due FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0], "2026-10-25T09:00")
        self.undo(log)
        self.assertEqual(self.row("assessments", a["id"])["due"], "2026-10-20T23:59")
        self.assertEqual(self.conn.execute("SELECT due FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0], "2026-10-20T23:59")

    def test_undo_keeps_a_row_edited_after_the_apply(self):
        a, b = self.assessment(), self.assessment(title="SW 612 Lab 2")
        log = self.propose(("update_assessment", {"target": a["id"], "status": "submitted"}),
                           ("update_assessment", {"target": b["id"], "status": "submitted"}))
        self.apply(log, total=2)
        db.update_row(self.conn, "assessments", a["id"], {"notes": "my note"}, self.now)
        result = self.undo(log)
        self.assertEqual(len(result["undone"]), 1)
        self.assertEqual([k["reason"] for k in result["kept"]], ["SW 612 Lab 1 was edited after this, so it was left as it is."])
        self.assertEqual(self.row("assessments", a["id"])["status"], "submitted")
        self.assertEqual(self.row("assessments", b["id"])["status"], "upcoming")

    def test_update_records_the_moodle_values_that_were_dealt_with(self):
        a = self.assessment()
        self.apply_one("link_moodle_item", target=a["id"], moodle={"key": "assign:100", "course": 4105, "seen": {"title": "x"}})
        self.assertEqual(self.seen(), {"title": "x"})
        self.apply_one("update_assessment", target=a["id"], date="2026-10-22",
                       moodle={"key": "assign:100", "course": 4105, "seen": {"due": "2026-10-22T23:59"}})
        self.assertEqual(self.seen(), {"due": "2026-10-22T23:59", "title": "x"})        # merged, not replaced
        self.assertEqual(self.item()["moodle_course_id"], 4105)

    def test_undoing_an_update_puts_the_seen_values_back_as_they_were(self):
        a = self.assessment()
        self.apply_one("link_moodle_item", target=a["id"], moodle={"key": "assign:100", "course": 4105, "seen": {"title": "x"}})
        log = self.apply_one("update_assessment", target=a["id"], status="submitted",
                             moodle={"key": "assign:100", "course": 4105, "seen": {"status": "submitted"}})["log_id"]
        self.undo(log)
        self.assertEqual(self.seen(), {"title": "x"})
        self.assertEqual(self.item()["assessment_id"], a["id"])                      # the link itself stays

    def test_link_and_undo(self):
        a = self.assessment()
        log = self.apply_one("link_moodle_item", target=a["id"], moodle=BLOCK)["log_id"]
        self.assertEqual(self.item()["assessment_id"], a["id"])
        self.assertEqual(self.seen(), BLOCK["seen"])
        self.assertEqual(len(self.undo(log)["undone"]), 1)
        self.assertIsNone(self.item())

    def test_add_with_a_moodle_block_links_and_undo_removes_both(self):
        log = self.apply_one("add_assessment", course_id=self.sw612["id"], type="lab_report", title="Lab 4", date="2026-10-22",
                             time="10:00", moodle={"key": "assign:300", "course": 4105, "seen": {"due": "2026-10-22T10:00"}})["log_id"]
        a = self.conn.execute("SELECT * FROM assessments WHERE title = 'SW 612 Lab 4'").fetchone()
        self.assertEqual(self.item("assign:300")["assessment_id"], a["id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks WHERE assessment_id = ?", (a["id"],)).fetchone()[0], 1)
        self.undo(log)
        self.assertEqual(self.count("assessments"), 0)
        self.assertIsNone(self.item("assign:300"))

    def test_add_graded_creates_no_task(self):
        self.apply_one("add_assessment", course_id=self.sw612["id"], type="midterm", title="Midterm 1", date="2026-09-30",
                       time="16:00", status="graded", score=78, max_score=100)
        a = self.conn.execute("SELECT * FROM assessments").fetchone()
        self.assertEqual((a["status"], a["score"], a["max_score"]), ("graded", 78, 100))
        self.assertEqual(self.count("tasks"), 0)

    def test_set_course_applies_remembers_and_undoes(self):
        self.conn.execute("INSERT INTO moodle_courses (moodle_id, last_seen, updated_at) VALUES (4105, '{\"x\": 1}', 'then')")
        block = {"course": 4105, "seen": {"grade": 72.45}}
        log = self.apply_one("set_course", course_id=self.sw612["id"], current_grade=72.45, moodle=block)["log_id"]
        self.assertEqual(self.row("courses", self.sw612["id"])["current_grade"], 72.45)
        last = json.loads(self.conn.execute("SELECT last_seen FROM moodle_courses WHERE moodle_id = 4105").fetchone()[0])
        self.assertEqual(last, {"x": 1, "grade": 72.45})
        self.undo(log)
        self.assertIsNone(self.row("courses", self.sw612["id"])["current_grade"])
        self.assertEqual(self.conn.execute("SELECT last_seen FROM moodle_courses WHERE moodle_id = 4105").fetchone()[0], '{"x": 1}')

    def test_set_course_undo_keeps_a_grade_changed_since(self):
        log = self.apply_one("set_course", course_id=self.sw612["id"], current_grade=72.45)["log_id"]
        db.update_row(self.conn, "courses", self.sw612["id"], {"current_grade": 80}, self.now)
        result = self.undo(log)
        self.assertEqual(result["undone"], [])
        self.assertEqual(len(result["kept"]), 1)
        self.assertEqual(self.row("courses", self.sw612["id"])["current_grade"], 80)

    def test_apply_is_atomic_across_the_new_ops(self):
        a = self.assessment()
        log = self.propose(("update_assessment", {"target": a["id"], "status": "submitted", "moodle": BLOCK}),
                           ("update_assessment", {"target": 9999, "status": "submitted"}))
        with self.assertRaises(db.ValidationError):
            self.apply(log, total=2)
        self.assertEqual(self.row("assessments", a["id"])["status"], "upcoming")
        self.assertIsNone(self.item())

    def test_the_tell_box_cannot_be_confused_by_the_new_fields(self):
        # the rule parser never emits these ops, and the old ones still refuse unknown fields
        self.bad("add_task", "unknown field", title="x", colour="red")
        self.assertIn("update_assessment", actions.OPS)
        self.assertTrue(actions.OPS["update_assessment"].changes)
