"""``Compass.exe --cleanup``: remove what Compass put on this PC outside its own folder. The installer runs it at
uninstall, before the files go.

Removes exactly what Compass creates and nothing else:

* the ``moodlemobile://`` link handler (only if it is Compass's; ``linkhandler.unregister`` checks),
* the Start Menu and Startup shortcuts named ``Compass.lnk`` and the matching StartupApproved value,
* only with ``--forget-keys``: the Windows Credential Manager entries ``Compass/Moodle``, ``Compass/MoodleHost`` and
  ``Compass/MoodleCalendar``. They are kept otherwise, because another copy of Compass (portable, or run from source)
  uses the same entries and there is no way to tell whether one exists. The uninstaller asks.

The data folder (database, backups, port file, secret) is NOT touched: it is the user's data, and a reinstall picks it
up again. Every step is independent and never raises, so one failure does not stop the others.
"""

from __future__ import annotations

import sys
from pathlib import Path

from app import host, moodle, winnotify

CREDENTIAL_TARGETS = (moodle.TOKEN_TARGET, moodle.HOST_TARGET, moodle.CALENDAR_TARGET)


def points_here(lnk: Path | None, exe: str | None = None) -> bool:
    """True if the shortcut file names this install's executable. Another copy of Compass (a developer's checkout, an
    older install elsewhere) uses the same shortcut name, and its shortcut must survive this uninstall. A .lnk stores
    the target path both as ANSI and as UTF-16, so a byte search for either form is enough."""
    if lnk is None or not lnk.is_file():
        return False
    target = (exe or sys.executable).lower()
    try:
        data = lnk.read_bytes().lower()
    except OSError:
        return False
    return target.encode("utf-16-le") in data or target.encode("mbcs" if sys.platform == "win32" else "utf-8",
                                                                  "ignore") in data


def run(shell=None, credentials=host.secrets, handler=host.links, exe: str | None = None,
        forget_keys: bool = False) -> list[str]:
    """Do every step; return one line per thing that was removed or could not be."""
    shell = shell or host.make_shell()
    log: list[str] = []

    def step(label, fn):
        try:
            done = fn()
            if done:
                log.append(f"removed: {label}")
        except Exception as exc:                       # noqa: BLE001 - keep going, report at the end
            log.append(f"could not remove {label}: {exc}")

    step("moodlemobile link handler", lambda: _unregister(handler))
    step("Start Menu shortcut", lambda: points_here(shell.start_menu_path(), exe) and shell.remove_start_menu())
    ours_at_startup = points_here(shell.startup_path(), exe)
    step("Startup shortcut", lambda: ours_at_startup and shell.remove_startup())
    if ours_at_startup:                                # the approved value is keyed by the same file name
        step("StartupApproved entry", winnotify.delete_startup_approved)
    for target in CREDENTIAL_TARGETS if forget_keys else ():
        step(f"saved credential {target}", lambda t=target: credentials.delete(t))
    return log


def _unregister(handler) -> bool:
    # "current": the handler is Compass's AND points at this very copy; another copy's handler is left alone.
    was_on = bool(handler.status().get("current"))
    if was_on:
        handler.unregister()
    return was_on
