"""Read-only group collection in the authenticated Playwright session."""
from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any
from .urls import group_search_fallback_urls, group_search_url, group_url, normalize_text


DEFAULT_GROUP_CRITERIA = {
    "keyword": "", "match": "all", "min_members": None,
    "postable_only": False, "postable_filter": "all", "type_filter": "all", "sort": "relevance",
    "privacy_filter": "all",
}


def _criteria_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "sim"}
    return bool(value)


def normalize_group_criteria(criteria: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    """Return one JSON-safe criteria contract for Python and the scan runtime.

    ``relevance`` is deliberately an order, not a score: it preserves the
    collection/DOM order. Unknown metadata is handled by the scan as pending;
    :func:`filter_groups` remains the strict final projection.
    """
    if criteria is None:
        raw: dict[str, Any] = {}
    elif isinstance(criteria, dict):
        raw = dict(criteria)
    else:
        raise ValueError("Os filtros de grupos devem ser um objeto.")
    raw.update(overrides)
    aliases = {
        "query": "keyword", "minMembers": "min_members",
        "postableOnly": "postable_only", "postableFilter": "postable_filter",
        "type": "type_filter", "privacy": "privacy_filter",
    }
    for source, destination in aliases.items():
        if source in raw and destination not in raw:
            raw[destination] = raw[source]
    normalized = {
        "keyword": str(raw.get("keyword", "") or ""),
        "match": str(raw.get("match", "all") or "all"),
        "min_members": raw.get("min_members"),
        "postable_only": _criteria_bool(raw.get("postable_only", False)),
        "postable_filter": "all",
        "type_filter": str(raw.get("type_filter", "all") or "all"),
        "sort": str(raw.get("sort", "relevance") or "relevance"),
        "privacy_filter": raw.get("privacy_filter", "all") or "all",
    }
    if "postable_filter" in raw:
        # The tri-state is authoritative when supplied by the attached UI.
        # This prevents a stale legacy boolean from contradicting the select.
        postable_value = raw.get("postable_filter")
        postable_key = normalize_text("all" if postable_value in (None, "") else postable_value)
        postable = {
            "all": "all", "todos": "all", "yes": "yes", "true": "yes", "sim": "yes",
            "no": "no", "false": "no", "nao": "no",
        }.get(postable_key)
        if postable is None:
            raise ValueError("O filtro de postabilidade é inválido.")
        normalized["postable_filter"] = postable
        normalized["postable_only"] = postable == "yes"
    elif normalized["postable_only"]:
        normalized["postable_filter"] = "yes"
    if normalized["min_members"] in (None, ""):
        normalized["min_members"] = None
    else:
        try:
            normalized["min_members"] = int(normalized["min_members"])
        except (TypeError, ValueError) as exc:
            raise ValueError("O número mínimo de membros é inválido.") from exc
    if normalized["sort"] not in {"relevance", "members", "name"}:
        raise ValueError("A ordenação de grupos é inválida.")
    type_aliases = {"vendas": "sale", "comum": "normal", "comuns": "normal", "discussao": "discussion"}
    normalized["type_filter"] = type_aliases.get(normalized["type_filter"], normalized["type_filter"])
    privacy_aliases = {
        "all": "all", "todos": "all", "public": "public", "publico": "public", "aberto": "public", "aberta": "public", "open": "public",
        "private": "private", "privado": "private", "fechado": "private", "fechada": "private", "closed": "private",
        "unknown": "unknown", "nao informado": "unknown",
    }
    privacy_key = normalize_text(normalized["privacy_filter"])
    normalized["privacy_filter"] = privacy_aliases.get(privacy_key, normalized["privacy_filter"])
    # Reuse the public filter's validation so the two entry points cannot
    # silently disagree about match/type/privacy/minimum values.
    filter_groups([], **normalized)
    return normalized


class GroupFilter:
    """Reusable domain filter; no DOM or UI object is stored here."""

    def __init__(self, criteria: dict[str, Any] | None = None, **overrides: Any):
        self.criteria = normalize_group_criteria(criteria, **overrides)

    def apply(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return filter_groups(items, **self.criteria)


class GroupManager:
    def __init__(self, repository, browser, runtime_dir: str | Path | None = None):
        self.repository = repository
        self.browser = browser
        self.runtime_dir = Path(runtime_dir) if runtime_dir else Path(__file__).resolve().parent / "page"
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active_criteria = normalize_group_criteria()
        self._state: dict[str, Any] = {
            "running": False, "target": None, "message": "Pronto",
            "items": [], "all_items": [], "filters": copy.deepcopy(self._active_criteria),
            "error": None,
        }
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

    def start_collection(
        self, target: str = "mine", query: str = "", limit: Any = 0,
        filters: dict[str, Any] | None = None, criteria: dict[str, Any] | None = None,
        filter_criteria: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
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
        supplied: dict[str, Any] = {}
        for value in (filters, criteria, filter_criteria):
            if value is not None:
                if not isinstance(value, dict):
                    raise ValueError("Os filtros de grupos devem ser um objeto.")
                supplied.update(value)
        active_criteria = normalize_group_criteria(supplied)
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Uma leitura de grupos já está em andamento.")
            self._stop_event.clear()
            file_name = "groups.json" if target == "mine" else "discovery.json"
            # Existing library rows are retained as raw data.  New scan
            # candidates are filtered before they enter that library; the
            # visible projection is recomputed on every snapshot.
            previous = self.repository.get(file_name).get("items", [])
            visible = filter_groups(previous, **active_criteria)
            self._active_criteria = active_criteria
            self._state = {
                "running": True, "target": target, "query": query, "limit": limit,
                "message": "Abrindo a sessão controlada do Facebook…",
                "items": copy.deepcopy(visible), "all_items": copy.deepcopy(previous),
                "filters": copy.deepcopy(active_criteria), "error": None, "added": 0,
            }
            self._thread = threading.Thread(
                target=self._run_collection,
                args=(target, query, limit, previous, file_name, active_criteria),
                name="macrodiv-groups", daemon=True,
            )
            self._thread.start()
            return copy.deepcopy(self._state)

    def _run_collection(
        self, target: str, query: str, limit: int, previous: list[dict[str, Any]],
        file_name: str, criteria: dict[str, Any],
    ) -> None:
        try:
            result = self.browser.call(
                lambda service: self._collect(service, target, query, limit, previous, file_name, criteria)
            )
            with self._lock:
                self._state.update({
                    "running": False, "message": result.get("message") or "Leitura concluída.",
                    "items": result.get("items", self._state.get("items", [])),
                    "all_items": result.get("library_items", self._state.get("all_items", [])),
                    "filters": copy.deepcopy(criteria), "error": None,
                })
        except Exception as exc:
            with self._lock:
                self._state.update({"running": False, "message": "A leitura parou; os resultados parciais foram preservados.", "error": str(exc)})

    def _collect(
        self, service, target: str, query: str, limit: int,
        previous: list[dict[str, Any]], file_name: str,
        criteria: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        criteria = self._active_criteria if criteria is None else normalize_group_criteria(criteria)
        if target == "mine":
            # joins is the route used by the current Facebook extension; keep
            # your_groups as a fallback for accounts using the older route.
            url = "https://www.facebook.com/groups/joins/"
            fallbacks = ["https://www.facebook.com/groups/your_groups/"]
            prefix = "https://www.facebook.com/groups/"
        else:
            url = group_search_url(query)
            fallbacks = group_search_fallback_urls(query)[1:]
            prefix = "https://www.facebook.com/search/groups"
        page = service.tool_page(
            "group-collection", url, prefix=prefix, fallback_urls=fallbacks,
            readiness="collection",
        )
        self._inject(page, "collector_runtime.js", "MacroDivCollector")
        # ``library_items`` is the non-destructive raw library.  ``items`` is
        # always the strict filtered projection returned to the UI.
        library_items = copy.deepcopy(previous)
        visible_items = filter_groups(library_items, **criteria)
        stable = 0
        max_steps = 45
        result: dict[str, Any] = {}
        for _step in range(max_steps):
            if self._stop_event.is_set():
                break
            result = page.evaluate("""args => globalThis.MacroDivCollector.collectGroupsStep(args.previous, args.options)""", {
                "previous": library_items,
                "options": {"limit": limit, "delay": 700, "scroll": True, "filters": criteria},
            })
            raw_result = result.get("libraryItems")
            if not isinstance(raw_result, list):
                # Compatibility with lightweight harnesses/older runtimes that
                # return only the consolidated groups array.
                raw_result = result.get("groups") or []
            library_items = copy.deepcopy(raw_result)
            # Python is the canonical authority even if a DOM runtime returns
            # an unexpected row.  This happens before each consolidation/save.
            visible_items = filter_groups(library_items, **criteria)
            self._save_items(file_name, library_items)
            with self._lock:
                self._state["items"] = copy.deepcopy(visible_items)
                self._state["all_items"] = copy.deepcopy(library_items)
                self._state["filters"] = copy.deepcopy(criteria)
                self._state["message"] = f"Lendo resultados: {len(visible_items)} grupo(s) preservado(s)."
                self._state["added"] = int(result.get("added") or 0)
            if result.get("limitReached") or result.get("stopped"):
                break
            stable = stable + 1 if not result.get("added") else 0
            if stable >= 5 or self._stop_event.is_set():
                break
        interrupted = self._stop_event.is_set() or bool(result.get("stopped"))
        message = "Leitura interrompida; resultados parciais salvos." if interrupted else f"Leitura concluída: {len(visible_items)} grupo(s)."
        return {
            "items": visible_items, "library_items": library_items,
            "filters": copy.deepcopy(criteria), "message": message,
        }

    def _save_items(self, file_name: str, items: list[dict[str, Any]]) -> None:
        from datetime import datetime, timezone
        self.repository.set(file_name, {"items": copy.deepcopy(items), "updated_at": datetime.now(timezone.utc).isoformat()})

    def start_type_inspection(
        self, urls: list[dict[str, Any] | str] | None = None,
        filters: dict[str, Any] | None = None, criteria: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a leitura atual terminar.")
            supplied: dict[str, Any] = {}
            for value in (filters, criteria):
                if value is not None:
                    if not isinstance(value, dict):
                        raise ValueError("Os filtros de grupos devem ser um objeto.")
                    supplied.update(value)
            active_criteria = normalize_group_criteria(supplied) if supplied else self._active_criteria
            stored = self.repository.get("groups.json").get("items", [])
            discovered = self.repository.get("discovery.json").get("items", [])
            library = stored + discovered
            source = library if urls is None else [
                item if isinstance(item, dict) else {"url": item} for item in urls
            ]
            selected = [group_url(item.get("url")) for item in source]
            selected = list(dict.fromkeys(url for url in selected if url))
            if not selected:
                raise ValueError("Não há grupos para verificar.")
            self._stop_event.clear()
            self._active_criteria = active_criteria
            all_items = copy.deepcopy(library)
            if urls is not None:
                known = {group_url(item.get("url")) for item in all_items}
                for item in source:
                    canonical = group_url(item.get("url"))
                    if canonical and canonical not in known:
                        all_items.append(item)
                        known.add(canonical)
            visible = filter_groups(all_items, **active_criteria)
            self._state = {
                "running": True, "target": "types", "message": "Verificando os tipos visíveis…",
                "items": copy.deepcopy(visible), "all_items": copy.deepcopy(all_items),
                "filters": copy.deepcopy(active_criteria), "error": None,
            }
            self._thread = threading.Thread(
                target=self._run_type_inspection, args=(selected, active_criteria),
                name="macrodiv-group-types", daemon=True,
            )
            self._thread.start()
            return copy.deepcopy(self._state)

    def _run_type_inspection(self, urls: list[str], criteria: dict[str, Any] | None = None) -> None:
        try:
            result = self.browser.call(lambda service: self._inspect_types(service, urls, criteria))
            with self._lock:
                self._state.update({
                    "running": False, "message": result.get("message", "Tipos verificados."),
                    "items": result.get("items", self._state.get("items", [])),
                    "all_items": result.get("library_items", self._state.get("all_items", [])),
                    "filters": copy.deepcopy(result.get("filters") or criteria or self._active_criteria),
                    "error": None,
                })
        except Exception as exc:
            with self._lock:
                self._state.update({"running": False, "message": "A verificação de tipos parou.", "error": str(exc)})

    def _inspect_types(self, service, urls: list[str], criteria: dict[str, Any] | None = None) -> dict[str, Any]:
        criteria = self._active_criteria if criteria is None else normalize_group_criteria(criteria)
        groups_items = copy.deepcopy(self.repository.get("groups.json").get("items", []))
        discovery_items = copy.deepcopy(self.repository.get("discovery.json").get("items", []))
        # A URL can occur in both libraries. Keep both copies in sync, but
        # never turn a discovery-only result into a saved "my groups" item.
        locations: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for file_name, items in (("groups.json", groups_items), ("discovery.json", discovery_items)):
            for item in items:
                canonical = group_url(item.get("url"))
                if canonical:
                    locations.setdefault(canonical, []).append((file_name, item))
        # An explicitly selected URL is already represented by the current
        # target. Never silently move a discovery-only result into my groups.
        current_target = self._state.get("target")
        default_library = "discovery.json" if current_target == "discovery" else "groups.json"
        dirty: set[str] = set()
        interrupted = False
        for index, url in enumerate(urls):
            if self._stop_event.is_set():
                break
            page = service.tool_page(
                "group-type", url,
                prefix=f"https://www.facebook.com/groups/{url.rstrip('/').split('/')[-1]}",
                readiness="group",
            )
            self._inject(page, "group_type.js", "MacroDivGroupType")
            try:
                outcome = page.evaluate("url => globalThis.MacroDivGroupType.inspectGroupType(url)", url)
            except Exception as exc:
                outcome = {"type": "unknown", "reason": str(exc), "signals": [], "checkedAt": None, "url": url}
            if not isinstance(outcome, dict):
                outcome = {"type": "unknown", "reason": "A inspeção retornou um resultado inválido.", "checkedAt": None, "url": url}
            matches = locations.get(url) or []
            if not matches:
                current = {"url": url, "name": f"Grupo {url.rstrip('/').split('/')[-1]}"}
                if default_library == "discovery.json":
                    discovery_items.append(current)
                else:
                    groups_items.append(current)
                matches = [(default_library, current)]
                locations[url] = matches
            for file_name, current in matches:
                current.update({
                    "type": outcome.get("type", "unknown"), "type_reason": outcome.get("reason"),
                    "members": outcome.get("members"), "memberLabel": outcome.get("memberLabel"),
                    "postableNow": outcome.get("postableNow"), "privacy": outcome.get("privacy"),
                    "type_checked_at": outcome.get("checkedAt"),
                })
                dirty.add(file_name)
            for file_name in dirty:
                self._save_items(file_name, groups_items if file_name == "groups.json" else discovery_items)
            dirty.clear()
            items = groups_items + discovery_items
            visible_items = filter_groups(items, **criteria)
            with self._lock:
                self._state["items"] = copy.deepcopy(visible_items)
                self._state["all_items"] = copy.deepcopy(items)
                self._state["filters"] = copy.deepcopy(criteria)
                self._state["message"] = f"Verificando {index + 1} de {len(urls)}…"
            if outcome.get("stop"):
                interrupted = True
                break
        items = groups_items + discovery_items
        visible_items = filter_groups(items, **criteria)
        message = "Verificação interrompida; resultados parciais salvos." if interrupted else "Verificação de tipos concluída; resultados parciais salvos."
        return {
            "items": visible_items, "library_items": items,
            "filters": copy.deepcopy(criteria), "message": message,
        }

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            self._state["message"] = "Parada solicitada; os resultados já lidos serão preservados."
            return copy.deepcopy(self._state)

    def set_filters(self, criteria: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
        """Recompute the visible projection without rewriting saved library data."""
        with self._lock:
            active = normalize_group_criteria(criteria, **overrides) if criteria is not None or overrides else self._active_criteria
            # Reuse the same reactive library read as polling, then apply the
            # requested view.  This avoids filtering an older in-memory list.
            fresh = self.get_state()
            all_items = fresh.get("all_items", fresh.get("items", []))
            self._active_criteria = active
            self._state["all_items"] = copy.deepcopy(all_items)
            self._state["items"] = filter_groups(all_items, **active)
            self._state["filters"] = copy.deepcopy(active)
            state = copy.deepcopy(self._state)
            state["working"] = bool(self._thread and self._thread.is_alive())
            return state

    def get_state(self, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            state = copy.deepcopy(self._state)
            # Read the persisted libraries on every poll.  This covers a fresh
            # process, an inspection finished by another callback and ordinary
            # polling without relying on a stale in-memory filtered array.
            target = state.get("target")
            try:
                if target == "mine":
                    all_items = self.repository.get("groups.json").get("items", [])
                elif target == "discovery":
                    all_items = self.repository.get("discovery.json").get("items", [])
                else:
                    all_items = self.repository.get("groups.json").get("items", []) + self.repository.get("discovery.json").get("items", [])
            except (KeyError, FileNotFoundError):
                # Lightweight integration repositories may expose only the
                # library used by the current operation.  Real JSON/storage
                # errors are intentionally not swallowed.
                all_items = state.get("all_items", state.get("items", []))
            active = normalize_group_criteria(filters) if filters is not None else self._active_criteria
        state["all_items"] = copy.deepcopy(all_items)
        # This is a fresh projection on every poll/inspection, never a cached
        # filtered array copied from an earlier browser snapshot.
        state["items"] = filter_groups(all_items, **active)
        state["filters"] = copy.deepcopy(active)
        state["working"] = bool(self._thread and self._thread.is_alive())
        return state

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)


def normalize_privacy(value: Any) -> str:
    text = normalize_text(value)
    if text in {"public", "publico", "aberto", "open"}:
        return "public"
    if text in {"private", "privado", "fechado", "closed"}:
        return "private"
    return "unknown"


def _group_privacy(item: dict[str, Any]) -> str:
    for key in ("privacy", "privacy_status", "visibility", "group_privacy", "access"):
        if item.get(key) not in (None, ""):
            return normalize_privacy(item.get(key))
    return "unknown"


def filter_groups(
    items: list[dict[str, Any]], keyword: str = "", match: str = "all",
    min_members: Any = None, postable_only: bool = False, type_filter: str = "all",
    sort: str = "relevance", privacy_filter: str = "all", privacy: str | None = None,
    postable_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Strictly project groups for display/selection.

    ``sort='relevance'`` preserves collection/DOM order; it is not a ranking
    score.  Unknown metadata does not satisfy a restrictive filter, while the
    scan runtime may retain it as a pending raw candidate for later inspection.
    """
    if sort not in {"relevance", "members", "name"}:
        raise ValueError("A ordenação de grupos é inválida.")
    postable_only = _criteria_bool(postable_only)
    if postable_filter is None:
        postable_filter = "yes" if postable_only else "all"
    postable_key = normalize_text("all" if postable_filter in (None, "") else postable_filter)
    postable_aliases = {
        "all": "all", "todos": "all", "yes": "yes", "true": "yes", "sim": "yes",
        "no": "no", "false": "no", "nao": "no",
    }
    if postable_key not in postable_aliases:
        raise ValueError("O filtro de postabilidade é inválido.")
    postable_filter = postable_aliases[postable_key]
    if privacy is not None:
        privacy_filter = privacy
    privacy_key = normalize_text(privacy_filter or "all")
    if privacy_key in {"", "all", "todos"}:
        privacy_filter = "all"
    else:
        privacy_aliases = {
            "public": "public", "publico": "public", "aberto": "public", "aberta": "public", "open": "public",
            "private": "private", "privado": "private", "fechado": "private", "fechada": "private", "closed": "private",
            "unknown": "unknown", "nao informado": "unknown",
        }
        if privacy_key not in privacy_aliases:
            raise ValueError("O filtro de privacidade é inválido.")
        privacy_filter = privacy_aliases[privacy_key]
    match = str(match or "all")
    if match not in {"all", "any"}:
        raise ValueError("O modo de combinação da busca é inválido.")
    terms = [normalize_text(term) for term in str(keyword or "").split(",") if normalize_text(term)]
    try:
        minimum = int(min_members) if min_members not in (None, "") else None
    except (TypeError, ValueError) as exc:
        raise ValueError("O número mínimo de membros é inválido.") from exc
    if minimum is not None and minimum < 0:
        raise ValueError("O número mínimo de membros não pode ser negativo.")
    type_filter = {"vendas": "sale", "comum": "normal", "comuns": "normal", "discussao": "discussion"}.get(type_filter, type_filter)
    if type_filter not in {"all", "sale", "discussion", "normal", "unknown"}:
        raise ValueError("O filtro de tipo de grupo é inválido.")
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
        if postable_filter == "yes" and item.get("postableNow") is not True:
            continue
        if postable_filter == "no" and item.get("postableNow") is not False:
            continue
        if type_filter != "all" and (item.get("type") or "unknown") != type_filter:
            continue
        if privacy_filter != "all" and _group_privacy(item) != privacy_filter:
            continue
        result.append(item)
    if sort == "members":
        result.sort(key=lambda item: item.get("members") if isinstance(item.get("members"), (int, float)) else -1, reverse=True)
    elif sort == "name":
        result.sort(key=lambda item: normalize_text(item.get("name")))
    return result
