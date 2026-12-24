"""First-run setup. A new database starts empty: no courses, tasks, people or events.

Only the default settings are written (so later releases can change a default without touching what the user chose)
and the ``seeded_at`` marker, which keeps an emptied database from being refilled. The first-run wizard in the
frontend (shown while the ``setup_done`` setting is false) asks for the user's own details.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from app import db
from app import recurrence as rc


def is_seeded(conn: sqlite3.Connection) -> bool:
    return db.get_meta(conn, "seeded_at") is not None


def seed(conn: sqlite3.Connection, now: datetime) -> bool:
    """Write the default settings. Does nothing and returns False if already done."""
    if is_seeded(conn):
        return False
    for key, value in db.SETTING_DEFAULTS.items():
        db.write_setting(conn, key, value)
    db.set_meta(conn, "seeded_at", rc.fmt_dt(now))
    return True
