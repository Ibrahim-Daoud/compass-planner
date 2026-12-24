"""Daily prayer times for any location, computed locally (no network).

The sun position follows the usual low-precision formulas (as in praytimes.org); results
agree with published times to within a couple of minutes, which is plenty for 30-minute
blocks. A calculation method sets the Fajr and Isha angles (Umm al-Qura: Fajr 18.5 degrees,
Isha 90 minutes after Maghrib, 120 in Ramadan), and Asr uses the standard (shadow = 1) or
the Hanafi (shadow = 2) rule. The UTC offset comes from the computer's time zone for the
date asked for (daylight saving included), see ``app/localtime.py``. Ramadan is found with
the tabular Islamic calendar, which can be a day off at the edges.

Where the sky never gets dark enough (northern summers) Fajr and Isha are limited to the
angle-based share of the night, as most prayer apps do.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

from app import localtime

#: method id -> (label, Fajr angle, Isha angle or None, Isha minutes after Maghrib or None, Maghrib angle or None)
METHODS = {
    "umm_al_qura": ("Umm al-Qura (Makkah)", 18.5, None, 90, None),
    "mwl": ("Muslim World League", 18.0, 17.0, None, None),
    "isna": ("ISNA (North America)", 15.0, 15.0, None, None),
    "egypt": ("Egyptian General Authority", 19.5, 17.5, None, None),
    "karachi": ("University of Islamic Sciences, Karachi", 18.0, 18.0, None, None),
    "tehran": ("Institute of Geophysics, Tehran", 17.7, 14.0, None, 4.5),
    "jafari": ("Shia Ithna-Ashari (Jafari)", 16.0, 14.0, None, 4.0),
}
DEFAULT_METHOD = "mwl"
ASR_RULES = {"standard": ("Standard (Shafi'i, Maliki, Hanbali)", 1), "hanafi": ("Hanafi", 2)}
DEFAULT_ASR = "standard"

SUNSET_ANGLE = 0.833
ISHA_AFTER_MAGHRIB_RAMADAN = 120
NAMES = ("Fajr", "Sunrise", "Dhuhr", "Asr", "Maghrib", "Isha")
PRAYERS = ("Fajr", "Dhuhr", "Asr", "Maghrib", "Isha")      # Sunrise is not a prayer

#: (city, country, latitude, longitude, default method). A starting point, not a complete atlas:
#: anyone else enters their own latitude and longitude ("Custom").
CITIES = (
    ("Riyadh", "Saudi Arabia", 24.7136, 46.6753, "umm_al_qura"),
    ("Jeddah", "Saudi Arabia", 21.4858, 39.1925, "umm_al_qura"),
    ("Mecca", "Saudi Arabia", 21.3891, 39.8579, "umm_al_qura"),
    ("Medina", "Saudi Arabia", 24.5247, 39.5692, "umm_al_qura"),
    ("Dammam", "Saudi Arabia", 26.4207, 50.0888, "umm_al_qura"),
    ("Dubai", "United Arab Emirates", 25.2048, 55.2708, "mwl"),
    ("Abu Dhabi", "United Arab Emirates", 24.4539, 54.3773, "mwl"),
    ("Doha", "Qatar", 25.2854, 51.5310, "umm_al_qura"),
    ("Kuwait City", "Kuwait", 29.3759, 47.9774, "umm_al_qura"),
    ("Manama", "Bahrain", 26.2285, 50.5860, "umm_al_qura"),
    ("Muscat", "Oman", 23.5880, 58.3829, "mwl"),
    ("Amman", "Jordan", 31.9454, 35.9284, "mwl"),
    ("Baghdad", "Iraq", 33.3152, 44.3661, "mwl"),
    ("Tehran", "Iran", 35.6892, 51.3890, "tehran"),
    ("Cairo", "Egypt", 30.0444, 31.2357, "egypt"),
    ("Alexandria", "Egypt", 31.2001, 29.9187, "egypt"),
    ("Casablanca", "Morocco", 33.5731, -7.5898, "mwl"),
    ("Algiers", "Algeria", 36.7538, 3.0588, "mwl"),
    ("Tunis", "Tunisia", 36.8065, 10.1815, "mwl"),
    ("Khartoum", "Sudan", 15.5007, 32.5599, "egypt"),
    ("Istanbul", "Turkey", 41.0082, 28.9784, "mwl"),
    ("Karachi", "Pakistan", 24.8607, 67.0011, "karachi"),
    ("Lahore", "Pakistan", 31.5204, 74.3587, "karachi"),
    ("Islamabad", "Pakistan", 33.6844, 73.0479, "karachi"),
    ("Delhi", "India", 28.6139, 77.2090, "karachi"),
    ("Dhaka", "Bangladesh", 23.8103, 90.4125, "karachi"),
    ("Jakarta", "Indonesia", -6.2088, 106.8456, "mwl"),
    ("Kuala Lumpur", "Malaysia", 3.1390, 101.6869, "mwl"),
    ("Singapore", "Singapore", 1.3521, 103.8198, "mwl"),
    ("London", "United Kingdom", 51.5074, -0.1278, "mwl"),
    ("Paris", "France", 48.8566, 2.3522, "mwl"),
    ("Berlin", "Germany", 52.5200, 13.4050, "mwl"),
    ("Madrid", "Spain", 40.4168, -3.7038, "mwl"),
    ("Moscow", "Russia", 55.7558, 37.6173, "mwl"),
    ("New York", "United States", 40.7128, -74.0060, "isna"),
    ("Chicago", "United States", 41.8781, -87.6298, "isna"),
    ("Los Angeles", "United States", 34.0522, -118.2437, "isna"),
    ("Houston", "United States", 29.7604, -95.3698, "isna"),
    ("Toronto", "Canada", 43.6532, -79.3832, "isna"),
    ("Sydney", "Australia", -33.8688, 151.2093, "mwl"),
    ("Johannesburg", "South Africa", -26.2041, 28.0473, "mwl"),
    ("Lagos", "Nigeria", 6.5244, 3.3792, "mwl"),
)


def cities() -> list[dict]:
    return [{"name": n, "country": c, "lat": lat, "lon": lon, "method": m} for n, c, lat, lon, m in CITIES]


def find_city(name: str) -> dict | None:
    for city in cities():
        if city["name"].lower() == str(name).strip().lower():
            return city
    return None


def options() -> dict:
    """What the settings page offers: cities, methods and Asr rules."""
    return {"cities": cities(),
            "methods": [{"id": k, "label": v[0]} for k, v in METHODS.items()],
            "asr": [{"id": k, "label": v[0]} for k, v in ASR_RULES.items()],
            "default_method": DEFAULT_METHOD, "default_asr": DEFAULT_ASR}


def _sin(d): return math.sin(math.radians(d))
def _cos(d): return math.cos(math.radians(d))
def _tan(d): return math.tan(math.radians(d))
def _asin(x): return math.degrees(math.asin(x))
def _acos(x): return math.degrees(math.acos(max(-1.0, min(1.0, x))))
def _atan2(y, x): return math.degrees(math.atan2(y, x))
def _acot(x): return math.degrees(math.atan(1 / x))


def _julian(d: date) -> float:
    y, m = d.year, d.month
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + d.day + b - 1524.5


def _sun(jd: float) -> tuple[float, float]:
    """(declination in degrees, equation of time in hours)."""
    n = jd - 2451545.0
    g = (357.529 + 0.98560028 * n) % 360
    q = (280.459 + 0.98564736 * n) % 360
    lon = (q + 1.915 * _sin(g) + 0.020 * _sin(2 * g)) % 360
    e = 23.439 - 0.00000036 * n
    ra = (_atan2(_cos(e) * _sin(lon), _cos(lon)) / 15) % 24
    eqt = q / 15 - ra
    eqt = (eqt + 12) % 24 - 12
    return _asin(_sin(e) * _sin(lon)), eqt


def hijri(d: date) -> tuple[int, int, int]:
    """(year, month, day) in the tabular Islamic calendar."""
    jd = math.floor(_julian(d) + 0.5)
    l = jd - 1948440 + 10632
    n = (l - 1) // 10631
    l = l - 10631 * n + 354
    j = ((10985 - l) // 5316) * ((50 * l) // 17719) + (l // 5670) * ((43 * l) // 15238)
    l = l - ((30 - j) // 15) * ((17719 * j) // 50) - (j // 16) * ((15238 * j) // 43) + 29
    month = (24 * l) // 709
    day = l - (709 * month) // 24
    year = 30 * n + j - 30
    return year, month, day


def is_ramadan(d: date) -> bool:
    return hijri(d)[1] == 9


def utc_offset_hours(d: date) -> float:
    """The computer's UTC offset on ``d`` (taken at local noon), in hours."""
    return localtime.utc_offset_at_local(datetime.combine(d, time(12))).total_seconds() / 3600


def times_for(d: date, location, method: str = DEFAULT_METHOD, asr: str = DEFAULT_ASR) -> dict[str, datetime]:
    """Adhan times for ``d`` as naive local datetimes, rounded to the minute.

    ``location`` is ``(latitude, longitude)``, or ``(latitude, longitude, utc_offset_hours)`` to
    force an offset; without one the computer's zone on that date is used."""
    lat, lon = location[0], location[1]
    tz = location[2] if len(location) > 2 and location[2] is not None else utc_offset_hours(d)
    _, fajr_angle, isha_angle, isha_minutes, maghrib_angle = METHODS.get(method, METHODS[DEFAULT_METHOD])
    factor = ASR_RULES.get(asr, ASR_RULES[DEFAULT_ASR])[1]
    maghrib_angle = SUNSET_ANGLE if maghrib_angle is None else maghrib_angle
    jd = _julian(d) - lon / (15 * 24)

    def noon(t):
        return (12 - _sun(jd + t / 24)[1]) % 24

    def at_angle(angle, t, before_noon):
        """Hours of day when the sun is ``angle`` degrees below the horizon; None if it never is."""
        decl = _sun(jd + t / 24)[0]
        c = (-_sin(angle) - _sin(decl) * _sin(lat)) / (_cos(decl) * _cos(lat))
        if not -1 <= c <= 1:
            return None
        x = _acos(c) / 15
        return noon(t) + (-x if before_noon else x)

    def asr_time(t):
        decl = _sun(jd + t / 24)[0]
        return at_angle(-_acot(factor + _tan(abs(lat - decl))), t, False)

    # Two passes: start from rough guesses, then refine with the first results.
    g = {"Fajr": 5, "Sunrise": 6, "Dhuhr": 12, "Asr": 13, "Sunset": 18, "Maghrib": 18, "Isha": 19}
    for _ in range(2):
        nxt = {
            "Fajr": at_angle(fajr_angle, g["Fajr"], True),
            "Sunrise": at_angle(SUNSET_ANGLE, g["Sunrise"], True),
            "Dhuhr": noon(g["Dhuhr"]),
            "Asr": asr_time(g["Asr"]),
            "Sunset": at_angle(SUNSET_ANGLE, g["Sunset"], False),
            "Maghrib": at_angle(maghrib_angle, g["Maghrib"], False),
            "Isha": at_angle(isha_angle, g["Isha"], False) if isha_angle is not None else None,
        }
        if nxt["Sunrise"] is None or nxt["Sunset"] is None or nxt["Asr"] is None or nxt["Maghrib"] is None:
            raise ValueError("no sunrise or sunset at this latitude on this date")
        g = {k: (v if v is not None else g[k]) for k, v in nxt.items()}
        g["Fajr_raw"] = nxt["Fajr"]
        g["Isha_raw"] = nxt["Isha"]
    # Fajr and Isha: limited to the angle-based share of the night (also covers "never dark enough").
    night = (g["Sunrise"] - g["Sunset"]) % 24
    fajr, limit = g["Fajr_raw"], fajr_angle / 60 * night
    if fajr is None or (g["Sunrise"] - fajr) % 24 > limit:
        fajr = g["Sunrise"] - limit
    g["Fajr"] = fajr
    if isha_angle is not None:
        isha, limit = g["Isha_raw"], isha_angle / 60 * night
        if isha is None or (isha - g["Maghrib"]) % 24 > limit:
            isha = g["Maghrib"] + limit
        g["Isha"] = isha
    shift = tz - lon / 15
    out = {}
    for name in NAMES:
        if name == "Isha" and isha_angle is None:
            continue
        minutes = round((g[name] + shift) * 60)
        out[name] = datetime.combine(d, time.min) + timedelta(minutes=minutes)
    if isha_angle is None:
        after = ISHA_AFTER_MAGHRIB_RAMADAN if method == "umm_al_qura" and is_ramadan(d) else isha_minutes
        out["Isha"] = out["Maghrib"] + timedelta(minutes=after)
    return {name: out[name] for name in NAMES}
