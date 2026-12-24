"""Notifications Compass wants to show (V3-DESIGN D14, D16).

``notify`` records the message in the ``notifications`` table. ``app/alerts.py`` reads the rows with ``shown_at`` empty (the
functions at the end of this file), shows them as Windows notifications and stamps ``shown_at`` and ``result``. Nothing here talks to
Windows.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from app.recurrence import fmt_dt

MAX_TITLE = 120
MAX_BODY = 400


def _short(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def notify(title: str, body: str, kind: str, ref: str | None = None, *, conn: sqlite3.Connection,
           now: datetime) -> int:
    """Record one notification and return its id. The caller owns the transaction (no commit here), so a
    notification written inside an apply is rolled back with it."""
    cur = conn.execute(
        "INSERT INTO notifications (created_at, kind, title, body, ref) VALUES (?, ?, ?, ?, ?)",
        (fmt_dt(now), kind, _short(title, MAX_TITLE), _short(body, MAX_BODY), ref))
    return cur.lastrowid


# --------------------------------------------------------------------------
# Showing them (V3-DESIGN D16): app/alerts.py reads the rows below and calls Windows
# --------------------------------------------------------------------------

#: ``result`` of a row: shown, skipped (nobody needs it any more), or "failed: <why>" (Windows would not show it).
SHOWN = "shown"
SKIPPED = "skipped"


def unshown(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """Rows nobody has dealt with yet (``shown_at`` empty), oldest first."""
    rows = conn.execute("SELECT * FROM notifications WHERE shown_at IS NULL ORDER BY id LIMIT ?", (limit,))
    return [dict(r) for r in rows]


def mark(conn: sqlite3.Connection, notification_id: int, result: str, now: datetime) -> None:
    """Stamp a row as dealt with. The caller commits."""
    conn.execute("UPDATE notifications SET shown_at = ?, result = ? WHERE id = ?",
                 (fmt_dt(now), _short(result, 200), notification_id))


def has_ref(conn: sqlite3.Connection, kind: str, ref: str) -> bool:
    return conn.execute("SELECT 1 FROM notifications WHERE kind = ? AND ref = ? LIMIT 1", (kind, ref)).fetchone() is not None


def recent(conn: sqlite3.Connection, limit: int = 6) -> list[dict]:
    """The latest notifications that were or will be shown (skipped ones are not worth listing), newest first."""
    rows = conn.execute("SELECT id, created_at, kind, title, body, shown_at, result FROM notifications "
                        "WHERE result IS NULL OR result != ? ORDER BY id DESC LIMIT ?", (SKIPPED, limit))
    return [dict(r) for r in rows]
