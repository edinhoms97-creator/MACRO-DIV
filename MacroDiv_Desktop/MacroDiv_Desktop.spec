# Build on Windows with: pyinstaller --noconfirm --clean MacroDiv_Desktop.spec
# The application loads ui/index.html through a file:// URI; no HTTP server is used.
from pathlib import Path
import sys

ROOT = Path(SPECPATH) if "SPECPATH" in globals() else Path.cwd()


a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "ui"), "ui"),
        (str(ROOT / "data"), "data"),
        (str(ROOT / "macrodiv" / "page"), "macrodiv/page"),
    ],
    hiddenimports=["playwright.sync_api"] + ([
        "webview.platforms.edgechromium",
        "webview.platforms.mshtml",
    ] if sys.platform == "win32" else []),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="MacroDiv_Desktop",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "ui" / "assets" / "app-icon.ico"),
)
