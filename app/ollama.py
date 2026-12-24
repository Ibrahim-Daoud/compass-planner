"""A small client for the local Ollama server (V3-DESIGN 2.1, 2.3, 2.8).

Loopback only: the address is fixed in code, never a setting, and any host other than
``127.0.0.1`` or ``localhost`` is refused before a socket is opened. No proxy is used and
redirects are not followed, so a request cannot be sent anywhere else.

Nothing here raises to the caller. ``status`` and ``chat`` return a dict: ``ok`` is True with
the answer, or False with a ``reason`` (``down``, ``timeout``, ``refused``, ``not_pulled``,
``bad_response`` or ``error``) and a short ``detail`` for the log.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

BASE_URL = "http://127.0.0.1:11434"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")

STATUS_TIMEOUT = 0.5        # seconds for /api/tags and /api/ps
LOAD_TIMEOUT = 30.0         # a chat while the model is not loaded yet (a first load can take 15 s on a laptop)
WARM_TIMEOUT = 15.0         # a chat once it is loaded
KEEP_ALIVE = "10m"          # frees the GPU ten minutes after the last request
MAX_BODY = 2_000_000        # bytes read from any answer

DEFAULT_OPTIONS = {"temperature": 0, "num_ctx": 6144, "num_predict": 700, "seed": 7}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _urlopen(request, timeout):
    """The one place a socket is opened. Tests replace ``_open``; this stays as it is."""
    return _OPENER.open(request, timeout=timeout)


_open = _urlopen


def failure(reason: str, detail: str = "") -> dict:
    return {"ok": False, "reason": reason, "detail": detail[:200]}


def origin(base_url: str = BASE_URL) -> str:
    """``http://127.0.0.1:port`` for a loopback address; ValueError for anything else."""
    try:
        parts = urlsplit(base_url)
        port = parts.port or 11434
    except ValueError:
        raise ValueError("The address is not valid") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "http" or host not in LOOPBACK_HOSTS or parts.username or parts.password:
        raise ValueError("Only the loopback address (127.0.0.1) is allowed")
    return f"http://127.0.0.1:{port}"          # "localhost" can resolve to ::1 first, which Ollama is not on


def _call(path: str, payload, timeout: float, base_url: str) -> dict:
    """GET (payload None) or POST JSON. ``{"ok": True, "data": ...}`` or a failure."""
    try:
        url = origin(base_url) + path
    except ValueError as exc:
        return failure("refused", str(exc))
    if payload is None:
        request = urllib.request.Request(url, method="GET")
    else:
        request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                         headers={"Content-Type": "application/json"})
    try:
        with _open(request, timeout) as response:
            raw = response.read(MAX_BODY + 1)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read(2000).decode("utf-8", "replace")).get("error", "")
        except (ValueError, OSError, AttributeError):
            pass
        if exc.code == 404:
            return failure("not_pulled", detail or "model not found")
        return failure("error", f"HTTP {exc.code} {detail}".strip())
    except (socket.timeout, TimeoutError):
        return failure("timeout", f"no answer in {timeout:g} s")
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            return failure("timeout", f"no answer in {timeout:g} s")
        return failure("down", str(exc.reason))
    except (OSError, ValueError) as exc:
        return failure("down", str(exc))
    if len(raw) > MAX_BODY:
        return failure("bad_response", "the answer was too large")
    try:
        return {"ok": True, "data": json.loads(raw.decode("utf-8"))}
    except (UnicodeDecodeError, ValueError):
        return failure("bad_response", "the answer was not JSON")


def has_model(names, model: str) -> bool:
    """Is ``model`` among the pulled names? ``qwen3`` also matches ``qwen3:latest``."""
    wanted = (model or "").strip()
    if not wanted:
        return False
    return wanted in names or (":" not in wanted and f"{wanted}:latest" in names)


def _names(data) -> list[str]:
    out = []
    for entry in (data or {}).get("models") or []:
        if isinstance(entry, dict):
            out += [str(entry[k]) for k in ("name", "model") if isinstance(entry.get(k), str)]
    return out


def status(model: str, base_url: str = BASE_URL, timeout: float = STATUS_TIMEOUT) -> dict:
    """``{up, pulled, loaded, models, reason, detail}``. Two quick calls, each under ``timeout``;
    the second is skipped when the first fails."""
    tags = _call("/api/tags", None, timeout, base_url)
    if not tags["ok"]:
        return {"up": False, "pulled": False, "loaded": False, "models": [], "reason": tags["reason"],
                "detail": tags["detail"]}
    names = _names(tags["data"])
    pulled = has_model(names, model)
    loaded = False
    if pulled:
        running = _call("/api/ps", None, timeout, base_url)
        loaded = bool(running["ok"]) and has_model(_names(running["data"]), model)
    return {"up": True, "pulled": pulled, "loaded": loaded, "models": sorted(set(names)),
            "reason": None if pulled else "not_pulled", "detail": ""}


def chat(model: str, messages: list[dict], schema=None, *, timeout: float = WARM_TIMEOUT,
         base_url: str = BASE_URL, options: dict | None = None) -> dict:
    """One non-streaming chat with thinking off. ``schema`` (a JSON schema) or ``"json"`` constrains
    the output. Returns ``{ok, content, ms, load_ms, prompt_tokens, output_tokens}`` or a failure."""
    payload = {"model": model, "messages": messages, "stream": False, "think": False,
               "format": schema if schema is not None else "json", "keep_alive": KEEP_ALIVE,
               "options": {**DEFAULT_OPTIONS, **(options or {})}}
    started = time.perf_counter()
    result = _call("/api/chat", payload, timeout, base_url)
    if not result["ok"]:
        return result
    data = result["data"]
    message = data.get("message") if isinstance(data, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        return failure("bad_response", "no message in the answer")
    return {"ok": True, "content": content, "ms": int((time.perf_counter() - started) * 1000),
            "load_ms": int((data.get("load_duration") or 0) / 1_000_000),
            "prompt_tokens": int(data.get("prompt_eval_count") or 0),
            "output_tokens": int(data.get("eval_count") or 0)}


# --------------------------------------------------------------------------
# Starting Ollama by itself (V3-DESIGN D18)
# --------------------------------------------------------------------------

START_WAIT_SECONDS = 20.0       # how long to wait for a started Ollama to answer
START_RETRY_SECONDS = 300.0     # at most one start attempt in this time, whatever happened
START_POLL_SECONDS = 1.0


def default_exe() -> Path:
    """``%LOCALAPPDATA%/Programs/Ollama/ollama.exe``, where the Windows installer puts it."""
    return Path(os.environ.get("LOCALAPPDATA") or "") / "Programs" / "Ollama" / "ollama.exe"


def _popen_flags() -> int:
    if sys.platform != "win32":
        return 0
    # CREATE_NO_WINDOW alone: Ollama gets a hidden console its runner processes inherit. Adding DETACHED_PROCESS
    # would cancel it (Windows ignores CREATE_NO_WINDOW then), and each runner would flash a console window.
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Starter:
    """Starts ``ollama serve`` hidden when the model is needed and Ollama does not answer.

    Never stops Ollama, never uses a shell (the command is an argument list), and tries at most once every
    ``retry`` seconds, success or not, so a missing or broken install is not hammered. Everything that touches the
    machine is a parameter, so tests run it with a fake ``popen``, ``exists``, ``clock`` and ``sleep``.
    """

    def __init__(self, exe=None, popen=subprocess.Popen, exists=None, clock=time.monotonic, sleep=time.sleep,
                 wait=START_WAIT_SECONDS, retry=START_RETRY_SECONDS, poll=START_POLL_SECONDS):
        self.exe = Path(exe) if exe else None
        self.popen, self.clock, self.sleep = popen, clock, sleep
        self.exists = exists or (lambda path: Path(path).is_file())
        self.wait, self.retry, self.poll = wait, retry, poll
        self.last_attempt: float | None = None
        self.last_result = ""
        self._lock = threading.Lock()

    def start(self, up) -> bool:
        """Try to bring Ollama up. ``up()`` says whether it answers. Returns True when it answers afterwards."""
        with self._lock:                                    # a second caller waits, then finds it up (or too soon)
            if up():
                return True
            now = self.clock()
            if self.last_attempt is not None and now - self.last_attempt < self.retry:
                return False
            exe = self.exe or default_exe()
            if not self.exists(exe):
                self.last_attempt, self.last_result = now, "not_installed"
                return False
            self.last_attempt = now
            try:
                self.popen([str(exe), "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=_popen_flags(), close_fds=True, shell=False)
            except (OSError, ValueError):
                self.last_result = "failed"
                return False
            deadline = self.clock() + self.wait
            while self.clock() < deadline:
                self.sleep(self.poll)
                if up():
                    self.last_result = "started"
                    return True
            self.last_result = "no_answer"
            return False


#: Switched on by ``server.main`` only, so no test (and no import) can ever start a real Ollama.
_autostart: Starter | None = None


def enable_autostart(starter: Starter | None = None) -> Starter:
    global _autostart
    _autostart = starter or Starter()
    return _autostart


def disable_autostart() -> None:
    global _autostart
    _autostart = None


def status_or_start(model: str, enabled: bool = True, base_url: str = BASE_URL) -> dict:
    """``status(model)``; if Ollama does not answer, the model is wanted (``enabled``: the assistant setting is on) and
    auto-start is on, start it once and look again."""
    state = status(model, base_url)
    if state["up"] or not enabled or _autostart is None:
        return state
    if _autostart.start(lambda: status(model, base_url)["up"]):
        return status(model, base_url)
    return state
