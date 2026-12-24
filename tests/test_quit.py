"""POST /api/quit: the button and Quit Compass.vbs close Compass. The stop function is a fake: no test stops a real server."""

from pathlib import Path

from tests.test_api import ApiCase

ROOT = Path(__file__).resolve().parent.parent


class QuitTests(ApiCase):
    def tearDown(self):
        self.app.request_stop = None

    def test_it_stops_the_server_after_answering(self):
        stops = []
        self.app.request_stop = lambda: stops.append(1)
        self.assertEqual(self.ok(self.post("/api/quit", {})), {"ok": True, "stopping": True})
        self.assertEqual(stops, [1])

    def test_it_needs_the_compass_header_like_every_write(self):
        stops = []
        self.app.request_stop = lambda: stops.append(1)
        status, _, _ = self.request("POST", "/api/quit", {}, write_header=False)
        self.assertEqual(status, 403)
        self.assertEqual(stops, [])

    def test_it_is_a_post_only_route(self):
        self.app.request_stop = lambda: self.fail("a GET must not stop the server")
        self.assertNotEqual(self.get("/api/quit")[0], 200)

    def test_without_a_server_to_stop_it_says_so(self):
        self.rejects(self.post("/api/quit", {}), 409, "close itself")

    def test_the_vbs_script_posts_to_the_local_server_only(self):
        text = (ROOT / "Quit Compass.vbs").read_text(encoding="utf-8")
        self.assertIn('"http://127.0.0.1:" & port & "/api/quit"', text)
        self.assertIn("compass.port", text)
        self.assertIn('setRequestHeader "X-Compass", "1"', text)
        self.assertNotIn("Kill", text)
