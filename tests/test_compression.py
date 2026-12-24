"""Static files and API answers: gzip when the browser accepts it, ETag + 304 for the page's own files."""

import gzip
import http.client
import json
import unittest

from app import server
from tests.test_api import ApiCase

BIG_JS = "export const lines = [\n" + "".join(f"  'line {i} of a script that repeats',\n" for i in range(200)) + "];\n"


class AcceptEncodingTests(unittest.TestCase):
    def test_gzip_is_accepted_unless_refused(self):
        for header, expected in ((None, False), ("", False), ("identity", False), ("gzip", True), ("GZIP", True),
                                 ("br, gzip;q=0.8", True), ("gzip;q=0", False), ("deflate, gzip;q=0.0", False),
                                 ("*", True), ("*;q=0", False), ("gzip;q=oops", True)):
            self.assertEqual(server.accepts_gzip(header), expected, header)

    def test_what_is_worth_compressing(self):
        for ctype in ("text/javascript; charset=utf-8", "text/css; charset=utf-8", "text/html; charset=utf-8",
                      "application/json; charset=utf-8", "application/manifest+json; charset=utf-8", "image/svg+xml"):
            self.assertTrue(server.is_compressible(ctype), ctype)
        for ctype in ("image/png", "image/jpeg", "font/woff2", "audio/mpeg", "application/octet-stream"):
            self.assertFalse(server.is_compressible(ctype), ctype)


class CompressionCase(ApiCase):
    def fetch(self, path, headers=None, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read(), resp
        finally:
            conn.close()

    def write_web(self, name, text):
        path = self.web / name
        path.write_bytes(text.encode("utf-8"))
        return path


class StaticCompressionTests(CompressionCase):
    def test_a_big_script_is_gzipped_for_a_browser_that_accepts_it(self):
        self.write_web("js/big.js", BIG_JS)
        status, body, resp = self.fetch("/js/big.js", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Encoding"), "gzip")
        self.assertIn("Accept-Encoding", resp.getheader("Vary"))
        self.assertEqual(int(resp.getheader("Content-Length")), len(body))
        self.assertEqual(gzip.decompress(body).decode("utf-8"), BIG_JS)
        self.assertLess(len(body), len(BIG_JS) // 4)

    def test_without_accept_encoding_the_bytes_are_plain(self):
        self.write_web("js/big.js", BIG_JS)
        status, body, resp = self.fetch("/js/big.js")
        self.assertEqual(status, 200)
        self.assertIsNone(resp.getheader("Content-Encoding"))
        self.assertEqual(body.decode("utf-8"), BIG_JS)
        self.assertIn("Accept-Encoding", resp.getheader("Vary"))

    def test_a_small_file_is_left_alone(self):
        status, body, resp = self.fetch("/js/app.js", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertIsNone(resp.getheader("Content-Encoding"))
        self.assertEqual(body, b"export const x = 1;")

    def test_images_are_not_compressed(self):
        (self.web / "img.png").write_bytes(b"\x89PNG" + b"0" * 4000)
        status, body, resp = self.fetch("/img.png", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertIsNone(resp.getheader("Content-Encoding"))
        self.assertEqual(len(body), 4004)

    def test_a_changed_file_is_served_changed(self):
        self.write_web("js/big.js", BIG_JS)
        self.fetch("/js/big.js", {"Accept-Encoding": "gzip"})
        self.write_web("js/big.js", BIG_JS + "export const more = 2;\n")
        _, body, _ = self.fetch("/js/big.js", {"Accept-Encoding": "gzip"})
        self.assertTrue(gzip.decompress(body).decode("utf-8").endswith("export const more = 2;\n"))


class EtagTests(CompressionCase):
    def test_same_etag_gets_a_304_with_no_body(self):
        status, _, resp = self.fetch("/css/app.css")
        etag = resp.getheader("ETag")
        self.assertEqual(status, 200)
        self.assertTrue(etag)
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")
        status, body, resp = self.fetch("/css/app.css", {"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        self.assertEqual(resp.getheader("ETag"), etag)

    def test_the_etag_matches_with_gzip_too(self):
        self.write_web("js/big.js", BIG_JS)
        _, _, plain = self.fetch("/js/big.js")
        status, _, _ = self.fetch("/js/big.js", {"If-None-Match": plain.getheader("ETag"), "Accept-Encoding": "gzip"})
        self.assertEqual(status, 304)

    def test_a_list_of_etags_and_a_star_match(self):
        _, _, resp = self.fetch("/css/app.css")
        etag = resp.getheader("ETag")
        self.assertEqual(self.fetch("/css/app.css", {"If-None-Match": f'"other", {etag}'})[0], 304)
        self.assertEqual(self.fetch("/css/app.css", {"If-None-Match": "*"})[0], 304)

    def test_another_etag_gets_the_file(self):
        status, body, _ = self.fetch("/css/app.css", {"If-None-Match": '"nope"'})
        self.assertEqual(status, 200)
        self.assertEqual(body, b"body{color:#111}")

    def test_a_changed_file_gets_a_new_etag(self):
        self.write_web("js/moving.js", "a")
        _, _, first = self.fetch("/js/moving.js")
        self.write_web("js/moving.js", "bb")
        status, body, second = self.fetch("/js/moving.js", {"If-None-Match": first.getheader("ETag")})
        self.assertEqual(status, 200)
        self.assertEqual(body, b"bb")
        self.assertNotEqual(first.getheader("ETag"), second.getheader("ETag"))

    def test_missing_files_have_no_etag(self):
        status, _, resp = self.fetch("/js/none.js", {"If-None-Match": "*"})
        self.assertEqual(status, 404)
        self.assertIsNone(resp.getheader("ETag"))

    def test_api_answers_carry_no_etag(self):
        self.assertIsNone(self.fetch("/api/health")[2].getheader("ETag"))


class ApiCompressionTests(CompressionCase):
    def test_a_big_api_answer_is_gzipped_and_decodes_to_the_same_data(self):
        _, plain, plain_resp = self.fetch("/api/courses")
        self.assertGreaterEqual(len(plain), server.MIN_COMPRESS, "the seed should give a big enough answer")
        self.assertIsNone(plain_resp.getheader("Content-Encoding"))
        status, body, resp = self.fetch("/api/courses", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(resp.getheader("Content-Encoding"), "gzip")
        self.assertEqual(int(resp.getheader("Content-Length")), len(body))
        self.assertEqual(json.loads(gzip.decompress(body)), json.loads(plain))
        self.assertEqual(resp.getheader("Content-Type"), plain_resp.getheader("Content-Type"))

    def test_a_small_api_answer_is_not_compressed(self):
        status, body, resp = self.fetch("/api/health", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertIsNone(resp.getheader("Content-Encoding"))
        self.assertTrue(json.loads(body)["ok"])

    def test_errors_are_not_compressed(self):
        status, body, resp = self.fetch("/api/nothing-here", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 404)
        self.assertIsNone(resp.getheader("Content-Encoding"))
        self.assertIn("error", json.loads(body))


if __name__ == "__main__":
    unittest.main()
