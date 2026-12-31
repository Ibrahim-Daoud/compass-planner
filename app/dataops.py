"""Whole-database operations: download a backup, restore from one, and adopt an install made before the setup wizard.

Restore never swaps the live file. The uploaded database is checked, a safety copy of the current data is kept in the
backups folder, and the content is copied into the live database with SQLite's backup API (so a running connection
never has its file replaced, which Windows would refuse anyway).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from app import db

#: Tables a file must have to count as a Compass database: those of schema version 1, checked before the file is
#: upgraded. Written out, not read from ``db.TABLES``, so a table added later does not refuse every older backup.
REQUIRED_TABLES = frozenset((
    "courses", "events", "attendance", "assessments", "tasks", "day_plans", "focus_sessions", "people", "decisions",
    "flashcards", "reviews", "opportunities", "resources", "settings", "meta"))
SQLITE_MAGIC = b"SQLite format 3\x00"


class RestoreError(Exception):
    pass


def snapshot_bytes(db_path) -> bytes:
    """A consistent copy of the database as bytes, taken with SQLite's online backup (WAL safe). The copy is
    rebuilt (``VACUUM``): a page copy still holds the text of deleted records, and this file gets passed on."""
    fd, tmp = tempfile.mkstemp(suffix=".db", prefix="compass-dl-")
    os.close(fd)
    try:
        src = sqlite3.connect(str(db_path))
        try:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
                dst.execute("VACUUM")
            finally:
                dst.close()
        finally:
            src.close()
        return Path(tmp).read_bytes()
    finally:
        _remove(tmp)


def _remove(path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.unlink(str(path) + suffix)
        except OSError:
            pass


def check_database(path) -> int:
    """Raise ``RestoreError`` unless ``path`` is an intact Compass database this version can read.
    Returns its schema version."""
    try:
        # Quoted: in a URI a "#" or "%41" in the path (a user name can hold either) would be read as URI syntax.
        conn = sqlite3.connect(f"file:{quote(Path(path).as_posix(), safe='/:')}?mode=ro", uri=True)
    except sqlite3.Error:
        raise RestoreError("That file could not be opened.") from None
    try:
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RestoreError("That file is damaged (it failed SQLite's integrity check).")
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError:
            raise RestoreError("That is not a Compass backup file.") from None
        missing = REQUIRED_TABLES - names
        if missing:
            raise RestoreError("That is not a Compass database (missing: " + ", ".join(sorted(missing)[:4]) + ").")
        if version < 1:
            raise RestoreError("That file has no Compass schema version, so it is not a Compass backup.")
        if version > db.SCHEMA_VERSION:
            raise RestoreError("That backup was made by a newer version of Compass. Update Compass first.")
        return version
    finally:
        conn.close()


#: SQLite's own bookkeeping tables, by their exact names. A name that merely looks internal proves nothing: a
#: hand-made file can call a trigger ``sqliteXevil`` or even ``sqlite_evil``, and SQLite runs it all the same.
_INTERNAL_TABLES = frozenset({"sqlite_sequence", "sqlite_stat1", "sqlite_stat2", "sqlite_stat3", "sqlite_stat4"})
#: Words that change how a table treats rows. Compared by count, not the whole CREATE TABLE text: columns added by
#: an upgrade sit at the end, and some older defaults differ, in files Compass itself made.
_SHAPE_WORDS = re.compile(r"\b(AUTOINCREMENT|CHECK|COLLATE|CONFLICT|DEFERRABLE|GENERATED|STRICT|UNIQUE|WITHOUT)\b")
#: Comments and quoted text, taken in one pass from the left: a quote inside a comment must not start a string.
_NOT_WORDS = re.compile(r"""'[^']*'|"[^"]*"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?(?:\*/|\Z)""", re.DOTALL)
_CODE = re.compile(r"\s*CREATE\s+(TEMP\w*\s+)?(TRIGGER|VIEW)\b", re.IGNORECASE)


def _objects(conn: sqlite3.Connection) -> dict:
    """``{(type, name): sql}`` of everything in the file but SQLite's own tables."""
    return {(kind, name): sql or "" for kind, name, sql in conn.execute("SELECT type, name, sql FROM sqlite_master")
            if not (kind == "table" and name in _INTERNAL_TABLES and str(sql).startswith("CREATE TABLE "))}


def _shape(conn: sqlite3.Connection, kind: str, name: str, sql: str):
    """What of an object has to match Compass's own. Tables: columns (name, type, not null, key, hidden), foreign
    keys and constraint words. Anything else: its SQL."""
    if kind != "table":
        return " ".join(sql.split())
    columns = frozenset((r[1], r[2].upper(), r[3], r[5], r[6]) for r in
                        conn.execute("SELECT * FROM pragma_table_xinfo(?)", (name,)))
    keys = frozenset(tuple(r)[2:] for r in conn.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,)))
    words = sorted(_SHAPE_WORDS.findall(_NOT_WORDS.sub(" ", sql).upper()))
    return columns, keys, tuple(words)


def expected_schema() -> tuple:
    """``(shapes, code)`` of a freshly created database: ``shapes`` is ``{(type, name): shape}``, the only objects a
    restored file may contain; ``code`` the triggers and views Compass creates itself, as ``(type, name, sql)``."""
    fd, tmp = tempfile.mkstemp(suffix=".db", prefix="compass-schema-")
    os.close(fd)
    try:
        conn = db.connect(tmp)
        try:
            db.migrate(conn)
            objects = _objects(conn)
            shapes = {(kind, name): _shape(conn, kind, name, sql) for (kind, name), sql in objects.items()}
            code = {(kind, name, sql) for (kind, name), sql in objects.items() if kind in ("trigger", "view")}
            return shapes, code
        finally:
            conn.close()
    finally:
        _remove(tmp)


def _refuse(objects) -> None:
    names = ", ".join(sorted(f"{kind} {name}" for kind, name in objects)[:4])
    raise RestoreError("That backup contains things Compass never creates (" + names + "), so it was refused.")


def _refuse_code(conn: sqlite3.Connection, own: set) -> None:
    """Triggers and views run by themselves, so any but Compass's own is refused, whatever it is called. Runs before
    the file is migrated, so none of them ever fires."""
    found = [(kind, name) for (kind, name), sql in _objects(conn).items()
             if (kind in ("trigger", "view") or _CODE.match(sql)) and (kind, name, sql) not in own]
    if found:
        _refuse(found)


def _check_shape(conn: sqlite3.Connection, shapes: dict) -> None:
    objects = _objects(conn)
    extra = set(objects) - set(shapes)
    if extra:
        _refuse(extra)
    wrong = [name for (kind, name), shape in shapes.items()
             if (kind, name) not in objects or _shape(conn, kind, name, objects[kind, name]) != shape]
    if wrong:
        raise RestoreError("That backup is not laid out the way Compass makes it (" + ", ".join(sorted(wrong)[:4])
                           + "), so it was refused.")


def clean_settings(conn: sqlite3.Connection) -> list:
    """Re-validate every settings row of a restored file. Unknown keys and values that fail their validator are
    dropped (the default applies). Returns the keys that were dropped or rewritten."""
    changed = []
    for key, raw in conn.execute("SELECT key, value FROM settings").fetchall():
        try:
            value = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            value = _BAD
        if key not in db.SETTING_DEFAULTS:
            value = _BAD
        elif key in db.SETTING_VALIDATORS and value is not _BAD:
            try:
                value = db.SETTING_VALIDATORS[key](value)
            except db.ValidationError:
                value = _BAD
        if value is _BAD:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            changed.append(key)
        else:
            text = json.dumps(value, ensure_ascii=False)
            if text != raw:
                conn.execute("UPDATE settings SET value = ? WHERE key = ?", (text, key))
                changed.append(key)
    return changed


_BAD = object()


def _is_network_folder(value) -> bool:
    """A UNC or NT path, or not text at all. Judged as a string: nothing is looked up."""
    if not isinstance(value, str):
        return True
    text = value.strip().replace("/", "\\")
    return text.startswith(("\\\\", "\\??\\"))


def clear_network_folders(conn: sqlite3.Connection) -> bool:
    """For a restored file only: forget course folders and allowed roots on another computer, because Windows offers
    the user's sign-in to whatever host a path names as soon as it is looked at. Returns whether any was cleared.
    Typing such a folder in by hand stays allowed."""
    ids = [(row[0],) for row in conn.execute("SELECT id, folder_path FROM courses") if _is_network_folder(row[1])]
    conn.executemany("UPDATE courses SET folder_path = '' WHERE id = ?", ids)
    row = conn.execute("SELECT value FROM settings WHERE key = 'allowed_roots'").fetchone()
    roots = json.loads(row[0]) if row else []          # already validated by clean_settings: a list of text
    kept = [root for root in roots if not _is_network_folder(root)]
    if kept != roots:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'allowed_roots'",
                     (json.dumps(kept, ensure_ascii=False),))
    return bool(ids) or kept != roots


def _prepare(tmp, page_size: int) -> bool:
    """Migrate and vet the uploaded copy (never the live file). Raises ``RestoreError``. Returns whether network
    folders were cleared from it."""
    check_database(tmp)
    try:
        shapes, code = expected_schema()
        conn = db.connect(tmp)
        try:
            _refuse_code(conn, code)
            db.migrate(conn)
            _check_shape(conn, shapes)
            clean_settings(conn)
            cleared = clear_network_folders(conn)
            conn.commit()
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RestoreError("That file is damaged after upgrading it.")
            # Plain (non-WAL) file with the live page size, so SQLite's backup into the live database cannot refuse it.
            conn.execute("PRAGMA journal_mode = DELETE")
            if page_size:
                conn.execute(f"PRAGMA page_size = {int(page_size)}")
            conn.execute("VACUUM")
            return cleared
        finally:
            conn.close()
    except RestoreError:
        raise
    except (sqlite3.Error, RuntimeError):
        raise RestoreError("That file could not be upgraded to this version of Compass, so nothing was changed.") from None


def restore(db_path, backups_dir, content: bytes, now: datetime) -> dict:
    """Replace the database with ``content`` (the bytes of a Compass database). Returns what to tell the user.
    The upload is copied to a temp file, migrated and vetted there, and only then copied into the live database."""
    if not content.startswith(SQLITE_MAGIC):
        raise RestoreError("That is not a Compass backup file.")
    fd, tmp = tempfile.mkstemp(suffix=".db", prefix="compass-restore-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        try:
            live = sqlite3.connect(str(db_path), timeout=15)
            try:
                page_size = live.execute("PRAGMA page_size").fetchone()[0]
            finally:
                live.close()
        except sqlite3.Error:
            page_size = 0
        cleared = _prepare(tmp, page_size)
        try:
            safety = db.backup_database(db_path, backups_dir, now, keep=14)
        except sqlite3.Error:
            raise RestoreError("Your data file is too damaged to copy first, so nothing was changed. Quit Compass "
                               "and open it again: it will say how to put a backup in by hand.") from None
        try:
            dest = sqlite3.connect(str(db_path), timeout=15)
            try:
                src = sqlite3.connect(tmp)
                try:
                    src.backup(dest)
                finally:
                    src.close()
                dest.commit()
            finally:
                dest.close()
        except sqlite3.Error:
            raise RestoreError("Compass could not copy that backup in, so nothing was changed. "
                               f"Your data is also in {safety}.") from None
    finally:
        _remove(tmp)
    note = (" A network folder in that backup was not restored; add it again by hand if you trust it."
            if cleared else "")
    return {"restored": True, "safety_copy": str(safety),
            "message": "Restored. Your previous data was copied to the backups folder first. "
                       "Reload Compass (or restart it) to see the restored data." + note}


def adopt_existing(conn: sqlite3.Connection) -> bool:
    """An install made before the setup wizard existed: it already holds the user's data, so do not run the wizard
    and keep every optional module it had visible (Work hours came later and stays off). Only acts when ``setup_done`` was never stored and courses exist."""
    stored = conn.execute("SELECT 1 FROM settings WHERE key = 'setup_done'").fetchone()
    if stored:
        return False
    if conn.execute("SELECT count(*) FROM courses").fetchone()[0] == 0:
        return False
    db.write_setting(conn, "setup_done", True)
    db.write_setting(conn, "modules", {key: key != "work" for key in db.DEFAULT_MODULES})
    return True
