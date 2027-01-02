"""Compass entry point: the PyInstaller build starts here, and ``python compass_main.py`` works the same.

    Compass.exe                       start Compass and open it in the browser (or show the one already running)
    Compass.exe --background          start without opening the browser (the "Start with Windows" shortcut)
    Compass.exe --quit                ask the running Compass to close itself (exit code 1 if it stays)
    Compass.exe --cleanup             remove the link handler and shortcuts (the uninstaller runs this)
    Compass.exe --cleanup --forget-keys   the same, and remove the saved Moodle keys too
    Compass.exe --moodle-link URL     hand a moodlemobile:// sign-in link to the running Compass (Windows calls this)
    --port N / --db FILE              for development: use that port / database

``python app/server.py`` keeps working for development.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import instance, paths  # noqa: E402

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _link_argument(argv):
    """``(True, link)`` when ``--moodle-link`` is present, else ``(False, None)``.

    The link comes from a web page through Windows, so it is untrusted: exactly one argument follows the flag (or is
    joined with ``=``) and every other argument is ignored, so a crafted link can never pass ``--quit``, ``--port`` or
    a server flag along."""
    for i, arg in enumerate(argv):
        if arg == "--moodle-link":
            return True, (argv[i + 1] if i + 1 < len(argv) else "")
        if arg.startswith("--moodle-link="):
            return True, arg.split("=", 1)[1]
    return False, None


def _parse(argv):
    """Our own flags; everything else is left for the server. Never writes to a missing console."""
    p = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    p.add_argument("--quit", action="store_true")
    p.add_argument("--moodle-link", dest="moodle_link", default=None)
    p.add_argument("--port", type=int, default=None)
    saved = sys.stdout, sys.stderr
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        return p.parse_known_args(argv)
    except SystemExit:
        return argparse.Namespace(quit=False, moodle_link=None, port=None), list(argv)
    finally:
        sys.stdout, sys.stderr = saved


def _say(text: str) -> None:
    if sys.stdout is not None:
        print(text)


def quit_running(port: int | None = None, wait: float = 15.0) -> int:
    """POST /api/quit to the running Compass and wait for it to go. Exit 0 when it has gone or none was running,
    1 when it is still there: the installer must not go on over it.

    Without ``--port`` the one-instance name counts too: the port closes a little before the program ends, and a
    Compass that is still starting holds the name before it answers."""
    any_port = port is None
    end = time.monotonic() + wait
    if any_port:
        port = instance.find_running()
        while port is None and instance.held() and time.monotonic() < end:     # still starting: wait for its port
            time.sleep(0.25)
            port = instance.find_running()
    elif not instance.probe(port):
        port = None
    if port is None:
        if any_port and instance.held():
            _say("Compass is still running but does not answer. Close it in Task Manager.")
            return 1
        _say("Compass is not running.")
        return 0
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/quit", data=b"{}", method="POST",
        headers={"X-Compass": "1", "Content-Type": "application/json"})
    try:
        with _NO_PROXY.open(request, timeout=5):
            pass
    except (urllib.error.URLError, OSError):
        pass                        # refused, or it went on its own: whether it is still there decides below
    end = time.monotonic() + wait
    while True:
        alive = bool(instance.probe(port, timeout=0.3)) or (any_port and instance.held())
        if not alive or time.monotonic() >= end:
            break
        time.sleep(0.2)
    _say("Compass is still running." if alive else "Compass is closed.")
    return 1 if alive else 0


def cleanup(forget_keys: bool = False) -> int:
    """Undo what Compass set up outside its folder (see ``app.cleanup``). The data folder is kept."""
    from app import cleanup as cleanup_module
    for line in cleanup_module.run(forget_keys=forget_keys):
        _say(line)
    _say("Your Compass data folder was kept: " + str(paths.data_dir()))
    return 0


def _load_moodle_link():
    spec = importlib.util.spec_from_file_location("compass_moodle_link", paths.tools_dir() / "moodle_link.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def moodle_link(link: str) -> int:
    """Same job as ``tools/moodle_link.py``, which finds the running Compass itself."""
    return _load_moodle_link().main(["--", link])


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    has_link, link = _link_argument(argv)
    if has_link:
        return moodle_link(link)
    if "--cleanup" in argv:
        return cleanup(forget_keys="--forget-keys" in argv)
    ours, rest = _parse(argv)
    if ours.quit:
        return quit_running(ours.port)
    if ours.port is not None:
        rest = ["--port", str(ours.port), *rest]
    from app import ollama, server
    ollama.enable_autostart()               # only the real program (never a test) may start Ollama
    return server.main(rest)


if __name__ == "__main__":
    raise SystemExit(main())
