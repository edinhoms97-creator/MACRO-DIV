"""Macro Divulgações Desktop — local pywebview application (no HTTP bridge)."""
from __future__ import annotations

import atexit
import sys
from pathlib import Path


def resource_path(relative: str) -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    else:
        base = Path(__file__).resolve().parent
    return base / relative


def window_url(relative: str) -> str:
    """Use a file URI so pywebview does not start its Bottle HTTP server."""
    return resource_path(relative).resolve().as_uri()


def main() -> None:
    try:
        import webview
    except ImportError as exc:
        raise SystemExit("Instale as dependências com: python -m pip install -r requirements.txt") from exc

    from macrodiv.desktop import DesktopAPI

    api = DesktopAPI(asset_dir=resource_path(""))
    atexit.register(api.close)
    webview.create_window(
        "Macro Divulgações Desktop",
        url=window_url("ui/index.html"),
        width=1440, height=960, min_size=(1050, 700),
        js_api=api,
    )
    # pywebview loads the local HTML file directly. There is no MV3 extension,
    # localhost API, HTTP handler or bridge_cdp_postar server in this app.
    webview.start(debug=False, http_server=False)


if __name__ == "__main__":
    main()
