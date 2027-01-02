"""Serialized persistent queue with submissionId anti-duplication.

The queue has three deliberately different controls: pause waits between
items, stop aborts further work, and clear removes explicitly selected history.
An uncertain item is never claimed again by the worker.
"""
from __future__ import annotations

import copy
import json
import random
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .urls import MARKETPLACE_URL, group_url, normalize_mode, normalize_text, valid_message, variation_index


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def normalize_queue_filters(filters: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    if filters is None:
        raw: dict[str, Any] = {}
    elif isinstance(filters, dict):
        raw = dict(filters)
    else:
        raise ValueError("Os filtros da fila devem ser um objeto.")
    raw.update(overrides)
    status = str(raw.get("status", "all") or "all").strip().lower()
    aliases = {
        "": "all", "todos": "all", "all": "all",
        "erro": "attention", "erros": "attention", "error": "attention", "errors": "attention",
        "atencao": "attention", "atenção": "attention", "attention": "attention",
        "falha": "falha", "failure": "falha", "failed": "falha",
        "incerto": "incerto", "uncertain": "incerto",
        "sucesso": "sucesso", "success": "sucesso", "succeeded": "sucesso",
        "queued": "queued", "na fila": "queued", "running": "running", "executando": "running",
    }
    if status not in aliases:
        raise ValueError("O filtro de status da fila é inválido.")
    return {"status": aliases[status], "query": str(raw.get("query", "") or "")}


def filter_queue_items(
    items: list[dict[str, Any]], filters: dict[str, Any] | None = None, **overrides: Any,
) -> list[dict[str, Any]]:
    """Filter a copy for a view; never mutate persistent queue state."""
    criteria = normalize_queue_filters(filters, **overrides)
    status = criteria["status"]
    query = normalize_text(criteria["query"])
    result = []
    for item in items:
        if status == "attention" and item.get("status") not in {"falha", "incerto"}:
            continue
        if status not in {"all", "attention"} and item.get("status") != status:
            continue
        if query:
            result_item = item.get("result") if isinstance(item.get("result"), dict) else {}
            haystack = " ".join(str(value or "") for value in (
                item.get("group_url"), item.get("message"), item.get("motivo"),
                item.get("submission_id"), item.get("status"), result_item.get("reason"),
                result_item.get("error"), result_item.get("status"),
            ))
            if query not in normalize_text(haystack):
                continue
        result.append(item)
    return result


def build_queue_entries(
    payload: dict[str, Any],
    default_urls: list[str] | None = None,
    default_variations: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build queue inputs in the domain layer, never in the browser UI.

    The caller may provide explicit ``entries`` for compatibility, but normal
    UI calls pass the draft fields here.  Marketplace destination, variation
    selection and media inclusion are publication rules and belong here.
    """
    if not isinstance(payload, dict):
        raise ValueError("Os dados da fila devem ser um objeto.")
    mode = normalize_mode(payload.get("mode", "common"))
    # Explicit empty lists are meaningful: do not resurrect an old draft and
    # accidentally enqueue content the user just cleared.
    urls = (payload.get("group_urls") or []) if "group_urls" in payload else (default_urls or [])
    if not isinstance(urls, list):
        raise ValueError("Os destinos da fila devem ser uma lista.")
    if mode == "marketplace":
        urls = [MARKETPLACE_URL]
    variations = (payload.get("variations") or []) if "variations" in payload else (default_variations or [])
    if not variations:
        variations = [{
            "id": "draft", "text": payload.get("message", ""),
            "photos": payload.get("photos", []), "video": payload.get("video"),
        }]
    if not isinstance(variations, list):
        raise ValueError("As variações da fila devem ser uma lista.")
    if any(not isinstance(item, dict) for item in variations):
        raise ValueError("Uma variação da fila é inválida.")
    if payload.get("include_media") is False:
        variations = [{**item, "photos": [], "video": None} for item in variations]
    if mode == "marketplace":
        variations = [item for item in variations if item.get("photos")]
        if not variations:
            raise ValueError("Adicione pelo menos uma foto para o Marketplace.")
    if not variations:
        raise ValueError("Adicione pelo menos uma mensagem com conteúdo.")

    rotation = str(payload.get("rotation", "random") or "random").strip().lower()
    rotation = {"sequential": "sequential", "sequence": "sequential", "random": "random", "off": "off", "disabled": "off"}.get(rotation)
    if rotation is None:
        raise ValueError("O modo de rotação é inválido.")
    entries = []
    previous = -1
    for position, url in enumerate(urls):
        if rotation == "sequential":
            index = position % len(variations)
        elif rotation == "off":
            index = 0
        else:
            # Keep the historical random behavior for API callers that do not
            # explicitly choose a rotation mode.
            index = variation_index(len(variations), previous, random.random())
        variation = variations[index]
        if not isinstance(variation, dict):
            raise ValueError("Uma variação da fila é inválida.")
        previous = index
        entries.append({
            "group_url": url, "mode": mode,
            "message": variation.get("text", variation.get("message", "")),
            "photos": variation.get("photos", variation.get("media", [])) or [],
            "video": variation.get("video"), "listing": payload.get("listing", {}),
        })
    return entries


class QueueManager:
    def __init__(self, repository, publisher, browser=None, log_manager=None, random_uniform=random.uniform, recover: bool = True):
        self.repository = repository
        self.publisher = publisher
        self.browser = browser
        self.log = log_manager
        self.random_uniform = random_uniform
        self._lock = threading.RLock()
        self._control = threading.Condition()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._recovered = False
        if recover:
            self.recover_interrupted()

    def _ensure_recovered(self) -> None:
        with self._lock:
            if not self._recovered:
                self.recover_interrupted()

    @staticmethod
    def _validate_delay(minimum: Any, maximum: Any) -> tuple[int, int]:
        try:
            low, high = int(minimum), int(maximum)
        except (TypeError, ValueError) as exc:
            raise ValueError("Os intervalos devem ser números inteiros.") from exc
        if low < 5 or high < low or high > 86400:
            raise ValueError("Use mínimo de 5 segundos e máximo entre o mínimo e 86400.")
        return low, high

    def recover_interrupted(self) -> None:
        """Never automatically resume a running item after a process restart."""
        with self._lock:
            # Recovery is for a previous process, never for the live worker.
            # A UI poll or a deferred startup callback must not mark the item
            # currently being published as uncertain.
            if self._thread and self._thread.is_alive():
                self._recovered = True
                return
            state = self.repository.get("queue.json")
            changed = False
            if state.get("running") or any(item.get("status") == "running" for item in state.get("items", [])):
                for item in state.get("items", []):
                    if item.get("status") == "running":
                        item["status"] = "incerto"
                        item["motivo"] = "A execução foi interrompida durante o envio. Confira o Facebook antes de repetir; nenhum reenvio automático foi feito."
                        item["click_attempted"] = None
                        item["click_known"] = False
                        item["finished_at"] = utc_now()
                        changed = True
                state["running"] = False
                state["interrupted"] = True
                state["paused"] = False
                state["stop_requested"] = False
                state["next_at"] = None
                state["updated_at"] = utc_now()
                changed = True
            if changed:
                self.repository.set("queue.json", state)
            self._recovered = True

    def enqueue(self, entries: list[dict[str, Any]], delay_min: Any = 45, delay_max: Any = 105, replace: bool = False) -> dict[str, Any]:
        self._ensure_recovered()
        low, high = self._validate_delay(delay_min, delay_max)
        if not isinstance(entries, list) or not entries:
            raise ValueError("Adicione pelo menos um destino à fila.")
        with self._lock:
            current = self.repository.get("queue.json")
            if current.get("running") or (self._thread and self._thread.is_alive()):
                raise RuntimeError("Aguarde a fila atual terminar antes de alterá-la.")
            if replace and any(item.get("status") in {"incerto", "running"} for item in current.get("items", [])):
                raise RuntimeError("A fila contém resultado incerto ou em execução; nenhum reenvio automático foi autorizado.")
            history = list(dict.fromkeys(current.get("history") or []))
            existing_submission_ids = {
                item.get("submission_id") for item in (current.get("items") or [])
                if item.get("submission_id")
            }
            new_items = []
            for index, raw in enumerate(entries):
                if not isinstance(raw, dict):
                    raise ValueError(f"O item {index + 1} é inválido.")
                mode = normalize_mode(raw.get("mode", "common"))
                destination = MARKETPLACE_URL if mode == "marketplace" else group_url(raw.get("group_url") or raw.get("url"))
                if not destination:
                    raise ValueError(f"O destino {index + 1} não é um link direto válido de grupo.")
                variation = raw.get("variation") if isinstance(raw.get("variation"), dict) else {}
                message = valid_message(raw.get("message", variation.get("text", variation.get("message", ""))))
                submission_id = str(raw.get("submission_id") or uuid.uuid4().hex)
                if not submission_id or len(submission_id) > 128 or any(char not in "abcdef0123456789-" for char in submission_id.lower()):
                    raise ValueError("submissionId inválido; use um identificador seguro.")
                if submission_id in history or submission_id in existing_submission_ids:
                    raise RuntimeError("submissionId duplicado; gere uma nova tentativa.")
                existing_submission_ids.add(submission_id)
                new_items.append({
                    "id": uuid.uuid4().hex, "submission_id": submission_id,
                    "group_url": destination, "mode": mode,
                    "original_mode": raw.get("original_mode") or raw.get("mode") or mode,
                    "message": message, "photos": copy.deepcopy(raw.get("photos") or []),
                    "video": copy.deepcopy(raw.get("video")) if raw.get("video") else None,
                    "listing": copy.deepcopy(raw.get("listing") or {}),
                    "status": "queued", "attempted": False, "click_attempted": False,
                    "click_known": True, "created_at": utc_now(), "result": None,
                    "confirmation_timeout_ms": int(raw.get("confirmation_timeout_ms", 30000)),
                })
            items = new_items if replace else list(current.get("items") or []) + new_items
            state = {
                **current, "run_id": uuid.uuid4().hex, "running": False,
                "interrupted": False if replace else bool(current.get("interrupted", False)),
                "paused": False if replace else bool(current.get("paused", False)),
                "stop_requested": False if replace else bool(current.get("stop_requested", False)),
                "items": items, "history": history,
                "delay_min": low, "delay_max": high, "created_at": utc_now(),
                "updated_at": utc_now(), "next_at": None,
            }
            self.repository.set("queue.json", state)
            if replace:
                self._stop_event.clear()
                self._pause_event.clear()
            return copy.deepcopy(state)

    def drop_stale_queued(self, keep_urls: list[str]) -> dict[str, Any]:
        """Remove sobras da execução anterior que não pertencem à seleção atual.

        Only ``queued`` rows are removed, and only when their destination is
        not part of the current selection.  Uncertain, running, failed and
        confirmed rows are preserved (they are history, not pending work), and
        ``history`` keeps every submission ID so nothing is ever re-executed.
        """
        self._ensure_recovered()
        destinations = []
        for value in keep_urls or []:
            destination = group_url(value)
            if destination and destination not in destinations:
                destinations.append(destination)
        keep = set(destinations)
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a fila terminar antes de alterá-la.")
            state = self.repository.get("queue.json")
            if state.get("running"):
                raise RuntimeError("Aguarde a fila terminar antes de alterá-la.")
            if state.get("paused"):
                raise RuntimeError("A fila está pausada; retome ou pare antes de trocar a seleção.")
            items = list(state.get("items") or [])
            kept, removed = [], 0
            for item in items:
                # Only the common publication queue is pruned here: Marketplace
                # sale rows are a different modality and are never touched.
                if item.get("status") == "queued" and normalize_mode(item.get("mode", "common")) == "common":
                    destination = group_url(item.get("group_url") or item.get("url"))
                    if destination and destination not in keep:
                        removed += 1
                        continue
                kept.append(item)
            if removed:
                state.update({
                    "items": kept, "running": False, "interrupted": False,
                    "paused": False, "stop_requested": False, "next_at": None,
                    "updated_at": utc_now(),
                })
                self.repository.set("queue.json", state)
                self._stop_event.clear()
                self._pause_event.clear()
            result = copy.deepcopy(state)
            result["removed"] = removed
            result["selection_size"] = len(destinations)
            return result

    def start(self) -> dict[str, Any]:
        self._ensure_recovered()
        with self._lock:
            state = self.repository.get("queue.json")
            if state.get("running") or (self._thread and self._thread.is_alive()):
                return copy.deepcopy(state)
            # A paused queue requires an explicit Resume; Start must never
            # accidentally release a pause.
            if state.get("paused") or self._pause_event.is_set():
                return copy.deepcopy(state)
            if not any(item.get("status") == "queued" for item in state.get("items", [])):
                return copy.deepcopy(state)
            self._stop_event.clear()
            self._pause_event.clear()
            state["running"] = True
            state["interrupted"] = False
            state["paused"] = False
            state["stop_requested"] = False
            state["next_at"] = None
            state["updated_at"] = utc_now()
            self.repository.set("queue.json", state)
            self._thread = threading.Thread(target=self._run, name="macrodiv-queue", daemon=True)
            self._thread.start()
            return copy.deepcopy(state)

    def _claim_next(self) -> dict[str, Any] | None:
        with self._lock:
            state = self.repository.get("queue.json")
            history = list(dict.fromkeys(state.get("history") or []))
            claimed = set(history)
            changed = False
            for item in state.get("items", []):
                if item.get("status") != "queued":
                    continue
                submission_id = item.get("submission_id")
                if not submission_id or submission_id in claimed:
                    item["status"] = "falha"
                    item["motivo"] = "submissionId ausente ou já utilizado; nenhum novo envio foi autorizado."
                    # This row was not executed by this worker, but a duplicate
                    # ID may belong to an earlier attempt whose click outcome is
                    # unknown. Never label it as proven "no click".
                    item["click_attempted"] = None
                    item["click_known"] = False
                    item["result"] = {
                        "status": "falha", "reason": "duplicate_submission_id",
                        "click_attempted": None, "click_known": False,
                    }
                    changed = True
                    continue
                claimed.add(submission_id)
                history.append(submission_id)
                item["status"] = "running"
                item["started_at"] = utc_now()
                item["motivo"] = "Executando uma única tentativa."
                state["history"] = history
                state["updated_at"] = utc_now()
                self.repository.set("queue.json", state)
                return copy.deepcopy(item)
            if changed:
                state["updated_at"] = utc_now()
                self.repository.set("queue.json", state)
            return None

    def _notify_control(self) -> None:
        with self._control:
            self._control.notify_all()

    def _wait_for_next(self, delay: float) -> bool:
        """Wait interruptibly, honoring pause and stop without busy spinning."""
        deadline = time.monotonic() + max(0.0, float(delay))
        with self._control:
            while not self._stop_event.is_set():
                if self._pause_event.is_set():
                    self._control.wait(timeout=0.5)
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._control.wait(timeout=min(remaining, 0.5))
            return False

    def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                if self._pause_event.is_set():
                    with self._lock:
                        state = self.repository.get("queue.json")
                        state["paused"] = True
                        state["next_at"] = None
                        state["updated_at"] = utc_now()
                        self.repository.set("queue.json", state)
                    self._wait_for_next(0.5)
                    continue
                item = self._claim_next()
                if item is None:
                    break
                try:
                    if self.browser is None:
                        raise RuntimeError("O serviço do Chromium não foi inicializado.")
                    result = self.publisher.publish(self.browser, item, cancel_event=self._stop_event)
                    result = self._validate_result(item, result)
                except Exception as exc:
                    # An unexpected exception during publication is conservatively
                    # uncertain: the click may already have reached the browser.
                    result = {
                        "status": "incerto", "ok": False,
                        "motivo": f"A execução foi interrompida sem confirmação: {exc}",
                        "reason": "runner_exception", "error": str(exc),
                        "attempted": True, "click_attempted": None, "click_known": False,
                        "keepTab": True,
                    }
                self._finish_item(item, result)
                state = self.repository.get("queue.json")
                if self._stop_event.is_set() or state.get("interrupted"):
                    break
                if self._pause_event.is_set() or state.get("paused"):
                    self._wait_for_next(0.5)
                    continue
                # The configured interval separates a confirmed publication from
                # the next destination.  Fast failures/discards advance immediately
                # instead of waiting as if something had been posted.
                succeeded = result.get("status") == "sucesso"
                if succeeded and any(entry.get("status") == "queued" for entry in state.get("items", [])):
                    low, high = int(state.get("delay_min", 45)), int(state.get("delay_max", 105))
                    delay = self.random_uniform(low, high)
                    next_at = utc_now()
                    state["next_at"] = time_epoch() + delay
                    state["next_at_iso"] = next_at
                    state["updated_at"] = utc_now()
                    self.repository.set("queue.json", state)
                    if not self._wait_for_next(delay):
                        break
                elif state.get("next_at") is not None:
                    state["next_at"] = None
                    state["next_at_iso"] = None
                    state["updated_at"] = utc_now()
                    self.repository.set("queue.json", state)
        finally:
            with self._lock:
                state = self.repository.get("queue.json")
                state["running"] = False
                state["next_at"] = None
                if self._stop_event.is_set():
                    state["interrupted"] = True
                    state["stop_requested"] = True
                if self._pause_event.is_set():
                    state["paused"] = True
                state["updated_at"] = utc_now()
                self.repository.set("queue.json", state)
            self._notify_control()

    @staticmethod
    def _validate_result(item: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(result, dict):
            return {"status": "incerto", "reason": "invalid_result", "motivo": "O publicador retornou um resultado inválido."}
        result = copy.deepcopy(result)
        if result.get("status") not in {"sucesso", "falha", "incerto"}:
            result.update({"status": "incerto", "reason": "unknown_status", "motivo": "Resultado não reconhecido; confirme manualmente."})
        if result.get("status") == "sucesso":
            # A success claim needs a known attempt, a complete baseline and a
            # recognized confirmation signal. A bare success string is not enough.
            baseline = result.get("baseline")
            evidence = result.get("evidence")
            valid_evidence = isinstance(evidence, dict) and evidence.get("kind") in {
                "own_post", "facebook_message", "modal_confirmation",
            }
            modal = result.get("modal") if isinstance(result.get("modal"), dict) else {}
            closure_confirmed = bool(
                isinstance(evidence, dict)
                and evidence.get("kind") == "modal_confirmation"
                and evidence.get("dialogClosed") is True
                and modal.get("closed") is True
            )
            modal_baseline = isinstance(baseline, dict) and baseline.get("kind") == "modal_close"
            if (
                not result.get("attempted") or not result.get("click_attempted")
                or (not result.get("click_known") and not closure_confirmed)
                or not isinstance(baseline, dict)
                or baseline.get("complete") is not True or not valid_evidence
                or (modal_baseline and not closure_confirmed)
            ):
                result.update({
                    "status": "incerto", "ok": False, "reason": "incomplete_confirmation",
                    "motivo": "O resultado de sucesso está incompleto; nenhum reenvio automático foi feito.",
                })
        result.setdefault("keepTab", True)
        return result

    def _finish_item(self, claimed: dict[str, Any], result: dict[str, Any]) -> None:
        with self._lock:
            state = self.repository.get("queue.json")
            for item in state.get("items", []):
                if item.get("id") == claimed.get("id") and item.get("submission_id") == claimed.get("submission_id"):
                    item.update({
                        "status": result.get("status", "incerto"), "motivo": result.get("motivo") or result.get("reason") or "",
                        "attempted": bool(result.get("attempted")),
                        "click_attempted": result.get("click_attempted"),
                        "click_known": result.get("click_known"),
                        "result": copy.deepcopy(result), "finished_at": utc_now(),
                        "baseline": copy.deepcopy(result.get("baseline")),
                        "verification": copy.deepcopy(result.get("verification")),
                        "modal": copy.deepcopy(result.get("modal")),
                        "evidence": copy.deepcopy(result.get("evidence")),
                        "catalogConfirmation": copy.deepcopy(result.get("catalogConfirmation")),
                        "strategy": copy.deepcopy(result.get("strategy")),
                        "restriction": bool(result.get("restriction")),
                    })
                    break
            if result.get("restriction"):
                # A Facebook/account restriction is different from an ordinary
                # per-group failure: stop further attempts, but do not rewrite
                # the failed item as uncertain or discard its report.
                state["interrupted"] = True
                state["stop_requested"] = True
                state["paused"] = False
                self._stop_event.set()
            state["updated_at"] = utc_now()
            self.repository.set("queue.json", state)
            self._notify_control()

    def pause(self) -> dict[str, Any]:
        self._ensure_recovered()
        with self._lock:
            state = self.repository.get("queue.json")
            active = bool(state.get("running") or (self._thread and self._thread.is_alive()))
            has_pending = any(item.get("status") in {"queued", "running"} for item in state.get("items", []))
            if not active and not has_pending:
                return copy.deepcopy(state)
            self._pause_event.set()
            state["paused"] = True
            state["next_at"] = None
            state["updated_at"] = utc_now()
            self.repository.set("queue.json", state)
            self._notify_control()
            return copy.deepcopy(state)

    def resume(self) -> dict[str, Any]:
        self._ensure_recovered()
        with self._lock:
            state = self.repository.get("queue.json")
            was_paused = bool(state.get("paused") or self._pause_event.is_set())
            self._pause_event.clear()
            if was_paused:
                state["paused"] = False
                state["interrupted"] = False
                state["stop_requested"] = False
                state["next_at"] = None
                state["updated_at"] = utc_now()
                self.repository.set("queue.json", state)
            self._notify_control()
            if was_paused and not state.get("running") and not (self._thread and self._thread.is_alive()):
                if any(item.get("status") == "queued" for item in state.get("items", [])):
                    return self.start()
            return copy.deepcopy(state)

    def stop(self) -> dict[str, Any]:
        self._ensure_recovered()
        with self._lock:
            self._stop_event.set()
            self._pause_event.clear()
            state = self.repository.get("queue.json")
            state["interrupted"] = True
            state["paused"] = False
            state["stop_requested"] = True
            state["next_at"] = None
            if not self._thread or not self._thread.is_alive():
                state["running"] = False
            state["updated_at"] = utc_now()
            self.repository.set("queue.json", state)
            self._notify_control()
            return copy.deepcopy(state)

    def abort(self) -> dict[str, Any]:
        """Explicit abort alias; it never retries an uncertain item."""
        return self.stop()

    def requeue_failed(self, confirm: bool = False) -> dict[str, Any]:
        """Manually requeue only failures known not to have clicked.

        A new submissionId is required because the old id remains in the audit
        history. Failed attempts with an unknown/actual click are left intact;
        uncertain items are never changed by this method.
        """
        self._ensure_recovered()
        with self._lock:
            if confirm is not True:
                raise ValueError("Confirme o reenvio manual das falhas sem clique.")
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a fila terminar antes de reenfileirar falhas.")
            state = self.repository.get("queue.json")
            requeued = 0
            protected = 0
            for item in state.get("items", []):
                if item.get("status") != "falha":
                    continue
                result = item.get("result") if isinstance(item.get("result"), dict) else {}
                # Do not invent `False` for legacy rows. At least one source
                # must explicitly say "no click", and any present unknown or
                # conflicting value protects the item. A missing field in one
                # source is okay when the other source is explicitly False.
                missing = object()
                item_clicked = item.get("click_attempted", missing)
                result_clicked = result.get("click_attempted", missing)
                observed_clicks = [value for value in (item_clicked, result_clicked) if value is not missing]
                if not observed_clicks or any(value is not False for value in observed_clicks):
                    protected += 1
                    continue
                old_id = item.get("submission_id")
                if old_id:
                    item["previous_submission_id"] = old_id
                item["submission_id"] = uuid.uuid4().hex
                item["status"] = "queued"
                item["last_result"] = copy.deepcopy(item.get("result"))
                item["result"] = None
                item["attempted"] = False
                item["click_attempted"] = False
                item["click_known"] = True
                item["motivo"] = "Falha sem clique reenfileirada manualmente com novo submissionId."
                item.pop("started_at", None)
                item.pop("finished_at", None)
                requeued += 1
            if requeued:
                state.update({
                    "run_id": uuid.uuid4().hex, "running": False, "interrupted": False, "paused": False,
                    "stop_requested": False, "next_at": None, "updated_at": utc_now(),
                })
                self._stop_event.clear()
                self._pause_event.clear()
                self.repository.set("queue.json", state)
            result_state = copy.deepcopy(state)
            result_state["requeued"] = requeued
            result_state["protected_failures"] = protected
            return result_state

    def retry_failed(self, confirm: bool = False) -> dict[str, Any]:
        """Compatibility name for the explicit, safe requeue operation."""
        return self.requeue_failed(confirm=confirm)

    @staticmethod
    def _known_click_result(item: dict[str, Any]) -> bool:
        """Whether both sources agree on a known, non-unknown click outcome."""
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        known_values = [item.get("click_known"), result.get("click_known")]
        missing = object()
        clicks = [value for value in (item.get("click_attempted", missing), result.get("click_attempted", missing)) if value is not missing]
        if not clicks or any(type(value) is not bool for value in clicks) or len(set(clicks)) != 1:
            return False
        if clicks[0] is False:
            # No click was attempted, so the absence of a click is known even
            # when the browser did not return a click acknowledgement.
            return True
        if not any(value is True for value in known_values):
            return False
        if any(value is not True for value in known_values if value is not None):
            return False
        return True

    @classmethod
    def _clearable_failure(cls, item: dict[str, Any]) -> bool:
        """Only an explicitly known *no click* failure is safe to discard.

        A clicked failure can still have an unknown publication outcome.  Its
        flags alone are not independent evidence; only an explicit Facebook
        failure response can make that outcome safe to discard.
        """
        if item.get("status") != "falha" or not cls._known_click_result(item):
            return False
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        clicked = item.get("click_attempted", result.get("click_attempted"))
        if clicked is not True:
            return True
        # A clicked failure is clearable only when independent Facebook
        # feedback explicitly describes the failed publication.  Observation
        # text, a closed modal, or click flags alone are not sufficient.
        evidence_items = [item.get("evidence"), result.get("evidence")]
        evidence_items = [value for value in evidence_items if value is not None]
        return bool(evidence_items) and all(
            isinstance(value, dict)
            and value.get("kind") == "facebook_message"
            and value.get("stage") == "resultado"
            for value in evidence_items
        )

    @classmethod
    def _confirmed_success(cls, item: dict[str, Any]) -> bool:
        if item.get("status") != "sucesso":
            return False
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        attempted = item.get("attempted", result.get("attempted"))
        clicked = item.get("click_attempted", result.get("click_attempted"))
        baseline = item.get("baseline") if isinstance(item.get("baseline"), dict) else result.get("baseline")
        evidence = item.get("evidence") if isinstance(item.get("evidence"), dict) else result.get("evidence")
        return bool(
            attempted is True and clicked is True and cls._known_click_result(item)
            and isinstance(baseline, dict) and baseline.get("complete") is True
            and isinstance(evidence, dict) and evidence.get("kind") in {"own_post", "facebook_message", "modal_confirmation"}
        )

    def clear_failed(self) -> dict[str, Any]:
        """Remove known failures while preserving unknown-click outcomes."""
        self._ensure_recovered()
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a fila terminar antes de limpar falhas.")
            state = self.repository.get("queue.json")
            kept = []
            cleared = 0
            for item in state.get("items", []):
                if self._clearable_failure(item):
                    cleared += 1
                else:
                    kept.append(item)
            state["items"] = kept
            state["running"] = False
            state["interrupted"] = False
            state["paused"] = False
            state["stop_requested"] = False
            state["next_at"] = None
            state["updated_at"] = utc_now()
            self._stop_event.clear()
            self._pause_event.clear()
            self.repository.set("queue.json", state)
            result = copy.deepcopy(state)
            result["cleared"] = cleared
            result["protected_failures"] = len(kept) - sum(item.get("status") != "falha" for item in kept)
            return result

    def clear_completed(self) -> dict[str, Any]:
        """Remove only fully confirmed successes; retain all other outcomes.

        History IDs are retained so a removed success can never be executed
        again merely because its row was cleared. Legacy successes without the
        required evidence remain visible for manual review.
        """
        self._ensure_recovered()
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a fila terminar antes de limpar concluídos.")
            state = self.repository.get("queue.json")
            kept = []
            cleared = 0
            for item in state.get("items", []):
                if self._confirmed_success(item):
                    cleared += 1
                else:
                    kept.append(item)
            state["items"] = kept
            state["updated_at"] = utc_now()
            self.repository.set("queue.json", state)
            result = copy.deepcopy(state)
            result["cleared"] = cleared
            result["protected"] = len(kept)
            return result

    def clear_for_startup(self) -> dict[str, Any]:
        """Drop stale queue rows kept from previous sessions.

        Runs once when the app opens: pending rows, old failures and confirmed
        successes are discarded so the next run starts clean.  ``incerto``
        rows are preserved because they may represent a click whose outcome is
        still unknown.  ``history`` is kept so preserved/removed submission IDs
        can never be executed again.  Settings, cookies, groups and logs are
        not touched.
        """
        self._ensure_recovered()
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a fila terminar antes de limpá-la.")
            state = self.repository.get("queue.json")
            items = list(state.get("items") or [])
            kept = [item for item in items if item.get("status") in {"incerto", "running"}]
            removed = len(items) - len(kept)
            history = list(dict.fromkeys(state.get("history") or []))
            for item in items:
                submission_id = item.get("submission_id")
                if submission_id and submission_id not in history:
                    history.append(submission_id)
            if removed or state.get("running") or state.get("interrupted") or state.get("paused") or state.get("next_at") is not None:
                state.update({
                    "items": kept, "history": history, "running": False,
                    "interrupted": False, "paused": False, "stop_requested": False,
                    "next_at": None, "updated_at": utc_now(),
                })
                self.repository.set("queue.json", state)
                self._stop_event.clear()
                self._pause_event.clear()
            result = copy.deepcopy(state)
            result["cleared"] = removed
            result["preserved"] = len(kept)
            return result

    def clear(self, include_uncertain: bool = False, confirm_uncertain: bool = False, clear_history: bool = True) -> dict[str, Any]:
        """Clear queue history only after an explicit caller request.

        Uncertain items are protected by default.  Removing them requires both
        flags because they may represent a click whose outcome is unknown.
        Connection settings, cookies, groups and log files are not touched.
        """
        self._ensure_recovered()
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a fila terminar antes de limpá-la.")
            state = self.repository.get("queue.json")
            protected = [item for item in state.get("items", []) if item.get("status") in {"incerto", "running"}]
            if protected and include_uncertain is not True:
                raise RuntimeError("A fila contém resultados incertos; eles foram preservados. Use uma limpeza explícita com confirmação.")
            if protected and confirm_uncertain is not True:
                raise RuntimeError("Confirme explicitamente a remoção de resultados incertos.")
            kept = [] if include_uncertain is True else protected
            if clear_history:
                history = [item.get("submission_id") for item in kept if item.get("submission_id")]
            else:
                history = list(dict.fromkeys(state.get("history") or []))
            state.update({
                "items": kept, "history": history, "running": False,
                "interrupted": False, "paused": False, "stop_requested": False,
                "next_at": None, "updated_at": utc_now(),
            })
            self._stop_event.clear()
            self._pause_event.clear()
            self.repository.set("queue.json", state)
            return copy.deepcopy(state)

    def get_state(self, recover: bool = True, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        # The lightweight boot snapshot must not perform process recovery.
        # Normal callers keep the historical implicit recovery behavior.
        if recover:
            self._ensure_recovered()
        with self._lock:
            state = copy.deepcopy(self.repository.get("queue.json"))
        items = state.get("items", [])
        state["working"] = bool(self._thread and self._thread.is_alive())
        state["paused"] = bool(state.get("paused", False))
        state["stop_requested"] = bool(state.get("stop_requested", False))

        def counts(rows: list[dict[str, Any]]) -> dict[str, int]:
            return {
                "total": len(rows),
                "sucesso": sum(item.get("status") == "sucesso" for item in rows),
                "falha": sum(item.get("status") == "falha" for item in rows),
                "incerto": sum(item.get("status") == "incerto" for item in rows),
                "queued": sum(item.get("status") == "queued" for item in rows),
                "running": sum(item.get("status") == "running" for item in rows),
            }

        # Counts describe the persistent queue.  A filtered view is a fresh
        # projection on every call and never changes the persisted items.
        state["counts"] = counts(items)
        if filters is not None:
            visible = filter_queue_items(items, filters)
            state["all_items"] = copy.deepcopy(items)
            state["items"] = visible
            state["visible_counts"] = counts(visible)
            state["filters"] = normalize_queue_filters(filters)
            state["filtered"] = True
        else:
            state["visible_counts"] = copy.deepcopy(state["counts"])
            state["filtered"] = False
        return state

    def get_filtered_state(self, filters: dict[str, Any] | None = None, recover: bool = True) -> dict[str, Any]:
        return self.get_state(recover=recover, filters={} if filters is None else filters)

    def report(self) -> dict[str, Any]:
        state = self.get_state()
        return {
            "app": "MACRODIV", "version": 1,
            "exportedAt": utc_now(), "runId": state.get("run_id"),
            "startedAt": state.get("created_at"), "finishedAt": state.get("updated_at"),
            "settings": {"delay_min": state.get("delay_min"), "delay_max": state.get("delay_max")},
            "paused": state.get("paused"), "stopRequested": state.get("stop_requested"),
            "counts": state.get("counts"), "items": state.get("items", []),
        }

    def write_report(self, destination: str | Path) -> Path:
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.report(), ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)


def time_epoch() -> float:
    return time.time()
