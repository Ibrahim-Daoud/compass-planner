"""Where Compass finds its own files (web/, tools/) and where it keeps the user's data.

Two worlds: running from the repo (``python app/server.py``) and running as the PyInstaller build, where the
read-only resources sit in ``sys._MEIPASS``. User data never lives in either of them.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

DB_NAME = "compass.db"
_REPO_ROOT = Path(__file__).resolve().parent.parent


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """Folder that holds ``web/`` and ``tools/``: the bundle when frozen, else the repo root."""
    if frozen():
        return Path(getattr(sys, "_MEIPASS", None) or Path(sys.executable).resolve().parent)
    return _REPO_ROOT


def web_dir() -> Path:
    return resource_dir() / "web"


def tools_dir() -> Path:
    return resource_dir() / "tools"


def legacy_dir() -> Path:
    return Path.home() / ".compass"


def default_data_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if sys.platform == "win32" and local:
        return Path(local) / "Compass"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Compass"
    return legacy_dir()


def data_dir() -> Path:
    """``COMPASS_HOME`` if set; else the legacy ``~/.compass`` for anyone who already has data there (nothing is
    moved); else ``%LOCALAPPDATA%/Compass`` on Windows, ``~/Library/Application Support/Compass`` on macOS and
    ``~/.compass`` on Linux."""
    override = os.environ.get("COMPASS_HOME")
    if override:
        return Path(override).expanduser()
    new = default_data_dir()
    old = legacy_dir()
    if (old / DB_NAME).is_file() and not (new / DB_NAME).is_file():
        return old
    return new


def db_path() -> Path:
    return data_dir() / DB_NAME


def backups_dir() -> Path:
    return data_dir() / "backups"


def log_path() -> Path:
    return data_dir() / "compass.log"


def port_file() -> Path:
    return data_dir() / "compass.port"


def secret_file() -> Path:
    """The per-user secret that proves a Compass on a local port is ours (see ``app.instance``)."""
    return data_dir() / "compass.secret"
