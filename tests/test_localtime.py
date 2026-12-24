"""The local-zone helper: pinned zones, daylight saving, calendar files, Moodle stamps."""

import unittest
from datetime import datetime, timedelta, timezone

from app import icsio, localtime as lt, moodlesync, recurrence as rc
from tests.support import us_eastern


class FixedZoneTests(unittest.TestCase):
    def test_default_pin_is_utc_plus_3(self):
        self.assertEqual(lt.utc_offset_at_local(datetime(2026, 7, 1)), timedelta(hours=3))

    def test_round_trip_and_timestamps(self):
        wall = datetime(2026, 10, 20, 10, 0)
        self.assertEqual(lt.to_utc(wall), datetime(2026, 10, 20, 7, 0))
        self.assertEqual(lt.from_utc(datetime(2026, 10, 20, 7, 0)), wall)
        stamp = lt.to_timestamp(wall)
        self.assertEqual(stamp, datetime(2026, 10, 20, 7, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(lt.from_timestamp(stamp), wall)

    def test_now_is_naive_and_follows_the_zone(self):
        with lt.pinned(lt.FixedZone(-8)):
            west = lt.now()
        with lt.pinned(lt.FixedZone(9)):
            east = lt.now()
        self.assertIsNone(west.tzinfo)
        self.assertAlmostEqual((east - west).total_seconds(), 17 * 3600, delta=120)

    def test_zone_description(self):
        self.assertEqual(lt.zone_description()["offset"], "UTC+03:00")
        with lt.pinned(lt.FixedZone(timedelta(hours=5, minutes=30), "India Standard Time")):
            self.assertEqual(lt.zone_description()["label"], "UTC+05:30 (India Standard Time)")

    def test_system_zone_is_consistent(self):
        zone = lt.SystemZone()
        with lt.pinned(zone):
            wall = datetime(2026, 7, 1, 12, 0)
            self.assertEqual(lt.from_utc(lt.to_utc(wall)), wall)
            self.assertEqual(lt.from_timestamp(lt.to_timestamp(wall)), wall)


class DstZoneTests(unittest.TestCase):
    def test_offset_changes_across_the_switch(self):
        with lt.pinned(us_eastern()):
            self.assertEqual(lt.utc_offset_at_local(datetime(2026, 1, 15, 12)), timedelta(hours=-5))
            self.assertEqual(lt.utc_offset_at_local(datetime(2026, 7, 15, 12)), timedelta(hours=-4))
            self.assertEqual(lt.offset_label(datetime(2026, 7, 15, 12)), "UTC-04:00")

    def test_timestamps_use_the_offset_of_that_date(self):
        with lt.pinned(us_eastern()):
            self.assertEqual(lt.from_timestamp(datetime(2026, 1, 15, 17, tzinfo=timezone.utc).timestamp()),
                             datetime(2026, 1, 15, 12))
            self.assertEqual(lt.from_timestamp(datetime(2026, 7, 15, 16, tzinfo=timezone.utc).timestamp()),
                             datetime(2026, 7, 15, 12))
            self.assertEqual(moodlesync.local_dt(datetime(2026, 7, 15, 16, tzinfo=timezone.utc).timestamp()),
                             "2026-07-15T12:00")

    def test_tzinfo_object_follows_the_zone(self):
        with lt.pinned(us_eastern()):
            summer = datetime(2026, 7, 15, 16, tzinfo=timezone.utc).astimezone(rc.LOCAL_TZ)
            self.assertEqual(summer.replace(tzinfo=None), datetime(2026, 7, 15, 12))
            self.assertEqual(datetime(2026, 1, 15, 12).replace(tzinfo=rc.LOCAL_TZ).timestamp(),
                             datetime(2026, 1, 15, 17, tzinfo=timezone.utc).timestamp())

    def test_parse_dt_converts_offsets_to_local(self):
        with lt.pinned(us_eastern()):
            self.assertEqual(rc.parse_dt("2026-07-15T16:00:00+00:00"), datetime(2026, 7, 15, 12))
            self.assertEqual(rc.parse_dt("2026-01-15T17:00:00+00:00"), datetime(2026, 1, 15, 12))

    def test_ics_export_and_import_in_summer_and_winter(self):
        with lt.pinned(us_eastern()):
            self.assertEqual(icsio._utc(datetime(2026, 7, 15, 12)), "20260715T160000Z")
            self.assertEqual(icsio._utc(datetime(2026, 1, 15, 12)), "20260115T170000Z")
            self.assertEqual(icsio._parse_time("20260715T160000Z", {})[0], datetime(2026, 7, 15, 12))
            self.assertEqual(icsio._parse_time("20260115T170000Z", {})[0], datetime(2026, 1, 15, 12))

    def test_now_local_uses_the_pinned_zone(self):
        with lt.pinned(us_eastern()):
            self.assertIsNone(rc.now_local().tzinfo)


if __name__ == "__main__":
    unittest.main()
