"""Windows: hands every request to the module that already does it (``winnotify``, ``wincred``, ``linkhandler``,
``instance``). Their attributes are looked up at call time, so patching those modules still works."""

from __future__ import annotations

import os
import sys
import webbrowser

from app import instance, linkhandler, wincred, winnotify

OS = "windows"

ShellError = winnotify.ShellError
SecretError = wincred.WinCredError
HandlerError = linkhandler.HandlerError

secrets = wincred          # .available() .read(target) .write(target, secret, user_name) .delete(target)
links = linkhandler        # .available() .status() .register() .unregister()

MB_ICONINFORMATION = 0x40
MB_SETFOREGROUND = 0x10000


def make_shell():
    return winnotify.Shell()


def acquire_instance():
    return instance.acquire()


def open_browser(url: str) -> bool:
    return webbrowser.open(url)


def open_file(path: str) -> None:
    startfile = getattr(os, "startfile", None)
    if startfile is None:
        raise OSError("Windows is needed to open this")
    startfile(path)


def tell_user(title: str, text: str) -> None:
    """A message box, for when there is no page to show (a windowed build has no console either). Never raises."""
    try:
        if sys.stderr is not None:
            print(f"{title}: {text}", file=sys.stderr)
    except Exception:                  # noqa: BLE001 - a log that cannot be written must not cost the box
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, MB_ICONINFORMATION | MB_SETFOREGROUND)
    except Exception:                  # noqa: BLE001 - a message must never break the caller
        pass


def labels() -> dict:
    return {"notifications": "Windows notifications", "startup": "Start with Windows"}


def capabilities() -> dict:
    shell = make_shell().available
    return {"notifications": shell, "startup": shell, "links": links.available(), "secrets": secrets.available(),
            "outlook": sys.platform == "win32"}
