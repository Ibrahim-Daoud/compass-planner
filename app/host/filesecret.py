"""Secrets for macOS and Linux: one file in the data folder that only this user can read (mode 0600).

Same calls as ``app.wincred`` (``available`` / ``read`` / ``write`` / ``delete``), same ``Compass/...`` names and the
same error class, so callers cannot tell them apart. The file is never part of the database or a backup. It is not
encrypted: macOS' ``security`` tool can show a secret in the process list and the Keychain asks again after every
update of an unsigned app (docs/ARCHITECTURE.md, section 5).

A new copy is written to a temporary file (created 0600) and moved over the old one, so a crash leaves either the old
keys or the new ones. A damaged file is reported and left alone. No message ever contains a secret.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from app import paths, wincred

FILE_NAME = "secrets.json"            # not compass.secret: that one proves a running Compass (app.instance)
Error = wincred.WinCredError


class FileSecrets:
    """The store in one file. ``path`` is for tests; by default it is found in the data folder at each call."""

    def __init__(self, path: Path | str | None = None):
        self._path = Path(path) if path else None
        self._lock = threading.Lock()

    def path(self) -> Path:
        return self._path or paths.data_dir() / FILE_NAME

    def available(self) -> bool:
        return True

    def read(self, target: str) -> str | None:
        wincred._check_target(target)
        with self._lock:
            return self._load().get(target)

    def write(self, target: str, secret: str, user_name: str = "Compass") -> None:
        wincred._check_target(target)
        if not isinstance(secret, str) or not secret:
            raise Error("There is nothing to store.")
        with self._lock:
            items = self._load()
            items[target] = secret
            self._save(items)

    def delete(self, target: str) -> bool:
        wincred._check_target(target)
        with self._lock:
            items = self._load()
            if items.pop(target, None) is None:
                return False
            self._save(items)
            return True

    def _load(self) -> dict:
        path = self.path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except OSError:
            raise Error(f"Compass could not read its saved keys ({path}).") from None
        except ValueError:
            data = None
        if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
            raise Error(f"The saved keys file is damaged. Delete {path} and connect again.")
        return data

    def _save(self, items: dict) -> None:
        path = self.path()
        try:
            if not items:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")      # created 0600
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as out:
                    json.dump(items, out)
                    out.flush()
                    os.fsync(out.fileno())
                os.chmod(temporary, 0o600)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        except OSError:
            raise Error("Compass could not save the key in its data folder.") from None


_default = FileSecrets()
available = _default.available
read = _default.read
write = _default.write
delete = _default.delete
