"""Windows Credential Manager through ``ctypes`` (V3-DESIGN 3.3, D4). No installs.

Secrets such as the Moodle key live here instead of ``compass.db``, because the database backups go to a folder
inside OneDrive. The functions handle *generic* credentials only, and only under a ``Compass/...`` target name
(``Compass-test-...`` for tests), so this module cannot be used to read another program's credentials.

Everything raises ``WinCredError`` when the Credential Manager cannot be used (not Windows, or an API error). The
caller must then switch the feature off. There is no fallback to plain text.

The secret is stored as UTF-16-LE, which is what Windows' own tools expect, so "Show password" in the Credential
Manager control panel reads it. Windows limits a credential blob to 2560 bytes (1280 characters).
"""

from __future__ import annotations

import sys

#: Target names this module will touch.
ALLOWED_PREFIXES = ("Compass/", "Compass-test-")

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2          # this PC only, never roams
ERROR_NOT_FOUND = 1168
MAX_BLOB_BYTES = 5 * 512                # CRED_MAX_CREDENTIAL_BLOB_SIZE
MAX_CHARS = MAX_BLOB_BYTES // 2


class WinCredError(Exception):
    """The Credential Manager is unavailable or refused. The message never contains the secret."""


def available() -> bool:
    """True when this is Windows and the API can be loaded."""
    return sys.platform == "win32"


def _check_target(target: str) -> str:
    if not isinstance(target, str) or not target.startswith(ALLOWED_PREFIXES) or len(target) > 256:
        raise WinCredError("Compass only uses credentials named Compass/...")
    return target


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _PCRED = ctypes.POINTER(_CREDENTIALW)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _advapi32.CredWriteW.argtypes = [_PCRED, wintypes.DWORD]
    _advapi32.CredWriteW.restype = wintypes.BOOL
    _advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_PCRED)]
    _advapi32.CredReadW.restype = wintypes.BOOL
    _advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _advapi32.CredDeleteW.restype = wintypes.BOOL
    _advapi32.CredFree.argtypes = [ctypes.c_void_p]
    _advapi32.CredFree.restype = None


def _require_windows() -> None:
    if not available():
        raise WinCredError("Windows Credential Manager is not available on this system.")


def write(target: str, secret: str, user_name: str = "Compass") -> None:
    """Create or replace the generic credential ``target`` holding ``secret``."""
    _check_target(target)
    _require_windows()
    if not isinstance(secret, str) or not secret:
        raise WinCredError("There is nothing to store.")
    if len(secret) > MAX_CHARS:
        raise WinCredError("That value is too long for the Credential Manager.")
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIALW()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = user_name
    if not _advapi32.CredWriteW(ctypes.byref(cred), 0):
        raise WinCredError(f"Windows refused to save the credential (error {ctypes.get_last_error()}).")


def read(target: str) -> str | None:
    """The secret stored under ``target``, or ``None`` when there is no such credential."""
    _check_target(target)
    _require_windows()
    out = _PCRED()
    if not _advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(out)):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return None
        raise WinCredError(f"Windows could not read the credential (error {code}).")
    try:
        size = out.contents.CredentialBlobSize
        raw = ctypes.string_at(out.contents.CredentialBlob, size) if size else b""
    finally:
        _advapi32.CredFree(out)
    try:
        return raw.decode("utf-16-le")
    except UnicodeDecodeError:
        raise WinCredError("The stored credential is not in the format Compass writes.") from None


def delete(target: str) -> bool:
    """Remove ``target``. ``True`` if it existed, ``False`` if there was nothing to remove."""
    _check_target(target)
    _require_windows()
    if _advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
        return True
    code = ctypes.get_last_error()
    if code == ERROR_NOT_FOUND:
        return False
    raise WinCredError(f"Windows could not delete the credential (error {code}).")
