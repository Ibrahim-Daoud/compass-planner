"""One Compass at a time on macOS and Linux: an ``fcntl.flock`` on a file in the data folder.

The system drops the lock when the process ends, however it ends, so there is never a stale one. The file itself
stays: deleting it would let two processes lock two different files of the same name.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    import fcntl
except ImportError:                     # Windows has the named mutex (app.instance); this module is only imported
    fcntl = None


class Lock:
    """The same shape as ``instance.Mutex``: ``owned`` is False when another process holds the lock."""

    def __init__(self, owned: bool, fd: int | None = None):
        self.owned = owned
        self.fd = fd

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)           # closing the file releases the lock
            self.fd = None


def acquire(path: Path) -> Lock:
    """Take the lock without waiting. When the question cannot be asked (no permission, a file system without
    locks), the launch goes ahead, as with the Windows mutex."""
    if fcntl is None:
        return Lock(True)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return Lock(True)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        return Lock(not isinstance(exc, BlockingIOError))
    return Lock(True, fd)
