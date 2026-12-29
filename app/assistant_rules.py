"""The fallback parser: plain words in, action items out (V3-DESIGN 2.7).

``parse(text, conn, now)`` turns what the user says into the flat action items of
``app/actions.py`` (V3-DESIGN 2.2) without a model. It works on voice-typed text: no
punctuation, lowercase, fillers ("uh", "um"), and numbers as words ("SW six fourteen",
"at one"). It only *proposes*; ``actions.validate`` and the preview card stand between
these items and the database.

What it understands (one clause at a time; ``and``/``then`` start a new clause when both
sides make sense on their own):

* ``<course> <quiz/exam/...> [title] <date> [time]``  -> add_assessment
* ``missed / skipped / late to <course> [day]``       -> mark_attendance (or mark_assessment
  missed when a quiz, assignment, ... is named)
* ``move / push / reschedule <words> to <date>``      -> reschedule
* ``minimum day / wiped / survival mode``, ``back to normal`` -> set_mode
* ``what should I do now``                            -> what_now
* ``done with / finished <words>``, ``submitted <words>`` -> complete_task / mark_assessment
* ``study / remind me to / I need to <words> [date] [for an hour]`` -> add_task
* ``<meeting/workshop/...> <date> <time>``            -> add_event

Dates and times come from ``app/when.py`` (the same resolver the validator uses), so
"next Monday" and "after Isha" mean what they mean everywhere else.

Nothing is guessed. A phrase that fits several things (two courses, two matching tasks,
a day with a lecture and a lab) becomes a *question* with choices. A choice carries a
rewritten sentence that names the thing by id (``task #17``, ``assessment #31``,
``event #12``), which this parser reads back directly, so choosing is just asking again.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from app import actions, db, engine, icsio, when
from app import recurrence as rc

MAX_CHOICES = 5

DIDNT_CATCH = ("I didn't catch that. I can add a task, quiz, exam or deadline, mark work done, move it, "
               "record a missed class, or answer 'what should I do now'. Try '{example}', or use quick add (n).")

# --------------------------------------------------------------------------
# Spoken numbers
# --------------------------------------------------------------------------

_UNITS = {"zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
          "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}
_NUMBER_TOKENS = set(_UNITS) | set(_TENS) | {"hundred"}
_ORD_UNITS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
              "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13,
              "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
              "nineteenth": 19}
_HOUR_WORDS = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"


def _cardinal(tokens: list[str]) -> int | None:
    """``["forty", "five"]`` -> 45, ``["six", "hundred", "and", "ten"]`` -> 610, ``["12"]`` -> 12."""
    if not tokens:
        return None
    if len(tokens) == 1 and tokens[0].isdigit():
        return int(tokens[0])
    cur, seen = 0, False
    for tok in tokens:
        if tok == "and":
            continue
        if tok in _UNITS:
            cur += _UNITS[tok]
        elif tok in _TENS:
            cur += _TENS[tok]
        elif tok == "hundred":
            cur = max(cur, 1) * 100
        else:
            return None
        seen = True
    return cur if seen else None


def _single_digit(token: str) -> int | None:
    if token.isdigit() and len(token) == 1:
        return int(token)
    return _UNITS[token] if token in _UNITS and _UNITS[token] <= 9 else None


def _code_number(tokens: list[str]) -> int | None:
    """The three-digit number of a course code said aloud: "six fourteen", "six one four",
    "six oh five", "six hundred and ten", "six fifty", or digits like "6 14"."""
    toks = [t for t in tokens if t != "and" or "hundred" in tokens]
    if not toks:
        return None
    if all(t.isdigit() for t in toks):
        joined = "".join(toks)
        return int(joined) if len(joined) == 3 else None
    if "hundred" in toks:
        value = _cardinal(toks)
        return value if value and 100 <= value <= 999 else None
    hundreds = _single_digit(toks[0])
    rest = toks[1:]
    if not hundreds or not rest:
        return None
    if rest[0] in ("oh", "zero") and len(rest) == 2:
        unit = _single_digit(rest[1])
        return hundreds * 100 + unit if unit else None
    if len(rest) == 2 and all(_single_digit(t) is not None for t in rest):
        return hundreds * 100 + _single_digit(rest[0]) * 10 + _single_digit(rest[1])
    value = _cardinal(rest)
    if value is not None and 10 <= value <= 99:
        return hundreds * 100 + value
    return None


def _digitize_codes(text: str, prefixes: set[str]) -> str:
    """"sw six fourteen" -> "sw 614", "s w 6 14" -> "sw 614" (letters of a known course prefix)."""
    for prefix in sorted(prefixes, key=len, reverse=True):
        spaced = r"[\s.]*".join(re.escape(ch) for ch in prefix)
        pattern = re.compile(rf"(?<![a-z0-9]){spaced}\.?(?![a-z])", re.I)
        out, pos = [], 0
        for m in pattern.finditer(text):
            if m.start() < pos:
                continue
            tail = text[m.end():]
            toks = [(t.group(0), t.start(), t.end()) for t in re.finditer(r"[a-z0-9]+", tail[:90])]
            # only tokens that follow each other (spaces or hyphens between them)
            chain = []
            for tok in toks:
                if chain and re.search(r"[^\s\-]", tail[chain[-1][2]:tok[1]]):
                    break
                if not (tok[0].isdigit() or tok[0] in _NUMBER_TOKENS or tok[0] == "and"):
                    break
                chain.append(tok)
            if chain and chain[0][0].isdigit() and len(chain[0][0]) >= 3:
                continue                                    # already "614"
            for size in range(len(chain), 0, -1):
                window = chain[:size]
                if window[0][0] == "and" or window[-1][0] == "and":
                    continue
                number = _code_number([t[0] for t in window])
                if number is not None:
                    out.append((m.start(), m.end() + window[-1][2], f"{prefix} {number}"))
                    pos = m.end() + window[-1][2]
                    break
        for start, end, replacement in reversed(out):
            text = text[:start] + replacement + text[end:]
    return text


def _digitize_times(text: str) -> str:
    """"at one thirty" -> "at 1:30", "half past one" -> "1:30", "one pm" -> "1 pm"."""
    text = re.sub(rf"\bhalf past ({_HOUR_WORDS})\b", lambda m: f"{_UNITS[m[1]]}:30", text)
    text = re.sub(rf"\bquarter past ({_HOUR_WORDS})\b", lambda m: f"{_UNITS[m[1]]}:15", text)
    text = re.sub(rf"\bquarter to ({_HOUR_WORDS})\b", lambda m: f"{(_UNITS[m[1]] - 2) % 12 + 1}:45", text)
    out, pos = [], 0
    for m in re.finditer(rf"\b(at|by|around|@)\s*({_HOUR_WORDS})\b", text):
        if m.start() < pos:
            continue
        tail = text[m.end():]
        words = [(t.group(0), t.end()) for t in re.finditer(r"\s+([a-z]+)", tail[:40])]
        minute, used = None, 0
        if words and words[0][0].strip() in ("oh", "zero") and len(words) > 1:
            unit = _single_digit(words[1][0].strip())
            if unit:
                minute, used = unit, words[1][1]
        if minute is None:
            for size in (2, 1):
                chunk = [w[0].strip() for w in words[:size]]
                value = _cardinal(chunk) if len(chunk) == size else None
                if value in (5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55) or (value and 21 <= value <= 59):
                    minute, used = value, words[size - 1][1]
                    break
        if minute is not None:
            out.append((m.start(), m.end() + used, f"{m[1]} {_UNITS[m[2]]}:{minute:02d}"))
            pos = m.end() + used
    for start, end, replacement in reversed(out):
        text = text[:start] + replacement + text[end:]
    return re.sub(rf"(?<![\w:])({_HOUR_WORDS})\s+([ap])\.?\s?m\b\.?", lambda m: f"{_UNITS[m[1]]} {m[2]}m", text)


def _day_words() -> tuple[dict[str, int], dict[str, int]]:
    """(cardinal words, ordinal words) for the days 1 to 31."""
    cardinal = {w: n for w, n in _UNITS.items() if 1 <= n <= 19}
    cardinal.update({"twenty": 20, "thirty": 30})
    ordinal = dict(_ORD_UNITS)
    ordinal.update({"twentieth": 20, "thirtieth": 30})
    for tens_word, tens in (("twenty", 20), ("thirty", 30)):
        for w, n in _UNITS.items():
            if 1 <= n <= 9 and tens + n <= 31:
                cardinal[f"{tens_word} {w}"] = cardinal[f"{tens_word}-{w}"] = tens + n
        for w, n in _ORD_UNITS.items():
            if 1 <= n <= 9 and tens + n <= 31:
                ordinal[f"{tens_word} {w}"] = ordinal[f"{tens_word}-{w}"] = tens + n
    return cardinal, ordinal


_CARDINAL_DAYS, _ORDINAL_DAYS = _day_words()
_DAY_WORDS = {**_CARDINAL_DAYS, **_ORDINAL_DAYS}
_DAY_ALT = "|".join(sorted((re.escape(w) for w in _DAY_WORDS), key=len, reverse=True))
_MONTH_ALT = "|".join(sorted(when._MONTHS, key=len, reverse=True))
# "the twentieth" alone is a day of the month; "the second" is not ("the second quiz"), so only 11 and up.
_LATE_ORDINALS = {w: n for w, n in _ORDINAL_DAYS.items() if n >= 11}
_LATE_ORD_ALT = "|".join(sorted((re.escape(w) for w in _LATE_ORDINALS), key=len, reverse=True))


def _digitize_dates(text: str) -> str:
    """"twentieth of october" -> "20 october", "october twenty first" -> "october 21",
    "the twentieth" -> "the 20th"."""
    text = re.sub(rf"\b(?:the\s+)?({_DAY_ALT})(?:\s+of)?\s+({_MONTH_ALT})\b",
                  lambda m: f"{_DAY_WORDS[m[1]]} {m[2]}", text)
    text = re.sub(rf"\b({_MONTH_ALT})\s+({_DAY_ALT})\b", lambda m: f"{m[1]} {_DAY_WORDS[m[2]]}", text)
    text = re.sub(rf"\bthe\s+({_LATE_ORD_ALT})\b", lambda m: f"the {_LATE_ORDINALS[m[1]]}th", text)
    return text


# --------------------------------------------------------------------------
# Courses: codes, titles and a small hand list
# --------------------------------------------------------------------------

#: Generic nicknames for common department prefixes ("ENG 101" is "english"). Only applied to courses that exist.
DEPARTMENT_WORDS = {
    "ENG": ["english"], "MATH": ["math", "maths"], "PHYS": ["physics"], "CHEM": ["chemistry"], "BIO": ["biology"],
    "STAT": ["statistics", "stats"], "ECON": ["economics"], "ACC": ["accounting"], "ARAB": ["arabic"],
    "HIST": ["history"], "PSY": ["psychology"],
}
_STOP_WORDS = frozenset({"and", "of", "the", "in", "to", "for", "a", "an", "on", "with", "intro", "introduction",
                         "fundamentals", "principles", "advanced", "topics", "lab", "labs", "laboratory", "age"})
_ROMAN = re.compile(r"^(?:i{1,3}|iv|v|vi{0,3}|ix|x)$")


def _title_words(title: str) -> list[str]:
    """The significant words of a course title: no filler, no roman numerals, at least three letters."""
    return [w for w in _words(title).split() if w not in _STOP_WORDS and not _ROMAN.match(w) and len(w) >= 3]


def _word_forms(word: str) -> list[str]:
    forms = [word]
    if word.endswith("s") and len(word) > 4:
        forms.append(word[:-1])
    elif not word.endswith("s"):
        forms.append(word + "s")
    return forms


def derive_aliases(courses: list[dict]) -> dict[str, list[str]]:
    """What a student would call each course, from the courses themselves: ``{CODE: [nickname, ...]}`` for lecture
    courses (a lab is reached as "<nickname> lab"). Nicknames are the number and a prefix of three letters or more in the code ("605", "bhv"), significant words
    of the title (and their singular or plural), the first two words of a long title, the initials of the title
    ("ts" for Thermal Systems) and a department word for common prefixes ("english"). A nickname two courses
    could both claim is dropped, so it never names the wrong one."""
    lectures = [c for c in courses if c.get("kind") == "lecture"]
    claims: dict[str, set[str]] = {}
    per_course: dict[str, list[str]] = {}
    for c in lectures:
        code = c["code"].upper()
        words = _title_words(c.get("title") or "")
        names: list[str] = []
        m = re.match(r"([A-Za-z]+)\s*(\d+)", code)
        if m:
            names += DEPARTMENT_WORDS.get(m.group(1).upper(), [])
        initials = "".join(w[0] for w in words)
        if 2 <= len(words) <= 4 and 2 <= len(initials) <= 4:
            names.append(initials)
        if len(words) >= 3:
            names.append(" ".join(words[:2]))
        names += words
        if m:
            names.append(m.group(2))
            if len(m.group(1)) >= 3:
                names.append(m.group(1).lower())
        for w in words:
            names += _word_forms(w)[1:]
        names = list(dict.fromkeys(names))
        per_course[code] = names
        for n in names:
            claims.setdefault(n, set()).add(code)
    return {code: [n for n in names if claims[n] == {code}] for code, names in per_course.items()}


_LAB_SUFFIX = r"(?:\s+(?:lab|labs|laboratory))?"


def _words(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (title or "").lower().replace("&", " and "))).strip()


def build_aliases(courses: list[dict]) -> list[tuple[str, dict, dict | None]]:
    """``[(alias, course, lab_sibling)]``, longest alias first. Titles of every course plus
    the nicknames ``derive_aliases`` finds; a lecture alias followed by "lab" means its lab course (``lab_sibling``)."""
    by_code = {c["code"].upper(): c for c in courses}
    found: dict[str, dict] = {}
    for c in courses:
        title = _words(c["title"])
        if title:
            found.setdefault(title, c)
    for code, names in derive_aliases(courses).items():
        course = by_code.get(code)
        if course:
            for name in names:
                found.setdefault(name, course)
    out = []
    for alias, course in found.items():
        sibling = by_code.get(course["code"].upper() + " L") if course["kind"] == "lecture" else None
        out.append((alias, course, sibling))
    out.sort(key=lambda row: -len(row[0]))
    return out


def find_courses(text: str, courses: list[dict], aliases) -> list[dict]:
    """Courses named in ``text``, in order: ``[{course, start, end, text, via}]``. A code
    ("SW 614", "SW614", "SW 614 lab") wins over a name; "TS lab" is SW 614 L."""
    spans: list[tuple[int, int]] = []
    found = []

    def free(a, b):
        return not any(a < e and s < b for s, e in spans)

    for c, pattern in icsio.course_patterns(courses):
        for m in pattern.finditer(text):
            if free(m.start(), m.end()):
                spans.append((m.start(), m.end()))
                found.append({"course": c, "start": m.start(), "end": m.end(), "text": m.group(0), "via": "code"})
    for alias, course, sibling in aliases:
        for m in re.finditer(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9]){_LAB_SUFFIX}", text):
            if not free(m.start(), m.end()):
                continue
            wants_lab = bool(re.search(r"\blabs?\b|\blaboratory\b", m.group(0)[len(alias):]))
            if wants_lab and sibling is None and course["kind"] == "lecture":
                end = m.start() + len(alias)                    # no lab course: leave "lab" in the text
                match_text, target = alias, course
            else:
                end = m.end()
                match_text, target = m.group(0), (sibling if wants_lab and sibling else course)
            if free(m.start(), end):
                spans.append((m.start(), end))
                found.append({"course": target, "start": m.start(), "end": end, "text": match_text, "via": "name"})
    found.sort(key=lambda row: row["start"])
    return found


# --------------------------------------------------------------------------
# Text preparation and splitting
# --------------------------------------------------------------------------

_FILLERS = re.compile(
    r"(?<![a-z'])(?:uh+|um+|uhm+|erm?|ah+|hmm+|mm+|hm+|you know|i mean|basically|actually|kinda|sort of|please|kindly|"
    r"hey compass|ok compass|okay compass|compass)(?![a-z'])")
_LEAD_IN = re.compile(
    r"^(?:(?:ok|okay|so|well|yeah|yes|right|alright|hey|and|but|also|then)\s+)*"
    r"(?:(?:can|could|would|will) you\s+|i(?:'d| would) like (?:you )?to\s+|i want you to\s+|(?:let's|lets)\s+)?")
_ABBREVIATIONS = {"dr", "mr", "ms", "mrs", "prof", "vs", "etc", "eg", "ie", "no", "st"}


def light(raw: str) -> str:
    """Lowercase with the same length as ``raw`` (so a position in one is a position in the other)."""
    return "".join(ch.lower() if len(ch.lower()) == 1 else ch for ch in raw.replace("’", "'").replace("‘", "'"))


def prep(raw: str, prefixes: set[str]) -> str:
    """Lowercase, fillers gone, numbers said aloud turned into digits where they matter."""
    t = light(raw).replace("&", " and ")
    t = re.sub(r"[\"“”,]", " ", t)
    t = _FILLERS.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = _digitize_codes(t, prefixes)
    t = _digitize_times(t)
    t = _digitize_dates(t)
    t = re.sub(r"\s+", " ", t).strip(" .!?;")
    return _LEAD_IN.sub("", t).strip()


def _hard_splits(low: str) -> list[tuple[int, int]]:
    """Segments between sentence ends (. ! ? ; newline). A full stop after "Dr", "p.m." or a
    single letter ("S.E.") or inside a number is not a sentence end."""
    spans, start = [], 0
    for m in re.finditer(r"[.!?;\n]+(?=\s|$)", low):
        before = re.search(r"([a-z]+)$", low[:m.start()])
        if m.group(0) == "." and before and (len(before.group(1)) == 1 or before.group(1) in _ABBREVIATIONS):
            continue
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(low)))
    return [(a, b) for a, b in spans if low[a:b].strip()]


_CONJ = re.compile(r"\b(?:and then|and also|then|also|plus|and)\b")


# --------------------------------------------------------------------------
# What the parser knows about the database
# --------------------------------------------------------------------------

class Ctx:
    """Courses, open work and classes, read once per request."""

    def __init__(self, conn, now: datetime):
        self.conn = conn
        self.now = now
        self.settings = db.get_settings(conn)
        self.today = engine.logical_date(now, self.settings)
        self.courses = [c for c in db.select_rows(conn, "courses") if not c["archived"]]
        self.by_id = {c["id"]: c for c in self.courses}
        self.prefixes = {m.group(0).lower() for c in self.courses if (m := re.match(r"[A-Za-z]+", c["code"]))}
        self.aliases = build_aliases(self.courses)
        self.events = db.with_exceptions(conn, [e for e in db.select_rows(conn, "events")
                                                if e["course_id"] is None or e["course_id"] in self.by_id])
        self.tasks = [t for t in db.select_rows(conn, "tasks") if t["status"] in engine.OPEN_STATUSES]
        self.assessments = [a for a in db.select_rows(conn, "assessments")
                            if a["status"] == "upcoming" and a["course_id"] in self.by_id]
        self.alias_words: dict[int, set[str]] = {}
        for alias, course, sibling in self.aliases:
            for target in (course,) if sibling is None else (course,):
                self.alias_words.setdefault(target["id"], set()).update(alias.split())

    def prep(self, raw: str) -> str:
        return prep(raw, self.prefixes)

    def courses_in(self, text: str) -> list[dict]:
        return find_courses(text, self.courses, self.aliases)

    def occurrences(self, course: dict, day: date) -> list[dict]:
        """Class occurrences of ``course`` on ``day`` (lectures and labs, weekly or one-off)."""
        events = [e for e in self.events if e["course_id"] == course["id"] and e["kind"] in ("lecture", "lab", "course")]
        found = [rc.find_occurrence(e, day, self.settings.get("term_end")) for e in events]
        return sorted((o for o in found if o), key=lambda o: (o["start"], o["event_id"]))

    def recent_class_days(self, course: dict, count: int = 3) -> list[tuple[date, dict]]:
        out = []
        day = self.today
        for _ in range(8):
            for occ in self.occurrences(course, day):
                out.append((day, occ))
            day -= timedelta(days=1)
            if len(out) >= count:
                break
        return out[:count]


# --------------------------------------------------------------------------
# Slots: dates, times, durations, weights
# --------------------------------------------------------------------------

_WEEKDAYS = {name: i for i, name in enumerate(["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"])}
_NUMP = rf"(?:\d+(?:\.\d+)?|(?:{'|'.join(sorted(_NUMBER_TOKENS - {'hundred'}, key=len, reverse=True))})(?:[\s-](?:{'|'.join(sorted(_NUMBER_TOKENS, key=len, reverse=True))}))*)"
_RANGE = re.compile(r"(?:\bfrom\s+|(?<![\w:#/.-])(?<!\d\s)(?=\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?\s*(?:to|until|till|-)\s*\d))(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\s*(?:to|until|till|-)\s*(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?![\d:])")
_WEIGHT = re.compile(rf"\b(?:worth\s+|weighted\s+|weighs\s+)?({_NUMP})\s*(?:%|percent|per cent)")


def _number_of(text: str) -> float | None:
    text = text.strip().lower()
    try:
        return float(text)
    except ValueError:
        return _cardinal(re.split(r"[\s-]+", text))


def _duration(text: str) -> tuple[int | None, str | None]:
    """Minutes and the phrase for "for an hour", "for 30 minutes", "half an hour", "an hour and a half"."""
    for pattern, minutes in ((r"\b(?:for\s+)?(?:an?|one)\s+hour\s+and\s+(?:a\s+)?half\b", 90),
                             (r"\b(?:for\s+)?half\s+(?:an?\s+)?hour\b", 30),
                             (r"\bfor\s+(?:an?|one)\s+hour\b", 60)):
        m = re.search(pattern, text)
        if m:
            return minutes, m.group(0)
    m = re.search(rf"(?<!\bin )\b(?:for\s+)?({_NUMP})[\s-]*(hours?|hrs?|minutes?|mins?)\b", text)
    if m:
        value = _number_of(m[1])
        if value:
            minutes = round(value * (60 if m[2].startswith("h") else 1))
            if 1 <= minutes <= 1440:
                return minutes, m.group(0)
    return None, None


class Slots:
    """The dates, time, duration and weight found in a clause, and the text left over."""

    def __init__(self, ctx: Ctx, text: str, past: bool = False):
        self.ctx = ctx
        self.notes: list[str] = []
        self.phrases: list[str] = []
        t = text
        # "last monday" is the one before today (the resolver only looks forward)
        for m in list(re.finditer(rf"\blast\s+({'|'.join(_WEEKDAYS)})\b", t)):
            day = self._previous(_WEEKDAYS[m[1]], strict=True)
            t = t.replace(m.group(0), rc.fmt_date(day), 1)
        self.duration, phrase = _duration(t)
        if phrase:
            t = t.replace(phrase, " ", 1)
            self.phrases.append(phrase)
        m = _WEIGHT.search(t)
        self.weight = None
        if m and (value := _number_of(m[1])) is not None and 0 <= value <= 100:
            self.weight = int(value) if float(value).is_integer() else value
            t = t.replace(m.group(0), " ", 1)
            self.phrases.append(m.group(0))
        self.end_time = None
        self.range_time = None
        m = _RANGE.search(t)
        if m:
            start = when._hour_minute(m[1], m[2], m[3])
            end = when._hour_minute(m[4], m[5], m[6])
            if start and end:
                self.range_time = f"{start[0]:02d}:{start[1]:02d}"
                self.end_time = f"{end[0]:02d}:{end[1]:02d}"
                t = t.replace(m.group(0), " ", 1)
                self.phrases.append(m.group(0))
        found = when.parse_phrase(t, ctx.now, ctx.settings)
        self.dates = found["dates"]
        self.time = self.range_time or found["time"]
        self.time_ref = None if self.range_time else found["time_ref"]
        self.time_text = found["time_text"]
        self.time_ref_text = found["time_ref_text"]
        self.notes += found["warnings"] + [d["note"] for d in self.dates if d.get("note")]
        self.phrases += [d["text"] for d in self.dates]
        if self.time_text and not self.range_time:
            self.phrases.append(self.time_text)
        if self.time_ref_text:
            self.phrases.append(self.time_ref_text)
        if past:
            self._to_past()
        self.rest = t

    def _previous(self, dow: int, strict: bool) -> date:
        day = self.ctx.today - timedelta(days=1 if strict else 0)
        while rc.dow(day) != dow:
            day -= timedelta(days=1)
        return day

    def _to_past(self) -> None:
        """"missed it on Sunday" means the last Sunday, not the next one."""
        for entry in self.dates:
            word = entry["text"].lower()
            if re.fullmatch(rf"(?:on\s+)?(?:{'|'.join(_WEEKDAYS)}|{'|'.join(when._WEEKDAY_SHORT)})", word):
                dow = when._weekday_index(word.split()[-1])
                day = self._previous(dow, strict=False)
                entry["date"] = rc.fmt_date(day)

    @property
    def date(self) -> str | None:
        return self.dates[-1]["date"] if self.dates else None

    def first_date(self) -> str | None:
        return self.dates[0]["date"] if self.dates else None

    def date_note(self, chosen: str | None = None) -> list[str]:
        """What the date phrase means, as the preview shows it: ``"next monday" = Mon 19 Oct``.
        Only when the sentence has exactly one date phrase."""
        if len(self.dates) != 1:
            return self.notes
        entry = self.dates[0]
        shown = when.fmt_day(rc.parse_date(chosen or entry["date"]))
        return [f'"{entry["text"]}" = {shown}', *[n for n in self.notes if n != f'"{entry["text"]}" = {shown}']]

    def leftover(self) -> str:
        """The clause without the dates, time, duration and weight phrases."""
        t = self.rest
        for phrase in sorted(set(self.phrases), key=len, reverse=True):
            t = t.replace(phrase, " ", 1)
        return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------------------
# Assessment words and titles
# --------------------------------------------------------------------------

_TYPE_PATTERNS = (
    (r"lab\s+(?:report|assignment)s?", "lab_report", "Lab report"),
    (r"project", "project", "Project"),
    (r"mid-?terms?(?:\s+exam)?", "midterm", "Midterm"),
    (r"final(?:\s+exam)?", "final", "Final"),
    (r"exam", "exam", "Exam"),
    (r"quiz(?:zes)?", "quiz", "Quiz"),
    (r"test", "quiz", "Test"),
    (r"presentation", "presentation", "Presentation"),
    (r"report", "lab_report", "Report"),
    (r"(?:assignment|homework|hw|pset|problem set)", "assignment", "Assignment"),
)
_ORDINAL_NUMBERS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "1st": 1, "2nd": 2, "3rd": 3,
                    "4th": 4, "5th": 5}
_NUMBER_WORD_ALT = "|".join(w for w in _UNITS if 1 <= _UNITS[w] <= 12)


def find_type(text: str):
    """``(type, title, start, end)`` of the assessment word in ``text`` ("quiz 3" -> quiz, "Quiz 3"), or None."""
    for pattern, kind, label in _TYPE_PATTERNS:
        m = re.search(rf"(?<![a-z])(?:(first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th)\s+)?({pattern})(?![a-z])"
                      rf"(?:\s+(?:number\s+|no\.?\s*|#\s*)?(\d{{1,2}}|{_NUMBER_WORD_ALT})(?![\d:/]))?", text)
        if m:
            number = _ORDINAL_NUMBERS.get(m[1] or "")
            if m[3]:
                number = int(m[3]) if m[3].isdigit() else _UNITS[m[3]]
            title = f"{label} {number}" if number else label
            return kind, title, m.start(), m.end()
    return None


# --------------------------------------------------------------------------
# Titles
# --------------------------------------------------------------------------

_ACRONYMS = {"ccna", "iso", "ai", "cv", "ieee", "os", "db", "dbms",
             "eng", "pdf", "usb", "3d"}
_EDGE_WORDS = {"a", "an", "the", "on", "at", "by", "for", "in", "of", "to", "and", "with", "about", "is", "are", "i", "my",
               "has", "have", "got", "there", "we", "also", "then", "that", "this", "it", "next", "due", "from", "until",
               "till", "before", "after", "around", "tonight", "today", "tomorrow", "new", "called", "named"}
_TASK_START = re.compile(
    r"^(?:i(?:'ve| have)? (?:need|have|got|want|must|should|ought) to |i gotta |i wanna |i'd better |"
    r"remind me to |remember to |don't let me forget to |"
    r"add (?:a |an )?(?:new )?(?:task|todo|to-?do|reminder)(?: to| for| called| named)?:? |add to (?:my )?(?:list|todo)(?: to)? |"
    r"new task:? |todo:? |to-?do:? |task:? |reminder:? |create (?:a |an )?(?:new )?(?:task)(?: to| for)? )")


def _cap(title: str) -> str:
    words = title.split()
    out = []
    for i, w in enumerate(words):
        bare = re.sub(r"[^a-z0-9]", "", w)
        if bare in _ACRONYMS or re.fullmatch(r"[a-z]{2,3}\d{3}", bare) or re.fullmatch(r"\d+[a-z]", bare) and bare == "3d":
            out.append(w.upper())
        elif i == 0:
            out.append(w[:1].upper() + w[1:])
        else:
            out.append(w)
    text = " ".join(out)
    text = re.sub(r"\b([A-Za-z]{2,3}) (\d{3}) ?(l)?\b", lambda m: f"{m[1].upper()} {m[2]}" + (" L" if m[3] else ""), text)
    return text[:actions.MAX_TEXT]


def _trim_edges(text: str) -> str:
    words = text.split()
    while words and words[0] in _EDGE_WORDS:
        words.pop(0)
    while words and words[-1] in _EDGE_WORDS:
        words.pop()
    return " ".join(words)


# --------------------------------------------------------------------------
# Matching words to tasks, assessments and events
# --------------------------------------------------------------------------

_STOP = {"a", "an", "the", "my", "of", "for", "to", "and", "on", "in", "at", "it", "that", "this", "its", "one", "item",
         "thing", "please", "about", "with", "from", "by", "up", "out", "is", "are", "was", "i", "me", "all", "now", "off",
         "back", "forward", "next", "date", "due", "deadline", "task", "tasks", "todo", "reminder", "event", "events"}
_REF = re.compile(r"\b(task|assessment|event|course)\s*#\s*(\d+)\b")


class Cand:
    def __init__(self, source: str, row: dict, ctx: Ctx):
        self.source = source
        self.row = row
        self.id = row["id"]
        course = ctx.by_id.get(row.get("course_id")) if row.get("course_id") else None
        self.course = course
        tokens = set(_words(row["title"]).split())
        if source == "assessment":
            tokens |= set(row["type"].replace("_", " ").split())
        if source == "task":
            tokens |= set(_words(row["category"]).split()) | set(_words(row["kind"].replace("_", " ")).split())
        if course:
            tokens |= set(_words(course["code"]).split()) | ctx.alias_words.get(course["id"], set())
        self.tokens = tokens
        self.title = row["title"]
        when_text = row.get("due") or row.get("start") or ""
        self.when = rc.parse_dt(when_text) if when_text else None
        self.label = self._label(ctx)

    def _label(self, ctx: Ctx) -> str:
        name = actions._named(self.course, self.title)
        if self.source == "task":
            due = f", due {when.fmt_day(self.when.date())}" if self.when else ""
            return f"Task: {self.title}{due}"
        if self.source == "assessment":
            return f"{name}, due {when.fmt_when(self.when)}" if self.when else name
        if self.row["recurrence"] == "weekly":
            return f"{name} (every week)"
        return f"Event: {name}, {when.fmt_day(self.when.date())}" if self.when else f"Event: {name}"

    def ref(self) -> str:
        return f"{self.source} #{self.id}"


def _token_match(query: str, cand_tokens: set[str]) -> bool:
    """Equal, a start of a longer word ("prep" in "prepare"), or a plural ("workshops")."""
    if query in cand_tokens:
        return True
    if len(query) < 4:
        return False
    return any(len(t) >= 4 and (t.startswith(query) or (query.startswith(t) and len(query) - len(t) <= 2))
               for t in cand_tokens)


def _query_tokens(text: str) -> tuple[list[str], str | None]:
    """Content words of ``text`` and a source hint ("task", "event", "deadline") if it has one."""
    hint = None
    if re.search(r"\b(?:tasks?|todos?|reminders?)\b", text):
        hint = "task"
    elif re.search(r"\bevents?\b", text):
        hint = "event"
    elif re.search(r"\bdeadlines?\b", text):
        hint = "assessment"
    tokens = [t for t in _words(text).split() if t not in _STOP]
    return tokens, hint


class Match:
    """Result of looking for what a phrase points at."""

    def __init__(self, one: Cand | None = None, many: list[Cand] | None = None, none: str | None = None):
        self.one, self.many, self.none = one, many or [], none


def match_targets(ctx: Ctx, words: str, cands: list[Cand], course: dict | None = None) -> Match:
    tokens, hint = _query_tokens(words)
    pool = [c for c in cands if (course is None or (c.course and c.course["id"] == course["id"]))]
    if course is not None and not pool:
        return Match(none=f"I don't see any open {course['code']} work to mark.")
    if hint:
        narrowed = [c for c in pool if c.source == hint]
        pool = narrowed or pool
    if not tokens:
        if course is None:
            return Match(none="Which one do you mean? Say its name, like \"move the reading task to Sunday\".")
        scored = pool
    else:
        scored = [c for c in pool if all(_token_match(t, c.tokens) for t in tokens)]
        if not scored:
            best = sorted(((sum(_token_match(t, c.tokens) for t in tokens) / len(tokens), c) for c in pool),
                          key=lambda pair: -pair[0])
            near = [c for score, c in best if score >= 0.5][:MAX_CHOICES]
            if near:
                return Match(many=near)
            return Match(none=f"I couldn't find anything in Compass that matches \"{' '.join(tokens)}\".")
    if not scored:
        label = f"{course['code']} " if course else ""
        return Match(none=f"I don't see any open {label}work that fits.")
    if len(scored) == 1:
        return Match(one=scored[0])
    exact = [c for c in scored if tokens and _words(c.title).split() == tokens]
    if len(exact) == 1:
        return Match(one=exact[0])
    scored.sort(key=lambda c: (c.when is None, c.when or datetime.max))
    return Match(many=scored[:MAX_CHOICES])


# --------------------------------------------------------------------------
# Intents
# --------------------------------------------------------------------------

_WHAT_NOW = re.compile(
    r"^(?:what (?:should|do|can|shall|am) i (?:do|work on|start(?: with)?|be doing|focus on)(?: now| next| first| today| tonight| right now)?"
    r"|what(?:'s| is) next|what now|what next|where (?:do|should) i (?:start|begin)"
    r"|what(?:'s| is) (?:the )?(?:plan|priority)(?: now| today| for today)?|what(?:'s| is) on (?:my )?(?:plan|list)(?: today)?"
    r"|what do i have to do(?: now| today)?)$")
_NORMAL_DAY = re.compile(r"\b(?:back to normal|normal day|normal mode|normal plan|cancel (?:the )?minimum(?: day)?|no more minimum|"
                         r"(?:i'?m|i am) (?:good|ok|okay|fine|better) now)\b")
_MVD = re.compile(r"\b(?:minimum (?:viable )?day|minimum viable|mvd|survival mode|wiped(?: out)?|exhausted|burn(?:t|ed) out|"
                  r"drained|fried)\b")
_NOT_DONE = re.compile(r"\b(?:didn't|did not|haven't|have not|hasn't|not|never|yet to)\s+(?:\w+\s+)?"
                       r"(?:submit(?:ted)?|finish(?:ed)?|complete(?:d)?|hand(?:ed)? in|turn(?:ed)? in|done)\b")
_NEGATION = re.compile(r"\b(?:not|never|didn't|did not|haven't|have not|hasn't|wasn't|isn't|aren't|yet to|no)\b")
_DONE = re.compile(r"\b(?:done with|finished|completed|wrapped up|done)\b")
_SUBMITTED = re.compile(r"\b(?:submitted|handed in|hand in|turned in|uploaded|sent in|delivered)\b")
_MISSED = re.compile(r"\b(?:missed|skipped|bunked|ditched|(?:wasn't|was not|weren't) (?:at|in|there for|present (?:at|in|for))|"
                     r"absent (?:from|for|in|at)|(?:didn't|did not) (?:go|attend|make it|come|show up)(?: to| for| at)?)\b")
_LATE = re.compile(r"\b(?:late (?:to|for|in|at)|was late|came late|arrived late|got there late)\b")
_MOVE = re.compile(r"^(?:i (?:want|need|have) to |i'?d like to )?(?:move|push|reschedule|postpone|shift|bump|delay)\b")
_TASK_VERB = re.compile(r"^(?:study|review|revise|read|practice|practise|prepare|prep|finish|work on|write|start|do|solve|"
                        r"catch up on|go over|go through|draft|plan|complete|submit|fix|clean|call|email|text|send|print|"
                        r"buy|ask|book|renew|pay|register|apply|memorize|memorise|learn)\b")
_EVENT_NOUN = re.compile(r"\b(?:meeting|appointment|workshop|interview|call|event|dinner|lunch|breakfast|coffee|visit|trip|"
                         r"conference|seminar|webinar|talk|session|hangout|party)\b")
_LEAD_VERB = re.compile(r"^(?:add|create|schedule|set up|book|put|note|log|record)\s+(?:in |on |a |an |the |my |new )*")


_BLOCK_WORDS = (r"(?:lab|labs|job|work|shift|lecture|lectures|class|classes|lesson)"
                r"(?!\s+(?:reports?|assignments?|quiz(?:zes)?|exam|due|deadlines?))")
_ONE_DAY = (r"(?:today'?s|tomorrow'?s|tonight'?s|this \w+'?s|next \w+'?s|"
            r"(?:sun|mon|tues|tue|wednes|wed|thurs|thu|fri|satur|sat)day'?s)")
_DAY_WORD = r"(?:today|tomorrow|tonight|this \w+|next \w+|(?:sun|mon|tues|tue|wednes|wed|thurs|thu|fri|satur|sat)day)"
_SKIP_BLOCK = re.compile(
    r"\b(?:not going to|won'?t (?:go|be going) to|will not go to|can'?t (?:go to|make)|cannot (?:go to|make)|"
    rf"skip(?:ping)?|cancel(?:ling|led)?|no)\s+(?:the |my |{_ONE_DAY} )?(?:[\w']+ ){{0,3}}?{_BLOCK_WORDS}")
_MOVE_BLOCK = re.compile(
    rf"^(?:i (?:want|need) to )?(?:move|push|shift|reschedule)\s+(?:the |my )?{_ONE_DAY}\s+(?:[\w']+ ){{0,2}}?{_BLOCK_WORDS}")
_MOVE_BLOCK_DAY = re.compile(
    rf"^(?:i (?:want|need) to )?(?:move|push|shift|reschedule)\s+(?:the |my )?(?:[\w']+ ){{0,2}}?{_BLOCK_WORDS}\s+"
    rf"(?:(?:from|on|for)\s+)?{_DAY_WORD}\b")
_RESTORE_BLOCK = re.compile(
    rf"\b(?:put|bring|add|get|set)\s+(?:the |my )?(?:{_ONE_DAY} )?(?:[\w']+ ){{0,3}}?{_BLOCK_WORDS}\s+back\b|"
    rf"\b(?:un-?skip|un-?cancel|restore|reinstate)\b.*{_BLOCK_WORDS}|"
    rf"\b(?:going to|go to|attending|attend|making it to|make it to)\s+(?:the |my )?(?:[\w']+ ){{0,3}}?{_BLOCK_WORDS}\b.*\bafter all\b")
_OCC_REF = re.compile(r"^(?:skip|move|restore)\s+event\s*#\s*\d+\s+\d{4}-\d{2}-\d{2}")
_MANY_DAYS = re.compile(r"(?<!at )(?<!after )\b(?:all|every|each|whole|entire|rest of)\b|\b(?:days|weeks)\b|\b(?:this|next) week\b")
OCCURRENCE_SOON = ("Compass changes one day of a weekly block at a time for now. Say which day, like \"skip today's lab\". "
                   "Nothing was changed.")


def _classify(ctx: Ctx, text: str, loose: bool = True) -> str | None:
    """The kind of thing a prepared clause asks for, or None. First match wins. ``loose`` adds the
    last-resort guesses (a time range is a block, a dated phrase is a task); splitting turns it off."""
    t = text
    if not t:
        return None
    if len(t.split()) <= 9 and _WHAT_NOW.match(t):
        return "what_now"
    if _NORMAL_DAY.search(t):
        return "normal_day"
    if _MVD.search(t):
        return "mvd"
    if _OCC_REF.match(t) or _RESTORE_BLOCK.search(t) or _SKIP_BLOCK.search(t) or _MOVE_BLOCK.match(t) \
            or _MOVE_BLOCK_DAY.match(t):
        return "occurrence"
    if _NOT_DONE.search(t):
        return "not_done"
    if _REF.search(t) and re.search(r"\b(?:move|push|reschedule|postpone|shift|bump|delay)\b", t):
        return "reschedule"
    if _SUBMITTED.search(t):
        return "submitted"
    if _DONE.search(t):
        return "done"
    if _MISSED.search(t) or _LATE.search(t):
        return "attendance"
    if _MOVE.match(t):
        return "reschedule"
    if _TASK_START.match(t) or _TASK_VERB.match(t):
        return "task"
    body = _LEAD_VERB.sub("", t)
    named = ctx.courses_in(body)
    if named and find_type(_cut(body, named)):
        return "assessment"
    if named and named[0]["course"]["kind"] == "lab" and re.search(r"\b(?:due|deadline)\b", t):
        return "assessment"
    if not named and (found := find_type(body)) and found[0] in ("quiz", "exam", "midterm", "final", "assignment"):
        return "assessment"
    if _EVENT_NOUN.search(t):
        return "event"
    if _LEAD_VERB.match(t):
        return "task"
    if not loose:
        return None
    if _RANGE.search(t):                                    # "lab work tomorrow from 3 to 6"
        return "event"
    found = when.parse_phrase(t, ctx.now, ctx.settings)
    if (found["dates"] or found["time"] or found["time_ref"]) and len(t.split()) >= 2:
        return "task"                                       # "gym tomorrow evening", "call the bank tomorrow"
    return None


def _cut(text: str, mentions: list[dict]) -> str:
    """``text`` with the course mentions blanked out (so "TS lab" is not read as a lab report)."""
    for m in sorted(mentions, key=lambda row: -row["start"]):
        text = text[:m["start"]] + " " * (m["end"] - m["start"]) + text[m["end"]:]
    return text


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------

class Out:
    """What one clause produced: items, or a reply, or a question with choices."""

    def __init__(self):
        self.items: list[dict] = []
        self.reply: str | None = None
        self.question: str | None = None
        self.choices: list[dict] = []        # [{label, text}] (text is the clause rewritten)

    def ask(self, question: str, choices=None) -> "Out":
        self.question = question
        self.choices = list(choices or [])[:MAX_CHOICES + 4]
        return self

    def say(self, reply: str) -> "Out":
        self.reply = reply
        return self

    def add(self, op: str, fields: dict, said: str, notes=None) -> "Out":
        self.items.append({"op": op, "fields": {k: v for k, v in fields.items() if v is not None}, "said": said[:actions.MAX_TEXT],
                           "notes": list(notes or [])})
        return self


def _time_fields(slots: Slots, default_today: bool = False) -> dict:
    out = {}
    if slots.time_ref:
        out["time_ref"] = slots.time_ref
    elif slots.time:
        out["time"] = slots.time
    return out


def _iso_text(day: str, slots: Slots) -> str:
    """A date (and time) in words the resolver reads back: ``2026-10-19 at 13:00`` or ``... after isha``."""
    extra = f" {slots.time_ref_text}" if slots.time_ref else (f" at {slots.time}" if slots.time else "")
    return f"{day}{extra}"


# ---- what_now / set_mode ---------------------------------------------------

def _what_now(ctx: Ctx, said: str, text: str) -> Out:
    return Out().add("what_now", {"said": said}, said)


def _set_mode(ctx: Ctx, said: str, text: str, mode: str) -> Out:
    slots = Slots(ctx, text)
    day = slots.first_date()
    fields = {"mode": mode, "date": day, "said": said}
    return Out().add("set_mode", fields, said, slots.date_note(day))


# ---- add_assessment --------------------------------------------------------

def _ask_course(ctx: Ctx, text: str, what: str, mentions=None) -> Out:
    pool = [m["course"] for m in mentions] if mentions else ctx.courses
    seen, choices = set(), []
    for c in pool:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        base = text
        if mentions:
            for m in sorted(mentions, key=lambda row: -row["start"]):
                base = base[:m["start"]] + " " * (m["end"] - m["start"]) + base[m["end"]:]
        choices.append({"label": f"{c['code']} {c['title']}", "text": f"{c['code'].lower()} {re.sub(r'  +', ' ', base).strip()}"})
    return Out().ask(f"Which course is {what}?", choices)


def _add_assessment(ctx: Ctx, said: str, text: str) -> Out:
    body = _LEAD_VERB.sub("", text)
    mentions = ctx.courses_in(body)
    if not mentions or len({m["course"]["id"] for m in mentions}) > 1:
        return _ask_course(ctx, body, "this", mentions)
    course = mentions[0]["course"]
    rest = _cut(body, mentions)
    kind = find_type(rest)
    slots = Slots(ctx, rest)
    if kind is not None:
        a_type, title, _, _ = kind
        if course["kind"] == "lab" and a_type == "lab_report" and title.startswith("Report"):
            title = "Lab " + title.lower()
    elif course["kind"] == "lab" and slots.dates:
        number = re.search(r"(?<![\d:/-])(\d{1,2})(?![\d:/])", slots.leftover())     # "lab 5 due sunday"
        a_type, title = "lab_report", "Lab report" + (f" {number[1]}" if number else "")
    else:
        return Out().say(_didnt_catch(ctx))
    if not slots.dates:
        return Out().ask(f"When is the {course['code']} {title.lower()}? Say the day, and the time if you know it.")
    day = slots.first_date()
    fields = {"course_id": course["id"], "type": a_type, "title": title, "date": day, "weight": slots.weight,
              **_time_fields(slots), "said": said}
    return Out().add("add_assessment", fields, said, slots.date_note(day))


# ---- add_task / add_event --------------------------------------------------

def _category_of(text: str, course: dict | None) -> str | None:
    if course:
        return "academic"
    if re.search(r"\bclub\b", text):
        return "club"
    if re.search(r"\b(?:ccna|iso|linkedin|resume|cv|career|certificate|certification)\b", text):
        return "career"
    if re.search(r"\b(?:research|ra work|ra hours|"
                 r"lab work|(?:the|my|our) lab)\b", text):
        return "research"
    if re.search(r"\bcompetition\b", text):
        return "competition"
    if re.search(r"\b(?:job|part[- ]time|gym|bank|"
                 r"errands?|groceries|haircut|family|doctor'?s appointment|dentist)\b", text):
        return "personal"
    return None


def _task_kind(title: str) -> str | None:
    first = title.lower().split()[0] if title.split() else ""
    if first in ("study", "review", "revise", "practice", "practise", "memorize", "memorise", "learn", "solve"):
        return "study"
    if first == "read":
        return "reading"
    return None


def _title_from(ctx: Ctx, text: str, mentions: list[dict], slots: Slots) -> str:
    """The words left once the dates and times are cut out. A course named by its code is
    written as the code ("SW 614"); a course named in words keeps the words."""
    body = text
    for m in sorted(mentions, key=lambda row: -row["start"]):
        replacement = m["course"]["code"].lower() if m["via"] == "code" else m["text"]
        body = body[:m["start"]] + replacement + body[m["end"]:]
    for phrase in sorted(set(slots.phrases), key=len, reverse=True):
        body = body.replace(phrase, " ", 1)
    body = re.sub(r"\s+", " ", body).strip()
    body, stripped = _TASK_START.subn("", body)
    if not stripped:
        body = re.sub(r"^(?:add|create|note|log|record)\s+(?:a |an |the |my |new )*", "", body)
    return _cap(_trim_edges(re.sub(r"\s+", " ", body).strip()))


_DEADLINE = re.compile(r"\b(?:by|due|deadline|before|until)\b")
_BLOCK_OUT = re.compile(r"^(?:block|reserve|set aside|book)\b")


def _add_task(ctx: Ctx, said: str, text: str) -> Out:
    mentions = ctx.courses_in(text)
    slots = Slots(ctx, text)
    if not _DEADLINE.search(text) and (slots.range_time or (_BLOCK_OUT.match(text) and slots.duration)):
        return _add_event(ctx, said, _BLOCK_OUT.sub("", text).strip())
    title = _title_from(ctx, text, mentions[:1] if mentions else [], slots)
    if not title:
        return Out().ask("What is the task?")
    course = mentions[0]["course"] if mentions else None
    day, notes = slots.first_date(), []
    if day is None and (slots.time or slots.time_ref):
        day = rc.fmt_date(ctx.today)
        notes.append("No day given, so I used today.")
    elif len(slots.dates) == 1:
        notes += slots.date_note(day)
    fields = {"title": title, "course_id": course["id"] if course else None, "category": _category_of(text, course),
              "date": day, **(_time_fields(slots) if day else {}), "estimate_min": slots.duration,
              "kind": _task_kind(title), "said": said}
    if len(mentions) > 1:
        notes.append(f"You named more than one course; I linked {course['code']}.")
    return Out().add("add_task", fields, said, notes)


def _add_event(ctx: Ctx, said: str, text: str) -> Out:
    body = _LEAD_VERB.sub("", text)
    mentions = ctx.courses_in(body)
    slots = Slots(ctx, body)
    all_day = bool(re.search(r"\ball[ -]day\b", body))
    title = _title_from(ctx, body.replace("all day", " ").replace("all-day", " "), mentions[:1], slots)
    title = re.sub(r"^(?:For|On) ", "", title).strip()
    title = title[:1].upper() + title[1:] if title else title
    if not title:
        return Out().ask("What is the event called?")
    notes = []
    day = slots.first_date()
    if day is None:
        day = rc.fmt_date(ctx.today)
        notes.append("No day given, so I used today.")
    elif len(slots.dates) == 1:
        notes += slots.date_note(day)
    if not all_day and not (slots.time or slots.time_ref):
        return Out().ask(f"What time is {title.lower() if title.split()[0].islower() else title}? Say it like \"at 5\", or \"all day\".")
    start = slots.time
    end = slots.end_time
    time_ref = slots.time_ref
    if slots.duration and end is None and not all_day:
        clock = start
        if clock is None and time_ref:
            try:
                clock = when.resolve_time_ref(time_ref, rc.parse_date(day), ctx.settings, "event")["time"]
                notes.append(when.resolve_time_ref(time_ref, rc.parse_date(day), ctx.settings, "event")["label"])
                start, time_ref = clock, None
            except ValueError:
                clock = None
        if clock:
            moment = datetime.combine(rc.parse_date(day), rc.parse_hm(clock)) + timedelta(minutes=slots.duration)
            end = f"{moment:%H:%M}" if moment.date() == rc.parse_date(day) else "23:59"
    course = mentions[0]["course"] if mentions else None
    category = _category_of(body, course)
    if re.search(r"\b(?:meeting|appointment|interview|call)\b", body):
        kind = "meeting"
    elif category == "research" or re.search(r"\b(?:job|work|shift)\b", body):
        kind = "work"
    else:
        kind = None
    fields = {"title": title, "date": day, "all_day": True if all_day else None, "time": None if all_day else start,
              "time_ref": None if all_day else time_ref, "end_time": None if all_day else end, "kind": kind,
              "course_id": course["id"] if course else None, "category": category, "said": said}
    return Out().add("add_event", fields, said, notes)


# ---- attendance ------------------------------------------------------------

def _refs(text: str) -> tuple[dict, str]:
    refs = {m[1]: int(m[2]) for m in _REF.finditer(text)}
    return refs, _REF.sub(" ", text)


def _attendance(ctx: Ctx, said: str, text: str) -> Out:
    refs, text = _refs(text)
    if refs.get("assessment") or refs.get("task"):
        return _mark_assessment(ctx, said, text, "missed", refs)
    status = "late" if _LATE.search(text) and not _MISSED.search(text) else "absent"
    mentions = ctx.courses_in(text)
    slots = Slots(ctx, _cut(text, mentions), past=True)
    explicit = slots.first_date()
    day = rc.parse_date(explicit) if explicit else ctx.today
    notes = slots.date_note(explicit)
    words = _cut(text, mentions)
    typed = find_type(words) or re.search(r"\bdeadline\b", words)
    if status == "absent" and typed and not refs.get("event"):
        return _mark_assessment(ctx, said, text, "missed")

    def item(event_id: int, label: str, the_day: date, extra=None) -> Out:
        return Out().add("mark_attendance", {"target": {"source": "event", "id": event_id}, "date": rc.fmt_date(the_day),
                                             "status": status, "said": said}, said, (extra or []) + notes)

    if refs.get("event"):
        return item(refs["event"], "", day)
    if not mentions:
        classes = [(c, occ) for c in ctx.courses for occ in ctx.occurrences(c, day)]
        if len(classes) == 1:
            return item(classes[0][1]["event_id"], "", day)
        if classes:
            return Out().ask(f"Which class on {when.fmt_day(day)}?", [
                {"label": f"{c['code']} {occ['start'][11:16]}", "text": f"{_verb(status)} event #{occ['event_id']} {rc.fmt_date(day)}"}
                for c, occ in classes])
        example = ctx.courses[0]["code"] if ctx.courses else "CS 101"
        return Out().say(f"I couldn't tell which class. Say it like \"missed {example} today\".")
    out = Out()
    for m in mentions:
        course = m["course"]
        occs = ctx.occurrences(course, day)
        if len(occs) == 1:
            piece = item(occs[0]["event_id"], "", day)
        elif len(occs) > 1:
            return Out().ask(f"{course['code']} has more than one class on {when.fmt_day(day)}. Which one?", [
                {"label": f"{actions._named(course, occ['title'])} {occ['start'][11:16]}",
                 "text": f"{_verb(status)} event #{occ['event_id']} {rc.fmt_date(day)}"} for occ in occs])
        elif explicit:
            piece = Out().say(f"{course['code']} has no class on {when.fmt_day(day)}.")
        else:
            recent = ctx.recent_class_days(course)
            if not recent:
                piece = Out().say(f"I don't see any {course['code']} classes in the calendar yet.")
            else:
                return Out().ask(f"{course['code']} has no class today. Which day did you mean?", [
                    {"label": f"{when.fmt_day(d)} {occ['start'][11:16]}",
                     "text": f"{_verb(status)} event #{occ['event_id']} {rc.fmt_date(d)}"} for d, occ in recent])
        if course["kind"] == "lab" and status == "absent" and not typed:
            doing = _lab_work(ctx, course)
            if doing and piece.items:
                return Out().ask(f"Do you mean the {course['code']} class, or its lab work?", [
                    {"label": f"Missed the class, {when.fmt_day(day)}", "text": f"{_verb(status)} event #{occs[0]['event_id']} {rc.fmt_date(day)}"},
                    *[{"label": f"Missed the deadline: {c.label}", "text": f"missed assessment #{c.id}"} for c in doing[:3]]])
        out.items += piece.items
        out.reply = out.reply or piece.reply
    return out


def _verb(status: str) -> str:
    return "late to" if status == "late" else "missed"


def _lab_work(ctx: Ctx, course: dict) -> list[Cand]:
    return [Cand("assessment", a, ctx) for a in ctx.assessments if a["course_id"] == course["id"]]


# ---- done / submitted / missed assessment ----------------------------------

def _candidates(ctx: Ctx, mode: str) -> list[Cand]:
    """What a phrase can point at, by what is being done to it."""
    engine_linked = {t["assessment_id"] for t in ctx.tasks if t["source"] == "engine" and t["assessment_id"]}
    upcoming = {a["id"] for a in ctx.assessments}
    tasks = [Cand("task", t, ctx) for t in ctx.tasks
             if not (t["assessment_id"] in upcoming and t["source"] == "engine" and mode in ("reschedule", "submitted", "missed"))]
    assessments = [Cand("assessment", a, ctx) for a in ctx.assessments]
    events = [Cand("event", e, ctx) for e in ctx.events]
    if mode == "reschedule":
        return tasks + assessments + [e for e in events if e.when]
    if mode == "done":
        submissions = [a for a in assessments if a.row["type"] in engine.SUBMISSION_TYPES]
        finish = {a.id for a in submissions}
        return [t for t in tasks if not (t.row["assessment_id"] in finish and t.row["source"] == "engine")] + submissions
    if mode in ("submitted", "missed"):
        return assessments + ([t for t in tasks if t.row["source"] != "engine"] if mode == "submitted" else [])
    return tasks + assessments


def _describe_item(cand: Cand, mode: str, said: str, status: str | None = None) -> tuple[str, dict]:
    if cand.source == "assessment":
        return "mark_assessment", {"target": {"source": "assessment", "id": cand.id}, "status": status or "submitted", "said": said}
    return "complete_task", {"target": {"source": "task", "id": cand.id}, "said": said}


def _finish(ctx: Ctx, said: str, text: str, mode: str) -> Out:
    """"done with X" (complete a task, or hand in a piece of graded work), "submitted X"."""
    refs, text = _refs(text)
    mentions = ctx.courses_in(text)
    course = mentions[0]["course"] if len({m["course"]["id"] for m in mentions}) == 1 else None
    if len({m["course"]["id"] for m in mentions}) > 1:
        return _ask_course(ctx, text, "this", mentions)
    verb = _SUBMITTED if mode == "submitted" else _DONE
    if (found := verb.search(text)) and _NEGATION.search(text[:found.start()]):
        return Out().say("That sounds like it isn't done yet, so I left it alone.")
    status = "submitted"
    return _resolve(ctx, said, text, mode, mentions, course, refs, status, verb)


def _resolve(ctx: Ctx, said: str, text: str, mode: str, mentions, course, refs: dict, status: str, verb) -> Out:
    cands = _candidates(ctx, mode)
    if refs:
        for source in ("task", "assessment"):
            if refs.get(source):
                chosen = next((c for c in cands + [Cand("task", t, ctx) for t in ctx.tasks] if c.source == source and c.id == refs[source]), None)
                if chosen is None:
                    return Out().say("That one isn't open any more.")
                op, fields = _describe_item(chosen, mode, said, status)
                return Out().add(op, fields, said)
    words = verb.sub(" ", _cut(text, mentions))
    words = _LEAD_IN.sub("", re.sub(r"\s+", " ", words)).strip()
    words = re.sub(r"^(?:i(?:'ve| have|'m| am)?\s+)+", "", words)
    found = match_targets(ctx, words, cands, course)
    if found.none:
        if course and not _query_tokens(words)[0]:
            return Out().say(f"I don't see any open {course['code']} work to mark.")
        return Out().say(found.none)
    if found.one:
        op, fields = _describe_item(found.one, mode, said, status)
        return Out().add(op, fields, said)
    return Out().ask("Which one do you mean?", [
        {"label": c.label, "text": f"{_status_verb(mode, status)} {c.ref()}"} for c in found.many])


def _status_verb(mode: str, status: str) -> str:
    if mode == "missed":
        return "missed"
    return "submitted" if mode == "submitted" else "done with"


def _mark_assessment(ctx: Ctx, said: str, text: str, status: str, refs: dict | None = None) -> Out:
    if refs is None:
        refs, text = _refs(text)
    mentions = ctx.courses_in(text)
    if len({m["course"]["id"] for m in mentions}) > 1:
        return _ask_course(ctx, text, "this", mentions)
    course = mentions[0]["course"] if mentions else None
    return _resolve(ctx, said, text, "missed", mentions, course, refs, status, _MISSED)


# ---- one day of a weekly block ----------------------------------------------

def _bare_time(text: str) -> str | None:
    """"to 5", "to 5:30 pm": the new start of a move when the resolver found no "at" time."""
    m = re.search(r"\bto\s+(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?![\d:])", text)
    if not m:
        return None
    found = when._hour_minute(m[1], m[2], m[3])
    return f"{found[0]:02d}:{found[1]:02d}" if found else None


def _occurrence(ctx: Ctx, said: str, text: str) -> Out:
    """Skip, move or put back ONE day of a weekly block ("skip today's lab", "move today's lab to 5 to 7",
    "no job this saturday", "put my lab back today"). The day is the one named (today by default)."""
    if _MANY_DAYS.search(text):
        return Out().say(OCCURRENCE_SOON)                   # several days at once is not built yet
    if _RESTORE_BLOCK.search(text) or text.startswith("restore "):
        action = "restore"
    elif _MOVE_BLOCK.match(text) or _MOVE_BLOCK_DAY.match(text) or text.startswith("move "):
        action = "move"
    else:
        action = "skip"
    refs, rest = _refs(text)
    mentions = ctx.courses_in(rest)
    slots = Slots(ctx, _cut(rest, mentions))
    dates = [d["date"] for d in slots.dates]
    day = rc.parse_date(dates[0]) if dates else ctx.today
    new_date = dates[1] if action == "move" and len(dates) > 1 else None
    new_time = new_end = None
    if action == "move":
        new_time = slots.time_ref or slots.time or _bare_time(rest)
        new_end = slots.end_time
    notes = slots.date_note(dates[0]) if dates else []
    words = " ".join([slots.leftover()] + [m["text"] for m in mentions])           # the course words were cut for the slots
    found = actions.resolve_occurrence(ctx.conn, ctx.now, words, day, action, new_time, new_end, new_date,
                                       event_id=refs.get("event"))
    if found["reply"]:
        return Out().say(found["reply"])
    if found["op"] is None:
        verb = {"skip": "skip", "move": "move", "restore": "put back"}[action]
        choices = []
        for c in found["candidates"]:
            clause = f"{action} event #{c['event_id']} {rc.fmt_date(day)}"
            if action == "move":
                clause += f" to {new_date or rc.fmt_date(day)}"
                if slots.time_ref:
                    clause += f" {slots.time_ref_text}"
                elif new_time:
                    clause += f" from {new_time} to {new_end}" if new_end else f" at {new_time}"
            choices.append({"label": f"{c['label']} {c['time']}", "text": clause})
        return Out().ask(f"Which one do you want to {verb} on {when.fmt_day(day)}?", choices)
    if action == "move" and not (new_time or new_date):
        return Out().ask(f"What time should I move {found['label']} on {when.fmt_day(day)} to?")
    return Out().add(found["op"], dict(found["fields"], said=said), said, notes)


# ---- reschedule ------------------------------------------------------------

def _reschedule(ctx: Ctx, said: str, text: str) -> Out:
    refs, text = _refs(text)
    mentions = ctx.courses_in(text)
    course = mentions[0]["course"] if len({m["course"]["id"] for m in mentions}) == 1 else None
    if len({m["course"]["id"] for m in mentions}) > 1:
        return _ask_course(ctx, text, "this", mentions)
    slots = Slots(ctx, _cut(text, mentions))
    day = slots.date
    cands = _candidates(ctx, "reschedule")
    chosen = None
    for source in ("task", "assessment", "event"):
        if refs.get(source):
            every = cands + [Cand("task", t, ctx) for t in ctx.tasks]
            chosen = next((c for c in every if c.source == source and c.id == refs[source]), None)
            if chosen is None:
                return Out().say("That one isn't open any more.")
    if chosen is None:
        words = slots.leftover()
        words = re.sub(r"^(?:i (?:want|need|have) to |i'd like to )?(?:move|push|reschedule|postpone|shift|bump|delay)\b", " ", words)
        words = re.sub(r"\b(?:to|until|till|for|on|by|back to|forward to|over to)\s*$", " ", words.strip())
        found = match_targets(ctx, words, cands, course)
        if found.none:
            return Out().say(found.none if _query_tokens(words)[0] else "Tell me which one to move, like \"move the reading task to Sunday\".")
        if found.many:
            rest = _iso_text(day, slots) if day else ""
            return Out().ask("Which one do you mean?", [
                {"label": c.label, "text": f"move {c.ref()}" + (f" to {rest}" if rest else "")} for c in found.many])
        chosen = found.one
    if day is None:
        return Out().ask(f"Move {chosen.title} to when?")
    fields = {"target": {"source": chosen.source, "id": chosen.id}, "date": day, **_time_fields(slots), "said": said}
    notes = slots.date_note(day)
    return Out().add("reschedule", fields, said, notes)


# --------------------------------------------------------------------------
# The entry point
# --------------------------------------------------------------------------

def _handle(ctx: Ctx, kind: str, said: str, text: str) -> Out:
    if kind == "what_now":
        return _what_now(ctx, said, text)
    if kind == "mvd":
        return _set_mode(ctx, said, text, "mvd")
    if kind == "normal_day":
        return _set_mode(ctx, said, text, "normal")
    if kind == "not_done":
        return Out().say("That sounds like it isn't done yet, so I left it alone.")
    if kind == "occurrence":
        return _occurrence(ctx, said, text)
    if kind == "attendance":
        return _attendance(ctx, said, text)
    if kind == "submitted":
        return _finish(ctx, said, text, "submitted")
    if kind == "done":
        return _finish(ctx, said, text, "done")
    if kind == "reschedule":
        return _reschedule(ctx, said, text)
    if kind == "assessment":
        return _add_assessment(ctx, said, text)
    if kind == "event":
        return _add_event(ctx, said, text)
    return _add_task(ctx, said, text)


def _segments(ctx: Ctx, raw: str) -> list[tuple[int, int, str]]:
    """``[(start, end, prepared)]``: the clauses of ``raw``. A sentence splits at "and" or "then" only
    when both sides are a request on their own ("quiz Monday at 1 and I missed SW 610")."""
    low = light(raw)
    out = []
    for a, b in _hard_splits(low):
        start = a
        for m in _CONJ.finditer(low, a, b):
            left, right = ctx.prep(raw[start:m.start()]), ctx.prep(raw[m.end():b])
            if left and right and _classify(ctx, left, loose=False) and _classify(ctx, right, loose=False):
                out.append((start, m.start()))
                start = m.end()
        out.append((start, b))
    return [(s, e, ctx.prep(raw[s:e])) for s, e in out if ctx.prep(raw[s:e])]


def _same(a: dict, b: dict) -> bool:
    strip = lambda item: (item["op"], {k: v for k, v in item["fields"].items() if k != "said"})
    return strip(a) == strip(b)


def _didnt_catch(ctx: Ctx) -> str:
    """What this parser can do, with an example built from the user's own first course when there is one."""
    example = f"{ctx.courses[0]['code']} quiz Monday at 1" if ctx.courses else "add task read chapter 3 by Friday"
    return DIDNT_CATCH.format(example=example)


def parse(text: str, conn, now: datetime) -> dict:
    """Understand ``text``. Returns ``{items, reply, question, choices}``:

    * ``items``: ``[{op, fields, said, notes}]`` in the flat shape of V3-DESIGN 2.2 (at most
      ``actions.MAX_ACTIONS``), ready for ``actions.create_proposal``. ``notes`` are plain
      remarks for the preview ("next monday" = Mon 19 Oct).
    * ``question`` and ``choices`` (``[{label, text}]``): the phrase fits several things, so
      nothing is proposed. ``text`` is the whole sentence with the unclear clause rewritten
      so that asking it again gives one answer. A question can have no choices ("When is it?").
    * ``reply``: a calm sentence when nothing could be proposed, or a remark about a clause
      that was skipped.
    """
    ctx = Ctx(conn, now)
    raw = text or ""
    segments = _segments(ctx, raw)
    out = {"items": [], "reply": None, "question": None, "choices": []}
    replies = []
    for index, (start, end, prepared) in enumerate(segments):
        kind = _classify(ctx, prepared)
        if kind is None:
            replies.append(_didnt_catch(ctx) if len(segments) == 1 else f"I didn't catch \"{raw[start:end].strip()}\".")
            continue
        said = raw[start:end].strip()
        result = _handle(ctx, kind, said, prepared)
        if result.question:
            rebuilt = []
            for choice in result.choices:
                pieces = [raw[s:e].strip() if i != index else choice["text"] for i, (s, e, _) in enumerate(segments)]
                rebuilt.append({"label": choice["label"], "text": " and ".join(p for p in pieces if p)})
            return {"items": [], "reply": None, "question": result.question, "choices": rebuilt}
        if result.reply:
            replies.append(result.reply)
        for item in result.items:
            if not any(_same(item, seen) for seen in out["items"]):
                out["items"].append(item)
    if len(out["items"]) > actions.MAX_ACTIONS:
        out["items"] = out["items"][:actions.MAX_ACTIONS]
        replies.append(f"I kept the first {actions.MAX_ACTIONS}. Say the rest again after you apply these.")
    if replies:
        out["reply"] = " ".join(dict.fromkeys(replies))
    return out
