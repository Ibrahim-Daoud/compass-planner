"""The parser beyond courses: research (lab work), Club and personal work, time
blocks from ranges, parts of the day, and one day of a weekly block (skip, move, put back)."""

import unittest
from datetime import datetime

from app import actions, assistant_rules as rules, db, engine, when
from tests.test_assistant_rules import RulesCase


class CategoryTests(RulesCase):
    def test_research_work_without_a_course(self):
        for text in ("lab work tomorrow at 4", "finish the research notes by thursday",
                     "research weekly report draft tomorrow", "lab work tomorrow at 3"):
            item = self.one(text)
            self.assertEqual(item["fields"].get("category"), "research", text)
            self.assertNotIn("course_id", item["fields"], text)

    def test_personal_and_job(self):
        for text in ("gym tomorrow after maghrib", "remind me to call the bank tomorrow morning",
                     "work at my part-time job saturday 4 to 7"):
            self.assertEqual(self.one(text)["fields"].get("category"), "personal", text)

    def test_club_events(self):
        item = self.one("club meeting sunday after asr for an hour", "add_event")
        self.assertEqual((item["fields"]["category"], item["fields"]["kind"]), ("club", "meeting"))

    def test_a_named_course_still_wins(self):
        self.assertEqual(self.one("review hydraulics tomorrow")["fields"]["category"], "academic")


class TimeBlockTests(RulesCase):
    def test_a_range_is_a_block_not_a_due_time(self):
        item = self.one("lab work tomorrow from 3 to 6", "add_event")
        f = item["fields"]
        self.assertEqual((f["title"], f["date"], f["time"], f["end_time"], f["kind"]),
                         ("Lab work", "2026-10-17", "15:00", "18:00", "work"))

    def test_a_range_without_from(self):
        f = self.one("work at my part-time job saturday 4 to 7", "add_event")["fields"]
        self.assertEqual((f["time"], f["end_time"]), ("16:00", "19:00"))
        self.assertEqual(f["title"], "Work at my part-time job")

    def test_block_out_hours(self):
        f = self.one("block two hours tomorrow evening for the poster draft", "add_event")["fields"]
        self.assertEqual((f["title"], f["time"], f["end_time"]), ("Poster draft", "19:00", "21:00"))

    def test_a_deadline_with_a_range_word_stays_a_task(self):
        self.one("finish the lab report by sunday", "add_task")

    def test_numbers_in_a_title_are_not_a_range(self):
        f = self.one("read chapter 4 tomorrow", "add_task")["fields"]
        self.assertNotIn("end_time", f)


class PartOfDayTests(unittest.TestCase):
    NOW = datetime(2026, 10, 17, 15, 40)

    def parse(self, text):
        return when.parse_phrase(text, self.NOW, engine.DEFAULT_SETTINGS)

    def test_parts_of_the_day(self):
        cases = {"tomorrow morning": "09:00", "this afternoon": "14:00", "tomorrow evening": "19:00",
                 "tomorrow night": "21:00", "tonight": "21:00"}
        for text, clock in cases.items():
            self.assertEqual(self.parse(text)["time"], clock, text)

    def test_an_exact_time_or_prayer_time_wins(self):
        self.assertEqual(self.parse("tomorrow morning at 10")["time"], "10:00")
        found = self.parse("tomorrow evening after isha")
        self.assertEqual((found["time"], found["time_ref"]), (None, "after_isha"))

    def test_evening_at_8_is_8_pm(self):
        self.assertEqual(self.parse("tomorrow evening at 8")["time"], "20:00")
        self.assertEqual(self.parse("tomorrow at 8")["time"], "08:00")
        self.assertEqual(self.parse("tonight at 9")["time"], "21:00")


class OneDayOfAWeeklyBlockTests(RulesCase):
    """Skip, move or put back ONE day of a weekly block. NOW is Friday 16 Oct."""

    def setUp(self):
        super().setUp()
        self.ra = self.block("Lab hours", [1, 5], "15:00", "18:00")           # Monday and Friday
        self.job = self.block("Weekend job", [6], "16:00", "20:00")        # Saturday
        self.history = self.block("History lecture (with travel)", [3], "18:30", "23:30", kind="event")

    def block(self, title, days, start, end, kind="work"):
        return db.insert_row(self.conn, "events", {
            "title": title, "kind": kind, "start": "2026-10-11T" + start, "end": "2026-10-11T" + end,
            "recurrence": "weekly", "days_of_week": days}, self.now)

    def target(self, event):
        return {"source": "event", "id": event["id"]}

    def apply(self, *items):
        log = actions.create_proposal(self.conn, self.now, "tell", "said",
                                      [{"op": i["op"], "fields": i["fields"]} for i in items])
        return actions.apply_proposal(self.conn, self.now, log, [{"key": str(n), "checked": True}
                                                                  for n in range(1, len(items) + 1)])

    def calendar(self, day):
        return [(i["title"], i["skipped"], i["moved"]) for i in
                engine.calendar_items(rules.rc.parse_date(day), rules.rc.parse_date(day), db.load_data(self.conn), self.now)
                if i["source"] == "event"]

    # ---- skip -------------------------------------------------------------------
    def test_not_going_to_the_lab_today_skips_the_ra_lab(self):
        item = self.one("I'm not going to the lab today", "skip_occurrence")
        self.assertEqual(item["fields"]["target"], self.target(self.ra))
        self.assertEqual(item["fields"]["date"], "2026-10-16")
        self.assertEqual(self.valid(item)["summary"], "Skip Lab hours, Fri 16 Oct")

    def test_lab_is_the_course_lab_when_the_ra_lab_is_not_that_day(self):
        self.conn.execute("UPDATE events SET days_of_week = '[1]' WHERE id = ?", (self.ra["id"],))
        item = self.one("I'm not going to the lab today", "skip_occurrence")
        self.assertEqual(item["fields"]["target"], self.target(self.os_lab))
        self.assertIn("absence in Moodle", " ".join(self.valid(item)["notes"]))

    def test_a_named_course_means_its_lab(self):
        item = self.one("skip the SW 612 lab on wednesday", "skip_occurrence")
        self.assertEqual((item["fields"]["target"], item["fields"]["date"]),
                         (self.target(self.sw612_lab), "2026-10-21"))

    def test_skip_tomorrows_lecture_with_a_course(self):
        self.now = datetime(2026, 10, 18, 10, 0)                  # Sunday: tomorrow is Monday
        item = self.one("skip tomorrow's SW 612 lecture", "skip_occurrence")
        self.assertEqual((item["fields"]["target"], item["fields"]["date"]), (self.target(self.sw612), "2026-10-19"))
        self.assertIn('"tomorrow" = Mon 19 Oct', item["notes"])

    def test_two_lectures_ask_with_choices_and_an_answer_gives_one_item(self):
        self.now = datetime(2026, 10, 18, 10, 0)
        result = self.question("skip tomorrow's lecture")
        self.assertIn("Mon 19 Oct", result["question"])
        labels = [c["label"] for c in result["choices"]]
        self.assertEqual(len(labels), 2)
        self.assertTrue(any("SW 612" in label for label in labels) and any("EC 605" in label for label in labels))
        chosen = next(c for c in result["choices"] if "EC 605" in c["label"])
        item = self.one(chosen["text"], "skip_occurrence")
        self.assertEqual((item["fields"]["target"], item["fields"]["date"]), (self.target(self.ec605), "2026-10-19"))

    def test_no_job_this_saturday(self):
        item = self.one("no job this saturday", "skip_occurrence")
        self.assertEqual((item["fields"]["target"], item["fields"]["date"]), (self.target(self.job), "2026-10-17"))
        self.assertEqual(self.valid(item)["notes"], [])

    def test_cant_make_the_lab_on_monday(self):
        item = self.one("I can't make the lab on monday", "skip_occurrence")
        self.assertEqual((item["fields"]["target"], item["fields"]["date"]), (self.target(self.ra), "2026-10-19"))

    def test_the_history_lecture(self):
        item = self.one("skip the history lecture on wednesday", "skip_occurrence")
        self.assertEqual(item["fields"]["target"], self.target(self.history))

    def test_nothing_that_day_says_so(self):
        for text, reply in (("no job today", "I don't see a weekly job on Fri 16 Oct."),
                            ("skip today's history lecture", "I don't see a weekly lecture on Fri 16 Oct.")):
            result = self.parse(text)
            self.assertEqual((result["items"], result["reply"]), ([], reply), text)

    # ---- move -------------------------------------------------------------------
    def test_move_todays_lab_to_five_keeps_the_length(self):
        item = self.one("move today's lab to 5 pm", "move_occurrence")
        f = item["fields"]
        self.assertEqual((f["target"], f["date"], f["time"]), (self.target(self.ra), "2026-10-16", "17:00"))
        self.assertNotIn("end_time", f)
        self.assertEqual(self.valid(item)["summary"], "Move Lab hours, Fri 16 Oct, to Fri 16 Oct 17:00-20:00")
        self.assertEqual(self.fields("move today's lab to 5", "move_occurrence")["time"], "17:00")

    def test_move_to_five_to_seven_sets_both_ends(self):
        f = self.fields("move today's lab to 5 to 7", "move_occurrence")
        self.assertEqual((f["time"], f["end_time"]), ("17:00", "19:00"))
        self.assertEqual(self.valid({"op": "move_occurrence", "fields": f})["summary"],
                         "Move Lab hours, Fri 16 Oct, to Fri 16 Oct 17:00-19:00")

    def test_move_to_another_day(self):
        f = self.fields("move today's lab to tuesday at 5", "move_occurrence")
        self.assertEqual((f["date"], f["new_date"], f["time"]), ("2026-10-16", "2026-10-20", "17:00"))
        f = self.fields("move monday's lab to tuesday", "move_occurrence")
        self.assertEqual((f["date"], f["new_date"]), ("2026-10-19", "2026-10-20"))
        self.assertNotIn("time", f)

    def test_move_after_a_prayer(self):
        f = self.fields("move today's lab to after isha", "move_occurrence")
        self.assertEqual(f["time_ref"], "after_isha")

    def test_move_without_a_time_asks(self):
        result = self.parse("move today's lab")
        self.assertEqual(result["items"], [])
        self.assertIn("What time should I move Lab hours on Fri 16 Oct to?", result["question"])

    def test_a_move_that_clashes_still_previews_with_a_warning(self):
        f = self.fields("move today's lab to 1 pm", "move_occurrence")
        result = self.valid({"op": "move_occurrence", "fields": f})
        self.assertTrue(result["checked"])
        self.assertTrue(any(w.startswith("Overlaps") for w in result["warnings"]), result["warnings"])

    # ---- put it back --------------------------------------------------------------
    def test_put_my_lab_back_today(self):
        self.apply(self.one("I'm not going to the lab today"))
        item = self.one("put my lab back today", "restore_occurrence")
        self.assertEqual((item["fields"]["target"], item["fields"]["date"]), (self.target(self.ra), "2026-10-16"))
        self.assertEqual(self.valid(item)["summary"], "Put Lab hours back on Fri 16 Oct")
        self.assertEqual(self.one("I'm going to the lab after all", "restore_occurrence")["fields"]["target"],
                         self.target(self.ra))

    def test_put_back_works_for_a_moved_day_and_nothing_to_restore_says_so(self):
        self.apply(self.one("move today's lab to 5 pm"))
        self.one("put my lab back today", "restore_occurrence")
        result = self.parse("put my job back this saturday")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["reply"], "I don't see a skipped or moved job on Sat 17 Oct.")

    # ---- the whole round trip ---------------------------------------------------------
    def test_skip_then_the_ghost_shows_and_undo_brings_it_back(self):
        applied = self.apply(self.one("no job this saturday", "skip_occurrence"))
        self.assertEqual(self.calendar("2026-10-17"), [("Weekend job", 1, 0)])
        actions.undo_log(self.conn, self.now, applied["log_id"])
        self.assertEqual(self.calendar("2026-10-17"), [("Weekend job", 0, 0)])

    def test_a_skipped_class_is_not_offered_for_a_missed_mark(self):
        self.apply(self.one("skip today's SW 610 lecture"))
        result = self.parse("I missed SW 610 today")
        self.assertEqual(result["items"], [])
        self.assertIn("no class", result["reply"])

    # ---- what still cannot be done --------------------------------------------------------
    def test_several_days_at_once_still_says_one_day_at_a_time(self):
        for text in ("skip all my labs this week", "no job for the next 3 days", "skip every lecture"):
            result = self.parse(text)
            self.assertEqual((result["items"], result["reply"]), ([], rules.OCCURRENCE_SOON), text)

    def test_the_other_phrases_are_unchanged(self):
        self.assertEqual(self.one("I missed SW 610 today")["op"], "mark_attendance")
        self.assertNotIn(self.one("move the Club workshop task to sunday")["op"],
                         ("skip_occurrence", "move_occurrence"))

    def test_the_class_example_uses_a_course_of_this_user_not_somebody_elses(self):
        self.conn.execute("UPDATE courses SET code = 'BIO ' || (100 + id)")
        reply = self.parse("I missed class last saturday")["reply"]
        self.assertIn("I couldn't tell which class", reply)
        self.assertRegex(reply, r'missed BIO \d+ today')

    def test_which_one_says_how_to_answer(self):
        result = self.parse("move it to sunday")
        text = result["question"] or result["reply"] or ""
        self.assertIn("move the reading task to Sunday", text)          # never a bare "Which one?"


if __name__ == "__main__":
    unittest.main()
