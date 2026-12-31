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

    def read_jsonl(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(1000, int(limit)))
        try:
            lines = self.jsonl_path.read_text(encoding="utf-8").splitlines()[-limit:]
        except FileNotFoundError:
            return []
        result = []
        for line in lines:
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    result.append(value)
            except json.JSONDecodeError:
                continue
        return result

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
