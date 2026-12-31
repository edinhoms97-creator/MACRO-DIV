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

from .urls import MARKETPLACE_URL, group_url, normalize_mode, valid_message


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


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
                if any(entry.get("status") == "queued" for entry in state.get("items", [])):
                    low, high = int(state.get("delay_min", 45)), int(state.get("delay_max", 105))
                    delay = self.random_uniform(low, high)
                    next_at = utc_now()
                    state["next_at"] = time_epoch() + delay
                    state["next_at_iso"] = next_at
                    state["updated_at"] = utc_now()
                    self.repository.set("queue.json", state)
                    if not self._wait_for_next(delay):
                        break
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
            if (
                not result.get("attempted") or not result.get("click_attempted")
                or not result.get("click_known") or not isinstance(baseline, dict)
                or baseline.get("complete") is not True or not valid_evidence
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

    def clear_failed(self) -> dict[str, Any]:
        """Remove only known failures, preserving uncertain results and logs."""
        self._ensure_recovered()
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Aguarde a fila terminar antes de limpar falhas.")
            state = self.repository.get("queue.json")
            state["items"] = [item for item in state.get("items", []) if item.get("status") != "falha"]
            state["running"] = False
            state["interrupted"] = False
            state["paused"] = False
            state["stop_requested"] = False
            state["next_at"] = None
            state["updated_at"] = utc_now()
            self._stop_event.clear()
            self._pause_event.clear()
            self.repository.set("queue.json", state)
            return copy.deepcopy(state)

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

    def get_state(self, recover: bool = True) -> dict[str, Any]:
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
        state["counts"] = {
            "total": len(items),
            "sucesso": sum(item.get("status") == "sucesso" for item in items),
            "falha": sum(item.get("status") == "falha" for item in items),
            "incerto": sum(item.get("status") == "incerto" for item in items),
            "queued": sum(item.get("status") == "queued" for item in items),
            "running": sum(item.get("status") == "running" for item in items),
        }
        return state

    def report(self) -> dict[str, Any]:
        state = self.get_state()
        return {
            "app": "Macro Divulgações Desktop", "version": 1,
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
