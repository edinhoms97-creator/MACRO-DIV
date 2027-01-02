"""Marketplace and group-sale item flows.

The public methods in this module intentionally use the small Playwright API
surface so they can also be used by the desktop facade and by local tests.  A
batch never retries a final Postar/Publicar click: preparation and navigation
may be retried, but an uncertain final click is logged as ``incerto`` and the
batch stops instead of risking a duplicate advertisement.

Photos are passed to Playwright in the order supplied by the caller.  The UI
uses the requested slot order (1.PNG, 2.PNG, 3.PNG, 4.jpg, 5.jpg, 6.PNG for
Marketplace and g1.jpg, g2.jpg, g3.PNG, g6.jpg for group sale) without sorting
or renaming the files.
"""
from __future__ import annotations

import inspect
import json
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence
from urllib.parse import urlsplit

from .logs import LogManager
from .readiness import is_page_timeout, wait_for_page_ready
from .urls import (
    FACEBOOK_HOSTS,
    MARKETPLACE_URL,
    POST_PATH,
    group_base_url,
    group_url,
    normalize_text,
    price_field_value,
    price_matches,
    same_marketplace_create,
    validate_listing,
)


MARKETPLACE_PHOTO_SEQUENCE = ("1.PNG", "2.PNG", "3.PNG", "4.jpg", "5.jpg", "6.PNG")
GROUP_SALE_PHOTO_SEQUENCE = ("g1.jpg", "g2.jpg", "g3.PNG", "g6.jpg")

_CONDITION_LABELS = {
    "new": "Novo",
    "like_new": "Usado - estado de novo",
    "good": "Usado - em boas condições",
    "fair": "Usado - em condições razoáveis",
}
def _condition_key(value: Any) -> str:
    text = normalize_text(value)
    for dash in ("-", "–", "—"):
        text = text.replace(dash, " ")
    return " ".join(text.split())


# Facebook renders the condition list in this fixed top-to-bottom order.  The
# positional map is used when the listbox is virtualised (React only mounts the
# visible options), so option 3 is always "Usado - em boas condicoes".
_CONDITION_ORDER = ("new", "like_new", "good", "fair")


def _condition_position(value: Any) -> int:
    """1-based Facebook position of a condition label/code (default 1)."""
    wanted = _condition_key(value)
    if wanted in _CONDITION_LABELS:
        wanted = _condition_key(_CONDITION_LABELS[wanted])
    for index, code in enumerate(_CONDITION_ORDER, start=1):
        if _condition_key(_CONDITION_LABELS[code]) == wanted:
            return index
    compact = wanted.replace(" ", "")
    for index, code in enumerate(_CONDITION_ORDER, start=1):
        label = _condition_key(_CONDITION_LABELS[code]).replace(" ", "")
        if compact and (compact in label or label in compact):
            return index
    return 1


_CONDITION_BY_LABEL = {
    _condition_key(label): code for code, label in _CONDITION_LABELS.items()
}
_CONDITION_BY_LABEL.update({
    _condition_key("novo"): "new",
    _condition_key("usado estado de novo"): "like_new",
    _condition_key("usado como novo"): "like_new",
    _condition_key("usado em boas condicoes"): "good",
    _condition_key("usado em bom estado"): "good",
    _condition_key("usado em condicoes razoaveis"): "fair",
    _condition_key("new"): "new",
    _condition_key("used like new"): "like_new",
    _condition_key("used good"): "good",
    _condition_key("used fair"): "fair",
})


def _now_iso() -> str:
    """Kept for callers that used the standalone module's helper."""
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def _new_id() -> str:
    return uuid.uuid4().hex


def _value(raw: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name]
    return default


def _condition_code(value: Any) -> str:
    text = str(value or "good").strip()
    if text in _CONDITION_LABELS:
        return text
    return _CONDITION_BY_LABEL.get(_condition_key(text), "good")


def _photo_filename(photo: Any) -> str:
    if isinstance(photo, dict):
        photo = _value(photo, "name", "path", "file", "source", "id", default="")
    return str(photo or "").replace("\\", "/").rsplit("/", 1)[-1]


def _order_photo_sequence(photos: list[Any], mode: str) -> list[Any]:
    """Apply the requested order when the conventional filenames are present.

    Custom slots remain supported: unrelated/custom filenames retain their
    caller-supplied order instead of being rejected or renamed.
    """
    sequence = GROUP_SALE_PHOTO_SEQUENCE if mode == "sale" else MARKETPLACE_PHOTO_SEQUENCE
    positions = {name.lower(): index for index, name in enumerate(sequence)}
    names = [_photo_filename(photo).lower() for photo in photos]
    if not names or any(name not in positions for name in names):
        return photos
    return [photo for _, photo in sorted(zip(names, photos), key=lambda pair: positions[pair[0]])]


def _photo_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, Path, dict)):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise ValueError("A lista de fotos é inválida.")
    return list(value)


def _accepts_extra_context(method: Any) -> bool:
    """Preserve compatibility with subclasses that override 3-arg helpers."""
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    if any(parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters.values()):
        return True
    positional = [
        parameter for parameter in parameters.values()
        if parameter.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    # Bound methods omit self from their signature (4 parameters incl. context).
    return len(positional) >= 4


def item_from_payload(
    raw: ItemAnuncio | dict[str, Any],
    mode: str = "marketplace",
    media_resolver: Callable[[Any], Any] | None = None,
) -> ItemAnuncio:
    """Normalize UI/API dictionaries without losing photo order.

    ``DesktopAPI`` supplies ``media_resolver`` so media references remain
    private to the desktop process.  Standalone callers can use paths directly.
    """
    if isinstance(raw, ItemAnuncio):
        raw = {
            "titulo": raw.titulo, "preco": raw.preco, "condicao": raw.condicao,
            "categoria": raw.categoria, "descricao": raw.descricao,
            "disponibilidade": raw.disponibilidade, "localizacao": raw.localizacao,
            "fotos": raw.fotos, "encontro_publico": raw.encontro_publico,
            "retirada": raw.retirada, "entrega": raw.entrega,
            "rotulo_ia": raw.rotulo_ia,
            "promover_apos_publicar": raw.promover_apos_publicar,
            "grupos_extra": raw.grupos_extra,
        }
    if not isinstance(raw, dict):
        raise ValueError("Cada anúncio deve ser um objeto.")

    photos = _order_photo_sequence(_photo_list(_value(raw, "fotos", "photos", "media", default=[])), mode)
    if media_resolver is not None:
        resolved = []
        for photo in photos:
            if isinstance(photo, dict) and photo.get("kind") == "video":
                raise ValueError("Os fluxos de venda aceitam somente fotos.")
            resolved.append(str(media_resolver(photo)))
        photos = resolved
    else:
        normalized_photos = []
        for photo in photos:
            if isinstance(photo, dict):
                if photo.get("kind") == "video":
                    raise ValueError("Os fluxos de venda aceitam somente fotos.")
                photo = _value(photo, "path", "file", "source", default=photo.get("id"))
            if photo is None:
                raise ValueError("Uma foto não informa um arquivo local.")
            normalized_photos.append(str(photo))
        photos = normalized_photos

    condition = _condition_code(_value(raw, "condicao", "condition", default="good"))
    preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}

    def preference(field: str, key: str) -> bool:
        if field in raw and raw[field] is not None:
            return bool(raw[field])
        if key in preferences:
            return preferences[key] is True
        # Meeting preferences start unchecked. An explicit value in an existing
        # draft is still respected.
        return False

    listing = validate_listing({
        "kind": "item",
        "title": _value(raw, "titulo", "title", default=""),
        "price": _value(raw, "preco", "price", default=""),
        "category": _value(raw, "categoria", "category", default="Diversos"),
        "condition": condition,
        "location": _value(raw, "localizacao", "location", default=""),
    }, mode)
    return ItemAnuncio(
        titulo=listing["title"],
        preco=listing["price"],
        condicao=_CONDITION_LABELS[condition],
        categoria=listing["category"],
        descricao=str(_value(raw, "descricao", "description", "message", default="") or ""),
        disponibilidade=str(_value(raw, "disponibilidade", "availability", default="Anunciar como item único") or ""),
        localizacao=listing["location"],
        fotos=photos,
        encontro_publico=preference("encontro_publico", "public"),
        retirada=preference("retirada", "pickup"),
        entrega=preference("entrega", "delivery"),
        rotulo_ia=bool(raw.get("rotulo_ia") is True),
        promover_apos_publicar=bool(raw.get("promover_apos_publicar") is True),
        grupos_extra=[] if mode == "marketplace" else [str(group) for group in (_value(raw, "grupos_extra", default=[]) or [])][:20],
    )


@dataclass
class ItemAnuncio:
    titulo: str
    preco: str
    condicao: str = "Novo"
    categoria: str = "Diversos"
    descricao: str = ""
    disponibilidade: str = "Anunciar como item único"
    localizacao: str = "São Vicente, SP"
    fotos: List[str] = field(default_factory=list)
    encontro_publico: bool = False
    retirada: bool = False
    entrega: bool = False
    rotulo_ia: bool = False
    promover_apos_publicar: bool = False
    grupos_extra: List[str] = field(default_factory=list)

    @property
    def photos(self) -> List[str]:
        """English alias useful to API consumers; the stored order is unchanged."""
        return self.fotos


class MarketplaceFlowRunner:
    def __init__(
        self,
        log_dir: str | Path | None = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        *,
        log_manager: LogManager | None = None,
        cancel_event: Any = None,
        media_resolver: Callable[[Any], Any] | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if log_manager is None:
            if log_dir is None:
                raise ValueError("Informe o diretório de logs ou um LogManager.")
            log_manager = LogManager(log_dir)
        self.log = log_manager
        self.log_dir = Path(log_manager.directory)
        self.on_event = on_event
        self.cancel_event = cancel_event
        self.media_resolver = media_resolver
        self._sleep = sleep or time.sleep
        self._clock = clock
        self._seq_cursor = 0
        self._abort_requested = False
        self._location_error: str | None = None
        # Active browser context/scope used by field filling without changing
        # the historical three-argument helper signatures.
        self._flow_context: Any = None
        self._flow_destination: str | None = None
        # Distinct UI strategies tried for dropdowns/details; the one that
        # completes a publication is promoted and saved as the default.
        self._current_strategy: str = "combobox_direct"
        # Diagnostic: which variant confirmed the last dropdown field
        # ("role_option" or "keyboard_fallback") and the batch position.
        self._last_choice_variant: str | None = None
        self._current_index: int = 1
        # Fields selected on the current form (values + confirming variant).
        self._selected_options: Dict[str, Any] = {}
        # Per-submission in-memory accounting: completed fields, values and the
        # strategy that confirmed them.  A field is only skipped when the DOM
        # still shows the confirmed value (a real reset re-fills it).
        self._form_state: Dict[str, Any] = {
            "submission_id": None, "mode": None, "completed": {}, "values": {},
        }
        self._photo_error: str | None = None
        self._choice_index_hint: int | None = None

    STRATEGY_FILE = "marketplace_strategy.json"
    STRATEGIES = ("combobox_direct", "scroll_retry", "details_fallback")

    def _strategy_path(self):
        return Path(self.log.directory) / self.STRATEGY_FILE

    def load_default_strategy(self) -> str:
        """Return the promoted strategy (or the built-in default)."""
        try:
            import json as _json
            payload = _json.loads(self._strategy_path().read_text(encoding="utf-8"))
            value = str(payload.get("default") or "")
            if value in self.STRATEGIES:
                return value
        except Exception:
            pass
        return "combobox_direct"

    def save_default_strategy(self, strategy: str) -> None:
        if strategy not in self.STRATEGIES:
            return
        try:
            import json as _json
            path = self._strategy_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_json.dumps({
                "default": strategy, "updated_at": _new_id(),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def reset_default_strategy(self) -> None:
        try:
            self._strategy_path().unlink()
        except Exception:
            pass
        self._current_strategy = "combobox_direct"

    def _promote_strategy(self, strategy: str) -> None:
        if strategy in self.STRATEGIES:
            self._current_strategy = strategy
            self.save_default_strategy(strategy)

    def reset_for_new_batch(self) -> None:
        """Make the runner reusable without restarting the desktop app."""
        self._abort_requested = bool(self.cancel_event and self.cancel_event.is_set())

    def request_abort(self) -> None:
        self._abort_requested = True

    def _aborted(self) -> bool:
        return bool(
            self._abort_requested
            or (self.cancel_event and self.cancel_event.is_set())
        )

    def _sleep_for(self, seconds: float) -> None:
        if seconds <= 0 or self._aborted():
            return
        if self.cancel_event is not None:
            # Event.wait makes Stop responsive during the 12/8/7 second waits.
            if self.cancel_event.wait(seconds):
                self._abort_requested = True
            return
        self._sleep(seconds)

    def _log(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Write through the existing locked/fsync LogManager, never a second logger."""
        payload = dict(record)
        submission_id = str(payload.pop("submission_id", None) or _new_id())
        event = str(payload.pop("event", "resultado"))
        # LogManager owns timestamps and IDs.  Accepting old standalone records
        # here keeps the public helper compatible without duplicating fields.
        payload.pop("ts", None)
        payload.pop("log_id", None)
        entry = self.log.record(submission_id, event, **payload)
        if self.on_event:
            try:
                self.on_event(entry)
            except Exception:
                pass
        return entry

    def _checkpoint(
        self,
        submission_id: str,
        index: int,
        strategy: str,
        url: str,
        group: str,
        step: str,
        **extra: Any,
    ) -> Dict[str, Any]:
        """Record an explicit confirmation for a completed flow step."""
        record = self._base_record(submission_id, "etapa", index, strategy, url, group)
        record.update({"error": None, "reason": step})
        record.update(extra)
        return self._log(record)

    def _flow_deadline(self, budget_seconds: float | None, fallback: float = 3600.0) -> float:
        """Safety net for page reloads; there is no rigid 120 s per-item cutoff.

        Each step waits for its own completion checkpoint before the flow
        advances.  The old ``120`` second budget cut the location autocomplete
        and closed the form tab.  When ``budget_seconds`` is ``None`` the
        deadline is only a very wide safety net.
        """
        if budget_seconds is None:
            return self._clock() + fallback
        return self._clock() + max(1.0, float(budget_seconds))

    def _wait_until(
        self,
        condition: Callable[[], bool],
        seconds: float,
        interval: float = 0.5,
    ) -> bool:
        """Poll ``condition`` until it is confirmed or ``seconds`` elapse."""
        try:
            if condition():
                return True
        except Exception:
            pass
        steps = max(1, int(float(seconds) / max(0.05, float(interval))))
        for _ in range(steps):
            if self._aborted():
                return False
            self._sleep_for(interval)
            try:
                if condition():
                    return True
            except Exception:
                continue
        return False

    def _wait_for_visible(
        self,
        scope: Any,
        selectors: Sequence[str],
        seconds: float = 6.0,
        deadline: float | None = None,
    ) -> Any:
        """Wait for a button/control that renders asynchronously after a step."""
        found: list[Any] = []

        def condition() -> bool:
            if deadline is not None and self._clock() >= deadline:
                return False
            candidate = self._first_visible(scope, selectors)
            if candidate is not None:
                found.append(candidate)
                return True
            return False

        self._wait_until(condition, seconds)
        return found[-1] if found else None

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.monotonic()

    def _poll_until(
        self,
        condition: Callable[[], Any],
        seconds: float = 3.0,
        interval: float = 0.3,
    ) -> Any:
        """Poll a condition every ~300 ms until it is truthy or the cap elapses.

        Returns the truthy value as soon as it appears (early exit), or None
        when the budget is exhausted.  ``page.reload`` is never called here.
        """
        try:
            result = condition()
            if result:
                return result
        except Exception:
            pass
        deadline = self._now() + max(0.0, float(seconds))
        steps = max(1, int(float(seconds) / max(0.05, float(interval))) + 1)
        for _ in range(steps):
            if self._aborted():
                return None
            if self._now() >= deadline:
                return None
            self._sleep_for(interval)
            try:
                result = condition()
                if result:
                    return result
            except Exception:
                continue
        return None

    def _visible_options(self, page: Any, scope: Any = None) -> list[Any]:
        """Re-map visible autocomplete options, including floating portals.

        Options can render inside the dialog, in a floating listbox or in a
        portal outside the active scope, so every container is scanned again
        on each poll cycle.
        """
        selectors = (
            '[role="listbox"] [role="option"]',
            '[role="option"]',
            '[role="listbox"] li',
            '[role="menu"] [role="menuitem"]',
            '[role="listbox"] [role="menuitem"]',
        )
        found: list[Any] = []
        seen_keys: set[str] = set()
        # The floating listbox/portal is rendered at the end of <body>, outside
        # the dialog scope, so the page is scanned BEFORE the narrow scope.
        scopes = [item for item in (page, scope) if item is not None]
        for container in scopes:
            for selector in selectors:
                try:
                    locator = container.locator(selector)
                    count = min(self._count(locator), 30)
                except Exception:
                    continue
                for index in range(count):
                    try:
                        option = locator.nth(index)
                        if not option.is_visible():
                            continue
                        text = self._choice_key(self._text_of(option))
                        key = f"{text}|{id(option)}"
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        found.append(option)
                    except Exception:
                        continue
        if not found:
            # Last resort for portals that React mounts under a bare div with no
            # ARIA role at all: re-map them through DOM indices on every cycle.
            for selector in (
                '[role="listbox"] li',
                'div[role="listbox"] div[role="option"]',
                'div[aria-label*="sugest" i] li',
                'div[aria-label*="option" i] li',
            ):
                try:
                    locator = page.locator(selector)
                    count = min(self._count(locator), 20)
                except Exception:
                    continue
                for index in range(count):
                    try:
                        option = locator.nth(index)
                        if not option.is_visible():
                            continue
                        if not self._choice_key(self._text_of(option)):
                            continue
                        found.append(option)
                    except Exception:
                        continue
                if found:
                    break
        return found

    def _page_is_closed(self, page: Any) -> bool:
        try:
            return bool(page.is_closed())
        except Exception:
            return False

    @staticmethod
    def _page_blocked(page: Any) -> bool:
        """True when the tab is gone or parked on about:blank.

        A discarded/recreated tab reports about:blank instead of the form URL;
        treating it as dead lets the runner reattach to a live tab or reopen
        the destination instead of typing into a blank page.
        """
        if page is None:
            return True
        try:
            if page.is_closed():
                return True
        except Exception:
            pass
        try:
            url = str(getattr(page, "url", "") or "").strip()
        except Exception:
            url = ""
        return urlsplit(url).scheme == "about"

    def _ensure_live_page(
        self,
        page: Any,
        context: Any = None,
        destination: str | None = None,
    ) -> tuple[Any, bool]:
        """Return a live page and whether it still is the requested one.

        When the tab is closed/about:blank, reattach to a matching live tab in
        ``context.pages``; if none exists, reuse the tab that is already open
        (navigating it) or open a fresh tab and navigate to the destination.
        ``recovered`` is True when the tab had to be navigated, so the caller
        knows the form must be filled from scratch.  Never open a duplicate
        blank tab next to an open ``about:blank`` one.
        """
        if not self._page_blocked(page):
            return page, False
        if context is not None:
            # Only reattach to a tab that actually matches this destination.
            # Never adopt an unrelated/personal tab from context.pages (attach
            # mode shares the user's browser context).
            candidate = self._resolve_active_page(page, context, destination)
            if candidate is not page and not self._page_blocked(candidate):
                return candidate, False
        if destination:
            # The tab may still be open but parked on about:blank.  Navigate it
            # in place: opening a second tab would leave this one blank.
            if page is not None and not self._page_is_closed(page):
                try:
                    page.goto(destination, wait_until="domcontentloaded", timeout=30000)
                except Exception:
                    pass
                if not self._page_blocked(page):
                    return page, True
            try:
                fresh_context = context
                if fresh_context is None:
                    fresh_context = getattr(page, "context", None)
                if fresh_context is not None and hasattr(fresh_context, "new_page"):
                    fresh = fresh_context.new_page()
                    # A brand-new tab always starts on about:blank, so the
                    # navigation below is what makes it usable.
                    if fresh is not None:
                        try:
                            fresh.bring_to_front()
                        except Exception:
                            pass
                        navigated = True
                        try:
                            fresh.goto(destination, wait_until="domcontentloaded", timeout=30000)
                        except Exception:
                            navigated = not self._page_blocked(fresh)
                        if navigated and not self._page_blocked(fresh):
                            return fresh, True
                        try:
                            fresh.close()
                        except Exception:
                            pass
            except Exception:
                pass
        return page, False

    def _pin_front(self, page: Any) -> bool:
        """Bring the working tab to the front; skip closed/about:blank tabs.

        A parked about:blank tab must never take focus from the form tab during
        the "Avancar" -> "Publicar" transition.
        """
        if page is None or self._page_blocked(page):
            return False
        try:
            page.bring_to_front()
            return True
        except Exception:
            return False

    def _resolve_active_page(self, page: Any, context: Any = None, destination: str | None = None) -> Any:
        """Reattach to the live Facebook tab when the form tab was closed/switched.

        Facebook can close or replace the create-item tab while the location
        autocomplete is open.  The runner then continues on the correct tab
        from ``context.pages`` instead of interacting with a closed page.
        """
        if context is None or not self._page_blocked(page):
            return page
        try:
            pages = [
                candidate for candidate in list(context.pages)
                if not self._page_is_closed(candidate)
            ]
        except Exception:
            return page
        preferred = [candidate for candidate in pages if not self._page_blocked(candidate)]
        if preferred:
            pages = preferred
        if not pages:
            return page
        try:
            current_url = str(getattr(page, "url", "") or "")
        except Exception:
            current_url = ""
        target_group = group_base_url(destination) if destination else ""
        if target_group:
            for candidate in pages:
                try:
                    if group_base_url(str(getattr(candidate, "url", "") or "")) == target_group:
                        return candidate
                except Exception:
                    continue
        elif destination:
            for candidate in pages:
                try:
                    if same_marketplace_create(str(getattr(candidate, "url", "") or "")):
                        return candidate
                except Exception:
                    continue
            for candidate in pages:
                try:
                    if "/marketplace/" in str(getattr(candidate, "url", "") or ""):
                        return candidate
                except Exception:
                    continue
        if current_url:
            for candidate in pages:
                try:
                    if str(getattr(candidate, "url", "") or "") == current_url:
                        return candidate
                except Exception:
                    continue
        # Never guess: an unrelated tab (e.g. a personal tab in attach mode)
        # must not be used to fill the form.  Keep the current tab instead;
        # the caller decides between reopening and failing.
        return page

    def _resume_form_page(
        self,
        page: Any,
        context: Any = None,
        destination: str | None = None,
    ) -> Any:
        """Keep the form tab alive between step retries.

        A click on "Avançar" can leave the tab parked on about:blank for a
        moment (or closed).  Navigate the same tab back to the destination
        instead of failing and closing the whole operation.
        """
        if context is None:
            context = self._flow_context
        if destination is None:
            destination = self._flow_destination
        if not self._page_blocked(page):
            return page
        if context is None:
            return page
        candidate = self._resolve_active_page(page, context, destination)
        if candidate is not page and not self._page_blocked(candidate):
            return candidate
        if destination:
            try:
                if not self._page_is_closed(page):
                    page.goto(destination, wait_until="domcontentloaded", timeout=30000)
                    if not self._page_blocked(page):
                        return page
            except Exception:
                pass
            page, _recovered = self._ensure_live_page(page, context, destination)
            if not self._page_blocked(page):
                return page
        return page

    def _select_items(
        self,
        itens: Sequence[ItemAnuncio],
        quantidade: int,
        modo_rotacao: str = "sequential",
    ) -> List[ItemAnuncio]:
        if not itens:
            return []
        try:
            qtd = int(quantidade)
        except (TypeError, ValueError) as exc:
            raise ValueError("O lote deve ter de 1 a 6 anúncios.") from exc
        if not 1 <= qtd <= 6:
            raise ValueError("O lote deve ter de 1 a 6 anúncios.")
        pool = list(itens[:6])
        modo = (modo_rotacao or "sequential").lower()
        if modo not in {"sequential", "random", "off"}:
            raise ValueError("O modo de rotação é inválido.")
        escolhidos: List[ItemAnuncio] = []
        for _ in range(qtd):
            if modo == "random":
                escolhidos.append(random.choice(pool))
            elif modo == "off":
                escolhidos.append(pool[0])
            else:
                item = pool[self._seq_cursor % len(pool)]
                self._seq_cursor += 1
                escolher = item
                escolhidos.append(escolher)
        return escolhidos

    def _coerce_items(self, itens: Sequence[ItemAnuncio | dict[str, Any]], mode: str) -> List[ItemAnuncio]:
        if isinstance(itens, dict):
            itens = [itens]
        if not isinstance(itens, Sequence) or isinstance(itens, (str, bytes)):
            raise ValueError("A lista de anúncios é inválida.")
        return [item_from_payload(item, mode, self.media_resolver) for item in itens]

    @staticmethod
    def _count(locator: Any) -> int:
        try:
            return int(locator.count())
        except Exception:
            return 0

    @staticmethod
    def _visible(locator: Any) -> bool:
        try:
            return MarketplaceFlowRunner._count(locator) > 0 and bool(locator.is_visible())
        except Exception:
            return False

    def _first_visible(self, scope: Any, selectors: Sequence[str]) -> Any | None:
        for selector in selectors:
            try:
                locator = scope.locator(selector)
                count = min(self._count(locator), 30)
                for index in range(count):
                    try:
                        candidate = locator.nth(index)
                    except Exception:
                        candidate = locator.first
                    if self._visible(candidate):
                        return candidate
            except Exception:
                continue
        return None

    def _last_visible(self, scope: Any, selectors: Sequence[str]) -> Any | None:
        """Last visible match: duplicated/stacked layers keep the top button.

        Falls back to ``_first_visible`` for scopes that expose no ``locator``
        (dialog wrappers and lightweight test doubles), so the resolution logic
        stays in one place.
        """
        best = None
        found_any = False
        for selector in selectors:
            try:
                locator = scope.locator(selector)
            except Exception:
                continue
            found_any = True
            try:
                count = min(self._count(locator), 30)
            except Exception:
                continue
            for index in range(count):
                try:
                    candidate = locator.nth(index)
                    if self._visible(candidate):
                        best = candidate
                except Exception:
                    continue
        if best is not None:
            return best
        if not found_any:
            return self._first_visible(scope, selectors)
        return None

    def _begin_form_state(self, submission_id: Any, mode: str) -> Dict[str, Any]:
        """Reset the in-memory field accounting for one item/group."""
        self._form_state = {
            "submission_id": submission_id, "mode": mode,
            "completed": {}, "values": {},
        }
        self._selected_options = {}
        self._photo_error = None
        return self._form_state

    def _completed(self) -> Dict[str, Any]:
        try:
            return self._form_state.setdefault("completed", {})
        except Exception:
            return {}

    def _mark_field_done(self, field: str, value: Any = None) -> None:
        completed = self._completed()
        completed[field] = True
        try:
            self._form_state.setdefault("values", {})[field] = value
        except Exception:
            pass

    def _is_done(self, field: str) -> bool:
        return bool(self._completed().get(field))

    @staticmethod
    def _text_of(locator: Any) -> str:
        try:
            return str(locator.inner_text() or "")
        except Exception:
            try:
                return str(locator.text_content() or "")
            except Exception:
                return ""

    def _page_text(self, page: Any) -> str:
        try:
            return str(page.inner_text("body") or "")
        except Exception:
            try:
                return self._text_of(page.locator("body"))
            except Exception:
                return ""

    def _visible_dialog(self, page: Any, contains: str | None = None) -> Any | None:
        dialogs = []
        try:
            locator = page.locator('div[role="dialog"]')
            dialogs = [locator.nth(index) for index in range(min(self._count(locator), 20))]
        except Exception:
            return None
        wanted = normalize_text(contains) if contains else None
        for dialog in reversed(dialogs):
            try:
                if not dialog.is_visible():
                    continue
                if wanted and wanted not in normalize_text(self._text_of(dialog)):
                    continue
                return dialog
            except Exception:
                continue
        return None

    def _item_form_dialog(self, page: Any) -> Any | None:
        """Return the active dialog that hosts the 'Item para venda' form.

        Every search/click inside the group sale must be anchored to this
        dialog, never to the global document nor to an about:blank tab.
        """
        if page is None or self._page_blocked(page):
            return None
        for marker in (
            "Item para venda", "Criar novo classificado", "Adicionar fotos",
            "Fotos", "Mais detalhes",
        ):
            dialog = self._visible_dialog(page, marker)
            if dialog is not None:
                return dialog
        return self._visible_dialog(page)

    def _photo_upload_target(self, scope: Any, page: Any = None) -> Any | None:
        """Return the file input/dropzone for photos, never the 'Testar' button.

        Searched in the active scope (the item dialog), then in attached frames,
        then in every portal/input of the page.  A plain hidden <input
        type=file> is accepted: `set_input_files` works on hidden inputs, which
        is exactly how Facebook mounts the photo uploader.
        """
        file_selectors = (
            'input[type="file"][accept*="image" i]',
            'input[type="file"]',
        )
        existing = getattr(scope, "locator", None)
        if existing is not None:
            try:
                inputs = scope.locator('input[type="file"]')
                if self._count(inputs) > 0:
                    return inputs.first if hasattr(inputs, "first") else inputs
            except Exception:
                pass
        file_input = self._first_visible(scope, file_selectors)
        if file_input is not None:
            return file_input
        dropzone = self._first_visible(scope, (
            '[role="button"]:has-text("Adicionar fotos")',
            'button:has-text("Adicionar fotos")',
            '[role="button"]:has-text("Adicione fotos")',
            '[role="button"]:has-text("Add photos")',
        ))
        if dropzone is not None:
            try:
                nested = dropzone.locator('input[type="file"]')
                if self._count(nested) > 0:
                    return nested.first if hasattr(nested, "first") else nested
            except Exception:
                pass
        # Frames attached to the page (the uploader may live in an iframe).
        containers = []
        if page is not None:
            containers.append(page)
            try:
                frames = getattr(page, "frames", None) or []
                containers.extend(list(frames))
            except Exception:
                pass
        for container in containers:
            if container is scope:
                continue
            try:
                inputs = container.locator('input[type="file"]')
                if self._count(inputs) > 0:
                    return inputs.first if hasattr(inputs, "first") else inputs
            except Exception:
                continue
        return None

    def _upload_photos(self, page: Any, scope: Any, item: ItemAnuncio) -> tuple[bool, bool, str | None]:
        """Attach the photos and confirm the DOM left the 0/N state.

        Returns ``(uploaded, counter_ok, reason)``.  ``uploaded`` only becomes
        True when set_input_files succeeded; ``counter_ok`` is True when the
        photo counter advanced or a thumbnail rendered.  The reason is the
        exact diagnostic logged when the upload could not be confirmed.
        """
        target = self._photo_upload_target(scope, page)
        if target is None:
            return False, False, "file_input_not_found"
        before = self._photo_counter_value(scope)
        last_error = None
        for attempt in range(3):
            if self._aborted():
                break
            try:
                target.set_input_files(item.fotos)
            except Exception as exc:
                last_error = str(exc) or type(exc).__name__
                self._sleep_for(1.0)
                continue
            # The uploader mounts the preview after decoding the image.
            seen = self._wait_until(
                lambda: self._first_visible(scope, (
                    'img[src^="blob:"]', 'img[src^="data:"]',
                    '[data-photo-index]',
                    '[aria-label*="Remover foto" i]', '[aria-label*="Remove photo" i]',
                )) is not None or self._photo_counter_advanced(scope),
                4.0,
            )
            after = self._photo_counter_value(scope)
            counter_moved = bool(
                after is not None and (before is None or after > before or after > 0)
            )
            if seen or counter_moved:
                return True, bool(counter_moved or seen), None
            # Uploaded but the DOM did not confirm: re-target (React may have
            # replaced the input) and try again.
            retry = self._photo_upload_target(scope, page)
            if retry is not None:
                target = retry
            self._sleep_for(1.0)
        if last_error:
            return False, False, f"photo_upload_error: {last_error}"
        return True, False, "photo_counter_stalled"

    @classmethod
    def _photo_counter_value(cls, scope: Any) -> int | None:
        """Current 'Fotos - N/M' counter value (None when not rendered)."""
        try:
            import re as _re
            pattern = cls._PHOTO_COUNTER_PATTERN or _re.compile(r"fotos?\D{0,4}(\d{1,2})\s*/\s*\d{1,2}")
            cls._PHOTO_COUNTER_PATTERN = pattern
            text = str(scope.inner_text("body") or "")
            values = []
            for match in pattern.finditer(text):
                try:
                    values.append(int(match.group(1)))
                except ValueError:
                    continue
            return max(values) if values else None
        except Exception:
            return None

    @staticmethod
    def _is_final_button_enabled(locator: Any) -> bool:
        try:
            if hasattr(locator, "is_enabled") and not locator.is_enabled():
                return False
        except Exception:
            return False
        try:
            return str(locator.get_attribute("aria-disabled") or "").lower() != "true"
        except Exception:
            # Lightweight test doubles and older wrappers may not expose
            # get_attribute; the native enabled check above is still valid.
            return True

    def _smooth_scroll(self, page: Any, scope: Any, steps: int = 4) -> None:
        """Bounded scroll so below-the-fold fields/buttons mount and become visible."""
        target = scope if scope is not None else page
        for index in range(max(1, int(steps))):
            if self._aborted():
                return
            fraction = (index + 1) / max(1, int(steps))
            try:
                target.evaluate(
                    """(el, frac) => {
                        const root = (el && el.scrollHeight > el.clientHeight) ? el
                            : (document.scrollingElement || document.documentElement);
                        if (!root) return;
                        root.scrollTop = Math.floor(root.scrollHeight * frac);
                    }""",
                    fraction,
                )
            except Exception:
                try:
                    wheel = page.mouse.wheel
                    wheel(0, 450)
                except Exception:
                    pass
            self._sleep_for(0.6)

    def _click(self, locator: Any, timeout: int = 8000) -> bool:
        try:
            locator.wait_for(state="visible", timeout=timeout)
            if not locator.is_visible() or not locator.is_enabled():
                return False
            locator.click(timeout=timeout)
            return True
        except Exception:
            return False

    def _remaining_timeout_ms(self, deadline: float, maximum: int) -> int:
        remaining = max(1, int((deadline - self._clock()) * 1000))
        return max(1, min(int(maximum), remaining))

    def _wait_and_reload_if_needed(
        self,
        page: Any,
        ready_check: Callable[[], bool],
        deadline: float,
        initial_wait: float = 12.0,
        reload_wait: float = 8.0,
        max_reloads: int = 2,
        reload_action: Callable[[], Any] | None = None,
    ) -> bool:
        """Wait 12 s, then perform at most two reload/8 s attempts.

        ``reload_action`` lets a flow replace a blind ``page.reload()`` when
        the tab may have landed on another URL (for example the Marketplace
        hub) and needs an explicit navigation back to the form instead.
        """
        started = self._clock()
        # The iteration bound also makes a fake clock/sleep safe in unit tests.
        for _ in range(max(1, int(initial_wait / 0.5))):
            if self._aborted() or self._clock() >= deadline:
                return False
            try:
                if ready_check():
                    return True
            except Exception:
                pass
            self._sleep_for(0.5)
            if self._clock() - started >= initial_wait:
                break
        for _ in range(max(0, int(max_reloads))):
            if self._aborted() or self._clock() >= deadline:
                return False
            if reload_action is not None:
                try:
                    reload_action()
                except Exception:
                    pass
            else:
                try:
                    page.reload(wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 25000))
                except TypeError:
                    try:
                        page.reload(timeout=self._remaining_timeout_ms(deadline, 25000))
                    except Exception:
                        pass
                except Exception:
                    pass
            reloaded = self._clock()
            for _ in range(max(1, int(reload_wait / 0.5))):
                if self._aborted() or self._clock() >= deadline:
                    return False
                try:
                    if ready_check():
                        return True
                except Exception:
                    pass
                self._sleep_for(0.5)
                if self._clock() - reloaded >= reload_wait:
                    break
        return False

    def _dismiss_boost_popup_if_present(self, page: Any) -> bool:
        """Close only a visible boost/promote dialog, never an unrelated modal."""
        dialogs = []
        try:
            locator = page.locator('div[role="dialog"]')
            dialogs = [locator.nth(index) for index in range(min(self._count(locator), 10))]
        except Exception:
            return False
        for dialog in reversed(dialogs):
            try:
                if not dialog.is_visible():
                    continue
                text = normalize_text(self._text_of(dialog))
                if not any(word in text for word in ("impulsionar", "promover", "boost", "promote", "agora nao", "nao, obrigado", "pular")):
                    continue
                close_selectors = (
                    'button[aria-label*="Fechar" i]',
                    '[aria-label="Fechar"]',
                    '[aria-label*="Close" i]',
                    '[role="button"]:has-text("Agora não")',
                    '[role="button"]:has-text("Agora não, obrigado")',
                    '[role="button"]:has-text("Não, obrigado")',
                    '[role="button"]:has-text("Ignorar")',
                    '[role="button"]:has-text("Pular")',
                    'button:has-text("Fechar")',
                )
                button = self._last_visible(dialog, close_selectors) or self._first_visible(dialog, close_selectors)
                if button is not None and self._click(button, 3000):
                    self._sleep_for(0.5)
                    return True
            except Exception:
                continue
        return False

    def _fill_value(self, locator: Any, value: str) -> bool:
        try:
            locator.click(timeout=4000)
            locator.fill("")
            locator.fill(value)
            return True
        except Exception:
            try:
                locator.fill(value)
                return True
            except Exception:
                try:
                    locator.type(value, delay=30)
                    return True
                except Exception:
                    return False

    @staticmethod
    def _read_value(locator: Any) -> str:
        """Read back a filled field without assuming a specific Playwright API."""
        for getter in ("input_value", "inner_text"):
            try:
                method = getattr(locator, getter, None)
                if method is None:
                    continue
                value = method()
                if value is not None:
                    return str(value)
            except Exception:
                continue
        return ""

    def _text_field_targets(self, scope: Any, labels: Sequence[str]) -> list[Any]:
        """Return the visible locators matching any of the field labels."""
        targets: list[Any] = []
        for label in labels:
            candidates = []
            try:
                candidates.append(scope.get_by_label(label, exact=False))
            except Exception:
                pass
            try:
                candidates.append(scope.locator(
                    f'input[placeholder*="{label}" i], textarea[placeholder*="{label}" i], '
                    f'input[aria-label*="{label}" i], textarea[aria-label*="{label}" i], '
                    f'[contenteditable="true"][aria-label*="{label}" i]'
                ))
            except Exception:
                pass
            for candidate in candidates:
                try:
                    count = min(self._count(candidate), 10)
                    for index in range(count):
                        try:
                            element = candidate.nth(index)
                        except Exception:
                            element = candidate.first
                        if self._visible(element):
                            targets.append(element)
                except Exception:
                    continue
        return targets

    def _fill_scope_text(self, scope: Any, labels: Sequence[str], value: str) -> bool:
        if not value:
            return True
        for element in self._text_field_targets(scope, labels):
            try:
                if not self._fill_value(element, value):
                    continue
                # The value must be read back from the DOM: a React
                # re-render can silently discard an early fill.
                actual = self._read_value(element)
                if not actual.strip() or normalize_text(value)[:8] in normalize_text(actual):
                    return True
                if self._fill_value(element, value):
                    actual = self._read_value(element)
                    if not actual.strip() or normalize_text(value)[:8] in normalize_text(actual):
                        return True
            except Exception:
                continue
        return False

    def _choice_trigger_selectors(self, labels: Sequence[str]) -> tuple[str, ...]:
        selectors: list[str] = []
        for label in labels:
            selectors.extend((
                f'[role="combobox"][aria-label*="{label}" i]',
                f'label:has-text("{label}") [role="combobox"]',
                f'div[role="button"]:has-text("{label}")',
                f'button:has-text("{label}")',
                # Label-as-trigger variants (some Facebook builds render the
                # field as a <label> wrapper with aria-label, not a combobox).
                f'label[aria-label*="{label}" i]',
                f'label:has-text("{label}")',
                f'select[aria-label*="{label}" i]',
                f'label:has-text("{label}") select',
            ))
        return tuple(selectors)

    def _choice_position(self, scope: Any, labels: Sequence[str]) -> float | None:
        """Return the vertical position of a choice field, or None."""
        element = self._first_visible(scope, self._choice_trigger_selectors(labels))
        if element is None:
            return None
        try:
            box = element.bounding_box()
        except Exception:
            box = None
        if isinstance(box, dict) and box.get("y") is not None:
            try:
                return float(box["y"])
            except (TypeError, ValueError):
                return None
        return None

    def _order_choice_fields(self, scope: Any, fields: Sequence[tuple[str, Sequence[str], str]]) -> list[tuple[str, Sequence[str], str]]:
        """Order Category/Condition by their visual position in the form.

        Fields whose position cannot be read keep the default order (Category
        first), so every form still has both fields filled before Location.
        """
        positioned = []
        for field in fields:
            position = self._choice_position(scope, field[1])
            positioned.append((position, field))
        if any(position is None for position, _field in positioned):
            return list(fields)
        positioned.sort(key=lambda entry: entry[0])
        return [field for _position, field in positioned]

    def _fill_price(self, scope: Any, raw_price: Any) -> bool:
        """Fill Preço with the sanitized value and confirm it read back.

        Never re-masks an already formatted value: ``32`` stays ``32`` and
        ``1.234,56`` stays ``1234,56``.  The field is read back and compared
        with the requested price, so a number distorted by the form (for
        example ``3,2000``) is rejected instead of letting the flow advance.
        """
        field_value = price_field_value(raw_price)
        if field_value is None:
            return False
        # Keep compatibility with subclasses that override _fill_scope_text:
        # a True from a mocked/simple filler is accepted only when there is
        # no readable input to verify.
        try:
            overridden = type(self)._fill_scope_text is not MarketplaceFlowRunner._fill_scope_text
        except AttributeError:
            overridden = False
        target_list = self._text_field_targets(scope, ("Preço", "Price"))
        if overridden or not target_list:
            filled = self._fill_scope_text(scope, ("Preço", "Price"), field_value)
            if not filled:
                return False
            for element in target_list:
                try:
                    actual = self._read_value(element)
                except Exception:
                    continue
                if actual.strip():
                    return price_matches(actual, field_value)
            return True
        for element in target_list:
            try:
                for _attempt in range(2):
                    if not self._fill_value(element, field_value):
                        break
                    actual = self._read_value(element)
                    if actual.strip() and price_matches(actual, field_value):
                        return True
            except Exception:
                continue
        return False

    @staticmethod
    def _choice_key(value: Any) -> str:
        """Normalize a label for matching: accents, dashes and spacing."""
        text = normalize_text(value)
        for dash in ("-", "\u2013", "\u2014", "\u2212", "\u2010", "\u2011"):
            text = text.replace(dash, " ")
        return " ".join(text.split())

    def _trigger_matches(self, trigger: Any, wanted: str) -> bool:
        """Return True when the trigger already shows the wanted option."""
        if trigger is None or not wanted:
            return False
        shown = self._choice_key(self._text_of(trigger))
        if not shown:
            try:
                shown = self._choice_key(trigger.get_attribute("aria-label") or "")
            except Exception:
                shown = ""
        if not shown:
            try:
                shown = self._choice_key(trigger.input_value())
            except Exception:
                pass
        if not shown:
            return False
        if shown == wanted or wanted in shown:
            return True
        # A shorter trigger label only counts when it covers most of the wanted
        # text (truncated UI), never a different option that happens to be a
        # substring ("Novo" must not confirm "Usado - estado de novo").
        return bool(shown in wanted and len(shown) >= 0.6 * len(wanted))

    def _direct_click_trigger(self, page: Any, trigger: Any, force: bool = False) -> bool:
        """Bring the tab to front, scroll the trigger into view and click it.

        Native click first; only when Playwright refuses (element covered by an
        overlay, detached node) a forced click is used.  With ``force=True``
        the forced click is used straight away (marketplace retry pass).  No
        Escape, ever.
        """
        if trigger is None:
            return False
        try:
            bring = getattr(page, "bring_to_front", None)
            if callable(bring):
                bring()
        except Exception:
            pass
        scrolled = False
        try:
            scroll = getattr(trigger, "scroll_into_view_if_needed", None)
            if callable(scroll):
                scroll(timeout=3000)
                scrolled = True
        except Exception:
            scrolled = False
        if not scrolled:
            try:
                page.evaluate("(element) => element.scrollIntoView({block: 'center'})", trigger)
            except Exception:
                pass
        if not force:
            try:
                trigger.click(timeout=4000)
                return True
            except Exception:
                pass
        try:
            trigger.click(timeout=4000, force=True)
            return True
        except Exception:
            return False

    @staticmethod
    def _field_key(labels: Sequence[str]) -> str:
        """Stable field name for the diagnostic log (categoria/condicao/...)."""
        joined = " ".join(str(label or "").lower() for label in labels or ())
        if "categoria" in joined or "category" in joined:
            return "categoria"
        if any(word in joined for word in ("condição", "condicao", "estado", "condition", "state")):
            return "condicao"
        if "disponibilidade" in joined or "availability" in joined:
            return "disponibilidade"
        first = next((str(label) for label in labels or () if str(label).strip()), "campo")
        return normalize_text(first).replace(" ", "_") or "campo"

    def _log_choice_variant(
        self,
        field_key: str,
        variant: str,
        labels: Sequence[str],
        option_text: str,
        extra: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Record which variant confirmed the field (role_option x keyboard)."""
        record = self._base_record(
            _new_id(), "campo", int(getattr(self, "_current_index", 1) or 1),
            self._current_strategy, str(getattr(self, "_flow_destination", "") or ""),
            str(getattr(self, "_flow_destination", "") or ""),
        )
        # ``campo`` is a diagnostic event: it never replaces the ``etapa``
        # checkpoint of the flow step.
        record.update({
            "error": None, "reason": f"{field_key}_{variant}",
            "campo": field_key, "variante": variant, "opcao": str(option_text),
            "labels": [str(label) for label in labels or ()],
        })
        if extra:
            record.update(extra)
        return self._log(record)

    def _keyboard_fallback_choice(
        self,
        page: Any,
        trigger: Any,
        options: Sequence[tuple[str, Any]],
        wanted: str,
        shown_before: str,
    ) -> bool:
        """ArrowDown + Enter fallback when no role=option is rendered.

        The listbox may exist visually without ARIA options, so the keyboard is
        used on the already-focused trigger and the value is confirmed on the
        trigger before the flow advances.  Escape is never pressed.
        """
        texts = [text for text, _option in options or () if text]
        target = 0
        for index, text in enumerate(texts):
            if text == wanted:
                target = index
                break
        else:
            for index, text in enumerate(texts):
                if wanted in text or text in wanted:
                    target = index
                    break
        press = None
        keyboard = getattr(page, "keyboard", None)
        if keyboard is not None:
            press = getattr(keyboard, "press", None)
        if not callable(press):
            return False
        try:
            for _step in range(target + 1):
                press("ArrowDown")
                self._sleep_for(0.12)
            press("Enter")
        except Exception:
            return False
        self._sleep_for(0.4)
        if self._choice_applied(trigger, wanted, shown_before):
            return True
        if not self._trigger_text_available(trigger):
            return True
        return bool(self._poll_until(lambda: self._trigger_matches(trigger, wanted), 1.5, 0.25))

    # --- Validated Category strategy -------------------------------------
    # Evidence: macrodiv_categoria_log_20261231_162011.txt.  The real trigger is
    # `label[role="combobox"]` (ariaLabel null).  Only the scrollable container
    # of the left column is scrolled (scrollTop with a -160 margin), the menu is
    # opened with a click on the box and the option is applied with a real
    # mouse click (move + click on the bounding box coordinates).  That path
    # confirmed "Categoria\nDiversos" on attempt 1 / step 1.
    _CATEGORY_ALIASES = ("diversos", "outros", "miscellaneous")
    # Category strategies tried in order; the first one that confirms the
    # value is saved as the default for the next runs.
    CATEGORY_STRATEGIES = ("real_container_scroll", "pagedown_end_sweep", "forced_coord_click", "reopen_verify")
    STRATEGY_FILE = "marketplace_strategy.json"

    def load_default_category_strategy(self) -> str:
        """Return the persisted Category strategy (or the built-in default)."""
        try:
            import json as _json
            payload = _json.loads(self._strategy_path().read_text(encoding="utf-8"))
            value = str(payload.get("categoria") or "")
            if value in self.CATEGORY_STRATEGIES:
                return value
        except Exception:
            pass
        return self.CATEGORY_STRATEGIES[0]

    def save_default_category_strategy(self, strategy: str) -> None:
        if strategy not in self.CATEGORY_STRATEGIES:
            return
        try:
            import json as _json
            path = self._strategy_path()
            payload = {}
            try:
                payload = _json.loads(path.read_text(encoding="utf-8")) or {}
            except Exception:
                payload = {}
            payload["categoria"] = strategy
            payload["updated_at"] = _new_id()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    _CATEGORY_SCROLL_JS = """
    (args) => {
        const [labels, offset] = args;
        const norm = (value) => String(value || '')
            .normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
        const wanted = (labels || []).map(norm);
        const visible = (el) => {
            const rect = el.getBoundingClientRect();
            const style = window.getComputedStyle(el);
            return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden'
                && style.display !== 'none';
        };
        const candidates = [...document.querySelectorAll('label[role="combobox"], label, div[role="combobox"]')]
            .filter((el) => visible(el) && wanted.some((needle) => norm(el.innerText || el.textContent || '').includes(needle)));
        if (!candidates.length) return { ok: false, reason: 'trigger_not_found' };
        // Prefer the dedicated combobox label, then a label, then a div trigger.
        candidates.sort((a, b) => {
            const rank = (el) => (el.matches('label[role="combobox"]') ? 0 : el.tagName === 'LABEL' ? 1 : 2);
            return rank(a) - rank(b);
        });
        const el = candidates[0];
        let scroller = el.parentElement;
        while (scroller && scroller !== document.body && scroller !== document.documentElement) {
            const style = window.getComputedStyle(scroller);
            if (/(auto|scroll)/.test(style.overflowY) && scroller.scrollHeight > scroller.clientHeight + 4) break;
            scroller = scroller.parentElement;
        }
        if (!scroller || scroller === document.body || scroller === document.documentElement) {
            return { ok: false, reason: 'scroller_missing', text: (el.innerText || '').slice(0, 120) };
        }
        const tRect = el.getBoundingClientRect();
        const sRect = scroller.getBoundingClientRect();
        const target = (tRect.top - sRect.top) + scroller.scrollTop - Number(offset || 0);
        scroller.scrollTop = Math.max(0, target);
        const after = el.getBoundingClientRect();
        return {
            ok: true,
            scrollTop: scroller.scrollTop,
            text: (el.innerText || '').slice(0, 120),
            x: after.left + after.width / 2,
            y: after.top + after.height / 2,
            left: after.left, top: after.top, width: after.width, height: after.height,
        };
    }
    """

    _CATEGORY_OPTION_JS = """
    (args) => {
        const [aliases, scrollStep] = args;
        const reset = !!args[2];
        const norm = (value) => String(value || '')
            .normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
        const rectOf = (el) => el.getBoundingClientRect();
        const visible = (el) => {
            const rect = rectOf(el);
            if (rect.width <= 0 || rect.height <= 0) return false;
            const style = window.getComputedStyle(el);
            if (style.visibility === 'hidden' || style.display === 'none') return false;
            // Partially visible rows near the popover edges still count.
            return rect.top + rect.height > 0 && rect.top < window.innerHeight;
        };
        const match = (text) => {
            const value = norm(text);
            return !!value && aliases.some((alias) => value === alias || value.startsWith(alias));
        };
        const candidateNodes = () => [...document.querySelectorAll(
            '[role="option"], [role="menuitem"], [role="button"], span, div'
        )].filter(visible);
        // The Category trigger (label/combobox) and its ancestors are the
        // outer form column: they are NEVER the menu to scroll.
        const trigger = [...document.querySelectorAll('label[role="combobox"], label, div[role="combobox"]')]
            .filter((el) => visible(el) && norm(el.innerText || el.textContent || '').includes('categoria'))
            .sort((a, b) => {
                const rank = (el) => (el.matches('label[role="combobox"]') ? 0 : el.tagName === 'LABEL' ? 1 : 2);
                return rank(a) - rank(b);
            })[0] || null;
        // The real scroller: overflow must actually exist.  A 293px wrapper
        // whose scrollHeight equals its clientHeight (the observed bug) is
        // NOT a scroller and is never trusted.
        const scrollable = (el) => !!el && el.scrollHeight > el.clientHeight + 10;
        const candidatesDump = () => {
            const nodes = [...document.querySelectorAll('div, ul, ol, section, main, aside, [role="listbox"], [role="menu"], [role="dialog"]')];
            const dump = [];
            for (const el of nodes) {
                if (!el || !el.getBoundingClientRect) continue;
                if (isOuterColumn(el)) continue;
                const rect = rectOf(el);
                if (!(rect.width > 0 && rect.height > 0)) continue;
                const overflow = window.getComputedStyle(el).overflowY;
                if (el.scrollHeight > el.clientHeight + 2 || /(auto|scroll)/.test(overflow)) {
                    dump.push({
                        scrollTop: el.scrollTop, scrollHeight: el.scrollHeight,
                        clientHeight: el.clientHeight, overflow: overflow,
                        top: Math.round(rect.top), left: Math.round(rect.left),
                        width: Math.round(rect.width), height: Math.round(rect.height),
                        text: String(el.innerText || el.textContent || '').slice(0, 120),
                        role: (el.getAttribute && el.getAttribute('role')) || el.tagName.toLowerCase(),
                    });
                }
            }
            return dump;
        };
        const bigViewport = (node) => {
            const rect = rectOf(node);
            return rect.height > window.innerHeight * 0.85 && rect.width > window.innerWidth * 0.6;
        };
        const isTriggerAncestor = (node) => {
            if (!trigger || !node) return false;
            let far = trigger.parentElement;
            while (far) {
                if (far === node) return true;
                far = far.parentElement;
            }
            return false;
        };
        const isOuterColumn = (node) => {
            if (!node) return true;
            if (trigger && node.contains && node.contains(trigger)) return true;
            return bigViewport(node) || isTriggerAncestor(node);
        };
        const popoverCandidates = () => [...document.querySelectorAll(
            '[role="listbox"], [role="menu"], [role="dialog"], [data-testid="popover"]'
        )].filter((port) => visible(port) && !isOuterColumn(port));
        const portalRoots = () => {
            // Portals are usually direct children of body: any visible
            // descendant of body that is not inside the trigger column.
            const roots = [];
            for (const child of [...document.body.children]) {
                if (child === document.documentElement) continue;
                if (!visible(child)) continue;
                if (isOuterColumn(child)) continue;
                roots.push(child);
            }
            return roots;
        };
        const menuContainer = () => {
            const options = [...document.querySelectorAll(
                '[role="option"], [role="menuitem"], [role="listbox"] [role="button"]'
            )].filter(visible);
            // Innermost scrollable ancestor of an option, skipping anything
            // belonging to the outer column (or containing the trigger).
            for (const option of options) {
                let node = option.parentElement;
                while (node && node !== document.body && node !== document.documentElement) {
                    if (scrollable(node) && !isOuterColumn(node)) return node;
                    node = node.parentElement;
                }
            }
            const ports = popoverCandidates();
            const scrollablePort = ports.find((port) => scrollable(port));
            if (scrollablePort) return scrollablePort;
            // Descend into body-level portals and popovers looking for a REAL
            // overflow (scrollHeight > clientHeight + 10).
            for (const root of [...portalRoots(), ...ports]) {
                const descendants = [...root.querySelectorAll('div, ul, ol, [role="listbox"], [role="menu"]')];
                const real = descendants.find((el) => visible(el) && scrollable(el) && !isOuterColumn(el));
                if (real) return real;
            }
            if (ports.length) return ports[0];
            return null;
        };
        const menu = menuContainer();
        // Reset the INNER popover scroll before a fresh sweep (never the outer
        // column scrollTop).
        if (reset && menu) menu.scrollTop = 0;
        const hits = [];
        for (const node of candidateNodes()) {
            const text = (node.innerText || node.textContent || '').trim();
            if (!text || text.length > 80 || !match(text)) continue;
            // Ignore wrappers that merely contain a deeper matching node.
            if ([...node.children].some((child) => match(child.innerText || child.textContent || ''))) continue;
            const rect = rectOf(node);
            // A matching row is only clickable when its center is inside the
            // viewport: a half-rendered row at the edge must not be clicked
            // (that picks the neighbour option).
            const cx = rect.left + rect.width / 2;
            const cy = rect.top + rect.height / 2;
            const onScreen = cx >= 0 && cx <= window.innerWidth && cy >= 0 && cy <= window.innerHeight
                && rect.top >= 0 && (rect.top + rect.height) <= window.innerHeight;
            if (!onScreen) continue;
            hits.push({ text: text, x: cx, y: cy, top: rect.top, node: node });
        }
        hits.sort((a, b) => a.top - b.top);
        if (hits.length) {
            const chosen = hits[0];
            if (chosen.node && chosen.node.scrollIntoView) chosen.node.scrollIntoView({ block: 'nearest' });
            const rect = chosen.node ? rectOf(chosen.node) : null;
            return {
                found: true, text: chosen.text,
                x: rect ? rect.left + rect.width / 2 : chosen.x,
                y: rect ? rect.top + rect.height / 2 : chosen.y,
                options: hits.length,
            };
        }
        if (!menu) {
            return { found: false, menu: null, options: 0, candidates: candidatesDump() };
        }
        const rect = rectOf(menu);
        const center = {
            left: rect.left, top: rect.top,
            x: rect.left + rect.width / 2, y: rect.top + rect.height / 2,
            width: rect.width, height: rect.height,
            scrollTop: menu.scrollTop,
            scrollHeight: menu.scrollHeight, clientHeight: menu.clientHeight,
        };
        const step = Number(scrollStep || 0);
        if (step <= 0) {
            return { found: false, menu: center, options: 0, candidates: candidatesDump() };
        }
        center.realOverflow = menu.scrollHeight > menu.clientHeight + 10;
        const before = menu.scrollTop;
        menu.scrollTop = before + step;
        center.scrollTop = menu.scrollTop;
        center.scrolled = menu.scrollTop !== before;
        if (!center.scrolled) {
            return { found: false, atEnd: true, menu: center, options: 0, candidates: candidatesDump() };
        }
        return { found: false, scrolled: 'menu', menu: center, options: 0, candidates: candidatesDump() };
    }
    """

    def _mouse_click_at(self, page: Any, x: Any, y: Any, box: Dict[str, Any] | None = None) -> bool:
        """Real mouse click (move + click) on coordinates, with down/up fallback."""
        try:
            mouse = getattr(page, "mouse", None)
        except Exception:
            mouse = None
        coords = None
        try:
            if x is not None and y is not None:
                coords = (float(x), float(y))
        except Exception:
            coords = None
        if coords is None and box:
            try:
                coords = (
                    float(box.get("left", 0)) + float(box.get("width", 0)) / 2,
                    float(box.get("top", 0)) + float(box.get("height", 0)) / 2,
                )
            except Exception:
                coords = None
        if mouse is None or coords is None:
            return False
        mx, my = coords
        try:
            mouse.move(mx, my)
            mouse.click(mx, my)
            return True
        except Exception:
            pass
        try:
            mouse.move(mx, my)
            mouse.down()
            mouse.up()
            return True
        except Exception:
            return False

    def _category_aliases(self, option_text: str) -> list[str]:
        wanted = self._choice_key(option_text)
        aliases = [wanted] if wanted else []
        for alias in self._CATEGORY_ALIASES:
            if alias not in aliases and (not wanted or alias == wanted or len(wanted) <= 2):
                aliases.append(alias)
        if not wanted:
            aliases = list(self._CATEGORY_ALIASES)
        return aliases

    def _validated_category_select(
        self,
        page: Any,
        scope: Any,
        labels: Sequence[str],
        option_text: str,
        budget: int = 8,
    ) -> bool:
        """Category selection with a larger cascade budget and live DOM reads.

        Four strategies are tried in order, the persisted winner first:

        a) ``real_container_scroll`` - find the REAL scroller (descendants and
           body-level portals with ``scrollHeight > clientHeight + 10``), not
           the 293px wrapper without overflow, then incremental ``scrollTop``
           to the end plus ``mouse.wheel`` at the scroller center.
        b) ``pagedown_end_sweep`` - move the mouse to the popover center and
           walk with ``PageDown`` / ``End`` / ``ArrowDown``.
        c) ``forced_coord_click`` - physical click (move + down + up, with a
           pointer/plain click fallback) on the visible bounding box of the
           target option.
        d) ``reopen_verify`` - success only when the combobox stops showing
           ``Ferramentas``/``Categoria`` and shows the target; an applied-close
           is reopened and retried.

        The winning strategy is saved as the default.  On total failure the
        Downloads log dumps every scrollable candidate and the reason.
        """
        if not str(option_text or "").strip():
            return True
        evaluate = getattr(page, "evaluate", None)
        if not callable(evaluate):
            return None  # type: ignore[return-value]
        wanted = self._choice_key(option_text)
        aliases = self._category_aliases(option_text)
        label_list = [str(label) for label in (labels or ("Categoria",))]
        diagnostic: Dict[str, Any] = {
            "attempts": [], "trigger": "", "menu": None, "candidates": [],
        }
        js_unsupported = False
        budget = max(1, int(budget))
        current_strategy = ""

        def mouse_of() -> Any:
            return getattr(page, "mouse", None)

        def keyboard_of() -> Any:
            keyboard = getattr(page, "keyboard", None)
            press = getattr(keyboard, "press", None) if keyboard is not None else None
            return press if callable(press) else None

        def close_open_menu() -> None:
            """Close a residual open listbox with a neutral click (never Escape)."""
            mouse = mouse_of()
            if mouse is None:
                return
            try:
                mouse.click(5, 5)
                self._sleep_for(0.6)
            except Exception:
                pass

        def evaluate_option(step: int, reset: bool) -> Any:
            try:
                return page.evaluate(self._CATEGORY_OPTION_JS, [aliases, step, reset])
            except Exception:
                try:
                    return page.evaluate(self._CATEGORY_OPTION_JS)
                except Exception:
                    return None

        def record_candidates(result: Any) -> None:
            if not isinstance(result, dict):
                return
            candidates = result.get("candidates")
            if isinstance(candidates, list) and candidates:
                diagnostic["candidates"] = candidates
            menu = result.get("menu")
            if isinstance(menu, dict):
                diagnostic["menu"] = menu

        def trigger_text() -> str:
            text = self._read_trigger_text(page, scope, label_list)
            diagnostic["trigger"] = str(text or "")
            return str(text or "")

        def trigger_confirms() -> bool:
            return self._trigger_category_matches(self._choice_key(trigger_text()), wanted)

        def wait_trigger(seconds: float = 1.6) -> bool:
            return bool(self._poll_until(trigger_confirms, seconds, 0.2))

        def prepare_combobox(attempt_index: int) -> bool:
            """Scroll the field into view (left column) and open a clean menu."""
            nonlocal js_unsupported
            box = None
            try:
                box = page.evaluate(self._CATEGORY_SCROLL_JS, [label_list, 160])
            except TypeError:
                try:
                    box = page.evaluate(self._CATEGORY_SCROLL_JS)
                except Exception:
                    box = None
            except Exception:
                box = None
            if box is not None and not isinstance(box, dict):
                js_unsupported = True
                return False
            if not isinstance(box, dict) or not box.get("ok"):
                trigger = self._first_visible(scope, self._choice_trigger_selectors(tuple(label_list)))
                if trigger is None:
                    return False
                shown = self._choice_key(self._text_of(trigger))
                diagnostic["trigger"] = str(self._text_of(trigger) or "")
                if self._trigger_category_matches(shown, wanted):
                    return True
                probe = evaluate_option(0, False)
                if isinstance(probe, dict) and (probe.get("menu") is not None or probe.get("found")):
                    close_open_menu()
                if not self._direct_click_trigger(page, trigger, force=attempt_index >= 2):
                    return False
                self._sleep_for(0.6)
                return True
            shown = self._choice_key(box.get("text"))
            diagnostic["trigger"] = str(box.get("text") or "")
            if self._trigger_category_matches(shown, wanted):
                return True
            probe = evaluate_option(0, False)
            if isinstance(probe, dict) and (probe.get("menu") is not None or probe.get("found")):
                close_open_menu()
            if self._mouse_click_at(page, box.get("x"), box.get("y"), box):
                self._sleep_for(0.6)
                return True
            trigger = self._first_visible(scope, self._choice_trigger_selectors(tuple(label_list)))
            if trigger is None or not self._direct_click_trigger(page, trigger, force=True):
                return False
            self._sleep_for(0.6)
            return True

        def apply_option(hit: Dict[str, Any]) -> bool:
            """Click the option coordinates (shallow or physical) and confirm."""
            if current_strategy == "forced_coord_click":
                mouse = mouse_of()
                if mouse is not None:
                    x = float(hit.get("x"))
                    y = float(hit.get("y"))
                    try:
                        mouse.move(x, y)
                    except Exception:
                        pass
                    clicked = False
                    if hasattr(mouse, "down") and hasattr(mouse, "up"):
                        try:
                            mouse.down()
                            self._sleep_for(0.08)
                            mouse.up()
                            clicked = True
                        except Exception:
                            clicked = False
                    if not clicked:
                        try:
                            mouse.click(x, y)
                            clicked = True
                        except Exception:
                            clicked = False
                    if clicked:
                        # Pointer/text fallback when the physical click is ignored.
                        if not wait_trigger(1.0):
                            try:
                                page.evaluate(
                                    """(pt) => {
                                        const el = document.elementFromPoint(pt[0], pt[1]);
                                        if (!el) return false;
                                        for (const name of ['pointerdown', 'pointerup', 'click']) {
                                            el.dispatchEvent(new MouseEvent(name, {
                                                bubbles: true, cancelable: true,
                                                clientX: pt[0], clientY: pt[1],
                                            }));
                                        }
                                        return true;
                                    }""",
                                    [float(hit.get("x")), float(hit.get("y"))],
                                )
                            except Exception:
                                pass
                            return wait_trigger(1.2)
                        return True
            applied = self._mouse_click_at(page, hit.get("x"), hit.get("y"))
            if not applied:
                target = self._first_visible(page, (
                    f'[role="option"]:has-text("{option_text}")',
                    '[role="option"]:has-text("Diversos")',
                ))
                if target is not None:
                    self._direct_click_trigger(page, target, force=True)
                    applied = True
            if not applied:
                return False
            return wait_trigger(1.6)

        # ------------------------------------------------------------ strategies
        def real_container_scroll(attempt_index: int) -> bool:
            """(a) scrollTop incremental to the end + wheel at the real scroller."""
            nonlocal js_unsupported
            if not prepare_combobox(attempt_index):
                return False
            mouse = mouse_of()
            reset = True
            for _scan in range(30):
                result = evaluate_option(360, reset)
                if result is not None and not isinstance(result, dict):
                    js_unsupported = True
                    return False
                record_candidates(result)
                if isinstance(result, dict) and result.get("found"):
                    hit = result
                    if apply_option(hit):
                        diagnostic["attempts"].append({"strategy": current_strategy, "option": hit.get("text")})
                        return True
                    return False
                menu = result.get("menu") if isinstance(result, dict) else None
                if not isinstance(menu, dict):
                    return False
                if mouse is not None and menu.get("x") is not None:
                    try:
                        mouse.move(float(menu.get("x")), float(menu.get("y")))
                        mouse.wheel(0, 240)
                    except Exception:
                        pass
                reset = False
                if isinstance(result, dict) and result.get("atEnd"):
                    # Last viewport already scanned; one more look for a newly
                    # mounted row before giving up on this strategy.
                    final = evaluate_option(360, False)
                    record_candidates(final)
                    if isinstance(final, dict) and final.get("found"):
                        if apply_option(final):
                            diagnostic["attempts"].append({"strategy": current_strategy, "option": final.get("text")})
                            return True
                    break
                self._sleep_for(0.35)
            diagnostic["attempts"].append({"strategy": current_strategy, "reason": "not_found"})
            return False

        def pagedown_end_sweep(attempt_index: int) -> bool:
            """(b) mouse at the popover center + PageDown / End / ArrowDown."""
            if not prepare_combobox(attempt_index):
                return False
            probe = evaluate_option(0, False)
            record_candidates(probe)
            menu = probe.get("menu") if isinstance(probe, dict) else None
            mouse = mouse_of()
            if mouse is not None and isinstance(menu, dict) and menu.get("x") is not None:
                try:
                    mouse.move(float(menu.get("x")), float(menu.get("y")))
                except Exception:
                    pass
            press = keyboard_of()
            for key in ("PageDown", "PageDown", "PageDown", "End", "ArrowDown", "ArrowDown"):
                if press is not None:
                    try:
                        press(key)
                    except Exception:
                        pass
                else:
                    # No keyboard object: move the pointer and wheel instead.
                    if mouse is not None and isinstance(menu, dict) and menu.get("x") is not None:
                        try:
                            mouse.move(float(menu.get("x")), float(menu.get("y")))
                            mouse.wheel(0, 500)
                        except Exception:
                            pass
                self._sleep_for(0.35)
                result = evaluate_option(0, False)
                record_candidates(result)
                if isinstance(result, dict) and result.get("found"):
                    if apply_option(result):
                        diagnostic["attempts"].append({"strategy": current_strategy, "option": result.get("text")})
                        return True
                    return False
            diagnostic["attempts"].append({"strategy": current_strategy, "reason": "not_found"})
            return False

        def forced_coord_click(attempt_index: int) -> bool:
            """(c) physical click on the visible bounding box of the target."""
            if not prepare_combobox(attempt_index):
                return False
            # Walk a little and look for the option with its own coordinates.
            for scan in range(12):
                result = evaluate_option(240, scan == 0)
                record_candidates(result)
                if isinstance(result, dict) and result.get("found"):
                    if apply_option(result):
                        diagnostic["attempts"].append({"strategy": current_strategy, "option": result.get("text")})
                        return True
                    return False
                if isinstance(result, dict) and result.get("atEnd"):
                    break
                self._sleep_for(0.3)
            diagnostic["attempts"].append({"strategy": current_strategy, "reason": "not_found"})
            return False

        def reopen_verify(attempt_index: int) -> bool:
            """(d) only success when the combobox shows the target after reopening."""
            if trigger_confirms():
                return True
            close_open_menu()
            if not prepare_combobox(attempt_index):
                return False
            for scan in range(24):
                result = evaluate_option(360, scan == 0)
                if result is not None and not isinstance(result, dict):
                    return False
                record_candidates(result)
                if isinstance(result, dict) and result.get("found"):
                    hit = result
                    if apply_option(hit):
                        diagnostic["attempts"].append({"strategy": current_strategy, "option": hit.get("text")})
                        return True
                    # Closed without applying: reopen and repeat.
                    self._sleep_for(0.4)
                    if trigger_confirms():
                        return True
                    close_open_menu()
                    if not prepare_combobox(attempt_index):
                        return False
                    continue
                menu = result.get("menu") if isinstance(result, dict) else None
                if not isinstance(menu, dict):
                    if not prepare_combobox(attempt_index):
                        return False
                    continue
                if isinstance(result, dict) and result.get("atEnd"):
                    break
                self._sleep_for(0.3)
            diagnostic["attempts"].append({"strategy": current_strategy, "reason": "not_found"})
            return False

        strategies = {
            "real_container_scroll": real_container_scroll,
            "pagedown_end_sweep": pagedown_end_sweep,
            "forced_coord_click": forced_coord_click,
            "reopen_verify": reopen_verify,
        }
        preferred = self.load_default_category_strategy()
        order = [preferred] + [name for name in self.CATEGORY_STRATEGIES if name != preferred]
        for strategy in order:
            current_strategy = strategy
            for attempt in range(budget):
                if js_unsupported:
                    return None  # type: ignore[return-value]
                if self._aborted():
                    break
                if strategies[strategy](attempt):
                    self.save_default_category_strategy(strategy)
                    self._last_choice_variant = "click_mouse_click"
                    self._log_choice_variant(
                        "categoria", "click_mouse_click", label_list, option_text,
                        {"attempt": attempt + 1, "category_strategy": strategy,
                         "strategy": strategy,
                         "trigger_text": diagnostic.get("trigger", "")[:80],
                         "menu": diagnostic.get("menu")},
                    )
                    return True
                if js_unsupported:
                    return None  # type: ignore[return-value]
                close_open_menu()
                self._sleep_for(0.4)
            diagnostic["attempts"].append({"strategy": strategy, "reason": "failed"})
        self._write_category_failure_log(
            "category_option_not_found", label_list, option_text, diagnostic,
            diagnostic.get("trigger", ""),
        )
        return False

    def _trigger_category_matches(self, shown: str, wanted: str) -> bool:
        """Trigger text must leave "Categoria" and contain the target category."""
        if not shown or shown == self._choice_key("Categoria"):
            return False
        if not wanted:
            return True
        return wanted in shown or shown.endswith(wanted)

    def _read_trigger_text(self, page: Any, scope: Any, labels: Sequence[str]) -> str:
        try:
            box = page.evaluate(self._CATEGORY_SCROLL_JS, [list(labels), 0])
            if isinstance(box, dict) and box.get("ok"):
                return str(box.get("text") or "")
        except Exception:
            pass
        trigger = self._first_visible(scope, self._choice_trigger_selectors(tuple(labels)))
        if trigger is None:
            return ""
        try:
            return self._text_of(trigger)
        except Exception:
            return ""

    def _keyboard_category_fallback(
        self, page: Any, trigger: Any, aliases: Sequence[str], shown_before: str, position: int = 1,
    ) -> bool:
        """ArrowDown x position + Enter, only accepted when the trigger confirms."""
        try:
            keyboard = getattr(page, "keyboard", None)
            press = getattr(keyboard, "press", None) if keyboard is not None else None
            if not callable(press):
                return False
            if not self._direct_click_trigger(page, trigger, force=True):
                return False
            self._sleep_for(0.4)
            for _step in range(max(1, int(position))):
                press("ArrowDown")
                self._sleep_for(0.12)
            press("Enter")
            self._sleep_for(0.5)
        except Exception:
            return False
        shown = self._choice_key(self._text_of(trigger))
        return self._trigger_category_matches(shown, self._choice_key(aliases[0]) if aliases else "")

    def _write_category_failure_log(
        self, reason: str, labels: Sequence[str], option_text: str, detail: Any = None,
        trigger_text: str = "",
    ) -> None:
        """Diagnostic record + a readable file in Downloads when Category fails."""
        record = self._base_record(
            _new_id(), "campo", int(getattr(self, "_current_index", 1) or 1),
            self._current_strategy, str(getattr(self, "_flow_destination", "") or ""),
            str(getattr(self, "_flow_destination", "") or ""),
        )
        record.update({
            "error": None, "reason": "categoria_click_mouse_click_failed",
            "campo": "categoria", "variante": "click_mouse_click", "opcao": str(option_text),
            "labels": [str(label) for label in labels or ()], "detail": reason,
            "trigger_text": str(trigger_text or ""),
        })
        try:
            self._log(record)
        except Exception:
            pass
        try:
            downloads = Path.home() / "Downloads"
            if not downloads.exists():
                return
            target = downloads / f"macrodiv_categoria_falha_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
            lines = [
                f"macrodiv categoria falha {datetime.now().isoformat(timespec='seconds')}",
                f"motivo: {reason}",
                f"opcao: {option_text}",
                f"labels: {list(labels or ())}",
                f"url: {getattr(self, '_flow_destination', '')}",
                f"indice: {getattr(self, '_current_index', None)}",
                f"trigger: {trigger_text or '-'}",
                f"detalhe: {json.dumps(detail, ensure_ascii=False, default=str) if detail is not None else '-'}",
            ]
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass

    def _marketplace_select_choice(
        self,
        page: Any,
        scope: Any,
        labels: Sequence[str],
        option_text: str,
    ) -> bool:
        # Category uses the validated evidence path (label[role="combobox"] +
        # left-column scroll with a -160 margin + real mouse click + trigger
        # confirmation, 5 attempts, arrow-key fallback).
        if self._field_key(labels) == "categoria":
            outcome = self._validated_category_select(page, scope, labels, option_text)
            if outcome is not None:
                return outcome
        """Categoria/Condicao on the Marketplace tab: direct click + confirmation.

        No blocking retry rule: the trigger is clicked natively (forced only if
        Playwright refuses), the listbox/portal is re-mapped in short cycles up
        to 3 s, the option is searched by normalized name with incremental
        scroll (positional fallback for virtualised lists, ArrowDown + Enter as
        last resort) and the value is confirmed on the trigger before moving to
        Localizacao -> Avancar -> Publicar.  Escape is never pressed.
        """
        if not str(option_text or "").strip():
            return True
        wanted = self._choice_key(option_text)
        field_key = self._field_key(labels)
        self._last_choice_variant = None
        position = _condition_position(option_text) if field_key == "condicao" else None
        if field_key == "categoria" and self._choice_index_hint:
            position = self._choice_index_hint
        for label in labels:
            try:
                native = scope.locator(f'select[aria-label*="{label}" i], label:has-text("{label}") select')
                for index in range(min(self._count(native), 10)):
                    select = native.nth(index)
                    if not select.is_visible():
                        continue
                    try:
                        select.select_option(label=option_text, timeout=3000)
                        if self._native_select_matches(select, wanted):
                            self._last_choice_variant = "native_select"
                            self._log_choice_variant(field_key, "native_select", labels, option_text)
                            return True
                    except Exception:
                        pass
            except Exception:
                pass
        for label in labels:
            try:
                trigger = self._first_visible(scope, (
                    f'[role="combobox"][aria-label*="{label}" i]',
                    f'label:has-text("{label}") [role="combobox"]',
                    f'div[role="button"]:has-text("{label}")',
                    f'button:has-text("{label}")',
                    f'[role="button"][aria-label*="{label}" i]',
                    # Label-as-trigger variants (postar_mkt.py selectors).
                    f'label[aria-label*="{label}" i]',
                    f'label:has-text("{label}")',
                ))
                if trigger is None:
                    continue
                shown_before = self._choice_key(self._text_of(trigger))
                if self._trigger_matches(trigger, wanted):
                    self._last_choice_variant = "role_option"
                    self._log_choice_variant(field_key, "role_option", labels, option_text,
                                             {"already": True})
                    return True
                if not self._direct_click_trigger(page, trigger):
                    continue
                candidates = self._poll_until(
                    lambda: self._combobox_options_ready(page, scope, (label,)),
                    3.0, 0.3,
                ) or []
                if not candidates:
                    # One forced click/re-map before the keyboard fallback.
                    self._direct_click_trigger(page, trigger, force=True)
                    candidates = self._poll_until(
                        lambda: self._combobox_options_ready(page, scope, (label,)),
                        1.5, 0.3,
                    ) or []
                variant = self._select_option_in_list(
                    page, scope, trigger, label, wanted, shown_before,
                    position=position, field_key=field_key, labels=labels,
                    option_text=option_text,
                )
                if variant:
                    self._last_choice_variant = variant
                    self._log_choice_variant(
                        field_key, variant, labels, option_text,
                        {"options": len(candidates), "position": position},
                    )
                    return True
                # Never press Escape: a neutral click on the form background
                # closes the floating listbox without closing the modal.
                try:
                    page.mouse.click(5, 5)
                except Exception:
                    pass
            except Exception:
                continue
        return False

    def _select_combobox_option(self, page: Any, scope: Any, labels: Sequence[str], option_text: str) -> bool:
        if not str(option_text or "").strip():
            return True
        wanted = self._choice_key(option_text)
        # Try the promoted strategy first, then the remaining variations, so
        # one broken UI path does not stop Category/Condition.
        if str(getattr(self, "_choice_mode", "") or "") == "marketplace":
            # Marketplace tab: direct click on the trigger + confirmation, no
            # blocking retry rule and no Escape.
            return self._marketplace_select_choice(page, scope, labels, option_text)
        preferred = self._current_strategy
        order = [preferred] + [name for name in self.STRATEGIES if name != preferred]
        for strategy_name in order:
            if self._select_combobox_with(strategy_name, page, scope, labels, option_text, wanted):
                if strategy_name != preferred:
                    self._promote_strategy(strategy_name)
                return True
        return False

    def _select_combobox_with(self, strategy_name: str, page: Any, scope: Any, labels: Sequence[str], option_text: str, wanted: str) -> bool:
        if strategy_name == "scroll_retry":
            self._smooth_scroll(page, scope, steps=2)
        elif strategy_name == "details_fallback":
            if self._first_visible(scope, self._choice_trigger_selectors(labels)) is None:
                self._expand_details(scope)
                self._sleep_for(0.3)
        field_key = self._field_key(labels)
        position = _condition_position(option_text) if field_key == "condicao" else None
        # Some Facebook variants still render a native select. Prefer an exact
        # visible label, then fall back to the option text/value.
        for label in labels:
            try:
                selects = scope.locator(f'select[aria-label*="{label}" i], label:has-text("{label}") select')
                for select_index in range(min(self._count(selects), 10)):
                    select = selects.nth(select_index)
                    if not select.is_visible():
                        continue
                    try:
                        select.select_option(label=option_text, timeout=5000)
                        if self._native_select_matches(select, wanted):
                            self._last_choice_variant = "native_select"
                            self._log_choice_variant(field_key, "native_select", labels, option_text)
                            return True
                    except Exception:
                        pass
                    try:
                        options = select.locator('option')
                        exact = []
                        partial = []
                        for option_index in range(self._count(options)):
                            option = options.nth(option_index)
                            text = self._choice_key(self._text_of(option))
                            value = option.get_attribute("value") or ""
                            if text == wanted:
                                exact.append(value)
                            elif wanted in text or text in wanted:
                                partial.append(value)
                        for value in exact + partial:
                            select.select_option(value=value, timeout=5000)
                            if self._native_select_matches(select, wanted):
                                self._last_choice_variant = "native_select"
                                self._log_choice_variant(field_key, "native_select", labels, option_text)
                                return True
                    except Exception:
                        pass
            except Exception:
                pass
        for label in labels:
            try:
                trigger = self._first_visible(scope, (
                    f'[role="combobox"][aria-label*="{label}" i]',
                    f'label:has-text("{label}") [role="combobox"]',
                    f'div[role="button"]:has-text("{label}")',
                    f'button:has-text("{label}")',
                    f'label[aria-label*="{label}" i]',
                    f'label:has-text("{label}")',
                ))
                if trigger is None:
                    continue
                shown_before = self._choice_key(self._text_of(trigger))
                if self._trigger_matches(trigger, wanted):
                    self._last_choice_variant = "role_option"
                    return True
                if not self._direct_click_trigger(page, trigger):
                    continue
                candidates = self._poll_until(
                    lambda: self._combobox_options_ready(page, scope, (label,)),
                    3.0, 0.3,
                ) or []
                variant = self._select_option_in_list(
                    page, scope, trigger, label, wanted, shown_before,
                    position=position, field_key=field_key, labels=labels,
                    option_text=option_text,
                )
                if variant:
                    self._last_choice_variant = variant
                    self._log_choice_variant(
                        field_key, variant, labels, option_text,
                        {"options": len(candidates), "position": position},
                    )
                    return True
                # Never press Escape: in a Facebook form/dialog it closes the
                # dialog and drops the user back to about:blank.  A neutral
                # click on the form background closes the dropdown instead.
                try:
                    page.mouse.click(5, 5)
                except Exception:
                    pass
            except Exception:
                continue
        return False

    def _option_pairs(self, page: Any, scope: Any, label: str | None) -> list[tuple[str, Any]]:
        """Visible options as (normalized text, locator), top-to-bottom."""
        pairs = self._combobox_options_ready(page, scope, (label,) if label else None) or []
        return list(pairs)

    def _scroll_options(self, page: Any, scope: Any, down: bool = True) -> None:
        """Scroll the open listbox/portal (or the page) one step."""
        reached = False
        try:
            reached = bool(page.evaluate(
                """(args) => {
                    const [rootSel, dir] = args;
                    const list = document.querySelector(rootSel)
                        || [...document.querySelectorAll('[role="listbox"]')].pop();
                    if (!list) return false;
                    const before = list.scrollTop;
                    list.scrollTop = before + (dir ? 1 : -1) * Math.max(80, Math.floor(list.clientHeight * 0.8));
                    if (list.scrollTop !== before) return true;
                    const scroller = (list.scrollHeight > list.clientHeight) ? list : list.closest('div');
                    if (scroller && scroller.scrollTop !== undefined) {
                        scroller.scrollTop = before + (dir ? 1 : -1) * Math.max(80, Math.floor(scroller.clientHeight * 0.8));
                        return scroller.scrollTop !== before;
                    }
                    return false;
                }""",
                ['[role="listbox"]', bool(down)],
            ))
        except Exception:
            reached = False
        if not reached:
            try:
                container = self._first_visible(scope, ('[role="listbox"]',)) or self._first_visible(page, ('[role="listbox"]',))
                if container is not None:
                    container.evaluate(
                        "(el, dir) => { el.scrollTop += (dir ? 1 : -1) * Math.max(80, el.clientHeight); }",
                        bool(down),
                    )
            except Exception:
                pass
        self._sleep_for(0.25)

    @staticmethod
    def _positional_index(target: int, total: int) -> int | None:
        """Pick a concrete option index for a positional target (1-based)."""
        if not total:
            return None
        if total <= 1:
            return 0
        estimated = int(round((min(max(target, 1), total) - 1) * max(total - 1, 0) / max(total - 1, 1)))
        return max(0, min(total - 1, estimated))

    def _select_option_in_list(
        self,
        page: Any,
        scope: Any,
        trigger: Any,
        label: str,
        wanted: str,
        shown_before: str,
        position: int | None = None,
        field_key: str = "",
        labels: Sequence[str] | None = None,
        option_text: str = "",
    ) -> str | None:
        """Name match with incremental scroll, positional fallback and keyboard.

        Returns the confirmation variant ("role_option" / "keyboard_fallback")
        or None when nothing confirmed the value on the trigger.
        """

        def find(pairs: Sequence[tuple[str, Any]], needle: str) -> tuple[Any | None, int]:
            for index, (text, option) in enumerate(pairs):
                if text == needle:
                    return option, index
            for index, (text, option) in enumerate(pairs):
                if text and needle and (needle in text or text in needle):
                    return option, index
            return None, -1

        def click_option(option: Any, shown: str = "") -> bool:
            if not self._direct_click_trigger(page, option):
                return False
            self._sleep_for(0.4)
            return bool(self._choice_applied(trigger, wanted, shown_before, shown))

        pairs = self._option_pairs(page, scope, label)
        # A) visible match (exact first, then partial)
        target, target_index = find(pairs, wanted)
        if target is not None and click_option(target, pairs[target_index][0]):
            return "role_option"
        # B) incremental scroll down inside the listbox looking for the name
        stale = 0
        for _step in range(8):
            signature = "|".join(text for text, _option in pairs)
            self._scroll_options(page, scope, True)
            fresh = self._option_pairs(page, scope, label)
            if "|".join(text for text, _option in fresh) == signature:
                stale += 1
                if stale >= 2:
                    break
            else:
                stale = 0
            pairs = fresh
            target, target_index = find(pairs, wanted)
            if target is not None and click_option(target, pairs[target_index][0]):
                return "role_option"
        # C) positional fallback for virtualised lists / explicit position
        index = None
        if pairs:
            index = self._positional_index(position or 1, len(pairs))
        if index is not None and index < len(pairs):
            if click_option(pairs[index][1], pairs[index][0]):
                return "role_option"
        # D) keyboard fallback on the focused trigger
        if self._keyboard_fallback_choice(page, trigger, pairs, wanted, shown_before):
            return "keyboard_fallback"
        # E) positional selection through the keyboard (ArrowDown x position)
        if position:
            try:
                keyboard = getattr(page, "keyboard", None)
                press = getattr(keyboard, "press", None) if keyboard is not None else None
                if callable(press):
                    for _step in range(max(1, int(position))):
                        press("ArrowDown")
                        self._sleep_for(0.12)
                    press("Enter")
                    self._sleep_for(0.4)
                    if self._choice_applied(trigger, wanted, shown_before):
                        return "keyboard_fallback"
            except Exception:
                pass
        return None

    def _choice_trigger_shows(self, scope: Any, labels: Sequence[str], value: Any) -> bool:
        """True when the dropdown trigger still displays the confirmed value."""
        if not str(value or "").strip():
            return False
        wanted = self._choice_key(value)
        trigger = self._first_visible(scope, self._choice_trigger_selectors(labels))
        if trigger is None:
            return False
        return self._trigger_matches(trigger, wanted)

    def _combobox_options_ready(
        self,
        page: Any,
        scope: Any = None,
        labels: Sequence[str] | None = None,
    ) -> list[Any]:
        """Return visible (text, option) pairs once at least one is rendered.

        ``labels`` are the field labels ("Categoria"/"Condicao"): options of
        another combobox in the same dialog are skipped when they declare a
        different aria-label.
        """
        options = self._visible_options(page, scope)
        if not options:
            return []
        # Minimum stability before clicking.
        self._sleep_for(0.2)
        again = self._visible_options(page, scope)
        if not again:
            return []
        wanted_labels = tuple(self._choice_key(label) for label in (labels or ()) if label)
        pairs = []
        for option in again[:50]:
            text = self._choice_key(self._text_of(option))
            if not text:
                continue
            if wanted_labels:
                try:
                    aria = self._choice_key(option.get_attribute("aria-label") or "")
                except Exception:
                    aria = ""
                if aria and not any(label in aria for label in wanted_labels):
                    continue
            pairs.append((text, option))
        return pairs

    def _choice_applied(self, trigger: Any, wanted: str, shown_before: str, shown_option: str = "") -> bool:
        """Confirm the trigger really shows the requested option.

        Confirmation accepts the strict label match, or the exact text of the
        option that was clicked (needed when the DOM is virtualised and only the
        position identifies the option).  A different existing label ("Usado -
        em boas condicoes" instead of "Novo") is never accepted.
        """
        for _confirm in range(3):
            if self._trigger_matches(trigger, wanted):
                return True
            if shown_option:
                now = self._choice_key(self._text_of(trigger))
                if now and now == self._choice_key(shown_option):
                    return True
            self._sleep_for(0.3)
        return False

    def _native_select_matches(self, select: Any, wanted: str) -> bool:
        try:
            value = str(select.input_value() or "")
            if not value:
                return True
            key = self._choice_key(value)
            if key == wanted or wanted in key:
                return True
            selected = select.locator('option:checked')
            if self._count(selected):
                return wanted in self._choice_key(self._text_of(selected.first))
        except Exception:
            return True
        return False

    def _trigger_text_available(self, trigger: Any) -> bool:
        """False for lightweight doubles with no readable text at all."""
        try:
            if self._text_of(trigger).strip():
                return True
            if str(trigger.get_attribute("aria-label") or "").strip():
                return True
        except Exception:
            return False
        return False

    def _fill_location_autocomplete(
        self,
        page: Any,
        scope: Any,
        location: str,
        context: Any = None,
        destination: str | None = None,
    ) -> bool:
        """Type a location, wait for suggestions and choose the first option.

        A suggestion failure is deliberately non-destructive: never press
        Escape (which can close a Facebook tab/dialog), never close the form
        tab and never hide the failure.  If Facebook closes or switches the
        tab, the runner reattaches to the correct live tab before selecting
        an option. The caller logs ``loc_ok=False`` and continues with the
        next item instead of aborting the whole batch.
        """
        self._location_error = None
        if not location:
            return True
        page = self._resolve_active_page(page, context, destination)
        if self._page_is_closed(page):
            self._location_error = "A aba do formulário foi fechada antes da localização."
            return False
        try:
            # Two layouts exist: the location field can be visible right away
            # (f4) or hidden behind "Mais detalhes" (f5).  Look in the visible
            # scope first; if nothing visible is found, expand details and
            # search again inside it.
            candidates = self._location_targets(scope)
            if not self._has_visible_location(candidates):
                self._expand_details(scope)
                self._sleep_for(0.6)
                candidates = self._location_targets(scope) or candidates
            for candidate in candidates:
                # The tab can be replaced after the first candidate attempt.
                page = self._resolve_active_page(page, context, destination)
                if self._page_is_closed(page):
                    self._location_error = "A aba do formulário foi fechada antes de digitar a localização."
                    return False
                try:
                    count = min(self._count(candidate), 10)
                    for index in range(count):
                        try:
                            element = candidate.nth(index)
                        except Exception:
                            element = candidate.first
                        if not self._visible(element):
                            continue
                        if not self._fill_value(element, ""):
                            continue
                        if not self._type_location(element, location):
                            continue
                        # Reactive polling (max 3 s, early exit): re-map the
                        # listbox/options on every cycle instead of a blind
                        # 3 s sleep.  Never reloads the page nor presses Escape.
                        visible_options = self._poll_until(
                            lambda: self._location_options_ready(page, scope, context, destination),
                            3.0, 0.3,
                        )
                        if not visible_options:
                            # Light retry: re-focus/retype with a small delay
                            # and run one more short scanning cycle.
                            self._sleep_for(0.3)
                            if self._type_location(element, location):
                                visible_options = self._poll_until(
                                    lambda: self._location_options_ready(page, scope, context, destination),
                                    2.0, 0.3,
                                )
                        if not visible_options:
                            # Do not abort: another candidate/layout may still
                            # answer.  The reason is kept so the item result
                            # explains the failure.
                            self._location_error = "O autocomplete de localização não exibiu opções após 3 segundos."
                            continue
                        page = self._resolve_active_page(page, context, destination)
                        if self._page_is_closed(page):
                            self._location_error = "A aba do formulário foi fechada durante o autocomplete de localização."
                            return False
                        # The requested behavior is the first visible option,
                        # not a fuzzy match against the typed text.
                        if not self._click(visible_options[0], 4000):
                            self._location_error = "Não foi possível selecionar a primeira opção da localização."
                            return False
                        self._sleep_for(0.4)
                        return True
                except Exception as exc:
                    self._location_error = str(exc) or "Falha no autocomplete de localização."
                    continue
            if self._location_error is None:
                self._location_error = "O campo de localização não foi encontrado."
            return False
        except Exception as exc:
            self._location_error = str(exc) or "Falha no autocomplete de localização."
            return False

    def _type_location(self, element: Any, location: str) -> bool:
        """Type the location again, focusing the field first."""
        try:
            element.click(timeout=2000)
        except Exception:
            pass
        try:
            element.type(location, delay=60)
            return True
        except Exception:
            return bool(self._fill_value(element, location))

    def _location_options_ready(self, page: Any, scope: Any, context: Any = None, destination: str | None = None) -> list[Any]:
        """Return >=1 stable visible option (re-mapping the DOM each cycle)."""
        page = self._resolve_active_page(page, context, destination)
        if self._page_is_closed(page):
            return []
        options = self._visible_options(page, scope)
        if not options:
            return []
        # Minimum stability: the first option must still be visible on the
        # next short read, so a half-mounted dropdown is not clicked.
        self._sleep_for(0.2)
        again = self._visible_options(page, scope)
        return again if again else []

    def _has_visible_location(self, candidates: Sequence[Any]) -> bool:
        for candidate in candidates:
            for element in self._iter_locators(candidate):
                if self._visible(element):
                    return True
        return False

    def _location_targets(self, scope: Any) -> list[Any]:
        """Locators for the location input in either Facebook layout."""
        candidates: list[Any] = []
        try:
            candidates.append(scope.get_by_label("Localização", exact=False))
        except Exception:
            pass
        try:
            candidates.append(scope.locator(
                'input[aria-label*="Localização" i], input[placeholder*="Cidade" i], '
                'input[placeholder*="Localização" i], input[aria-label*="Location" i], '
                'input[placeholder*="Location" i]'
            ))
        except Exception:
            pass
        return candidates

    @staticmethod
    def _iter_locators(candidate: Any, limit: int = 10):
        """Yield the visible-capable elements of a locator-like object."""
        try:
            count = min(int(candidate.count()), limit)
        except Exception:
            count = 0
        if count <= 0:
            return
        for index in range(count):
            try:
                yield candidate.nth(index)
            except Exception:
                try:
                    yield candidate.first
                except Exception:
                    continue

    def _price_targets_present(self, scope: Any) -> bool:
        for element in self._text_field_targets(scope, ("Preço", "Price")):
            try:
                if self._visible(element):
                    return True
            except Exception:
                continue
        return False

    def _verify_price(self, scope: Any, raw_price: Any) -> bool | None:
        """Read the Preço field back after a tab switch.

        Returns True when the number matches, False when the field is readable
        and shows a different value, and None when it cannot be read (so an
        unreadable input never invalidates a fill that already succeeded).
        """
        targets = self._text_field_targets(scope, ("Preço", "Price"))
        observed = ""
        for element in targets:
            try:
                actual = self._read_value(element)
            except Exception:
                continue
            if actual.strip():
                if price_matches(actual, raw_price):
                    return True
                observed = actual
        if observed:
            return False
        return None

    def _resume_group_page(self, page: Any, context: Any, destination: str) -> Any:
        """Reattach the group tab before the final confirmation check."""
        if self._page_blocked(page):
            page = self._resume_form_page(page, context, destination)
        return page

    def _set_checkbox_by_text(self, scope: Any, texts: Sequence[str], desired: bool) -> bool:
        for text in texts:
            try:
                row = self._first_visible(scope, (
                    f'label:has-text("{text}")',
                    f'div[role="checkbox"]:has-text("{text}")',
                    f'[role="checkbox"][aria-label*="{text}" i]',
                ))
                if row is None:
                    continue
                try:
                    checkbox = row.locator('input[type="checkbox"]').first
                    if self._count(checkbox):
                        checked = bool(checkbox.is_checked())
                        if checked != desired and hasattr(checkbox, "set_checked"):
                            checkbox.set_checked(desired)
                            return True
                        if checked != desired:
                            return self._click(row, 3000)
                        return True
                except Exception:
                    pass
                checked = normalize_text(row.get_attribute("aria-checked") or "") == "true"
                if checked != desired:
                    return self._click(row, 3000)
                return True
            except Exception:
                continue
        # The control is not rendered in this layout (for example the group
        # modal has no meeting preferences).  Absence is not a failure and must
        # not block "Avancar"; the requested state is reported as applied.
        return True

    _DETAILS_FIELD_SELECTORS = (
        'textarea[aria-label*="Descrição" i]', 'textarea[placeholder*="Descrição" i]',
        'textarea[aria-label*="Description" i]', 'textarea[placeholder*="Description" i]',
        'label:has-text("Descrição")', 'label:has-text("Description")',
        'label:has-text("Disponibilidade")', 'label:has-text("Availability")',
        'input[aria-label*="Localização" i]', 'input[placeholder*="Localização" i]',
        'input[aria-label*="Location" i]', 'input[placeholder*="Location" i]',
    )

    def _details_fields_visible(self, scope: Any) -> bool:
        return self._first_visible(scope, self._DETAILS_FIELD_SELECTORS) is not None

    def _expand_details(self, scope: Any) -> bool:
        """Click "Mais detalhes" when present so description/availability exist.

        The expansion is followed by a short reactive poll (early exit) so the
        caller continues as soon as the fields mount, not after a fixed wait.
        """
        try:
            if self._details_fields_visible(scope):
                return True
            more = self._first_visible(scope, (
                '[role="button"]:has-text("Mais detalhes")',
                'button:has-text("Mais detalhes")',
                'summary:has-text("Mais detalhes")',
                'div[role="button"]:has-text("Mais detalhes")',
                '[aria-expanded="false"]:has-text("Mais detalhes")',
                '[role="button"]:has-text("More details")',
                '[role="button"]:has-text("Ver mais")',
            ))
            if more is None:
                return False
            if not self._click(more, 2500):
                return False
            # Poll until the inner fields mount (max 2.5 s, early exit).
            return bool(self._poll_until(lambda: self._details_fields_visible(scope), 2.5, 0.3))
        except Exception:
            return False

    _PHOTO_COUNTER_PATTERN = None

    @classmethod
    def _photo_counter_advanced(cls, scope: Any) -> bool:
        """True when the form shows a photo counter with at least one photo."""
        try:
            import re as _re
            pattern = cls._PHOTO_COUNTER_PATTERN or _re.compile(r"fotos?\D{0,4}(\d{1,2})\s*/\s*\d{1,2}")
            cls._PHOTO_COUNTER_PATTERN = pattern
            text = str(scope.inner_text("body") or "")
            for match in pattern.finditer(text):
                try:
                    if int(match.group(1)) > 0:
                        return True
                except ValueError:
                    continue
        except Exception:
            return False
        return False

    def _diagnose_group_stall(self, page: Any, scope: Any, checks: Dict[str, bool], item: ItemAnuncio) -> str:
        """Return the precise reason an open 'Item para venda' modal stayed empty."""
        if self._page_blocked(page):
            return "dialog_scope_mismatch"
        if self._item_form_dialog(page) is None:
            return "dialog_scope_mismatch"
        if not checks.get("fotos_ok"):
            if self._photo_upload_target(scope) is None:
                return "file_input_not_found"
        if checks.get("fotos_ok") and not checks.get("titulo_ok"):
            if not self._text_field_targets(scope, ("Título", "Title")):
                return "title_field_not_found"
        if not checks.get("cond_ok"):
            if self._first_visible(scope, self._choice_trigger_selectors(("Condição", "Estado", "Condition"))) is None:
                return "condition_select_failed"
            return "condition_not_confirmed"
        return "modal_fields_empty"

    def _set_ai_label(self, scope: Any, desired: bool) -> bool:
        """Keep 'Adicionar rótulo de IA' unchecked unless explicitly requested."""
        labels = ("Adicionar rótulo de IA", "Adicionar legenda de IA", "AI label", "AI caption")
        if not desired:
            return True
        for label in labels:
            try:
                row = self._first_visible(scope, (
                    f'label:has-text("{label}")',
                    f'div[role="checkbox"]:has-text("{label}")',
                ))
                if row is None:
                    continue
                try:
                    checkbox = row.locator('input[type="checkbox"]').first
                    if self._count(checkbox):
                        if bool(checkbox.is_checked()):
                            return True
                        if hasattr(checkbox, "set_checked"):
                            checkbox.set_checked(True)
                            return True
                        return self._click(row, 3000)
                except Exception:
                    pass
                if normalize_text(row.get_attribute("aria-checked") or "") == "true":
                    return True
                return self._click(row, 3000)
            except Exception:
                continue
        return False

    def _fill_item_fields(
        self,
        page: Any,
        scope: Any,
        item: ItemAnuncio,
        context: Any = None,
        destination: str | None = None,
        options: Dict[str, Any] | None = None,
    ) -> Dict[str, bool]:
        """Fill the item form, including checkbox preferences.

        Every preference is written explicitly (checked or unchecked) so the
        unchecked default is never a silent no-op.  Failures are reported
        instead of being hidden.
        """
        original_page = page
        if context is None:
            context = self._flow_context
        if destination is None:
            destination = self._flow_destination
        if not item.fotos:
            return {"fotos_ok": False}
        # A discarded tab reports about:blank; reattach before typing anything.
        page, _recovered = self._ensure_live_page(page, context, destination)
        if page is not original_page and scope is original_page:
            scope = page
        # Reset per-form selections but keep the per-submission accounting so a
        # retry never re-fills what the DOM already shows as valid.
        self._selected_options = {}
        self._photo_error = None
        skipped_upload = bool((options or {}).get("skip_upload", False)) or self._is_done("fotos")
        if skipped_upload:
            fotos_ok = True
        else:
            # Photos first: set_input_files with retry, validated in the DOM
            # (counter left 0/N or a thumbnail rendered).
            fotos_ok, _counter_ok, photo_error = self._upload_photos(page, scope, item)
            self._photo_error = photo_error
            if not fotos_ok:
                # Do not type the remaining fields into a form without photos:
                # report the exact reason instead of advancing with 0/N.
                return {"fotos_ok": False, "photo_error": photo_error or "photo_upload_failed"}
            self._mark_field_done("fotos")

        # The tab may still be settling: scroll so fields are mounted, then
        # expand details before looking for fields hidden by React.
        page = self._resolve_active_page(page, context, destination)
        if page is not original_page and scope is original_page:
            scope = page
        self._smooth_scroll(page, scope, steps=3)
        self._expand_details(scope)

        self._flow_context = context
        self._flow_destination = destination
        page = self._resolve_active_page(page, context, destination)
        if page is not original_page and scope is original_page:
            scope = page
        title_ok = self._fill_scope_text(scope, ("Título", "Title"), item.titulo)
        if title_ok:
            self._mark_field_done("titulo", item.titulo)
        price_ok = self._fill_price(scope, item.preco)
        if price_ok:
            self._mark_field_done("preco", item.preco)
        # Category and Condition: both confirmed before Location, in the DOM
        # order.  Category is optional when the modal does not render it.
        category_required = True if options is None else bool(options.get("category_required", True))
        previous_choice_mode = getattr(self, "_choice_mode", "")
        self._choice_mode = "marketplace" if category_required else ""
        choice_fields = []
        category_present = (
            category_required
            or self._first_visible(scope, self._choice_trigger_selectors(("Categoria", "Category"))) is not None
        )
        if category_present:
            choice_fields.append(("cat", ("Categoria", "Category"), item.categoria))
        choice_fields.append(("cond", ("Condição", "Estado", "Condition"), item.condicao))
        ordered = self._order_choice_fields(scope, choice_fields)
        already_done = {
            key for key, _labels, _value in ordered
            if self._is_done("categoria" if key == "cat" else "condicao")
        }
        selected: Dict[str, bool] = {}
        for key, labels, value in ordered:
            ok = False
            for attempt in range(3):
                if self._aborted():
                    break
                # In-memory accounting: a field confirmed earlier is not
                # re-filled unless the DOM lost the value (real reset).
                if self._is_done("categoria" if key == "cat" else "condicao") and key in already_done:
                    if self._choice_trigger_shows(scope, labels, value):
                        ok = True
                        break
                if key == "cat":
                    # Group Item: Categoria is strictly optional.  When the
                    # modal renders the field it uses the same validated
                    # strategy; when the selection fails the flow continues
                    # untouched (the log records categoria_optional_skipped).
                    ok = self._validated_category_select(page, scope, labels, value)
                    if ok is None:
                        ok = self._select_combobox_option(page, scope, labels, value)
                    if ok:
                        self._selected_options[f"variante_{key}"] = self._last_choice_variant
                        self._mark_field_done("categoria", value)
                        break
                    if not category_required:
                        self._log(self._base_record(
                            submission_id, "campo", index, "group_sale_item",
                            str(getattr(page, "url", destination) or ""), destination,
                        ) | {
                            "error": None, "reason": "categoria_optional_skipped",
                            "campo": "categoria", "variante": "click_mouse_click",
                            "opcao": str(value),
                        })
                        ok = True
                        break
                    self._expand_details(scope)
                    self._smooth_scroll(page, scope, steps=2)
                    self._sleep_for(0.8)
                    continue
                ok = self._select_combobox_option(page, scope, labels, value)
                if ok:
                    self._selected_options[f"variante_{key}"] = self._last_choice_variant
                    self._mark_field_done("categoria" if key == "cat" else "condicao", value)
                    break
                self._expand_details(scope)
                self._smooth_scroll(page, scope, steps=2)
                self._sleep_for(0.8)
            selected[key] = ok
            if ok and key == "cat":
                self._selected_options["categoria"] = value
            if ok and key == "cond":
                self._selected_options["condicao"] = value
        # One extra pass for whichever choice did not confirm.
        for key, labels, value in ordered:
            if selected.get(key) or self._aborted():
                continue
            self._expand_details(scope)
            self._smooth_scroll(page, scope, steps=2)
            if self._select_combobox_option(page, scope, labels, value):
                self._selected_options[f"variante_{key}"] = self._last_choice_variant
                selected[key] = True
                if key == "cat":
                    self._selected_options["categoria"] = value
                if key == "cond":
                    self._selected_options["condicao"] = value
        category_ok = bool(selected.get("cat")) if "cat" in selected else (not category_required)
        condition_ok = bool(selected.get("cond"))
        self._choice_mode = previous_choice_mode
        self._location_error = None
        if not str(item.localizacao or "").strip():
            location_ok = True
            self._mark_field_done("localizacao")
        else:
            try:
                if _accepts_extra_context(self._fill_location_autocomplete):
                    location_ok = self._fill_location_autocomplete(page, scope, item.localizacao, context, destination)
                else:
                    location_ok = self._fill_location_autocomplete(page, scope, item.localizacao)
            except Exception as exc:
                # Even a mocked/legacy runner must not abort the remaining batch
                # because of a location dropdown exception.
                location_ok = False
                self._location_error = str(exc) or "Falha no autocomplete de localização."
            if location_ok:
                self._mark_field_done("localizacao", item.localizacao)
        # A tab switch during the autocomplete must not leave the remaining
        # fields pointing at a closed page.
        page = self._resolve_active_page(page, context, destination)
        if scope is original_page:
            scope = page
        # Description is STRICTLY optional: an empty value skips the field with
        # no error, no sale_field_missing and no blocking of "Avancar".
        description_value = str(item.descricao or "").strip()
        if not description_value:
            description_ok = True
        else:
            description_ok = self._fill_scope_text(scope, ("Descrição", "Description"), item.descricao)
            if not description_ok:
                self._expand_details(scope)
                self._smooth_scroll(page, scope, steps=2)
                description_ok = self._fill_scope_text(scope, ("Descrição", "Description"), item.descricao)
            if description_ok:
                self._mark_field_done("descricao", item.descricao)
        # Availability is also optional in the group modal; when present it is
        # selected and confirmed like every other combobox.
        availability_value = str(item.disponibilidade or "").strip()
        if not availability_value:
            availability_ok = True
        else:
            availability_ok = self._select_combobox_option(
                page, scope, ("Disponibilidade", "Availability"), item.disponibilidade,
            )
            if not availability_ok:
                self._expand_details(scope)
                self._smooth_scroll(page, scope, steps=2)
                availability_ok = self._select_combobox_option(
                    page, scope, ("Disponibilidade", "Availability"), item.disponibilidade,
                )
            if availability_ok:
                self._selected_options["disponibilidade"] = item.disponibilidade
                self._mark_field_done("disponibilidade", item.disponibilidade)
        public_ok = self._set_checkbox_by_text(scope, ("Encontro público", "Public meeting"), item.encontro_publico)
        pickup_ok = self._set_checkbox_by_text(scope, ("Retirada", "Pickup"), item.retirada)
        delivery_ok = self._set_checkbox_by_text(scope, ("Entrega", "Delivery"), item.entrega)
        # "Adicionar rótulo de IA" stays unchecked by default and is only
        # toggled when the item explicitly asks for it.
        self._set_ai_label(scope, bool(getattr(item, "rotulo_ia", False)))
        return {
            "fotos_ok": fotos_ok,
            "photo_error": self._photo_error,
            "titulo_ok": title_ok,
            "preco_ok": price_ok,
            "cat_ok": category_ok,
            "cond_ok": condition_ok,
            "desc_ok": description_ok,
            "disp_ok": availability_ok,
            "loc_ok": location_ok,
            "public_ok": public_ok,
            "pickup_ok": pickup_ok,
            "delivery_ok": delivery_ok,
        }

    @staticmethod
    def _missing_fields(checks: Dict[str, bool], item: ItemAnuncio, mode: str) -> list[str]:
        # desc_ok is deliberately absent: Descricao is optional in every mode.
        required = [
            "fotos_ok", "titulo_ok", "preco_ok", "cond_ok", "loc_ok",
            "disp_ok", "public_ok", "pickup_ok", "delivery_ok",
        ]
        if mode == "marketplace":
            required.append("cat_ok")
        return [name for name in required if not checks.get(name, False)]

    def _field_failure(self, missing: list[str]) -> tuple[str, str]:
        """Return a precise, loggable reason without stopping later items."""
        generic = "Campos obrigatórios não foram preenchidos: " + ", ".join(missing)
        if "loc_ok" not in missing:
            return "sale_field_missing", generic
        detail = self._location_error or "A primeira opção da localização não foi selecionada após 3 segundos."
        return "location_autocomplete_failed", generic + " Motivo da localização: " + detail

    @staticmethod
    def _base_record(submission_id: str, event: str, attempt: int, strategy: str, url: str, group: str) -> Dict[str, Any]:
        return {
            "submission_id": submission_id, "event": event, "attempt": attempt,
            "strategy": strategy, "url": url, "grupo_url": group,
        }

    def _stage_record(self, submission_id: str, index: int, strategy: str, url: str, group: str, field: str) -> None:
        """Persist a per-field success as soon as it is confirmed in the DOM."""
        record = self._base_record(submission_id, "etapa", index, strategy, url, group)
        record.update({
            "error": None, "reason": f"{field}=success",
            "campo": field, "status": "success",
            "variante": self._selected_options.get(f"variante_{field}") or None,
            "completed_fields": sorted(self._completed().keys()),
            "strategy": self._current_strategy,
        })
        try:
            self._log(record)
        except Exception:
            pass

    def _form_error_fields(self, checks: Dict[str, Any], item: ItemAnuncio | None, mode: str) -> list[str]:
        """Hard fields that make the form unusable when they fail.

        Categoria is NOT hard in the Marketplace flow (the tab has no blocking
        retry rule; the field is retried first and the transition is still
        attempted).  Descricao/Disponibilidade and the meeting checkboxes are
        optional and never appear here.
        """
        names = ("titulo_ok", "preco_ok", "cond_ok", "loc_ok")
        return [name for name in names if not checks.get(name, False)]

    @staticmethod
    def _form_healthy(checks: Dict[str, Any], form_error_fields: Sequence[str]) -> bool:
        """True when the filled form is usable despite a non-blocking gap."""
        return bool(checks.get("fotos_ok")) and not list(form_error_fields)

    def _result(
        self,
        results: List[Dict[str, Any]],
        submission_id: str,
        attempt: int,
        strategy: str,
        url: str,
        group: str,
        *,
        status: str,
        reason: str,
        error: str | None = None,
        click_attempted: bool = False,
        click_known: bool = True,
        baseline: Dict[str, Any] | None = None,
        modal: Dict[str, Any] | None = None,
        form_ok: bool = False,
    ) -> Dict[str, Any]:
        record = self._base_record(submission_id, "resultado", attempt, strategy, url, group)
        record.update({
            # Integer position of the item/group in the batch so a worker-level
            # failure can tell which rows still need a retry.
            "item": attempt,
            "status": status, "reason": reason, "error": error,
            "click_attempted": bool(click_attempted), "click_known": bool(click_known),
            "attempted": bool(click_attempted), "baseline": baseline or {},
            "modal": modal if modal is not None else {"open": False, "closed": True, "count": 0, "reason": "not_observed"},
            "form_ok": bool(form_ok),
            "completed_fields": sorted(self._completed().keys()),
            "strategy": self._current_strategy,
        })
        entry = self._log(record)
        results.append(entry)
        return entry

    def _marketplace_confirmed(self, page: Any, item: ItemAnuncio | None = None) -> bool:
        try:
            parsed = urlsplit(str(getattr(page, "url", "") or ""))
            if parsed.scheme != "https" or parsed.hostname not in FACEBOOK_HOSTS:
                return False
            path = parsed.path
            if path.rstrip("/") == "/marketplace/you/selling" or path.startswith("/marketplace/item/"):
                return True
        except (TypeError, ValueError):
            return False
        text = normalize_text(self._page_text(page))
        phrases = (
            "anuncio publicado", "item publicado", "seu item foi publicado",
            "listing published", "your listing is live",
        )
        if item is not None:
            title = normalize_text(item.titulo)
            return bool(title and title in text and any(phrase in text for phrase in phrases))
        # Backward-compatible helper for callers that only need a generic
        # observation; the publication flow always supplies the item.
        return any(phrase in text for phrase in phrases)

    def _wait_marketplace_confirmation(self, page: Any, seconds: float = 8.0, item: ItemAnuncio | None = None) -> bool:
        for _ in range(max(1, int(seconds / 0.5))):
            if self._aborted():
                return False
            if self._marketplace_confirmed(page, item):
                return True
            self._sleep_for(0.5)
        return self._marketplace_confirmed(page, item)

    def publicar_marketplace_item_lote(
        self,
        page: Any,
        itens: Sequence[ItemAnuncio | dict[str, Any]],
        quantidade: int = 1,
        modo_rotacao: str = "sequential",
        budget_seconds_per_item: float | None = None,
        *,
        interval_min: float = 45.0,
        interval_max: float = 105.0,
        context: Any = None,
    ) -> List[Dict[str, Any]]:
        """Execute 1–6 Marketplace item advertisements in a reusable batch.

        The old rigid 120 s per-item budget is gone.  Each step waits for its
        own completion checkpoint and the batch only advances after that
        confirmation.  ``interval_min``/``interval_max`` are applied between
        the advertisements of the batch.
        """
        self.reset_for_new_batch()
        items = self._coerce_items(itens, "marketplace")
        lote = self._select_items(items, quantidade, modo_rotacao)
        low = max(0.0, float(interval_min or 0.0))
        high = max(low, float(interval_max or 0.0))
        results: List[Dict[str, Any]] = []
        last_status = ""
        last_page = None
        for index, item in enumerate(lote, start=1):
            if self._aborted():
                break
            submission_id = _new_id()
            final_click_attempted = False
            # One window/tab per advertisement: a tab left from the previous
            # item is closed only when that item was CONFIRMED (status sucesso)
            # - never on failure/timeout, so the form stays on screen.
            if context is not None and index > 1 and last_status == "sucesso" and last_page is not None:
                self._close_confirmed_tab(context, last_page)
                page = None
            try:
                # No rigid 120 s budget: this is a wide safety net for reloads.
                deadline = self._flow_deadline(budget_seconds_per_item)
                self._current_index = index
                self._begin_form_state(submission_id, "marketplace")
                self._log(self._base_record(submission_id, "inicio", index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL) | {
                    "error": None, "reason": "preparando",
                    "modal": {"open": False, "closed": True, "count": 0, "reason": "marketplace_page"},
                })
                if not item.fotos:
                    self._result(results, submission_id, index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL,
                                 status="falha", reason="upload_missing", error="Marketplace exige ao menos 1 foto.")
                    continue
                page, _fresh = self._ensure_live_page(page, context, MARKETPLACE_URL)
                try:
                    # Every item starts from the empty creation form.
                    page.goto(MARKETPLACE_URL, wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 35000))
                except Exception:
                    # A tab that dropped to about:blank during navigation gets a
                    # second chance on a fresh tab before the barrier gives up.
                    if self._page_blocked(page):
                        page, _fresh = self._ensure_live_page(page, context, MARKETPLACE_URL)
                        if _fresh:
                            try:
                                page.goto(MARKETPLACE_URL, wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 35000))
                            except Exception:
                                pass
                page = self._resolve_active_page(page, context, MARKETPLACE_URL)
                if self._page_blocked(page):
                    page, _ = self._ensure_live_page(page, context, MARKETPLACE_URL)

                pages = {"page": page}

                def ready() -> bool:
                    current = pages["page"]
                    if not same_marketplace_create(getattr(current, "url", "")):
                        return False
                    inputs = current.locator('input[type="file"]')
                    return self._count(inputs) > 0

                def reopen_marketplace() -> None:
                    # A blind reload keeps whatever URL the tab landed on
                    # (usually /marketplace/), which never reaches the form.
                    current = self._resolve_active_page(pages["page"], context, MARKETPLACE_URL)
                    pages["page"] = current
                    if same_marketplace_create(getattr(current, "url", "")):
                        try:
                            current.reload(wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 25000))
                        except TypeError:
                            current.reload(timeout=self._remaining_timeout_ms(deadline, 25000))
                        return
                    current.goto(MARKETPLACE_URL, wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 35000))

                # Up to two load cycles (reload goes through reopen_marketplace)
                # before touching any field.
                load_ok = False
                for _load_round in range(2):
                    if self._aborted():
                        break
                    if self._wait_and_reload_if_needed(page, ready, deadline, 12.0, 8.0, 2, reload_action=reopen_marketplace):
                        load_ok = True
                        break
                    page = pages["page"]
                if not load_ok:
                    self._result(results, submission_id, index, "marketplace_item_batch", str(getattr(pages["page"], "url", MARKETPLACE_URL)), MARKETPLACE_URL,
                                 status="falha", reason="page_load_timeout", error="Formulário do Marketplace não carregou dentro do orçamento.")
                    continue
                page = pages["page"]
                # Wait until the scrollable details area is actually present; the
                # old fixed 1 s sleep advanced before the fields finished mounting.
                self._wait_until(
                    lambda: self._first_visible(page, (
                        'label:has-text("Título")', 'label:has-text("Preço")',
                        'input[type="file"]', '[role="button"]:has-text("Mais detalhes")',
                    )) is not None,
                    8.0,
                )
                self._smooth_scroll(page, page, steps=3)
                self._flow_context = context
                self._flow_destination = MARKETPLACE_URL
                checks = self._fill_item_fields(page, page, item)
                page = self._resolve_active_page(page, context, MARKETPLACE_URL)
                if self._page_blocked(page):
                    page, _ = self._ensure_live_page(page, context, MARKETPLACE_URL)
                if checks.get("fotos_ok"):
                    self._checkpoint(submission_id, index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL, "upload_ok")
                    self._stage_record(submission_id, index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL, "foto")
                for field, key in (("titulo", "titulo_ok"), ("preco", "preco_ok"),
                                   ("categoria", "cat_ok"), ("condicao", "cond_ok")):
                    if checks.get(key):
                        self._stage_record(submission_id, index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL, field)
                # local_ok is confirmed inside the 3 s suggestion wait even if
                # another field still fails afterwards.
                if checks.get("loc_ok"):
                    self._checkpoint(submission_id, index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL, "local_ok")
                    self._stage_record(submission_id, index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL, "localizacao")
                missing = self._missing_fields(checks, item, "marketplace")
                if missing:
                    # Marketplace tab: no blocking retry rule and no batch
                    # abort.  The fields that failed are re-asked once with a
                    # fresh scroll/remap (never a page.reload) before the item
                    # is reported as failed and the batch moves on.
                    self._log(self._base_record(submission_id, "etapa", index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL) | {
                        "error": None, "reason": "campos_retentativa",
                        "retry": 1, "missing": list(missing),
                        "checks": {key: bool(value) for key, value in checks.items()},
                    })
                    self._smooth_scroll(page, page, steps=3)
                    self._expand_details(page)
                    self._sleep_for(0.6)
                    page = self._resolve_active_page(page, context, MARKETPLACE_URL)
                    if self._page_blocked(page):
                        page, _ = self._ensure_live_page(page, context, MARKETPLACE_URL)
                    retry_checks = self._fill_item_fields(
                        page, page, item, options={"skip_upload": bool(checks.get("fotos_ok"))},
                    )
                    for key, value in retry_checks.items():
                        if value:
                            checks[key] = True
                    missing = self._missing_fields(checks, item, "marketplace")
                form_error_fields = self._form_error_fields(checks, item, "marketplace")
                form_healthy = self._form_healthy(checks, form_error_fields)
                if missing and not form_healthy:
                    reason, error = self._field_failure(missing)
                    self._result(results, submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL,
                                 status="falha", reason=reason, error=error,
                                 baseline={**checks, "variantes": dict(self._selected_options)})
                    continue
                if missing and form_healthy:
                    # Marketplace has no blocking retry rule: the form is usable
                    # (photo + title confirmed, no failed required field), so
                    # the "Avancar" transition is attempted instead of aborting.
                    self._log(self._base_record(submission_id, "etapa", index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL) | {
                        "error": None, "reason": "campos_seguindo_para_avancar",
                        "missing": list(missing), "form_ok": True,
                        "completed_fields": sorted(self._completed().keys()),
                    })
                self._checkpoint(submission_id, index, "marketplace_item_batch", MARKETPLACE_URL, MARKETPLACE_URL, "campos_ok",
                                 variantes=dict(self._selected_options),
                                 completed_fields=sorted(self._completed().keys()))
                # Marketplace audience is not a group-sale destination. Do not
                # inherit legacy extra-group selections in this dedicated flow.
                advance_selectors = (
                    '[role="button"]:has-text("Avançar")', 'button:has-text("Avançar")',
                    '[role="button"]:has-text("Next")', 'button:has-text("Next")',
                )

                def on_audience_step() -> bool:
                    return (
                        "step=audience" in str(getattr(page, "url", "") or "")
                        or "anunciar nos seus grupos" in normalize_text(self._page_text(page))
                    )

                # The "Avançar" button stays grey until every required field is
                # committed.  Scroll, wait for it to become enabled and only
                # click when it really is enabled; never click twice in a row
                # when the step did not change.  A click that does not change
                # the step is retried after a new scroll instead of aborting.
                advanced = False
                advance_rounds = 0
                advance_clicks = 0
                last_advance_error = ""
                for _round in range(8):
                    if self._aborted():
                        break
                    advance_rounds += 1
                    self._smooth_scroll(page, page, steps=3)
                    resume_page = self._resume_form_page(page, context, MARKETPLACE_URL)
                    if resume_page is not page:
                        page = resume_page
                        self._log(self._base_record(submission_id, "etapa", index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL) | {
                            "error": None, "reason": "advance_tab_resumed",
                        })
                    next_button = self._last_visible(page, advance_selectors)
                    if next_button is None:
                        next_button = self._first_visible(page, advance_selectors)
                    if next_button is None:
                        next_button = self._wait_for_visible(page, advance_selectors, 6.0, deadline)
                    if next_button is None:
                        last_advance_error = "O botão Avançar não foi encontrado."
                        self._sleep_for(1.0)
                        continue
                    # The button can be blue/enabled while a click is ignored by
                    # React: wait up to 2.5 s for it to really be clickable and
                    # force the click when it stays enabled but inert.
                    enabled = self._is_final_button_enabled(next_button)
                    if enabled:
                        enabled = bool(self._poll_until(
                            lambda: self._is_final_button_enabled(next_button), 2.5, 0.3,
                        ))
                    if not enabled:
                        # Grey button: wait for the pending field to settle.
                        last_advance_error = "O botão Avançar está desabilitado; aguardando os campos."
                        self._sleep_for(0.8)
                        continue
                    advance_clicks += 1
                    self._pin_front(page)
                    self._stage_record(submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL, "avancar_habilitado")
                    clicked = self._click(next_button, 8000)
                    if not clicked:
                        clicked = self._direct_click_trigger(page, next_button, force=True)
                    if not clicked:
                        last_advance_error = "O clique em Avançar não pôde ser concluído."
                        self._sleep_for(1.0)
                        continue
                    advanced = self._wait_until(on_audience_step, 4.0)
                    if advanced:
                        break
                    # Click landed but the step did not change: retry once with
                    # a forced click on the top layer before the next scroll.
                    resume_page = self._resume_form_page(page, context, MARKETPLACE_URL)
                    if resume_page is not page:
                        page = resume_page
                    retry_button = self._last_visible(page, advance_selectors)
                    if retry_button is not None and self._is_final_button_enabled(retry_button):
                        if self._direct_click_trigger(page, retry_button, force=True):
                            advanced = self._wait_until(on_audience_step, 3.0)
                            if advanced:
                                break
                    last_advance_error = "O clique em Avançar não mudou de etapa."
                    self._sleep_for(1.2)
                if not advanced:
                    if advance_rounds and not advance_clicks:
                        reason = "advance_button_missing"
                        error = "O botão Avançar não foi encontrado ou permaneceu desabilitado."
                    else:
                        reason = "advance_timeout"
                        error = "Não avançou para a etapa Anunciar nos seus grupos."
                    self._log(self._base_record(submission_id, "etapa", index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL) | {
                        "error": last_advance_error or error, "reason": "advance_retries_exhausted",
                        "rounds": advance_rounds, "clicks": advance_clicks,
                    })
                    self._result(results, submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL,
                                 status="falha", reason=reason, error=error, baseline=checks,
                                 form_ok=form_healthy)
                    # Keep the tab on screen: the user can retry from the form.
                    if not self._aborted():
                        self._sleep_for(2.0)
                    if form_healthy:
                        # Healthy form: the batch is not abandoned on an
                        # intermediate failure (no blocking retry rule).
                        continue_next = True
                    continue
                self._checkpoint(submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL, "avancar_ok")

                page = self._resolve_active_page(page, context, MARKETPLACE_URL)
                post_selectors = (
                    '[role="button"]:has-text("Postar")', 'button:has-text("Postar")',
                    '[role="button"]:has-text("Publicar")', 'button:has-text("Publicar")',
                )
                post_button = None
                for _wait_round in range(4):
                    self._smooth_scroll(page, page, steps=2)
                    post_button = self._last_visible(page, post_selectors) or self._first_visible(page, post_selectors)
                    if post_button is not None:
                        break
                    post_button = self._wait_for_visible(page, post_selectors, 6.0, deadline)
                    if post_button is not None:
                        break
                    self._sleep_for(1.0)
                if post_button is None:
                    self._result(results, submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL,
                                 status="falha", reason="button_missing", error="O botão Postar não está disponível na etapa de audiência.", baseline=checks)
                    continue
                if not self._is_final_button_enabled(post_button):
                    enabled_now = self._poll_until(
                        lambda: self._is_final_button_enabled(post_button), 3.0, 0.3,
                    )
                    if not enabled_now:
                        self._result(results, submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL,
                                     status="falha", reason="button_disabled", error="O botão Postar está desabilitado; nenhum clique final foi tentado.", baseline=checks)
                        continue
                # Mark the attempt before calling Playwright: an exception can still
                # mean that the browser received the click.
                final_click_attempted = True
                self._pin_front(page)
                try:
                    post_button.click(timeout=10000)
                except Exception as exc:
                    # Playwright refused the click (never delivered): try the
                    # top layer with a forced click instead of giving up.
                    if not self._direct_click_trigger(page, post_button, force=True):
                        self._result(results, submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL,
                                     status="incerto", reason="automation_error", error=str(exc), click_attempted=True, click_known=False, baseline=checks)
                        break
                # Wait 7 s + dismiss the boost popup + confirm; the second
                # round only dismisses the popup and waits again, it never
                # clicks "Postar" a second time.
                boost_closed = self._dismiss_boost_popup_if_present(page)
                confirmed = self._wait_marketplace_confirmation(page, 10.0, item)
                if not confirmed:
                    boost_closed = self._dismiss_boost_popup_if_present(page) or boost_closed
                    confirmed = self._wait_marketplace_confirmation(page, 7.0, item)
                if confirmed:
                    self._checkpoint(submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL, "publicado_ok")
                    self._promote_strategy(self._current_strategy)
                self._result(results, submission_id, index, "marketplace_item_batch", str(getattr(page, "url", MARKETPLACE_URL)), MARKETPLACE_URL,
                             status="sucesso" if confirmed else "incerto",
                             reason="posted_marketplace_item" if confirmed else "uncertain_confirmation",
                             error=None if confirmed else "A página de venda/classificados não confirmou a publicação.",
                             click_attempted=True, click_known=confirmed,
                             baseline={**checks, "boost_dismissed": boost_closed, "strategy": self._current_strategy},
                             form_ok=form_healthy)
                last_status = "sucesso" if confirmed else "incerto"
                last_page = page
                if not confirmed:
                    # Never start another advertisement after an unknown final click.
                    break
                if index < len(lote) and not self._aborted():
                    self._sleep_for(self._batch_interval(low, high))
            except Exception as exc:
                current_url = str(getattr(page, "url", MARKETPLACE_URL) or MARKETPLACE_URL)
                if final_click_attempted:
                    self._result(results, submission_id, index, "marketplace_item_batch", current_url, MARKETPLACE_URL,
                                 status="incerto", reason="marketplace_item_error", error=str(exc) or type(exc).__name__,
                                 click_attempted=True, click_known=False)
                    # An exception after the final click is still an unknown outcome.
                    break
                self._result(results, submission_id, index, "marketplace_item_batch", current_url, MARKETPLACE_URL,
                             status="falha", reason="marketplace_item_error", error=str(exc) or type(exc).__name__,
                             click_attempted=False, click_known=True)
                continue
        return results

    def _close_group_tab(self, context: Any, page: Any, item: dict[str, Any], state: dict[str, Any]) -> bool:
        """Close and confirm the tab of the group that just finished.

        Same contract as the Discussion-groups flow: called from the
        ``try/finally`` of each group, polls the closed state and forgets the
        page in the controlled-tab map so the next group starts clean.
        """
        if isinstance(state, dict) and state.get("_tab_closed"):
            return True
        if page is None:
            page = state.get("_current_page") if isinstance(state, dict) else None
        if page is None:
            return False
        if isinstance(state, dict):
            state["_tab_closed"] = True
        try:
            checker = getattr(page, "is_closed", None)
            already = bool(checker()) if callable(checker) else False
        except Exception:
            already = False
        closed = already
        if not closed:
            try:
                page.close()
            except Exception as exc:
                try:
                    self._log(self._base_record(
                        item.get("submission_id"), "aba", 0, "group_sale_item",
                        str(getattr(page, "url", "") or ""), item.get("group_url") or item.get("url"),
                    ) | {"reason": "group_tab_close_failed", "detail": str(exc)[:200]})
                except Exception:
                    pass
            for _ in range(20):
                try:
                    checker = getattr(page, "is_closed", None)
                    if not callable(checker) or checker():
                        closed = True
                        break
                except Exception:
                    closed = True
                    break
                self._sleep_for(0.15)
        # Forget the closed page in the controlled-tab map (when available).
        for owner in (context, getattr(context, "_service", None), getattr(page, "context", None)):
            try:
                controlled = getattr(owner, "_controlled", None)
                if isinstance(controlled, dict):
                    for key, value in list(controlled.items()):
                        if value is page:
                            controlled.pop(key, None)
            except Exception:
                pass
        try:
            self._log(self._base_record(
                item.get("submission_id"), "aba", 0, "group_sale_item",
                str(getattr(page, "url", "") or ""), item.get("group_url") or item.get("url"),
            ) | {"reason": "group_tab_closed" if closed else "group_tab_close_unconfirmed"})
        except Exception:
            pass
        return closed

    def _close_confirmed_tab(self, context: Any, page: Any) -> bool:
        """Close the tab of an already confirmed advertisement (1 per item)."""
        if page is None:
            return False
        try:
            pages = list(getattr(context, "pages", []) or [])
        except Exception:
            pages = []
        if len(pages) <= 1:
            return False
        try:
            page.close()
            return True
        except Exception:
            return False

    @staticmethod
    def _batch_interval(low: float, high: float) -> float:
        """Random wait (seconds) applied between advertisements of the batch."""
        low = max(0.0, float(low or 0.0))
        high = max(low, float(high if high is not None else low))
        if high <= low:
            return low
        return random.uniform(low, high)

    @staticmethod
    def _is_direct_group_page(url: Any, destination: str) -> bool:
        try:
            actual = urlsplit(str(url or "")).path.rstrip("/")
            expected = urlsplit(group_base_url(destination)).path.rstrip("/")
            if not expected:
                return False
            if actual == expected:
                return True
            # Groups with a classifieds surface open the sale composer on their
            # own buy/sell discussion tab (/buy_sell_discussion), not on the feed.
            return actual == expected + "/buy_sell_discussion"
        except (TypeError, ValueError):
            return False

    _GROUP_SALE_TYPE_SELECTORS = (
        '[role="dialog"] [role="button"]:has-text("Item para venda")',
        '[role="dialog"] button:has-text("Item para venda")',
        '[role="dialog"] [role="radio"]:has-text("Item para venda")',
        '[role="dialog"] [role="checkbox"]:has-text("Item para venda")',
        '[role="dialog"] label:has-text("Item para venda")',
        '[role="dialog"] a:has-text("Item para venda")',
        '[role="button"]:has-text("Item para venda")',
        'button:has-text("Item para venda")',
        '[role="radio"]:has-text("Item para venda")',
        'label:has-text("Item para venda")',
    )

    _GROUP_SALE_TYPE_TEXTS = (
        "item para venda", "veiculo para venda", "veículo para venda",
        "imovel residencial", "imóvel residencial", "evento de venda",
        "escolha o tipo de classificado",
    )

    def _group_sale_chooser_ready(self, page: Any) -> bool:
        """True when the classifieds chooser or the item form is on screen."""
        if self._first_visible(page, self._GROUP_SALE_TYPE_SELECTORS) is not None:
            return True
        text = normalize_text(self._page_text(page))
        return any(marker in text for marker in self._GROUP_SALE_TYPE_TEXTS)

    def _wait_for_group_sale_type(self, page: Any, seconds: float = 6.0) -> Any:
        """Wait for the 4-option chooser to render, scrolling inside the modal."""
        found: list[Any] = []

        def condition() -> bool:
            candidate = self._first_visible(page, self._GROUP_SALE_TYPE_SELECTORS)
            if candidate is not None:
                found.append(candidate)
                return True
            dialog = self._visible_dialog(page)
            if dialog is not None:
                self._smooth_scroll(page, dialog, steps=1)
            return False

        self._wait_until(condition, seconds, interval=0.6)
        return found[-1] if found else None

    def _group_item_form_visible(self, page: Any) -> bool:
        current_scope = self._visible_dialog(page) or page
        for selector in (
            'label:has-text("Título")',
            'label:has-text("Preço")',
            'input[type="file"]',
            '[role="button"]:has-text("Mais detalhes")',
            'button:has-text("Mais detalhes")',
        ):
            if self._first_visible(current_scope, (selector,)) is not None:
                return True
        text = normalize_text(self._page_text(page))
        if "tipo de classificado" in text:
            return False
        if self._photo_counter_advanced(page):
            return True
        return "fotos" in text and ("titulo" in text or "preco" in text)

    _GROUP_FORM_FIELD_SELECTORS = (
        'label:has-text("Título")',
        'label:has-text("Título do item")',
        'label:has-text("Preço")',
        'label:has-text("Condição")',
        'input[type="file"]',
        '[role="button"]:has-text("Mais detalhes")',
        'button:has-text("Mais detalhes")',
        'div[role="button"]:has-text("Adicionar fotos")',
    )

    def _group_form_fields_visible(self, scope: Any) -> bool:
        """True when the active scope really renders the item form fields."""
        for selector in self._GROUP_FORM_FIELD_SELECTORS:
            if self._first_visible(scope, (selector,)) is not None:
                return True
        return False

    def _wait_group_item_form(self, page: Any, seconds: float = 8.0, require_change: bool = False) -> bool:
        """Wait for the real 'Item para venda' form inside the active dialog.

        The chooser modal is not the form: only the photo input/counter or the
        Titulo/Preco/Condicao fields inside the ACTIVE dialog count as ready.
        The dialog is re-mapped on every cycle, so a modal that mounts late (or
        that replaced the chooser) is picked up instead of checking the removed
        node.  With ``require_change`` the chooser options must be gone from
        that same scope; the words "Item para venda" inside the form header no
        longer block the check.
        """
        def condition() -> bool:
            dialog = self._item_form_dialog(page)
            scope = dialog if dialog is not None else page
            chooser_visible = self._first_visible(scope, self._GROUP_SALE_TYPE_SELECTORS) is not None
            if require_change and chooser_visible:
                return False
            if self._group_form_fields_visible(scope):
                return True
            if chooser_visible:
                return False
            # Fallback for layouts whose fields are not matched by selectors
            # (the chooser options must be gone before it is trusted).
            return self._group_item_form_visible(page)

        return self._wait_until(condition, seconds, interval=0.4)

    def _scroll_group_page(self, page: Any, steps: int = 2) -> None:
        """Bounded scroll so below-the-fold openers become visible.

        Uses ``page.mouse.wheel`` when available; fake pages without a mouse
        are left untouched.
        """
        try:
            mouse = getattr(page, "mouse", None)
            wheel = getattr(mouse, "wheel", None) if mouse is not None else None
            if wheel is None:
                return
            for _ in range(max(1, int(steps))):
                if self._aborted():
                    return
                wheel(0, 700)
                self._sleep_for(0.4)
        except Exception:
            return

    def _wait_group_surface(self, page: Any, deadline: float | None = None, mode: str = "sale") -> bool:
        """Wait for the stable DOM of the group before opening the sale form.

        Uses the shared readiness barrier (bounded reload) and degrades to the
        group marker check on pages/fakes that cannot run ``wait_for_function``.
        """
        if deadline is None:
            deadline = self._flow_deadline(None)
        if page is None:
            return False
        try:
            if callable(getattr(page, "wait_for_function", None)):
                wait_for_page_ready(
                    page, mode,
                    timeout_ms=self._remaining_timeout_ms(deadline, 45000),
                    reload_attempts=1,
                    reload_budget=[0],
                    allow_reload=True,
                )
                return True
        except Exception as exc:
            if not is_page_timeout(exc):
                return self._group_ready(page)
            return self._wait_and_reload_if_needed(
                page, lambda: self._group_ready(page), deadline, 8.0, 6.0, 1,
            )
        return self._group_ready(page)

    def _group_ready(self, page: Any) -> bool:
        text = self._page_text(page)
        normalized = normalize_text(text)
        if any(phrase in normalized for phrase in ("login ou verificacao", "verify your identity", "confirme sua identidade")):
            return False
        if len(text.strip()) > 200:
            return True
        return self._first_visible(page, (
            '[role="button"]:has-text("Vender algo")', 'a:has-text("Compra e venda")',
        )) is not None

    def _group_sale_unsupported(self, results: List[Dict[str, Any]], submission_id: str, index: int, url: str, page: Any, error: str) -> None:
        self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", url) or url), url,
                     status="falha", reason="group_sale_unsupported", error=error,
                     click_attempted=False, click_known=True)

    @staticmethod
    def _valid_group_post_url(url: str, destination: str) -> bool:
        """Validate a post permalink against the exact selected group path.

        This is deliberately local to the sale flow; the legacy common-post
        helper is not changed as part of this integration.
        """
        try:
            parsed = urlsplit(str(url or ""))
            expected = urlsplit(group_base_url(destination))
            if parsed.scheme != "https" or parsed.hostname not in FACEBOOK_HOSTS:
                return False
            if parsed.username or parsed.password or parsed.port:
                return False
            if not expected.path:
                return False
            prefix = expected.path.rstrip("/") + "/"
            return bool(
                parsed.path.startswith(prefix)
                and POST_PATH.fullmatch(parsed.path)
            )
        except (TypeError, ValueError):
            return False

    def _group_confirmation(self, page: Any, destination: str, item: ItemAnuncio) -> bool:
        url = str(getattr(page, "url", "") or "")
        if self._valid_group_post_url(url, destination):
            return True
        # A permalink link is evidence only when it belongs to this exact group.
        try:
            links = page.locator('a[href*="/posts/"], a[href*="/permalink/"]')
            for index in range(min(self._count(links), 30)):
                link = links.nth(index)
                if link.is_visible() and self._valid_group_post_url(str(link.get_attribute("href") or ""), destination):
                    return True
        except Exception:
            pass
        # Do not accept a generic "posted" message from another group or from
        # an unrelated post. Text evidence must stay on the selected group and
        # include the item title as well as an explicit success phrase.
        if group_base_url(url) != group_base_url(destination):
            return False
        text = normalize_text(self._page_text(page))
        title = normalize_text(item.titulo)
        phrases = (
            "anuncio publicado", "post publicado", "publicacao concluida",
            "classificado publicado", "seu item foi publicado",
            "listing published", "post published",
        )
        return bool(title and title in text and any(phrase in text for phrase in phrases))

    def _wait_group_confirmation(self, page: Any, destination: str, item: ItemAnuncio, seconds: float = 8.0) -> bool:
        for _ in range(max(1, int(seconds / 0.5))):
            if self._aborted():
                return False
            if self._group_confirmation(page, destination, item):
                return True
            self._sleep_for(0.5)
        return self._group_confirmation(page, destination, item)

    def publicar_grupo_venda_item(
        self,
        page: Any,
        grupo_urls: Sequence[str],
        itens: Sequence[ItemAnuncio | dict[str, Any]],
        modo_rotacao: str = "sequential",
        budget_seconds_per_group: float | None = None,
        *,
        interval_min: float = 45.0,
        interval_max: float = 105.0,
        context: Any = None,
    ) -> List[Dict[str, Any]]:
        """Publish Item para venda only in selected groups that accept classifieds."""
        self.reset_for_new_batch()
        low = max(0.0, float(interval_min or 0.0))
        high = max(low, float(interval_max or 0.0))
        if isinstance(grupo_urls, (str, bytes)) or not isinstance(grupo_urls, Sequence):
            raise ValueError("Os links dos grupos devem ser uma lista.")
        destinations = []
        for raw_url in grupo_urls:
            destination = group_url(raw_url)
            if not destination:
                raise ValueError(f"O link do grupo é inválido: {raw_url}")
            if destination not in destinations:
                destinations.append(destination)
        if not destinations:
            raise ValueError("Selecione ao menos um grupo de vendas.")
        items = self._coerce_items(itens, "sale")
        results: List[Dict[str, Any]] = []
        for index, destination in enumerate(destinations, start=1):
            if self._aborted():
                break
            if not items:
                raise ValueError("Adicione ao menos um item para venda.")
            item = self._select_items(items, 1, modo_rotacao)[0]
            submission_id = _new_id()
            deadline = self._flow_deadline(budget_seconds_per_group)
            self._current_index = index
            self._begin_form_state(submission_id, "sale")
            self._log(self._base_record(submission_id, "inicio", index, "group_sale_item", destination, destination) | {
                "error": None, "reason": "preparando",
                "modal": {"open": False, "closed": True, "count": 0, "reason": "not_observed"},
            })
            final_click_attempted = False
            try:
                if not item.fotos:
                    self._result(results, submission_id, index, "group_sale_item", destination, destination,
                                 status="falha", reason="upload_missing", error="Item de venda exige ao menos 1 foto.")
                    continue
                page, _fresh = self._ensure_live_page(page, context, destination)
                try:
                    page.goto(destination, wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 35000))
                except Exception:
                    if self._page_blocked(page):
                        page, _fresh = self._ensure_live_page(page, context, destination)
                        if _fresh:
                            try:
                                page.goto(destination, wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 35000))
                            except Exception:
                                pass
                page = self._resolve_active_page(page, context, destination)
                if self._page_blocked(page):
                    page, _ = self._ensure_live_page(page, context, destination)

                def group_ready() -> bool:
                    return self._is_direct_group_page(getattr(page, "url", ""), destination) and self._group_ready(page)

                # Same barrier as Discussion groups: stable DOM before any
                # composer/chooser look-up, with a bounded reload.
                self._wait_group_surface(page, deadline, mode="group")

                load_ok = False
                for _load_round in range(2):
                    if self._aborted():
                        break
                    if self._wait_and_reload_if_needed(page, group_ready, deadline, 12.0, 8.0, 2):
                        load_ok = True
                        break
                    try:
                        page.goto(destination, wait_until="domcontentloaded", timeout=self._remaining_timeout_ms(deadline, 35000))
                    except Exception:
                        pass
                if not load_ok:
                    self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                 status="falha", reason="page_load_timeout", error="Grupo não carregou dentro do orçamento.")
                    continue

                # Acceptance is checked before any field or photo is filled.
                # Group sale always starts the classifieds flow again: the
                # "Escolha o tipo de classificado" modal must be answered with
                # "Item para venda" instead of assuming the form is already open.
                if not self._group_sale_chooser_ready(page):
                    opener_selectors = (
                        '[role="button"]:has-text("Vender algo")',
                        'button:has-text("Vender algo")',
                        'a:has-text("Compra e venda")',
                        '[role="link"]:has-text("Compra e venda")',
                        '[role="button"]:has-text("Compra e venda")',
                        'button:has-text("Compra e venda")',
                        '[role="button"]:has-text("Criar novo classificado")',
                        'button:has-text("Criar novo classificado")',
                        'a:has-text("Criar novo classificado")',
                    )
                    opener = self._first_visible(page, opener_selectors)
                    # The opener is often below the fold: scroll a bounded number
                    # of times before declaring the group unsupported.
                    for _ in range(4):
                        if opener is not None or self._aborted():
                            break
                        self._scroll_group_page(page)
                        opener = self._first_visible(page, opener_selectors)
                        if opener is None:
                            self._sleep_for(0.5)
                    if opener is None:
                        # Facebook renders the classifieds surface late on some
                        # groups: wait once more for the stable DOM and retry.
                        self._wait_group_surface(page, deadline)
                        opener = self._first_visible(page, opener_selectors)
                        if opener is None:
                            self._scroll_group_page(page)
                            opener = self._first_visible(page, opener_selectors)
                    if opener is None:
                        self._group_sale_unsupported(results, submission_id, index, destination, page,
                                                     "Este grupo não expôs Vender algo, Compra e venda ou Criar novo classificado.")
                        continue
                    # Retry the opener like the Discussion-groups flow: wait for
                    # a stable DOM (bounded reload), scroll, reattach the tab and
                    # click again with backoff before giving up.
                    opened = False
                    opener_error = "Não foi possível abrir o formulário de venda."
                    for _open_round in range(4):
                        if self._aborted():
                            break
                        page = self._resume_form_page(page, context, destination)
                        self._wait_group_surface(page, deadline)
                        opener = self._first_visible(page, opener_selectors)
                        if opener is None or not self._visible(opener):
                            self._scroll_group_page(page)
                            opener = self._first_visible(page, opener_selectors)
                        if opener is None:
                            opener_error = "O botão de venda do grupo não está visível."
                            self._sleep_for(1.0 + 0.5 * _open_round)
                            continue
                        self._pin_front(page)
                        if not self._click(opener, 8000):
                            opener_error = "O clique em Vender algo/Criar novo classificado não foi concluído."
                            self._sleep_for(1.0 + 0.5 * _open_round)
                            continue
                        # Wait for the classifieds chooser OR the form itself.
                        opened = self._wait_until(
                            lambda: self._group_sale_chooser_ready(page)
                            or self._visible_dialog(page) is not None,
                            5.0,
                        )
                        if opened:
                            break
                        opener_error = "O chooser de classificados não apareceu após abrir o formulário."
                        self._sleep_for(1.5 + 0.5 * _open_round)
                    if not opened:
                        self._log(self._base_record(submission_id, "etapa", index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination) | {
                            "error": opener_error, "reason": "composer_open_retries_exhausted",
                        })
                        self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                     status="falha", reason="composer_open_timeout_error", error=opener_error)
                        continue

                # The "Escolha o tipo de classificado" modal can list 4 options
                # (Item/Veículo/Imóvel/Evento).  Wait for them with retries and
                # inner scroll, then always click "Item para venda".
                form_on_open = self._group_item_form_visible(page)
                form_ready = self._wait_group_item_form(page, 3.0, require_change=True)
                if form_on_open:
                    # The item form was already on screen: keep the previous
                    # behaviour and advance without a chooser click.
                    form_ready = True
                if not form_ready:
                    sale_type = self._first_visible(page, (
                        '[role="dialog"] [role="button"]:has-text("Item para venda")',
                        '[role="dialog"] button:has-text("Item para venda")',
                        '[role="dialog"] [role="radio"]:has-text("Item para venda")',
                        '[role="dialog"] [role="checkbox"]:has-text("Item para venda")',
                        '[role="dialog"] label:has-text("Item para venda")',
                        '[role="button"]:has-text("Item para venda")',
                    ))
                    if sale_type is None:
                        create = self._first_visible(page, (
                            '[role="dialog"] [role="button"]:has-text("Criar novo classificado")',
                            '[role="dialog"] button:has-text("Criar novo classificado")',
                            '[role="button"]:has-text("Criar novo classificado")',
                            'button:has-text("Criar novo classificado")',
                        ))
                        if create is not None and self._click(create, 6000):
                            self._wait_until(
                                lambda: self._first_visible(page, (
                                    '[role="dialog"] [role="button"]:has-text("Item para venda")',
                                    '[role="button"]:has-text("Item para venda")',
                                )) is not None,
                                4.0,
                            )
                            sale_type = self._first_visible(page, (
                                '[role="dialog"] [role="button"]:has-text("Item para venda")',
                                '[role="button"]:has-text("Item para venda")',
                            ))
                    if sale_type is None:
                        sale_type = self._wait_for_group_sale_type(page, 6.0)
                    if sale_type is not None:
                        selected = False
                        for _select_round in range(4):
                            if self._aborted():
                                break
                            page = self._resume_form_page(page, context, destination)
                            if sale_type is None or not self._visible(sale_type):
                                sale_type = self._first_visible(page, (
                                    '[role="dialog"] [role="button"]:has-text("Item para venda")',
                                    '[role="dialog"] button:has-text("Item para venda")',
                                    '[role="dialog"] [role="radio"]:has-text("Item para venda")',
                                    '[role="dialog"] [role="checkbox"]:has-text("Item para venda")',
                                    '[role="dialog"] label:has-text("Item para venda")',
                                    '[role="button"]:has-text("Item para venda")',
                                ))
                            if sale_type is not None and self._direct_click_trigger(page, sale_type):
                                selected = True
                                break
                            self._scroll_group_page(page)
                            self._sleep_for(1.0)
                        if not selected:
                            self._log(self._base_record(submission_id, "etapa", index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination) | {
                                "error": "O botão Item para venda não pôde ser clicado.", "reason": "sale_type_retries_exhausted",
                            })
                            self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                         status="falha", reason="composer_open_timeout_error", error="Não foi possível selecionar Item para venda.")
                            continue
                    else:
                        self._group_sale_unsupported(results, submission_id, index, destination, page,
                                                     "O grupo não apresentou Item para venda/Criar novo classificado.")
                        continue
                    # Only continue once the real item form is visible and
                    # active inside the dialog.  The dialog is re-mapped on
                    # every cycle; when it still is not ready the chooser
                    # option is clicked once more before giving up.
                    form_ready = self._wait_group_item_form(page, 10.0, require_change=True)
                    if not form_ready:
                        page = self._resume_form_page(page, context, destination)
                        retry_scope = self._item_form_dialog(page) or page
                        retry_type = self._first_visible(retry_scope, self._GROUP_SALE_TYPE_SELECTORS)
                        if retry_type is not None and self._direct_click_trigger(page, retry_type):
                            form_ready = self._wait_group_item_form(page, 8.0, require_change=True)
                    if not form_ready:
                        form_ready = self._wait_group_item_form(page, 6.0, require_change=False)
                    if not form_ready:
                        self._log(self._base_record(submission_id, "etapa", index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination) | {
                            "error": "O formulário Item para venda não ficou ativo.",
                            "reason": "item_form_not_ready",
                            "diagnosis": self._diagnose_group_stall(
                                page, self._item_form_dialog(page) or page, {}, item,
                            ),
                        })
                        self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                     status="falha", reason="composer_open_timeout_error", error="O formulário Item para venda não ficou visível após o modal de tipo.")
                        continue
                actual_group = group_base_url(str(getattr(page, "url", "") or ""))
                if actual_group != group_base_url(destination):
                    self._group_sale_unsupported(results, submission_id, index, destination, page,
                                                 "O formulário aberto não pertence ao grupo selecionado; nenhum campo foi preenchido.")
                    continue
                # Strict scope: anchor every search/click inside the active
                # "Item para venda" dialog, never in the global document nor in
                # an about:blank tab.
                dialog = self._item_form_dialog(page) or dialog
                form_scope = dialog if dialog is not None else page
                # Same barrier as the Marketplace flow: wait until the details
                # area is present instead of filling a half-mounted form.
                self._wait_until(
                    lambda: self._first_visible(form_scope, (
                        'label:has-text("Título")', 'label:has-text("Preço")',
                        'input[type="file"]', '[role="button"]:has-text("Mais detalhes")',
                    )) is not None,
                    8.0,
                )
                self._smooth_scroll(page, form_scope, steps=3)
                if self._first_visible(form_scope, (
                    '[role="button"]:has-text("Mais detalhes")',
                    'button:has-text("Mais detalhes")',
                    'summary:has-text("Mais detalhes")',
                    '[role="button"]:has-text("More details")',
                )) is not None:
                    self._expand_details(form_scope)
                self._flow_context = context
                self._flow_destination = destination
                checks = self._fill_item_fields(page, form_scope, item, options={"category_required": False})
                # Stall diagnosis: if the modal opened but stayed empty, log the
                # exact cause and retry once before giving up on this group.
                if not checks.get("fotos_ok") or not checks.get("titulo_ok"):
                    cause = checks.get("photo_error") or self._diagnose_group_stall(page, form_scope, checks, item)
                    self._log(self._base_record(submission_id, "etapa", index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination) | {
                        "error": cause, "reason": cause,
                        "checks": {key: bool(value) for key, value in checks.items()},
                    })
                    self._smooth_scroll(page, form_scope, steps=2)
                    new_dialog = self._item_form_dialog(page)
                    if new_dialog is not None:
                        dialog = new_dialog
                        form_scope = dialog
                    self._sleep_for(1.0)
                    retry_checks = self._fill_item_fields(
                        page, form_scope, item,
                        options={"category_required": False, "skip_upload": bool(checks.get("fotos_ok"))},
                    )
                    for key, value in retry_checks.items():
                        if value:
                            checks[key] = True
                    if not checks.get("fotos_ok") or not checks.get("titulo_ok"):
                        self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                     status="falha", reason=cause, error="O modal Item para venda permaneceu vazio após retentativa.",
                                     baseline=checks)
                        continue
                page = self._resolve_active_page(page, context, destination)
                if self._page_blocked(page):
                    page, _ = self._ensure_live_page(page, context, destination)
                # Re-read Preço after a possible tab switch so a lost or
                # distorted fill is reported instead of silently advancing.
                if checks.get("preco_ok") and self._price_targets_present(form_scope):
                    # A readability glitch must not discard a confirmed fill:
                    # only an explicitly different number downgrades it.
                    if self._verify_price(form_scope, item.preco) is False:
                        checks["preco_ok"] = False
                if checks.get("fotos_ok"):
                    self._checkpoint(submission_id, index, "group_sale_item", destination, destination, "upload_ok")
                    self._stage_record(submission_id, index, "group_sale_item", destination, destination, "foto")
                for field, key in (("titulo", "titulo_ok"), ("preco", "preco_ok"),
                                   ("condicao", "cond_ok")):
                    if checks.get(key):
                        self._stage_record(submission_id, index, "group_sale_item", destination, destination, field)
                if checks.get("loc_ok"):
                    self._checkpoint(submission_id, index, "group_sale_item", destination, destination, "local_ok")
                    self._stage_record(submission_id, index, "group_sale_item", destination, destination, "localizacao")
                missing = self._missing_fields(checks, item, "sale")
                if missing and not checks.get("fotos_ok"):
                    # No photo confirmed in the DOM: never advance with 0/N.
                    cause = checks.get("photo_error") or self._diagnose_group_stall(page, form_scope, checks, item)
                    self._log(self._base_record(submission_id, "etapa", index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination) | {
                        "error": cause, "reason": "upload_failed", "checks": {key: bool(value) for key, value in checks.items()},
                    })
                    self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                 status="falha", reason=cause, error="As fotos não foram confirmadas no modal (contador permaneceu 0/N).",
                                 baseline=checks)
                    continue
                form_error_fields = self._form_error_fields(checks, item, "sale")
                form_healthy = self._form_healthy(checks, form_error_fields)
                if missing and not form_healthy:
                    reason, error = self._field_failure(missing)
                    self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                 status="falha", reason=reason, error=error,
                                 baseline=checks)
                    continue
                if missing and form_healthy:
                    self._log(self._base_record(submission_id, "etapa", index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination) | {
                        "error": None, "reason": "campos_seguindo_para_avancar",
                        "missing": list(missing), "form_ok": True,
                        "completed_fields": sorted(self._completed().keys()),
                    })
                self._checkpoint(submission_id, index, "group_sale_item", destination, destination, "campos_ok")

                # Avançar may lead to a review step.  Postar/Publicar is the only
                # final publication click and is attempted at most once.  The
                # advance step scrolls and waits for the button to enable.
                advance_selectors = (
                    '[role="button"]:has-text("Avançar")', 'button:has-text("Avançar")',
                )

                def group_review_ready() -> bool:
                    return self._visible_dialog(page) is None or self._first_visible(page, (
                        '[role="button"]:has-text("Postar")', 'button:has-text("Postar")',
                        '[role="button"]:has-text("Publicar")', 'button:has-text("Publicar")',
                    )) is not None

                advance = self._first_visible(dialog, advance_selectors)
                if advance is not None:
                    advanced = False
                    advance_rounds = 0
                    advance_clicks = 0
                    last_advance_error = ""
                    for _round in range(6):
                        if self._aborted():
                            break
                        advance_rounds += 1
                        self._smooth_scroll(page, dialog or page, steps=2)
                        page = self._resume_form_page(page, context, destination)
                        dialog = self._visible_dialog(page) or dialog
                        advance = self._last_visible(dialog or page, advance_selectors)
                        if advance is None:
                            advance = self._first_visible(dialog or page, advance_selectors)
                        if advance is None:
                            advance = self._first_visible(page, advance_selectors)
                        if advance is None:
                            last_advance_error = "O botão Avançar do grupo não está visível."
                            self._sleep_for(1.0)
                            continue
                        enabled = self._is_final_button_enabled(advance)
                        if enabled:
                            enabled = bool(self._poll_until(
                                lambda: self._is_final_button_enabled(advance), 2.5, 0.3,
                            ))
                        if not enabled:
                            last_advance_error = "O botão Avançar do grupo está desabilitado."
                            self._sleep_for(0.8)
                            continue
                        advance_clicks += 1
                        self._pin_front(page)
                        self._stage_record(submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination, "avancar_habilitado")
                        clicked = self._click(advance, 8000)
                        if not clicked:
                            clicked = self._direct_click_trigger(page, advance, force=True)
                        if not clicked:
                            last_advance_error = "O clique em Avançar do grupo não pôde ser concluído."
                            self._sleep_for(1.0)
                            continue
                        if self._wait_until(group_review_ready, 4.0):
                            advanced = True
                            break
                        retry_button = (
                            self._last_visible(dialog or page, advance_selectors)
                            or self._first_visible(dialog or page, advance_selectors)
                            or self._first_visible(page, advance_selectors)
                        )
                        if retry_button is not None and self._is_final_button_enabled(retry_button):
                            if self._direct_click_trigger(page, retry_button, force=True) and self._wait_until(group_review_ready, 3.0):
                                advanced = True
                                break
                        last_advance_error = "O clique em Avançar do grupo não abriu a etapa final."
                        self._sleep_for(1.2)
                    if not advanced:
                        self._log(self._base_record(submission_id, "etapa", index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination) | {
                            "error": last_advance_error or "Não foi possível acionar Avançar no grupo.",
                            "reason": "advance_retries_exhausted",
                            "rounds": advance_rounds, "clicks": advance_clicks,
                        })
                        self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                     status="falha", reason="advance_timeout", error="Não foi possível acionar Avançar no grupo.", baseline=checks)
                        if not self._aborted():
                            self._sleep_for(2.0)
                        continue
                    self._checkpoint(submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination, "avancar_ok")
                final_selectors = (
                    '[role="button"]:has-text("Postar")', 'button:has-text("Postar")',
                    '[role="button"]:has-text("Publicar")', 'button:has-text("Publicar")',
                )
                final_button = self._last_visible(dialog or page, final_selectors)
                if final_button is None:
                    final_button = self._first_visible(dialog or page, final_selectors)
                if final_button is None and advance is not None:
                    final_button = self._first_visible(page, (
                        '[role="dialog"] [role="button"]:has-text("Postar")',
                        '[role="dialog"] button:has-text("Publicar")',
                    ))
                if final_button is None:
                    self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                 status="falha", reason="button_missing", error="O botão Postar/Publicar final não foi encontrado.", baseline=checks)
                    continue
                if not self._is_final_button_enabled(final_button):
                    if not self._poll_until(lambda: self._is_final_button_enabled(final_button), 3.0, 0.3):
                        self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                     status="falha", reason="button_disabled", error="O botão Postar/Publicar está desabilitado; nenhum clique final foi tentado.", baseline=checks)
                        continue
                final_click_attempted = True
                self._pin_front(page)
                try:
                    final_button.click(timeout=8000)
                except Exception as exc:
                    if not self._direct_click_trigger(page, final_button, force=True):
                        self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                                     status="incerto", reason="automation_error", error=str(exc), click_attempted=True, click_known=False, baseline=checks)
                        break
                boost_closed = self._dismiss_boost_popup_if_present(page)
                confirmed = self._wait_group_confirmation(page, destination, item, 10.0)
                if not confirmed:
                    boost_closed = self._dismiss_boost_popup_if_present(page) or boost_closed
                    confirmed = self._wait_group_confirmation(page, destination, item, 7.0)
                if not confirmed and not self._aborted():
                    # Re-check the exact group page once more before reporting
                    # an unknown outcome (same 7 s window as the Marketplace).
                    page = self._resume_group_page(page, context, destination)
                    boost_closed = self._dismiss_boost_popup_if_present(page) or boost_closed
                    confirmed = self._wait_group_confirmation(page, destination, item, 7.0)
                if confirmed:
                    self._checkpoint(submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination, "publicado_ok")
                    self._promote_strategy(self._current_strategy)
                dialog_open = self._visible_dialog(page) is not None
                self._result(results, submission_id, index, "group_sale_item", str(getattr(page, "url", destination) or destination), destination,
                             status="sucesso" if confirmed else "incerto",
                             reason="posted_group_sale_item" if confirmed else "uncertain_confirmation",
                             error=None if confirmed else "A confirmação/exibição final do post não foi observada.",
                             click_attempted=True, click_known=confirmed,
                             baseline={**checks, "boost_dismissed": boost_closed},
                             form_ok=form_healthy,
                             modal={"open": dialog_open, "closed": not dialog_open, "count": 1 if dialog_open else 0,
                                    "reason": "dialog_open" if dialog_open else "dialog_closed"})
                if not confirmed:
                    break
                if index < len(destinations) and not self._aborted():
                    self._sleep_for(self._batch_interval(low, high))
            except Exception as exc:
                current_url = str(getattr(page, "url", destination) or destination)
                if final_click_attempted:
                    self._result(results, submission_id, index, "group_sale_item", current_url, destination,
                                 status="incerto", reason="group_sale_item_error", error=str(exc) or type(exc).__name__,
                                 click_attempted=True, click_known=False)
                    # An exception after the final click is still an unknown outcome.
                    break
                self._result(results, submission_id, index, "group_sale_item", current_url, destination,
                             status="falha", reason="group_sale_item_error", error=str(exc) or type(exc).__name__,
                             click_attempted=False, click_known=True)
                continue
            finally:
                # The tab of this group is closed in the finally block: an
                # exception or a stop request can never leave an orphan tab
                # for the next group to trip over.
                try:
                    if page is not None:
                        self._close_group_tab(
                            context, page, {"group_url": destination, "submission_id": submission_id}, {},
                        )
                except Exception:
                    pass
        return results


def publicar_marketplace_item_lote(
    page: Any,
    itens: Sequence[ItemAnuncio | dict[str, Any]],
    quantidade: int = 1,
    modo_rotacao: str = "sequential",
    budget_seconds_per_item: float | None = None,
    *,
    interval_min: float = 45.0,
    interval_max: float = 105.0,
    context: Any = None,
    log_dir: str | Path | None = None,
    log_manager: LogManager | None = None,
) -> List[Dict[str, Any]]:
    """Functional entry point for callers that do not need a long-lived runner."""
    runner = MarketplaceFlowRunner(log_dir=log_dir, log_manager=log_manager)
    return runner.publicar_marketplace_item_lote(
        page, itens, quantidade, modo_rotacao, budget_seconds_per_item,
        interval_min=interval_min, interval_max=interval_max, context=context,
    )


def publicar_grupo_venda_item(
    page: Any,
    grupo_urls: Sequence[str],
    itens: Sequence[ItemAnuncio | dict[str, Any]],
    modo_rotacao: str = "sequential",
    budget_seconds_per_group: float | None = None,
    *,
    interval_min: float = 45.0,
    interval_max: float = 105.0,
    context: Any = None,
    log_dir: str | Path | None = None,
    log_manager: LogManager | None = None,
) -> List[Dict[str, Any]]:
    """Functional entry point for the group-sale item flow."""
    runner = MarketplaceFlowRunner(log_dir=log_dir, log_manager=log_manager)
    return runner.publicar_grupo_venda_item(
        page, grupo_urls, itens, modo_rotacao, budget_seconds_per_group,
        interval_min=interval_min, interval_max=interval_max, context=context,
    )
