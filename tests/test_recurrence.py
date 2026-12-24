import unittest
from datetime import date, datetime

from app import recurrence as rc
from tests.support import mk_event


class DateHelperTests(unittest.TestCase):
    def test_day_of_week_is_sunday_zero(self):
        self.assertEqual(rc.dow(date(2026, 10, 18)), 0)   # Sunday
        self.assertEqual(rc.dow(date(2026, 10, 19)), 1)   # Monday
        self.assertEqual(rc.dow(date(2026, 10, 22)), 4)   # Thursday
        self.assertEqual(rc.dow(date(2026, 10, 24)), 6)   # Saturday

    def test_week_start_is_sunday(self):
        self.assertEqual(rc.week_start(date(2026, 10, 24)), date(2026, 10, 18))
        self.assertEqual(rc.week_start(date(2026, 10, 18)), date(2026, 10, 18))
        self.assertEqual(rc.week_start(datetime(2026, 10, 17, 23, 0)), date(2026, 10, 11))

    def test_next_dow(self):
        sun = date(2026, 10, 18)
        self.assertEqual(rc.next_dow_on_or_after(sun, 0), sun)
        self.assertEqual(rc.next_dow_after(sun, 0), date(2026, 10, 25))
        self.assertEqual(rc.next_dow_on_or_after(sun, 4), date(2026, 10, 22))

    def test_parse_and_format(self):
        self.assertEqual(rc.parse_dt("2026-10-18T09:05"), datetime(2026, 10, 18, 9, 5))
        self.assertEqual(rc.parse_dt("2026-10-18"), datetime(2026, 10, 18, 0, 0))
        self.assertEqual(rc.parse_dt("2026-10-18 09:05:33"), datetime(2026, 10, 18, 9, 5, 33))
        self.assertEqual(rc.fmt_dt(datetime(2026, 10, 18, 9, 5)), "2026-10-18T09:05")
        with self.assertRaises(ValueError):
            rc.parse_date("18/10/2026")
        with self.assertRaises(ValueError):
            rc.parse_hm("8:00")


class ExpandEventsTests(unittest.TestCase):
    def weekly(self, **kw):
        base = dict(start="2026-10-18T10:00", end="2026-10-18T11:30", recurrence="weekly",
                    days_of_week=[0, 2], kind="lecture")
        base.update(kw)
        return mk_event(1, **base)

    def dates(self, occs):
        return [o["date"] for o in occs]

    def test_weekly_days_of_week(self):
        occs = rc.expand_events([self.weekly()], date(2026, 10, 18), date(2026, 10, 31))
        self.assertEqual(self.dates(occs),
                         ["2026-10-18", "2026-10-20", "2026-10-25", "2026-10-27"])
        self.assertTrue(all(o["start"].endswith("T10:00") and o["end"].endswith("T11:30") for o in occs))
        self.assertEqual(occs[0]["key"], "event:1:2026-10-18")
        self.assertEqual(occs[0]["event_id"], 1)

    def test_series_does_not_start_before_the_event(self):
        occs = rc.expand_events([self.weekly(start="2026-10-21T10:00", end="2026-10-21T11:00")],
                                date(2026, 10, 11), date(2026, 10, 31))
        # starts on a Wednesday, so the first Sunday/Tuesday on or after it is the 25th
        self.assertEqual(self.dates(occs), ["2026-10-25", "2026-10-27"])

    def test_term_end_limits_the_series(self):
        occs = rc.expand_events([self.weekly()], date(2026, 10, 18), date(2026, 12, 31),
                                term_end="2026-10-27")
        self.assertEqual(self.dates(occs)[-1], "2026-10-27")
        self.assertNotIn("2026-11-01", self.dates(occs))

    def test_repeat_until_overrides_term_end(self):
        ev = self.weekly(repeat_until="2026-10-20")
        occs = rc.expand_events([ev], date(2026, 10, 18), date(2026, 12, 31), term_end="2026-12-17")
        self.assertEqual(self.dates(occs), ["2026-10-18", "2026-10-20"])

    def test_repeat_until_is_inclusive_and_term_end_inclusive(self):
        occs = rc.expand_events([self.weekly(days_of_week=[2])], date(2026, 10, 18),
                                date(2026, 12, 31), term_end="2026-10-27")
        self.assertEqual(self.dates(occs), ["2026-10-20", "2026-10-27"])

    def test_no_cap_means_range_end(self):
        occs = rc.expand_events([self.weekly(days_of_week=[0])], date(2026, 10, 18), date(2026, 11, 8))
        self.assertEqual(len(occs), 4)

    def test_empty_days_yields_nothing(self):
        self.assertEqual(rc.expand_events([self.weekly(days_of_week=[])],
                                          date(2026, 10, 18), date(2026, 10, 31)), [])

    def test_one_off_event_in_and_out_of_range(self):
        ev = mk_event(2)    # Sun 18 Oct 10:00-11:00
        self.assertEqual(len(rc.expand_events([ev], date(2026, 10, 18), date(2026, 10, 18))), 1)
        self.assertEqual(rc.expand_events([ev], date(2026, 10, 19), date(2026, 10, 25)), [])
        self.assertFalse(rc.expand_events([ev], date(2026, 10, 18), date(2026, 10, 18))[0]["recurring"])

    def test_event_ending_exactly_at_midnight_is_not_in_the_next_day(self):
        ev = mk_event(3, start="2026-10-18T22:00", end="2026-10-19T00:00")
        self.assertEqual(rc.expand_events([ev], date(2026, 10, 19), date(2026, 10, 19)), [])

    def test_multi_day_event_overlaps_each_day(self):
        ev = mk_event(4, start="2026-10-18T00:00", end="2026-10-20T23:59", all_day=1)
        for d in (18, 19, 20):
            self.assertEqual(len(rc.expand_events([ev], date(2026, 10, d), date(2026, 10, d))), 1)

    def test_weekly_event_crossing_midnight_shows_on_the_next_day(self):
        ev = self.weekly(start="2026-10-18T23:00", end="2026-10-19T01:00", days_of_week=[0])
        occs = rc.expand_events([ev], date(2026, 10, 19), date(2026, 10, 19))
        self.assertEqual(self.dates(occs), ["2026-10-18"])      # the Sunday occurrence spills over

    def test_results_sorted_by_start(self):
        a = mk_event(5, start="2026-10-18T12:00", end="2026-10-18T13:00")
        b = mk_event(6, start="2026-10-18T09:00", end="2026-10-18T10:00")
        self.assertEqual([o["event_id"] for o in rc.expand_events([a, b], date(2026, 10, 18), date(2026, 10, 18))],
                         [6, 5])


if __name__ == "__main__":
    unittest.main()
