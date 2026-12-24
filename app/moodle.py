"""Read-only Moodle client for a university's Moodle web service (V3-DESIGN part 2, step 4).

What is here:

* ``ALLOWED_FUNCTIONS`` and ``Client``: the REST client. A ``wsfunction`` that is not on the allowlist raises
  ``NotAllowed`` *before* anything is built or sent, so a mistake elsewhere cannot write to Moodle (the mobile
  service has about 150 functions that write). The token travels only in the POST body, over HTTPS with the
  default certificate checks, with timeouts, and redirects are refused.
* The launch-link handoff (3.2): ``launch_url`` / ``decode_launch_link`` / ``Connector``. Moodle's mobile app login
  page hands back ``moodlemobile://token=<base64>``, where the text is ``signature:::token[:::privatetoken]``. The
  signature must equal ``md5(wwwroot + passport)``, the token is kept and the private token is dropped.
* Storage (3.3): the key and the optional calendar-export URL live in Windows Credential Manager through
  ``app.wincred``. If that fails, Moodle is switched off with a message; nothing falls back to plain text.

The token is never logged, never put in an error message and never returned by any function except
``stored_token``. Every message that leaves this module goes through ``_clean``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from app import host

# The site address comes from the ``moodle_url`` setting (Settings > General or the first-run wizard). The API layer
# calls ``set_base_url`` at start-up and whenever the setting changes; nothing here knows any institution.
_configured_base = ""
REST_PATH = "/webservice/rest/server.php"
LAUNCH_PATH = "/admin/tool/mobile/launch.php"
SERVICE = "moodle_mobile_app"
URL_SCHEME = "moodlemobile"
CALENDAR_PATH = "/calendar/export_execute.php"

TOKEN_TARGET = "Compass/Moodle"
CALENDAR_TARGET = "Compass/MoodleCalendar"
HOST_TARGET = "Compass/MoodleHost"     # the Moodle address the stored key belongs to (not secret)

PASSPORT_TTL = 600          # seconds a launch link stays valid in memory (3.8)
TIMEOUT = 20                # seconds per request
CALL_GAP = 0.2              # seconds between calls on one client (3.4)
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

log = logging.getLogger("compass.moodle")

#: Every function Compass may call, all read only (3.4, with the Announcements forums of 4.1) and all part of standard
#: Moodle, so it works the same on any site.
#: Never add a function that writes, a ``*_view_*`` function (it logs a "viewed" event),
#: ``mod_forum_mark_posts_read`` or ``tool_mobile_call_external_functions``.
ALLOWED_FUNCTIONS = frozenset({
    "core_webservice_get_site_info",
    "core_course_get_enrolled_courses_by_timeline_classification",
    "core_calendar_get_action_events_by_timesort",
    "mod_assign_get_assignments",
    "mod_assign_get_submission_status",
    "mod_quiz_get_quizzes_by_courses",
    "mod_quiz_get_user_attempts",
    "gradereport_user_get_grade_items",
    "gradereport_overview_get_course_grades",
    "mod_forum_get_forums_by_courses",
    "mod_forum_get_forum_discussions",
})

_RESERVED_PARAMS = {"wstoken", "wsfunction", "moodlewsrestformat"}


# --------------------------------------------------------------------------
# Errors. Messages are safe to show: they never contain the token.
# --------------------------------------------------------------------------

class MoodleError(Exception):
    def __init__(self, message: str, code: str = "error", status: int = 502):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class NotConfigured(MoodleError):
    def __init__(self):
        super().__init__("Enter your university's Moodle address in Settings first.", "notconfigured", 409)


class NotAllowed(MoodleError):
    """A function that is not on the allowlist. Raised before any network call."""

    def __init__(self, function: str):
        super().__init__("That Moodle function is not on Compass's read-only list.", "notallowed", 500)
        self.function = function


class KeyExpired(MoodleError):
    def __init__(self):
        super().__init__("Your Moodle key expired. Get a new one (2 min).", "invalidtoken", 409)


class Unreachable(MoodleError):
    def __init__(self):
        super().__init__("Moodle didn't answer. Nothing was changed.", "unreachable", 502)


class LinkError(MoodleError):
    def __init__(self, message: str):
        super().__init__(message, "badlink", 400)


class StorageError(MoodleError):
    def __init__(self, detail: str = ""):
        super().__init__("Compass can't use Windows Credential Manager here, so Moodle is switched off. "
                         "Nothing was saved." + (f" ({detail})" if detail else ""), "storage", 409)


# --------------------------------------------------------------------------
# REST client
# --------------------------------------------------------------------------

def check_allowed(function: Any) -> str:
    """Return ``function`` if it is allowlisted; otherwise raise ``NotAllowed``."""
    if not isinstance(function, str) or function not in ALLOWED_FUNCTIONS:
        raise NotAllowed(str(function)[:80])
    return function


def set_base_url(url: str | None) -> None:
    """Remember the configured Moodle address (already validated by the ``moodle_url`` setting), or "" to clear it."""
    global _configured_base
    _configured_base = _https_base(url) if url else ""


def base_url_configured() -> str:
    """The configured Moodle address; raises ``NotConfigured`` until one is set."""
    if not _configured_base:
        raise NotConfigured()
    return _configured_base


def _https_base(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("The Moodle address must be a plain https:// address.")
    return f"https://{parts.netloc}{parts.path.rstrip('/')}"


def flatten_params(params: dict | None) -> list[tuple[str, str]]:
    """Moodle's REST encoding: ``{"a": [1, 2], "b": {"c": True}}`` -> ``a[0]=1&a[1]=2&b[c]=1``."""
    out: list[tuple[str, str]] = []

    def walk(key: str, value: Any) -> None:
        if value is None:
            return
        if isinstance(value, bool):
            out.append((key, "1" if value else "0"))
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(f"{key}[{k}]", v)
        elif isinstance(value, (list, tuple)):
            for i, v in enumerate(value):
                walk(f"{key}[{i}]", v)
        else:
            out.append((key, str(value)))

    for key, value in (params or {}).items():
        if key in _RESERVED_PARAMS:
            raise ValueError(f"{key} is set by the client")
        walk(str(key), value)
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urlopen(request: urllib.request.Request, timeout: float):
    """The only place Compass opens a connection to Moodle. Tests replace this."""
    return _OPENER.open(request, timeout=timeout)


class Client:
    """One Moodle session. Calls are sent one at a time with a short gap."""

    def __init__(self, token: str, base_url: str | None = None, timeout: float = TIMEOUT, gap: float | None = None,
                 sleep=None):
        if not isinstance(token, str) or not token.strip():
            raise ValueError("A Moodle key is required.")
        self._token = token.strip()
        self.base_url = _https_base(base_url) if base_url else base_url_configured()
        self.timeout = timeout
        self.gap = CALL_GAP if gap is None else gap
        self._sleep = sleep
        self._calls = 0

    def __repr__(self) -> str:      # never show the token, even in a traceback or a log line
        return f"<moodle.Client {self.base_url}>"

    __str__ = __repr__

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "***") if self._token else text

    def call(self, function: str, params: dict | None = None) -> Any:
        """Call one allowlisted function and return the decoded JSON."""
        check_allowed(function)                                  # before anything else
        fields = flatten_params(params)
        body = urlencode([("wstoken", self._token), ("wsfunction", function), ("moodlewsrestformat", "json"), *fields])
        request = urllib.request.Request(
            self.base_url + REST_PATH, data=body.encode("ascii"), method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
                     "User-Agent": "Compass (read-only study planner)"})
        if self._calls and self.gap:
            (self._sleep or time.sleep)(self.gap)
        self._calls += 1
        started = time.monotonic()
        try:
            with _urlopen(request, self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            log.warning("Moodle %s: HTTP %s", function, exc.code)
            raise MoodleError(f"Moodle answered with an error (HTTP {exc.code}). Nothing was changed.",
                              "http", 502) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
            log.warning("Moodle %s: no answer", function)
            raise Unreachable() from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise MoodleError("Moodle's answer was too large to read.", "toolarge", 502)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            log.warning("Moodle %s: answer was not JSON", function)
            raise MoodleError("Moodle's answer was not in the expected form.", "badjson", 502) from None
        error = _moodle_error(data)
        if error:
            code = self._clean(error)[:60]
            log.warning("Moodle %s: %s", function, code)
            if code in ("invalidtoken", "expiredtoken"):
                raise KeyExpired()
            raise MoodleError(f"Moodle refused {function} ({code}).", code, 502)
        log.info("Moodle %s ok in %d ms", function, (time.monotonic() - started) * 1000)
        return data


def _moodle_error(data: Any) -> str | None:
    """The error code of a Moodle error object, else ``None``."""
    if isinstance(data, dict) and ("exception" in data or ("errorcode" in data and "message" in data)):
        code = data.get("errorcode")
        return code if isinstance(code, str) and code else "unknown"
    return None


# --------------------------------------------------------------------------
# Launch link (3.2)
# --------------------------------------------------------------------------

def new_passport() -> str:
    return secrets.token_hex(8)


def launch_url(passport: str, base_url: str | None = None) -> str:
    query = urlencode([("service", SERVICE), ("passport", passport), ("urlscheme", URL_SCHEME)])
    return f"{_https_base(base_url) if base_url else base_url_configured()}{LAUNCH_PATH}?{query}"


def signature(passport: str, wwwroot: str | None = None) -> str:
    wwwroot = wwwroot or base_url_configured()
    return hashlib.md5((wwwroot + passport).encode("utf-8")).hexdigest()


_LINK = re.compile(re.escape(URL_SCHEME) + r"://token=([A-Za-z0-9+/_=%-]+)", re.IGNORECASE)
_TOKEN = re.compile(r"[A-Za-z0-9]{16,64}")


def decode_launch_link(link: str, passport: str, wwwroot: str | None = None) -> str:
    """The Moodle token inside a pasted ``moodlemobile://token=...`` link.

    Accepts the link with spaces, quotes or a ``Location:`` prefix around it. The private token (a third part) is
    dropped. Raises ``LinkError`` when the text is not a link, cannot be decoded, has the wrong parts, or was
    made for a different passport.
    """
    if not isinstance(link, str) or not link.strip():
        raise LinkError("Paste the moodlemobile:// link first.")
    found = _LINK.search(link.strip())
    if not found:
        raise LinkError("That is not the link. It should start with moodlemobile://token=")
    encoded = unquote(found.group(1)).strip()
    encoded = encoded.replace("-", "+").replace("_", "/")      # also accept the URL-safe alphabet
    encoded += "=" * (-len(encoded) % 4)
    try:
        text = base64.b64decode(encoded, validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        raise LinkError("Compass could not read that link. Copy the whole Location value again.") from None
    parts = text.split(":::")
    if len(parts) not in (2, 3) or not all(parts[:2]):
        raise LinkError("Compass could not read that link. Copy the whole Location value again.")
    sig, token = parts[0], parts[1].strip()
    if not secrets.compare_digest(sig.lower().encode("utf-8"), signature(passport, wwwroot).encode("utf-8")):
        raise LinkError("That link belongs to a different attempt. Press Open Moodle again and use the new link.")
    if not _TOKEN.fullmatch(token):
        raise LinkError("Compass could not read that link. Copy the whole Location value again.")
    return token


class Connector:
    """Holds the passport of the launch link in memory for ``PASSPORT_TTL`` seconds (3.8)."""

    def __init__(self, clock=time.time, ttl: int = PASSPORT_TTL):
        self._clock = clock
        self._ttl = ttl
        self._lock = threading.Lock()
        self._passport: str | None = None
        self._started = 0.0

    def begin(self) -> dict:
        passport = new_passport()
        with self._lock:
            self._passport, self._started = passport, self._clock()
        return {"launch_url": launch_url(passport), "expires_in": self._ttl}

    def reset(self) -> None:
        with self._lock:
            self._passport = None

    def _current(self) -> str:
        with self._lock:
            passport, started = self._passport, self._started
        if not passport:
            raise LinkError("Press Open Moodle first, then paste the link it gives you.")
        if self._clock() - started > self._ttl:
            self.reset()
            raise LinkError("That attempt timed out after 10 minutes. Press Open Moodle again.")
        return passport

    def finish(self, link: str, make_client=Client) -> dict:
        """Decode, test and store the key. Returns the (non secret) connection details."""
        if not storage_available():
            raise StorageError()
        passport = self._current()
        token = decode_launch_link(link, passport)
        try:
            info = make_client(token).call("core_webservice_get_site_info")
        except KeyExpired:
            raise LinkError("Moodle did not accept that key. Press Open Moodle again and use the new link.") from None
        user = site_user(info)
        save_token(token)
        self.reset()
        return user


def site_user(info: Any) -> dict:
    """``{user, userid, username, sitename}`` from ``core_webservice_get_site_info``."""
    if not isinstance(info, dict) or not isinstance(info.get("userid"), int) or isinstance(info.get("userid"), bool):
        raise MoodleError("Moodle's answer did not say who you are.", "badshape", 502)
    name = info.get("fullname") if isinstance(info.get("fullname"), str) else ""
    return {"user": name.strip() or "your Moodle account", "userid": info["userid"],
            "username": str(info.get("username") or "")[:80], "sitename": str(info.get("sitename") or "")[:120]}


def connected_message(user: dict) -> str:
    return f"Connected as {user['user']} (user {user['userid']})."


CONNECT = Connector()


# --------------------------------------------------------------------------
# Storage (3.3): Windows Credential Manager
# --------------------------------------------------------------------------

def storage_available() -> bool:
    return host.secrets.available()


def _read(target: str) -> str | None:
    try:
        return host.secrets.read(target)
    except host.SecretError as exc:
        raise StorageError(str(exc)) from None


def _write(target: str, value: str) -> None:
    try:
        host.secrets.write(target, value)
    except host.SecretError as exc:
        raise StorageError(str(exc)) from None


def _delete(target: str) -> bool:
    try:
        return host.secrets.delete(target)
    except host.SecretError as exc:
        raise StorageError(str(exc)) from None


def _bound_to_current() -> bool:
    """True only when the stored key was issued by the Moodle address that is configured now."""
    bound = _read(HOST_TARGET)
    return bool(bound) and bool(_configured_base) and bound == _configured_base


def stored_token() -> str | None:
    """The saved key. For making a call only: it must never reach a response, a log line or the browser.
    Returns None when the key belongs to a different Moodle address than the configured one: a key is never
    sent to a site other than the one that issued it."""
    token = _read(TOKEN_TARGET)
    return token if token is not None and _bound_to_current() else None


def has_token() -> bool:
    return stored_token() is not None


def token_needs_reconnect() -> bool:
    """A key is saved, but for another Moodle address (the address was changed): connect again."""
    return _read(TOKEN_TARGET) is not None and not _bound_to_current()


def save_token(token: str, base_url: str | None = None) -> None:
    base = _https_base(base_url) if base_url else base_url_configured()
    _write(TOKEN_TARGET, token)
    _write(HOST_TARGET, base)


def forget_token() -> bool:
    _delete(HOST_TARGET)
    return _delete(TOKEN_TARGET)


def address_changed() -> None:
    """The Moodle address was changed: drop the saved key and calendar link (they belong to the old site)."""
    try:
        forget_token()
        forget_calendar_url()
    except StorageError:
        pass


def validate_calendar_url(url: Any, base_url: str | None = None) -> str:
    """The Moodle "Get calendar URL" link (D3). It contains an auth token, so it is stored like the key."""
    if not isinstance(url, str) or not url.strip():
        raise LinkError("Paste the calendar link from Moodle first.")
    base_url = base_url or base_url_configured()
    text = url.strip().strip("\"'<>")
    if len(text) > 600:
        raise LinkError("That link is too long to be the Moodle calendar link.")
    parts = urlsplit(text)
    host = urlsplit(base_url).hostname
    query = dict(parse_qsl(parts.query))
    if parts.scheme != "https" or (parts.hostname or "").lower() != host or parts.path != urlsplit(base_url).path.rstrip("/") + CALENDAR_PATH:
        raise LinkError(f"That is not the Moodle calendar link. It should start with {base_url}{CALENDAR_PATH}")
    if not query.get("authtoken"):
        raise LinkError("That link has no authtoken part. Use Get calendar URL, not Export.")
    return text


def save_calendar_url(url: Any) -> None:
    _write(CALENDAR_TARGET, validate_calendar_url(url))


def has_calendar_url() -> bool:
    return _read(CALENDAR_TARGET) is not None


def stored_calendar_url() -> str | None:
    return _read(CALENDAR_TARGET)


def forget_calendar_url() -> bool:
    return _delete(CALENDAR_TARGET)


MAX_CALENDAR_BYTES = 4 * 1024 * 1024


def fetch_calendar(url: str | None = None, timeout: float = TIMEOUT) -> str:
    """Download the Moodle calendar export (D3 fallback for a missing key): HTTPS to Moodle's own host only,
    the stored link unless one is given, no redirects, a timeout, a size limit. Returns the .ics text.
    Errors carry safe messages: the link holds a token and is never put in one."""
    link = validate_calendar_url(url if url is not None else stored_calendar_url())
    request = urllib.request.Request(link, method="GET", headers={"Accept": "text/calendar",
                                                                  "User-Agent": "Compass (read-only study planner)"})
    try:
        with _urlopen(request, timeout) as response:
            raw = response.read(MAX_CALENDAR_BYTES + 1)
    except urllib.error.HTTPError as exc:
        log.warning("Moodle calendar link: HTTP %s", exc.code)
        if exc.code in (301, 302, 303, 307, 401, 403, 404):
            raise MoodleError("The Moodle calendar link no longer works. Get a new one in Settings.",
                              "invalidtoken", 409) from None
        raise MoodleError(f"Moodle answered with an error (HTTP {exc.code}). Nothing was changed.", "http", 502) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        log.warning("Moodle calendar link: no answer")
        raise Unreachable() from None
    if len(raw) > MAX_CALENDAR_BYTES:
        raise MoodleError("Moodle's calendar was too large to read.", "toolarge", 502)
    text = raw.decode("utf-8", errors="replace")
    if "BEGIN:VCALENDAR" not in text.upper():
        raise MoodleError("Moodle's answer was not a calendar. Get a new calendar link in Settings.", "invalidtoken", 409)
    return text


def connection_record(user: dict, now: datetime) -> str:
    """The non secret details kept in ``meta`` (name, id, when)."""
    return json.dumps({**user, "connected_at": now.strftime("%Y-%m-%dT%H:%M")}, ensure_ascii=False)
