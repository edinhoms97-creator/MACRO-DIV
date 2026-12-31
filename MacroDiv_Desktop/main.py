"""MACRODIV — local pywebview application (no HTTP bridge)."""
from __future__ import annotations

import atexit
import os
import sys
import threading
from pathlib import Path

from macrodiv.storage import DEFAULT_PROFILE_DIR


def ensure_default_profile_dir() -> None:
    """Create the fixed Windows profile folder when the app is opened."""
    if os.name != "nt":
        return
    profile = Path(DEFAULT_PROFILE_DIR)
    if not profile.exists():
        profile.mkdir(parents=True, exist_ok=True)


def resource_path(relative: str) -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    else:
        base = Path(__file__).resolve().parent
    return base / relative


def window_url(relative: str) -> str:
    """Use a file URI so pywebview does not start its Bottle HTTP server."""
    return resource_path(relative).resolve().as_uri()


def brand_asset_path() -> Path:
    """Resolve the new brand inside the source tree or bundled executable."""
    path = resource_path("ui/assets/Macro.jpg")
    if not path.is_file():
        raise FileNotFoundError(f"Required MACRODIV visual asset is missing: {path}")
    return path


def main() -> None:
    # Fail early if a future package omits the brand instead of showing the old UI.
    brand_asset_path()
    ensure_default_profile_dir()
    try:
        import webview
    except ImportError as exc:
        raise SystemExit("Instale as dependências com: python -m pip install -r requirements.txt") from exc

    from macrodiv.desktop import DesktopAPI

    # Construct only the lightweight repository first. Browser startup and
    # queue recovery are deliberately deferred so the local file:// UI can paint
    # before Chromium/CDP or pending publications are touched.
    api = DesktopAPI(asset_dir=resource_path(""), defer_startup=True)
    atexit.register(api.close)

    def deferred_startup() -> None:
        try:
            api.finish_startup()
        except Exception:
            # The UI can still read state; no browser exception is
            # allowed to prevent the already-loaded local interface painting.
            pass

    window = webview.create_window(
        "MACRODIV",
        url=window_url("ui/index.html"),
        width=1440, height=960, min_size=(1050, 700),
        js_api=api,
    )
    startup_started = False
    startup_lock = threading.Lock()

    def start_deferred_startup(*_args) -> None:
        nonlocal startup_started
        with startup_lock:
            if startup_started:
                return
            startup_started = True
        threading.Thread(target=deferred_startup, name="macrodiv-startup", daemon=True).start()

    try:
        # pywebview's loaded event fires after the local file:// document has
        # been loaded. No Chromium/CDP connection is made by this callback.
        window.events.loaded += start_deferred_startup
    except (AttributeError, TypeError):
        # Lightweight test doubles and older pywebview versions may not expose
        # window events; retain a deferred fallback without blocking startup.
        start_deferred_startup()
    # pywebview loads the local HTML file directly. There is no MV3 extension,
    # localhost API, HTTP handler or bridge_cdp_postar server in this app.
    webview.start(debug=False, http_server=False)


if __name__ == "__main__":
    main()
