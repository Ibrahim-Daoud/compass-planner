"""Windows side of the exam safety net (V3-DESIGN D16): toasts, the Start Menu shortcut and Start with Windows.

Nothing here runs at import time and nothing writes anything until the user presses a button in Settings > Alerts.

* **Toasts** are shown through Windows PowerShell and the WinRT ``ToastNotificationManager``, as the app ``Compass.StudyPlanner``
  (``AUMID``). Windows only shows a toast for an app id that has a Start Menu shortcut carrying it, so turning notifications
  on creates one shortcut, ``Compass.lnk`` in the Start Menu Programs folder, pointing to ``Compass.vbs`` with that id
  (set through ``IShellLink`` / ``IPropertyStore``, in a C# snippet compiled by ``Add-Type``; no installs). A click opens
  Compass: the toast has ``activationType="protocol"`` and a ``http://127.0.0.1:<port>/#/today`` launch address.
* **Start with Windows** is one shortcut, ``Compass.lnk``, in the user's Startup folder. Task Manager > Startup apps lists
  it as "Compass" and Disable there works. Disabling in Task Manager does not delete the shortcut; it writes a value under
  ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\StartupApproved\\StartupFolder`` named like the shortcut
  file (first byte odd = disabled, even = enabled). Compass only READS that value, to say "Disabled in Task Manager".
  The shortcut passes ``/background`` so ``Compass.vbs`` starts the server without opening a browser tab.
* PowerShell is the only thing that is run, with ``-EncodedCommand`` (no script file, so the execution policy does not
  matter) and the paths and texts in environment variables (nothing is spliced into the script, so quotes in a title
  cannot break it).

Every folder, the launcher, the PowerShell runner and the StartupApproved reader can be injected, which is how the tests
run it all against a temp folder without a real shortcut, registry write or toast.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from app import paths

try:
    import winreg
except ImportError:                     # not Windows: everything reports itself unavailable
    winreg = None

AUMID = "Compass.StudyPlanner"
SHORTCUT_FILE = "Compass.lnk"
ROOT = paths.resource_dir()
LAUNCHER = ROOT / "Compass.vbs"
STARTUP_ARGS = "/background"


def default_launcher() -> Path:
    """What the shortcuts start: Compass.exe itself in the installed (PyInstaller) build, else Compass.vbs."""
    return Path(sys.executable) if paths.frozen() else LAUNCHER


def startup_args() -> str:
    """The "Start with Windows" argument: ``--background`` for Compass.exe, ``/background`` for Compass.vbs."""
    return "--background" if paths.frozen() else STARTUP_ARGS
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
DESCRIPTION = "Compass: your study and time planner"
CREATE_NO_WINDOW = 0x08000000
POWERSHELL_TIMEOUT = 30


class ShellError(Exception):
    """A calm, user-facing reason a Windows step did not work."""


# --------------------------------------------------------------------------
# The PowerShell that is run (kept as plain text so the tests can read it)
# --------------------------------------------------------------------------

PREAMBLE = "$ErrorActionPreference = 'Stop'\n$ProgressPreference = 'SilentlyContinue'\n"

#: Makes a .lnk with an optional AppUserModelID. Reads COMPASS_LNK, COMPASS_TARGET, COMPASS_ARGS, COMPASS_DIR,
#: COMPASS_DESC and COMPASS_AUMID (empty: no id) from the environment.
SHORTCUT_SCRIPT = PREAMBLE + r"""Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class CompassLink {
  [ComImport, Guid("00021401-0000-0000-C000-000000000046")] class ShellLink {}
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
  interface IShellLinkW {
    void GetPath([MarshalAs(UnmanagedType.LPWStr)] StringBuilder f, int c, IntPtr fd, uint fl);
    void GetIDList(out IntPtr p);
    void SetIDList(IntPtr p);
    void GetDescription([MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int c);
    void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string s);
    void GetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int c);
    void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string s);
    void GetArguments([MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int c);
    void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string s);
    void GetHotkey(out short h);
    void SetHotkey(short h);
    void GetShowCmd(out int s);
    void SetShowCmd(int s);
    void GetIconLocation([MarshalAs(UnmanagedType.LPWStr)] StringBuilder s, int c, out int i);
    void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string s, int i);
    void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string s, uint r);
    void Resolve(IntPtr h, uint f);
    void SetPath([MarshalAs(UnmanagedType.LPWStr)] string p);
  }
  [StructLayout(LayoutKind.Sequential, Pack = 4)] struct PropKey { public Guid fmtid; public uint pid; }
  [StructLayout(LayoutKind.Explicit, Size = 24)] struct PropVar { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr p; }
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
  interface IPropertyStore {
    void GetCount(out uint c);
    void GetAt(uint i, out PropKey k);
    void GetValue(ref PropKey k, out PropVar v);
    void SetValue(ref PropKey k, ref PropVar v);
    void Commit();
  }
  [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0000010B-0000-0000-C000-000000000046")]
  interface IPersistFile {
    void GetClassID(out Guid g);
    [PreserveSig] int IsDirty();
    void Load([MarshalAs(UnmanagedType.LPWStr)] string f, uint m);
    void Save([MarshalAs(UnmanagedType.LPWStr)] string f, bool r);
    void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string f);
    void GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string f);
  }
  public static void Make(string lnk, string target, string args, string dir, string desc, string aumid) {
    IShellLinkW link = (IShellLinkW)new ShellLink();
    link.SetPath(target);
    if (!string.IsNullOrEmpty(args)) link.SetArguments(args);
    if (!string.IsNullOrEmpty(dir)) link.SetWorkingDirectory(dir);
    if (!string.IsNullOrEmpty(desc)) link.SetDescription(desc);
    if (!string.IsNullOrEmpty(aumid)) {
      IPropertyStore store = (IPropertyStore)link;
      PropKey key = new PropKey();
      key.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
      key.pid = 5;
      PropVar val = new PropVar();
      val.vt = 31;
      val.p = Marshal.StringToCoTaskMemUni(aumid);
      store.SetValue(ref key, ref val);
      store.Commit();
      Marshal.FreeCoTaskMem(val.p);
    }
    ((IPersistFile)link).Save(lnk, true);
  }
}
'@
[CompassLink]::Make($env:COMPASS_LNK, $env:COMPASS_TARGET, $env:COMPASS_ARGS, $env:COMPASS_DIR, $env:COMPASS_DESC, $env:COMPASS_AUMID)
"""

#: Shows one toast. Reads COMPASS_TOAST_XML (the toast, already escaped) and COMPASS_AUMID from the environment.
TOAST_SCRIPT = PREAMBLE + """[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:COMPASS_TOAST_XML)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:COMPASS_AUMID).Show($toast)
"""


def _xml_text(text: str) -> str:
    """Escaped, with the control characters XML can't hold (Outlook's \\x0b line breaks, a stray NUL) made spaces."""
    text = "".join(" " if ord(ch) < 32 and ch not in "\t\n\r" else ch for ch in str(text))
    return escape(" ".join(text.split()))


def toast_xml(title: str, body: str, launch_url: str) -> str:
    """The toast: two lines of text, and a click that opens ``launch_url`` (a protocol activation)."""
    texts = f"<text>{_xml_text(title)}</text>"
    if body:
        texts += f"<text>{_xml_text(body)}</text>"
    return (f"<toast activationType=\"protocol\" launch={quoteattr(launch_url)}>"
            f"<visual><binding template=\"ToastGeneric\">{texts}</binding></visual></toast>")


def encode_command(script: str) -> str:
    """The text ``powershell -EncodedCommand`` wants: base64 of the script in UTF-16-LE."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def powershell_command(script: str) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
            "-EncodedCommand", encode_command(script)]


def run_powershell(script: str, env: dict) -> tuple[int, str]:
    """Run ``script`` with ``env`` added to the environment. Returns ``(exit code, first line of the error)``."""
    try:
        done = subprocess.run(powershell_command(script), env={**os.environ, **env}, capture_output=True, text=True,
                              timeout=POWERSHELL_TIMEOUT, creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "PowerShell was not found"
    except subprocess.TimeoutExpired:
        return 124, "PowerShell took too long"
    text = "\n".join(x for x in (done.stderr or "").splitlines() if x.strip() and not x.startswith("#< CLIXML"))
    return done.returncode, (text.splitlines() or [""])[0][:200]


def read_startup_approved(name: str) -> bytes | None:
    """The StartupApproved value for a Startup-folder entry, or None when there is none (read only)."""
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return bytes(value) if kind == winreg.REG_BINARY and value else None


def delete_startup_approved(name: str = SHORTCUT_FILE) -> bool:
    """Remove Compass's own StartupApproved value (the one named like its Startup shortcut). True if it existed."""
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
        return True
    except OSError:
        return False


def approved_is_disabled(value: bytes | None) -> bool:
    """True when a StartupApproved value says "disabled" (Task Manager writes 03 00 00 00 + a time; enabled is 02 or 06)."""
    return bool(value) and bool(value[0] & 1)


# --------------------------------------------------------------------------
# The shell
# --------------------------------------------------------------------------

class Shell:
    """Everything that touches Windows, with every dependency injectable."""

    def __init__(self, *, programs=None, startup=None, launcher=None, runner=None, approved=None,
                 aumid: str = AUMID, windows: bool | None = None):
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" if appdata else None
        self.programs = Path(programs) if programs else base
        self.startup = Path(startup) if startup else (self.programs / "Startup" if self.programs else None)
        self.launcher = Path(launcher) if launcher else default_launcher()
        self.runner = runner or run_powershell
        self.approved = approved or read_startup_approved
        self.aumid = aumid
        self.windows = (sys.platform == "win32") if windows is None else windows

    # ---- what is possible ----------------------------------------------------
    @property
    def available(self) -> bool:
        return bool(self.windows and self.programs is not None and self.launcher.is_file())

    def unavailable_reason(self) -> str:
        if not self.windows:
            return "This needs Windows."
        if self.programs is None:
            return "Compass could not find your Start Menu folder."
        if not self.launcher.is_file():
            return "The Compass launcher was not found next to the app, so Compass has nothing to start."
        return ""

    def start_menu_path(self) -> Path | None:
        return self.programs / SHORTCUT_FILE if self.programs else None

    def startup_path(self) -> Path | None:
        return self.startup / SHORTCUT_FILE if self.startup else None

    # ---- shortcuts -----------------------------------------------------------
    def _make(self, path: Path, args: str, aumid: str) -> None:
        if not self.available:
            raise ShellError(self.unavailable_reason())
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise ShellError("Windows did not let Compass use that folder.") from None
        env = {"COMPASS_LNK": str(path), "COMPASS_TARGET": str(self.launcher), "COMPASS_ARGS": args,
               "COMPASS_DIR": str(self.launcher.parent), "COMPASS_DESC": DESCRIPTION, "COMPASS_AUMID": aumid}
        code, why = self.runner(SHORTCUT_SCRIPT, env)
        if code != 0 or not path.is_file():
            raise ShellError("Windows did not create the shortcut" + (f" ({why})." if why else "."))

    def _remove(self, path: Path | None) -> bool:
        if path is None:
            return False
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            raise ShellError("Windows did not let Compass remove the shortcut.") from None

    def create_start_menu(self) -> Path:
        """The Start Menu shortcut that toasts need (it carries the app id)."""
        path = self.start_menu_path()
        if path is None:
            raise ShellError(self.unavailable_reason())
        self._make(path, "", self.aumid)
        return path

    def remove_start_menu(self) -> bool:
        return self._remove(self.start_menu_path())

    def create_startup(self) -> Path:
        """The one Startup-folder shortcut. Starts Compass quietly (no browser tab)."""
        path = self.startup_path()
        if path is None:
            raise ShellError(self.unavailable_reason())
        self._make(path, startup_args(), "")
        return path

    def remove_startup(self) -> bool:
        return self._remove(self.startup_path())

    # ---- state ---------------------------------------------------------------
    def start_menu_exists(self) -> bool:
        path = self.start_menu_path()
        return bool(path and path.is_file())

    def startup_state(self) -> dict:
        """``{state, exists, disabled, path}``. state: ``unavailable``, ``off`` (no shortcut), ``on`` or ``disabled``
        (the shortcut is there but Task Manager has it switched off)."""
        path = self.startup_path()
        if not self.available:
            return {"state": "unavailable", "exists": False, "disabled": False, "path": str(path) if path else None,
                    "message": self.unavailable_reason()}
        exists = bool(path and path.is_file())
        disabled = exists and approved_is_disabled(self.approved(SHORTCUT_FILE))
        state = "disabled" if disabled else ("on" if exists else "off")
        return {"state": state, "exists": exists, "disabled": disabled, "path": str(path), "message": ""}

    # ---- toasts --------------------------------------------------------------
    def toast(self, title: str, body: str, launch_url: str) -> tuple[bool, str]:
        """Show one toast. Returns ``(True, "")`` or ``(False, why)``. Never raises."""
        if not self.available:
            return False, self.unavailable_reason()
        if not self.start_menu_exists():
            return False, "The Compass Start Menu shortcut is missing, so Windows would not show it."
        env = {"COMPASS_TOAST_XML": toast_xml(title, body, launch_url), "COMPASS_AUMID": self.aumid}
        try:
            code, why = self.runner(TOAST_SCRIPT, env)
        except Exception as exc:             # a runner must never take the notification loop down
            return False, f"{type(exc).__name__}"
        if code != 0:
            return False, why or f"PowerShell stopped with code {code}"
        return True, ""
