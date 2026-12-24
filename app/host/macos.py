"""macOS (docs/ARCHITECTURE.md, section 5): notifications through ``osascript``, start at login through a LaunchAgent,
the Moodle link declared by the app itself. Secrets and the single instance are the same as on Linux (``posix``).

Titles and texts are always passed to AppleScript as arguments, never put into the script. The LaunchAgent file is only
written or deleted: ``launchctl`` is not called, so it takes effect at the next login. The command runner, the home
folder and the program path can all be injected, which is how the tests run this on Windows and Linux.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

from app import linkhandler, paths
from app.host import posix
from app.host.posix import HandlerError, SecretError, ShellError, acquire_instance, open_browser, secrets

OS = "macos"
BUNDLE_ID = "io.github.ibrahim-daoud.compass"
AGENT_FILE = BUNDLE_ID + ".plist"
SERVER_NAME = "CompassServer"
OSASCRIPT = "/usr/bin/osascript"
OPEN = "/usr/bin/open"
TIMEOUT = 30
MOVE_FIRST = "Move Compass to Applications first, then turn this on."

NOTIFY_SCRIPT = """on run argv
    display notification (item 2 of argv) with title (item 1 of argv)
end run
"""

DIALOG_SCRIPT = """on run argv
    display dialog (item 2 of argv) with title (item 1 of argv) buttons {"OK"} default button "OK" giving up after 120
end run
"""


def run(argv: list[str], text: str | None = None) -> tuple[int, str]:
    """Run one command, ``text`` on its input. ``(exit code, what it said went wrong)``."""
    done = subprocess.run(argv, input=text or "", capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=TIMEOUT)
    return done.returncode, done.stderr.strip()[:300]


def spawn(argv: list[str], text: str) -> None:
    """Start a command and do not wait for it (a dialog stays up after Compass has moved on)."""
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    child.stdin.write(text.encode("utf-8"))
    child.stdin.close()


def script_command(title: str, body: str) -> list[str]:
    """``osascript - title body``: the script comes on standard input, and after ``-`` nothing is read as an option."""
    return [OSASCRIPT, "-", *(str(v).replace("\0", "").encode("utf-8", "replace").decode("utf-8")
                              for v in (title, body))]


class Shell:
    """The ``winnotify.Shell`` interface. There is no Start Menu here: a notification needs nothing set up first."""

    def __init__(self, *, home=None, runner=None, executable=None, frozen: bool | None = None,
                 macos: bool | None = None):
        self.home = Path(home) if home else Path.home()
        self.runner = runner or run
        self.executable = str(executable or sys.executable)
        self.frozen = paths.frozen() if frozen is None else frozen
        self.macos = (sys.platform == "darwin") if macos is None else macos

    # ---- what is possible ----------------------------------------------------
    @property
    def available(self) -> bool:
        return self.macos

    def unavailable_reason(self) -> str:
        return "" if self.macos else "This needs macOS."

    # ---- Start Menu (Windows only) -------------------------------------------
    def start_menu_path(self) -> None:
        return None

    def create_start_menu(self) -> None:
        if not self.available:
            raise ShellError(self.unavailable_reason())

    def remove_start_menu(self) -> bool:
        return False

    def start_menu_exists(self) -> bool:
        return self.available

    # ---- start at login ------------------------------------------------------
    def startup_path(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / AGENT_FILE

    def server_path(self) -> str:
        return str(PurePosixPath(self.executable).with_name(SERVER_NAME))

    def _startup_reason(self) -> str:
        if not self.macos:
            return self.unavailable_reason()
        if not self.frozen:
            return "Start at login needs the Compass app. This copy runs from its source files."
        return ""

    def create_startup(self) -> Path:
        """Write the LaunchAgent: start the server quietly at each login, and no restarting it after that."""
        reason = self._startup_reason()
        if reason:
            raise ShellError(reason)
        program = self.server_path()
        if "/AppTranslocation/" in program or program.startswith("/Volumes/"):
            raise ShellError(MOVE_FIRST)          # that path is gone after the next restart or eject
        log = str(paths.log_path())
        content = plistlib.dumps({"Label": BUNDLE_ID, "ProgramArguments": [program, "--background"],
                                  "RunAtLoad": True, "StandardOutPath": log, "StandardErrorPath": log})
        target = self.startup_path()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".")
            try:
                with os.fdopen(handle, "wb") as out:
                    out.write(content)
                os.chmod(temporary, 0o644)
                os.replace(temporary, target)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        except OSError:
            raise ShellError("macOS did not let Compass use the LaunchAgents folder.") from None
        return target

    def remove_startup(self) -> bool:
        try:
            self.startup_path().unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            raise ShellError("macOS did not let Compass remove the login item.") from None

    def startup_state(self) -> dict:
        """``{state, exists, disabled, path, message}``. A login item switched off in System Settings cannot be seen
        without ``launchctl``, so ``disabled`` stays False."""
        path = self.startup_path()
        reason = self._startup_reason()
        if reason:
            return {"state": "unavailable", "exists": False, "disabled": False, "path": str(path), "message": reason}
        exists = path.is_file()
        return {"state": "on" if exists else "off", "exists": exists, "disabled": False, "path": str(path),
                "message": ""}

    # ---- notifications -------------------------------------------------------
    def toast(self, title: str, body: str, launch_url: str) -> tuple[bool, str]:
        """Show one notification. A click does not open Compass, so ``launch_url`` is not used. Never raises."""
        if not self.available:
            return False, self.unavailable_reason()
        try:
            code, why = self.runner(script_command(title, body), NOTIFY_SCRIPT)
        except Exception as exc:             # a runner must never take the notification loop down
            return False, type(exc).__name__
        if code != 0:
            return False, why or f"osascript stopped with code {code}"
        return True, ""


class _Links:
    """Inside Compass.app, Info.plist declares ``moodlemobile://``: nothing to set up, and nothing to remove short of
    deleting the app. From source it is the same as on Linux (``linkhandler``, which says it is not available)."""

    def available(self) -> bool:
        return paths.frozen() or linkhandler.available()

    def status(self) -> dict:
        if paths.frozen():
            return {"available": True, "on": True, "current": True, "other_app": False}
        return linkhandler.status()

    def register(self) -> dict:
        return self.status() if paths.frozen() else linkhandler.register()

    def unregister(self) -> dict:
        if paths.frozen():
            raise HandlerError("Moodle links are built into the Compass app, so they stay while the app is installed.")
        return linkhandler.unregister()


links = _Links()


def make_shell() -> Shell:
    return Shell()


def open_file(path: str, runner=None) -> None:
    try:
        code, why = (runner or run)([OPEN, path])
    except subprocess.TimeoutExpired:
        raise OSError("macOS took too long to open that") from None
    if code != 0:
        raise OSError(why or "macOS could not open that")


def tell_user(title: str, text: str, starter=None) -> None:
    """stderr, and a dialog for someone who has no terminal open. Never raises and never waits."""
    posix.tell_user(title, text)
    if starter is None and sys.platform != "darwin":
        return
    try:
        (starter or spawn)(script_command(title, text), DIALOG_SCRIPT)
    except Exception:                  # noqa: BLE001 - a message must never break the caller
        pass


def labels() -> dict:
    return {"notifications": "Notifications", "startup": "Start at login"}


def capabilities() -> dict:
    shell = make_shell()
    return {"notifications": shell.available, "startup": shell.available and shell.frozen, "links": links.available(),
            "secrets": secrets.available(), "outlook": False}
