"""Read-only group collection in the authenticated Playwright session."""
from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .urls import group_url, normalize_text


class GroupManager:
    def __init__(self, repository, browser, runtime_dir: str | Path | None = None):
        self.repository = repository
        self.browser = browser
        self.runtime_dir = Path(runtime_dir) if runtime_dir else Path(__file__).resolve().parent / "page"
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {"running": False, "target": None, "message": "Pronto", "items": [], "error": None}
        self._runtime_cache: dict[str, str] = {}

    def _runtime(self, name: str) -> str:
        if name not in self._runtime_cache:
            self._runtime_cache[name] = (self.runtime_dir / name).read_text(encoding="utf-8")
        return self._runtime_cache[name]

    def _inject(self, page, name: str, global_name: str) -> None:
        try:
            if page.evaluate(f"!!globalThis.{global_name}"):
                return
        except Exception:
            pass
        source = self._runtime(name)
        try:
            page.add_script_tag(content=source)
        except Exception:
            page.evaluate(source)

    def start_collection(self, target: str = "mine", query: str = "", limit: Any = 0) -> dict[str, Any]:
        if target not in {"mine", "discovery"}:
            raise ValueError("Destino de coleta inválido.")
        query = str(query or "").strip()
        if target == "discovery" and not query:
            raise ValueError("Informe uma palavra para buscar grupos.")
        try:
            limit = int(limit or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("A quantidade deve ser um inteiro ou vazia.") from exc
        if limit < 0:
            raise ValueError("A quantidade não pode ser negativa.")
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Uma leitura de grupos já está em andamento.")
            self._stop_event.clear()
            file_name = "groups.json" if target == "mine" else "discovery.json"
            previous = self.repository.get(file_name).get("items", []) if target == "mine" else []
            self._state = {
                "running": True, "target": target, "query": query, "limit": limit,
                "message": "Abrindo a sessão controlada do Facebook…", "items": copy.deepcopy(previous),
                "error": None, "added": 0,
            }
            self._thread = threading.Thread(target=self._run_collection, args=(target, query, limit, previous, file_name), name="macrodiv-groups", daemon=True)
            self._thread.start()
            return copy.deepcopy(self._state)

    def _run_collection(self, target: str, query: str, limit: int, previous: list[dict[str, Any]], file_name: str) -> None:
        try:
            result = self.browser.call(lambda service: self._collect(service, target, query, limit, previous, file_name))
            with self._lock:
                self._state.update({"running": False, "message": result.get("message") or "Leitura concluída.", "items": result.get("items", self._state.get("items", [])), "error": None})
        except Exception as exc:
            with self._lock:
                self._state.update({"running": False, "message": "A leitura parou; os resultados parciais foram preservados.", "error": str(exc)})

    def _collect(self, service, target: str, query: str, limit: int, previous: list[dict[str, Any]], file_name: str) -> dict[str, Any]:
        if target == "mine":
            url = "https://www.facebook.com/groups/your_groups/"
            prefix = "https://www.facebook.com/groups/your_groups"
        else:
            url = "https://www.facebook.com/search/groups/?q=" + quote(query)
            prefix = "https://www.facebook.com/search/groups/"
        page = service.tool_page("group-collection", url, prefix=prefix)
        if page.url != url:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        self._inject(page, "collector_runtime.js", "MacroDivCollector")
        items = copy.deepcopy(previous)
        stable = 0
        max_steps = 45
        for step in range(max_steps):
            if self._stop_event.is_set():
                break
            result = page.evaluate("""args => globalThis.MacroDivCollector.collectGroupsStep(args.previous, args.options)""", {
                "previous": items, "options": {"limit": limit, "delay": 700, "scroll": True},
            })
            items = copy.deepcopy(result.get("groups") or [])
            self._save_items(file_name, items)
            with self._lock:
                self._state["items"] = copy.deepcopy(items)
                self._state["message"] = f"Lendo resultados: {len(items)} grupo(s) preservado(s)."
                self._state["added"] = int(result.get("added") or 0)
            if result.get("limitReached"):
                break
            stable = stable + 1 if not result.get("added") else 0
            if stable >= 5 or self._stop_event.is_set():
                break
        message = "Leitura interrompida; resultados parciais salvos." if self._stop_event.is_set() else f"Leitura concluída: {len(items)} grupo(s)."
        return {"items": items, "message": message}

    def _save_items(self, file_name: str, items: list[dict[str, Any]]) -> None:
        from datetime import datetime, timezone
        self.repository.set(file_name, {"items": copy.deepcopy(items), "updated_at": datetime.now(timezone.utc).isoformat()})

    def start_type_inspection(self, urls: list[dict[str, Any] | str] | None = None) -> dict[str, Any]:
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a leitura atual terminar.")
            stored = self.repository.get("groups.json").get("items", [])
            selected = [group_url(item.get("url") if isinstance(item, dict) else item) for item in (urls if urls is not None else stored)]
            selected = list(dict.fromkeys(url for url in selected if url))
            if not selected:
                raise ValueError("Não há grupos para verificar.")
            self._stop_event.clear()
            self._state = {"running": True, "target": "types", "message": "Verificando os tipos visíveis…", "items": copy.deepcopy(stored), "error": None}
            self._thread = threading.Thread(target=self._run_type_inspection, args=(selected,), name="macrodiv-group-types", daemon=True)
            self._thread.start()
            return copy.deepcopy(self._state)

    def _run_type_inspection(self, urls: list[str]) -> None:
        try:
            result = self.browser.call(lambda service: self._inspect_types(service, urls))
            with self._lock:
                self._state.update({"running": False, "message": result.get("message", "Tipos verificados."), "items": result.get("items", self._state.get("items", [])), "error": None})
        except Exception as exc:
            with self._lock:
                self._state.update({"running": False, "message": "A verificação de tipos parou.", "error": str(exc)})

    def _inspect_types(self, service, urls: list[str]) -> dict[str, Any]:
        items = copy.deepcopy(self.repository.get("groups.json").get("items", []))
        by_url = {item.get("url"): item for item in items}
        for index, url in enumerate(urls):
            if self._stop_event.is_set():
                break
            page = service.tool_page("group-type", url, prefix=f"https://www.facebook.com/groups/{url.rstrip('/').split('/')[-1]}")
            if page.url != url:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
            self._inject(page, "group_type.js", "MacroDivGroupType")
            try:
                outcome = page.evaluate("url => globalThis.MacroDivGroupType.inspectGroupType(url)", url)
            except Exception as exc:
                outcome = {"type": "unknown", "reason": str(exc), "signals": [], "checkedAt": None, "url": url}
            current = by_url.get(url, {"url": url, "name": f"Grupo {url.rstrip('/').split('/')[-1]}"})
            current.update({
                "type": outcome.get("type", "unknown"), "type_reason": outcome.get("reason"),
                "members": outcome.get("members"), "memberLabel": outcome.get("memberLabel"),
                "postableNow": outcome.get("postableNow"), "type_checked_at": outcome.get("checkedAt"),
            })
            by_url[url] = current
            items = list(by_url.values())
            self._save_items("groups.json", items)
            with self._lock:
                self._state["items"] = copy.deepcopy(items)
                self._state["message"] = f"Verificando {index + 1} de {len(urls)}…"
        return {"items": items, "message": "Verificação de tipos concluída; resultados parciais salvos."}

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            self._state["message"] = "Parada solicitada; os resultados já lidos serão preservados."
            return copy.deepcopy(self._state)

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            state = copy.deepcopy(self._state)
        state["working"] = bool(self._thread and self._thread.is_alive())
        return state

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)


def filter_groups(
    items: list[dict[str, Any]], keyword: str = "", match: str = "all",
    min_members: Any = None, postable_only: bool = False, type_filter: str = "all",
    sort: str = "relevance",
) -> list[dict[str, Any]]:
    terms = [normalize_text(term) for term in str(keyword or "").split(",") if normalize_text(term)]
    try:
        minimum = int(min_members) if min_members not in (None, "") else None
    except (TypeError, ValueError) as exc:
        raise ValueError("O número mínimo de membros é inválido.") from exc
    result = []
    for item in items:
        name = normalize_text(item.get("name"))
        if terms and ((match == "any" and not any(term in name for term in terms)) or (match != "any" and not all(term in name for term in terms))):
            continue
        members = item.get("members")
        if minimum is not None and (not isinstance(members, (int, float)) or members < minimum):
            continue
        if postable_only and item.get("postableNow") is not True:
            continue
        if type_filter != "all" and item.get("type", "unknown") != type_filter:
            continue
        result.append(item)
    if sort == "members":
        result.sort(key=lambda item: item.get("members") if isinstance(item.get("members"), (int, float)) else -1, reverse=True)
    elif sort == "name":
        result.sort(key=lambda item: normalize_text(item.get("name")))
    return result
