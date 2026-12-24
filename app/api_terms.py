"""Routes for terms (docs/ARCHITECTURE.md section 4). The logic is in ``app/terms.py``."""

from __future__ import annotations

from app import db, engine, terms
from app.api import route


def _today(rq):
    return engine.logical_date(rq.now, db.get_settings(rq.conn))


@route("GET", r"/api/terms")
def h_terms(rq):
    return terms.overview(rq.conn, _today(rq))


@route("GET", r"/api/terms/preview")
def h_terms_preview(rq):
    return terms.preview(rq.conn, _today(rq), rq.query.get("old_end"))


@route("POST", r"/api/terms/rollover")
def h_terms_rollover(rq):
    """Copy the database first (``before-term-*``), then roll over. Restoring that copy is the undo.
    A refused request makes no copy, so it cannot push the real one out."""
    body = rq.json()
    terms.check_rollover(rq.conn, rq.now, body)
    rq.conn.commit()
    backup = db.backup_database(rq.app.db_path, rq.app.backups_dir, rq.now, keep=5, prefix="before-term")
    return dict(terms.rollover(rq.conn, rq.now, body), backup=str(backup))
