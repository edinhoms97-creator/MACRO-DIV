"""Incremental JSONL/TXT logs; no HTTP server is involved."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .urls import normalize_text


def filter_log_entries(
    items: list[dict[str, Any]], filters: dict[str, Any] | None = None, **overrides: Any,
) -> list[dict[str, Any]]:
    """Filter diagnostic events without changing the incremental log files."""
    raw = dict(filters or {})
    raw.update(overrides)
    status = str(raw.get("status", "all") or "all").strip().lower()
    aliases = {
        "all": "all", "todos": "all", "": "all",
        "erro": "attention", "erros": "attention", "error": "attention", "errors": "attention",
        "atencao": "attention", "atenção": "attention", "attention": "attention",
        "falha": "falha", "failed": "falha", "incerto": "incerto", "uncertain": "incerto",
        "sucesso": "sucesso", "success": "sucesso",
    }
    if status not in aliases:
        raise ValueError("O filtro de logs é inválido.")
    status = aliases[status]
    query = normalize_text(raw.get("query", ""))
    result = []
    for entry in items:
        entry_status = str(entry.get("status") or "").lower()
        # Do not infer a status for legacy/progress rows.  In particular, a
        # bare reason is not proof of failure and a missing status is not proof
        # of uncertainty; such rows remain visible only in the unfiltered view.
        if status == "attention" and entry_status not in {"falha", "incerto"}:
            continue
        if status not in {"all", "attention"} and entry_status != status:
            continue
        if query:
            modal = entry.get("modal") if isinstance(entry.get("modal"), dict) else {}
            haystack = " ".join(str(value or "") for value in (
                entry.get("event"), entry.get("reason"), entry.get("error"),
                entry.get("status"), entry.get("submission_id"), entry.get("url"),
                entry.get("grupo_url"), modal.get("open"), modal.get("count"),
            ))
            if query not in normalize_text(haystack):
                continue
        result.append(entry)
    return result


class LogManager:
    def __init__(self, directory: str | os.PathLike[str]):
        self.directory = Path(directory)
        # Opening the UI must not touch the log folder until there is an event.
        self.jsonl_path = self.directory / "envios.jsonl"
        self.txt_path = self.directory / "envios.txt"
        self._lock = threading.RLock()

    @staticmethod
    def now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def record(
        self, submission_id: str, event: str, **fields: Any,
    ) -> dict[str, Any]:
        entry = {
            "ts": self.now(), "log_id": uuid.uuid4().hex,
            "submission_id": submission_id, "event": event,
            "attempt": fields.pop("attempt", 1),
            "strategy": fields.pop("strategy", None),
            "url": fields.pop("url", None),
            "grupo_url": fields.pop("grupo_url", fields.pop("destination", None)),
            "error": fields.pop("error", None),
            "reason": fields.pop("reason", None),
            "modal": fields.pop("modal", None),
            **fields,
        }
        line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
        reason = entry.get("reason") or entry.get("error") or "-"
        modal = entry.get("modal") or {}
        txt = (
            f"[{entry['ts']}] id={entry['log_id']} submission={submission_id} "
            f"event={event} attempt={entry['attempt']} strategy={entry.get('strategy')} "
            f"url={entry.get('url') or ''} reason={reason} "
            f"modal_open={modal.get('open')} modal_count={modal.get('count')}\n"
        )
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            with self.jsonl_path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
            with self.txt_path.open("a", encoding="utf-8") as handle:
                handle.write(txt)
                handle.flush()
        return entry

    def read_jsonl(self, limit: int = 100, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(1000, int(limit)))
        try:
            lines = self.jsonl_path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        if filters is None:
            lines = lines[-limit:]
        result = []
        for line in lines:
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    result.append(value)
            except json.JSONDecodeError:
                continue
        if filters is not None:
            result = filter_log_entries(result, filters)
        return result[-limit:]

    def read_text(self, limit: int = 100) -> str:
        try:
            return "\n".join(self.txt_path.read_text(encoding="utf-8").splitlines()[-limit:]) + "\n"
        except FileNotFoundError:
            return ""

    def export(self, format_name: str, destination: str | os.PathLike[str]) -> Path:
        if format_name not in {"txt", "jsonl"}:
            raise ValueError("Formato de log inválido.")
        source = self.txt_path if format_name == "txt" else self.jsonl_path
        if not source.exists():
            raise FileNotFoundError("Ainda não há logs para baixar.")
        target = Path(destination)
        target.write_bytes(source.read_bytes())
        return target

    def open_folder(self) -> None:
        if os.name == "nt":
            os.startfile(str(self.directory))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(self.directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
