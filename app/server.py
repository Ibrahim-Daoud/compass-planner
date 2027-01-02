"""Compass server: ``python app/server.py [--port 8765] [--db PATH] [--no-browser]``.

Serves the API under ``/api`` and the static frontend from ``web/``. Binds 127.0.0.1
only. Standard library only.
"""

from __future__ import annotations

import argparse
import errno
import gzip
import io
import logging
import logging.handlers
import mimetypes
import os
import re
import socket
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import VERSION, alerts, api, db, host, instance, moodledaily, ollama, paths  # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = instance.FIRST_PORT
# The live database stays outside OneDrive: syncing an open SQLite file (and its WAL sidecars) can corrupt it.
# Startup backups are consistent copies in a backups folder next to it. paths.py decides where that is
# (%LOCALAPPDATA%\Compass, COMPASS_HOME, or an existing legacy ~/.compass), never inside the install folder.
DEFAULT_DB = paths.db_path()
DEFAULT_BACKUPS = paths.backups_dir()
WEB_ROOT = paths.web_dir()
LOG_BYTES = 1_000_000
LOG_FILES = 3

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
}


#: Only Compass's own files run or load in the page: no inline or remote script, no plugins, no framing.
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; "
                           "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def content_type_for(path: Path) -> str:
    ext = path.suffix.lower()
    return CONTENT_TYPES.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"


#: How long, and for how many bytes, a connection that is closing keeps discarding a body it never read.
LINGER_SECONDS = 2.0
LINGER_BYTES = 8_000_000

MIN_COMPRESS = 1024          # smaller answers are not worth compressing
_GZIP_STATIC: dict = {}      # (path, mtime_ns, size) -> gzip bytes, for the page's own files
_GZIP_STATIC_MAX = 256


def accepts_gzip(header: str | None) -> bool:
    """Does an Accept-Encoding header allow gzip (named, or through *) and not refuse it with q=0?"""
    allowed = None
    for part in (header or "").split(","):
        name, _, params = part.partition(";")
        name = name.strip().lower()
        if name not in ("gzip", "*"):
            continue
        quality = 1.0
        params = params.strip().lower()
        if params.startswith("q="):
            try:
                quality = float(params[2:])
            except ValueError:
                quality = 1.0
        if name == "gzip":
            return quality > 0
        allowed = quality > 0
    return bool(allowed)


def is_compressible(content_type: str) -> bool:
    base = content_type.split(";")[0].strip().lower()
    return base.startswith("text/") or base in ("application/json", "application/manifest+json", "image/svg+xml")


def etag_for(stat: os.stat_result) -> str:
    return 'W/"%x-%x"' % (stat.st_mtime_ns, stat.st_size)


def etag_matches(header: str | None, etag: str) -> bool:
    """If-None-Match: true when it lists this tag (weak comparison) or is *."""
    if not header:
        return False
    weak = etag[2:] if etag.startswith("W/") else etag
    for candidate in header.split(","):
        candidate = candidate.strip()
        if candidate == "*" or (candidate[2:] if candidate.startswith("W/") else candidate) == weak:
            return True
    return False


def gzip_bytes(body: bytes) -> bytes:
    return gzip.compress(body, compresslevel=6, mtime=0)


def resolve_static(web_root: Path, url_path: str) -> Path | None:
    """Map a URL path to a file under ``web_root``; None for anything unsafe or missing."""
    rel = unquote(url_path).lstrip("/")
    if rel == "":
        rel = "index.html"
    if "\x00" in rel or "\\" in rel or ":" in rel:
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        return None
    root = web_root.resolve()
    try:
        target = (root / rel).resolve()
    except (OSError, ValueError):
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


class CompassServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind a busy port, which would hide
    # "another Compass is already running". Keep it off there.
    allow_reuse_address = os.name != "nt"
    request_queue_size = 32

    def __init__(self, address, handler, app: api.App, verbose: bool = False):
        super().__init__(address, handler)
        self.app = app
        self.verbose = verbose


class Handler(BaseHTTPRequestHandler):
    server_version = f"Compass/{VERSION}"
    protocol_version = "HTTP/1.1"
    server: CompassServer
    _unread = False          # the request announced a body that nothing has read

    # ---- plumbing -------------------------------------------------------
    def log_message(self, fmt, *args):
        if self.server.verbose:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, headers: dict | None = None,
              head_only: bool = False, gzip_key: tuple | None = None) -> None:
        headers = dict(headers or {})
        if status == 200 and is_compressible(content_type):
            headers["Vary"] = "Accept-Encoding"
            if len(body) >= MIN_COMPRESS and accepts_gzip(self.headers.get("Accept-Encoding")):
                packed = _GZIP_STATIC.get(gzip_key) if gzip_key else None
                if packed is None:
                    packed = gzip_bytes(body)
                    if gzip_key:
                        if len(_GZIP_STATIC) >= _GZIP_STATIC_MAX:
                            _GZIP_STATIC.clear()
                        _GZIP_STATIC[gzip_key] = packed
                body = packed
                headers["Content-Encoding"] = "gzip"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for key, value in headers.items():
            self.send_header(key, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_api(self, response: api.Response, head_only: bool = False) -> None:
        self._send(response.status, response.body, response.content_type, response.headers, head_only)

    def _content_lengths(self) -> list[str]:
        return [value.strip() for value in self.headers.get_all("Content-Length") or []]

    def _bad_headers(self) -> bool:
        """The parser gave up on a line: whatever followed it (a Content-Length, say) was never seen."""
        return bool(self.headers.defects or self.headers.get_payload())

    def _hold_connection(self) -> None:
        """Called first for every request. A body left unread in the socket would be parsed as the next request,
        with headers of the sender's choosing and no CSRF check able to tell. So unless the request plainly has no
        body, the connection closes after the answer; only ``_read_body`` lifts that, once it has read it all."""
        self._close_after = self.close_connection
        self._unread = bool(self.headers.get_all("Transfer-Encoding") or self._bad_headers()
                            or self._content_lengths() not in ([], ["0"]))
        if self._unread:
            self.close_connection = True

    def finish(self):
        super().finish()                  # the answer is flushed
        if self._unread:
            self._linger()

    def _linger(self) -> None:
        """Closing with bytes still unread makes Windows reset the connection, and the reset can overtake the answer.
        So say there is nothing more to send, then throw away what is still coming (it is never parsed), within a
        time and size limit."""
        end = time.monotonic() + LINGER_SECONDS
        left = LINGER_BYTES
        try:
            self.connection.shutdown(socket.SHUT_WR)
            while left > 0 and (wait := end - time.monotonic()) > 0:
                self.connection.settimeout(wait)
                chunk = self.connection.recv(65536)
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def _read_body(self) -> bytes | None:
        """Request body, or None after sending an error."""
        if self.headers.get_all("Transfer-Encoding"):
            self._send_api(api.error_response(411, "Content-Length is required"))
            return None
        lengths = self._content_lengths()
        if self._bad_headers() or len(lengths) > 1 or not all(re.fullmatch(r"[0-9]+", v) for v in lengths):
            self.close_connection = True
            self._send_api(api.error_response(400, "Bad Content-Length"))
            return None
        if not lengths:
            return b""
        limit = api.MAX_RESTORE_BYTES if urlsplit(self.path).path == "/api/restore" else api.MAX_BODY_BYTES
        digits = lengths[0].lstrip("0") or "0"
        if len(digits) > len(str(limit)) or int(digits) > limit:
            self._send_api(api.error_response(413, "Request body is too large"))
            return None
        body = self.rfile.read(int(digits))
        if len(body) != int(digits):
            self.close_connection = True
            self._send_api(api.error_response(400, "The request body was cut short"))
            return None
        self.close_connection = self._close_after
        self._unread = False
        return body

    # ---- dispatch -----------------------------------------------------------
    def _dispatch(self, method: str) -> None:
        try:
            self._hold_connection()
            path = urlsplit(self.path).path
            head = method == "HEAD"
            effective = "GET" if head else method
            if path == "/api" or path.startswith("/api/"):
                body = b""
                if effective in ("POST", "PUT", "PATCH", "DELETE"):
                    try:                                  # who is asking comes first: no body is read for a bad caller
                        api.check_api_request(self.server.app, effective, self.headers)
                    except api.ApiError as exc:
                        self.close_connection = True
                        self._send_api(api.error_response(exc.status, exc.message))
                        return
                    body = self._read_body()              # refuses by Content-Length before reading anything
                    if body is None:
                        return
                self._send_api(api.handle(self.server.app, effective, self.path, self.headers, body), head)
                return
            self._serve_static(path, effective, head)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _serve_static(self, path: str, method: str, head: bool) -> None:
        if method != "GET":
            self._send_api(api.error_response(405, "Method not allowed"), head)
            return
        try:
            api.check_security(self.server.app, "GET", self.headers)
        except api.ApiError as exc:
            self._send_api(api.error_response(exc.status, exc.message), head)
            return
        target = resolve_static(WEB_ROOT, path)
        if target is None:
            self._send(404, b"Not found", "text/plain; charset=utf-8",
                       {"Cache-Control": "no-cache"}, head)
            return
        try:
            stat = target.stat()
            body = target.read_bytes()
        except OSError:
            self._send(404, b"Not found", "text/plain; charset=utf-8",
                       {"Cache-Control": "no-cache"}, head)
            return
        etag = etag_for(stat)
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if etag_matches(self.headers.get("If-None-Match"), etag):
            self._send(304, b"", content_type_for(target), headers, head)
            return
        self._send(200, body, content_type_for(target), headers, head, gzip_key=(str(target), stat.st_mtime_ns, stat.st_size))

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_OPTIONS(self):
        # No CORS: cross-origin pages get no permission.
        self._hold_connection()
        self._send_api(api.error_response(405, "Method not allowed"))


def make_server(app: api.App, port: int = DEFAULT_PORT, verbose: bool = False) -> CompassServer:
    """Bind 127.0.0.1:port (0 = any free port) and record the real port on ``app``."""
    httpd = CompassServer((HOST, port), Handler, app, verbose)
    app.port = httpd.server_address[1]
    return httpd


def _port_in_use(exc: OSError) -> bool:
    return exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in (10048, 10013)


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Compass: personal time-management and study platform")
    p.add_argument("--port", type=int, default=None,
                   help=f"port (default: {DEFAULT_PORT}, or the next free one up to {instance.LAST_PORT})")
    p.add_argument("--db", default=None, help="SQLite file (default: compass.db in the Compass data folder)")
    p.add_argument("--no-browser", "--background", dest="no_browser", action="store_true",
                   help="do not open the browser")
    p.add_argument("--seed", action="store_true",
                   help="accepted for compatibility: a new database always starts empty")
    p.add_argument("--verbose", action="store_true", help="log every request")
    p.add_argument("--no-daily-check", action="store_true", help="do not check Moodle in the background once a day")
    p.add_argument("--no-notify", action="store_true", help="do not show Windows notifications from the background")
    return p.parse_args(argv)


class _LogStream(io.TextIOBase):
    """A file-like that sends whole lines to a rotating log file, for stdout/stderr when there is no console."""

    def __init__(self, handler: logging.Handler):
        self.handler = handler
        self._pending = ""
        self._busy = threading.local()

    def writable(self) -> bool:
        return True

    def write(self, text) -> int:
        # logging reports its own failures on stderr, which is this stream: when the log cannot be written, that
        # report must be dropped or it calls back into the log until the stack runs out.
        if getattr(self._busy, "writing", False):
            return len(text)
        self._busy.writing = True
        try:
            self._write(str(text))
        finally:
            self._busy.writing = False
        return len(text)

    def _write(self, text: str) -> None:
        self._pending += text
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            self.handler.handle(logging.makeLogRecord({"msg": line, "levelno": logging.INFO, "levelname": "INFO",
                                                       "name": "compass"}))

    def flush(self) -> None:
        pass


def rotating_log_handler(path: Path) -> logging.Handler:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=LOG_BYTES, backupCount=LOG_FILES - 1,
                                                   encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    return handler


def _attach_log_if_windowless(db_path: Path) -> bool:
    """Under pythonw or the windowed PyInstaller build stdout/stderr are None, and any print would crash. Send
    them (and the app's own log messages) to a rotating log file next to the DB: 1 MB, 3 files. True when there was
    no console."""
    if sys.stdout is not None and sys.stderr is not None:
        return False
    try:
        handler = rotating_log_handler(db_path.parent / "compass.log")
    except OSError:
        devnull = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or devnull
        sys.stderr = sys.stderr or devnull
        return True
    stream = _LogStream(handler)
    sys.stdout = sys.stdout or stream
    sys.stderr = sys.stderr or stream
    root = logging.getLogger("compass")
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    return True


def _open_later(url: str) -> None:
    threading.Timer(0.5, host.open_browser, [url]).start()


def _bind(port: int | None, verbose: bool, app: api.App):
    """The bound server, or None. ``port`` given: that port only. Otherwise 8765, then up through 8775 for any
    port that something else is holding."""
    candidates = [port] if port is not None else list(instance.PORT_RANGE)
    for candidate in candidates:
        try:
            return make_server(app, candidate, verbose)
        except OSError as exc:
            if not _port_in_use(exc):
                raise
    return None


HAND_OVER_SECONDS = 20.0


def _cannot_start(message: str, dialog: bool) -> int:
    """Say why Compass is not starting. ``dialog``: someone double-clicked a build with no console, so the log alone
    would look like nothing happened. Always 1."""
    if dialog:
        host.tell_user("Compass", message)      # also writes to stderr, which is the log there
    else:
        print(message)
    return 1


def _damaged_advice(db_path: Path) -> str:
    """What to do about a data file SQLite cannot read. Nothing is moved or replaced for the user."""
    backups = db_path.parent / "backups"
    name = db_path.name
    head = f"The file is damaged, or is not a Compass data file. It was left as it is.\n\nBackups folder:\n{backups}\n\n"
    if not db.has_good_backup(backups):
        return head + (f"There are no good backup copies in it. If you have a backup file you downloaded, move {name} "
                       "somewhere else, open Compass and restore it in Settings > Data.")
    return head + (f"To go back to a copy: move {name} (and {name}-wal and {name}-shm, if they are there) somewhere "
                   f"else, copy the newest file in the backups folder that does not start with damaged- or empty- to "
                   f"where {name} was, name the copy {name}, and open Compass. If that one does not open, try the one before it.")


def _cannot_open(db_path: Path, exc: Exception, dialog: bool) -> int:
    # DatabaseError itself is SQLite's "not a database" / "malformed"; its subclasses (locked, read only) are not.
    if type(exc) is sqlite3.DatabaseError:
        advice = _damaged_advice(db_path)
    elif isinstance(exc, RuntimeError):          # db.migrate: the data is from a newer Compass
        advice = ("It was last used by a newer version of Compass, so this older one left it unchanged. Install the "
                  "latest version and open it again.")
    else:
        advice = "Check that this file and its folder can be written to."
    return _cannot_start(f"Compass could not open its data:\n{db_path}\n\n{advice}\n\n{type(exc).__name__}: {exc}",
                         dialog)


def _hand_over(args, dialog: bool = False) -> int:
    """Another Compass holds the mutex: show it (unless --background) and leave."""
    # The first Compass holds the mutex from the start but answers only once it is migrated and serving, which can
    # take a while on a big database or a slow disk: wait for it (up to HAND_OVER_SECONDS) instead of giving up.
    port = instance.wait_for_running(seconds=HAND_OVER_SECONDS)
    if port is None:
        return _cannot_start("Compass is still starting. Try again in a moment.", dialog)
    if not args.no_browser:
        host.open_browser(f"http://{HOST}:{port}/")
    return 0


def main(argv=None) -> int:
    args = parse_args(argv)
    default_db = args.db is None
    db_path = Path(args.db).expanduser().resolve() if args.db else paths.db_path().resolve()
    dialog = _attach_log_if_windowless(db_path) and not args.no_browser       # not at sign-in: nobody asked
    if args.port is not None and not 0 <= args.port <= 65535:
        print("Port must be between 0 and 65535.", file=sys.stderr)
        return 2
    managed = default_db and args.port is None       # a normal launch: one instance, port file, port fallback
    mutex = None
    if managed:
        mutex = host.acquire_instance()
        if not mutex.owned:
            return _hand_over(args, dialog)
        try:
            secret = instance.ensure_secret()        # proves to a second launch / --quit that this really is Compass
        except OSError as exc:
            mutex.release()
            return _cannot_open(db_path, exc, dialog)
        running = instance.find_running()            # e.g. a Compass from before the mutex existed
        if running is not None:
            if not args.no_browser:
                host.open_browser(f"http://{HOST}:{running}/")
            mutex.release()
            return 0
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        if mutex:
            mutex.release()
        return _cannot_open(db_path, exc, dialog)
    backups = DEFAULT_BACKUPS if default_db else None
    app = api.App(db_path, backups_dir=backups, shell=host.make_shell())
    if managed:
        app.secret = secret
    httpd = _bind(args.port, args.verbose, app)
    if httpd is None:
        if mutex:
            mutex.release()
        if args.port is None:
            return _cannot_start(f"No free port between {instance.FIRST_PORT} and {instance.LAST_PORT}. Close the "
                                 "programs using them, or restart the computer.", dialog)
        url = f"http://{HOST}:{args.port}/"
        if not instance.probe(args.port):
            print(f"Port {args.port} is already in use by another program. Use --port to pick a different port.")
            return 1
        print(f"Port {args.port} is already in use. Another Compass may already be running at {url}")
        if args.no_browser:
            print("Use --port to pick a different port.")
            return 1
        host.open_browser(url)
        return 0

    app.request_stop = lambda: threading.Timer(0.4, httpd.shutdown).start()     # after the answer has gone out
    try:
        info = app.startup()
    except (OSError, sqlite3.Error, RuntimeError) as exc:      # RuntimeError: a database from a newer Compass
        httpd.server_close()
        if mutex:
            mutex.release()
        logging.getLogger("compass").info("startup failed", exc_info=True)     # the traceback, for the log
        return _cannot_open(db_path, exc, dialog)
    url = f"http://{HOST}:{app.port}/"
    if managed:
        instance.write_port(app.port)
    print(f"Compass {VERSION} running at {url}")
    print(f"Database: {app.db_path}" + ("  (first run: new empty database)" if info["seeded"] else ""))
    if info["backup"]:
        print(f"Backup:   {info['backup']}")
    print("Press Ctrl+C to stop.")
    sys.stdout.flush()
    if not args.no_browser:
        _open_later(url)
    if not args.no_daily_check:
        moodledaily.DailyCheck(app).start()
    if not args.no_notify:
        alerts.NotifyLoop(app).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Compass.")
    finally:
        httpd.server_close()
        if managed:
            instance.clear_port(app.port)
        if mutex:
            mutex.release()
    return 0


if __name__ == "__main__":
    ollama.enable_autostart()               # D18: only the real program (never a test) may start Ollama
    raise SystemExit(main())
