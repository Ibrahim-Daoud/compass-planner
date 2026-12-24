"""app/ollama.py with urllib replaced: loopback only, timeouts, bad answers. No real network."""

import io
import json
import socket
import unittest
import urllib.error
import urllib.request
from unittest import mock

import tests  # noqa: F401  (blocks the real Ollama for the whole run)
from app import ollama


class FakeResponse:
    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]


class FakeServer:
    """Replaces ``ollama._open``: answers by path and remembers every request."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, request, timeout):
        path = request.full_url.split("11434", 1)[1]
        body = json.loads(request.data.decode("utf-8")) if request.data else None
        self.calls.append({"url": request.full_url, "path": path, "method": request.get_method(), "body": body,
                           "timeout": timeout, "headers": dict(request.header_items())})
        answer = self.routes[path]
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(answer)

    def last(self, path):
        return [c for c in self.calls if c["path"] == path][-1]


TAGS = {"models": [{"name": "qwen3:8b", "model": "qwen3:8b"}, {"name": "qwen3.5:4b", "model": "qwen3.5:4b"}]}
PS = {"models": [{"name": "qwen3:8b", "model": "qwen3:8b"}]}
CHAT = {"message": {"role": "assistant", "content": '{"actions":[]}'}, "done": True, "load_duration": 2_000_000_000,
        "prompt_eval_count": 1200, "eval_count": 40}


def http_error(code, body=b"{}"):
    return urllib.error.HTTPError("http://127.0.0.1:11434/x", code, "x", {}, io.BytesIO(body))


class OriginTests(unittest.TestCase):
    def test_loopback_is_accepted(self):
        self.assertEqual(ollama.origin("http://127.0.0.1:11434"), "http://127.0.0.1:11434")
        self.assertEqual(ollama.origin("http://localhost:11434"), "http://127.0.0.1:11434")   # connects by IP
        self.assertEqual(ollama.origin("http://127.0.0.1"), "http://127.0.0.1:11434")
        self.assertEqual(ollama.origin("http://LOCALHOST:9"), "http://127.0.0.1:9")

    def test_everything_else_is_refused(self):
        for url in ("http://example.com:11434", "http://127.0.0.1.evil.com:11434", "http://localhost.evil.com",
                    "http://localhost@evil.example:11434", "http://user:pw@127.0.0.1:11434", "https://127.0.0.1:11434",
                    "http://0.0.0.0:11434", "http://[::1]:11434", "http://192.168.1.5:11434", "ftp://127.0.0.1",
                    "127.0.0.1:11434", "", "http://127.0.0.1:notaport"):
            with self.assertRaises(ValueError, msg=url):
                ollama.origin(url)

    def test_a_refused_host_never_opens_a_socket(self):
        server = FakeServer({})
        with mock.patch.object(ollama, "_open", server):
            for call in (lambda: ollama.status("qwen3:8b", base_url="http://example.com:11434"),
                         lambda: ollama.chat("qwen3:8b", [], base_url="http://10.0.0.5:11434")):
                result = call()
                self.assertFalse(result.get("ok", result.get("up")))
                self.assertIn(result["reason"], ("refused",))
        self.assertEqual(server.calls, [])

    def test_no_proxy_and_no_redirect(self):
        with mock.patch.dict("os.environ", {"HTTP_PROXY": "http://proxy.example:3128", "http_proxy": "http://proxy.example:3128"}):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), ollama._NoRedirect)
        self.assertFalse([h for h in ollama._OPENER.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies])
        self.assertFalse([h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies])
        self.assertIsNone(ollama._NoRedirect().redirect_request(None, None, 302, "Found", {}, "http://evil.example/"))

    def test_the_real_opener_is_used_by_urlopen_only(self):
        fake = mock.Mock()
        with mock.patch.object(ollama, "_OPENER", fake):
            ollama._urlopen("request", 3)
        fake.open.assert_called_once_with("request", timeout=3)


class StatusTests(unittest.TestCase):
    def status(self, routes, model="qwen3:8b"):
        server = FakeServer(routes)
        with mock.patch.object(ollama, "_open", server):
            return ollama.status(model), server

    def test_up_pulled_and_loaded(self):
        out, server = self.status({"/api/tags": TAGS, "/api/ps": PS})
        self.assertEqual((out["up"], out["pulled"], out["loaded"], out["reason"]), (True, True, True, None))
        self.assertEqual(out["models"], ["qwen3.5:4b", "qwen3:8b"])
        self.assertEqual({c["timeout"] for c in server.calls}, {0.5})
        self.assertTrue(all(c["method"] == "GET" and c["body"] is None for c in server.calls))

    def test_pulled_but_not_loaded(self):
        out, _ = self.status({"/api/tags": TAGS, "/api/ps": {"models": []}}, model="qwen3.5:4b")
        self.assertEqual((out["up"], out["pulled"], out["loaded"]), (True, True, False))

    def test_not_pulled_skips_the_second_call(self):
        out, server = self.status({"/api/tags": {"models": []}}, model="qwen3:8b")
        self.assertEqual((out["up"], out["pulled"], out["reason"]), (True, False, "not_pulled"))
        self.assertEqual([c["path"] for c in server.calls], ["/api/tags"])

    def test_latest_tag_matches_a_bare_name(self):
        out, _ = self.status({"/api/tags": {"models": [{"name": "llama3:latest"}]}, "/api/ps": {"models": []}}, "llama3")
        self.assertTrue(out["pulled"])
        self.assertFalse(ollama.has_model(["qwen3:8b"], "qwen3"))
        self.assertFalse(ollama.has_model([], ""))

    def test_connection_refused_is_down(self):
        out, server = self.status({"/api/tags": urllib.error.URLError(ConnectionRefusedError(10061, "refused"))})
        self.assertEqual((out["up"], out["reason"]), (False, "down"))
        self.assertEqual(len(server.calls), 1)

    def test_timeout_is_a_timeout(self):
        for err in (socket.timeout("slow"), urllib.error.URLError(socket.timeout("slow")), TimeoutError()):
            out, _ = self.status({"/api/tags": err})
            self.assertEqual((out["up"], out["reason"]), (False, "timeout"), repr(err))

    def test_ps_failing_only_means_not_loaded(self):
        out, _ = self.status({"/api/tags": TAGS, "/api/ps": socket.timeout("slow")})
        self.assertEqual((out["up"], out["pulled"], out["loaded"]), (True, True, False))

    def test_garbage_tags_do_not_raise(self):
        out, _ = self.status({"/api/tags": b"<html>not json</html>"})
        self.assertEqual((out["up"], out["reason"]), (False, "bad_response"))
        out, _ = self.status({"/api/tags": {"models": "nope"}})
        self.assertEqual((out["up"], out["pulled"]), (True, False))


class ChatTests(unittest.TestCase):
    MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
    SCHEMA = {"type": "object", "properties": {"actions": {"type": "array"}}}

    def chat(self, answer, **kw):
        server = FakeServer({"/api/chat": answer})
        with mock.patch.object(ollama, "_open", server):
            return ollama.chat("qwen3:8b", self.MESSAGES, self.SCHEMA, **kw), server

    def test_request_shape(self):
        out, server = self.chat(CHAT, timeout=12)
        call = server.last("/api/chat")
        body = call["body"]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "http://127.0.0.1:11434/api/chat")
        self.assertEqual(call["timeout"], 12)
        self.assertEqual(call["headers"].get("Content-type"), "application/json")
        self.assertEqual((body["model"], body["stream"], body["think"], body["keep_alive"]), ("qwen3:8b", False, False, "10m"))
        self.assertEqual(body["format"], self.SCHEMA)
        self.assertEqual(body["messages"], self.MESSAGES)
        self.assertEqual((body["options"]["temperature"], body["options"]["num_ctx"]), (0, 6144))

    def test_json_mode_without_a_schema_and_option_overrides(self):
        server = FakeServer({"/api/chat": CHAT})
        with mock.patch.object(ollama, "_open", server):
            ollama.chat("m", self.MESSAGES, options={"temperature": 0.3})
        body = server.last("/api/chat")["body"]
        self.assertEqual(body["format"], "json")
        self.assertEqual((body["options"]["temperature"], body["options"]["num_ctx"]), (0.3, 6144))

    def test_the_answer(self):
        out, _ = self.chat(CHAT)
        self.assertTrue(out["ok"])
        self.assertEqual(out["content"], '{"actions":[]}')
        self.assertEqual((out["load_ms"], out["prompt_tokens"], out["output_tokens"]), (2000, 1200, 40))
        self.assertIsInstance(out["ms"], int)

    def test_default_timeout_is_the_warm_one(self):
        _, server = self.chat(CHAT)
        self.assertEqual(server.last("/api/chat")["timeout"], ollama.WARM_TIMEOUT)
        self.assertEqual((ollama.LOAD_TIMEOUT, ollama.WARM_TIMEOUT, ollama.STATUS_TIMEOUT), (30.0, 15.0, 0.5))

    def test_timeout_down_and_http_errors_return_a_reason(self):
        cases = [(socket.timeout("x"), "timeout"), (TimeoutError(), "timeout"),
                 (urllib.error.URLError(socket.timeout("x")), "timeout"),
                 (urllib.error.URLError(ConnectionRefusedError()), "down"), (ConnectionResetError(), "down"),
                 (http_error(404, b'{"error":"model not found"}'), "not_pulled"), (http_error(500, b"boom"), "error"),
                 (http_error(500, b'{"error":"out of memory"}'), "error")]
        for err, reason in cases:
            out, _ = self.chat(err)
            self.assertFalse(out["ok"], repr(err))
            self.assertEqual(out["reason"], reason, repr(err))
        out, _ = self.chat(http_error(500, b'{"error":"out of memory"}'))
        self.assertIn("out of memory", out["detail"])

    def test_bad_answers_return_bad_response(self):
        for answer in (b"not json", b"\xff\xfe", {"done": True}, {"message": {"content": None}}, {"message": "x"}, []):
            out, _ = self.chat(answer)
            self.assertEqual((out["ok"], out["reason"]), (False, "bad_response"), repr(answer))

    def test_an_oversized_answer_is_refused(self):
        with mock.patch.object(ollama, "MAX_BODY", 50):
            out, _ = self.chat(json.dumps(CHAT).encode("utf-8"))
        self.assertEqual((out["ok"], out["reason"]), (False, "bad_response"))

    def test_unusable_json_content_is_returned_as_text(self):
        """The client does not judge the content: that is assistant_prompt's job."""
        out, _ = self.chat({"message": {"content": "not json at all"}})
        self.assertEqual((out["ok"], out["content"]), (True, "not json at all"))


class TestsCannotReachOllamaTests(unittest.TestCase):
    def test_the_default_is_blocked_in_the_suite(self):
        """tests/__init__ replaces ``_open``, so a test that forgets to mock sees Ollama as down."""
        self.assertIsNot(ollama._open, ollama._urlopen)
        self.assertEqual(ollama.status("qwen3:8b")["reason"], "down")
        self.assertEqual(ollama.chat("qwen3:8b", [])["reason"], "down")


if __name__ == "__main__":
    unittest.main()
