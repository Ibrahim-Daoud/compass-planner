"""app/when.py: dates and times in sentences, the logical day, and prayer-relative times."""

import unittest
from datetime import date, datetime, timedelta

from app import engine, prayer, when
from tests.support import mk_settings, riyadh_times

SUN_MORNING = datetime(2026, 10, 18, 9, 0)
MON = datetime(2026, 10, 19, 9, 0)
FRI_NIGHT = datetime(2026, 10, 16, 21, 40)
SAT = datetime(2026, 10, 17, 9, 0)
AFTER_MIDNIGHT = datetime(2026, 10, 18, 0, 10)      # Sunday 00:10: still Saturday's night


def phrase(text, now=FRI_NIGHT, **settings):
    return when.parse_phrase(text, now, mk_settings(**settings))


def first_date(text, now=FRI_NIGHT, **settings):
    found = phrase(text, now, **settings)["dates"]
    return found[0]["date"] if found else None


def time_of(text, now=FRI_NIGHT):
    return phrase(text, now)["time"]


class WeekdayTests(unittest.TestCase):
    def test_next_monday_from_each_day(self):
        # "next Monday" and "on Monday" are the first Monday after today, from any day.
        self.assertEqual(first_date("next Monday", SUN_MORNING), "2026-10-19")
        self.assertEqual(first_date("next Monday", MON), "2026-10-26")
        self.assertEqual(first_date("next Monday", FRI_NIGHT), "2026-10-19")
        self.assertEqual(first_date("next Monday", SAT), "2026-10-19")

    def test_on_monday_means_the_same(self):
        for now, expected in ((SUN_MORNING, "2026-10-19"), (MON, "2026-10-26"),
                              (FRI_NIGHT, "2026-10-19"), (SAT, "2026-10-19")):
            self.assertEqual(first_date("quiz on Monday", now), expected)
            self.assertEqual(first_date("Monday", now), expected)

    def test_this_weekday_allows_today(self):
        self.assertEqual(first_date("this Monday", MON), "2026-10-19")
        self.assertEqual(first_date("this Friday", FRI_NIGHT), "2026-10-16")
        self.assertEqual(first_date("this Wednesday", SUN_MORNING), "2026-10-21")

    def test_this_weekday_already_passed_moves_to_next_week_with_a_note(self):
        found = phrase("this Monday", FRI_NIGHT)["dates"][0]
        self.assertEqual(found["date"], "2026-10-19")
        self.assertIn("passed", found["note"])

    def test_weekday_after_next(self):
        self.assertEqual(first_date("Monday after next", FRI_NIGHT), "2026-10-26")
        self.assertEqual(first_date("the Monday after next", SUN_MORNING), "2026-10-26")
        self.assertEqual(first_date("Monday after next", MON), "2026-11-02")

    def test_weekday_of_next_or_this_week_uses_sunday_weeks(self):
        self.assertEqual(first_date("Tuesday next week", FRI_NIGHT), "2026-10-20")   # week starts Sun 18th
        self.assertEqual(first_date("Sunday next week", FRI_NIGHT), "2026-10-18")
        self.assertEqual(first_date("Thursday this week", FRI_NIGHT), "2026-10-15")
        self.assertEqual(first_date("Thursday this week", SUN_MORNING), "2026-10-22")

    def test_short_names_only_after_a_pointer_word(self):
        self.assertEqual(first_date("next mon", FRI_NIGHT), "2026-10-19")
        self.assertEqual(first_date("by thurs", FRI_NIGHT), "2026-10-22")
        self.assertIsNone(first_date("the sun was out and I sat down"))
        self.assertIsNone(first_date("sat"))

    def test_all_weekday_names(self):
        names = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
        for i, name in enumerate(names):
            found = date.fromisoformat(first_date(f"on {name}", SUN_MORNING))
            self.assertEqual((found.weekday() + 1) % 7, i)
            self.assertTrue(date(2026, 10, 18) < found <= date(2026, 10, 25))


class RelativeDayTests(unittest.TestCase):
    def test_today_tomorrow_yesterday_tonight(self):
        self.assertEqual(first_date("today", SUN_MORNING), "2026-10-18")
        self.assertEqual(first_date("tonight", SUN_MORNING), "2026-10-18")
        self.assertEqual(first_date("tomorrow", SUN_MORNING), "2026-10-19")
        self.assertEqual(first_date("yesterday", SUN_MORNING), "2026-10-17")
        self.assertEqual(first_date("the day after tomorrow", SUN_MORNING), "2026-10-20")

    def test_after_midnight_tonight_is_still_the_logical_day(self):
        # Sleep 00:30: at 00:10 on Sunday the day being finished is Saturday.
        self.assertEqual(first_date("tonight", AFTER_MIDNIGHT), "2026-10-17")
        self.assertEqual(first_date("today", AFTER_MIDNIGHT), "2026-10-17")
        self.assertEqual(first_date("tomorrow", AFTER_MIDNIGHT), "2026-10-18")
        self.assertEqual(first_date("yesterday", AFTER_MIDNIGHT), "2026-10-16")
        self.assertEqual(first_date("on Monday", AFTER_MIDNIGHT), "2026-10-19")
        self.assertEqual(first_date("next Sunday", AFTER_MIDNIGHT), "2026-10-18")

    def test_after_midnight_but_past_sleep_time_is_the_new_day(self):
        self.assertEqual(first_date("today", datetime(2026, 10, 18, 0, 40)), "2026-10-18")

    def test_sleep_before_midnight_rolls_over_at_midnight(self):
        s = dict(sleep_time="23:00", wake_time="07:00")
        self.assertEqual(first_date("today", AFTER_MIDNIGHT, **s), "2026-10-18")

    def test_in_n_days_and_weeks(self):
        self.assertEqual(first_date("in 3 days", FRI_NIGHT), "2026-10-19")
        self.assertEqual(first_date("in a week", FRI_NIGHT), "2026-10-23")
        self.assertEqual(first_date("in two weeks", FRI_NIGHT), "2026-10-30")
        self.assertEqual(first_date("in 1 day", FRI_NIGHT), "2026-10-17")

    def test_next_week_is_the_sunday_with_a_note(self):
        for now, expected in ((FRI_NIGHT, "2026-10-18"), (SUN_MORNING, "2026-10-25"), (SAT, "2026-10-18")):
            found = phrase("next week", now)["dates"][0]
            self.assertEqual(found["date"], expected)
            self.assertIn("start of next week", found["note"])

    def test_next_class_day_skips_friday_and_saturday(self):
        self.assertEqual(first_date("next class day", FRI_NIGHT), "2026-10-18")
        self.assertEqual(first_date("next class day", datetime(2026, 10, 15, 9, 0)), "2026-10-18")  # Thursday
        self.assertEqual(first_date("next class day", SUN_MORNING), "2026-10-19")

    def test_class_days_follow_the_setting(self):
        s = mk_settings()
        self.assertEqual([when.is_class_day(date(2026, 10, 18) + timedelta(days=i), s) for i in range(7)],
                         [True, True, True, True, True, False, False])
        s = mk_settings(class_days=[1, 3])
        self.assertTrue(when.is_class_day(date(2026, 10, 19), s))
        self.assertFalse(when.is_class_day(date(2026, 10, 20), s))


class AbsoluteDateTests(unittest.TestCase):
    def test_day_month_order(self):
        self.assertEqual(first_date("20/10"), "2026-10-20")
        self.assertEqual(first_date("5/11"), "2026-11-05")           # 5 November, not 11 May
        self.assertEqual(first_date("20/10/2026"), "2026-10-20")
        self.assertEqual(first_date("20/10/26"), "2026-10-20")

    def test_month_names_either_way_round(self):
        for text in ("20 Oct", "Oct 20", "20 October", "October 20th", "the 20th of October", "20 oct 2026"):
            self.assertEqual(first_date(text), "2026-10-20", text)
        self.assertEqual(first_date("3 Sept"), "2026-09-03")
        self.assertEqual(first_date("1 dec"), "2026-12-01")

    def test_iso_date(self):
        self.assertEqual(first_date("due 2026-11-02 please"), "2026-11-02")

    def test_the_20th_is_the_next_20th(self):
        self.assertEqual(first_date("the 20th", SUN_MORNING), "2026-10-20")
        self.assertEqual(first_date("on the 20th", datetime(2026, 10, 25, 9, 0)), "2026-11-20")
        self.assertEqual(first_date("the 18th", SUN_MORNING), "2026-10-18")          # today counts
        self.assertEqual(first_date("the 31st", datetime(2026, 11, 2, 9, 0)), "2026-12-31")   # no 31 Nov

    def test_a_date_far_in_the_past_means_next_year(self):
        self.assertEqual(first_date("5 Jan", datetime(2026, 12, 20, 9, 0)), "2027-01-05")
        self.assertEqual(first_date("5 Oct", datetime(2026, 10, 18, 9, 0)), "2026-10-05")   # last week: this year

    def test_impossible_dates_are_reported_not_guessed(self):
        out = phrase("31/2")
        self.assertEqual(out["dates"], [])
        self.assertIn("31/2", out["warnings"][0])
        self.assertEqual(phrase("13/20")["dates"], [])
        self.assertEqual(phrase("30 Feb")["dates"], [])

    def test_years_outside_the_supported_range_are_rejected(self):
        self.assertEqual(phrase("1/1/2150")["dates"], [])

    def test_several_dates_come_back_in_sentence_order(self):
        found = phrase("move it from Monday to 24 Oct")["dates"]
        self.assertEqual([d["date"] for d in found], ["2026-10-19", "2026-10-24"])

    def test_a_clock_time_is_not_a_date(self):
        out = phrase("13:00 20/10")
        self.assertEqual([d["date"] for d in out["dates"]], ["2026-10-20"])
        self.assertEqual(out["time"], "13:00")


class ClockTimeTests(unittest.TestCase):
    def test_at_1_to_7_is_the_afternoon(self):
        for hour in range(1, 8):
            self.assertEqual(time_of(f"quiz at {hour}"), f"{hour + 12}:00")

    def test_at_8_to_12_is_as_written(self):
        self.assertEqual(time_of("at 8"), "08:00")
        self.assertEqual(time_of("at 9"), "09:00")
        self.assertEqual(time_of("at 11"), "11:00")
        self.assertEqual(time_of("at 12"), "12:00")

    def test_minutes_and_am_pm(self):
        self.assertEqual(time_of("at 7:30"), "19:30")
        self.assertEqual(time_of("at 11:30"), "11:30")
        self.assertEqual(time_of("1 pm"), "13:00")
        self.assertEqual(time_of("1:30pm"), "13:30")
        self.assertEqual(time_of("9am"), "09:00")
        self.assertEqual(time_of("at 9 a.m."), "09:00")
        self.assertEqual(time_of("12 am"), "00:00")
        self.assertEqual(time_of("12pm"), "12:00")
        self.assertEqual(time_of("at 3 pm"), "15:00")
        self.assertEqual(time_of("at 8 pm"), "20:00")

    def test_24_hour_and_zero_padded(self):
        self.assertEqual(time_of("13:00"), "13:00")
        self.assertEqual(time_of("at 18:45"), "18:45")
        self.assertEqual(time_of("at 07:30"), "07:30")           # written 24-hour on purpose
        self.assertEqual(time_of("at 0:30"), "00:30")

    def test_words_and_named_times(self):
        self.assertEqual(time_of("noon"), "12:00")
        self.assertEqual(time_of("at midday"), "12:00")
        self.assertEqual(time_of("midnight"), "00:00")
        self.assertEqual(time_of("end of day"), "23:59")
        self.assertEqual(time_of("by end of the day"), "23:59")
        self.assertEqual(time_of("EOD"), "23:59")
        self.assertEqual(time_of("at one"), "13:00")
        self.assertEqual(time_of("at one o'clock"), "13:00")
        self.assertEqual(time_of("at eleven"), "11:00")

    def test_things_that_are_not_times(self):
        self.assertIsNone(time_of("SW 612 quiz 3"))
        self.assertIsNone(time_of("in 3 days"))
        self.assertIsNone(time_of("20/10"))
        self.assertIsNone(time_of("at seventy"))
        out = phrase("at 25")
        self.assertIsNone(out["time"])
        self.assertIn("at 25", out["warnings"][0])
        self.assertIsNone(time_of("at 7:75"))

    def test_date_and_time_together(self):
        out = phrase("SW 612 quiz next Monday at 1")
        self.assertEqual((out["dates"][0]["date"], out["time"]), ("2026-10-19", "13:00"))
        out = phrase("Oct 20 at 9")
        self.assertEqual((out["dates"][0]["date"], out["time"]), ("2026-10-20", "09:00"))
        out = phrase("by end of day tomorrow")
        self.assertEqual((out["dates"][0]["date"], out["time"]), ("2026-10-17", "23:59"))

    def test_the_first_of_several_times_wins_with_a_warning(self):
        out = phrase("from 9 am to 11 am")
        self.assertEqual(out["time"], "09:00")
        self.assertTrue(out["warnings"])

    def test_resolve_helpers(self):
        s = mk_settings()
        self.assertEqual(when.resolve_date("next Monday", FRI_NIGHT, s), date(2026, 10, 19))
        self.assertIsNone(when.resolve_date("whenever", FRI_NIGHT, s))
        self.assertEqual(when.resolve_time("at 1", FRI_NIGHT, s), "13:00")
        self.assertIsNone(when.resolve_time("soon", FRI_NIGHT, s))


class PrayerPhraseTests(unittest.TestCase):
    def test_phrases_become_references(self):
        cases = {"after Isha": "after_isha", "before Maghrib": "before_maghrib", "at Asr": "at_asr",
                 "before fajr": "before_fajr", "after Dhuhr": "after_dhuhr", "after the Isha prayer": "after_isha",
                 "after zuhr": "after_dhuhr", "around maghrib": "at_maghrib", "after esha": "after_isha"}
        for text, ref in cases.items():
            self.assertEqual(phrase(f"meet {text}")["time_ref"], ref, text)

    def test_jumuah_spellings_are_dhuhr_on_a_friday(self):
        for text in ("after Jumu'ah", "after jumuah", "after Jumu\u2019ah", "after Friday prayer",
                     "after the jumuah prayer", "before jummah"):
            out = phrase(text, SUN_MORNING)
            self.assertTrue(out["time_ref"].endswith("_dhuhr"), text)
            self.assertTrue(out["jumuah"], text)
            self.assertEqual(out["dates"][0]["date"], "2026-10-23", text)        # the coming Friday

    def test_jumuah_with_a_non_friday_date_warns(self):
        out = phrase("Monday after Jumu'ah", FRI_NIGHT)
        self.assertEqual(out["dates"][0]["date"], "2026-10-19")
        self.assertTrue(any("Friday" in w for w in out["warnings"]))

    def test_prayer_with_a_date_and_no_clock_time(self):
        out = phrase("quiz tomorrow after Isha")
        self.assertEqual((out["dates"][0]["date"], out["time"], out["time_ref"]),
                         ("2026-10-17", None, "after_isha"))

    def test_prayer_words_without_a_pointer_are_ignored(self):
        self.assertIsNone(phrase("asr and isha are prayers")["time_ref"])


def adhan(day, name):
    return riyadh_times(day)[name]


class PrayerTimeTests(unittest.TestCase):
    FRIDAY = date(2026, 10, 16)
    THURSDAY = date(2026, 10, 15)

    def resolve(self, ref, day, purpose="event", **settings):
        return when.resolve_time_ref(ref, day, mk_settings(**settings), purpose)

    def test_after_is_the_end_of_the_prayer_block(self):
        got = self.resolve("after_isha", self.THURSDAY)
        self.assertEqual(got["time"], (adhan(self.THURSDAY, "Isha") + timedelta(minutes=30)).strftime("%H:%M"))
        got = self.resolve("after_asr", self.THURSDAY, prayer_block_min=45)
        self.assertEqual(got["time"], (adhan(self.THURSDAY, "Asr") + timedelta(minutes=45)).strftime("%H:%M"))

    def test_the_block_matches_the_engines_own_blocks(self):
        s = mk_settings(prayer_blocks=True)
        for block in engine.prayer_blocks(self.THURSDAY, s):
            ref = "after_" + block["name"].lower()
            self.assertEqual(self.resolve(ref, self.THURSDAY, prayer_blocks=True)["time"], block["end"][11:16])

    def test_before_leaves_the_buffer_for_events_and_none_for_deadlines(self):
        a = adhan(self.THURSDAY, "Maghrib")
        self.assertEqual(self.resolve("before_maghrib", self.THURSDAY)["time"],
                         (a - timedelta(minutes=15)).strftime("%H:%M"))
        self.assertEqual(self.resolve("before_maghrib", self.THURSDAY, buffer_min=30)["time"],
                         (a - timedelta(minutes=30)).strftime("%H:%M"))
        self.assertEqual(self.resolve("before_maghrib", self.THURSDAY, "deadline")["time"], a.strftime("%H:%M"))

    def test_at_is_the_adhan(self):
        self.assertEqual(self.resolve("at_fajr", self.THURSDAY)["time"], adhan(self.THURSDAY, "Fajr").strftime("%H:%M"))
        self.assertEqual(self.resolve("at_fajr", self.THURSDAY, "deadline")["time"],
                         adhan(self.THURSDAY, "Fajr").strftime("%H:%M"))

    def test_after_jumuah_on_a_friday_is_a_full_hour(self):
        got = self.resolve("after_dhuhr", self.FRIDAY)
        self.assertEqual(got["prayer"], "Jumu'ah")
        self.assertEqual(got["time"], (adhan(self.FRIDAY, "Dhuhr") + timedelta(minutes=60)).strftime("%H:%M"))
        # A longer block setting wins over the one-hour minimum.
        got = self.resolve("after_dhuhr", self.FRIDAY, prayer_block_min=80)
        self.assertEqual(got["time"], (adhan(self.FRIDAY, "Dhuhr") + timedelta(minutes=80)).strftime("%H:%M"))
        self.assertIn("Jumu'ah", got["label"])

    def test_after_dhuhr_on_another_day_is_the_normal_block(self):
        got = self.resolve("after_dhuhr", self.THURSDAY)
        self.assertEqual(got["prayer"], "Dhuhr")
        self.assertEqual(got["time"], (adhan(self.THURSDAY, "Dhuhr") + timedelta(minutes=30)).strftime("%H:%M"))

    def test_works_with_prayer_blocks_off_and_on_and_with_auto_off(self):
        results = {self.resolve("after_isha", self.THURSDAY, prayer_blocks=on, prayer_auto=auto)["time"]
                   for on in (True, False) for auto in (True, False)}
        self.assertEqual(len(results), 1)

    def test_ramadan_isha_is_two_hours_after_maghrib(self):
        day = date(2027, 2, 15)
        while not prayer.is_ramadan(day):
            day += timedelta(days=1)
        times = riyadh_times(day)
        self.assertEqual(times["Isha"] - times["Maghrib"], timedelta(minutes=120))
        got = self.resolve("after_isha", day)
        self.assertEqual(got["time"], (times["Isha"] + timedelta(minutes=30)).strftime("%H:%M"))
        normal = riyadh_times(self.THURSDAY)
        self.assertEqual(normal["Isha"] - normal["Maghrib"], timedelta(minutes=90))

    def test_label_shows_both_times(self):
        got = self.resolve("after_isha", self.FRIDAY)
        isha = adhan(self.FRIDAY, "Isha")
        self.assertEqual(got["label"], f"after Isha = {got['time']} (Isha {isha:%H:%M} on Fri 16 Oct)")
        self.assertEqual(got["adhan"], isha.strftime("%H:%M"))

    def test_bad_reference_is_a_value_error(self):
        for bad in ("after_sunrise", "soon", None, 5, "after"):
            with self.assertRaises(ValueError):
                self.resolve(bad, self.FRIDAY)

    def test_every_reference_resolves(self):
        for ref in when.TIME_REFS:
            self.assertRegex(self.resolve(ref, self.FRIDAY)["time"], r"^\d\d:\d\d$")


class ReconcileTests(unittest.TestCase):
    def reconcile(self, said, model_date, now=FRI_NIGHT):
        return when.reconcile(said, model_date, now, mk_settings())

    def test_resolver_overrides_a_wrong_model_date(self):
        out = self.reconcile("SW 612 quiz next Monday at 1", "2026-10-20")
        self.assertEqual(out["date"], "2026-10-19")
        self.assertTrue(out["changed"])
        self.assertEqual(out["note"], '"next Monday" = Mon 19 Oct (the model said Tue 20 Oct).')

    def test_agreeing_dates_pass_with_a_plain_note(self):
        out = self.reconcile("quiz next Monday", "2026-10-19")
        self.assertFalse(out["changed"])
        self.assertEqual(out["note"], '"next Monday" = Mon 19 Oct')

    def test_no_or_several_date_phrases_leave_the_model_alone(self):
        for said in ("write the report", "move it from Monday to Wednesday"):
            out = self.reconcile(said, "2026-10-22")
            self.assertEqual((out["date"], out["changed"], out["note"]), ("2026-10-22", False, None))

    def test_model_gave_no_date(self):
        out = self.reconcile("quiz tomorrow", None)
        self.assertEqual(out["date"], "2026-10-17")
        self.assertIn("no date", out["note"])


class FormattingTests(unittest.TestCase):
    def test_english_names_whatever_the_locale(self):
        self.assertEqual(when.fmt_day(date(2026, 10, 19)), "Mon 19 Oct")
        self.assertEqual(when.fmt_day(date(2026, 12, 1)), "Tue 1 Dec")
        self.assertEqual(when.fmt_when(datetime(2026, 10, 19, 13, 5)), "Mon 19 Oct 13:05")

    def test_today_of_uses_the_logical_day(self):
        self.assertEqual(when.today_of(AFTER_MIDNIGHT, mk_settings()), date(2026, 10, 17))
        self.assertEqual(when.today_of(SUN_MORNING, mk_settings()), date(2026, 10, 18))


if __name__ == "__main__":
    unittest.main()
