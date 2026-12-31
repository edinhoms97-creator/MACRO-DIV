"""pywebview API facade. All methods execute locally in the desktop process."""
from __future__ import annotations

import copy
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .automation import Publisher
from .browser import BrowserService
from .cookies import cookie_metadata, cookie_summary, normalize_cookies, playwright_cookies
from .groups import GroupManager, filter_groups, normalize_group_criteria
from .logs import LogManager
from .media import MediaManager
from .presets import build_message_bundle, parse_message_bundle, unique_id
from .preview import attachment_preview, link_thumbnail
from .queue import QueueManager, build_queue_entries
from .storage import AppPaths, DEFAULT_CHROME_PATH, DEFAULT_PROFILE_DIR, LocalRepository
from .urls import group_url, normalize_mode, text_key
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
        self.media = MediaManager(self.paths)
        self.publisher = Publisher(self.logs, self.media)
        self.browser: BrowserService | None = None
        self._browser_lock = threading.RLock()
        self.queue = QueueManager(self.repository, self.publisher, browser=None, log_manager=self.logs, recover=not self._startup_deferred)
        self.groups = GroupManager(self.repository, browser=None)
        # pywebview recursively introspects public js_api attributes. Keep only
        # the explicit DesktopAPI methods exposed; never traverse Path or the
        # internal browser/queue/repository object graphs.
        for manager in (self.paths, self.repository, self.logs, self.media, self.publisher, self.queue, self.groups):
            manager._serializable = False
        self._browser_operation: dict[str, Any] = {"running": False, "message": "Não conectado", "error": None}
        self._operation_thread: threading.Thread | None = None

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
            self.queue.recover_interrupted()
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
            }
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
        paths = window.create_file_dialog(webview.file_dialog.SAVE_FILE, save_filename=filename)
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
            "group_scan": self.groups.get_state(), "browser": self.browser_status(),
            "cookies": cookie_summary(cookies), "log_paths": {
                "jsonl": str(self.logs.jsonl_path), "txt": str(self.logs.txt_path), "folder": str(self.logs.directory),
            },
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
        try:
            mode = normalize_mode(payload.get("mode", "common"))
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
            return {"ok": True, "draft": copy_draft(draft)}
        except Exception as exc:
            return self._error(exc)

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
            paths = window.create_file_dialog(webview.file_dialog.OPEN, allow_multiple=False)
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
    def enqueue(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            entries = payload.get("entries")
            if entries is None:
                draft = self.repository.get("draft.json")
                entries = build_queue_entries(
                    payload,
                    default_urls=draft.get("selected_group_urls", []),
                    default_variations=draft.get("variations", []),
                )
            state = self.queue.enqueue(
                entries, payload.get("delay_min", 45), payload.get("delay_max", 105),
                replace=bool(payload.get("replace", False)),
            )
            return {"ok": True, "queue": state}
        except Exception as exc:
            return self._error(exc)

    def start_queue(self) -> dict[str, Any]:
        try:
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
            paths = window.create_file_dialog(webview.file_dialog.SAVE_FILE, save_filename=filename)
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

    def close(self) -> None:
        try:
            self.queue.stop()
            self.groups.stop()
            # Do not leave a worker writing into a data directory while the
            # application is being closed. Browser operations are bounded by
            # their own timeouts; these joins are only a graceful shutdown aid.
            self.queue.join(timeout=5)
            self.groups.join(timeout=5)
        finally:
            if self.browser is not None:
                self.browser.close()


def copy_operation(value: dict[str, Any]) -> dict[str, Any]:
    # Operation results contain only JSON-compatible browser status data.
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def copy_draft(value: dict[str, Any]) -> dict[str, Any]:
    # Media paths are deliberately not sent to the JavaScript webview.
    result = json.loads(json.dumps(value, ensure_ascii=False, default=str))
    for variation in result.get("variations", []):
        for key in ("photos", "media"):
            references = variation.get(key) or []
            if isinstance(references, list):
                for photo in references:
                    if isinstance(photo, dict):
                        photo.pop("path", None)
        if isinstance(variation.get("video"), dict):
            variation["video"].pop("path", None)
    return result
