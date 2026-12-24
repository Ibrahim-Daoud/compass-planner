"""The one place that knows the computer's time zone.

Every date and time in Compass is local wall time: naive ``YYYY-MM-DDTHH:MM`` strings in the
computer's own time zone (daylight saving included). Anything that needs a real offset (UTC
``Z`` times in calendar files, Unix timestamps from Moodle, the prayer-time calculation) goes
through this module, so tests can pin the zone with :func:`pinned` and nothing else in the
app has to know whether the zone is the operating system's or a fixed fake.

Setting the environment variable ``COMPASS_TZ_OFFSET_MINUTES`` (for example ``180``) pins a
fixed offset for the whole process, which is handy for development and for the test suite.
"""

from __future__ import annotations

import calendar
import contextlib
import os
import time
from datetime import datetime, timedelta, timezone, tzinfo

ZERO = timedelta(0)


class SystemZone:
    """The operating system's zone, daylight saving included."""

    name = None

    def offset_from_utc(self, utc: datetime) -> timedelta:
        """Offset (local minus UTC) in force at the naive UTC instant ``utc``."""
        try:
            stamp = calendar.timegm(utc.timetuple())
            local = datetime.fromtimestamp(stamp)
            return local - datetime.fromtimestamp(stamp, timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return self.current_offset()

    def offset_from_local(self, wall: datetime) -> timedelta:
        """Offset in force at the naive wall time ``wall`` (the first reading when it happens twice)."""
        try:
            return wall.replace(tzinfo=None).astimezone().utcoffset() or ZERO
        except (OverflowError, OSError, ValueError):
            return self.current_offset()

    def current_offset(self) -> timedelta:
        now = datetime.now(timezone.utc)
        return now.astimezone().utcoffset() or ZERO

    def label(self) -> str:
        return time.tzname[0] if time.tzname else ""


class FixedZone:
    """A constant offset: for tests, for ``COMPASS_TZ_OFFSET_MINUTES`` and for fakes."""

    def __init__(self, offset: timedelta | float, name: str | None = None):
        self.offset = offset if isinstance(offset, timedelta) else timedelta(hours=offset)
        self.name = name

    def offset_from_utc(self, utc: datetime) -> timedelta:
        return self.offset

    def offset_from_local(self, wall: datetime) -> timedelta:
        return self.offset

    def current_offset(self) -> timedelta:
        return self.offset

    def label(self) -> str:
        return self.name or ""


def _default_zone():
    raw = os.environ.get("COMPASS_TZ_OFFSET_MINUTES", "").strip()
    if raw:
        try:
            return FixedZone(timedelta(minutes=int(raw)))
        except ValueError:
            pass
    return SystemZone()


_zone = _default_zone()


def set_zone(zone) -> None:
    """Replace the zone for the whole process (tests). ``None`` goes back to the default."""
    global _zone
    _zone = zone if zone is not None else _default_zone()


def get_zone():
    return _zone


@contextlib.contextmanager
def pinned(zone):
    """``with pinned(FixedZone(3)):`` uses ``zone`` inside the block, then restores the previous one."""
    global _zone
    before = _zone
    _zone = zone if not isinstance(zone, (int, float)) else FixedZone(zone)
    try:
        yield _zone
    finally:
        _zone = before


# --------------------------------------------------------------------------
# Conversions (all naive values; "local" is wall time in the zone, "utc" is naive UTC)
# --------------------------------------------------------------------------

def utc_offset_at_local(wall: datetime) -> timedelta:
    return _zone.offset_from_local(wall)


def to_utc(wall: datetime) -> datetime:
    """Naive local wall time -> naive UTC."""
    return wall.replace(tzinfo=None) - _zone.offset_from_local(wall)


def from_utc(utc: datetime) -> datetime:
    """Naive UTC -> naive local wall time."""
    utc = utc.replace(tzinfo=None)
    return utc + _zone.offset_from_utc(utc)


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def now() -> datetime:
    """Current local wall time as a naive datetime, truncated to the minute."""
    return from_utc(now_utc()).replace(second=0, microsecond=0)


def from_timestamp(stamp: float) -> datetime:
    """Unix timestamp -> naive local wall time."""
    return from_utc(datetime.fromtimestamp(stamp, timezone.utc).replace(tzinfo=None))


def to_timestamp(wall: datetime) -> float:
    """Naive local wall time -> Unix timestamp."""
    return calendar.timegm(to_utc(wall).timetuple()) + wall.microsecond / 1e6


def offset_label(when: datetime | None = None) -> str:
    """``UTC+03:00`` or ``UTC-04:00`` for the zone at ``when`` (default now)."""
    offset = _zone.offset_from_local(when) if when is not None else _zone.current_offset()
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def zone_description(when: datetime | None = None) -> dict:
    """``{offset, name, label}`` for the settings page: ``UTC+03:00``, the OS zone name, and both together."""
    offset = offset_label(when)
    name = (_zone.label() or "").strip()
    return {"offset": offset, "name": name, "label": f"{offset} ({name})" if name else offset}


class LocalTz(tzinfo):
    """A tzinfo for the computer's zone (daylight saving aware), for ``datetime.fromtimestamp(x, LOCAL)``
    and ``dt.replace(tzinfo=LOCAL).timestamp()``."""

    def utcoffset(self, dt):
        return None if dt is None else _zone.offset_from_local(dt.replace(tzinfo=None))

    def dst(self, dt):
        return ZERO

    def tzname(self, dt):
        return offset_label(dt.replace(tzinfo=None) if dt is not None else None)

    def fromutc(self, dt):
        naive = dt.replace(tzinfo=None)
        return (naive + _zone.offset_from_utc(naive)).replace(tzinfo=self)

    def __repr__(self):
        return "LocalTz()"


LOCAL = LocalTz()
