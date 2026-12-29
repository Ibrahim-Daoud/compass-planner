"""Builders for engine data used across the backend tests."""

import copy
from datetime import datetime

from app import db, engine, localtime

# Every test runs in UTC+3 unless it pins another zone (see ``localtime.pinned``).
if isinstance(localtime.get_zone(), localtime.SystemZone):
    localtime.set_zone(localtime.FixedZone(3, "Test Standard Time"))

# What the engine tests were written against (a Sunday-to-Thursday week, late sleep, a term end). The app's own
# defaults are neutral now (tests/test_defaults.py).
LEGACY_ENGINE_SETTINGS = {"wake_time": "08:00", "sleep_time": "00:30", "class_days": [0, 1, 2, 3, 4], "week_start": 0,
                          "term_end": "2026-12-17", "review_day": 6,
                          "weekly_targets": {"academic_blocks": [5, 8], "club_blocks": [2, 3], "skill_sessions": [1, 1],
                                             "planning_min": 15},
                          "career": {"goals": [], "habit": {"name": "Spanish", "minutes_per_week": 25}}}

# A Sunday (day-of-week 0), mid-morning local time.
NOW = datetime(2026, 10, 18, 9, 0)


def damage_a_page(path):
    """Overwrite one page of a database so it still opens and reads, but fails ``PRAGMA quick_check``."""
    conn = db.connect(path)
    with conn:
        conn.execute("CREATE TABLE IF NOT EXISTS scratch_damage (x TEXT)")
        conn.execute("INSERT INTO scratch_damage VALUES ('x')")
    page = conn.execute("PRAGMA page_size").fetchone()[0]
    root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'scratch_damage'").fetchone()[0]
    conn.execute("PRAGMA journal_mode = DELETE")              # everything into the one file
    conn.close()
    with open(path, "r+b") as handle:
        handle.seek((root - 1) * page)
        handle.write(b"\xff" * page)


def mk_settings(**over):
    s = copy.deepcopy(engine.DEFAULT_SETTINGS)
    s.update(LEGACY_ENGINE_SETTINGS)
    s.update(over)
    return s


def use_legacy_settings(conn):
    """Store the old Sunday-to-Thursday week, late sleep and term end in a bare test database."""
    for key, value in LEGACY_ENGINE_SETTINGS.items():
        db.write_setting(conn, key, value)


def mk_course(cid, code="SW 614", **kw):
    base = dict(id=cid, code=code, title=code + " title", kind="lecture", instructor="", crn="",
                credits=3, color="#336699", folder_path="", absences_baseline=None,
                absence_limit=None, dn_warnings=0, standing="unknown", current_grade=None,
                standing_note="", archived=0)
    base.update(kw)
    return base


def mk_task(tid, **kw):
    base = dict(id=tid, title=f"Task {tid}", category="academic", course_id=None,
                assessment_id=None, kind="other", due=None, consequence=2, estimate_min=25,
                status="todo", planned_date=None, owner=None, optional=0, recur="none",
                recur_dow=None, notes="", reschedule_count=0, source="manual",
                completed_at=None, created_at="2026-10-01T08:00", updated_at="2026-10-01T08:00")
    base.update(kw)
    return base


def mk_event(eid, **kw):
    base = dict(id=eid, title=f"Event {eid}", category="", course_id=None, kind="event",
                start="2026-10-18T10:00", end="2026-10-18T11:00", all_day=0, recurrence="none",
                days_of_week=None, repeat_until=None, location="", notes="", confirmed=1,
                required=0)
    base.update(kw)
    return base


def mk_assessment(aid, course_id, **kw):
    base = dict(id=aid, course_id=course_id, type="quiz", title=f"Quiz {aid}",
                due="2026-10-25T23:59", weight=None, status="upcoming", score=None,
                max_score=None, recoverable="unknown", recovery_action="", notes="", uid=None)
    base.update(kw)
    return base


def mk_data(**kw):
    data = dict(settings=mk_settings(), courses=[], events=[], attendance=[], assessments=[],
                tasks=[], day_plans={}, focus_sessions=[], decisions=[], people=[])
    data.update(kw)
    return data


RIYADH_LOC = (24.7136, 46.6753)       # (lat, lon); Umm al-Qura is the method the older prayer tests assume


def riyadh_times(day):
    """Prayer times for Riyadh by Umm al-Qura, the reference the older tests were written against."""
    from app import prayer
    return prayer.times_for(day, RIYADH_LOC, "umm_al_qura")


class RuleZone:
    """A fake daylight-saving zone: ``std`` offset, ``dst`` offset between two UTC instants (naive).
    US Eastern 2026: RuleZone(-5, -4, datetime(2026, 3, 8, 7), datetime(2026, 11, 1, 6))."""

    def __init__(self, std, dst, dst_start_utc, dst_end_utc, name="Fake Eastern Time"):
        from datetime import timedelta
        self.std, self.dst = timedelta(hours=std), timedelta(hours=dst)
        self.start, self.end, self.name = dst_start_utc, dst_end_utc, name

    def offset_from_utc(self, utc):
        return self.dst if self.start <= utc < self.end else self.std

    def offset_from_local(self, wall):
        return self.dst if self.start + self.std <= wall < self.end + self.dst else self.std

    def current_offset(self):
        return self.std

    def label(self):
        return self.name


def us_eastern():
    from datetime import datetime
    return RuleZone(-5, -4, datetime(2026, 3, 8, 7), datetime(2026, 11, 1, 6))
