"""One Compass at a time, on a known port.

* ``acquire()`` takes the named Windows mutex ``Local\\CompassApp`` (no-op elsewhere).
* ``probe(port)`` asks ``/api/health`` whether the thing on a port really is Compass; only that answer counts, so a
  page from some other program is never opened.
* ``find_running()`` looks at the port file first, then at the whole port range.
* The port on 127.0.0.1 is shared by every program and every Windows user on the PC, so "answers /api/health" is not
  enough. Compass keeps a random secret in the data folder (``compass.secret``); ``/api/health?challenge=N`` answers
  ``HMAC(secret, "port:N")`` with the port it listens on, and ``probe`` only accepts that proof for the port it asked.
  A program that cannot read the user's data folder cannot pass for Compass, not even by passing the question on to
  the real one.
* ``write_port`` / ``clear_port`` keep the port file (``compass.port`` in the data folder) honest.
"""

from __future__ import annotations

import hmac
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app import paths

MUTEX_NAME = r"Local\CompassApp"
HOST = "127.0.0.1"
FIRST_PORT = 8765
LAST_PORT = 8775
PORT_RANGE = range(FIRST_PORT, LAST_PORT + 1)
ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5
SYNCHRONIZE = 0x00100000

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Mutex:
    """Result of ``acquire``: ``owned`` is False when another Compass already holds the name."""

    def __init__(self, owned: bool, handle=None):
        self.owned = owned
        self.handle = handle

    def release(self) -> None:
        if self.handle and sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(self.handle)
            except (OSError, AttributeError):
                pass
        self.handle = None


def acquire(name: str = MUTEX_NAME) -> Mutex:
    if sys.platform != "win32":
        return Mutex(True)
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            return Mutex(True)                      # could not ask: do not block the launch
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return Mutex(False)
        return Mutex(True, handle)
    except (OSError, AttributeError, ValueError):
        return Mutex(True)


def held(name: str = MUTEX_NAME) -> bool:
    """True while some program holds the one-instance name, so Compass has not ended even if its port has closed.
    Only looks (``acquire`` would take the name for a moment). Always False where there is no named mutex."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.OpenMutexW.restype = wintypes.HANDLE
        handle = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED      # there, but not ours to open
        kernel32.CloseHandle(handle)
        return True
    except (OSError, AttributeError, ValueError):
        return False


def _valid_secret(text: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{64}", text))


def read_secret(path: Path | None = None) -> bytes | None:
    """The secret in ``compass.secret``, or None when there is none (or it is damaged)."""
    try:
        text = (path or paths.secret_file()).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None
    return text.encode("ascii") if _valid_secret(text) else None


def ensure_secret(path: Path | None = None) -> bytes:
    """Read the secret, creating it (random, 256 bits) the first time Compass starts."""
    target = path or paths.secret_file()
    found = read_secret(target)
    if found:
        return found
    secret = os.urandom(32).hex()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(secret, encoding="ascii")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)
    return secret.encode("ascii")


def proof(secret: bytes, port: int, challenge: str) -> str:
    return hmac.new(secret, f"{port}:{challenge}".encode("utf-8"), hashlib.sha256).hexdigest()


def probe(port: int, timeout: float = 0.8, secret: bytes | None = None) -> dict | None:
    """The ``/api/health`` answer if *our* Compass is listening on ``port``, else None. The answer must prove that
    the server knows this user's secret; without a secret file nothing is trusted."""
    secret = secret or read_secret()
    if not secret:
        return None
    challenge = os.urandom(16).hex()
    try:
        with _NO_PROXY.open(f"http://{HOST}:{port}/api/health?challenge={challenge}", timeout=timeout) as resp:
            body = json.loads(resp.read(4096) or b"{}")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    if (isinstance(body, dict) and body.get("app") == "compass"
            and hmac.compare_digest(str(body.get("proof") or ""), proof(secret, port, challenge))):
        return body
    return None


def read_port(path: Path | None = None) -> int | None:
    try:
        value = int((path or paths.port_file()).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return value if 0 < value < 65536 else None


def write_port(port: int, path: Path | None = None) -> None:
    target = path or paths.port_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(port), encoding="utf-8")
    except OSError:
        pass


def clear_port(port: int, path: Path | None = None) -> None:
    """Remove the port file, but only if it still names ``port`` (a newer Compass may own it by now)."""
    target = path or paths.port_file()
    if read_port(target) == port:
        try:
            target.unlink()
        except OSError:
            pass


def find_running(path: Path | None = None, ports=PORT_RANGE) -> int | None:
    """Port of a running Compass: the port file's, otherwise the first one in the range that answers."""
    saved = read_port(path)
    if saved is not None and probe(saved):
        return saved
    rest = [p for p in ports if p != saved]
    if not rest:
        return None
    # Probe the range at once: a port nothing listens on can take a while to refuse on some Windows setups.
    with ThreadPoolExecutor(max_workers=len(rest)) as pool:
        answers = list(pool.map(probe, rest))
    for port, answer in zip(rest, answers):
        if answer:
            return port
    return None


def wait_for_running(path: Path | None = None, seconds: float = 4.0, ports=PORT_RANGE) -> int | None:
    """``find_running`` with patience: a second launch can arrive while the first is still binding its port."""
    end = time.monotonic() + seconds
    while True:
        port = find_running(path, ports)
        if port is not None or time.monotonic() >= end:
            return port
        time.sleep(0.25)
