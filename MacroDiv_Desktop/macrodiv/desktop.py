"""pywebview API facade. All methods execute locally in the desktop process."""
from __future__ import annotations

import json
import os
import random
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .automation import Publisher
from .browser import BrowserService
from .cookies import cookie_summary, normalize_cookies, playwright_cookies
from .groups import GroupManager, filter_groups
from .logs import LogManager
from .media import MediaManager
from .queue import QueueManager
from .storage import AppPaths, LocalRepository
from .urls import group_url, normalize_mode, variation_index
from .variations import validate_variations


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class DesktopAPI:
    def __init__(self, data_dir: str | os.PathLike[str] | None = None, asset_dir: str | os.PathLike[str] | None = None):
        self.paths = AppPaths(data_dir)
        self._asset_dir = Path(asset_dir) if asset_dir else Path(__file__).resolve().parent.parent
        self.repository = LocalRepository(self.paths)
        self.logs = LogManager(self.paths.logs_dir)
        self.media = MediaManager(self.paths)
        self.publisher = Publisher(self.logs, self.media)
        self.browser: BrowserService | None = None
        self._browser_lock = threading.RLock()
        self.queue = QueueManager(self.repository, self.publisher, browser=None, log_manager=self.logs)
        self.groups = GroupManager(self.repository, browser=None)
        # pywebview recursively introspects public js_api attributes. Keep only
        # the explicit DesktopAPI methods exposed; never traverse Path or the
        # internal browser/queue/repository object graphs.
        for manager in (self.paths, self.repository, self.logs, self.media, self.publisher, self.queue, self.groups):
            manager._serializable = False
        self._browser_operation: dict[str, Any] = {"running": False, "message": "Não conectado", "error": None}
        self._operation_thread: threading.Thread | None = None

    def _ensure_browser(self) -> BrowserService:
        with self._browser_lock:
            if self.browser is None:
                self.browser = BrowserService()
                self.browser._serializable = False
                self.queue.browser = self.browser
                self.groups.browser = self.browser
            return self.browser

    def _error(self, exc: BaseException) -> dict[str, Any]:
        return {"ok": False, "error": str(exc), "erro": str(exc)}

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
            self._browser_operation = {"running": True, "message": "Conectando ao Chromium…", "error": None}
            self._operation_thread = threading.Thread(target=self._connect_worker, args=(dict(config or {}),), name="macrodiv-connect", daemon=True)
            self._operation_thread.start()
            return {"ok": True, "status": copy_operation(self._browser_operation)}

    def _connect_worker(self, config: dict[str, Any]) -> None:
        try:
            browser = self._ensure_browser()
            result = browser.connect(config)
            with self._browser_lock:
                self._browser_operation = {"running": False, "message": "Chromium conectado.", "error": None, "result": result}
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
            "ok": True, "draft": draft, "settings": self.repository.get("settings.json"),
            "groups": groups, "discovery": discovery, "queue": self.queue.get_state(),
            "group_scan": self.groups.get_state(), "browser": self.browser_status(),
            "cookies": cookie_summary(cookies), "log_paths": {
                "jsonl": str(self.logs.jsonl_path), "txt": str(self.logs.txt_path), "folder": str(self.logs.directory),
            },
        }

    def save_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        try:
            current = self.repository.get("settings.json")
            low, high = QueueManager._validate_delay(settings.get("delay_min", current["delay_min"]), settings.get("delay_max", current["delay_max"]))
            allowed = {"delay_min": low, "delay_max": high, "include_media": bool(settings.get("include_media", current["include_media"])), "background": bool(settings.get("background", current["background"]))}
            for key in ("cdp_url", "profile_dir", "chrome_path"):
                if key in settings:
                    allowed[key] = str(settings[key])
            if "cdp_port" in settings:
                allowed["cdp_port"] = int(settings["cdp_port"])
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
    def start_group_collection(self, target: str = "mine", query: str = "", limit: Any = 0) -> dict[str, Any]:
        try:
            browser = self._ensure_browser()
            if not browser.status().get("connected"):
                raise RuntimeError("Conecte ou inicie o Chromium antes de buscar grupos.")
            state = self.groups.start_collection(target, query, limit)
            return {"ok": True, "state": state}
        except Exception as exc:
            return self._error(exc)

    def start_group_type_inspection(self, urls: list[dict[str, Any] | str] | None = None) -> dict[str, Any]:
        try:
            browser = self._ensure_browser()
            if not browser.status().get("connected"):
                raise RuntimeError("Conecte ou inicie o Chromium antes de verificar grupos.")
            selected = None if urls is None else [item.get("url") if isinstance(item, dict) else item for item in urls]
            state = self.groups.start_type_inspection(selected)
            return {"ok": True, "state": state}
        except Exception as exc:
            return self._error(exc)

    def stop_group_collection(self) -> dict[str, Any]:
        return {"ok": True, "state": self.groups.stop()}

    def filter_groups(self, items: list[dict[str, Any]], **criteria) -> dict[str, Any]:
        try:
            return {"ok": True, "items": filter_groups(items, **criteria)}
        except Exception as exc:
            return self._error(exc)

    # ----- queue ------------------------------------------------------
    def enqueue(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            entries = payload.get("entries")
            if entries is None:
                urls = payload.get("group_urls") or self.repository.get("draft.json").get("selected_group_urls", [])
                variations = payload.get("variations") or self.repository.get("draft.json").get("variations") or []
                if not variations:
                    variations = [{"id": "draft", "text": payload.get("message", ""), "photos": payload.get("photos", []), "video": payload.get("video")}]
                mode = normalize_mode(payload.get("mode", "common"))
                if mode == "marketplace":
                    variations = [variation for variation in variations if variation.get("photos")]
                if not variations:
                    raise ValueError("Adicione pelo menos uma mensagem com conteúdo.")
                entries = []
                previous = -1
                for url in urls:
                    index = variation_index(len(variations), previous, random.random())
                    variation = variations[index]
                    previous = index
                    entries.append({
                        "group_url": url, "mode": mode,
                        "message": variation.get("text", ""), "photos": variation.get("photos", []),
                        "video": variation.get("video"), "listing": payload.get("listing", {}),
                    })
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
            state = self.queue.start()
            return {"ok": True, "queue": state}
        except Exception as exc:
            return self._error(exc)

    def stop_queue(self) -> dict[str, Any]:
        return {"ok": True, "queue": self.queue.stop()}

    def get_queue(self) -> dict[str, Any]:
        return {"ok": True, "queue": self.queue.get_state()}

    def export_report(self):
        try:
            import webview
            window = webview.windows[0]
            filename = "macro-div-relatorio-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json"
            paths = window.create_file_dialog(webview.file_dialog.SAVE_FILE, save_filename=filename)
            if not paths:
                return {"ok": False, "error": "Exportação cancelada."}
            target = self.queue.write_report(paths[0])
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            return self._error(exc)

    # ----- cookies ----------------------------------------------------
    def _cookies_from_payload(self, raw: Any) -> list[dict[str, Any]]:
        if isinstance(raw, str):
            raw = json.loads(raw)
        return normalize_cookies(raw)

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
        return {"ok": True, "cookies": cookies, "summary": cookie_summary(cookies)}

    # ----- logs -------------------------------------------------------
    def get_log_entries(self, limit: int = 100) -> dict[str, Any]:
        return {"ok": True, "items": self.logs.read_jsonl(limit), "txt": str(self.logs.txt_path), "jsonl": str(self.logs.jsonl_path)}

    def download_log(self, format_name: str = "txt"):
        try:
            if format_name not in {"txt", "jsonl"}:
                raise ValueError("Formato inválido.")
            import webview
            window = webview.windows[0]
            filename = "macro-div-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "." + format_name
            paths = window.create_file_dialog(webview.file_dialog.SAVE_FILE, save_filename=filename)
            if not paths:
                return {"ok": False, "error": "Download cancelado."}
            target = self.logs.export(format_name, paths[0])
            return {"ok": True, "path": str(target)}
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
        for photo in variation.get("photos", []):
            photo.pop("path", None)
        if isinstance(variation.get("video"), dict):
            variation["video"].pop("path", None)
    return result
