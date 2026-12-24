"""The ``Compass`` program inside Compass.app on macOS (docs/ARCHITECTURE.md, section 5). It lives for a moment: it
hands a Moodle sign-in link to the running Compass, or makes sure ``CompassServer`` runs and opens the browser.

There are two programs because PyInstaller's argv emulation only delivers the Apple event that *opens* an app. A server
that stays running has no event loop, so a later double-click or ``moodlemobile://`` link would be lost.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import compass_main  # noqa: E402
from app import host, instance, paths, server  # noqa: E402

SCHEME = "moodlemobile://"
SERVER_NAME = "CompassServer"
TITLE = "Compass"
START_SECONDS = 60.0                  # the first launch of a new copy is slow: macOS checks every file in it


def server_command() -> list[str]:
    if paths.frozen():
        return [str(Path(sys.executable).with_name(SERVER_NAME))]
    return [sys.executable, str(Path(__file__).resolve().parent / "compass_main.py")]


def note(text: str) -> None:
    """One line in ``compass.log`` (rotated as the server's is). Never a link: it holds the Moodle key."""
    try:
        handler = server.rotating_log_handler(paths.log_path())
        try:
            handler.handle(logging.makeLogRecord({"msg": f"launcher: {text}"}))
        finally:
            handler.close()
    except OSError:
        pass


def start_server() -> None:
    """``CompassServer --background`` in its own session, so it stays when this program ends. What it prints goes to
    the log: a windowed Mac program has no console."""
    paths.data_dir().mkdir(parents=True, exist_ok=True)
    note("starting " + SERVER_NAME)
    with open(paths.log_path(), "ab") as log:
        subprocess.Popen([*server_command(), "--background"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True)


def open_compass() -> int:
    port = instance.find_running()
    if port is None:
        try:
            start_server()
        except OSError as exc:
            note(f"could not start {SERVER_NAME}: {exc}")
        else:
            port = instance.wait_for_running(seconds=START_SECONDS)
    if port is None:
        host.tell_user(TITLE, f"Compass did not start. The log may say why: {paths.log_path()}")
        return 1
    note(f"opening the page on port {port}")
    host.open_browser(f"http://{instance.HOST}:{port}/")
    return 0


def hand_over_link(link: str) -> int:
    """``compass_main.moodle_link`` does the work. The script it runs reports in a Windows message box, which shows
    nothing on a Mac, so its message is collected here and shown with ``host.tell_user``."""
    said: list[str] = []
    load = compass_main._load_moodle_link

    def load_quietly():
        module = load()
        module.report = lambda ok, message, result_file: said.append(message)
        return module

    compass_main._load_moodle_link = load_quietly
    try:
        code = compass_main.moodle_link(link)
    finally:
        compass_main._load_moodle_link = load
    note(f"Moodle link handled, exit code {code}")
    if said:
        host.tell_user(TITLE, said[-1])
    return code


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    link = next((arg for arg in argv if arg.lower().startswith(SCHEME)), None)
    if link is not None:
        return hand_over_link(link)       # nothing else on the command line is looked at or passed on
    return open_compass()


if __name__ == "__main__":
    raise SystemExit(main())
