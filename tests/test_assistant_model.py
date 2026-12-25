"""The model path of Tell Compass with Ollama mocked: model -> checks -> validate -> fallback to the parser.

No test here opens a socket: ``ollama.status`` and ``ollama.chat`` are replaced (and ``tests/__init__`` blocks the
real client anyway).
"""

import json
import unittest
from unittest import mock

import tests  # noqa: F401
from app import actions, assistant, assistant_prompt, db, ollama
from tests.test_assistant_prompt import ev

NOW = ev.NOW                                       # Fri 2026-10-16 10:00

UP = {"up": True, "pulled": True, "loaded": True, "models": ["qwen3:8b"], "reason": None, "detail": ""}
COLD = {**UP, "loaded": False}
DOWN = {"up": False, "pulled": False, "loaded": False, "models": [], "reason": "down", "detail": "refused"}
NOT_PULLED = {**UP, "pulled": False, "reason": "not_pulled"}


def answer(obj, **extra):
    content = obj if isinstance(obj, str) else json.dumps(obj)
    return {"ok": True, "content": content, "ms": 800, "load_ms": 0, "prompt_tokens": 3800, "output_tokens": 40, **extra}


def failed(reason, detail=""):
    return {"ok": False, "reason": reason, "detail": detail}


class ModelCase(unittest.TestCase):
    def setUp(self):
        self.conn, self.refs = ev.build_fixture()
        self.addCleanup(self.conn.close)
        self.course = self.refs.courses
        self.status = UP
        self.chat = mock.Mock()
        patches = [mock.patch.object(ollama, "status", side_effect=lambda *a, **k: self.status),
                   mock.patch.object(ollama, "chat", self.chat)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def say(self, text, *replies, status=None):
        if status is not None:
            self.status = status
        self.chat.side_effect = list(replies)
        return assistant.interpret(self.conn, NOW, text)

    def settings(self, **config):
        with self.conn:
            db.write_setting(self.conn, "assistant", {**db.DEFAULT_ASSISTANT, **config})

    def acts(self, *actions_, **top):
        return answer({**top, "actions": list(actions_)})

    def quiz(self, **over):
        return {"op": "add_assessment", "course_id": self.course["EC 605"], "type": "quiz", "title": "Quiz",
                "date": "2026-10-19", "time": "13:00", **over}


class GoodAnswerTests(ModelCase):
    def test_the_model_answers_first(self):
        out = self.say("chemistry quiz next monday at one", self.acts(self.quiz()))
        self.assertEqual((out["engine"], out["label"], out["model"], out["fallback"]), ("model", "Qwen 8B", "qwen3:8b", None))
        item = out["items"][0]
        self.assertEqual((item["op"], item["fields"]["date"], item["fields"]["time"]), ("add_assessment", "2026-10-19", "13:00"))
        self.assertEqual(item["summary"], "Add quiz: EC 605 Quiz, Mon 19 Oct 13:00")
        self.assertTrue(item["checked"] and not item["error"])
        self.assertIn('"next monday" = Mon 19 Oct', item["notes"])
        row = self.conn.execute("SELECT engine, model, status FROM assistant_log WHERE id = ?", (out["proposal_id"],)).fetchone()
        self.assertEqual(tuple(row), ("model", "qwen3:8b", "pending"))

    def test_what_the_model_is_sent(self):
        self.say("uh chemistry quiz next monday at one", self.acts(self.quiz()))
        args, kwargs = self.chat.call_args
        model, messages, schema = args
        self.assertEqual((model, schema), ("qwen3:8b", assistant_prompt.SCHEMA))
        self.assertEqual(kwargs["timeout"] <= ollama.WARM_TIMEOUT, True)
        self.assertGreater(kwargs["timeout"], 10)
        self.assertTrue(messages[-1]["content"].endswith('SAID: "chemistry quiz next monday at one"'))   # filler gone

    def test_a_cold_model_gets_the_longer_timeout(self):
        self.say("what now", self.acts({"op": "what_now"}), status=COLD)
        self.assertGreater(self.chat.call_args.kwargs["timeout"], ollama.WARM_TIMEOUT)
        self.assertLessEqual(self.chat.call_args.kwargs["timeout"], ollama.LOAD_TIMEOUT)

    def test_the_chosen_model_comes_from_settings(self):
        self.settings(model="qwen3.5:4b")
        out = self.say("what now", self.acts({"op": "what_now"}))
        self.assertEqual((out["label"], out["model"]), ("Qwen 4B", "qwen3.5:4b"))
        self.assertEqual(self.chat.call_args.args[0], "qwen3.5:4b")

    def test_what_now_is_answered_from_the_engine(self):
        out = self.say("whats next", self.acts({"op": "what_now"}))
        self.assertEqual(out["engine"], "model")
        self.assertIn("picks", out["answer"])
        self.assertFalse(out["can_apply"])

    def test_nothing_is_open_in_the_database_while_the_model_thinks(self):
        seen = []

        def slow(*args, **kwargs):
            seen.append(self.conn.in_transaction)
            return self.acts({"op": "what_now"})

        self.chat.side_effect = slow
        assistant.interpret(self.conn, NOW, "what now")
        self.assertEqual(seen, [False])

    def test_the_model_reply_is_kept_only_when_there_is_nothing_to_apply(self):
        out = self.say("how are you", answer({"reply": "I only change your planner.", "actions": []}))
        self.assertEqual((out["engine"], out["reply"], out["items"]), ("model", "I only change your planner.", []))
        out = self.say("what now", answer({"reply": "Sure.", "actions": [{"op": "what_now"}]}))
        self.assertIsNone(out["reply"])

    def test_a_question_from_the_model_is_passed_on(self):
        out = self.say("do the thing", answer({"question": "Which course?", "actions": []}))
        self.assertEqual((out["engine"], out["question"], out["items"]), ("model", "Which course?", []))


class CodeChecksTests(ModelCase):
    def test_the_resolver_date_beats_the_model_date(self):
        out = self.say("chemistry quiz next monday at one", self.acts(self.quiz(date="2026-10-20")))
        item = out["items"][0]
        self.assertEqual(item["fields"]["date"], "2026-10-19")
        self.assertIn('"next monday" = Mon 19 Oct (the model said Tue 20 Oct).', item["notes"])

    def test_a_missing_date_is_filled_in(self):
        fields = self.quiz()
        del fields["date"]
        out = self.say("chemistry quiz next monday at one", self.acts(fields))
        self.assertEqual(out["items"][0]["fields"]["date"], "2026-10-19")
        self.assertIn("(the model said no date)", " ".join(out["items"][0]["notes"]))

    def test_two_date_phrases_leave_the_model_alone(self):
        out = self.say("move the hydraulics quiz from monday to wednesday",
                       self.acts({"op": "reschedule", "target": {"source": "assessment", "id": self.refs.assessment("SW 612 Quiz 3")},
                                  "date": "2026-10-21", "said": "move the hydraulics quiz from monday to wednesday"}))
        self.assertEqual(out["items"][0]["fields"]["date"], "2026-10-21")

    def test_a_past_weekday_for_a_missed_class_is_the_last_one(self):
        event = self.refs.event("EC 605 Lecture")
        out = self.say("missed chemistry wednesday",
                       self.acts({"op": "mark_attendance", "target": {"source": "event", "id": event}, "date": "2026-10-21",
                                  "status": "absent"}))
        self.assertEqual(out["items"][0]["fields"]["date"], "2026-10-14")

    def test_a_prayer_time_beats_a_guessed_clock_time(self):
        out = self.say("remind me to study thermal systems tomorrow after isha",
                       self.acts({"op": "add_task", "title": "Study TS", "course_id": self.course["SW 614"],
                                  "date": "2026-10-17", "time": "21:00"}))
        fields = out["items"][0]["fields"]
        self.assertEqual((fields["time_ref"], "time" in fields), ("after_isha", False))
        self.assertTrue(any("after Isha" in n for n in out["items"][0]["notes"]))

    def test_both_time_and_time_ref_keep_only_the_reference(self):
        out = self.say("workshop on tuesday", self.acts({"op": "add_event", "title": "Workshop", "date": "2026-10-20",
                                                         "time": "20:00", "time_ref": "after_maghrib"}))
        fields = out["items"][0]["fields"]
        self.assertEqual((fields.get("time_ref"), "time" in fields), ("after_maghrib", False))

    def test_a_clock_time_he_said_beats_a_different_one(self):
        out = self.say("chemistry quiz next monday at one", self.acts(self.quiz(time="01:00")))
        self.assertEqual(out["items"][0]["fields"]["time"], "13:00")

    def test_the_course_he_named_beats_the_model_id(self):
        out = self.say("consumer midterm monday after next at nine",
                       self.acts(self.quiz(course_id=self.course["ENG 602"], type="exam", date="2026-10-26", time="09:00")))
        fields = out["items"][0]["fields"]
        self.assertEqual((fields["course_id"], fields["type"]), (self.course["BHV 650"], "midterm"))
        notes = " ".join(out["items"][0]["notes"])
        self.assertIn("= BHV 650 (the model said ENG 602)", notes)
        self.assertIn("= midterm (the model said exam)", notes)

    def test_a_missing_course_is_filled_in_for_a_task(self):
        out = self.say("add a task read chapter five of chemistry by thursday",
                       self.acts({"op": "add_task", "title": "Read chapter 5", "date": "2026-10-22"}))
        self.assertEqual(out["items"][0]["fields"]["course_id"], self.course["EC 605"])

    def test_the_class_is_the_one_of_that_course_on_that_day(self):
        lab = self.refs.event("SW 612 L Lab")
        lecture = self.refs.event("SW 612 Lecture")
        out = self.say("i skipped hydraulics on wednesday",
                       self.acts({"op": "mark_attendance", "target": {"source": "event", "id": lab}, "date": "2026-10-14",
                                  "status": "absent"}))
        self.assertEqual(out["items"][0]["fields"]["target"], {"source": "event", "id": lecture})
        self.assertIsNone(out["items"][0]["error"])

    def test_categories_follow_the_words(self):
        for text, said_category, want in (("dinner with the club team on saturday at eight pm", "personal", "club"),
                                          ("research meeting with doctor lee on sunday at ten", None, "research"),
                                          ("gym tomorrow from five to six", "academic", "personal"),
                                          ("two hours of lab work tomorrow evening", "academic", "research"),
                                          ("family company accounts tomorrow at five", "academic", "personal")):
            fields = {"op": "add_event", "title": "X", "date": "2026-10-17", "time": "19:00", "end_time": "20:00"}
            if said_category:
                fields["category"] = said_category
            out = self.say(text, self.acts(fields))
            self.assertEqual(out["items"][0]["fields"]["category"], want, text)

    def test_a_job_or_lab_block_is_a_work_event(self):
        for text in ("job on saturday from two to six", "two hours of lab work tomorrow evening",
                     "my family's company on saturday from two to six", "the family business tomorrow at five"):
            out = self.say(text, self.acts({"op": "add_event", "title": "Block", "kind": "event", "date": "2026-10-17",
                                            "time": "14:00", "end_time": "18:00"}))
            self.assertEqual(out["items"][0]["fields"]["kind"], "work", text)
        out = self.say("dentist tomorrow at nine", self.acts({"op": "add_event", "title": "Dentist", "date": "2026-10-17", "time": "09:00"}))
        self.assertEqual(out["items"][0]["fields"].get("kind"), "event")

    def test_family_in_a_subject_is_not_a_family_matter(self):
        for text in ("finish family law reading", "add the font family task"):
            out = self.say(text, self.acts({"op": "add_task", "title": "Reading", "category": "academic",
                                            "date": "2026-10-17"}))
            self.assertEqual(out["items"][0]["fields"]["category"], "academic", text)

    def test_a_named_course_keeps_the_model_category(self):
        out = self.say("research reading for chemistry tomorrow",
                       self.acts({"op": "add_task", "title": "Reading", "course_id": self.course["EC 605"], "category": "academic",
                                  "date": "2026-10-17"}))
        self.assertEqual(out["items"][0]["fields"]["category"], "academic")

    def test_the_whole_sentence_is_split_when_the_model_skips_said(self):
        out = self.say("hydraulics quiz tuesday at two and english presentation thursday at ten", self.acts(
            self.quiz(course_id=self.course["SW 612"], date="2026-10-20", time="14:00"),
            self.quiz(course_id=self.course["ENG 602"], type="presentation", title="Presentation", date="2026-10-21", time="10:00")))
        dates = [i["fields"]["date"] for i in out["items"]]
        self.assertEqual(dates, ["2026-10-20", "2026-10-22"])
        self.assertEqual(out["items"][1]["said"], "english presentation thursday at ten")

    def test_more_than_five_actions_are_cut(self):
        out = self.say("a lot", self.acts(*[{"op": "set_mode", "mode": "mvd", "date": "2026-10-1%d" % n} for n in range(6, 9)],
                                          *[{"op": "what_now"}] * 4))
        self.assertLessEqual(len(out["items"]), actions.MAX_ACTIONS)


class FallbackTests(ModelCase):
    def parser_answered(self, out, note=None):
        self.assertEqual((out["engine"], out["label"], out["model"]), ("parser", "Simple parser", None))
        if note:
            self.assertIn(note, out["fallback"])

    def test_bad_json_is_retried_once(self):
        out = self.say("chemistry quiz next monday at one", answer("not json at all"), self.acts(self.quiz()))
        self.assertEqual(out["engine"], "model")
        self.assertEqual(self.chat.call_count, 2)
        self.assertNotEqual(self.chat.call_args_list[1].kwargs["options"], self.chat.call_args_list[0].kwargs["options"])

    def test_bad_json_twice_falls_back_to_the_parser(self):
        out = self.say("chemistry quiz next monday at one", answer("{broken"), answer("still {broken"))
        self.parser_answered(out, "Qwen 8B gave an answer I couldn't read")
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual(out["items"][0]["op"], "add_assessment")             # the parser understood it
        self.assertEqual(out["items"][0]["fields"]["date"], "2026-10-19")

    def test_a_schema_failure_counts_as_bad_output(self):
        out = self.say("chemistry quiz next monday at one", answer({"actions": [{"op": "delete_everything"}]}),
                       answer({"actions": "x"}))
        self.parser_answered(out, "couldn't read")

    def test_no_retry_when_little_time_is_left(self):
        times = iter([100.0, 100.0, 113.5, 113.5])
        with mock.patch.object(assistant.time, "monotonic", lambda: next(times)):
            out = self.say("chemistry quiz next monday at one", answer("{broken"), self.acts(self.quiz()))
        self.parser_answered(out, "couldn't read")
        self.assertEqual(self.chat.call_count, 1)

    def test_a_model_that_leaves_out_half_the_sentence_loses_to_a_parser_that_does_not(self):
        out = self.say("chemistry quiz monday at one and i missed marine ecology today", self.acts(self.quiz()))
        self.parser_answered(out, "missed part of what you said")
        self.assertEqual([i["op"] for i in out["items"]], ["add_assessment", "mark_attendance"])

    def test_a_timeout_falls_back_to_the_parser(self):
        out = self.say("chemistry quiz next monday at one", failed("timeout", "no answer in 15 s"))
        self.parser_answered(out, "Qwen 8B took too long, so the simple parser answered.")
        self.assertEqual(out["items"][0]["op"], "add_assessment")
        self.assertEqual(self.chat.call_count, 1)

    def test_an_ollama_error_falls_back_to_the_parser(self):
        out = self.say("what now", failed("error", "HTTP 500"))
        self.parser_answered(out, "didn't answer")
        self.assertEqual(out["items"][0]["op"], "what_now")

    def test_ollama_down_goes_straight_to_the_parser(self):
        out = self.say("chemistry quiz next monday at one", status=DOWN)
        self.parser_answered(out, "Ollama isn't running")
        self.chat.assert_not_called()
        self.assertEqual(out["items"][0]["fields"]["date"], "2026-10-19")

    def test_a_model_that_is_not_pulled_goes_to_the_parser(self):
        out = self.say("what now", status=NOT_PULLED)
        self.parser_answered(out, "isn't installed in Ollama")
        self.chat.assert_not_called()

    def test_switched_off_in_settings_never_asks(self):
        self.settings(enabled=False)
        out = self.say("what now")
        self.parser_answered(out)
        self.assertIsNone(out["fallback"])
        self.chat.assert_not_called()
        ollama.status.assert_not_called()

    def test_a_sentence_with_an_id_is_read_by_the_parser(self):
        task = self.refs.task("Print the poster")
        out = self.say(f"move task #{task} to 2026-10-18")
        self.parser_answered(out)
        self.chat.assert_not_called()
        self.assertEqual(out["items"][0]["fields"]["target"], {"source": "task", "id": task})
        self.assertEqual(out["items"][0]["fields"]["date"], "2026-10-18")

    def test_an_id_the_parser_cannot_read_still_goes_to_the_model(self):
        nothing = {"items": [], "reply": "I didn't catch that.", "question": None, "choices": []}
        with mock.patch.object(assistant.assistant_rules, "parse", return_value=nothing):
            out = self.say("hmm task #99999 whatever", self.acts({"op": "what_now"}))
        self.assertEqual(out["engine"], "model")
        self.chat.assert_called_once()

    def test_every_action_failing_validation_prefers_a_parser_that_does_better(self):
        bad = {"op": "reschedule", "target": {"source": "task", "id": 99999}, "date": "2026-10-18"}
        out = self.say("move the workshop task to sunday", self.acts(bad))
        self.parser_answered(out, "didn't check out")
        self.assertEqual(out["items"][0]["fields"]["target"]["id"], self.refs.task("Confirm the venue"))

    def test_when_the_parser_does_no_better_the_model_answer_is_shown_with_its_errors(self):
        bad = {"op": "reschedule", "target": {"source": "task", "id": 99999}, "date": "2026-10-18"}
        out = self.say("flibbertigibbet", self.acts(bad))
        self.assertEqual(out["engine"], "model")
        self.assertIn("99999", out["items"][0]["error"] or "")
        self.assertFalse(out["items"][0]["checked"])

    def test_an_empty_answer_falls_back_when_the_parser_has_one(self):
        out = self.say("im wiped minimum day", self.acts())
        self.parser_answered(out, "had nothing to propose")
        self.assertEqual(out["items"][0]["op"], "set_mode")

    def test_an_empty_answer_with_nothing_from_the_parser_either(self):
        out = self.say("tell me a joke", self.acts())
        self.parser_answered(out, "had nothing to propose")
        self.assertEqual(out["items"], [])
        out = self.say("tell me a joke", self.acts(reply="I only change your planner."))
        self.assertEqual((out["engine"], out["reply"]), ("model", "I only change your planner."))

    def test_the_fallback_is_in_the_response_for_the_card(self):
        out = self.say("what now", failed("timeout"))
        self.assertEqual(set(out), {"proposal_id", "engine", "label", "model", "ms", "reply", "question", "choices", "items",
                                    "can_apply", "fallback", "answer"})


class WhichOneTests(ModelCase):
    def test_a_phrase_that_points_at_nothing_asks(self):
        task = self.refs.task("Print the poster")
        out = self.say("move it to sunday", self.acts({"op": "reschedule", "target": {"source": "task", "id": task},
                                                       "date": "2026-10-18"}))
        self.assertEqual(out["items"], [])
        self.assertTrue(out["question"])

    def test_a_phrase_that_fits_two_things_asks_with_buttons(self):
        out = self.say("push the quiz to monday", self.acts({"op": "reschedule", "target": {
            "source": "assessment", "id": self.refs.assessment("SW 612 Quiz 3")}, "date": "2026-10-19"}))
        self.assertEqual(out["items"], [])
        self.assertEqual(out["question"], "Which one do you mean?")
        self.assertEqual(out["engine"], "parser")                       # it can offer the candidates
        self.assertGreaterEqual(len(out["choices"]), 2)
        self.assertTrue(all("#" in c["text"] for c in out["choices"]))

    def test_a_clear_phrase_is_not_questioned(self):
        out = self.say("push the hydraulics quiz to tuesday", self.acts({"op": "reschedule", "target": {
            "source": "assessment", "id": self.refs.assessment("SW 612 Quiz 3")}, "date": "2026-10-20"}))
        self.assertEqual(out["engine"], "model")
        self.assertEqual(out["items"][0]["fields"]["target"]["id"], self.refs.assessment("SW 612 Quiz 3"))


class OccurrenceTests(ModelCase):
    """One day of a weekly block or class. The model says change_occurrence; Compass turns it into the real
    skip/move/restore_occurrence op through actions.resolve_occurrence. In the fixture "Lab hours" repeats on
    Sun and Tue, the job on Sat, and today is Fri 16 Oct (SW 610 at 10:00, SW 614 L at 13:00)."""

    def occurrence(self, **over):
        return {"op": "change_occurrence", "event_title": "Lab hours", "date": "2026-10-18", "action": "skip", **over}

    def test_skipping_one_day_is_a_real_change(self):
        out = self.say("skip sundays lab", self.acts(self.occurrence()))
        self.assertEqual(out["engine"], "model")
        (row,) = out["items"]
        self.assertEqual(row["op"], "skip_occurrence")
        self.assertIn("Lab hours", row["summary"])
        self.assertIsNone(row["error"])
        self.assertTrue(row["checked"])
        self.assertTrue(out["can_apply"])
        actions.apply_proposal(self.conn, NOW, out["proposal_id"], [{"key": "1", "checked": True}])
        self.assertEqual(self.conn.execute("SELECT action, date FROM event_exceptions").fetchall()[0][:],
                         ("skip", "2026-10-18"))

    def test_a_block_named_exactly_is_never_swapped_for_another(self):
        # No "Lab hours" on Friday: it must not quietly skip the SW 614 lab instead.
        out = self.say("skip todays lab", self.acts(self.occurrence(date="2026-10-16")))
        self.assertEqual(out["items"], [])
        self.assertTrue(out["reply"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM event_exceptions").fetchone()[0], 0)

    def test_moving_one_day_keeps_the_length(self):
        out = self.say("move sundays lab to five", self.acts(self.occurrence(action="move", new_start="17:00")))
        (row,) = out["items"]
        self.assertEqual(row["op"], "move_occurrence")
        self.assertIn("17:00", row["summary"])

    def test_a_full_datetime_from_the_model_is_read_as_a_clock_time(self):
        out = self.say("move sundays lab to five", self.acts(self.occurrence(action="move", new_start="2026-10-18T17:00")))
        self.assertEqual(out["items"][0]["op"], "move_occurrence")

    def test_a_class_can_be_skipped_for_one_day(self):
        out = self.say("skip marine ecology today", self.acts(self.occurrence(event_title="SW 610", date="2026-10-16")))
        (row,) = out["items"]
        self.assertEqual(row["op"], "skip_occurrence")
        self.assertIn("SW 610", row["summary"])

    def test_next_to_another_change(self):
        out = self.say("skip sundays lab and im wiped", self.acts(
            dict(self.occurrence(), said="skip sundays lab"), {"op": "set_mode", "mode": "mvd", "said": "im wiped"}))
        self.assertEqual(sorted(r["op"] for r in out["items"]), ["set_mode", "skip_occurrence"])
        applied = actions.apply_proposal(self.conn, NOW, out["proposal_id"],
                                         [{"key": r["key"], "checked": True} for r in out["items"]])
        self.assertEqual(len(applied["applied"]), 2)

    def test_moving_a_weekly_block_is_one_day_not_the_series(self):
        lab = self.refs.event("Lab hours")
        out = self.say("move sundays lab to after isha", self.acts(
            {"op": "reschedule", "target": {"source": "event", "id": lab}, "date": "2026-10-18", "time_ref": "after_isha"}))
        (row,) = out["items"]
        self.assertEqual((row["op"], row["fields"]["date"]), ("move_occurrence", "2026-10-18"))

    def test_each_half_of_a_two_part_sentence_gets_its_date_checked(self):
        # The model left "said" out and got Monday wrong; the right half has no verb, so the parser alone
        # would not split there.
        out = self.say("skip sundays lab and poster printing monday from 4 to 6", self.acts(
            self.occurrence(), {"op": "add_event", "title": "Poster printing", "date": "2026-10-24",
                                "time": "16:00", "end_time": "18:00"}))
        dates = {r["op"]: r["fields"]["date"] for r in out["items"]}
        self.assertEqual(dates, {"skip_occurrence": "2026-10-18", "add_event": "2026-10-19"})

    def test_a_request_that_points_at_no_repeating_event_asks(self):
        out = self.say("move it to sunday", self.acts(self.occurrence(event_title="it", action="move")))
        self.assertEqual(out["items"], [])
        self.assertTrue(out["question"])


class StatusTests(ModelCase):
    def status_for(self, state, **config):
        self.status = state
        if config:
            self.settings(**config)
        return assistant.status(self.conn)

    def test_up_and_loaded(self):
        out = self.status_for(UP)
        self.assertEqual((out["ollama"], out["engine"], out["label"], out["model"]), ("up", "model", "Qwen 8B", "qwen3:8b"))
        self.assertEqual((out["pulled"], out["loaded"], out["enabled"], out["hint"]), (True, True, True, None))

    def test_up_but_not_loaded_says_so_quietly(self):
        out = self.status_for(COLD)
        self.assertEqual((out["engine"], out["loaded"]), ("model", False))
        self.assertIn("loads the model", out["hint"])

    def test_down(self):
        out = self.status_for(DOWN)
        self.assertEqual((out["ollama"], out["engine"], out["label"]), ("down", "parser", "Simple parser"))
        self.assertEqual(out["hint"], "Ollama isn't running, so the simple parser answers.")

    def test_not_pulled(self):
        out = self.status_for(NOT_PULLED)
        self.assertEqual((out["ollama"], out["engine"], out["pulled"]), ("up", "parser", False))
        self.assertEqual(out["hint"], "qwen3:8b isn't installed in Ollama yet.")

    def test_switched_off(self):
        out = self.status_for(UP, enabled=False)
        self.assertEqual((out["ollama"], out["engine"], out["enabled"]), ("up", "parser", False))
        self.assertIn("switched off", out["hint"])

    def test_the_other_model(self):
        out = self.status_for(UP, model="qwen3.5:4b")
        self.assertEqual((out["label"], out["model"]), ("Qwen 4B", "qwen3.5:4b"))
        self.assertEqual(ollama.status.call_args.args[0], "qwen3.5:4b")

    def test_labels(self):
        for model, label in (("qwen3:8b", "Qwen 8B"), ("qwen3.5:4b", "Qwen 4B"), ("qwen2.5:7b", "Qwen 7B"),
                             ("qwen3.5:9b", "Qwen 9B"), ("llama3:8b", "llama3:8b"), (None, "Qwen")):
            self.assertEqual(assistant.model_label(model), label)
        self.assertEqual(assistant.label_for("parser", "qwen3:8b"), "Simple parser")


if __name__ == "__main__":
    unittest.main()
