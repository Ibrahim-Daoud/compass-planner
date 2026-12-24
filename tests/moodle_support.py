"""Fakes for the Moodle tests: an in-memory Credential Manager, a fake HTTP layer and a network guard.

No test may open a real connection. ``NoNetwork`` makes any attempt to reach a non-loopback host fail loudly, and
``app.moodle._urlopen`` is replaced by ``FakeMoodle`` wherever a call is expected.
"""

import base64
import hashlib
import json
import logging
import socket
import urllib.error
from contextlib import ExitStack
from unittest import mock
from urllib.parse import parse_qs

from app import moodle, wincred
from app.host import filesecret
from tests import TEST_BASE

logging.getLogger("compass.moodle").addHandler(logging.NullHandler())      # keep test output quiet

#: A made-up key (32 hex characters like Moodle's) that must never show up in a response or a log line.
TOKEN = "0123456789abcdef0123456789abcdef"
PRIVATE_TOKEN = "fedcba9876543210fedcba9876543210"
PASSPORT = "1a2b3c4d5e6f7a8b"


def make_link(passport=PASSPORT, token=TOKEN, private=None, root=TEST_BASE, pad=True, quote=False):
    """The ``moodlemobile://token=...`` link Moodle's launch.php redirects to."""
    sig = hashlib.md5((root + passport).encode()).hexdigest()
    text = ":::".join([sig, token] + ([private] if private else []))
    data = base64.b64encode(text.encode()).decode()
    if not pad:
        data = data.rstrip("=")
    if quote:
        data = data.replace("=", "%3D")
    return "moodlemobile://token=" + data


class FakeCredStore:
    """Replaces ``app.wincred`` read/write/delete/available with a dict. Never touches the real store."""

    def __init__(self, available=True, fail=False):
        self.items = {}
        self.is_available = available
        self.fail = fail

    def _guard(self):
        if not self.is_available or self.fail:
            raise wincred.WinCredError("Windows Credential Manager is not available on this system.")

    def read(self, target):
        wincred._check_target(target)
        self._guard()
        return self.items.get(target)

    def write(self, target, secret, user_name="Compass"):
        wincred._check_target(target)
        self._guard()
        self.items[target] = secret

    def delete(self, target):
        wincred._check_target(target)
        self._guard()
        return self.items.pop(target, None) is not None

    def patches(self):
        return [mock.patch.object(wincred, "read", self.read), mock.patch.object(wincred, "write", self.write),
                mock.patch.object(wincred, "delete", self.delete),
                mock.patch.object(wincred, "available", lambda: self.is_available),
                mock.patch.object(filesecret, "available", lambda: self.is_available)]


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def read(self, limit=None):
        data = self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode("utf-8")
        return data if limit is None else data[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeMoodle:
    """Stands in for ``moodle._urlopen``. ``handlers`` maps a wsfunction to a payload or a callable(params)."""

    def __init__(self, handlers=None, error=None):
        self.handlers = handlers or {}
        self.error = error
        self.requests = []

    def __call__(self, request, timeout):
        body = request.data.decode("ascii") if request.data else ""
        params = {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}
        self.requests.append({"url": request.full_url, "method": request.get_method(), "params": params,
                              "headers": dict(request.header_items()), "timeout": timeout, "body": body})
        if self.error:
            raise self.error
        handler = self.handlers.get(params.get("wsfunction"))
        if handler is None:
            return FakeResponse({"exception": "moodle_exception", "errorcode": "servicenotavailable",
                                 "message": "no handler"})
        return FakeResponse(handler(params) if callable(handler) else handler)

    @property
    def functions(self):
        return [r["params"].get("wsfunction") for r in self.requests]


SITE_INFO = {"sitename": "Example University", "username": "student1", "firstname": "Test", "lastname": "Student",
             "fullname": "Test Student", "userid": 4242, "siteurl": TEST_BASE,
             "functions": [{"name": "core_webservice_get_site_info", "version": "2024"}]}


def http_error(code=503):
    return urllib.error.HTTPError(TEST_BASE, code, "Service Unavailable", {}, None)


_REAL_CREATE_CONNECTION = socket.create_connection


def _guarded_create_connection(address, *args, **kwargs):
    if address[0] not in ("127.0.0.1", "localhost", "::1"):
        raise AssertionError(f"test tried to open a real connection to {address[0]}")
    return _REAL_CREATE_CONNECTION(address, *args, **kwargs)


class NoNetwork(ExitStack):
    """Context that refuses every connection except to this computer, and fake credentials."""

    def __init__(self, store=None, urlopen=None):
        super().__init__()
        self.store = store or FakeCredStore()
        self.urlopen = urlopen

    def __enter__(self):
        super().__enter__()
        for p in self.store.patches():
            self.enter_context(p)
        self.enter_context(mock.patch.object(socket, "create_connection", _guarded_create_connection))
        if self.urlopen is not None:
            self.enter_context(mock.patch.object(moodle, "_urlopen", self.urlopen))
        else:
            self.enter_context(mock.patch.object(moodle, "_urlopen", side_effect=AssertionError("unexpected Moodle call")))
        moodle.CONNECT.reset()
        return self

    def __exit__(self, *exc):
        moodle.CONNECT.reset()
        return super().__exit__(*exc)
