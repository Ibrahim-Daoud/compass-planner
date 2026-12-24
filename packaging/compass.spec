# PyInstaller spec for Compass: one-folder, windowed (no console), no UPX.
# Build from the repository root:  pyinstaller --noconfirm --clean packaging/compass.spec
# (packaging/build.ps1 does that, then runs Inno Setup.)
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

datas = [
    (str(ROOT / "web"), "web"),
    (str(ROOT / "tools" / "outlook_read.ps1"), "tools"),
    (str(ROOT / "tools" / "moodle_link.py"), "tools"),      # run by compass_main.py --moodle-link
]

a = Analysis(
    [str(ROOT / "compass_main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc", "test"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Compass",
    console=False,
    icon=str(ROOT / "web" / "img" / "compass.ico"),
    upx=False,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Compass",
)
