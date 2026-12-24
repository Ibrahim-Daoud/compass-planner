"""D14: new structured deadlines from Moodle are added by the check itself, everything else stays a proposal.

Moodle is the anonymised fixtures through ``FakeClient``; the database is a temporary in-memory one. Nothing here
touches the network or the live database.
"""

import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app import actions, api, db, moodleauto
from app import moodlesync as ms
from tests.moodle_sync_support import XBC, BHV, NOW, SW612, SW614L, FakeClient, course_id, fixture, new_database
from tests import fixture_seed

SW614_A1, EE_LAB6 = 31031, 31029            # the two items of the fixtures that are still ahead on Sat 16 Oct 15:00


def epoch(day: str, hm: str = "12:00") -> int:
    return int(datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=ms.LOCAL_TZ).timestamp())


def sync(conn, fake, now=NOW, auto=True):
    result = ms.sync_once(conn, fake, now, auto_add=auto)
    conn.commit()
    return result["diff"]


def row(key, due="2027-10-24T23:59", kind="add", op="add_assessment", **fields):
    base = {"course_id": 1, "type": "assignment", "title": "Lab 7", "date": due[:10], "time": due[11:16],
            "moodle": {"key": key, "course": 1, "seen": {}}}
    base.update(fields)
    return {"key": f"{key}:add", "item": key, "kind": kind, "op": op, "name": "Lab 7", "course_code": "X", "due": due,
            "fields": base}


class ClassifyTests(unittest.TestCase):
    """The pure decision, row by row."""

    NOW_S = "2027-10-16T15:00"

    def classify(self, rows, known=(), declined=()):
        return moodleauto.classify(rows, set(known), set(declined), self.NOW_S)

    def test_a_new_future_item_is_added(self):
        auto, rest, held = self.classify([row("assign:1")])
        self.assertEqual([r["item"] for r in auto], ["assign:1"])
        self.assertEqual((rest, held), ([], {}))

    def test_quizzes_and_calendar_items_count_too(self):
        auto, _, _ = self.classify([row("quiz:2"), row("event:3")])
        self.assertEqual([r["item"] for r in auto], ["quiz:2", "event:3"])

    def test_past_due_is_held(self):
        _, rest, held = self.classify([row("assign:1", due="2027-10-15T23:59")])
        self.assertEqual(held, {"assign:1:add": "past_due"})
        self.assertEqual(len(rest), 1)

    def test_a_row_the_sync_flagged_is_held(self):
        flagged = row("assign:1")
        flagged["fields"]["moodle"]["uncheck"] = True
        self.assertEqual(self.classify([flagged])[2], {"assign:1:add": "unclear"})

    def test_handed_in_work_is_held(self):
        _, _, held = self.classify([row("assign:1", status="submitted"), row("assign:2", status="graded")])
        self.assertEqual(held, {"assign:1:add": "handed_in", "assign:2:add": "handed_in"})

    def test_an_item_seen_before_is_held(self):
        self.assertEqual(self.classify([row("assign:1")], known={"assign:1"})[2], {"assign:1:add": "known"})

    def test_an_item_that_was_undone_is_held(self):
        self.assertEqual(self.classify([row("assign:1")], declined={"assign:1"})[2], {"assign:1:add": "declined"})

    def test_everything_that_is_not_an_add_stays_a_proposal(self):
        rows = [row("assign:1", kind="change", op="update_assessment"), row("assign:2", kind="link", op="link_moodle_item"),
                row("assign:3", kind="status", op="update_assessment"), row("course:9", kind="total", op="set_course")]
        auto, rest, held = self.classify(rows)
        self.assertEqual((auto, len(rest), held), ([], 4, {}))

    def test_more_than_the_cap_is_a_first_load_and_all_of_it_is_proposed(self):
        rows = [row(f"assign:{n}") for n in range(moodleauto.MAX_AUTO + 1)]
        auto, rest, held = self.classify(rows)
        self.assertEqual(auto, [])
        self.assertEqual(len(rest), len(rows))
        self.assertEqual(set(held.values()), {"cap"})
        self.assertEqual(len(self.classify(rows[:-1])[0]), moodleauto.MAX_AUTO)

    def test_the_order_of_the_rest_is_kept(self):
        rows = [row("assign:1", kind="change", op="update_assessment"), row("assign:2"), row("assign:3", due="2027-09-30T10:00")]
        _, rest, _ = self.classify(rows)
        self.assertEqual([r["item"] for r in rest], ["assign:1", "assign:3"])


class FixtureCheckTests(unittest.TestCase):
    """A real-shaped check on the fixtures (Saturday 16 Oct 2027, 15:00): 20 new items, 2 of them still ahead."""

    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.fake = FakeClient()

    def assessments(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM assessments ORDER BY due")]

    def test_only_what_is_still_ahead_is_added_and_the_rest_is_proposed(self):
        diff = sync(self.conn, self.fake)
        titles = [a["title"] for a in self.assessments()]
        self.assertEqual(titles, ["SW 614 Problem Sheet 1", "EC 605 L Lab 6 Spectra"])
        auto = diff["auto"]
        self.assertEqual([a["title"] for a in auto["added"]], titles)
        self.assertEqual(set(auto["held"].values()), {"past_due"})
        self.assertEqual(len(auto["held"]), 18)
        self.assertEqual(diff["counts"], {"new": 18, "link": 0, "changed": 0, "submitted": 0, "graded": 0, "total": 3, "all": 21})
        self.assertEqual(len(diff["rows"]), 21)
        self.assertTrue(all(r["due"] is None or r["due"] < "2027-10-16T15:00" for r in diff["rows"] if r["kind"] == "add"))

    def test_without_auto_add_nothing_changes_as_before(self):
        diff = sync(self.conn, self.fake, auto=False)
        self.assertEqual(self.assessments(), [])
        self.assertIsNone(diff["auto"])
        self.assertEqual(diff["counts"]["new"], 20)

    def test_the_added_items_are_one_log_row_with_an_undo(self):
        diff = sync(self.conn, self.fake)
        log = self.conn.execute("SELECT * FROM assistant_log WHERE id = ?", (diff["auto"]["log_id"],)).fetchone()
        self.assertEqual((log["kind"], log["engine"], log["status"]), ("moodle", moodleauto.ENGINE, "applied"))
        self.assertEqual(len(json.loads(log["applied"])), 2)
        pending = self.conn.execute("SELECT id, status FROM assistant_log WHERE engine = 'moodle'").fetchall()
        self.assertEqual([r["status"] for r in pending], ["pending"])
        self.assertEqual(diff["proposal_id"], pending[0]["id"])

    def test_each_added_item_is_linked_to_moodle_and_has_its_task(self):
        sync(self.conn, self.fake)
        links = {r["key"] for r in self.conn.execute("SELECT key FROM moodle_items WHERE assessment_id IS NOT NULL")}
        self.assertEqual(len(links), 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks WHERE assessment_id IS NOT NULL").fetchone()[0], 2)

    def test_the_proposal_never_repeats_what_was_added(self):
        diff = sync(self.conn, self.fake)
        added = {a["assessment_id"] for a in diff["auto"]["added"]}
        keys = {r["item"] for r in diff["rows"]}
        linked = {r["key"] for r in self.conn.execute("SELECT key FROM moodle_items WHERE assessment_id IN (%s)" % ",".join(map(str, added)))}
        self.assertFalse(keys & linked)

    def test_a_second_check_finds_nothing_more_to_add(self):
        sync(self.conn, self.fake)
        diff = sync(self.conn, self.fake)
        self.assertIsNone(diff["auto"])
        self.assertEqual(len(self.assessments()), 2)
        self.assertEqual(diff["counts"]["new"], 18)

    def test_a_new_assignment_on_moodle_is_added_the_next_day(self):
        sync(self.conn, self.fake)
        self.fake.add_assignment(SW614L, 70001, "Lab 7", epoch("2027-10-24", "23:59"))
        later = NOW + timedelta(days=1)
        diff = sync(self.conn, self.fake, now=later)
        self.assertEqual([a["title"] for a in diff["auto"]["added"]], ["SW 614 L Lab 7"])
        a = self.assessments()[-1]
        self.assertEqual((a["title"], a["due"], a["type"]), ("SW 614 L Lab 7", "2027-10-24T23:59", "lab_report"))
        titles = [n["title"] for n in self.conn.execute("SELECT title FROM notifications ORDER BY id")]
        self.assertEqual(titles[-1], "Added 1 deadline from Moodle")

    def test_an_item_of_a_course_that_is_not_mapped_is_not_added(self):
        self.fake.add_assignment(XBC, 70002, "Bootcamp task", epoch("2027-10-24"))
        diff = sync(self.conn, self.fake)
        self.assertNotIn("Bootcamp", " ".join(a["title"] for a in self.assessments()))
        self.assertNotIn("assign:70002", [r["item"] for r in diff["rows"]])

    def test_a_quiz_is_added_and_announced_as_a_quiz(self):
        quizzes = fixture("quizzes")
        quizzes["quizzes"][0].update(id=23999, course=SW612, name="Quiz 4", timeclose=epoch("2027-10-27", "10:00"))
        self.fake.handlers["mod_quiz_get_quizzes_by_courses"] = quizzes
        self.fake.handlers["mod_quiz_get_user_attempts"] = {"attempts": [], "warnings": []}
        sync(self.conn, self.fake)
        quiz = [a for a in self.assessments() if a["type"] == "quiz"][0]
        self.assertEqual((quiz["title"], quiz["due"]), ("SW 612 Quiz 4", "2027-10-27T10:00"))
        rows = [dict(r) for r in self.conn.execute("SELECT kind, title, body, ref FROM notifications ORDER BY id")]
        self.assertEqual([r["kind"] for r in rows], ["moodle_added", "exam_added"])
        self.assertEqual(rows[0]["title"], "Added 3 deadlines from Moodle")
        self.assertIn("SW 612 Quiz 4 (Wed 27 Oct)", rows[0]["body"])
        self.assertEqual(rows[1]["title"], "New quiz: SW 612 Quiz 4")
        self.assertEqual(rows[1]["body"], "Wed 27 Oct 10:00. Added from Moodle.")
        self.assertEqual(rows[1]["ref"], f"assessment:{quiz['id']}")

    def test_a_calendar_item_for_a_mapped_course_is_added(self):
        self.fake.handlers["core_calendar_get_action_events_by_timesort"] = fixture("calendar_events")
        diff = sync(self.conn, self.fake)
        added = {a["title"]: a for a in diff["auto"]["added"]}
        self.assertIn("SW 610 Project survey", added)            # "Project survey closes" of a mapped course
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_items WHERE key LIKE 'event:%'").fetchone()[0], 1)

    def test_a_midterm_gets_its_own_notification(self):
        self.fake.add_assignment(BHV, 70003, "Midterm 2 exam", epoch("2027-10-28", "10:00"))
        sync(self.conn, self.fake)
        rows = [dict(r) for r in self.conn.execute("SELECT kind, title FROM notifications ORDER BY id")]
        self.assertEqual([r["kind"] for r in rows], ["moodle_added", "exam_added"])
        self.assertEqual(rows[1]["title"], "New midterm: BHV 650 Midterm 2 exam")


class ChangesStayProposalsTests(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.fake = FakeClient()
        sync(self.conn, self.fake)          # Problem Sheet 1 (SW 614) and Lab 6 (EC 605 L) are in Compass now

    def lab6(self):
        return self.conn.execute("SELECT * FROM assessments WHERE title = 'EC 605 L Lab 6 Spectra'").fetchone()

    def test_a_moved_date_is_proposed_not_applied(self):
        self.fake.edit_assignments(lambda a, c: a.update(duedate=a["duedate"] + 86400 * 3) if a["id"] == EE_LAB6 else None)
        before = self.lab6()["due"]
        diff = sync(self.conn, self.fake, now=NOW + timedelta(hours=1))
        self.assertIsNone(diff["auto"])
        self.assertEqual(self.lab6()["due"], before)
        self.assertEqual(diff["counts"]["changed"], 1)

    def test_a_submitted_status_is_proposed_not_applied(self):
        self.fake.statuses[EE_LAB6] = "submitted"
        diff = sync(self.conn, self.fake, now=NOW + timedelta(hours=1))
        self.assertIsNone(diff["auto"])
        self.assertEqual(self.lab6()["status"], "upcoming")
        self.assertEqual(diff["counts"]["submitted"], 1)

    def test_an_item_deleted_by_hand_is_proposed_not_added_again(self):
        self.conn.execute("DELETE FROM assessments WHERE id = ?", (self.lab6()["id"],))
        self.conn.commit()
        diff = sync(self.conn, self.fake, now=NOW + timedelta(hours=1))
        self.assertIsNone(diff["auto"])
        self.assertIsNone(self.lab6())
        self.assertIn("Lab 6", " ".join(r["name"] for r in diff["rows"] if r["kind"] == "add"))

    def test_a_duplicate_of_something_you_entered_is_held(self):
        self.fake.add_assignment(SW614L, 70004, "Lab 8", epoch("2027-10-25", "23:59"))
        cid = course_id(self.conn, "SW 614 L")
        db.insert_row(self.conn, "assessments", {"course_id": cid, "type": "lab_report", "title": "My lab eight",
                                                 "due": "2027-10-25T20:00"}, NOW)
        self.conn.commit()
        diff = sync(self.conn, self.fake, now=NOW + timedelta(hours=1))
        self.assertIsNone(diff["auto"])
        self.assertIn("assign:70004:add", [r["key"] for r in diff["rows"]])


class UndoTests(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)
        self.fake = FakeClient()
        self.diff = sync(self.conn, self.fake)
        self.log_id = self.diff["auto"]["log_id"]

    def count(self):
        return self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0]

    def test_one_undo_takes_the_whole_batch_back(self):
        self.assertEqual(self.count(), 2)
        res = actions.undo_log(self.conn, NOW, self.log_id)
        self.conn.commit()
        self.assertEqual((len(res["undone"]), res["kept"]), (2, []))
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM moodle_items").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT status FROM assistant_log WHERE id = ?", (self.log_id,)).fetchone()[0], "undone")

    def test_an_undone_item_does_not_come_back_by_itself(self):
        actions.undo_log(self.conn, NOW, self.log_id)
        self.conn.commit()
        diff = sync(self.conn, self.fake, now=NOW + timedelta(hours=1))
        self.assertIsNone(diff["auto"])
        self.assertEqual(self.count(), 0)
        again = [r for r in diff["rows"] if r["item"] in (f"assign:{SW614_A1}", f"assign:{EE_LAB6}")]
        self.assertEqual(len(again), 2)         # still offered, as a proposal
        items = actions.proposal_items(self.conn, NOW, diff["proposal_id"])
        shown = [i for i in items if i["key"] in {r["key"] for r in again}]
        self.assertTrue(all(not i["checked"] for i in shown))
        self.assertTrue(all(moodleauto.UNDONE_NOTE in i["warnings"] for i in shown))

    def test_the_undone_items_are_remembered_past_the_log(self):
        actions.undo_log(self.conn, NOW, self.log_id)
        self.conn.execute("DELETE FROM assistant_log")          # Settings > clear history, or 90 days
        self.conn.commit()
        self.assertEqual(moodleauto.load_declined(self.conn), {f"assign:{SW614_A1}", f"assign:{EE_LAB6}"})

    def test_an_edited_item_is_kept_by_undo_and_named(self):
        first = self.conn.execute("SELECT id FROM assessments ORDER BY id").fetchone()[0]
        self.conn.execute("UPDATE assessments SET notes = 'mine' WHERE id = ?", (first,))
        self.conn.commit()
        res = actions.undo_log(self.conn, NOW, self.log_id)
        self.assertEqual((len(res["undone"]), len(res["kept"])), (1, 1))


class FailureTests(unittest.TestCase):
    def setUp(self):
        self.conn = new_database()
        self.addCleanup(self.conn.close)

    def test_more_than_the_cap_at_once_adds_nothing_and_proposes_everything(self):
        fake = FakeClient()
        for n in range(moodleauto.MAX_AUTO + 1):
            fake.add_assignment(SW614L, 71000 + n, f"Lab {20 + n}", epoch("2027-11-04", "23:59"))
        diff = sync(self.conn, fake)
        self.assertIsNone(diff["auto"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)
        self.assertGreaterEqual(diff["counts"]["new"], moodleauto.MAX_AUTO + 1)

    def test_a_batch_that_cannot_be_applied_is_put_back_as_a_proposal(self):
        fake = FakeClient()
        original = actions.apply_proposal

        def refuse(conn, now, log_id, selections):
            raise db.ValidationError("Nothing was changed: boom")
        actions.apply_proposal = refuse
        self.addCleanup(setattr, actions, "apply_proposal", original)
        diff = sync(self.conn, fake)
        self.assertEqual(diff["auto"]["added"], [])
        self.assertIn("boom", diff["auto"]["error"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)
        self.assertEqual(diff["counts"]["new"], 20)                      # all of them are still offered
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0], 0)
        statuses = [r[0] for r in self.conn.execute("SELECT status FROM assistant_log WHERE engine = ?", (moodleauto.ENGINE,))]
        self.assertEqual(statuses, ["dismissed"])


class RunJobTests(unittest.TestCase):
    """The background job reads the switch and puts the result on the run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = api.App(Path(self.tmp.name) / "compass.db", clock=lambda: NOW, backups_dir=Path(self.tmp.name) / "b")
        fixture_seed.startup(self.app, make_backup=False)
        self.fake = FakeClient()
        self.app.moodle_client = lambda: self.fake
        self.conn = self.app.connect()
        self.addCleanup(self.conn.close)
        db.set_meta(self.conn, "moodle_hide_past", "0")  # the fixtures are mostly past (test_v3_postpone.py has it on)
        self.conn.commit()

    def run_sync(self):
        started = ms.start_sync(self.app, background=False)
        return ms.get_run(self.conn, NOW, started["run_id"])

    def test_a_check_adds_and_reports_what_it_added(self):
        run = self.run_sync()
        auto = run["auto"]
        self.assertEqual(auto["count"], 2)
        self.assertTrue(auto["undo_available"])
        self.assertEqual(auto["items"][0]["title"], "SW 614 Problem Sheet 1")
        self.assertEqual(run["diff"]["counts"]["new"], 18)
        self.assertEqual(run["proposal_status"], "pending")

    def test_the_switch_turns_it_off(self):
        db.set_meta(self.conn, "moodle_auto_add", "0")
        self.conn.commit()
        run = self.run_sync()
        self.assertIsNone(run["auto"])
        self.assertEqual(run["diff"]["counts"]["new"], 20)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0], 0)

    def test_the_run_view_follows_an_undo(self):
        run = self.run_sync()
        actions.undo_log(self.conn, NOW, run["auto"]["log_id"])
        self.conn.commit()
        after = ms.get_run(self.conn, NOW, run["id"])
        self.assertTrue(after["auto"]["undone"])
        self.assertFalse(after["auto"]["undo_available"])


if __name__ == "__main__":
    unittest.main()
