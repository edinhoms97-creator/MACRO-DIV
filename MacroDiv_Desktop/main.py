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


def turn_into_app_window(window, on_loaded=None) -> None:
    """Turn the activador window into the unlocked app window.

    The same OS window is reused: closing the activador first would make
    pywebview exit its GUI loop (``Application.Exit()`` on WinForms) and the
    app would never open.
    """
    if on_loaded is not None:
        try:
            window.events.loaded += on_loaded
        except Exception:
            pass
    try:
        window.events.loaded.clear()
    except Exception:
        pass
    # The activador is created with resizable=False (FixedSingle border,
    # MaximizeBox off); the app window must be resizable and maximizable.
    try:
        from webview.platforms import winforms as fx
        form = fx.BrowserView.instances.get(getattr(window, "uid", None))
        if form is not None:
            def apply():
                try:
                    form.FormBorderStyle = fx.WinForms.FormBorderStyle.Sizable
                    form.MaximizeBox = True
                    form.MinimumSize = fx.WinForms.Size(1050, 700)
                except Exception:
                    pass
            form.Invoke(fx.Func[fx.Type](apply))
    except Exception:
        pass
    window.load_url(window_url("ui/index.html"))
    try:
        window.title = "MACRODIV"
    except Exception:
        pass
    try:
        window.resize(1440, 960)
    except Exception:
        pass
    try:
        window.maximize()
    except Exception:
        pass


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
        window = None
        try:
            # The activador is the validation screen: once the license is
            # valid the window that opens IS the unlocked app, so the
            # license-only flag is cleared and the app never asks again.
            try:
                self.api.set_license_only_window(False)
            except Exception:
                pass
            window = self._main_window or self._open_app_from_activator()
            self._main_window = window
        except Exception as exc:
            # The activador is still open so the user can try again.
            try:
                self.api.set_license_only_window(True)
            except Exception:
                pass
            return {"ok": False, "error": str(exc)}
        activator = self._activator
        self._activator = None
        try:
            # Only close the activador when it is NOT the window that now hosts
            # the app: destroying the app window would close the application.
            if activator is not None and activator is not window:
                activator.destroy()
        except Exception:
            pass
        return {"ok": True, "main": bool(window is not None)}

    def _open_app_from_activator(self):
        """Open the unlocked app window BEFORE the activador is closed.

        pywebview exits its GUI loop as soon as the last window is destroyed
        (``Application.Exit()`` on WinForms), so destroying the activador
        first closed the app instead of opening it.
        """
        activate = getattr(self, "_activate_main_content", None)
        activator = self._activator
        if activator is None or not callable(activate):
            return self.main_window_factory()
        try:
            from webview.platforms import winforms as winforms
            alive = len(winforms.BrowserView.instances) > 0
        except Exception:
            # Not running on the WinForms backend: no window map to preserve.
            alive = True
        if not alive:
            return self.main_window_factory()
        # The activador window itself becomes the app window: no window is
        # closed, so the GUI loop keeps running.
        activate(activator)
        return activator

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
    # Used when the activador window itself becomes the app window, so the app
    # starts (browser/queue recovery) exactly like a window created at boot.
    gate._activate_main_content = lambda activator: turn_into_app_window(activator, start_deferred_startup)
    # pywebview loads the local HTML file directly. There is no MV3 extension,
    # localhost API, HTTP handler or bridge_cdp_postar server in this app.
    gate.run()


if __name__ == "__main__":
    main()
