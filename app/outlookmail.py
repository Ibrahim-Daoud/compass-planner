"""Exam news from classic Outlook, read locally and read only (V3-DESIGN 4.4, D12, D15).

``tools/outlook_read.ps1`` is the only code that touches Outlook. It runs as one fixed command with two integers, in a
process of its own with a time limit, and prints JSON. This module runs it, turns the answer into messages, drops mail
that cannot matter and hands the rest to ``announce.process`` (the same checks as for Moodle announcements).

Who is trusted (D15, D18): mail from Moodle itself, mail from a teacher of one of the user's courses (the sender's name matches
``courses.instructor``), and mail from any other readable sender whose subject or body names one of the user's course
codes (then it is about those courses). A sender is readable when the address is on one of the ``trusted_email_domains``
setting (empty by default) or equals an email saved on a person (``people.email``). A readable sender who names no course
is read but only ever produces proposals. Everyone else is
skipped without being read by the model. The mail itself is never stored: a seen list of hashed ids is.

``tick`` is called by the daily check's thread; ``start_check`` is the *Check email now* button. Both go through ``check``,
which records what happened in ``meta.email_status`` for Settings and the Today card. Nothing here needs a real Outlook in
tests: the script runner and the registry check are parameters.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from app import announce, db, icsio, moodledaily, paths
from app.recurrence import fmt_dt, parse_dt

log = logging.getLogger("compass.email")

SCRIPT = paths.tools_dir() / "outlook_read.ps1"
TIMEOUT_SECONDS = 120
EVERY_MINUTES = 30                  # D18: was every 6 hours
STATUS_META = "email_status"
MOODLE_SENDER = re.compile(r"no-?reply|moodle", re.I)
TITLES = {"dr", "prof", "professor", "eng", "mr", "ms", "mrs", "miss", "doctor"}
EXIT_MESSAGES = {
    10: ("not_installed", "Classic Outlook isn't installed, so email updates are off. You can still paste an email into Tell Compass."),
    11: ("no_profile", "Classic Outlook has no mail profile yet. Open it once and add your university account."),
    12: ("blocked", "Outlook asked for permission; nothing was read. Compass will try again at the next check."),
    13: ("catching_up", "Outlook was still catching up with the mailbox. Compass will try again at the next check."),
}
NEW_OUTLOOK_MESSAGE = ("Classic Outlook has been switched to the new Outlook. Turn the toggle off in the new Outlook "
                       "to use email updates.")


# --------------------------------------------------------------------------
# Running the script
# --------------------------------------------------------------------------

def command(days: int, max_items: int, count_only: bool = False) -> list[str]:
    """The one command Compass runs. Only two checked integers (and a flag) are ever put in it."""
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 14:
        raise ValueError("days must be a whole number from 1 to 14")
    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= 500:
        raise ValueError("max_items must be a whole number from 1 to 500")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
            "-Days", str(days), "-Max", str(max_items)]
    return args + ["-CountOnly"] if count_only else args


def run_script(days: int, max_items: int, count_only: bool = False, runner=subprocess.run) -> dict:
    """``{ok: True, data}`` or ``{ok: False, outcome, message}``. Never raises."""
    if runner is subprocess.run and sys.platform != "win32":      # Outlook and PowerShell are Windows-only
        return {"ok": False, "outcome": "not_available", "message": "Email updates from Outlook are not available on this system."}
    args = command(days, max_items, count_only)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        done = runner(args, capture_output=True, timeout=TIMEOUT_SECONDS, shell=False, creationflags=flags)
    except subprocess.TimeoutExpired:
        return {"ok": False, "outcome": "timeout", "message": "Outlook took too long. Compass will try again at the next check."}
    except OSError:
        return {"ok": False, "outcome": "not_installed", "message": EXIT_MESSAGES[10][1]}
    if done.returncode != 0:
        outcome, message = EXIT_MESSAGES.get(done.returncode, ("error", "Outlook could not be read. Nothing was changed."))
        return {"ok": False, "outcome": outcome, "message": message}
    try:
        return {"ok": True, "data": json.loads(done.stdout.decode("utf-8-sig"))}
    except (ValueError, UnicodeDecodeError, AttributeError):
        return {"ok": False, "outcome": "error", "message": "Outlook gave an answer Compass couldn't read."}


def uses_new_outlook() -> bool:
    """True when ``UseNewOutlook`` is 1 (the switch to the new app, which has no local API)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Office\16.0\Outlook\Preferences") as key:
            return int(winreg.QueryValueEx(key, "UseNewOutlook")[0]) == 1
    except (ImportError, OSError, ValueError):
        return False


# --------------------------------------------------------------------------
# Which mail counts
# --------------------------------------------------------------------------

def _tokens(name: str) -> set:
    cleaned = re.sub(r"[^\w\s]", " ", (name or "").lower())
    return {t for t in cleaned.split() if t not in TITLES}


def names_match(a: str, b: str) -> bool:
    """Two spellings of one person ("Dr. Sam Taylor", "Taylor, Sam"): at least two words, one set inside the other."""
    x, y = _tokens(a), _tokens(b)
    small = min(x, y, key=len)
    return len(small) >= 2 and small <= (x | y) and (small <= x and small <= y)


def address_allowed(address: str, domains: list[str] | None = None, known: list[str] | None = None) -> bool:
    """True when ``address`` is on a trusted domain (or one of its subdomains) or is a saved person's address."""
    address = (address or "").strip().lower()
    if "@" not in address:
        return False
    if address in {(k or "").strip().lower() for k in known or [] if k}:
        return True
    host = address.rsplit("@", 1)[1]
    return any(host == d or host.endswith("." + d) for d in (str(x).strip().lower() for x in domains or []) if d)


def classify(name: str, address: str, courses: list[dict], domains: list[str] | None = None,
             known: list[str] | None = None) -> dict:
    """``{use, trusted, moodle, course_ids}`` for one sender. ``domains`` is the ``trusted_email_domains`` setting and
    ``known`` the email addresses saved on people."""
    address = (address or "").strip().lower()
    if not address_allowed(address, domains, known):
        return {"use": False, "trusted": False, "moodle": False, "course_ids": []}
    if MOODLE_SENDER.search(address):           # the address, never the display name a sender can set
        return {"use": True, "trusted": True, "moodle": True, "course_ids": []}
    taught = [c["id"] for c in courses if not c.get("archived") and c.get("instructor")
              and names_match(name, c["instructor"])]
    return {"use": True, "trusted": bool(taught), "moodle": False, "course_ids": taught}


def named_courses(text: str, courses: list[dict]) -> list[int]:
    """The ids of the user's courses whose code is written in ``text`` (``SW 614`` does not match ``SW 614 L``, and the reverse)."""
    live = [c for c in courses if not c.get("archived")]
    return [c["id"] for c, pattern in icsio.course_patterns(live) if pattern.search(text)]


def to_message(raw: dict, courses: list[dict], *, skip_moodle: bool, domains: list[str] | None = None,
               known: list[str] | None = None) -> dict | None:
    """A message for ``announce.process`` from one item of the script's answer, or None when it can't matter."""
    if not isinstance(raw, dict) or not raw.get("entry_id"):
        return None
    who = classify(raw.get("sender_name") or "", raw.get("sender_email") or "", courses, domains, known)
    if not who["use"] or (who["moodle"] and skip_moodle):
        return None
    if not who["trusted"]:                      # D18: a readable sender who names one of the user's course codes
        named = named_courses(f"{raw.get('subject') or ''} {raw.get('body') or ''}", courses)
        if named:
            who = {**who, "trusted": True, "course_ids": named}
    try:
        received = parse_dt(str(raw.get("received") or "")[:16])
    except (ValueError, TypeError):
        return None
    return {"ref": "email:" + hashlib.sha256(str(raw["entry_id"]).encode("utf-8")).hexdigest()[:32],
            "kind": "email", "trusted": who["trusted"], "course_ids": who["course_ids"],
            "title": str(raw.get("subject") or "")[:200], "sender": str(raw.get("sender_name") or "")[:120],
            "when": received, "text": str(raw.get("body") or "")}


# --------------------------------------------------------------------------
# One check
# --------------------------------------------------------------------------

def email_settings(conn) -> dict:
    return db.get_settings(conn).get("email") or db.DEFAULT_EMAIL


def _save(conn, now: datetime, record: dict) -> dict:
    record = {"at": fmt_dt(now), **record}
    db.set_meta(conn, STATUS_META, json.dumps(record))
    conn.commit()
    return record


def last_status(conn) -> dict:
    try:
        return json.loads(db.get_meta(conn, STATUS_META) or "{}")
    except (ValueError, TypeError):
        return {}


def check(conn, now: datetime, *, runner=subprocess.run, new_outlook=uses_new_outlook, extract=None,
          skip_moodle: bool | None = None, force: bool = False) -> dict:
    """Read the inbox once and process what matters. Returns the record saved in ``meta.email_status``:
    ``{at, outcome, message, read, added, proposals}``. ``outcome`` is ``ok`` or why nothing was read."""
    config = email_settings(conn)
    if not config["enabled"] and not force:
        return {"outcome": "off", "message": "Email updates are off."}
    if new_outlook():
        return _save(conn, now, {"outcome": "switched_to_new", "message": NEW_OUTLOOK_MESSAGE, "read": 0})
    got = run_script(config["days"], 200, runner=runner)
    if not got["ok"]:
        return _save(conn, now, {"outcome": got["outcome"], "message": got["message"], "read": 0})
    courses = db.select_rows(conn, "courses")
    if skip_moodle is None:
        skip_moodle = moodledaily.connection() == "key"
    left, added, proposals, read = [announce.MAX_AUTO_RUN], [], 0, 0
    domains = db.get_settings(conn).get("trusted_email_domains") or []
    known = [p.get("email") for p in db.select_rows(conn, "people")]
    messages = [m for m in (to_message(raw, courses, skip_moodle=skip_moodle, domains=domains, known=known)
                            for raw in (got["data"].get("messages") or [])) if m is not None]
    for msg in sorted(messages, key=lambda m: (m["when"], m["ref"])):       # D18: oldest first, so the newest decides
        read += 1
        try:
            res = announce.process(conn, now, msg, extract=extract, auto_left=left)
        except Exception:                           # one bad message must not hide the others
            log.exception("Email %s failed", msg["ref"])
            conn.rollback()
            continue
        added.extend(res["added"])
        proposals += 1 if res["proposal_id"] else 0
    try:
        added.extend(announce.sweep_postponed(conn, now))       # D18: exams about to show in "Not marked yet"
    except Exception:
        log.exception("The postponement sweep failed")
        conn.rollback()
    announce.dismiss_past(conn, now)                # committed by _save
    return _save(conn, now, {"outcome": "ok", "message": "", "read": read, "added": len(added), "proposals": proposals})


_lock = threading.Lock()


def start_check(app, *, background: bool = True, force: bool = True) -> dict:
    """``POST /api/email/check``: run a check now. Two never overlap. Returns ``{started}``."""
    if not _lock.acquire(blocking=False):
        return {"started": False}

    def job():
        conn = app.connect()
        try:
            check(conn, app.now(), force=force, runner=getattr(app, "email_runner", None) or subprocess.run,
                  new_outlook=getattr(app, "email_new_outlook", None) or uses_new_outlook)
        except Exception:
            log.exception("Email check failed")
            conn.rollback()
        finally:
            conn.close()
            _lock.release()

    if background:
        threading.Thread(target=job, daemon=True, name="email-check").start()
    else:
        job()
    return {"started": True}


def due(conn, now: datetime) -> bool:
    """True when email is on and the last attempt is over ``EVERY_MINUTES`` minutes old (or there was none)."""
    if not email_settings(conn)["enabled"]:
        return False
    at = last_status(conn).get("at")
    try:
        return at is None or now - parse_dt(at) >= timedelta(minutes=EVERY_MINUTES)
    except (ValueError, TypeError):
        return True


def tick(app) -> dict:
    """Called by the daily check's thread: run a check if one is due."""
    conn = app.connect()
    try:
        go = due(conn, app.now())
    finally:
        conn.close()
    if not go:
        return {"ran": False}
    return {"ran": True, **start_check(app, background=False, force=False)}


def status(conn, now: datetime) -> dict:
    """``GET /api/email/status``: ``{enabled, outlook, message, last_check, read, added, proposals, pending}``.
    ``outlook`` is ``ready``, ``not_installed``, ``no_profile``, ``switched_to_new``, ``blocked`` or ``unknown`` (never tried)."""
    config = email_settings(conn)
    last = last_status(conn)
    outcome = last.get("outcome")
    state = {"ok": "ready", "catching_up": "ready", "timeout": "ready", "error": "ready"}.get(outcome, outcome) or "unknown"
    pending = conn.execute("SELECT COUNT(*) FROM assistant_log WHERE kind = 'email' AND status = 'pending'").fetchone()[0]
    return {"enabled": bool(config["enabled"]), "days": config["days"], "outlook": state,
            "message": last.get("message") or "", "last_check": last.get("at"), "read": last.get("read", 0),
            "added": last.get("added", 0), "proposals": last.get("proposals", 0), "pending": pending,
            "last_outcome": outcome}
