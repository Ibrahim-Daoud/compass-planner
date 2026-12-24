"""The one place that knows which operating system Compass is on (docs/ARCHITECTURE.md, section 5).

Not ``app/platform/``: ``python app/server.py`` puts ``app/`` first on ``sys.path``, which would shadow the standard
``platform`` module. The choice is a static ``if``, so PyInstaller finds the module it needs.
"""

from __future__ import annotations

import sys

if sys.platform == "win32":
    from app.host import windows as _impl
elif sys.platform == "darwin":
    from app.host import macos as _impl
else:
    from app.host import posix as _impl

OS = _impl.OS
make_shell = _impl.make_shell
ShellError = _impl.ShellError
SecretError = _impl.SecretError
HandlerError = _impl.HandlerError
secrets = _impl.secrets
links = _impl.links
acquire_instance = _impl.acquire_instance
open_browser = _impl.open_browser
open_file = _impl.open_file
tell_user = _impl.tell_user
labels = _impl.labels
capabilities = _impl.capabilities

__all__ = ["OS", "make_shell", "ShellError", "SecretError", "HandlerError", "secrets", "links", "acquire_instance",
           "open_browser", "open_file", "tell_user", "labels", "capabilities"]
