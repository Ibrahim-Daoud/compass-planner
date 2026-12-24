"""Riyadh prayer times (Umm al-Qura) and how they shape free time."""

import unittest
from datetime import date, datetime, time

from app import engine, prayer
from tests.support import mk_data, mk_settings, mk_task, riyadh_times
from tests.test_api import ApiCase

# Published Umm al-Qura times for Riyadh (api.aladhan.com, method 4), fetched 16 Oct 2026.
REFERENCE = {
    date(2026, 10, 16): ("04:33", "05:52", "11:39", "14:58", "17:26", "18:56"),
    date(2026, 12, 17): ("05:07", "06:31", "11:49", "14:48", "17:08", "18:38"),
    date(2027, 2, 20): ("05:05", "06:24", "12:07", "15:23", "17:50", "19:50"),   # Ramadan: Isha +120
    date(2027, 6, 21): ("03:33", "05:05", "11:55", "15:16", "18:45", "20:15"),
}


def minutes(hm: str) -> int:
    return int(hm[:2]) * 60 + int(hm[3:])


class PrayerTimeTests(unittest.TestCase):
    def test_matches_published_times_within_two_minutes(self):
        for day, expected in REFERENCE.items():
            got = riyadh_times(day)
            for name, hm in zip(prayer.NAMES, expected):
                diff = abs(minutes(got[name].strftime("%H:%M")) - minutes(hm))
                self.assertLessEqual(diff, 2, f"{day} {name}: {got[name]:%H:%M} vs {hm}")

    def test_isha_is_90_minutes_after_maghrib_and_120_in_ramadan(self):
        normal = riyadh_times(date(2026, 10, 16))
        ramadan = riyadh_times(date(2027, 2, 20))
        self.assertEqual((normal["Isha"] - normal["Maghrib"]).seconds // 60, 90)
        self.assertEqual((ramadan["Isha"] - ramadan["Maghrib"]).seconds // 60, 120)

    def test_hijri_month(self):
        self.assertEqual(prayer.hijri(date(2026, 10, 16))[:2], (1448, 5))
        self.assertTrue(prayer.is_ramadan(date(2027, 2, 20)))
        self.assertFalse(prayer.is_ramadan(date(2027, 4, 1)))


class PrayerBlockTests(unittest.TestCase):
    def test_off_by_default(self):
        self.assertEqual(engine.prayer_blocks(date(2026, 10, 18), mk_settings()), [])

    def test_five_blocks_of_the_set_length(self):
        blocks = engine.prayer_blocks(date(2026, 10, 18), mk_settings(prayer_blocks=True))
        self.assertEqual([b["name"] for b in blocks], ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"])
        for b in blocks:
            self.assertEqual((datetime.fromisoformat(b["end"]) - datetime.fromisoformat(b["start"])).seconds, 1800)
        longer = engine.prayer_blocks(date(2026, 10, 18), mk_settings(prayer_blocks=True, prayer_block_min=45))
        self.assertEqual((datetime.fromisoformat(longer[1]["end"]) - datetime.fromisoformat(longer[1]["start"])).seconds, 2700)

    def test_friday_dhuhr_is_jumuah_for_an_hour(self):
        blocks = engine.prayer_blocks(date(2026, 10, 16), mk_settings(prayer_blocks=True))
        jumuah = next(b for b in blocks if b["name"] == "Jumu'ah")
        self.assertEqual((jumuah["start"], jumuah["end"]), ("2026-10-16T11:39", "2026-10-16T12:39"))

    def test_hand_entered_extras_are_kept(self):
        extra = [{"name": "Duha", "start": "07:30", "end": "07:45"}]
        blocks = engine.prayer_blocks(date(2026, 10, 18), mk_settings(prayer_blocks=True, prayer_times=extra))
        self.assertIn("Duha", [b["name"] for b in blocks])
        only = engine.prayer_blocks(date(2026, 10, 18),
                                    mk_settings(prayer_blocks=True, prayer_auto=False, prayer_times=extra))
        self.assertEqual([b["name"] for b in only], ["Duha"])

    def test_free_time_skips_prayers_without_extra_buffer(self):
        s = mk_settings(prayer_blocks=True, meals=[])
        slots = engine.free_slots(date(2026, 10, 18), [], s)
        adhan = riyadh_times(date(2026, 10, 18))
        dhuhr = adhan["Dhuhr"]
        self.assertEqual(slots[0][1], dhuhr)                                  # no buffer before
        self.assertEqual((slots[1][0] - dhuhr).seconds, 1800)                 # none after either
        self.assertEqual(slots[-1][0], adhan["Isha"] + (slots[1][0] - dhuhr))     # after Isha
        self.assertEqual(slots[-1][1].strftime("%H:%M"), "00:30")
        self.assertEqual(len(slots), 5)

    def test_blocks_are_never_placed_over_a_prayer(self):
        data = mk_data(settings=mk_settings(prayer_blocks=True, meals=[]),
                       tasks=[mk_task(i, estimate_min=150) for i in range(1, 4)])
        out = engine.suggest_day(date(2026, 10, 18), datetime(2026, 10, 18, 8, 0), data)
        self.assertEqual([p["name"] for p in out["prayers"]], ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"])
        for b in out["blocks"]:
            for p in out["prayers"]:
                self.assertFalse(b["start"] < p["end"] and p["start"] < b["end"], (b, p))


class PrayerApiTests(ApiCase):
    def test_empty_when_off_then_daily_list(self):
        self.assertEqual(self.ok(self.get("/api/prayers?from=2026-10-18&to=2026-10-19")), [])
        self.ok(self.patch("/api/settings", {"prayer_blocks": True, "prayer_block_min": 30}))
        try:
            rows = self.ok(self.get("/api/prayers?from=2026-10-18&to=2026-10-19"))
            self.assertEqual(len(rows), 10)
            self.assertEqual(rows[0]["date"], "2026-10-18")
            self.assertEqual(rows[0]["name"], "Fajr")
            self.rejects(self.get("/api/prayers?from=2026-10-18&to=2027-01-30"), 400, "62 days")
            self.rejects(self.patch("/api/settings", {"prayer_block_min": 5}), 400)
        finally:
            self.ok(self.patch("/api/settings", {"prayer_blocks": False}))


# --- location, method, Asr and zone ---------------------------------------------------------

LONDON = (51.5074, -0.1278)
NEW_YORK = (40.7128, -74.0060)


class LocationAndMethodTests(unittest.TestCase):
    def test_default_location_is_none(self):
        import copy
        from app import db as _db
        fresh = copy.deepcopy(engine.DEFAULT_SETTINGS)
        fresh.update({"prayer_city": "", "prayer_lat": None, "prayer_lon": None, "prayer_blocks": True})
        self.assertIsNone(engine.prayer_location(fresh))
        self.assertEqual(engine.prayer_blocks(date(2026, 10, 18), fresh), [])     # no location: nothing invented
        manual = {**fresh, "prayer_times": [{"name": "Zuhr", "start": "13:00", "end": "13:20"}]}
        self.assertEqual(engine.prayer_blocks(date(2026, 10, 18), manual)[0]["name"], "Zuhr")   # hand-entered still work
        self.assertIsNone(_db.SETTING_VALIDATORS["prayer_lat"](""))

    def test_methods_change_fajr_and_isha(self):
        day = date(2026, 11, 18)
        mwl = prayer.times_for(day, LONDON, "mwl")
        isna = prayer.times_for(day, LONDON, "isna")
        egypt = prayer.times_for(day, LONDON, "egypt")
        self.assertGreater(isna["Fajr"], mwl["Fajr"])          # 15 degrees: later Fajr, earlier Isha
        self.assertLess(isna["Isha"], mwl["Isha"])
        self.assertLess(egypt["Fajr"], mwl["Fajr"])
        self.assertEqual(isna["Dhuhr"], mwl["Dhuhr"])
        self.assertEqual(isna["Maghrib"], mwl["Maghrib"])

    def test_mwl_angles(self):
        t = prayer.times_for(date(2026, 3, 20), (21.4225, 39.8262), "mwl")      # near the equinox, Mecca
        self.assertAlmostEqual((t["Sunrise"] - t["Fajr"]).seconds / 60, 74, delta=3)    # (18 - 0.83) degrees at 15 degrees/hour, slanted by latitude
        self.assertAlmostEqual((t["Isha"] - t["Maghrib"]).seconds / 60, 70, delta=3)    # (17 - 0.83) degrees

    def test_hanafi_asr_is_later(self):
        day = date(2026, 6, 21)
        std = prayer.times_for(day, NEW_YORK, "isna", "standard")["Asr"]
        han = prayer.times_for(day, NEW_YORK, "isna", "hanafi")["Asr"]
        self.assertGreater((han - std).seconds / 60, 45)
        self.assertEqual(prayer.times_for(day, NEW_YORK, "isna")["Asr"], std)

    def test_umm_al_qura_isha_follows_maghrib_anywhere(self):
        t = prayer.times_for(date(2026, 10, 16), LONDON, "umm_al_qura")
        self.assertEqual((t["Isha"] - t["Maghrib"]).seconds // 60, 90)

    def test_utc_offset_comes_from_the_zone_on_that_date(self):
        from app import localtime as lt
        from tests.support import us_eastern
        with lt.pinned(us_eastern()):
            winter = prayer.times_for(date(2026, 1, 15), NEW_YORK, "isna")["Dhuhr"]
            summer = prayer.times_for(date(2026, 7, 15), NEW_YORK, "isna")["Dhuhr"]
            self.assertEqual(prayer.utc_offset_hours(date(2026, 1, 15)), -5)
            self.assertEqual(prayer.utc_offset_hours(date(2026, 7, 15)), -4)
        # Solar noon in New York: ~12:00-12:10 in winter (EST), ~13:00 in summer (EDT) by the wall clock.
        self.assertTrue(time(11, 55) <= winter.time() <= time(12, 15), winter)
        self.assertTrue(time(12, 55) <= summer.time() <= time(13, 15), summer)

    def test_high_latitude_summer_is_limited_to_the_night_share(self):
        from app import localtime as lt
        with lt.pinned(lt.FixedZone(0)):
            t = prayer.times_for(date(2026, 6, 21), LONDON, "mwl")     # the sun never reaches 18 degrees below
        self.assertLess(t["Fajr"], t["Sunrise"])
        self.assertLess(t["Maghrib"], t["Isha"])
        self.assertGreater(t["Fajr"], datetime(2026, 6, 21, 0, 0))
        self.assertLess((t["Sunrise"] - t["Fajr"]).seconds / 3600, 3)

    def test_polar_day_raises_a_clear_error(self):
        with self.assertRaises(ValueError):
            prayer.times_for(date(2026, 6, 21), (78.2, 15.6), "mwl")      # Longyearbyen, midnight sun

    def test_known_london_values(self):
        from app import localtime as lt
        with lt.pinned(lt.FixedZone(0)):
            t = prayer.times_for(date(2026, 11, 18), LONDON, "mwl")
        self.assertTrue(time(7, 20) <= t["Sunrise"].time() <= time(7, 28), t["Sunrise"])
        self.assertTrue(time(16, 4) <= t["Maghrib"].time() <= time(16, 12), t["Maghrib"])
        self.assertTrue(time(11, 42) <= t["Dhuhr"].time() <= time(11, 50), t["Dhuhr"])

    def test_cities(self):
        names = {c["name"] for c in prayer.cities()}
        for wanted in ("Riyadh", "Jeddah", "Mecca", "Medina", "Dubai", "Doha", "Kuwait City", "Cairo", "Istanbul", "Karachi",
                       "Lahore", "Dhaka", "Jakarta", "Kuala Lumpur", "London", "Paris", "Berlin", "New York", "Toronto",
                       "Chicago", "Los Angeles", "Sydney"):
            self.assertIn(wanted, names)
        self.assertGreaterEqual(len(names), 40)
        for c in prayer.cities():
            self.assertIn(c["method"], prayer.METHODS)
            self.assertTrue(-90 <= c["lat"] <= 90 and -180 <= c["lon"] <= 180)
        self.assertEqual(prayer.find_city("riyadh")["method"], "umm_al_qura")


class PrayerSettingsApiTests(ApiCase):
    def test_validators(self):
        for bad in ({"prayer_lat": 91}, {"prayer_lat": "north"}, {"prayer_lon": -181}, {"prayer_method": "moon"},
                    {"prayer_asr": "other"}, {"prayer_city": 5}):
            self.rejects(self.patch("/api/settings", bad), 400)
        s = self.ok(self.patch("/api/settings", {"prayer_city": "London", "prayer_lat": 51.5, "prayer_lon": -0.12,
                                                 "prayer_method": "mwl", "prayer_asr": "hanafi"}))
        self.assertEqual((s["prayer_city"], s["prayer_lat"], s["prayer_asr"]), ("London", 51.5, "hanafi"))
        s = self.ok(self.patch("/api/settings", {"prayer_lat": None, "prayer_lon": None}))
        self.assertIsNone(s["prayer_lat"])

    def test_preview_and_options(self):
        got = self.ok(self.get("/api/prayer/preview?lat=24.7136&lon=46.6753&method=umm_al_qura&date=2026-10-16"))
        self.assertEqual([t["name"] for t in got["times"]], list(prayer.NAMES))
        self.assertEqual({t["name"]: t["time"] for t in got["times"]}["Fajr"], "04:33")
        self.assertEqual(got["zone"]["offset"], "UTC+03:00")
        london = self.ok(self.get("/api/prayer/preview?lat=51.5074&lon=-0.1278&method=mwl&asr=hanafi&date=2026-11-18"))
        self.assertEqual(london["asr"], "hanafi")
        self.rejects(self.get("/api/prayer/preview?lat=95&lon=0"), 400)
        self.rejects(self.get("/api/prayer/preview?lat=1&lon=1&method=nope"), 400)
        self.rejects(self.get("/api/prayer/preview?lat=78.2&lon=15.6&date=2026-06-21"), 400, "sunrise")
        opts = self.ok(self.get("/api/prayer/options"))
        self.assertEqual(opts["zone"]["offset"], "UTC+03:00")
        self.assertIn("umm_al_qura", [m["id"] for m in opts["methods"]])
        self.assertGreaterEqual(len(opts["cities"]), 40)

    def test_preview_falls_back_to_saved_settings(self):
        got = self.ok(self.get("/api/prayer/preview?date=2026-10-16"))     # the test default location is Riyadh
        self.assertEqual({t["name"]: t["time"] for t in got["times"]}["Maghrib"], "17:26")


if __name__ == "__main__":
    unittest.main()
