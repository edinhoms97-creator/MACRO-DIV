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


def license_url() -> str:
    """file:// URL of the standalone activador (no main app behind it).

    A ``#license=1`` fragment is used instead of a query string: WebView2 on
    Windows fails to load ``file://.../index.html?license=1`` with
    ERR_FILE_NOT_FOUND, while a fragment keeps the same file and works.
    """
    return window_url("ui/index.html") + "#license=1"


class _LicenseActivator:
    """Boot gate: main window only with a valid license, otherwise the activador.

    - ``license.dat`` valid -> main window only (deferred startup on loaded).
    - missing/invalid/expired -> activador window ONLY; the main app is never
      created in the background and there is no "Continuar" bypass.
    - After a successful activation the activador closes and the main window
      opens.  Cancelar/Fechar in the activador closes the app.
    """

    def __init__(self, webview, api, main_window_factory):
        self.webview = webview
        self.api = api
        self.main_window_factory = main_window_factory
        self._main_window = None
        self._activator = None

    def _license_valid(self) -> bool:
        try:
            info = self.api.get_license_status()
            return bool(isinstance(info, dict) and info.get("valid"))
        except Exception:
            return False

    def _register_api_actions(self) -> None:
        """Expose the two window actions used by the standalone activador."""
        handler = self

        def open_main_after_activation():
            result = handler.open_main_after_activation()
            # The activador page expects a plain dict; never leak a Mock/Exception.
            return result if isinstance(result, dict) else {"ok": False, "error": "activation_failed"}

        def quit_app():
            result = handler.quit()
            return result if isinstance(result, dict) else {"ok": True}

        try:
            self.api.open_main_after_activation = open_main_after_activation
            self.api.quit_app = quit_app
        except Exception:
            pass

    def open_main_after_activation(self) -> dict:
        if not self._license_valid():
            # The activador stays open so the user can type another key.
            return {"ok": False, "error": "license_not_valid"}
        activator = self._activator
        self._activator = None
        try:
            if activator is not None:
                activator.destroy()
        except Exception:
            pass
        window = None
        try:
            # The activador is the validation screen: once the license is
            # valid the window that opens IS the unlocked app, so the
            # license-only flag is cleared and the app never asks again.
            try:
                self.api.set_license_only_window(False)
            except Exception:
                pass
            window = self._main_window or self.main_window_factory()
            self._main_window = window
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "main": bool(window is not None)}

    def quit(self) -> dict:
        activator = self._activator
        self._activator = None
        try:
            if activator is not None:
                activator.destroy()
        except Exception:
            pass
        return {"ok": True}

    def run(self) -> None:
        self._register_api_actions()
        if self._license_valid():
            window = self.main_window_factory()
            self._main_window = window
            self.webview.start(debug=False, http_server=False)
            return
        activador = self.webview.create_window(
            "MACRODIV — Ativação de licença",
            url=license_url(),
            width=660, height=400, min_size=(620, 380),
            resizable=False,
            js_api=self.api,
        )
        self._activator = activador
        try:
            self.api.set_license_only_window(True)
        except Exception:
            pass
        self.webview.start(debug=False, http_server=False)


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
    startup_started = False
    startup_lock = threading.Lock()

    def deferred_startup() -> None:
        try:
            api.finish_startup()
        except Exception:
            # The UI can still read state; no browser exception is
            # allowed to prevent the already-loaded local interface painting.
            pass

    def create_main_window():
        window = webview.create_window(
            "MACRODIV",
            url=window_url("ui/index.html"),
            width=1440, height=960, min_size=(1050, 700),
            maximized=True,
            js_api=api,
        )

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
        try:
            window._start_startup = start_deferred_startup  # exposed for the gate/tests
        except Exception:
            pass
        return window

    gate = _LicenseActivator(webview, api, create_main_window)
    # pywebview loads the local HTML file directly. There is no MV3 extension,
    # localhost API, HTTP handler or bridge_cdp_postar server in this app.
    gate.run()


if __name__ == "__main__":
    main()
