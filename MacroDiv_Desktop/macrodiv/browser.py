"""Dedicated Playwright thread and persistent-Chromium/CDP session management.

Playwright's sync API is thread affinity based. Every browser operation is
therefore submitted to one worker thread, including group scans and publishing.
No local HTTP server is created by this module.
"""
from __future__ import annotations

import copy
import queue as queue_module
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from .readiness import PAGE_READY_MODES, PageLoadTimeout, goto_with_reload, wait_for_page_ready
from .storage import DEFAULT_CHROME_PATH
from .urls import MARKETPLACE_URL, group_base_url, same_group, same_marketplace_create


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
        self._reload_budgets: dict[int, list[int]] = {}
        self._reload_allowed: dict[int, bool] = {}
        self._tool_pages: dict[str, Any] = {}
        self._applied_cookies: list[dict[str, Any]] | None = None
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

    @staticmethod
    def _navigation_matches(url: str, prefix: str | None) -> bool:
        """Match canonical destinations, not a prefix of a user-controlled URL."""
        if not prefix:
            return True
        try:
            actual = urlsplit(url)
            expected = urlsplit(prefix)
            if (actual.scheme, actual.hostname, actual.port) != (expected.scheme, expected.hostname, expected.port):
                return False
            if actual.username or actual.password or expected.username or expected.password:
                return False
            if actual.path.rstrip("/") != expected.path.rstrip("/"):
                return False
            if not expected.query:
                return True
            actual_query = parse_qs(actual.query, keep_blank_values=True)
            expected_query = parse_qs(expected.query, keep_blank_values=True)
            # Facebook may add tracking/ref parameters. The requested query
            # values must remain identical; an old or different q is rejected.
            return all(actual_query.get(key) == values for key, values in expected_query.items())
        except ValueError:
            return False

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
            executable = str(config.get("chrome_path") or DEFAULT_CHROME_PATH).strip() or DEFAULT_CHROME_PATH
            kwargs["executable_path"] = executable
            service._context = service._playwright.chromium.launch_persistent_context(
                str(profile), **kwargs,
            )
            service._browser = service._context.browser
            service._owns_context = True
            service._mode = "cookies" if config.get("mode") == "cookies" else "launch"
            service._profile_dir = str(profile)
            service._cdp_url = f"http://127.0.0.1:{port}"
        service._context.set_default_timeout(35000)
        service._controlled.clear()
        service._tool_pages.clear()
        service._applied_cookies = None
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

    def _remember_reload_budget(self, page: Any, budget: list[int]) -> Any:
        if not hasattr(self, "_reload_budgets"):
            self._reload_budgets = {}
        self._reload_budgets[id(page)] = budget
        return page

    def reload_budget_for(self, page: Any) -> list[int]:
        """Return the shared navigation/readiness reload budget for a tab."""
        budgets = getattr(self, "_reload_budgets", None)
        if budgets is None:
            budgets = self._reload_budgets = {}
        budget = budgets.get(id(page))
        if budget is None:
            budget = [0]
            self._remember_reload_budget(page, budget)
        return budget

    def _remember_reload_policy(self, page: Any, allow_reload: bool) -> None:
        if not hasattr(self, "_reload_allowed"):
            self._reload_allowed = {}
        self._reload_allowed[id(page)] = bool(allow_reload)

    def reload_allowed_for(self, page: Any) -> bool:
        """Only a newly navigated tab may reload before opening a composer."""
        return bool(getattr(self, "_reload_allowed", {}).get(id(page), False))

    def page_for_destination(self, destination: str, create: bool = True, key: str | None = None, readiness: str | None = None, reload_attempts: int = 1, page_ready_timeout_ms: int = 45000) -> Any:
        """Select an exact destination tab, or create one controlled tab.

        An existing tab is never guessed when several tabs match the same group.
        A tab previously created by this app is preferred because it is known to
        belong to the current controlled session. When ``readiness`` is supplied,
        the DOM barrier runs before the caller can open or inspect a composer.
        ``reload_attempts`` is the total reload budget shared with navigation;
        reused tabs never reload because they may contain a draft.
        """
        context = self._require_context()
        if readiness is not None and readiness not in PAGE_READY_MODES:
            raise ValueError(f"Modo de carregamento inválido: {readiness}")
        key = key or destination
        reload_attempts = max(0, int(reload_attempts))
        page_ready_timeout_ms = max(1000, int(page_ready_timeout_ms))
        is_marketplace = destination in {"marketplace", MARKETPLACE_URL}
        navigation_destination = MARKETPLACE_URL if destination == "marketplace" else destination
        if not is_marketplace and not group_base_url(destination):
            raise ValueError("Destino de grupo inválido.")
        mapped = self._controlled.get(key)
        navigated = False
        reload_budget = [0]
        if mapped is not None and not mapped.is_closed():
            matches = same_marketplace_create(mapped.url) if is_marketplace else same_group(mapped.url, destination)
            if matches and not self._page_not_found(mapped):
                reload_budget = getattr(self, "_reload_budgets", {}).get(id(mapped))
                if reload_budget is None:
                    reload_budget = [0]
                self._remember_reload_budget(mapped, reload_budget)
                self._remember_reload_policy(mapped, False)
                if readiness:
                    if readiness in {"composer", "sale"}:
                        mapped.bring_to_front()
                    # A reused tab may contain a draft; never reload it merely
                    # because its readiness wait needs more time.
                    wait_for_page_ready(
                        mapped, readiness, reload_budget=reload_budget,
                        reload_attempts=reload_attempts, timeout_ms=page_ready_timeout_ms,
                        allow_reload=False,
                    )
                return mapped
            self._controlled.pop(key, None)
        if is_marketplace:
            candidates = [
                page for page in context.pages
                if not page.is_closed() and same_marketplace_create(page.url) and not self._page_not_found(page)
            ]
        else:
            candidates = [
                page for page in context.pages
                if not page.is_closed() and same_group(page.url, destination) and not self._page_not_found(page)
            ]
        if len(candidates) == 1:
            page = candidates[0]
        elif len(candidates) > 1:
            raise AmbiguousTab("Há mais de uma aba para este destino. Feche as abas duplicadas ou Use uma aba já controlada pelo app.")
        elif not create:
            return None
        else:
            page = context.new_page()
            navigated = True
            response = goto_with_reload(
                page, navigation_destination, reload_budget,
                allow_reload=reload_attempts > 0,
            )
            if self._response_failed(response) or self._page_not_found(page):
                raise BrowserError(f"A navegação para o destino {navigation_destination} abriu uma página de erro.")
            valid_destination = same_marketplace_create(page.url) if is_marketplace else same_group(page.url, destination)
            if not valid_destination:
                raise BrowserError("O Facebook não abriu o destino exato solicitado; nenhum envio foi autorizado.")
        self._remember_reload_budget(page, reload_budget)
        self._remember_reload_policy(page, navigated)
        self._controlled[key] = page
        if readiness:
            if readiness in {"composer", "sale"}:
                page.bring_to_front()
            wait_for_page_ready(
                page, readiness, reload_budget=reload_budget, allow_reload=navigated,
                reload_attempts=reload_attempts, timeout_ms=page_ready_timeout_ms,
            )
        return page

    @staticmethod
    def _page_not_found(page: Any) -> bool:
        """Identify only explicit navigation errors, not a Facebook login page."""
        try:
            current = str(page.url or "").lower()
            if current.startswith(("about:blank", "chrome-error://")):
                return True
            if any(token in current for token in ("/not-found", "/notfound", "/404", "page-not-found")):
                return True
            title = str(page.title() or "").lower()
            return any(token in title for token in ("not found", "página não encontrada", "pagina nao encontrada", "page not found"))
        except Exception:
            return False

    @staticmethod
    def _response_failed(response: Any) -> bool:
        try:
            status = getattr(response, "status", None)
            return isinstance(status, int) and status >= 400
        except Exception:
            return False

    def _goto_tool_page(self, page: Any, url: str, fallback_urls: list[str] | None = None, reload_budget: list[int] | None = None) -> Any:
        candidates = list(dict.fromkeys([url, *(fallback_urls or [])]))
        last_error: BaseException | None = None
        for candidate in candidates:
            try:
                response = goto_with_reload(page, candidate, reload_budget)
                final_url = str(getattr(page, "url", "") or "")
                if self._response_failed(response) or self._page_not_found(page):
                    last_error = BrowserError(f"A navegação para {candidate} abriu uma página de erro.")
                    continue
                # Never accept the previous tab after a failed navigation. A
                # successful response must be on Facebook, not a truncated or
                # malformed external URL.
                if not final_url.lower().startswith(("https://www.facebook.com/", "https://facebook.com/", "https://m.facebook.com/")):
                    last_error = BrowserError(f"A navegação para {candidate} não abriu uma página válida do Facebook.")
                    continue
                if not self._navigation_matches(final_url, candidate):
                    last_error = BrowserError(f"A navegação para {candidate} terminou em outro endereço: {final_url}")
                    continue
                return page
            except PageLoadTimeout:
                # A failed initial reload is not permission to start on another
                # URL without completing the requested loading barrier.
                raise
            except Exception as exc:
                # A timeout can leave a usable page, but it is not proof that
                # the requested URL loaded. Try the explicit fallback instead
                # of silently returning the old page.
                last_error = exc
        if last_error is not None:
            raise last_error
        raise BrowserError("Não foi possível abrir a página solicitada.")

    def tool_page(self, key: str, url: str, prefix: str | None = None, fallback_urls: list[str] | None = None, readiness: str | None = None) -> Any:
        """Open/reuse a read-only tool tab in the same authenticated context.

        ``fallback_urls`` is used for Facebook routes that occasionally reject
        a canonical search URL.  The exact requested URL is always checked so a
        reused tab cannot silently keep an old query string.
        """
        if readiness is not None and readiness not in PAGE_READY_MODES:
            raise ValueError(f"Modo de carregamento inválido: {readiness}")
        context = self._require_context()
        page = self._tool_pages.get(key)
        if page is None or page.is_closed():
            page = context.new_page()
            self._tool_pages[key] = page
        reload_budget = [0]
        if self._navigation_matches(page.url, url) and not self._page_not_found(page):
            if readiness:
                wait_for_page_ready(page, readiness, allow_reload=False)
            return page
        page = self._goto_tool_page(page, url, fallback_urls, reload_budget)
        if readiness:
            wait_for_page_ready(page, readiness, reload_budget=reload_budget, allow_reload=True)
        return page

    def apply_cookies(self, cookies: list[dict[str, Any]]) -> int:
        def operation(service: "BrowserService") -> int:
            context = service._require_context()
            context.add_cookies(cookies)
            service._applied_cookies = copy.deepcopy(cookies)
            return len(cookies)
        return self.call(operation, timeout=60)

    def ensure_cookies(self, cookies: list[dict[str, Any]]) -> int:
        """Inject saved cookies once per connection, before app navigation."""
        def operation(service: "BrowserService") -> int:
            context = service._require_context()
            if service._applied_cookies != cookies:
                context.add_cookies(cookies)
                service._applied_cookies = copy.deepcopy(cookies)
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
            if hasattr(service, "_reload_budgets"):
                service._reload_budgets.clear()
            if hasattr(service, "_reload_allowed"):
                service._reload_allowed.clear()
            service._tool_pages.clear()
            service._applied_cookies = None
            self._refresh_status(service)

        try:
            if self._started:
                self.call(cleanup, timeout=30)
        except Exception:
            pass
        self._closed = True
        self._commands.put(None)
        self._thread.join(timeout=10)
