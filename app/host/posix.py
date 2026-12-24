"""Linux, and the base for macOS. The shell and link handler stay with the Windows modules, which already answer "not
available" anywhere else; secrets go to a private file and a lock file keeps Compass to one copy."""

from __future__ import annotations

import subprocess
import sys

from app import instance, paths, wincred
from app.host import filelock, filesecret
from app.host.windows import HandlerError, SecretError, ShellError, links, make_shell, open_browser

OS = "linux"
LOCK_NAME = "compass.lock"


class _Secrets:
    """The Credential Manager where there is one, else the 0600 file (``filesecret``). Both are looked up at each
    call."""

    @staticmethod
    def _store():
        return wincred if wincred.available() else filesecret

    def available(self) -> bool:
        return self._store().available()

    def read(self, target: str) -> str | None:
        return self._store().read(target)

    def write(self, target: str, secret: str, user_name: str = "Compass") -> None:
        self._store().write(target, secret, user_name)

    def delete(self, target: str) -> bool:
        return self._store().delete(target)


secrets = _Secrets()


def acquire_instance():
    """``instance.acquire()`` answers with Windows' named mutex. Where there is none it grants without a handle and
    cannot refuse, so there the lock file in the data folder decides."""
    answer = instance.acquire()
    if isinstance(answer, instance.Mutex) and answer.owned and answer.handle is None:
        return filelock.acquire(paths.data_dir() / LOCK_NAME)
    return answer


def open_file(path: str) -> None:
    try:
        subprocess.Popen(["xdg-open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except FileNotFoundError:
        raise OSError("xdg-open is not installed") from None


def tell_user(title: str, text: str) -> None:
    """There is no message box to rely on: say it on stderr. Never raises."""
    try:
        if sys.stderr is not None:
            print(f"{title}: {text}", file=sys.stderr)
    except Exception:                  # noqa: BLE001 - a message must never break the caller
        pass


def labels() -> dict:
    return {"notifications": "Notifications", "startup": "Start at login"}


def capabilities() -> dict:
    return {"notifications": False, "startup": False, "links": links.available(), "secrets": secrets.available(),
            "outlook": False}
