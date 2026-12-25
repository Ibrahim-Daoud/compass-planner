"""One-click Moodle connect: a per-user Windows link handler for ``moodlemobile://`` (V3-DESIGN 3.2, optional).

Moodle's sign-in hand-off ends in a ``moodlemobile://token=...`` link. With no app registered for that kind of link,
the browser shows a blank or "can't open" page and the key is only visible in the F12 network log. When the user
presses Set up in Settings > Moodle, Compass writes one registry key so Windows hands those links to
``tools/moodle_link.py``, which passes them to the running Compass:

    HKEY_CURRENT_USER\\Software\\Classes\\moodlemobile
        (Default)       "URL:Moodle link (Compass)"
        URL Protocol    ""
        shell\\open\\command\\(Default)   "<pythonw.exe>" "<Compass folder>\\tools\\moodle_link.py" -- "%1"

Per user, no admin rights. Nothing is written until the user asks; Remove deletes exactly these keys. A
``moodlemobile`` key that another app (such as the Moodle desktop app) owns is never changed or removed.
"""

from __future__ import annotations

import sys
from pathlib import Path

from app import paths

try:
    import winreg
except ImportError:                     # not Windows: the feature reports itself unavailable
    winreg = None

SCHEME = "moodlemobile"
DESCRIPTION = "URL:Moodle link (Compass)"
CLASSES = r"Software\Classes"
SCRIPT = paths.tools_dir() / "moodle_link.py"


class HandlerError(Exception):
    """A calm, user-facing reason the handler could not be set up or removed."""


def available() -> bool:
    return winreg is not None


def pythonw() -> str:
    """``pythonw.exe`` next to the running Python, so no console window flashes; ``python.exe`` if missing."""
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    return str(quiet if quiet.exists() else exe)


def command(script: Path = SCRIPT, extra: tuple[str, ...] = ()) -> str:
    if paths.frozen():                  # the installed app: Compass.exe does the job itself
        return f'"{sys.executable}" --moodle-link "%1"'
    parts = [f'"{pythonw()}"', f'"{script}"', *extra, "--", '"%1"']      # after "--" the link cannot be an option
    return " ".join(parts)


def _path(scheme: str) -> str:
    return f"{CLASSES}\\{scheme}"


def _read(scheme: str) -> dict:
    """What is registered for ``scheme`` now: ``{exists, description, command}``."""
    out = {"exists": False, "description": None, "command": None}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _path(scheme)) as key:
            out["exists"] = True
            try:
                out["description"] = winreg.QueryValueEx(key, "")[0]
            except OSError:
                pass
            try:
                with winreg.OpenKey(key, r"shell\open\command") as cmd:
                    out["command"] = winreg.QueryValueEx(cmd, "")[0]
            except OSError:
                pass
    except OSError:
        pass
    return out


def status(scheme: str = SCHEME, expected: str | None = None) -> dict:
    """``{available, on, current, other_app}``. ``on``: Compass's key is there. ``current``: it still points at
    this copy of Compass (a moved folder or a new Python makes it stale). ``other_app``: someone else owns it."""
    if not available():
        return {"available": False, "on": False, "current": False, "other_app": False}
    found = _read(scheme)
    ours = found["exists"] and found["description"] == DESCRIPTION
    want = expected if expected is not None else command()
    return {"available": True, "on": bool(ours), "current": bool(ours and found["command"] == want),
            "other_app": bool(found["exists"] and not ours)}


def register(scheme: str = SCHEME, cmd: str | None = None) -> dict:
    """Write (or refresh) Compass's key. Refuses if another app owns ``scheme``."""
    if not available():
        raise HandlerError("One-click connect needs Windows.")
    cmd = cmd if cmd is not None else command()
    if status(scheme, cmd)["other_app"]:
        raise HandlerError("Another app already opens Moodle links on this computer, so Compass left it alone. "
                           "Use the paste box instead.")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _path(scheme)) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, DESCRIPTION)
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKeyEx(key, r"shell\open\command") as sub:
            winreg.SetValueEx(sub, "", 0, winreg.REG_SZ, cmd)
    return status(scheme, cmd)


def unregister(scheme: str = SCHEME) -> dict:
    """Delete Compass's key (only if it is Compass's). Safe to call when it is already gone."""
    if not available():
        return status(scheme)
    found = _read(scheme)
    if found["exists"] and found["description"] != DESCRIPTION:
        raise HandlerError("The Moodle link setting on this computer belongs to another app, so Compass left it alone.")
    base = _path(scheme)
    for sub in (r"shell\open\command", r"shell\open", "shell", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{base}\\{sub}" if sub else base)
        except FileNotFoundError:
            pass
    return status(scheme)
