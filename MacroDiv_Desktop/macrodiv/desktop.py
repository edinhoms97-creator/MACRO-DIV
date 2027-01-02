"""pywebview API facade. All methods execute locally in the desktop process."""
from __future__ import annotations

import copy
import inspect
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .automation import Publisher
from .browser import BrowserService
from .cookies import cookie_metadata, cookie_summary, normalize_cookies, playwright_cookies
from .groups import GroupManager, filter_groups, normalize_group_criteria
from .licensing import LicenseManager
from .logs import LogManager
from .marketplace_flows import MarketplaceFlowRunner, item_from_payload
from .media import MediaManager
from .presets import (
    build_marketplace_bundle,
    build_message_bundle,
    parse_marketplace_bundle,
    parse_message_bundle,
    unique_id,
)
from .preview import attachment_preview, link_thumbnail
from .queue import QueueManager, build_queue_entries
from .storage import AppPaths, DEFAULT_CHROME_PATH, DEFAULT_PROFILE_DIR, LocalRepository
from .urls import MARKETPLACE_URL, group_url, normalize_mode, text_key
from .variations import MAX_VARIATIONS, validate_variations


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class DesktopAPI:
    def __init__(self, data_dir: str | os.PathLike[str] | None = None, asset_dir: str | os.PathLike[str] | None = None, defer_startup: bool = False):
        self.paths = AppPaths(data_dir)
        self._startup_deferred = bool(defer_startup)
        self._asset_dir = Path(asset_dir) if asset_dir else Path(__file__).resolve().parent.parent
        self.repository = LocalRepository(self.paths)
        self.logs = LogManager(self.paths.logs_dir)
        license_dir = None if data_dir is None else (Path(self.paths.data_dir) / "license")
        self.license = LicenseManager(license_dir)
        self.media = MediaManager(self.paths)
        self.publisher = Publisher(self.logs, self.media)
        self.browser: BrowserService | None = None
        self._browser_lock = threading.RLock()
        self.queue = QueueManager(self.repository, self.publisher, browser=None, log_manager=self.logs, recover=not self._startup_deferred)
        self.groups = GroupManager(self.repository, browser=None)
        self._marketplace_lock = threading.RLock()
        self._marketplace_operation: dict[str, Any] = {
            "running": False, "message": "Nenhum fluxo de venda em execução.",
            "error": None, "results": [],
        }
        self._marketplace_thread: threading.Thread | None = None
        self._marketplace_stop_event: threading.Event | None = None
        self._marketplace_runner: MarketplaceFlowRunner | None = None
        self._marketplace_done_items: set[int] = set()
        # pywebview recursively introspects public js_api attributes. Keep only
        # the explicit DesktopAPI methods exposed; never traverse Path or the
        # internal browser/queue/repository object graphs.
        for manager in (self.paths, self.repository, self.logs, self.media, self.publisher, self.queue, self.groups, self.license):
            manager._serializable = False
        self._browser_operation: dict[str, Any] = {"running": False, "message": "Não conectado", "error": None}
        self._operation_thread: threading.Thread | None = None
        self._license_only_window = False

    def get_brand_asset_url(self) -> dict[str, Any]:
        """Return the packaged brand as a file URI for the local file:// UI."""
        try:
            path = (self._asset_dir / "ui" / "assets" / "Macro.jpg").resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Brand asset is missing: {path}")
            return {"ok": True, "url": path.as_uri()}
        except Exception as exc:
            return self._error(exc)

    def _ensure_browser(self) -> BrowserService:
        with self._browser_lock:
            if self.browser is None:
                self.browser = BrowserService()
                self.browser._serializable = False
                self.queue.browser = self.browser
                self.groups.browser = self.browser
            return self.browser

    def finish_startup(self) -> dict[str, Any]:
        """Recover persisted state after the UI loads, without auto-connecting."""
        try:
            # First turn an interrupted run into ``incerto`` so the cleanup
            # below never drops an unknown final click.
            self.queue.recover_interrupted()
            self.queue.clear_for_startup()
            self._clear_saved_group_selection()
            self._startup_deferred = False
            # Do not silently launch Chrome or attach to a CDP endpoint during
            # boot. The lightweight UI loads first; the user explicitly chooses
            # Connect or Start Chrome, which preserves profile/CDP/port settings.
            return {"ok": True, "boot": True, "state": self.get_state()}
        except Exception as exc:
            self._startup_deferred = False
            # Keep the UI usable for settings/cookies import even if a saved CDP
            # endpoint is no longer available.
            return {"ok": False, "error": str(exc), "erro": str(exc)}

    def _clear_saved_group_selection(self) -> None:
        """Forget the group selection saved in previous sessions.

        The message/variations, the Marketplace items and the listing fields
        are preserved; only the destination lists reset so each opening starts
        with Meus grupos uncrossed.  ``groups.json``/``discovery.json`` stay
        intact.
        """
        draft = self.repository.get("draft.json")
        if draft.get("selected_group_urls"):
            draft["selected_group_urls"] = []
            draft["updated_at"] = utc_now()
            self.repository.set("draft.json", draft)
        marketplace = self.repository.get("marketplace.json")
        if marketplace.get("group_urls"):
            marketplace["group_urls"] = []
            marketplace["updated_at"] = utc_now()
            self.repository.set("marketplace.json", marketplace)

    def _get_settings(self) -> dict[str, Any]:
        settings = self.repository.get("settings.json")
        defaults = LocalRepository.DEFAULTS["settings.json"]
        changed = False
        for key, value in defaults.items():
            if key not in settings:
                settings[key] = copy.deepcopy(value)
                changed = True
        if not str(settings.get("chrome_path") or "").strip():
            settings["chrome_path"] = DEFAULT_CHROME_PATH
            changed = True
        if not str(settings.get("profile_dir") or "").strip():
            settings["profile_dir"] = DEFAULT_PROFILE_DIR
            changed = True
        if changed:
            self.repository.set("settings.json", settings)
        return settings

    def _saved_playwright_cookies(self) -> list[dict[str, Any]]:
        return playwright_cookies(self.repository.get("cookies.json").get("cookies", []))

    def _apply_saved_cookies(self, browser: BrowserService) -> int:
        cookies = self._saved_playwright_cookies()
        if not cookies:
            return 0
        # BrowserService serializes this operation on its Playwright worker.
        # It is called after connect and before group/queue navigation.
        return browser.ensure_cookies(cookies)

    def get_boot_state(self) -> dict[str, Any]:
        """Lightweight first paint; no queue recovery or browser startup."""
        try:
            return {
                "ok": True, "settings": self._get_settings(),
                "draft": copy_draft(self.repository.get("draft.json")),
                "marketplace_draft": copy_draft(self.repository.get("marketplace.json")),
                "license": self._license_status(),
                "license_only": bool(self._license_only_window),
            }
        except Exception as exc:
            return self._error(exc)

    _SALE_QUEUE_STORE = "sale_queue.json"

    @staticmethod
    def _sale_queue_reason(item: dict[str, Any]) -> str:
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        for value in (item.get("motivo"), result.get("motivo"), result.get("reason"), item.get("reason"),
                      result.get("error"), item.get("error")):
            if value:
                return str(value)
        return ""

    def _sale_queue_state(
        self, filters: dict[str, Any] | None = None, *,
        operation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Snapshot of the isolated group-sale (Item) queue."""
        state = copy.deepcopy(self.repository.get(self._SALE_QUEUE_STORE) or {})
        items = list(state.get("items") or [])
        for item in items:
            item.setdefault("group_url", item.get("url"))
            if not item.get("motivo"):
                item["motivo"] = self._sale_queue_reason(item)

        def counts(rows: list[dict[str, Any]]) -> dict[str, int]:
            return {
                "total": len(rows),
                "sucesso": sum(row.get("status") == "sucesso" for row in rows),
                "falha": sum(row.get("status") == "falha" for row in rows),
                "incerto": sum(row.get("status") == "incerto" for row in rows),
                "queued": sum(row.get("status") == "queued" for row in rows),
                "running": sum(row.get("status") == "running" for row in rows),
            }

        with self._marketplace_lock:
            current = copy.deepcopy(operation or self._marketplace_operation or {})
        status_filter = str((filters or {}).get("status", "all") or "all").strip().lower()
        aliases = {
            "": "all", "todos": "all", "all": "all",
            "pendente": "queued", "pending": "queued", "queued": "queued", "na fila": "queued",
            "enviado": "sucesso", "sent": "sucesso", "sucesso": "sucesso", "success": "sucesso",
            "falha": "falha", "failure": "falha", "failed": "falha",
            "incerto": "incerto", "uncertain": "incerto", "running": "running", "executando": "running",
        }
        status_filter = aliases.get(status_filter, "all")
        visible = [row for row in items if status_filter in {"all", ""} or row.get("status") == status_filter]
        state["items"] = items
        state["counts"] = counts(items)
        state["visible_counts"] = counts(visible)
        state["filters"] = status_filter
        state["visible_items"] = visible
        state["running"] = bool(current.get("running"))
        state["working"] = bool(current.get("running"))
        state["mode"] = current.get("mode") or state.get("mode")
        state["operation_id"] = current.get("operation_id")
        state["run_id"] = current.get("operation_id") or state.get("run_id")
        state["message"] = current.get("message")
        state["paused"] = False
        state["interrupted"] = False
        state["stop_requested"] = False
        return state

    def _sale_queue_save(self, items: list[dict[str, Any]], operation: dict[str, Any] | None = None) -> None:
        state = copy.deepcopy(self.repository.get(self._SALE_QUEUE_STORE) or {})
        state["items"] = items[-500:]
        with self._marketplace_lock:
            current = copy.deepcopy(operation or self._marketplace_operation or {})
        state["run_id"] = current.get("operation_id") or state.get("run_id")
        state["mode"] = current.get("mode") or state.get("mode") or "sale"
        state["updated_at"] = utc_now()
        self.repository.set(self._SALE_QUEUE_STORE, state)

    def _sale_queue_operation_snapshot(self) -> dict[str, Any]:
        with self._marketplace_lock:
            return copy.deepcopy(self._marketplace_operation or {})

    def _sale_queue_sync_from_operation(self, operation: dict[str, Any] | None = None) -> None:
        """Mirror the finished operation results into the isolated sale queue.

        Rows are only rewritten when the operation identity (or its result
        list) actually changed, so a user pressing "Limpar fila" right after a
        run is never undone by a later refresh.
        """
        with self._marketplace_lock:
            current = copy.deepcopy(operation or self._marketplace_operation or {})
        mode = str(current.get("mode") or "")
        if mode not in {"sale", "marketplace"}:
            return
        operation_id = current.get("operation_id")
        results = [row for row in (current.get("results") or []) if isinstance(row, dict)]
        if not operation_id or (current.get("running") and not results):
            return
        store = copy.deepcopy(self.repository.get(self._SALE_QUEUE_STORE) or {})
        signature = f"{operation_id}:{len(results)}"
        if store.get("synced_signature") == signature:
            return
        items = []
        for index, row in enumerate(results, start=1):
            url = row.get("url") or row.get("group_url") or ""
            items.append({
                "submission_id": row.get("submission_id") or operation_id,
                "attempt": row.get("item", index),
                "mode": mode,
                "group_url": url,
                "url": url,
                "status": row.get("status") or "falha",
                "reason": row.get("reason"),
                "error": row.get("error"),
                "motivo": self._sale_queue_reason(row),
                "click_attempted": row.get("click_attempted"),
                "result": row,
            })
        state = {
            **store,
            "items": items,
            "history": list(dict.fromkeys(list(store.get("history") or []) + [
                str(row.get("submission_id")) for row in items if row.get("submission_id")
            ])),
            "run_id": operation_id,
            "mode": mode,
            "synced_signature": signature,
            "updated_at": utc_now(),
        }
        self.repository.set(self._SALE_QUEUE_STORE, state)

    def get_sale_queue(self, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            operation = self._sale_queue_operation_snapshot()
            self._sale_queue_sync_from_operation(operation)
            return {"ok": True, "queue": self._sale_queue_state(filters, operation=operation)}
        except Exception as exc:
            return self._error(exc)

    def clear_sale_queue(self, include_uncertain: bool = False, confirm_uncertain: bool = False) -> dict[str, Any]:
        """Zero the group-sale queue (items, history, counters) on request."""
        try:
            with self._marketplace_lock:
                if self._marketplace_thread and self._marketplace_thread.is_alive():
                    raise RuntimeError("Aguarde o fluxo de venda terminar antes de limpá-la.")
                state = copy.deepcopy(self.repository.get(self._SALE_QUEUE_STORE) or {})
                state.update({
                    "items": [], "history": [], "run_id": None, "synced_signature": None,
                    "mode": None, "updated_at": utc_now(),
                })
                self.repository.set(self._SALE_QUEUE_STORE, state)
                operation = copy.deepcopy(self._marketplace_operation or {})
                if not operation.get("running"):
                    operation["results"] = []
                    operation["operation_id"] = None
                    operation["mode"] = None
                    operation["message"] = "Fila de vendas limpa."
                    self._marketplace_operation = operation
                self._marketplace_done_items = set()
            return {"ok": True, "queue": self._sale_queue_state(operation=operation)}
        except Exception as exc:
            return self._error(exc)

    def clear_completed_sale_queue(self) -> dict[str, Any]:
        try:
            state = copy.deepcopy(self.repository.get(self._SALE_QUEUE_STORE) or {})
            items = list(state.get("items") or [])
            kept = [row for row in items if row.get("status") != "sucesso"]
            with self._marketplace_lock:
                operation = copy.deepcopy(self._marketplace_operation or {})
                if not operation.get("running"):
                    operation["results"] = [
                        row for row in (operation.get("results") or [])
                        if str(row.get("status") or "") != "sucesso"
                    ]
                    if not operation["results"]:
                        operation["operation_id"] = None
                    self._marketplace_operation = operation
            operation_id = operation.get("operation_id")
            state.update({
                "items": kept,
                "run_id": operation_id,
                "synced_signature": f"{operation_id}:{len(operation.get('results') or [])}" if operation_id else None,
                "updated_at": utc_now(),
            })
            self.repository.set(self._SALE_QUEUE_STORE, state)
            queue = self._sale_queue_state(operation=operation)
            queue["cleared"] = len(items) - len(kept)
            return {"ok": True, "queue": queue}
        except Exception as exc:
            return self._error(exc)

    def requeue_failed_sale_queue(self, confirm: bool = False) -> dict[str, Any]:
        """Re-arm rows known NOT to have clicked, so the next run retries them."""
        try:
            state = copy.deepcopy(self.repository.get(self._SALE_QUEUE_STORE) or {})
            items = list(state.get("items") or [])
            requeued = 0
            protected = 0
            for row in items:
                if row.get("status") != "falha":
                    continue
                if row.get("click_attempted") is False:
                    row["status"] = "queued"
                    row["reason"] = None
                    row["error"] = None
                    row["motivo"] = ""
                    row["requeued_at"] = utc_now()
                    requeued += 1
                else:
                    protected += 1
            state.update({"items": items, "updated_at": utc_now()})
            self.repository.set(self._SALE_QUEUE_STORE, state)
            queue = self._sale_queue_state()
            queue.update({"requeued": requeued, "protected": protected})
            return {"ok": True, "queue": queue}
        except Exception as exc:
            return self._error(exc)

    def _queue_snapshot(self, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        # Keep the historical call shape for normal API consumers. Only the
        # deferred boot path needs to suppress implicit process recovery.
        if self._startup_deferred:
            return self.queue.get_state(recover=False, filters=filters)
        return self.queue.get_state(filters=filters)

    def _error(self, exc: BaseException) -> dict[str, Any]:
        return {"ok": False, "error": str(exc), "erro": str(exc)}

    @staticmethod
    def _dialog_kind(webview, kind: str):
        """Return the dialog constant for the installed pywebview version.

        pywebview 5.x exposes ``webview.SAVE_DIALOG`` / ``OPEN_DIALOG`` and
        6.x exposes the ``webview.FileDialog`` enum; the old ``file_dialog``
        attribute lookup raised AttributeError and broke save/open dialogs.
        """
        name = "SAVE" if str(kind).upper() == "SAVE" else "OPEN"
        dialog_enum = getattr(webview, "FileDialog", None)
        if dialog_enum is not None and hasattr(dialog_enum, name):
            return getattr(dialog_enum, name)
        for candidate in (f"{name}_DIALOG", name, f"{name}_FILE"):
            if hasattr(webview, candidate):
                return getattr(webview, candidate)
        # Numeric fallback used by pywebview (OPEN=10, SAVE=30).
        return 30 if name == "SAVE" else 10

    def _save_file_path(self, filename: str) -> str | None:
        """Ask pywebview for one save destination with explicit failures."""
        try:
            import webview
        except ImportError as exc:
            raise RuntimeError("A API de salvar arquivos do pywebview não está disponível.") from exc
        windows = getattr(webview, "windows", None)
        if not windows:
            raise RuntimeError("A janela do Desktop não está disponível para salvar o arquivo.")
        window = windows[0]
        if not hasattr(window, "create_file_dialog"):
            raise RuntimeError("O pywebview não oferece a caixa de salvar arquivos.")
        paths = window.create_file_dialog(self._dialog_kind(webview, "SAVE"), save_filename=filename)
        if not paths:
            return None
        if isinstance(paths, (str, os.PathLike)):
            return os.fspath(paths)
        if isinstance(paths, (list, tuple)) and paths:
            return os.fspath(paths[0])
        raise RuntimeError("O pywebview retornou um caminho de salvamento inválido.")

    # ----- connection -------------------------------------------------
    def browser_status(self) -> dict[str, Any]:
        if self.browser is None:
            return {"connected": False, "mode": None, "pages": [], "error": self._browser_operation.get("error"), "playwright_available": False, "operation": copy_operation(self._browser_operation)}
        status = self.browser.status()
        status["operation"] = copy_operation(self._browser_operation)
        return status

    def start_browser_connect(self, config: dict[str, Any]) -> dict[str, Any]:
        with self._browser_lock:
            if self._operation_thread and self._operation_thread.is_alive():
                return {"ok": False, "error": "Já há uma conexão em andamento."}
            current = self._get_settings()
            supplied = dict(config or {})
            mode = str(supplied.get("mode") or ("launch" if supplied.get("launch") else "attach")).strip().lower()
            if mode not in {"launch", "attach", "cookies"}:
                return self._error(ValueError("Modo de conexão inválido."))
            if mode == "cookies":
                if not self._saved_playwright_cookies():
                    return self._error(RuntimeError("Salve um JSON de cookies antes de usar Sessão via Cookies JSON."))
                # A cookie session still needs a Chromium context. Use the
                # configured local profile when the user did not choose one.
                supplied["launch"] = True
                selected_profile = str(supplied.get("profile_dir") or current.get("profile_dir") or "").strip()
                supplied["profile_dir"] = selected_profile or DEFAULT_PROFILE_DIR
            else:
                supplied["launch"] = mode == "launch"
            supplied["mode"] = mode
            merged = {
                "cdp_url": current.get("cdp_url"), "cdp_port": current.get("cdp_port"),
                "profile_dir": current.get("profile_dir"), "chrome_path": current.get("chrome_path") or DEFAULT_CHROME_PATH,
            }
            merged.update(supplied)
            if not str(merged.get("chrome_path") or "").strip():
                merged["chrome_path"] = DEFAULT_CHROME_PATH
            self._browser_operation = {"running": True, "message": "Conectando ao Chromium…", "error": None}
            self._operation_thread = threading.Thread(target=self._connect_worker, args=(merged,), name="macrodiv-connect", daemon=True)
            self._operation_thread.start()
            return {"ok": True, "status": copy_operation(self._browser_operation)}

    def _connect_worker(self, config: dict[str, Any]) -> None:
        try:
            browser = self._ensure_browser()
            result = browser.connect(config)
            applied = self._apply_saved_cookies(browser)
            if config.get("mode") == "cookies" and not applied:
                raise RuntimeError("Nenhum cookie salvo foi aplicado ao Chromium.")
            message = "Chromium conectado com a sessão de cookies." if config.get("mode") == "cookies" else "Chromium conectado."
            with self._browser_lock:
                self._browser_operation = {"running": False, "message": message, "error": None, "result": result}
        except Exception as exc:
            with self._browser_lock:
                self._browser_operation = {"running": False, "message": "Não foi possível conectar.", "error": str(exc)}

    # ----- draft, media and settings ---------------------------------
    def get_state(self) -> dict[str, Any]:
        draft = self.repository.get("draft.json")
        draft = copy_draft(draft)
        groups = self.repository.get("groups.json").get("items", [])
        discovery = self.repository.get("discovery.json").get("items", [])
        cookies = self.repository.get("cookies.json").get("cookies", [])
        return {
            "ok": True, "draft": draft, "settings": self._get_settings(),
            "groups": groups, "discovery": discovery,
            "queue": self._queue_snapshot(),
            "sale_queue": self._sale_queue_state(),
            "group_scan": self.groups.get_state(), "browser": self.browser_status(),
            "cookies": cookie_summary(cookies), "log_paths": {
                "jsonl": str(self.logs.jsonl_path), "txt": str(self.logs.txt_path), "folder": str(self.logs.directory),
            },
            "marketplace_draft": copy_draft(self.repository.get("marketplace.json")),
            "marketplace_operation": copy_operation(self._marketplace_operation),
        }

    def save_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        try:
            current = self._get_settings()
            low, high = QueueManager._validate_delay(settings.get("delay_min", current["delay_min"]), settings.get("delay_max", current["delay_max"]))
            allowed = {"delay_min": low, "delay_max": high, "include_media": bool(settings.get("include_media", current["include_media"])), "background": bool(settings.get("background", current["background"]))}
            for key in ("cdp_url", "profile_dir", "chrome_path"):
                if key in settings:
                    allowed[key] = str(settings[key])
                    if key == "chrome_path" and not allowed[key].strip():
                        allowed[key] = DEFAULT_CHROME_PATH
                    if key == "profile_dir" and not allowed[key].strip():
                        allowed[key] = DEFAULT_PROFILE_DIR
            if "cdp_port" in settings:
                allowed["cdp_port"] = int(settings["cdp_port"])
                if not 1 <= allowed["cdp_port"] <= 65535:
                    raise ValueError("Porta CDP inválida.")
            current.update(allowed)
            self.repository.set("settings.json", current)
            return {"ok": True, "settings": current}
        except Exception as exc:
            return self._error(exc)

    def save_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Save a draft without deleting media from the local library.

        A photo/video removal removes only its draft reference. Permanent
        deletion remains a separate, explicit DesktopAPI.delete_media action.
        """
        try:
            mode = normalize_mode(payload.get("mode", "common"))
            if mode != "common":
                raise ValueError("Use a aba Marketplace para Marketplace (Item) ou Grupo de vendas (Item).")
            message = str(payload.get("message") or "")
            raw_variations = payload.get("variations")
            variations = None
            if raw_variations is not None:
                if not isinstance(raw_variations, list):
                    raise ValueError("As variações devem ser uma lista.")
                # Empty rows are allowed only as unsaved draft UI state. Rows
                # with an attachment still require text and are validated.
                filled = []
                for raw in raw_variations:
                    if not isinstance(raw, dict):
                        raise ValueError("Variação inválida.")
                    has_media = bool(raw.get("photos") or raw.get("media") or raw.get("video"))
                    if not str(raw.get("text", raw.get("message", "")) or "").strip() and not has_media:
                        continue
                    filled.append(raw)
                variations = validate_variations(filled, require_content=False)
                for variation in variations:
                    for photo in variation["photos"]:
                        self.media.resolve(photo)
                    if variation.get("video"):
                        self.media.resolve(variation["video"])
            selected = payload.get("selected_group_urls", [])
            if not isinstance(selected, list):
                raise ValueError("A seleção de grupos é inválida.")
            selected = list(dict.fromkeys(url for url in (group_url(item) for item in selected) if url))
            draft = {
                "mode": mode, "message": message, "variations": variations or [],
                "listing": dict(payload.get("listing") or {}), "selected_group_urls": selected,
                "updated_at": utc_now(),
            }
            self.repository.set("draft.json", draft)
            return {"ok": True, "draft": copy_draft(draft), "media_action": "draft_removed_library_preserved"}
        except Exception as exc:
            return self._error(exc)

    def remove_draft_media(self, media_id: str, remove_library_file: bool = False) -> dict[str, Any]:
        """Remove one draft attachment, optionally deleting its library record.

        The default is deliberately non-destructive. The normal UI removal
        path saves the edited draft and preserves the local library as well.
        """
        try:
            if not str(media_id or "").strip():
                raise ValueError("Informe o anexo a remover.")
            draft = self.repository.get("draft.json") or {}
            changed = False
            if isinstance(draft.get("variations"), list):
                for variation in draft["variations"]:
                    if not isinstance(variation, dict):
                        continue
                    for key in ("photos", "media"):
                        photos = variation.get(key)
                        if isinstance(photos, list):
                            kept = [p for p in photos if not isinstance(p, dict) or str(p.get("id") or p.get("path") or "") != str(media_id)]
                            changed = changed or len(kept) != len(photos)
                            variation[key] = kept
                    video = variation.get("video")
                    if isinstance(video, dict) and str(video.get("id") or video.get("path") or "") == str(media_id):
                        variation["video"] = None
                        changed = True
            if not changed:
                raise ValueError("O anexo não foi encontrado neste rascunho.")
            draft["updated_at"] = utc_now()
            self.repository.set("draft.json", draft)
            response: dict[str, Any] = {"ok": True, "draft": copy_draft(draft), "media_action": "draft_removed_library_preserved"}
            if remove_library_file:
                # MediaManager.remove is intentionally idempotent and returns
                # None; do not interpret that return value as a failure.
                try:
                    self.media.resolve(media_id)
                    existed = True
                except FileNotFoundError:
                    existed = False
                self.media.remove(media_id)
                response["media_deleted"] = existed
                response["media_action"] = "library_removed" if existed else "library_already_absent"
            return response
        except Exception as exc:
            return self._error(exc)

    def _resolve_sale_photo(self, reference: Any) -> Path:
        """Resolve saved media references, while allowing standalone local paths."""
        if isinstance(reference, dict):
            return self.media.resolve(reference)
        path = Path(str(reference)).expanduser()
        if path.is_file():
            return path.resolve()
        return self.media.resolve(reference)

    def _clean_marketplace_item(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Keep a sale draft editable without exposing absolute media paths."""
        if not isinstance(raw, dict):
            raise ValueError("Cada anúncio do rascunho deve ser um objeto.")
        photos = raw.get("fotos", raw.get("photos", raw.get("media", []))) or []
        if not isinstance(photos, list):
            raise ValueError("A lista de fotos do anúncio é inválida.")
        clean_photos = []
        for photo in photos:
            if not isinstance(photo, dict):
                raise ValueError("Salve as fotos pela interface antes de salvar o rascunho.")
            if photo.get("kind") == "video":
                raise ValueError("Os fluxos de venda aceitam somente fotos.")
            self.media.resolve(photo)
            clean_photos.append(self.media.public_metadata(photo))
        preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}

        def preference(field: str, key: str) -> bool:
            if field in raw and raw[field] is not None:
                return bool(raw[field])
            if key in preferences:
                return preferences[key] is True
            # Meeting preferences start unchecked by default.
            return False

        return {
            "titulo": str(raw.get("titulo", raw.get("title", "")) or ""),
            "preco": str(raw.get("preco", raw.get("price", "")) or ""),
            "condicao": str(raw.get("condicao", raw.get("condition", "good")) or "good"),
            "categoria": str(raw.get("categoria", raw.get("category", "Diversos")) or "Diversos"),
            "descricao": str(raw.get("descricao", raw.get("description", raw.get("message", ""))) or ""),
            "disponibilidade": str(raw.get("disponibilidade", raw.get("availability", "Anunciar como item único")) or ""),
            "localizacao": str(raw.get("localizacao", raw.get("location", "")) or ""),
            "fotos": clean_photos,
            "encontro_publico": preference("encontro_publico", "public"),
            "retirada": preference("retirada", "pickup"),
            "entrega": preference("entrega", "delivery"),
            "rotulo_ia": bool(raw.get("rotulo_ia") is True),
            "promover_apos_publicar": bool(raw.get("promover_apos_publicar") is True),
            "grupos_extra": [str(group) for group in (raw.get("grupos_extra") or [])][:20],
        }

    def save_marketplace_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist only the dedicated sale draft, never the common composer."""
        try:
            if not isinstance(payload, dict):
                raise ValueError("O rascunho de venda deve ser um objeto.")
            mode = normalize_mode(payload.get("mode", "marketplace"))
            if mode not in {"marketplace", "sale"}:
                raise ValueError("Escolha Marketplace (Item) ou Grupo de vendas (Item).")
            quantity = int(payload.get("quantity", payload.get("quantidade", 1)))
            if not 1 <= quantity <= 6:
                raise ValueError("O lote deve ter de 1 a 6 anúncios.")
            rotation = str(payload.get("rotation", payload.get("modo_rotacao", "sequential")) or "sequential").lower()
            if rotation not in {"sequential", "random", "off"}:
                raise ValueError("O modo de rotação é inválido.")
            interval_min, interval_max = self._marketplace_intervals(payload)
            raw_items = payload.get("items", [])
            if not isinstance(raw_items, list) or len(raw_items) > 6:
                raise ValueError("Use no máximo 6 anúncios no rascunho.")
            items = [self._clean_marketplace_item(item) for item in raw_items]
            if mode == "marketplace":
                for item in items:
                    item["grupos_extra"] = []
            # Marketplace has no group destination. Discard legacy group data
            # instead of persisting or validating it as a sale destination.
            raw_urls = payload.get("group_urls", []) if mode == "sale" else []
            if not isinstance(raw_urls, list):
                raise ValueError("A seleção de grupos é inválida.")
            urls = []
            for value in raw_urls:
                destination = group_url(value)
                if not destination:
                    raise ValueError("Há um link de grupo inválido na seleção de vendas.")
                if destination not in urls:
                    urls.append(destination)
            draft = {
                "mode": mode, "quantity": quantity, "rotation": rotation,
                "interval_min": interval_min, "interval_max": interval_max,
                "items": items, "group_urls": urls, "updated_at": utc_now(),
            }
            self.repository.set("marketplace.json", draft)
            return {"ok": True, "draft": copy_draft(draft)}
        except Exception as exc:
            return self._error(exc)

    def _marketplace_intervals(self, payload: dict[str, Any]) -> tuple[float, float]:
        """Validate the Marketplace batch interval without touching common posts."""
        raw_min = payload.get("interval_min", payload.get("intervalo_min", 45))
        raw_max = payload.get("interval_max", payload.get("intervalo_max", 105))
        try:
            low = float(45 if raw_min is None or raw_min == "" else raw_min)
            high = float(105 if raw_max is None or raw_max == "" else raw_max)
        except (TypeError, ValueError):
            raise ValueError("Informe intervalos numéricos em segundos.")
        if low < 0 or high < 0:
            raise ValueError("Informe intervalos em segundos.")
        if low > high:
            raise ValueError("O intervalo mínimo não pode ser maior que o máximo.")
        if high > 3600:
            raise ValueError("Use intervalos de até 3600 segundos.")
        return low, high

    def _prepare_marketplace_operation(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Os dados do fluxo de venda são inválidos.")
        saved = self.repository.get("marketplace.json")
        merged = {**saved, **payload}
        mode = normalize_mode(merged.get("mode", "marketplace"))
        if mode not in {"marketplace", "sale"}:
            raise ValueError("Escolha Marketplace (Item) ou Grupo de vendas (Item).")
        raw_items = merged.get("items") or []
        if not isinstance(raw_items, list) or not raw_items or len(raw_items) > 6:
            raise ValueError("Configure de 1 a 6 anúncios antes de iniciar.")
        items = [item_from_payload(item, mode, self._resolve_sale_photo) for item in raw_items]
        quantity = int(merged.get("quantity", merged.get("quantidade", 1)))
        if not 1 <= quantity <= 6:
            raise ValueError("O lote deve ter de 1 a 6 anúncios.")
        rotation = str(merged.get("rotation", merged.get("modo_rotacao", "sequential")) or "sequential").lower()
        if rotation not in {"sequential", "random", "off"}:
            raise ValueError("O modo de rotação é inválido.")
        raw_urls = merged.get("group_urls", []) if mode == "sale" else []
        if not isinstance(raw_urls, list):
            raise ValueError("A seleção de grupos deve ser uma lista.")
        urls: list[str] = []
        for value in raw_urls:
            destination = group_url(value)
            if not destination:
                raise ValueError(f"O link do grupo é inválido: {value}")
            if destination not in urls:
                urls.append(destination)
        if mode == "sale" and not urls:
            raise ValueError("Selecione ao menos um grupo em Meus grupos para Grupo de vendas (Item).")
        # Marketplace never inherits a group destination, even if an old payload
        # contains one. Group sale never navigates to the Marketplace URL.
        if mode == "marketplace":
            urls = []
        interval_min, interval_max = self._marketplace_intervals(merged)
        return {
            "operation_id": uuid.uuid4().hex, "mode": mode, "items": items,
            "quantity": quantity, "rotation": rotation, "group_urls": urls,
            "interval_min": interval_min, "interval_max": interval_max,
        }

    def start_marketplace_flow(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Start a dedicated sale operation on the Playwright worker thread."""
        try:
            self._require_license()
            prepared = self._prepare_marketplace_operation(payload)
            with self._marketplace_lock:
                if self._marketplace_thread and self._marketplace_thread.is_alive():
                    raise RuntimeError("Aguarde o fluxo de venda atual terminar.")
                try:
                    queue_state = self.queue.get_state(recover=False)
                except TypeError:
                    queue_state = self.queue.get_state()
                if queue_state.get("running"):
                    raise RuntimeError("Aguarde a fila de postagens comuns terminar antes de iniciar uma venda.")
                browser = self._ensure_browser()
                if not browser.status().get("connected"):
                    raise RuntimeError("Conecte ou inicie o Chromium antes de publicar no Marketplace.")
                self._apply_saved_cookies(browser)
                stop_event = threading.Event()
                self._marketplace_stop_event = stop_event
                self._marketplace_operation = {
                    "running": True, "message": "Fluxo de venda iniciado.",
                    "error": None, "results": [], "mode": prepared["mode"],
                    "operation_id": prepared["operation_id"], "started_at": utc_now(),
                }
                self._marketplace_done_items = set()
                self._marketplace_thread = threading.Thread(
                    target=self._marketplace_worker, args=(prepared, stop_event),
                    name="macrodiv-marketplace-sale", daemon=True,
                )
                self._marketplace_thread.start()
                return {"ok": True, "operation": copy_operation(self._marketplace_operation)}
        except Exception as exc:
            return self._error(exc)

    def continue_marketplace_flow(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Start another batch with the same reusable runner/API lifecycle."""
        return self.start_marketplace_flow(payload)

    def start_marketplace_item_lote(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        data["mode"] = "marketplace"
        return self.start_marketplace_flow(data)

    def start_group_sale_item(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = dict(payload or {})
        data["mode"] = "sale"
        return self.start_marketplace_flow(data)

    # Explicit Portuguese entry points are kept for integrations that used the
    # standalone module names. They start the same serialized desktop operation.
    def publicar_marketplace_item_lote(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.start_marketplace_item_lote(payload)

    def publicar_grupo_venda_item(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.start_group_sale_item(payload)

    def _marketplace_event(self, record: dict[str, Any]) -> None:
        with self._marketplace_lock:
            if record.get("event") != "resultado":
                return
            results = list(self._marketplace_operation.get("results") or [])
            results.append({
                "submission_id": record.get("submission_id"),
                "status": record.get("status"), "reason": record.get("reason"),
                "error": record.get("error"), "url": record.get("url"),
                "click_attempted": record.get("click_attempted"),
            })
            self._marketplace_operation["results"] = results[-100:]
            self._marketplace_operation["last_event"] = record.get("reason")
            try:
                self._sale_queue_sync_from_operation()
            except Exception:
                pass
            item = record.get("item")
            if isinstance(item, int) and item not in self._marketplace_done_items:
                self._marketplace_done_items.add(item)

    def _pending_sale_results(self, prepared: dict[str, Any], error: str) -> list[dict[str, Any]]:
        """Items of the batch that never produced a result.

        The runner logs one result per item; on a worker-level failure the
        remaining items were never started and must not be reported as
        ``incerto`` (no click happened).  They are logged as
        ``retentativa_pendente`` so the user can retry only what is left,
        while ``click_attempted`` stays False so nothing looks uncertain.
        """
        mode = prepared.get("mode")
        strategy = "marketplace_item_batch" if mode == "marketplace" else "group_sale_item"
        if mode == "marketplace":
            try:
                total = min(len(prepared.get("items") or []), int(prepared.get("quantity", 1)))
            except (TypeError, ValueError):
                total = len(prepared.get("items") or [])
            destinations = [MARKETPLACE_URL] * max(0, total)
        else:
            destinations = list(prepared.get("group_urls") or [])
        pending = []
        for index, destination in enumerate(destinations, start=1):
            if index in self._marketplace_done_items:
                continue
            record = {
                "submission_id": prepared.get("operation_id"),
                "attempt": index, "strategy": strategy,
                "url": destination, "grupo_url": destination,
                "status": "retentativa_pendente", "reason": "item_pending_retry",
                "error": error, "click_attempted": False, "click_known": True,
                "item": index,
            }
            try:
                self.logs.record(
                    prepared["operation_id"], "resultado",
                    **{key: value for key, value in record.items() if key != "submission_id"},
                )
            except Exception:
                pass
            pending.append({
                "submission_id": prepared.get("operation_id"),
                "status": "retentativa_pendente", "reason": "item_pending_retry",
                "error": error, "url": destination, "click_attempted": False,
            })
        return pending

    def _execute_marketplace_flow(self, service: BrowserService, prepared: dict[str, Any], stop_event: threading.Event):
        context = service._require_context()
        page = None
        runner = None
        results = None
        failure = None
        # Tabs already open before this operation (personal tabs in attach
        # mode) must never be closed here.
        try:
            baseline_pages = list(context.pages)
        except Exception:
            baseline_pages = []
        try:
            page = context.new_page()
            try:
                page.bring_to_front()
            except Exception:
                pass
            runner = MarketplaceFlowRunner(
                log_manager=self.logs, cancel_event=stop_event,
                media_resolver=self._resolve_sale_photo, on_event=self._marketplace_event,
            )
            with self._marketplace_lock:
                self._marketplace_runner = runner
            low = prepared.get("interval_min", 45)
            high = prepared.get("interval_max", 105)
            if prepared["mode"] == "marketplace":
                method = runner.publicar_marketplace_item_lote
                args = (page, prepared["items"], prepared["quantity"], prepared["rotation"])
            else:
                method = runner.publicar_grupo_venda_item
                args = (page, prepared["group_urls"], prepared["items"], prepared["rotation"])
            # Older runner doubles only accept the four positional arguments.
            # Intervals/context are keyword-only in the runner, so never pass
            # them positionally (that would collide with budget_seconds_per_item).
            # The context is required for the runner to reattach to a live tab
            # when the form tab is closed/about:blank.
            try:
                parameters = inspect.signature(method).parameters
                accepts_keywords = any(
                    parameter.kind is inspect.Parameter.VAR_KEYWORD
                    for parameter in parameters.values()
                )
            except (TypeError, ValueError):
                parameters, accepts_keywords = {}, False
            kwargs = {}
            if accepts_keywords or "interval_min" in parameters:
                kwargs.update(interval_min=low, interval_max=high)
            if accepts_keywords or "context" in parameters:
                kwargs["context"] = context
            if kwargs:
                results = method(*args, **kwargs)
            else:
                results = method(*args)
            return results
        except BaseException as exc:
            failure = exc
            raise
        finally:
            # Only close tabs when the flow really finished.  On an exception
            # or a stop request the tab is kept active (and the reason is
            # logged) so a publication in transition is not killed mid-flight.
            try:
                self._finish_marketplace_tabs(
                    context, baseline_pages, page, results, failure, stop_event.is_set(),
                )
            except Exception:
                pass
            with self._marketplace_lock:
                if runner is not None and self._marketplace_runner is runner:
                    self._marketplace_runner = None

    def _finish_marketplace_tabs(
        self,
        context: Any,
        baseline_pages: list[Any],
        page: Any,
        results: Any,
        failure: BaseException | None,
        stopped: bool,
    ) -> None:
        """Decide whether the operation tabs can be closed, then close them.

        Tabs created for the operation are closed only when the flow ended on
        its own (every item confirmed, or an explicit failure result with no
        in-flight click).  An exception or a stop request leaves the active tab
        open so the user can see the form; the reason is recorded first.
        """
        try:
            current_pages = list(context.pages)
        except Exception:
            current_pages = []
        targets = []
        if page is not None:
            targets.append(page)
        for candidate in current_pages:
            if any(candidate is base for base in baseline_pages):
                continue
            if any(candidate is target for target in targets):
                continue
            targets.append(candidate)
        if not targets:
            return
        rows = list(results or []) if isinstance(results, (list, tuple)) else []
        entries = [row for row in rows if isinstance(row, dict)]
        uncertain = any(str(row.get("status") or "").lower() == "incerto" for row in entries)
        in_flight = any(
            row.get("click_attempted") and str(row.get("status") or "").lower() != "sucesso"
            for row in entries
        )
        failed = bool(entries) and str(entries[-1].get("status") or "").lower() == "falha"
        # The form tab is always kept on screen after a failed item (the user
        # can retry from it), but the automatic "limpeza" record belongs only
        # to interruptions/unknown outcomes: an intermediate field failure
        # (sale_field_missing, item_form_not_ready, ...) must not be reported
        # as a cleanup of the whole flow.
        keep_open = bool(failure is not None or stopped or uncertain or in_flight or failed)
        cleanup_required = bool(failure is not None or stopped or uncertain or in_flight)
        if cleanup_required:
            reason = (
                "operacao_interrompida" if stopped
                else "excecao_no_fluxo" if failure is not None
                else "confirmacao_pendente"
            )
            active_url = ""
            for candidate in targets:
                if self._blank_tab(candidate):
                    continue
                try:
                    active_url = str(getattr(candidate, "url", "") or "")
                except Exception:
                    active_url = ""
                break
            # The record carries the real position/strategy of the last entry
            # instead of the default attempt=1, so the log no longer shows every
            # tab event as the first attempt of the batch.
            last_entry = entries[-1] if entries else {}
            try:
                self.logs.record(
                    "marketplace_tabs", "limpeza",
                    attempt=last_entry.get("item", len(entries) or 1),
                    strategy=last_entry.get("strategy"),
                    reason=reason, error=str(failure) if failure is not None else None,
                    url=active_url or None, tabs_kept=len(targets),
                    detail="A guia do formulário foi mantida aberta; nenhuma limpeza da aba ativa foi feita.",
                )
            except Exception:
                pass
        # Close only the tabs that are safe to close: everything when the flow
        # finished cleanly, or only the blank/leftover tabs when the form tab
        # must stay on screen.
        for candidate in targets:
            if keep_open and not self._blank_tab(candidate):
                continue
            try:
                candidate.close()
            except Exception:
                # The operation result is already known; a cleanup failure
                # must not turn a confirmed publication into a new attempt.
                pass

    @staticmethod
    def _blank_tab(page: Any) -> bool:
        try:
            url = str(getattr(page, "url", "") or "").strip()
        except Exception:
            url = ""
        return url.startswith(("about:", "chrome://newtab"))

    def _marketplace_worker(self, prepared: dict[str, Any], stop_event: threading.Event) -> None:
        try:
            browser = self._ensure_browser()
            results = browser.call(lambda service: self._execute_marketplace_flow(service, prepared, stop_event))
            with self._marketplace_lock:
                self._marketplace_operation.update({
                    "running": False, "message": "Fluxo de venda finalizado; você pode continuar/postar mais.",
                    "results": results or [], "finished_at": utc_now(), "error": None,
                })
        except Exception as exc:
            # Conservatively preserve an unknown outcome if the worker failed
            # after a browser action.  The normal per-item paths log their own
            # precise result before reaching this fallback.
            try:
                self.logs.record(
                    prepared["operation_id"], "resultado", attempt=0,
                    strategy="marketplace_item_batch" if prepared["mode"] == "marketplace" else "group_sale_item",
                    url=MARKETPLACE_URL if prepared["mode"] == "marketplace" else (prepared["group_urls"][0] if prepared["group_urls"] else None),
                    reason="runner_exception", error=str(exc), status="incerto",
                    click_attempted=None, click_known=False,
                )
            except Exception:
                pass
            pending = []
            try:
                pending = self._pending_sale_results(prepared, str(exc))
            except Exception:
                pending = []
            with self._marketplace_lock:
                self._marketplace_operation.update({
                    "running": False, "message": "O fluxo de venda foi interrompido sem confirmação.",
                    "error": str(exc), "finished_at": utc_now(),
                })
                if pending:
                    results = list(self._marketplace_operation.get("results") or []) + pending
                    self._marketplace_operation["results"] = results[-100:]
        finally:
            with self._marketplace_lock:
                self._marketplace_stop_event = None

    def marketplace_operation(self) -> dict[str, Any]:
        with self._marketplace_lock:
            return {"ok": True, "operation": copy_operation(self._marketplace_operation)}

    def stop_marketplace_flow(self) -> dict[str, Any]:
        with self._marketplace_lock:
            if self._marketplace_stop_event is not None:
                self._marketplace_stop_event.set()
            if self._marketplace_runner is not None:
                self._marketplace_runner.request_abort()
            self._marketplace_operation["message"] = "Parada solicitada; o resultado atual será preservado."
            return {"ok": True, "operation": copy_operation(self._marketplace_operation)}

    def save_media(self, data_url: str, name: str = "anexo") -> dict[str, Any]:
        try:
            metadata = self.media.add_data_url(data_url, name)
            return {"ok": True, "media": self.media.public_metadata(metadata)}
        except Exception as exc:
            return self._error(exc)

    def import_media_file(self, path: str) -> dict[str, Any]:
        try:
            metadata = self.media.add_file(path)
            return {"ok": True, "media": self.media.public_metadata(metadata)}
        except Exception as exc:
            return self._error(exc)

    def get_preview_media(self, reference: dict[str, Any]) -> dict[str, Any]:
        """Return only the optional preview data needed by the local card."""
        try:
            return {"ok": True, "preview": attachment_preview(self.media, reference)}
        except Exception:
            # Do not expose a resolved media path through a preview error.
            return self._error(ValueError("Não foi possível carregar a prévia do anexo."))

    def get_link_thumbnail(self, url: str) -> dict[str, Any]:
        """Best-effort link thumbnail; failures become a clean UI fallback."""
        try:
            return {"ok": True, "thumbnail": link_thumbnail(url)}
        except Exception:
            return self._error(ValueError("Não foi possível carregar a prévia do link."))

    def choose_media_file(self):
        try:
            import webview
            window = webview.windows[0]
            paths = window.create_file_dialog(self._dialog_kind(webview, "OPEN"), allow_multiple=False)
            return paths[0] if paths else None
        except Exception as exc:
            return self._error(exc)

    def delete_media(self, media_id: str) -> dict[str, Any]:
        try:
            self.media.remove(media_id)
            return {"ok": True}
        except Exception as exc:
            return self._error(exc)

    def get_city_suggestions(self, query: str = "") -> dict[str, Any]:
        try:
            source = self._asset_dir / "data" / "cities-ibge.json"
            value = json.loads(source.read_text(encoding="utf-8"))
            cities = value.get("cities", []) if isinstance(value, dict) else value
            from .urls import normalize_text
            query_normalized = normalize_text(query)
            if len(query_normalized) < 2:
                return {"ok": True, "items": []}
            found = []
            for city in cities:
                label = f"{city.get('name', '')} - {city.get('uf', '')}"
                if normalize_text(label).startswith(query_normalized) or normalize_text(f"{city.get('name', '')}, {city.get('state', '')}").startswith(query_normalized):
                    found.append({"name": city.get("name"), "uf": city.get("uf"), "state": city.get("state"), "label": label, "facebook": f"{city.get('name')}, {city.get('uf')}"})
                if len(found) >= 30:
                    break
            return {"ok": True, "items": found}
        except Exception as exc:
            return self._error(exc)

    # ----- groups -----------------------------------------------------
    def start_group_collection(
        self, target: str = "mine", query: str = "", limit: Any = 0,
        filters: dict[str, Any] | None = None, criteria: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            browser = self._ensure_browser()
            if not browser.status().get("connected"):
                raise RuntimeError("Conecte ou inicie o Chromium antes de buscar grupos.")
            self._apply_saved_cookies(browser)
            state = self.groups.start_collection(target, query, limit, filters=filters, criteria=criteria)
            return {"ok": True, "state": state}
        except Exception as exc:
            return self._error(exc)

    def start_group_type_inspection(
        self, urls: list[dict[str, Any] | str] | None = None,
        filters: dict[str, Any] | None = None, criteria: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            browser = self._ensure_browser()
            if not browser.status().get("connected"):
                raise RuntimeError("Conecte ou inicie o Chromium antes de verificar grupos.")
            self._apply_saved_cookies(browser)
            selected = None if urls is None else [item.get("url") if isinstance(item, dict) else item for item in urls]
            if filters is None and criteria is None:
                # Preserve the original pywebview call contract for existing
                # integrations and tests.
                state = self.groups.start_type_inspection(selected)
            else:
                state = self.groups.start_type_inspection(selected, filters=filters, criteria=criteria)
            return {"ok": True, "state": state}
        except Exception as exc:
            return self._error(exc)

    def stop_group_collection(self) -> dict[str, Any]:
        return {"ok": True, "state": self.groups.stop()}

    def filter_groups(
        self, items: list[dict[str, Any]], criteria: dict[str, Any] | None = None, **overrides: Any,
    ) -> dict[str, Any]:
        try:
            supplied = dict(criteria or {})
            supplied.update(overrides)
            normalized = normalize_group_criteria(supplied)
            return {"ok": True, "items": filter_groups(items, **normalized)}
        except Exception as exc:
            return self._error(exc)

    # ----- queue ------------------------------------------------------
    @staticmethod
    def _common_queue_destinations(payload: dict[str, Any]) -> list[str]:
        """Destinos (grupos) que pertencem à seleção atual exibida na tela."""
        raw_urls = payload.get("group_urls")
        if raw_urls is None:
            return []
        if not isinstance(raw_urls, list):
            raise ValueError("Os destinos da fila devem ser uma lista.")
        destinations: list[str] = []
        for value in raw_urls:
            destination = group_url(value)
            if not destination:
                raise ValueError("Há um link de grupo inválido na seleção atual.")
            if destination not in destinations:
                destinations.append(destination)
        return destinations

    @staticmethod
    def _assert_queue_matches_selection(entries: list[dict[str, Any]], selection: list[str] | None) -> None:
        """Nunca deixe a fila comum conter grupos fora da seleção atual."""
        if selection is None:
            return
        allowed = set(selection)
        for item in entries:
            if not isinstance(item, dict):
                continue
            if normalize_mode(item.get("mode", "common")) != "common":
                continue
            destination = group_url(item.get("group_url") or item.get("url"))
            if destination and destination not in allowed:
                raise ValueError(
                    "A fila contém destinos que não estão na seleção atual exibida na tela. "
                    "Marque os grupos novamente em Meus grupos e inicie a execução."
                )

    def enqueue(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            mode = normalize_mode(payload.get("mode", "common"))
            if mode != "common":
                raise ValueError("Use start_marketplace_flow para Marketplace (Item) ou Grupo de vendas (Item).")
            selection = self._common_queue_destinations(payload) if "group_urls" in payload else None
            entries = payload.get("entries")
            if entries is not None:
                if not isinstance(entries, list):
                    raise ValueError("As entradas da fila devem ser uma lista.")
                for entry in entries:
                    if not isinstance(entry, dict):
                        raise ValueError("Uma entrada da fila é inválida.")
                    if normalize_mode(entry.get("mode", "common")) != "common":
                        raise ValueError("Use start_marketplace_flow para Marketplace (Item) ou Grupo de vendas (Item).")
                self._assert_queue_matches_selection(entries, selection)
            if entries is None:
                draft = self.repository.get("draft.json")
                entries = build_queue_entries(
                    payload,
                    default_urls=draft.get("selected_group_urls", []),
                    default_variations=draft.get("variations", []),
                )
            self._require_license()
            state = self.queue.enqueue(
                entries, payload.get("delay_min", 45), payload.get("delay_max", 105),
                replace=bool(payload.get("replace", False)),
            )
            if selection is not None:
                # The persisted selection is the one that produced this queue:
                # start_queue validates pending rows against it.
                draft = self.repository.get("draft.json")
                if list(draft.get("selected_group_urls") or []) != selection:
                    draft["selected_group_urls"] = list(selection)
                    draft["updated_at"] = utc_now()
                    self.repository.set("draft.json", draft)
            return {"ok": True, "queue": state}
        except Exception as exc:
            return self._error(exc)

    def discard_stale_queue(self, keep_urls: Any = None) -> dict[str, Any]:
        """Drop pending rows that belong to a previous modality/selection.

        Only the common publication queue is touched; the Marketplace draft
        and the running sale operation are never read or modified here.
        """
        try:
            if keep_urls is None:
                draft = self.repository.get("draft.json")
                keep_urls = list(draft.get("selected_group_urls") or [])
            if not isinstance(keep_urls, list):
                raise ValueError("A seleção atual deve ser uma lista de links de grupo.")
            state = self.queue.drop_stale_queued([str(item) for item in keep_urls])
            return {"ok": True, "queue": state, "removed": state.get("removed", 0)}
        except Exception as exc:
            return self._error(exc)

    def start_queue(self) -> dict[str, Any]:
        try:
            self._require_license()
            current = self.queue.get_state(recover=False)
            legacy_sale = [
                item for item in current.get("items", [])
                if item.get("status") in {"queued", "running"}
                and normalize_mode(item.get("mode", "common")) != "common"
            ]
            if legacy_sale:
                raise RuntimeError("A fila contém vendas legadas. Use a aba Marketplace para revisar esses itens; a fila comum não será iniciada.")
            # A fila comum só roda destinos da seleção atual: sobras de uma
            # execução anterior (outra modalidade/seleção) bloqueiam o início.
            draft = self.repository.get("draft.json")
            queued_common = [
                item for item in current.get("items", [])
                if item.get("status") == "queued" and normalize_mode(item.get("mode", "common")) == "common"
            ]
            if queued_common:
                self._assert_queue_matches_selection(queued_common, list(draft.get("selected_group_urls") or []))
            browser = self._ensure_browser()
            if not browser.status().get("connected"):
                raise RuntimeError("Conecte ou inicie o Chromium antes de iniciar a fila.")
            self._apply_saved_cookies(browser)
            state = self.queue.start()
            return {"ok": True, "queue": state}
        except Exception as exc:
            return self._error(exc)

    def stop_queue(self) -> dict[str, Any]:
        return {"ok": True, "queue": self.queue.stop()}

    def abort_queue(self) -> dict[str, Any]:
        return {"ok": True, "queue": self.queue.abort()}

    def pause_queue(self) -> dict[str, Any]:
        try:
            return {"ok": True, "queue": self.queue.pause()}
        except Exception as exc:
            return self._error(exc)

    def resume_queue(self) -> dict[str, Any]:
        try:
            browser = self._ensure_browser()
            if not browser.status().get("connected"):
                raise RuntimeError("Conecte ou inicie o Chromium antes de retomar a fila.")
            self._apply_saved_cookies(browser)
            return {"ok": True, "queue": self.queue.resume()}
        except Exception as exc:
            return self._error(exc)

    def clear_failed_queue(self) -> dict[str, Any]:
        try:
            return {"ok": True, "queue": self.queue.clear_failed()}
        except Exception as exc:
            return self._error(exc)

    def requeue_failed_queue(self, confirm: bool = False) -> dict[str, Any]:
        try:
            return {"ok": True, "queue": self.queue.requeue_failed(confirm=confirm)}
        except Exception as exc:
            return self._error(exc)

    def retry_failed_queue(self, confirm: bool = False) -> dict[str, Any]:
        return self.requeue_failed_queue(confirm=confirm)

    def clear_queue(self, include_uncertain: bool = False, confirm_uncertain: bool = False) -> dict[str, Any]:
        try:
            return {"ok": True, "queue": self.queue.clear(
                include_uncertain=include_uncertain,
                confirm_uncertain=confirm_uncertain,
            )}
        except Exception as exc:
            return self._error(exc)

    def clear_completed_queue(self) -> dict[str, Any]:
        try:
            return {"ok": True, "queue": self.queue.clear_completed()}
        except Exception as exc:
            return self._error(exc)

    def disconnect_browser(self) -> dict[str, Any]:
        """Detach the controlled session without closing an attached Chrome."""
        try:
            if self._operation_thread and self._operation_thread.is_alive():
                raise RuntimeError("Aguarde a conexão atual terminar antes de disconnectar.")
            snapshot = self.queue.get_state(recover=False)
            if snapshot.get("running") or any(item.get("status") == "running" for item in snapshot.get("items", [])):
                raise RuntimeError("Aguarde a publicação atual terminar antes de disconnectar.")
            if self.groups.get_state().get("running") or self.groups.get_state().get("working"):
                raise RuntimeError("Aguarde a leitura dos grupos terminar antes de disconnectar.")
            if self._marketplace_operation.get("running"):
                raise RuntimeError("Aguarde o fluxo de venda terminar antes de disconnectar.")
            if self.browser is not None:
                # BrowserService.close() closes only an app-owned persistent
                # context.  An attached user's Chrome is left open.
                self.browser.close()
            self.browser = None
            self.queue.browser = None
            self.groups.browser = None
            self._browser_operation = {"running": False, "message": "Chromium desconectado.", "error": None}
            return {"ok": True, "browser": self.browser_status()}
        except Exception as exc:
            return self._error(exc)

    def window_control(self, action: str) -> dict[str, Any]:
        try:
            if action not in {"minimize", "maximize", "close"}:
                raise ValueError("Ação de janela inválida.")
            import webview
            window = webview.windows[0]
            getattr(window, action)()
            return {"ok": True}
        except Exception as exc:
            return self._error(exc)

    def clear_group_results(self, target: str = "all") -> dict[str, Any]:
        try:
            if target not in {"all", "mine", "discovery"}:
                raise ValueError("Destino de limpeza inválido.")
            old_groups = self.repository.get("groups.json").get("items", [])
            old_discovery = self.repository.get("discovery.json").get("items", [])
            if target in {"all", "mine"}:
                self.repository.set("groups.json", copy.deepcopy(LocalRepository.DEFAULTS["groups.json"]))
            if target in {"all", "discovery"}:
                self.repository.set("discovery.json", copy.deepcopy(LocalRepository.DEFAULTS["discovery.json"]))
            if target == "all":
                removed = {group_url(item.get("url")) for item in old_groups + old_discovery}
            elif target == "mine":
                removed = {group_url(item.get("url")) for item in old_groups}
                # A URL selected from both libraries remains selected because
                # its discovery result was not cleared.
                kept_discovery = {group_url(item.get("url")) for item in old_discovery}
                removed -= kept_discovery
            else:
                removed = {group_url(item.get("url")) for item in old_discovery}
                kept_mine = {group_url(item.get("url")) for item in old_groups}
                removed -= kept_mine
            removed.discard("")
            draft = self.repository.get("draft.json")
            draft["selected_group_urls"] = [
                url for url in draft.get("selected_group_urls", [])
                if (group_url(url) or url) not in removed
            ]
            self.repository.set("draft.json", draft)
            return {
                "ok": True,
                "groups": self.repository.get("groups.json").get("items", []),
                "discovery": self.repository.get("discovery.json").get("items", []),
                "draft": copy_draft(draft),
            }
        except Exception as exc:
            return self._error(exc)

    def export_marketplace_messages(self, include_attachments: bool = True) -> dict[str, Any]:
        """Build a portable Marketplace-only bundle (never the common draft)."""
        try:
            draft = copy_draft(self.repository.get("marketplace.json"))
            payload = build_marketplace_bundle(draft, self.media, include_attachments=bool(include_attachments))
            return {"ok": True, "preset": payload, "path": None}
        except Exception as exc:
            return self._error(exc)

    def download_marketplace_messages(self, include_attachments: bool = True) -> dict[str, Any]:
        """Choose a local JSON destination for the Marketplace slots."""
        try:
            filename = "macro-div-marketplace-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
            destination = self._save_file_path(filename)
            if destination is None:
                return {"ok": False, "error": "Exportação cancelada.", "erro": "Exportação cancelada.", "cancelled": True}
            draft = copy_draft(self.repository.get("marketplace.json"))
            payload = build_marketplace_bundle(draft, self.media, include_attachments=bool(include_attachments))
            target = Path(destination)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"ok": True, "path": str(target), "items": len(payload["items"])}
        except Exception as exc:
            return self._error(exc)

    def import_marketplace_messages(self, payload: Any, include_attachments: bool = True) -> dict[str, Any]:
        """Validate a Marketplace bundle before touching marketplace.json/media."""
        created_media: list[str] = []
        try:
            parsed = parse_marketplace_bundle(payload, include_attachments=bool(include_attachments))
            items = []
            for item in parsed["items"]:
                photos = []
                for photo in item.get("fotos", item.get("photos", [])):
                    added = self.media._save_bytes(photo["bytes"], photo["name"], photo["type"])
                    created_media.append(added["id"])
                    photos.append(self.media.public_metadata(added))
                cleaned = self._clean_marketplace_item({
                    "titulo": item["titulo"], "preco": item["preco"], "condicao": item["condicao"],
                    "categoria": item["categoria"], "descricao": item["descricao"],
                    "disponibilidade": item["disponibilidade"], "localizacao": item["localizacao"],
                    "fotos": photos,
                    "encontro_publico": item["encontro_publico"], "retirada": item["retirada"],
                    "entrega": item["entrega"], "rotulo_ia": item["rotulo_ia"],
                    "promover_apos_publicar": item["promover_apos_publicar"],
                    "grupos_extra": item["grupos_extra"],
                })
                items.append(cleaned)
            if not items:
                raise ValueError("O arquivo não contém itens do Marketplace.")
            mode = parsed["mode"] or "marketplace"
            if mode == "marketplace":
                for item in items:
                    item["grupos_extra"] = []
            quantity = int(parsed["quantity"] or 1)
            if not 1 <= quantity <= 6:
                quantity = 1
            rotation = parsed["rotation"] if parsed["rotation"] in {"sequential", "random", "off"} else "sequential"
            interval_min, interval_max = self._marketplace_intervals(parsed)
            urls = []
            if mode == "sale":
                for value in parsed["group_urls"] or []:
                    destination = group_url(value)
                    if not destination:
                        raise ValueError("Há um link de grupo inválido no preset do Marketplace.")
                    if destination not in urls:
                        urls.append(destination)
            draft = {
                "mode": mode, "quantity": quantity, "rotation": rotation,
                "interval_min": interval_min, "interval_max": interval_max,
                "items": items, "group_urls": urls, "updated_at": utc_now(),
            }
            self.repository.set("marketplace.json", draft)
            return {"ok": True, "imported": len(items), "draft": copy_draft(draft), "newMedia": len(created_media)}
        except Exception as exc:
            for media_id in created_media:
                try:
                    self.media.remove(media_id)
                except Exception:
                    pass
            return self._error(exc)

    def export_messages(self, include_attachments: bool = True) -> dict[str, Any]:
        """Export messages and attachments without secrets, paths or logs."""
        try:
            draft = copy_draft(self.repository.get("draft.json"))
            payload = build_message_bundle(draft, self.media, include_attachments=bool(include_attachments))
            return {"ok": True, "preset": payload, "path": None}
        except Exception as exc:
            return self._error(exc)

    def download_messages(self, include_attachments: bool = True) -> dict[str, Any]:
        """Choose a local JSON destination and write a portable message preset."""
        try:
            import webview
            window = webview.windows[0]
            filename = "macro-divulgacoes-mensagens-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
            paths = window.create_file_dialog(self._dialog_kind(webview, "SAVE"), save_filename=filename)
            if not paths:
                return {"ok": False, "error": "Exportação cancelada."}
            draft = copy_draft(self.repository.get("draft.json"))
            payload = build_message_bundle(draft, self.media, include_attachments=bool(include_attachments))
            target = Path(paths[0])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"ok": True, "path": str(target), "messages": len(payload["messages"])}
        except Exception as exc:
            return self._error(exc)

    def import_messages(self, payload: Any, replace: bool = True, include_attachments: bool = True) -> dict[str, Any]:
        """Validate a complete bundle before changing the draft or media library."""
        created_media: list[str] = []
        try:
            parsed = parse_message_bundle(payload, include_attachments=bool(include_attachments))
            if parsed.get("mode") not in {None, "common"}:
                raise ValueError("Presets de venda legados devem ser revisados na aba Marketplace; nenhum rascunho comum foi alterado.")
            draft = copy_draft(self.repository.get("draft.json"))
            previous_count = len(draft.get("variations") or [])
            existing = list(draft.get("variations") or [])
            existing_texts = {text_key(item.get("text")) for item in existing}
            used_ids = set() if replace else {str(item.get("id")) for item in existing}
            selected = []
            for index, message in enumerate(parsed["messages"]):
                if not replace and text_key(message["text"]) in existing_texts:
                    continue
                item = dict(message)
                item["id"] = unique_id(item["id"], f"import-{index + 1}", used_ids)
                existing_texts.add(text_key(item["text"]))
                selected.append(item)
            # Avoid creating orphan media when an append contains only rows
            # already present in the draft.
            if not selected and not replace:
                if parsed["mode"] is not None:
                    draft["mode"] = parsed["mode"]
                    self.repository.set("draft.json", draft)
                return {"ok": True, "imported": 0, "draft": copy_draft(draft), "newMedia": 0}
            # Validate constraints introduced by combining with the current
            # draft before creating any new media files. The complete bundle
            # was already validated by parse_message_bundle above.
            if not replace:
                validate_variations(existing, require_content=False)
                if len(existing) + len(selected) > MAX_VARIATIONS:
                    raise ValueError(f"Use no máximo {MAX_VARIATIONS} mensagens.")
            else:
                seen_ids = set()
                for index, item in enumerate(selected):
                    desired = "draft" if index == 0 else item["id"]
                    item["id"] = unique_id(desired, f"mensagem-{index + 1}", seen_ids)
            raw_variations = []
            # Every data URL was validated by parse_message_bundle before this
            # first write. Remove only newly created files if a later write or
            # validation fails, leaving the previous draft untouched.
            for message in selected:
                photos = []
                for photo in message["photos"]:
                    added = self.media._save_bytes(photo["bytes"], photo["name"], photo["type"])
                    created_media.append(added["id"])
                    photos.append(self.media.public_metadata(added))
                video = None
                if message["video"] is not None:
                    added = self.media._save_bytes(message["video"]["bytes"], message["video"]["name"], message["video"]["type"])
                    created_media.append(added["id"])
                    video = self.media.public_metadata(added)
                raw_variations.append({"id": message["id"], "text": message["text"], "photos": photos, "video": video})
            combined = raw_variations if replace else existing + raw_variations
            validated = validate_variations(combined, require_content=bool(combined))
            if replace and validated:
                # The first row is the existing main editor; subsequent rows
                # remain in the rotating-message list. IDs were normalized
                # before any media was written.
                draft["message"] = validated[0]["text"]
            imported = len(validated) if replace else len(validated) - previous_count
            draft["variations"] = validated
            if parsed["mode"] is not None:
                draft["mode"] = parsed["mode"]
            self.repository.set("draft.json", draft)
            return {"ok": True, "imported": imported, "draft": copy_draft(draft), "newMedia": len(created_media)}
        except Exception as exc:
            for media_id in created_media:
                try:
                    self.media.remove(media_id)
                except Exception:
                    pass
            return self._error(exc)

    def reset_data(self, confirm: bool = False, include_uncertain: bool = False, confirm_uncertain: bool = False) -> dict[str, Any]:
        """Clear transient queue/group results, never connection preferences."""
        try:
            if confirm is not True:
                raise ValueError("Confirme a limpeza dos dados temporários.")
            queue = self.queue.clear(
                include_uncertain=include_uncertain,
                confirm_uncertain=confirm_uncertain,
            )
            for name in ("groups.json", "discovery.json"):
                self.repository.set(name, copy.deepcopy(LocalRepository.DEFAULTS[name]))
            draft = self.repository.get("draft.json")
            draft["selected_group_urls"] = []
            self.repository.set("draft.json", draft)
            return {
                "ok": True, "queue": queue,
                "settings": self._get_settings(),
                "cookies": cookie_summary(self.repository.get("cookies.json").get("cookies", [])),
                "draft": copy_draft(draft),
            }
        except Exception as exc:
            return self._error(exc)

    def get_queue(self, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return {"ok": True, "queue": self._queue_snapshot(filters)}
        except Exception as exc:
            return self._error(exc)

    def export_report(self):
        try:
            filename = "macro-div-relatorio-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
            destination = self._save_file_path(filename)
            if destination is None:
                return {"ok": False, "error": "Exportação cancelada.", "erro": "Exportação cancelada.", "cancelled": True}
            target = self.queue.write_report(destination)
            if not Path(target).is_file():
                raise IOError("O relatório foi processado, mas o arquivo salvo não foi encontrado.")
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            return self._error(RuntimeError(f"Não foi possível exportar o relatório: {exc}"))

    # ----- cookies ----------------------------------------------------
    def _cookies_from_payload(self, raw: Any) -> list[dict[str, Any]]:
        if isinstance(raw, str):
            raw = json.loads(raw)
        return normalize_cookies(raw, allow_duplicates=True)

    def save_cookies(self, raw: Any) -> dict[str, Any]:
        try:
            cookies = self._cookies_from_payload(raw)
            self.repository.set("cookies.json", {"schema": 1, "cookies": cookies, "updated_at": utc_now()})
            return {"ok": True, "saved": True, "applied": False, "summary": cookie_summary(cookies)}
        except Exception as exc:
            return self._error(exc)

    def apply_cookies(self, raw: Any) -> dict[str, Any]:
        try:
            cookies = self._cookies_from_payload(raw)
            self.repository.set("cookies.json", {"schema": 1, "cookies": cookies, "updated_at": utc_now()})
            if self.browser is None or not self.browser.status().get("connected"):
                return {"ok": True, "saved": True, "applied": False, "reason": "browser_not_connected", "summary": cookie_summary(cookies), "reload_recommended": True}
            count = self.browser.apply_cookies(playwright_cookies(cookies))
            return {"ok": True, "saved": True, "applied": True, "count": count, "summary": cookie_summary(cookies), "reload_recommended": True}
        except Exception as exc:
            return self._error(exc)

    def get_cookies(self) -> dict[str, Any]:
        cookies = self.repository.get("cookies.json").get("cookies", [])
        # The table and summary need metadata only. Never send session values
        # to the webview merely to render a read-only cookie list.
        return {"ok": True, "cookies": cookie_metadata(cookies), "summary": cookie_summary(cookies)}

    # ----- logs -------------------------------------------------------
    def get_log_entries(self, limit: int = 100, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return {
                "ok": True, "items": self.logs.read_jsonl(limit, filters=filters),
                "txt": str(self.logs.txt_path), "jsonl": str(self.logs.jsonl_path),
            }
        except Exception as exc:
            return self._error(exc)

    def open_log_folder(self) -> dict[str, Any]:
        try:
            self.logs.open_folder()
            return {"ok": True, "path": str(self.logs.directory)}
        except Exception as exc:
            return self._error(exc)

    # ----- license (MCR-, local-first; no payment inside the app) ----------
    def _license_status(self) -> dict[str, Any]:
        try:
            return self.license.status()
        except Exception as exc:
            return {"valid": False, "status": "invalida", "reason": "license_read_error",
                    "error": str(exc), "produto": "macrodiv", "path": ""}

    def _require_license(self) -> None:
        info = self._license_status()
        if not info.get("valid"):
            raise RuntimeError(
                "Ative uma licença MCR- válida antes de iniciar publicações "
                f"({info.get('reason') or info.get('status') or 'licença inválida'})."
            )

    def get_license_status(self) -> dict[str, Any]:
        try:
            info = self._license_status()
            info.setdefault("ok", True)
            info["path"] = self.license.last_diagnostic_path()
            info["license_only"] = bool(self._license_only_window)
            return info
        except Exception as exc:
            return self._error(exc)

    def activate_license(self, key: str) -> dict[str, Any]:
        try:
            result = self.license.activate(key)
            try:
                self.logs.record(
                    "license", "ativacao", reason="license_" + str(result.get("status") or ""),
                    produto=result.get("produto"), plan_code=result.get("plan_code"),
                    path=self.license.last_diagnostic_path(),
                    ok=bool(result.get("valid")),
                    detail=result.get("reason") or result.get("online_status"),
                    online_error=result.get("online_error"),
                )
            except Exception:
                pass
            result["path"] = self.license.last_diagnostic_path()
            return result
        except Exception as exc:
            return self._error(exc)

    def diagnose_license(self) -> dict[str, Any]:
        """Re-run the online check and return the raw RPC request/response."""
        try:
            return self.license.validate_current()
        except Exception as exc:
            return self._error(exc)

    def refresh_license(self) -> dict[str, Any]:
        try:
            info = self.license.refresh()
            info.setdefault("ok", True)
            info["path"] = self.license.last_diagnostic_path()
            return info
        except Exception as exc:
            return self._error(exc)

    def set_license_only_window(self, value: bool = True) -> dict[str, Any]:
        """Mark that the only open window is the standalone activador."""
        self._license_only_window = bool(value)
        return {"ok": True, "license_only": self._license_only_window}

    def clear_license(self) -> dict[str, Any]:
        """Remove the local license file so another key can be tested."""
        try:
            removed = self.license.delete_local()
            info = self._license_status()
            info.update({"ok": True, "removed": removed, "path": self.license.last_diagnostic_path()})
            return info
        except Exception as exc:
            return self._error(exc)

    def close(self) -> None:
        try:
            self.stop_marketplace_flow()
            self.queue.stop()
            self.groups.stop()
            # Do not leave a worker writing into a data directory while the
            # application is being closed. Browser operations are bounded by
            # their own timeouts; these joins are only a graceful shutdown aid.
            self.queue.join(timeout=5)
            self.groups.join(timeout=5)
            with self._marketplace_lock:
                marketplace_thread = self._marketplace_thread
            if marketplace_thread and marketplace_thread.is_alive() and marketplace_thread is not threading.current_thread():
                marketplace_thread.join(timeout=5)
        finally:
            if self.browser is not None:
                self.browser.close()


def copy_operation(value: dict[str, Any]) -> dict[str, Any]:
    # Operation results contain only JSON-compatible browser status data.
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def copy_draft(value: dict[str, Any]) -> dict[str, Any]:
    # Media paths are deliberately not sent to the JavaScript webview.
    result = json.loads(json.dumps(value, ensure_ascii=False, default=str))
    for variation in result.get("variations") or []:
        for key in ("photos", "media"):
            references = variation.get(key) or []
            if isinstance(references, list):
                for photo in references:
                    if isinstance(photo, dict):
                        photo.pop("path", None)
        if isinstance(variation.get("video"), dict):
            variation["video"].pop("path", None)
    # Marketplace drafts use a separate item schema. Keep the same no-absolute-
    # path boundary when they are returned to the webview.
    for item in result.get("items") or []:
        if not isinstance(item, dict):
            continue
        for key in ("fotos", "photos", "media"):
            references = item.get(key) or []
            if isinstance(references, list):
                for photo in references:
                    if isinstance(photo, dict):
                        photo.pop("path", None)
    return result
