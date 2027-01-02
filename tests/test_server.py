import contextlib
import http.client
import io
import json
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from app import api, db, instance, server

from tests.test_instance import use_secret

NOW = datetime(2026, 10, 18, 9, 0)


def _add_a_course(app):
    conn = app.connect()
    with conn:
        db.insert_row(conn, "courses", {"code": "X", "title": "Y"}, NOW)
    conn.close()


def serving(db_file, case):
    """A real Compass answering on a free port; stopped when the test ends."""
    app = api.App(db_file)
    app.secret = instance.read_secret()
    httpd = server.make_server(app, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    case.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
    return httpd


class CliTests(unittest.TestCase):
    def test_defaults(self):
        args = server.parse_args([])
        self.assertIsNone(args.port)                 # None = 8765, falling back through 8775
        self.assertEqual(server.DEFAULT_PORT, 8765)
        self.assertFalse(args.no_browser)
        self.assertIsNone(args.db)                   # None = compass.db in paths.data_dir()
        # Backups sit next to the live DB in the data folder, never in the install or repo folder.
        self.assertEqual(server.DEFAULT_BACKUPS.name, "backups")
        self.assertEqual(server.DEFAULT_BACKUPS.parent, server.DEFAULT_DB.parent)

    def test_background_is_the_same_as_no_browser(self):
        self.assertTrue(server.parse_args(["--background"]).no_browser)

    def test_flags(self):
        args = server.parse_args(["--port", "9001", "--db", "x.db", "--no-browser", "--seed"])
        self.assertEqual((args.port, args.db, args.no_browser, args.seed), (9001, "x.db", True, True))

    def test_port_busy_without_browser_exits_1_with_a_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            use_secret(self, tmp)
            first = serving(Path(tmp) / "a.db", self)
            port = first.server_address[1]
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch("webbrowser.open") as opened:
                code = server.main(["--port", str(port), "--db", str(Path(tmp) / "b.db"), "--no-browser"])
            self.assertEqual(code, 1)
            self.assertIn("already in use", out.getvalue())
            self.assertIn("Another Compass may already be running", out.getvalue())
            opened.assert_not_called()
            self.assertFalse((Path(tmp) / "b.db").exists())        # the second run touched nothing

    def test_port_busy_with_browser_opens_the_existing_instance_and_exits_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            use_secret(self, tmp)
            first = serving(Path(tmp) / "a.db", self)
            port = first.server_address[1]
            with contextlib.redirect_stdout(io.StringIO()), mock.patch("webbrowser.open") as opened:
                code = server.main(["--port", str(port), "--db", str(Path(tmp) / "b.db")])
            self.assertEqual(code, 0)
            opened.assert_called_once_with(f"http://127.0.0.1:{port}/")

    def test_bad_port(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(server.main(["--port", "70000", "--no-browser"]), 2)

    def test_binds_loopback_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            httpd = server.make_server(api.App(Path(tmp) / "a.db"), 0)
            self.addCleanup(httpd.server_close)
            self.assertEqual(httpd.server_address[0], "127.0.0.1")


class StartupTests(unittest.TestCase):
    def test_startup_migrates_seeds_and_backs_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = api.App(Path(tmp) / "data" / "c.db", clock=lambda: NOW)
            info = app.startup()
            self.assertTrue(info["seeded"])
            self.assertEqual(info["schema_version"], db.SCHEMA_VERSION)
            self.assertTrue(Path(info["backup"]).is_file())
            self.assertEqual(Path(info["backup"]).parent, Path(tmp) / "data" / "backups")
            again = app.startup()
            self.assertFalse(again["seeded"])
            conn = db.connect(app.db_path)
            try:
                self.assertEqual(conn.execute("SELECT count(*) FROM courses").fetchone()[0], 0)
            finally:
                conn.close()

    def test_only_the_newest_14_backups_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            tick = [NOW]

            def clock():
                tick[0] += timedelta(seconds=1)
                return tick[0]

            app = api.App(Path(tmp) / "c.db", clock=clock)
            app.startup()
            _add_a_course(app)
            for _ in range(18):
                app.startup()
            self.assertEqual(len(list((Path(tmp) / "backups").glob("compass-*.db"))), 14)

    def test_a_missing_data_file_does_not_push_the_good_backups_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            tick = [NOW]

            def clock():
                tick[0] += timedelta(seconds=1)
                return tick[0]

            app = api.App(Path(tmp) / "c.db", clock=clock)
            app.startup()
            _add_a_course(app)
            for _ in range(14):
                app.startup()
            backups = Path(tmp) / "backups"
            good = {p.name for p in backups.glob("compass-*.db")}
            self.assertEqual(len(good), 14)
            for suffix in ("", "-wal", "-shm"):
                Path(str(app.db_path) + suffix).unlink(missing_ok=True)
            for _ in range(20):
                app.startup()
            self.assertEqual({p.name for p in backups.glob("compass-*.db")}, good)

    def test_static_path_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            web = Path(tmp) / "web"
            (web / "js").mkdir(parents=True)
            (web / "js" / "a.js").write_text("1")
            (web / "index.html").write_text("x")
            self.assertEqual(server.resolve_static(web, "/js/a.js"), (web / "js" / "a.js").resolve())
            self.assertEqual(server.resolve_static(web, "/"), (web / "index.html").resolve())
            for bad in ("/js/../index.html", "/../x", "/js", "/nope.js", "/js/%2e%2e/index.html", "/a\b"):
                self.assertIsNone(server.resolve_static(web, bad), bad)

    def test_content_types(self):
        for name, expected in (("a.js", "text/javascript; charset=utf-8"), ("a.css", "text/css; charset=utf-8"),
                               ("a.html", "text/html; charset=utf-8"), ("a.svg", "image/svg+xml"),
                               ("a.woff2", "font/woff2"), ("a.unknownext", "application/octet-stream")):
            self.assertEqual(server.content_type_for(Path(name)), expected)


if __name__ == "__main__":
    unittest.main()


class ManagedLaunchTests(unittest.TestCase):
    """A normal launch (no --port, no --db): COMPASS_HOME is a temp folder, the port range is ours."""

    def setUp(self):
        from tests.test_instance import free_port, serve_other
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for patch in (mock.patch.dict("os.environ", {"COMPASS_HOME": self.tmp.name}),
                      mock.patch.object(server.instance, "acquire", lambda *a: server.instance.Mutex(True))):
            patch.start()
            self.addCleanup(patch.stop)
        self.free_port, self.serve_other = free_port, serve_other
        self.first = self.free_port()
        self.range = range(self.first, self.first + 3)
        patch = mock.patch.object(server.instance, "PORT_RANGE", self.range)
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, *extra):
        out = {}

        def target():
            with contextlib.redirect_stdout(io.StringIO()):
                out["code"] = server.main(["--no-daily-check", "--no-notify", *extra])

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread, out

    def stop(self, thread, port):
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", data=b"{}", method="POST",
                                     headers={"X-Compass": "1", "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
        thread.join(10)
        self.assertFalse(thread.is_alive())

    def wait_port(self, thread):
        import time
        f = self.home / "compass.port"
        for _ in range(100):
            if f.is_file():
                return int(f.read_text())
            time.sleep(0.1)
        self.fail("Compass did not write its port file")

    def test_binds_the_first_port_writes_and_removes_the_port_file(self):
        thread, out = self.run_main("--background")
        port = self.wait_port(thread)
        self.assertEqual(port, self.first)
        self.assertEqual(server.instance.probe(port, timeout=10)["app"], "compass")
        self.assertTrue((self.home / "compass.db").is_file())          # data went to the data folder
        self.stop(thread, port)
        self.assertEqual(out["code"], 0)
        self.assertFalse((self.home / "compass.port").exists())

    def test_skips_a_port_held_by_another_program_and_never_opens_it(self):
        import socket
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", self.first))
        blocker.listen(1)
        self.addCleanup(blocker.close)
        with mock.patch("webbrowser.open") as opened:
            thread, out = self.run_main("--background")
            port = self.wait_port(thread)
            self.assertEqual(port, self.first + 1)
            self.stop(thread, port)
        opened.assert_not_called()

    def test_a_second_launch_opens_the_running_one_and_exits_0(self):
        thread, out = self.run_main("--background")
        port = self.wait_port(thread)
        with mock.patch("webbrowser.open") as opened:
            with contextlib.redirect_stdout(io.StringIO()):
                code = server.main(["--no-daily-check", "--no-notify"])
        self.assertEqual(code, 0)
        opened.assert_called_once_with(f"http://127.0.0.1:{port}/")
        with mock.patch("webbrowser.open") as opened:
            server.main(["--background"])
        opened.assert_not_called()
        self.stop(thread, port)

    def test_mutex_held_by_another_instance_hands_over(self):
        thread, out = self.run_main("--background")
        port = self.wait_port(thread)
        with mock.patch.object(server.instance, "acquire", lambda *a: server.instance.Mutex(False)), \
                mock.patch("webbrowser.open") as opened:
            self.assertEqual(server.main([]), 0)
        opened.assert_called_once_with(f"http://127.0.0.1:{port}/")
        self.stop(thread, port)

    def test_every_port_busy_exits_1(self):
        import socket
        blockers = []
        for p in self.range:
            s = socket.socket()
            s.bind(("127.0.0.1", p))
            s.listen(1)
            blockers.append(s)
            self.addCleanup(s.close)
        with contextlib.redirect_stdout(io.StringIO()) as out, mock.patch("webbrowser.open") as opened:
            self.assertEqual(server.main(["--no-daily-check", "--no-notify"]), 1)
        self.assertIn("No free port", out.getvalue())
        opened.assert_not_called()


    def windowless(self):
        """As the built app: nowhere to print. Returns the stand-in for the message box."""
        for patch in (mock.patch.object(server, "_attach_log_if_windowless", return_value=True),
                      mock.patch.object(server.host, "tell_user"), mock.patch("webbrowser.open")):
            started = patch.start()
            self.addCleanup(patch.stop)
            if patch.attribute == "tell_user":
                told = started
        return told

    def start(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return server.main(["--no-daily-check", "--no-notify", *extra])

    def block_every_port(self):
        import socket
        for p in self.range:
            s = socket.socket()
            s.bind(("127.0.0.1", p))
            s.listen(1)
            self.addCleanup(s.close)

    def test_no_free_port_is_shown_to_someone_who_double_clicked(self):
        told = self.windowless()
        self.block_every_port()
        self.assertEqual(self.start(), 1)
        told.assert_called_once()
        self.assertIn("No free port", told.call_args[0][1])

    def test_a_background_start_shows_no_box(self):
        told = self.windowless()
        self.block_every_port()
        self.assertEqual(self.start("--background"), 1)
        told.assert_not_called()

    def test_a_first_copy_that_never_answers_is_shown(self):
        told = self.windowless()
        with mock.patch.object(server.instance, "acquire", lambda *a: server.instance.Mutex(False)), \
                mock.patch.object(server.instance, "wait_for_running", return_value=None):
            self.assertEqual(self.start(), 1)
        self.assertIn("still starting", told.call_args[0][1])

    def test_data_that_cannot_be_opened_is_shown_with_its_path(self):
        told = self.windowless()
        for where, error in ((mock.patch.object(api.App, "startup", side_effect=sqlite3.OperationalError(
                "attempt to write a readonly database")), "readonly"),
                             (mock.patch.object(api.App, "startup", side_effect=RuntimeError(
                                 "Database schema version 99 is newer than this app supports (15).")), "newer"),
                             (mock.patch.object(server.instance, "ensure_secret",
                                                side_effect=PermissionError("Access is denied")), "denied")):
            with self.subTest(error=error), where:
                told.reset_mock()
                self.assertEqual(self.start(), 1)
                told.assert_called_once()
                self.assertIn(error, told.call_args[0][1])
                self.assertIn("compass.db", told.call_args[0][1])
                self.assertFalse((self.home / "compass.port").exists())

    def test_a_damaged_data_file_is_said_to_be_damaged_and_points_to_the_backups(self):
        told = self.windowless()
        (self.home / "compass.db").write_bytes(b"not a database " * 20)
        for backup, expected in ((None, "no good backup copies"), ("damaged-compass-20260101-090000.db", "no good backup copies"),
                                 ("compass-20260101-090000.db", "not start with damaged-")):
            if backup:
                (self.home / "backups").mkdir(exist_ok=True)
                (self.home / "backups" / backup).write_bytes(b"copy")
            with self.subTest(backup=backup):
                told.reset_mock()
                self.assertEqual(self.start(), 1)
                message = told.call_args[0][1]
                self.assertIn("damaged", message)
                self.assertIn(expected, message)
                self.assertIn("backups", message)
                self.assertNotIn("written to", message)
                self.assertEqual((self.home / "compass.db").read_bytes(), b"not a database " * 20)   # left alone

    def test_data_from_a_newer_compass_is_not_blamed_on_the_folder(self):
        told = self.windowless()
        with mock.patch.object(api.App, "startup", side_effect=RuntimeError(
                "Database schema version 99 is newer than this app supports (15).")):
            self.assertEqual(self.start(), 1)
        message = told.call_args[0][1]
        self.assertIn("newer version of Compass", message)
        self.assertIn("latest version", message)
        self.assertNotIn("written to", message)

    @unittest.skipUnless(sys.platform == "win32", "the message box is Windows'")
    def test_the_box_still_appears_when_the_log_cannot_be_written(self):
        import ctypes
        (self.home / "compass.log").mkdir()          # nothing can be written there, as in a read-only folder
        logger = server.logging.getLogger("compass")
        before = list(logger.handlers)
        self.addCleanup(lambda: [logger.removeHandler(h) for h in logger.handlers if h not in before])
        for target, name in ((server.instance, "ensure_secret"), (api.App, "startup")):
            with self.subTest(failing=name), \
                    mock.patch.object(target, name, side_effect=PermissionError("Access is denied")), \
                    mock.patch.object(ctypes.windll.user32, "MessageBoxW") as box, \
                    mock.patch.object(server.sys, "stdout", None), mock.patch.object(server.sys, "stderr", None):
                self.assertEqual(server.main(["--no-daily-check", "--no-notify"]), 1)
                box.assert_called_once()
                self.assertIn("could not open its data", box.call_args[0][1])


class LogTests(unittest.TestCase):
    def test_windowless_output_goes_to_a_rotating_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "compass.db"
            logger = server.logging.getLogger("compass")
            before = list(logger.handlers)
            with mock.patch.object(server.sys, "stdout", None), mock.patch.object(server.sys, "stderr", None):
                server._attach_log_if_windowless(db)
                self.assertIsNotNone(server.sys.stdout)
                print("hello from a windowless build")
                print("partial", end="")
                server.sys.stdout.flush()
                handler = [h for h in logger.handlers if h not in before][0]
                self.addCleanup(handler.close)
                self.addCleanup(logger.removeHandler, handler)
                self.assertEqual((handler.maxBytes, handler.backupCount), (1_000_000, 2))     # live file + 2 = 3 files
                handler.close()
            text = (Path(tmp) / "compass.log").read_text(encoding="utf-8")
            self.assertIn("hello from a windowless build", text)

    def test_rotation_keeps_three_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            handler = server.rotating_log_handler(Path(tmp) / "compass.log")
            handler.maxBytes = 200
            stream = server._LogStream(handler)
            for i in range(60):
                stream.write(f"line number {i} " + "x" * 30 + "\n")
            handler.close()
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             ["compass.log", "compass.log.1", "compass.log.2"])

    def test_console_streams_are_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(server.sys, "stdout", io.StringIO()):
            server._attach_log_if_windowless(Path(tmp) / "x.db")
            self.assertFalse((Path(tmp) / "compass.log").exists())


class RequestBodyTests(unittest.TestCase):
    """A request body that is not read in full must end the connection: left in the socket it would be parsed as a
    second request with headers of the sender's choosing (X-Compass, no Origin), past every CSRF check."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        use_secret(self, tmp.name)
        self.httpd = serving(Path(tmp.name) / "a.db", self)
        self.httpd.app.startup(make_backup=False)
        self.port = self.httpd.server_address[1]

    def request(self, line, *headers, body=b""):
        head = "\r\n".join([f"{line} HTTP/1.1", f"Host: 127.0.0.1:{self.port}", *headers]) + "\r\n\r\n"
        return head.encode("ascii") + body

    def patch(self, name, *extra):
        body = json.dumps({"profile_name": name}).encode()
        return self.request("PATCH /api/settings", "X-Compass: 1", f"Content-Length: {len(body)}", *extra, body=body)

    def exchange(self, data, half_close=False):
        """Send everything on one socket; the status lines that came back, once the server has closed it."""
        received = b""
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(data)
            if half_close:
                sock.shutdown(socket.SHUT_WR)
            try:
                while chunk := sock.recv(65536):
                    received += chunk
            except ConnectionError:      # Windows resets a connection closed with unread bytes waiting
                pass
        return re.findall(rb"HTTP/1\.1 (\d{3})", received)

    def name(self):
        conn = db.connect(self.httpd.app.db_path)
        try:
            return db.get_settings(conn)["profile_name"]
        finally:
            conn.close()

    def assert_one_answer(self, line, *headers):
        hidden = self.patch("smuggled", "Connection: close")
        length = [f"Content-Length: {len(hidden)}"] if not any(
            h.lower().startswith(("content-length", "transfer-encoding")) for h in headers) else []
        statuses = self.exchange(self.request(line, *headers, *length, body=hidden))
        self.assertLessEqual(len(statuses), 1, f"{line} {headers}: {statuses}")
        self.assertEqual(self.name(), "", f"{line} {headers}: the body ran as a request")

    def test_a_cross_site_post_to_a_page_path_cannot_carry_a_second_request(self):
        self.assert_one_answer("POST /", "Origin: https://evil.example", "Content-Type: text/plain")

    def test_unread_bodies_close_the_connection_for_every_method_and_path(self):
        for line in ("GET /", "HEAD /", "OPTIONS /", "OPTIONS /api/settings", "GET /api/health", "HEAD /api/health",
                     "GET /nope", "POST /index.html", "PUT /", "PATCH /x", "DELETE /", "POST /apix"):
            with self.subTest(line):
                self.assert_one_answer(line)

    def test_a_transfer_encoding_closes_the_connection(self):
        for line in ("GET /", "GET /api/health", "OPTIONS /", "POST /", "POST /api/settings"):
            for value in ("chunked", "identity"):
                with self.subTest(line=line, value=value):
                    self.assert_one_answer(line, "X-Compass: 1", f"Transfer-Encoding: {value}")

    def test_a_bad_or_repeated_content_length_closes_the_connection(self):
        for line in ("GET /", "GET /api/health", "OPTIONS /", "POST /", "PATCH /api/settings"):
            for headers in (["Content-Length: abc"], ["Content-Length: -1"], ["Content-Length: +0"],
                            ["Content-Length: 0_0"], ["Content-Length: 0, 0"],
                            ["Content-Length: 0", "Content-Length: 0"], ["Content-Length: 0", "Content-Length: 99"]):
                with self.subTest(line=line, headers=headers):
                    self.assert_one_answer(line, "X-Compass: 1", *headers)

    def test_headers_that_cannot_be_parsed_close_the_connection(self):
        # The parser stops at the bad line, so the Content-Length after it is never seen.
        hidden = self.patch("smuggled", "Connection: close")
        statuses = self.exchange(self.request("GET /", "Bad Header : x", f"Content-Length: {len(hidden)}", body=hidden))
        self.assertLessEqual(len(statuses), 1)
        self.assertEqual(self.name(), "")

    def test_a_body_cut_short_is_not_acted_on(self):
        body = json.dumps({"profile_name": "half"}).encode()
        data = self.request("PATCH /api/settings", "X-Compass: 1", f"Content-Length: {len(body) + 50}", body=body)
        self.exchange(data, half_close=True)
        self.assertEqual(self.name(), "")

    def test_a_body_that_was_read_keeps_the_connection_open(self):
        data = self.patch("first") + self.request("GET /api/health", "Connection: close")
        self.assertEqual(self.exchange(data), [b"200", b"200"])
        self.assertEqual(self.name(), "first")

    def test_requests_without_a_body_keep_the_connection_open(self):
        data = (self.request("GET /") + self.request("GET /api/health", "Content-Length: 0")
                + self.request("OPTIONS /") + self.request("GET /api/health", "Connection: close"))
        self.assertEqual(self.exchange(data), [b"200", b"200", b"405", b"200"])


class RefusedBodyTests(unittest.TestCase):
    """A request refused before its body is read must still be answered when that body arrives late. Closing with
    bytes unread makes Windows reset the connection, and the client then loses the answer."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.httpd = serving(Path(tmp.name) / "a.db", self)
        self.httpd.app.startup(make_backup=False)

    def connect(self, line, *headers):
        port = self.httpd.server_address[1]
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(sock.close)
        head = [f"{line} HTTP/1.1", f"Host: 127.0.0.1:{port}", *headers, "", ""]
        sock.sendall("\r\n".join(head).encode())
        return sock

    def answer(self, sock):
        received = b""
        while chunk := sock.recv(65536):
            received += chunk
        return received

    def test_the_answer_survives_a_body_sent_after_it(self):
        body = b"x" * 200_000
        for line, headers, status in (
                ("POST /api/open", [f"Content-Length: {len(body)}"], b"403"),
                ("POST /index.html", [f"Content-Length: {len(body)}"], b"405"),
                ("OPTIONS /", [f"Content-Length: {len(body)}"], b"405"),
                ("POST /api/settings", ["X-Compass: 1", "Transfer-Encoding: chunked"], b"411"),
                ("POST /api/settings", ["X-Compass: 1", "Content-Length: 99999999999"], b"413")):
            with self.subTest(line=line, status=status):
                sock = self.connect(line, *headers)
                time.sleep(0.2)             # the server answers before the body is on its way
                sock.sendall(body)
                time.sleep(0.2)
                self.assertIn(b"HTTP/1.1 " + status, self.answer(sock))

    def test_a_refused_caller_that_sends_no_body_is_not_kept_waiting(self):
        sock = self.connect("POST /api/open", "Content-Length: 100")
        started = time.monotonic()
        self.assertIn(b"HTTP/1.1 403", self.answer(sock))
        self.assertLess(time.monotonic() - started, 1.0)

    def test_the_server_stops_listening_to_a_refused_caller_that_never_stops(self):
        with mock.patch.object(server, "LINGER_SECONDS", 0.3):
            sock = self.connect("POST /api/open", "Content-Length: 1000000")
            started = time.monotonic()
            with self.assertRaises(OSError):
                while time.monotonic() - started < 5:
                    sock.sendall(b"x")
                    time.sleep(0.05)


class ContentSecurityPolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.httpd = serving(Path(tmp.name) / "a.db", self)
        self.httpd.app.startup(make_backup=False)

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", path)
        response = conn.getresponse()
        response.read()
        return response

    def test_every_answer_carries_a_policy_that_runs_only_compass_scripts(self):
        for path in ("/", "/js/app.js", "/api/health", "/nope"):
            with self.subTest(path):
                policy = self.get(path).getheader("Content-Security-Policy")
                rules = dict(rule.split(" ", 1) for rule in policy.split("; "))
                self.assertEqual(rules["default-src"], "'self'")
                self.assertEqual(rules["script-src"], "'self'")
                self.assertEqual(rules["object-src"], "'none'")
                self.assertEqual(rules["base-uri"], "'none'")
                self.assertEqual(rules["frame-ancestors"], "'none'")
                self.assertNotIn("unsafe", policy)

    def test_the_page_has_nothing_the_policy_would_block(self):
        page = (server.WEB_ROOT / "index.html").read_text(encoding="utf-8")
        for tag in re.findall(r"<script\b[^>]*>", page):
            self.assertIn(" src=", tag)
        self.assertNotRegex(page, r"<style|\sstyle=|\son[a-z]+=")

