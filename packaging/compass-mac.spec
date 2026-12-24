# PyInstaller spec for Compass.app (docs/ARCHITECTURE.md, section 5 "macOS specifics"): two programs in one bundle.
#   Compass        the short-lived launcher that macOS opens (argv emulation, so it receives moodlemobile:// links)
#   CompassServer  the server, the same entry point as the Windows Compass.exe
# Build on a Mac with packaging/build-mac.sh, which makes build/Compass.icns first.
import re
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
VERSION = re.search(r'VERSION\s*=\s*"([^"]+)"', (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")).group(1)
BUNDLE_ID = "io.github.ibrahim-daoud.compass"      # app.host.macos.BUNDLE_ID; changing it breaks start at login

datas = [
    (str(ROOT / "web"), "web"),
    (str(ROOT / "tools" / "moodle_link.py"), "tools"),      # run by compass_main.moodle_link
]


def program(script, name, argv_emulation):
    analysis = Analysis(
        [str(ROOT / script)],
        pathex=[str(ROOT)],
        binaries=[],
        datas=datas,
        hiddenimports=[],
        hookspath=[],
        runtime_hooks=[],
        excludes=["tkinter", "unittest", "pydoc", "test"],
        noarchive=False,
    )
    exe = EXE(
        PYZ(analysis.pure),
        analysis.scripts,
        [],
        exclude_binaries=True,
        name=name,
        console=False,
        argv_emulation=argv_emulation,
        upx=False,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
    )
    return analysis, exe


launcher_analysis, launcher = program("compass_launcher.py", "Compass", True)
server_analysis, server = program("compass_main.py", "CompassServer", False)

coll = COLLECT(
    launcher,
    launcher_analysis.binaries,
    launcher_analysis.datas,
    server,
    server_analysis.binaries,
    server_analysis.datas,
    strip=False,
    upx=False,
    name="Compass",
)
app = BUNDLE(
    coll,
    name="Compass.app",
    icon=str(ROOT / "build" / "Compass.icns"),
    bundle_identifier=BUNDLE_ID,
    version=VERSION,
    info_plist={
        "CFBundleExecutable": "Compass",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleURLTypes": [{"CFBundleURLName": BUNDLE_ID, "CFBundleURLSchemes": ["moodlemobile"]}],
        "LSUIElement": True,              # no Dock icon that would look frozen
    },
)
