# Build on Windows with: pyinstaller --noconfirm --clean MacroDiv_Desktop.spec
# The application loads ui/index.html through a file:// URI; no HTTP server is used.
from pathlib import Path
import sys

ROOT = Path(SPECPATH) if "SPECPATH" in globals() else Path.cwd()
BRAND_ASSET = ROOT / "ui" / "assets" / "Macro.jpg"
APP_ICON = ROOT / "ui" / "assets" / "app-icon.ico"  # Regenerated from BRAND_ASSET.

for required_asset in (BRAND_ASSET, APP_ICON):
    if not required_asset.is_file():
        raise FileNotFoundError(f"Required Macro Div visual asset is missing: {required_asset}")

# Package every UI file explicitly, with the new brand named in the spec.
ui_datas = [
    (str(path), str(path.parent.relative_to(ROOT)))
    for path in (ROOT / "ui").rglob("*")
    if path.is_file() and path != BRAND_ASSET
]


a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        *ui_datas,
        (str(BRAND_ASSET), "ui/assets"),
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
    icon=str(APP_ICON),
)
