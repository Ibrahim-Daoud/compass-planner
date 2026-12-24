"""Date and time phrases, resolved by code instead of trusted from a model.

"next Monday", "20/10", "at 1", "after Isha" become real dates and ``HH:MM`` times here.
It is used by the fallback parser, to double-check a model's dates, and by the action
validator for prayer-relative times (``after_isha``). Everything is local wall time
(the computer's time zone). Weeks start on Sunday and class days follow the ``class_days`` setting
(Sunday to Thursday by default).

"Today" is the *logical* day (``engine.logical_date``): with sleep at 00:30, 00:10 is
still the day the user is finishing, so "today" is yesterday's calendar date and "tomorrow"
is the calendar date it already is.

Rules (the same ones the model prompt states, V3-DESIGN 2.3 / 2.4):

* "next Monday" and "on Monday" both mean the first Monday after today ("this Monday"
  also allows today); "Monday after next" is seven days later.
* "next week" is the Sunday that starts next week, with a note.
* ``20 Oct``, ``Oct 20``, ``20/10`` (day/month, day first) and ``the 20th``.
* "at 1" to "at 7" with no am/pm is the afternoon; "at 8" to "at 11" is the morning;
  "noon" is 12:00 and "end of day" is 23:59.
* Prayer-relative times use ``app/prayer.py`` through ``engine.prayer_blocks`` even when
  prayer blocks are off in Settings. "After" is the end of the prayer block, "before" is
  the adhan minus ``buffer_min`` (the adhan itself for a deadline), "at" is the adhan.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from app import engine
from app import recurrence as rc

DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")           # index = rc.dow
MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_WEEKDAY_FULL = {"sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4,
                 "friday": 5, "saturday": 6}
# Short forms are only read after a word like "next" or "on", so "sat down" and "the sun" are safe.
_WEEKDAY_SHORT = {"sun": 0, "mon": 1, "tue": 2, "tues": 2, "wed": 3, "thu": 4, "thur": 4, "thurs": 4,
                  "fri": 5, "sat": 6}
_MONTHS = {"january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
           "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
           "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
           "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12}
_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                 "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}

PRAYER_KEYS = ("fajr", "dhuhr", "asr", "maghrib", "isha")
TIME_REF_WHENS = ("before", "at", "after")
TIME_REFS = tuple(f"{w}_{p}" for w in TIME_REF_WHENS for p in PRAYER_KEYS)

_PRAYER_WORDS = {
    "fajr": "fajr", "fadjr": "fajr",
    "dhuhr": "dhuhr", "duhr": "dhuhr", "zuhr": "dhuhr", "dhuhur": "dhuhr", "thuhr": "dhuhr",
    "asr": "asr", "maghrib": "maghrib", "magrib": "maghrib",
    "isha": "isha", "ishaa": "isha", "esha": "isha", "eisha": "isha",
    "jumuah": "dhuhr", "jumua": "dhuhr", "juma": "dhuhr", "jumma": "dhuhr", "jummah": "dhuhr",
}
_JUMUAH_WORDS = {"jumuah", "jumua", "juma", "jumma", "jummah"}


# --------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------

def fmt_day(d: date) -> str:
    """``Mon 19 Oct`` (English names whatever the system locale is)."""
    return f"{DAY_NAMES[rc.dow(d)]} {d.day} {MONTH_NAMES[d.month - 1]}"


def fmt_when(moment: datetime) -> str:
    """``Mon 19 Oct 13:00``."""
    return f"{fmt_day(moment.date())} {moment:%H:%M}"


def today_of(now: datetime, settings: dict) -> date:
    """The logical day ``now`` belongs to (see the module docstring)."""
    return engine.logical_date(now, settings)


def is_class_day(day: date, settings: dict) -> bool:
    return rc.dow(day) in engine.setting(settings, "class_days")


# --------------------------------------------------------------------------
# Prayer-relative times (D13)
# --------------------------------------------------------------------------

def parse_time_ref(ref) -> tuple[str, str]:
    """``"after_isha"`` -> ``("after", "isha")``. Raises ValueError for anything else."""
    if not isinstance(ref, str) or ref not in TIME_REFS:
        raise ValueError("time_ref: must be one of " + ", ".join(TIME_REFS))
    when, prayer = ref.split("_", 1)
    return when, prayer


def _prayer_block(day: date, prayer: str, settings: dict) -> dict:
    """The calculated block for ``prayer`` on ``day``. The blocks are computed even when
    ``prayer_blocks`` is off in Settings (that switch only controls free time)."""
    if engine.prayer_location(settings) is None:
        raise ValueError("Choose a city for prayer times in Settings (Prayer times) first")
    forced = {**settings, "prayer_blocks": True, "prayer_auto": True}
    wanted = {"dhuhr": ("Dhuhr", "Jumu'ah")}.get(prayer, (prayer.capitalize(),))
    for block in engine.prayer_blocks(day, forced):
        if block["auto"] and block["name"] in wanted:
            return block
    raise ValueError(f"No {prayer} time for {day}")      # unreachable: all five are always built once a location is set


def resolve_time_ref(ref: str, day: date, settings: dict, purpose: str = "event") -> dict:
    """Turn a prayer-relative time into a clock time on ``day``.

    ``purpose`` is ``"event"`` (events and tasks: "before" leaves ``buffer_min`` free) or
    ``"deadline"`` ("before Maghrib" means the adhan itself). Returns
    ``{time, prayer, adhan, label}``; ``label`` reads like
    ``after Isha = 19:26 (Isha 18:56 on Fri 16 Oct)``.
    """
    when, prayer = parse_time_ref(ref)
    block = _prayer_block(day, prayer, settings)
    adhan = rc.parse_dt(block["start"])
    if when == "after":
        moment = rc.parse_dt(block["end"])
    elif when == "before":
        moment = adhan if purpose == "deadline" else adhan - timedelta(
            minutes=int(engine.setting(settings, "buffer_min")))
    else:
        moment = adhan
    name = block["name"]
    label = f"{when} {name} = {moment:%H:%M} ({name} {adhan:%H:%M} on {fmt_day(day)})"
    return {"time": f"{moment:%H:%M}", "prayer": name, "adhan": f"{adhan:%H:%M}", "label": label}


# --------------------------------------------------------------------------
# Phrase scanning
# --------------------------------------------------------------------------

_WD_ALT = "|".join(sorted([*_WEEKDAY_FULL, *_WEEKDAY_SHORT], key=len, reverse=True))
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_NUM = "|".join([r"\d{1,3}", *_NUMBER_WORDS])
_PRAYER = "|".join(sorted(_PRAYER_WORDS, key=len, reverse=True))
_PRAYER_PAT = _PRAYER.replace("jumuah", r"jumu'?ah").replace("ishaa", r"isha'?a")

_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY = re.compile(r"(?<![\d:])(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?![\d:])")
_D_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})\b\.?(?:,?\s*(\d{{4}}))?", re.I)
_MONTH_D = re.compile(rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s*(\d{{4}}))?", re.I)
_IN_N = re.compile(rf"\bin\s+({_NUM})\s+(day|days|week|weeks)\b", re.I)
_DAY_AFTER_TOMORROW = re.compile(r"\b(?:the\s+)?day\s+after\s+tomorrow\b", re.I)
_WD_AFTER_NEXT = re.compile(rf"\b(?:the\s+)?({_WD_ALT})\s+after\s+next\b", re.I)
_WD_NEXT_WEEK = re.compile(rf"\b(?:the\s+)?({_WD_ALT})\s+(?:of\s+)?(next|this)\s+week\b", re.I)
_WD = re.compile(rf"\b(?:(next|this|on|by|before|until|till|for)\s+)?(?:the\s+)?({_WD_ALT})\b", re.I)
# "Tuesday 27th", "Tuesday the 27th", "Tue 27": a weekday with a day of the month and no month name. The weekday must fit.
_WD_DAYNUM = re.compile(
    rf"\b(?:the\s+)?({_WD_ALT})\.?,?\s+(?:the\s+)?(\d{{1,2}})(st|nd|rd|th)?\b(?!\s*(?:[:/\d]|\.\d|am\b|pm\b|a\.m|p\.m|%))"
    rf"(?!\s+(?:of\s+)?(?:{_MONTH})\b)(?(3)|(?=\s*(?:$|[.,;!?)]|(?:at|from|by|before|until|between|and|in|during|for)\b)))",
    re.I)
_NEXT_WEEK = re.compile(r"\bnext\s+week\b", re.I)
_NEXT_CLASS_DAY = re.compile(r"\bnext\s+(?:class|school)\s+day\b", re.I)
_RELATIVE = re.compile(r"\b(today|tonight|tomorrow|tmrw|yesterday)\b", re.I)
_ORDINAL = re.compile(r"\b(?:on\s+)?the\s+(\d{1,2})(?:st|nd|rd|th)\b", re.I)

_PRAYER_TIME = re.compile(
    rf"\b(before|after|at|around)\s+(?:the\s+)?(?:(?:friday|jumu'?ah)\s+prayer|({_PRAYER_PAT}))\b", re.I)
_END_OF_DAY = re.compile(r"\b(?:end\s+of\s+(?:the\s+)?day|eod)\b", re.I)
#: Parts of the day, used only when no clock time or prayer time was said ("tomorrow morning").
_PART_OF_DAY = re.compile(r"\b(?:(?:this|in the)\s+)?(morning|afternoon|evening|night)\b", re.I)
#: "evening at 8": a bare hour said with a later part of the day is pm.
_LATER_PART = re.compile(r"\b(?:afternoon|evening|night|tonight)\b", re.I)
PART_OF_DAY_TIMES = {"morning": "09:00", "afternoon": "14:00", "evening": "19:00", "night": "21:00"}
_TONIGHT = re.compile(r"\btonight\b", re.I)
_NOON = re.compile(r"\b(noon|midday)\b", re.I)
_MIDNIGHT = re.compile(r"\bmidnight\b", re.I)
_CLOCK_COLON = re.compile(r"(?<![\d/:.])(\d{1,2}):(\d{2})\s*(a\.?m\.?|p\.?m\.?)?(?![\d:])", re.I)
_HOUR_TOKEN = r"\d{1,2}|" + "|".join(w for w in _NUMBER_WORDS if w not in ("a", "an"))
_AT_HOUR = re.compile(
    rf"(?:\bat|@|\bby|\baround)\s+({_HOUR_TOKEN})\b(?::(\d{{2}}))?\s*(a\.?m\.?|p\.?m\.?)?"
    r"(?:\s*o'?clock)?(?![\d:])", re.I)
_HOUR_AMPM = re.compile(r"(?<![\d/:.])(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)(?![a-z])", re.I)


def _number(token: str) -> int:
    token = token.lower()
    return _NUMBER_WORDS[token] if token in _NUMBER_WORDS else int(token)


def _hour_minute(hour: str, minute: str | None, ampm: str | None) -> tuple[int, int] | None:
    """Clock reading of a spoken time, or None when it is not a time ("at 25")."""
    try:
        h = _number(hour)
        m = int(minute) if minute else 0
    except ValueError:
        return None
    if m > 59:
        return None
    if ampm:
        if not 1 <= h <= 12:
            return None
        pm = ampm.lower().startswith("p")
        return (h % 12) + (12 if pm else 0), m
    if h > 23:
        return None
    literal = len(hour) == 2 and hour.startswith("0")          # "07:30" is written 24-hour
    if 1 <= h <= 7 and not literal:
        h += 12                                                # "at 1" .. "at 7": afternoon
    return h, m


class _Scan:
    """Matches found so far, so later patterns skip text an earlier one already used."""

    def __init__(self, text: str):
        self.text = text
        self.spans: list[tuple[int, int]] = []

    def free(self, m: re.Match) -> bool:
        return not any(m.start() < e and s < m.end() for s, e in self.spans)

    def claim(self, m: re.Match) -> str:
        self.spans.append((m.start(), m.end()))
        return m.group(0).strip()

    def find(self, pattern: re.Pattern):
        for m in pattern.finditer(self.text):
            if self.free(m):
                yield m


def _date_or_none(year: int, month: int, day: int) -> date | None:
    try:
        return rc.check_year(date(year, month, day))
    except ValueError:
        return None


def _with_year(day: int, month: int, year: str | None, today: date) -> date | None:
    """A day/month with an optional year; with none, this year, or next when this year's
    date is more than half a year back (so "5 Jan" said in December is next January)."""
    if year:
        y = int(year)
        return _date_or_none(y + 2000 if y < 100 else y, month, day)
    this_year = _date_or_none(today.year, month, day)
    if this_year is not None and (today - this_year).days <= 180:
        return this_year
    return _date_or_none(today.year + 1, month, day) or this_year


def _day_of_month(n: int, today: date) -> date | None:
    """The first date on or after ``today`` that is the ``n``th of a month."""
    year, month = today.year, today.month
    for _ in range(13):
        found = _date_or_none(year, month, n)
        if found is not None and found >= today:
            return found
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return None


def _weekday_daynum(weekday: int, n: int, today: date) -> date | None:
    """The first date on or after ``today`` that is the ``n``th of a month AND falls on ``weekday`` (0 = Sunday), looking
    at this month and the next two. None when no such day exists (the weekday does not fit the number)."""
    year, month = today.year, today.month
    for _ in range(3):
        found = _date_or_none(year, month, n)
        if found is not None and found >= today and rc.dow(found) == weekday:
            return found
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return None


def _weekday_index(word: str) -> int:
    word = word.lower()
    return _WEEKDAY_FULL[word] if word in _WEEKDAY_FULL else _WEEKDAY_SHORT[word]


def _entry(found: date | None, text: str, note: str | None = None):
    return None if found is None else {"date": rc.fmt_date(found), "text": text, "note": note}


_GLUED_MONTH = re.compile(r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
                          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?(\d)", re.I)


def parse_phrase(text: str, now: datetime, settings: dict) -> dict:
    """Find the dates and the time in a sentence.

    Returns ``{dates, time, time_text, time_ref, time_ref_text, jumuah, warnings}``.
    ``dates`` is a list (in sentence order) of ``{date, text, note}`` with ``date`` as
    ``YYYY-MM-DD`` and ``text`` as written; ``time`` is ``HH:MM`` or None; ``time_ref`` is
    a prayer-relative time like ``after_isha`` (resolve it for a date with
    ``resolve_time_ref``). Nothing is guessed: a phrase that cannot be read is skipped.
    """
    text = _GLUED_MONTH.sub(r"\1 \2", (text or "").replace("’", "'").replace("‘", "'"))     # "Oct20th" -> "Oct 20th"
    today = today_of(now, settings)
    wstart = engine.week_start_of(settings)
    scan = _Scan(text)
    found: list[tuple[int, dict]] = []
    warnings: list[str] = []

    def add(m: re.Match, entry: dict | None):
        phrase = scan.claim(m)
        if entry is None:
            warnings.append(f'I could not read "{phrase}" as a date.')
            return
        entry["text"] = phrase
        found.append((m.start(), entry))

    # ---- prayer-relative times first, so "Friday prayer" is not read as a weekday ----
    time_ref = time_ref_text = None
    jumuah = False
    for m in scan.find(_PRAYER_TIME):
        word = (m[2] or "").lower().replace("'", "")
        relation = m[1].lower()
        phrase = scan.claim(m)
        if time_ref is None:
            prayer = _PRAYER_WORDS.get(word, "dhuhr")
            time_ref = f"{'at' if relation == 'around' else relation}_{prayer}"
            time_ref_text = phrase
            jumuah = word in _JUMUAH_WORDS or word == ""

    # ---- absolute dates -------------------------------------------------------
    for m in scan.find(_ISO):
        add(m, _entry(_date_or_none(int(m[1]), int(m[2]), int(m[3])), m[0]))
    for m in scan.find(_DMY):
        add(m, _entry(_with_year(int(m[1]), int(m[2]), m[3], today), m[0]))
    for m in scan.find(_D_MONTH):
        add(m, _entry(_with_year(int(m[1]), _MONTHS[m[2].lower()], m[3], today), m[0]))
    for m in scan.find(_MONTH_D):
        add(m, _entry(_with_year(int(m[2]), _MONTHS[m[1].lower()], m[3], today), m[0]))

    # ---- relative dates -------------------------------------------------------
    for m in scan.find(_IN_N):
        n = _number(m[1]) * (7 if m[2].lower().startswith("week") else 1)
        add(m, _entry(today + timedelta(days=n), m[0]))
    for m in scan.find(_DAY_AFTER_TOMORROW):
        add(m, _entry(today + timedelta(days=2), m[0]))
    for m in scan.find(_WD_AFTER_NEXT):
        first = rc.next_dow_after(today, _weekday_index(m[1]))
        add(m, _entry(first + timedelta(days=7), m[0]))
    for m in scan.find(_WD_NEXT_WEEK):
        base = rc.week_start(today, wstart) + timedelta(days=7 if m[2].lower() == "next" else 0)
        add(m, _entry(base + timedelta(days=(_weekday_index(m[1]) - wstart) % 7), m[0]))
    for m in scan.find(_WD_DAYNUM):
        add(m, _entry(_weekday_daynum(_weekday_index(m[1]), int(m[2]), today), m[0]))
    for m in scan.find(_NEXT_CLASS_DAY):
        day = today + timedelta(days=1)
        for _ in range(7):
            if is_class_day(day, settings):
                break
            day += timedelta(days=1)
        add(m, _entry(day, m[0]))
    for m in scan.find(_NEXT_WEEK):
        start = rc.week_start(today, wstart) + timedelta(days=7)
        add(m, _entry(start, m[0], f"\"next week\" = the start of next week, {fmt_day(start)}."))
    for m in scan.find(_WD):
        prefix, word = (m[1] or "").lower(), m[2].lower()
        if word in _WEEKDAY_SHORT and word not in _WEEKDAY_FULL and not prefix:
            continue                                       # "sat", "sun", "mon" alone are just words
        target = _weekday_index(word)
        note = None
        if prefix == "this":
            found_day = rc.next_dow_on_or_after(today, target)
            if found_day >= rc.week_start(today, wstart) + timedelta(days=7):
                note = f"{DAY_NAMES[target]} had already passed this week, so I used next week's."
        else:
            found_day = rc.next_dow_after(today, target)
        add(m, _entry(found_day, m[0], note))
    for m in scan.find(_RELATIVE):
        word = m[1].lower()
        offset = {"yesterday": -1, "tomorrow": 1, "tmrw": 1}.get(word, 0)
        add(m, _entry(today + timedelta(days=offset), m[0]))
    for m in scan.find(_ORDINAL):
        add(m, _entry(_day_of_month(int(m[1]), today), m[0]))

    found.sort(key=lambda pair: pair[0])
    dates = [entry for _, entry in found]

    # ---- times (dates are already claimed, so "20/10" is never read as a time) -----
    time_hits: list[tuple[int, str, str]] = []
    for m in scan.find(_END_OF_DAY):
        time_hits.append((m.start(), "23:59", scan.claim(m)))
    for m in scan.find(_NOON):
        time_hits.append((m.start(), "12:00", scan.claim(m)))
    for m in scan.find(_MIDNIGHT):
        time_hits.append((m.start(), "00:00", scan.claim(m)))
    for pattern in (_CLOCK_COLON, _AT_HOUR, _HOUR_AMPM):
        for m in scan.find(pattern):
            if pattern is _CLOCK_COLON:
                reading = _hour_minute(m[1], m[2], m[3])
            elif pattern is _AT_HOUR:
                reading = _hour_minute(m[1], m[2], m[3])
                if reading and not m[3] and reading[0] < 12 and _LATER_PART.search(text):
                    reading = (reading[0] + 12, reading[1])           # "this evening at 8" is 20:00
            else:
                reading = _hour_minute(m[1], None, m[2])
            phrase = scan.claim(m)
            if reading is None:
                warnings.append(f'I could not read "{phrase}" as a time.')
                continue
            time_hits.append((m.start(), f"{reading[0]:02d}:{reading[1]:02d}", phrase))
    if not time_hits and time_ref is None:
        for m in scan.find(_PART_OF_DAY):
            time_hits.append((m.start(), PART_OF_DAY_TIMES[m[1].lower()], scan.claim(m)))
            warnings.append(f'"{m[0].strip()}" = {PART_OF_DAY_TIMES[m[1].lower()]}; say a time if you meant another.')
            break
        else:
            t = _TONIGHT.search(text)
            if t:
                time_hits.append((t.start(), "21:00", t[0]))
    time_hits.sort()

    if jumuah and not dates:
        friday = rc.next_dow_on_or_after(today, 5)
        dates.append({"date": rc.fmt_date(friday), "text": time_ref_text,
                      "note": f"Jumu'ah is on Fridays, so I used {fmt_day(friday)}."})
    elif jumuah and len(dates) == 1 and rc.dow(rc.parse_date(dates[0]["date"])) != 5:
        warnings.append("Jumu'ah is on Fridays; that date is not a Friday, so I used the Dhuhr time.")
    if len(time_hits) > 1:
        warnings.append(f'I found more than one time; I used "{time_hits[0][2]}".')

    return {"dates": dates,
            "time": time_hits[0][1] if time_hits else None,
            "time_text": time_hits[0][2] if time_hits else None,
            "time_ref": time_ref, "time_ref_text": time_ref_text, "jumuah": jumuah,
            "warnings": warnings}


def resolve_date(text: str, now: datetime, settings: dict) -> date | None:
    """The first date phrase in ``text`` as a date, or None."""
    dates = parse_phrase(text, now, settings)["dates"]
    return rc.parse_date(dates[0]["date"]) if dates else None


def resolve_time(text: str, now: datetime, settings: dict) -> str | None:
    """The first plain clock time in ``text`` as ``HH:MM``, or None."""
    return parse_phrase(text, now, settings)["time"]


def reconcile(said: str, model_date: str | None, now: datetime, settings: dict) -> dict:
    """Check a model's date against the words it was given (V3-DESIGN 2.4).

    With exactly one date phrase in ``said`` the resolver's date wins. Returns
    ``{date, changed, note}``; ``note`` says what the phrase means, and when it differs
    from the model, what the model said. With no date phrase, or several, the model's
    date is left alone (``changed`` is False, ``note`` None).
    """
    dates = parse_phrase(said, now, settings)["dates"]
    if len(dates) != 1:
        return {"date": model_date, "changed": False, "note": None}
    phrase, resolved = dates[0]["text"], dates[0]["date"]
    shown = fmt_day(rc.parse_date(resolved))
    if model_date == resolved:
        return {"date": resolved, "changed": False, "note": f"\"{phrase}\" = {shown}"}
    said_what = fmt_day(rc.parse_date(model_date)) if model_date else "no date"
    return {"date": resolved, "changed": True,
            "note": f"\"{phrase}\" = {shown} (the model said {said_what})."}
