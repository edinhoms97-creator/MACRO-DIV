"""Serialized persistent queue with submissionId anti-duplication."""
from __future__ import annotations

import copy
import json
import random
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .urls import MARKETPLACE_URL, group_url, normalize_mode, valid_message


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class QueueManager:
    def __init__(self, repository, publisher, browser=None, log_manager=None, random_uniform=random.uniform):
        self.repository = repository
        self.publisher = publisher
        self.browser = browser
        self.log = log_manager
        self.random_uniform = random_uniform
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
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
                state["next_at"] = None
                state["updated_at"] = utc_now()
                changed = True
            if changed:
                self.repository.set("queue.json", state)

    def enqueue(self, entries: list[dict[str, Any]], delay_min: Any = 45, delay_max: Any = 105, replace: bool = False) -> dict[str, Any]:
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
                message = valid_message(raw.get("message", raw.get("variation", {}).get("text", "")))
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
                "interrupted": False, "items": items, "history": history,
                "delay_min": low, "delay_max": high, "created_at": utc_now(),
                "updated_at": utc_now(), "next_at": None,
            }
            self.repository.set("queue.json", state)
            return copy.deepcopy(state)

    def start(self) -> dict[str, Any]:
        with self._lock:
            state = self.repository.get("queue.json")
            if state.get("running") or (self._thread and self._thread.is_alive()):
                return copy.deepcopy(state)
            if not any(item.get("status") == "queued" for item in state.get("items", [])):
                return copy.deepcopy(state)
            self._stop_event.clear()
            state["running"] = True
            state["interrupted"] = False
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
                    item["motivo"] = "submissionId já utilizado; nenhum novo envio foi autorizado."
                    item["result"] = {"status": "falha", "reason": "duplicate_submission_id", "click_attempted": False}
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

    def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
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
                if any(entry.get("status") == "queued" for entry in state.get("items", [])):
                    low, high = int(state.get("delay_min", 45)), int(state.get("delay_max", 105))
                    delay = self.random_uniform(low, high)
                    next_at = utc_now()
                    # Store an epoch as well as an ISO display value for simple
                    # UI formatting and persistent scheduling diagnostics.
                    state["next_at"] = time_epoch() + delay
                    state["next_at_iso"] = next_at
                    state["updated_at"] = utc_now()
                    self.repository.set("queue.json", state)
                    if self._stop_event.wait(delay):
                        break
        finally:
            with self._lock:
                state = self.repository.get("queue.json")
                state["running"] = False
                state["next_at"] = None
                state["updated_at"] = utc_now()
                if self._stop_event.is_set():
                    state["interrupted"] = True
                self.repository.set("queue.json", state)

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
                state["interrupted"] = True
                self._stop_event.set()
            state["updated_at"] = utc_now()
            self.repository.set("queue.json", state)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            state = self.repository.get("queue.json")
            state["interrupted"] = True
            state["next_at"] = None
            if not self._thread or not self._thread.is_alive():
                state["running"] = False
            state["updated_at"] = utc_now()
            self.repository.set("queue.json", state)
            return copy.deepcopy(state)

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            state = copy.deepcopy(self.repository.get("queue.json"))
        items = state.get("items", [])
        state["working"] = bool(self._thread and self._thread.is_alive())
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
    from time import time
    return time()
