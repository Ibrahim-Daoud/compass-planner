"""Course folder scanning and safe opening of files with the OS default app."""

from __future__ import annotations

import ntpath
import os
import sys
from datetime import datetime
from pathlib import Path

from app import host

SCAN_EXTENSIONS = (".html", ".pdf", ".docx", ".pptx", ".ppt", ".md")
SCAN_DEPTH = 3
SCAN_LIMIT = 200
# Only these file types may be opened with the default handler (folders are fine, but on macOS see BUNDLE_EXTENSIONS).
# An allowlist, so a new executable or script type can never slip through.
OPEN_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".csv", ".txt", ".md", ".html",
    ".htm", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".zip",
}


# Folders that macOS treats as a program, installer or plug-in: ``open`` runs or installs them. Elsewhere they are
# ordinary folders.
BUNDLE_EXTENSIONS = {
    ".action", ".app", ".appex", ".bundle", ".colorpicker", ".component", ".driver", ".framework", ".kext",
    ".mailbundle", ".mdimporter", ".mpkg", ".osax", ".pkg", ".plugin", ".prefpane", ".qlgenerator", ".saver",
    ".scptd", ".service", ".wdgt", ".workflow", ".xpc",
}


class OpenError(Exception):
    """Refusal to open; carries the HTTP status the API should answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _norm(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(path))))


def is_within(path: str | os.PathLike, root: str | os.PathLike) -> bool:
    """True if ``path`` is ``root`` or inside it (symlinks and ``..`` resolved)."""
    p, r = _norm(path), _norm(root)
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:      # different drives
        return False


def is_allowed(path: str, roots: list[str]) -> bool:
    """True if ``path`` is inside one of ``roots`` (only absolute roots count, so an
    empty or relative entry can never open up the current directory)."""
    return any(root and os.path.isabs(root) and is_within(path, root) for root in roots)


def scan_folder(folder: str | os.PathLike, depth: int = SCAN_DEPTH,
                limit: int = SCAN_LIMIT) -> list[dict]:
    """Files with a study-material extension under ``folder`` (depth-limited), newest first."""
    root = Path(folder)
    if not folder or not root.is_dir():
        return []
    found: list[dict] = []

    def walk(directory: Path, level: int) -> None:
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith((".", "~$")):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if level < depth:
                        walk(Path(entry.path), level + 1)
                elif entry.is_file(follow_symlinks=False):
                    ext = os.path.splitext(entry.name)[1].lower()
                    if ext in SCAN_EXTENSIONS:
                        st = entry.stat()
                        found.append({
                            "name": entry.name,
                            "path": entry.path,
                            "rel": os.path.relpath(entry.path, root).replace("\\", "/"),
                            "ext": ext.lstrip("."),
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                            "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%dT%H:%M"),
                            "is_guide": ext == ".html" or "guide" in entry.name.lower()
                                        or "notes" in entry.name.lower(),
                        })
            except OSError:
                continue

    walk(root, 1)
    found.sort(key=lambda f: (-f["mtime"], f["name"]))
    return found[:limit]


def open_path(path: str, roots: list[str]) -> str:
    """Open ``path`` with the OS default app if it exists inside an allowed root.

    ``path`` must be absolute (400 otherwise). Raises OpenError(403) for paths outside the
    roots or for files whose type is not in ``OPEN_EXTENSIONS``, and OpenError(404) when the
    path does not exist. Returns the resolved path.
    """
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise OpenError(400, "path: a file or folder path is required")
    path = path.strip()
    if "://" in path:
        raise OpenError(400, "path: only local files and folders can be opened here")
    if not os.path.isabs(path):
        if ntpath.isabs(path):      # only reachable off Windows, e.g. a folder link restored from a PC
            raise OpenError(403, "That is a Windows path, so it is not on this computer")
        raise OpenError(400, "path: must be an absolute path")
    if not is_allowed(path, roots):
        raise OpenError(403, "That path is outside the allowed folders. Add its folder under "
                             "Settings > Allowed roots to open it.")
    real = os.path.realpath(path)
    if not os.path.exists(real):
        raise OpenError(404, "That file or folder does not exist")
    extension = os.path.splitext(real)[1].lower()
    if os.path.isdir(real):
        refused = sys.platform == "darwin" and extension in BUNDLE_EXTENSIONS
    else:
        refused = extension not in OPEN_EXTENSIONS
    if refused:
        raise OpenError(403, "Only folders, documents, images and archives can be opened from here "
                             "(not programs or scripts)")
    opener = getattr(os, "startfile", None) or host.open_file       # os.startfile exists on Windows only
    try:
        opener(real)
    except OSError as exc:
        raise OpenError(500, f"Could not open it: {exc.strerror or exc}") from None
    return real
