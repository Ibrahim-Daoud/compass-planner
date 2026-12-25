"""Receives Moodle's ``moodlemobile://token=...`` link from Windows and hands it to the running Compass.

Windows starts this script when a browser opens a ``moodlemobile://`` link, but only after the user turned on
one-click connect in Settings > Moodle (``app/linkhandler.py`` writes that registry key). The script:

1. checks that it was given a link of the expected scheme (anything else is dropped, nothing is sent);
2. finds the running Compass (``app/instance.py``: the port must prove it holds this user's secret; if none does,
   nothing is sent) and posts the link to its ``/api/moodle/connect``, the route the paste box uses, where Compass
   checks it against the 10-minute passport from "Open Moodle", tests the key and stores it;
3. shows one small Windows message with the result.

The link holds the Moodle key, so it is never printed, logged or written anywhere. Standard library only.

    pythonw tools/moodle_link.py [--scheme moodlemobile] [--port N] [--result-file F] -- LINK

Windows pastes the link into the registered command, so it comes after ``--``, where it cannot pass for an option.

``--port`` looks at that port only, and it must give the same proof.

``--result-file`` writes the result as JSON instead of showing a message (tests and the setup check use it).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))     # Windows runs this file from anywhere

from app import instance  # noqa: E402

DEFAULT_SCHEME = "moodlemobile"
MAX_LINK = 4096
TITLE = "Compass"
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # this computer only, never a proxy
NOT_RUNNING = "Compass isn't running. Open Compass, then press Open Moodle again."


def parse_args(argv):
    p = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    p.add_argument("--scheme", default=DEFAULT_SCHEME)
    p.add_argument("--port", type=int)
    p.add_argument("--result-file")
    p.add_argument("link", nargs="?", default="")
    args, _ = p.parse_known_args(argv)
    return args


def is_link(text: str, scheme: str) -> bool:
    return (isinstance(text, str) and 0 < len(text) <= MAX_LINK
            and text.lower().startswith(scheme.lower() + "://"))


def clean(link: str) -> str:
    """Undo the one ``/`` Windows adds to the end of a link it hands over. Base64 itself may end in ``/``, so it
    is only removed when it leaves the key at a whole number of base64 groups (a length of 4n)."""
    if link.endswith("/"):
        key = link.split("token=", 1)[-1]
        if len(key) % 4 == 1:
            return link[:-1]
    return link


def send(link: str, port: int, timeout: float = 30) -> tuple[bool, str]:
    """``(connected, message)`` from Compass. The message never contains the link."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/moodle/connect",
        data=json.dumps({"link": link}).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Compass": "1"},
        method="POST")
    try:
        with _NO_PROXY.open(request, timeout=timeout) as resp:
            body = json.loads(resp.read() or b"{}")
            return True, body.get("message") or "Connected to Moodle."
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read() or b"{}").get("error")
        except ValueError:
            message = None
        return False, message or f"Compass could not use that link (error {exc.code})."
    except (urllib.error.URLError, OSError, ValueError):
        return False, NOT_RUNNING


def report(ok: bool, message: str, result_file: str | None) -> None:
    if result_file:
        with open(result_file, "w", encoding="utf-8") as fh:
            json.dump({"ok": ok, "message": message}, fh)
        return
    try:
        import ctypes
        icon = 0x40 if ok else 0x30                 # MB_ICONINFORMATION / MB_ICONWARNING
        ctypes.windll.user32.MessageBoxW(None, message, TITLE, icon | 0x10000)   # MB_SETFOREGROUND
    except (ImportError, AttributeError, OSError):
        pass


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not is_link(args.link, args.scheme):
        report(False, "That wasn't a Moodle sign-in link, so nothing was sent to Compass.", args.result_file)
        return 2
    if args.port is None:
        port = instance.find_running()
    else:
        port = args.port if instance.probe(args.port) else None
    if port is None:                  # never hand the key to a port that did not prove it is our Compass
        report(False, NOT_RUNNING, args.result_file)
        return 1
    ok, message = send(clean(args.link), port)
    report(ok, message, args.result_file)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
