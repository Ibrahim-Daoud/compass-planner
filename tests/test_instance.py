import functools
import json
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from app import api, instance, server


def use_secret(case, directory):
    """Give this test its own data folder with a secret, so probes can prove a server is Compass."""
    patcher = mock.patch.dict("os.environ", {"COMPASS_HOME": str(directory)})
    patcher.start()
    case.addCleanup(patcher.stop)
    return instance.ensure_secret()


def serve_compass(case, db_file, secret=None):
    app = api.App(db_file)
    app.secret = secret if secret is not None else instance.read_secret()
    httpd = server.make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    case.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
    return httpd.server_address[1]


def serve_other(case, body=b"<html>not compass</html>", ctype="text/html"):
    """Some other program on a port: answers every GET with ``body``."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    case.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
    return httpd.server_address[1]


def serve_relay(case, target):
    """A program squatting on a port that passes every question on to the Compass on ``target``."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = opener.open(f"http://127.0.0.1:{target}{self.path}", timeout=10).read()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    case.addCleanup(lambda: (httpd.shutdown(), httpd.server_close()))
    return httpd.server_address[1]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class MutexTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "named mutex is Windows only")
    def test_second_holder_of_the_same_name_is_told_so(self):
        name = r"Local\CompassTest" + uuid.uuid4().hex
        first = instance.acquire(name)
        self.addCleanup(first.release)
        self.assertTrue(first.owned)
        second = instance.acquire(name)
        self.assertFalse(second.owned)
        first.release()
        third = instance.acquire(name)
        self.addCleanup(third.release)
        self.assertTrue(third.owned)

    def test_the_real_name(self):
        self.assertEqual(instance.MUTEX_NAME, r"Local\CompassApp")

    def test_non_windows_is_a_no_op(self):
        from unittest import mock
        with mock.patch.object(instance.sys, "platform", "linux"):
            self.assertTrue(instance.acquire().owned)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        use_secret(self, self.tmpdir)

    def patient_probe(self):
        """These tests are about which port is trusted, not how fast: a busy machine must not decide them."""
        patcher = mock.patch.object(instance, "probe", functools.partial(instance.probe, timeout=10))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_health_answer_does_not_wait_for_the_database(self):
        """A launch waits less than a second for it, and opening a database can take longer on a busy disk or while
        another connection holds it."""
        port = serve_compass(self, self.tmpdir / "a.db")
        with mock.patch.object(api.App, "connect", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertIsNotNone(instance.probe(port, timeout=10))
        self.assertFalse((self.tmpdir / "a.db").exists())

    def test_recognises_compass(self):
        self.patient_probe()
        port = serve_compass(self, self.tmpdir / "a.db")
        health = instance.probe(port)
        self.assertEqual(health["app"], "compass")

    def test_never_accepts_another_program(self):
        self.assertIsNone(instance.probe(serve_other(self)))
        self.assertIsNone(instance.probe(serve_other(self, json.dumps({"ok": True, "version": "1"}).encode(),
                                                     "application/json")))
        self.assertIsNone(instance.probe(serve_other(self, b"not json", "application/json")))

    def test_a_compass_without_the_secret_is_not_trusted(self):
        """Another program (or user) on the shared port can copy the health answer but not the proof."""
        impostor = serve_compass(self, self.tmpdir / "b.db", secret=b"f" * 64)
        self.assertIsNone(instance.probe(impostor))
        # one that echoes a fixed proof, or none at all
        fixed = json.dumps({"ok": True, "app": "compass", "version": "1", "proof": "0" * 64}).encode()
        self.assertIsNone(instance.probe(serve_other(self, fixed, "application/json")))
        plain = json.dumps({"ok": True, "app": "compass", "version": "1"}).encode()
        self.assertIsNone(instance.probe(serve_other(self, plain, "application/json")))

    def test_a_relayed_proof_is_not_trusted(self):
        """The proof names the port that gave it, so passing our question on to the real Compass proves nothing."""
        self.patient_probe()
        real = serve_compass(self, self.tmpdir / "a.db")
        relay = serve_relay(self, real)
        self.assertIsNone(instance.probe(relay))
        f = self.tmpdir / "compass.port"
        instance.write_port(free_port(), f)                                 # a stale port file, so the range is searched
        self.assertEqual(instance.find_running(f, ports=[relay, real]), real)

    def test_no_secret_file_means_nothing_is_trusted(self):
        port = serve_compass(self, self.tmpdir / "a.db")
        (self.tmpdir / "compass.secret").unlink()
        self.assertIsNone(instance.probe(port))

    def test_the_secret_is_created_once_and_kept(self):
        first = instance.ensure_secret()
        self.assertEqual(len(first), 64)
        self.assertEqual(instance.ensure_secret(), first)

    def test_nothing_listening(self):
        self.assertIsNone(instance.probe(free_port()))

    def test_port_file_round_trip_and_clear_only_if_ours(self):
        f = self.tmpdir / "compass.port"
        self.assertIsNone(instance.read_port(f))
        instance.write_port(8766, f)
        self.assertEqual(instance.read_port(f), 8766)
        instance.clear_port(9999, f)                    # someone else's port: leave it
        self.assertEqual(instance.read_port(f), 8766)
        instance.clear_port(8766, f)
        self.assertFalse(f.exists())
        f.write_text("junk", encoding="utf-8")
        self.assertIsNone(instance.read_port(f))

    def test_find_running_prefers_the_port_file(self):
        self.patient_probe()
        f = self.tmpdir / "compass.port"
        port = serve_compass(self, self.tmpdir / "a.db")
        instance.write_port(port, f)
        self.assertEqual(instance.find_running(f, ports=range(0)), port)

    def test_find_running_scans_the_range_when_the_file_is_stale(self):
        self.patient_probe()
        f = self.tmpdir / "compass.port"
        instance.write_port(free_port(), f)
        other = serve_other(self)
        port = serve_compass(self, self.tmpdir / "a.db")
        self.assertEqual(instance.find_running(f, ports=[other, port]), port)

    def test_find_running_ignores_an_impostor_in_the_port_file(self):
        f = self.tmpdir / "compass.port"
        impostor = serve_compass(self, self.tmpdir / "b.db", secret=b"e" * 64)
        instance.write_port(impostor, f)
        self.assertIsNone(instance.find_running(f, ports=[impostor]))

    def test_find_running_ignores_a_non_compass_port_file(self):
        f = self.tmpdir / "compass.port"
        instance.write_port(serve_other(self), f)
        self.assertIsNone(instance.find_running(f, ports=range(0)))


class HandOverTests(unittest.TestCase):
    def test_a_second_launch_waits_long_enough_for_a_slow_first_start(self):
        args = server.parse_args(["--no-browser"])
        with mock.patch.object(instance, "wait_for_running", return_value=8765) as wait:
            self.assertEqual(server._hand_over(args), 0)
        self.assertGreaterEqual(wait.call_args.kwargs["seconds"], 20)

    def test_it_says_so_when_the_first_one_never_answers(self):
        args = server.parse_args(["--no-browser"])
        with mock.patch.object(instance, "wait_for_running", return_value=None),                 mock.patch("sys.stdout"):
            self.assertEqual(server._hand_over(args), 1)


class HealthChallengeTests(unittest.TestCase):
    def test_health_without_a_challenge_gives_no_proof(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        use_secret(self, tmp.name)
        port = serve_compass(self, Path(tmp.name) / "a.db")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        body = json.loads(opener.open(f"http://127.0.0.1:{port}/api/health").read())
        self.assertNotIn("proof", body)
        body = json.loads(opener.open(f"http://127.0.0.1:{port}/api/health?challenge=abcdef012345").read())
        self.assertEqual(body["proof"], instance.proof(instance.read_secret(), port, "abcdef012345"))


if __name__ == "__main__":
    unittest.main()
