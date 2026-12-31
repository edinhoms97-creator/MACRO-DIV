"""Dedicated Playwright thread and persistent-Chromium/CDP session management.

Playwright's sync API is thread affinity based. Every browser operation is
therefore submitted to one worker thread, including group scans and publishing.
No local HTTP server is created by this module.
"""
from __future__ import annotations

import queue as queue_module
import threading
from pathlib import Path
from typing import Any, Callable

from .urls import group_base_url, same_group


class BrowserError(RuntimeError):
    pass


class BrowserNotConnected(BrowserError):
    pass


class AmbiguousTab(BrowserError):
    pass


class BrowserService:
    def __init__(self):
        self._commands: queue_module.Queue = queue_module.Queue()
        self._thread = threading.Thread(target=self._loop, name="macrodiv-playwright", daemon=True)
        self._ready = threading.Event()
        self._started = False
        self._closed = False
        self._playwright = None
        self._browser = None
        self._context = None
        self._owns_context = False
        self._mode = None
        self._cdp_url = None
        self._profile_dir = None
        self._controlled: dict[str, Any] = {}
        self._tool_pages: dict[str, Any] = {}
        self._status_lock = threading.RLock()
        self._last_error = ""
        self._snapshot: dict[str, Any] = {
            "connected": False, "mode": None, "cdp_url": None,
            "profile_dir": None, "owns_context": False, "contexts": 0,
            "pages": [], "error": "", "playwright_available": False,
        }
        self._thread.start()
        self._ready.wait(timeout=10)
        if not self._started and self._last_error:
            raise BrowserError(self._last_error)

    @property
    def context(self):
        return self._context

    @property
    def browser(self):
        return self._browser

    def _loop(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
            self._playwright = sync_playwright().start()
            self._started = True
            self._ready.set()
            while True:
                command = self._commands.get()
                if command is None:
                    break
                callback, done, box = command
                try:
                    box["value"] = callback(self)
                except BaseException as exc:  # returned to the calling thread
                    box["error"] = exc
                finally:
                    # Playwright objects must only be inspected on this worker.
                    # The UI receives an immutable snapshot, never a live object.
                    try:
                        self._refresh_status(self)
                    except Exception as status_error:
                        self._last_error = str(status_error)
                    done.set()
        except BaseException as exc:
            self._last_error = str(exc)
            self._ready.set()
        finally:
            try:
                if self._playwright is not None:
                    self._playwright.stop()
            except Exception:
                pass
            self._started = False

    def call(self, callback: Callable[["BrowserService"], Any], timeout: float | None = None) -> Any:
        if self._closed:
            raise BrowserError("O serviço do Chromium foi encerrado.")
        if not self._started:
            raise BrowserError(self._last_error or "O Playwright não está disponível. Instale as dependências.")
        done = threading.Event()
        box: dict[str, Any] = {}
        self._commands.put((callback, done, box))
        if not done.wait(timeout=timeout) if timeout is not None else not done.wait():
            raise TimeoutError("A operação do Chromium excedeu o tempo limite.")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _connect(self, service: "BrowserService", config: dict[str, Any]) -> dict[str, Any]:
        launch = bool(config.get("launch", False))
        cdp_url = str(config.get("cdp_url") or "http://127.0.0.1:9222").strip()
        if not launch:
            if not cdp_url.startswith(("http://", "https://")):
                raise ValueError("A URL CDP deve começar com http:// ou https://.")
            browser = service._playwright.chromium.connect_over_cdp(cdp_url, timeout=15000)
            if not browser.contexts:
                raise BrowserError("Nenhum contexto do Chrome foi encontrado no CDP.")
            service._browser = browser
            service._context = browser.contexts[0]
            service._owns_context = False
            service._mode = "attach"
            service._cdp_url = cdp_url
        else:
            profile_value = str(config.get("profile_dir") or "").strip()
            if not profile_value:
                raise ValueError("Informe a pasta do perfil persistente do Chromium.")
            profile = Path(profile_value).expanduser()
            profile.mkdir(parents=True, exist_ok=True)
            port = int(config.get("cdp_port") or 9222)
            if not 1 <= port <= 65535:
                raise ValueError("Porta CDP inválida.")
            args = [
                f"--remote-debugging-port={port}", "--no-first-run",
                "--no-default-browser-check", "--disable-session-crashed-bubble",
            ]
            kwargs: dict[str, Any] = {
                "headless": False, "args": args, "viewport": {"width": 1280, "height": 900},
            }
            executable = str(config.get("chrome_path") or "").strip()
            if executable:
                kwargs["executable_path"] = executable
            service._context = service._playwright.chromium.launch_persistent_context(
                str(profile), **kwargs,
            )
            service._browser = service._context.browser
            service._owns_context = True
            service._mode = "launch"
            service._profile_dir = str(profile)
            service._cdp_url = f"http://127.0.0.1:{port}"
        service._context.set_default_timeout(35000)
        service._controlled.clear()
        service._tool_pages.clear()
        service._last_error = ""
        self._refresh_status(service)
        return self._read_status(service)

    def connect(self, config: dict[str, Any]) -> dict[str, Any]:
        return self.call(lambda service: service._connect(service, config), timeout=90)

    def _read_status(self, service: "BrowserService") -> dict[str, Any]:
        pages = []
        if service._context is not None:
            try:
                pages = [{"url": page.url, "closed": page.is_closed()} for page in service._context.pages]
            except Exception:
                pages = []
        return {
            "connected": service._context is not None and not service._closed,
            "mode": service._mode, "cdp_url": service._cdp_url,
            "profile_dir": service._profile_dir, "owns_context": service._owns_context,
            "contexts": len(service._browser.contexts) if service._browser is not None else 0,
            "pages": pages, "error": service._last_error,
            "playwright_available": service._started,
        }

    def _refresh_status(self, service: "BrowserService") -> None:
        snapshot = self._read_status(service)
        with self._status_lock:
            self._snapshot = snapshot

    def status(self) -> dict[str, Any]:
        # This method is called by pywebview and queue threads. It deliberately
        # does not touch Page/Context/Browser objects outside the Playwright worker.
        with self._status_lock:
            snapshot = dict(self._snapshot)
            snapshot["playwright_available"] = self._started
            return snapshot

    def _require_context(self) -> Any:
        if self._context is None:
            raise BrowserNotConnected("Conecte ou inicie o Chromium antes de continuar.")
        return self._context

    def page_for_destination(self, destination: str, create: bool = True, key: str | None = None) -> Any:
        """Select an exact destination tab, or create one controlled tab.

        An existing tab is never guessed when several tabs match the same group.
        A tab previously created by this app is preferred because it is known to
        belong to the current controlled session.
        """
        context = self._require_context()
        key = key or destination
        mapped = self._controlled.get(key)
        if mapped is not None and not mapped.is_closed():
            if destination == "marketplace":
                if "/marketplace/" in mapped.url:
                    return mapped
            elif same_group(mapped.url, destination):
                return mapped
            else:
                self._controlled.pop(key, None)
        if destination == "marketplace":
            candidates = [page for page in context.pages if not page.is_closed() and "/marketplace/create/item" in page.url]
        else:
            if not group_base_url(destination):
                raise ValueError("Destino de grupo inválido.")
            candidates = [page for page in context.pages if not page.is_closed() and same_group(page.url, destination)]
        if len(candidates) == 1:
            page = candidates[0]
        elif len(candidates) > 1:
            raise AmbiguousTab("Há mais de uma aba para este destino. Feche as abas duplicadas ou Use uma aba já controlada pelo app.")
        elif not create:
            return None
        else:
            page = context.new_page()
            page.goto(destination, wait_until="domcontentloaded", timeout=60000)
        self._controlled[key] = page
        return page

    def tool_page(self, key: str, url: str, prefix: str | None = None) -> Any:
        """Open/reuse a read-only tool tab in the same authenticated context."""
        context = self._require_context()
        page = self._tool_pages.get(key)
        if page is not None and not page.is_closed():
            if prefix is None or page.url.startswith(prefix):
                return page
        else:
            page = context.new_page()
            self._tool_pages[key] = page
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        return page

    def apply_cookies(self, cookies: list[dict[str, Any]]) -> int:
        def operation(service: "BrowserService") -> int:
            context = service._require_context()
            context.add_cookies(cookies)
            return len(cookies)
        return self.call(operation, timeout=60)

    def get_cookies(self) -> list[dict[str, Any]]:
        def operation(service: "BrowserService") -> list[dict[str, Any]]:
            return service._require_context().cookies()
        return self.call(operation, timeout=60)

    def close(self) -> None:
        if self._closed:
            return

        def cleanup(service: "BrowserService") -> None:
            # Never close a user's attached Chrome window. Only a persistent
            # context launched by this app is owned and closed here.
            if service._owns_context and service._context is not None:
                try:
                    service._context.close()
                except Exception:
                    pass
            service._context = None
            service._browser = None
            service._controlled.clear()
            service._tool_pages.clear()
            self._refresh_status(service)

        try:
            if self._started:
                self.call(cleanup, timeout=30)
        except Exception:
            pass
        self._closed = True
        self._commands.put(None)
        self._thread.join(timeout=10)
