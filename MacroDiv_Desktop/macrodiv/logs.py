"""Incremental JSONL/TXT logs; no HTTP server is involved."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from .urls import normalize_text


DEBUG_MODAL_REASONS = frozenset({
    "editor_missing", "identity_missing", "composer_open_timeout_error",
})


def _safe_debug_url(value: Any) -> str | None:
    """Keep a destination path, never query strings or userinfo credentials."""
    if value is None or not isinstance(value, (str, int, float)):
        return None
    raw = str(value)
    try:
        parts = urlsplit(raw)
        if parts.scheme in {"http", "https"} and parts.netloc:
            # Remove userinfo as well as query/fragment, which can contain
            # session or anti-CSRF values even when they are not named token.
            if re.search(r"(?i)(?:cookie|token|secret|password|authorization|session|fb_dtsg|lsd|c_user|xs|datr|dtsg|reg_fb_gate|jwt|api[_-]?key)", unquote(parts.path)):
                return None
            netloc = parts.netloc.rsplit("@", 1)[-1]
            return urlunsplit((parts.scheme, netloc, parts.path, "", ""))[:1000]
        if raw in {"about:blank", "chrome://newtab"}:
            return raw
    except ValueError:
        pass
    return None


def _safe_debug_text(value: Any) -> str:
    """Redact common secret assignments without retaining browser payloads."""
    if value is None:
        return ""
    if not isinstance(value, (str, int, float, bool)):
        return "[redacted]"
    text = str(value)
    text = re.sub(r"https?://[^\s]+", lambda match: _safe_debug_url(match.group(0)) or "", text)
    text = re.sub(r"([?&][^=&\s]+)=([^&\s]*)", r"\1=[redacted]", text)
    sensitive = r"(?:cookies?|tokens?|secrets?|passwords?|authorization|session|fb_dtsg|lsd|c_user|xs|datr|dtsg|reg_fb_gate|jwt|api[_-]?key|access_token|refresh_token|id_token)"
    # Redact every key/value assignment, including Facebook cookie names that
    # are not labelled as "token". URLs were already reduced to path-only.
    text = re.sub(
        r"(?i)\b[a-z_][a-z0-9_-]*\b[\"']?\s*[:=]\s*[\"']?[^\s,;\"']+",
        "[redacted]", text,
    )
    # A bare key followed by a value (for example, "cookie abc") is not a
    # safe assignment to preserve. Redact the whole field in that case.
    if re.search(rf"(?i)\b{sensitive}\b", text):
        return "[redacted]"
    return text[:1000]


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


def normalize_modal(modal: Any) -> dict[str, Any]:
    """Fill dialog fields from the strongest observed snapshot.

    Unknown values stay unknown; a count, an explicit open state, or a closed
    state is enough to derive the other fields without claiming a publication.
    """
    if not isinstance(modal, dict):
        return {"open": None, "closed": None, "count": None, "reason": "not_observed"}
    result = dict(modal)
    count = result.get("count")
    if isinstance(count, bool):
        count = None
    elif count is not None:
        try:
            count = int(count)
        except (TypeError, ValueError):
            count = None
        if count is not None and count < 0:
            count = None
    open_value = result.get("open") if isinstance(result.get("open"), bool) else None
    closed_value = result.get("closed") if isinstance(result.get("closed"), bool) else None
    if count is not None:
        open_value = count > 0
        closed_value = count == 0
    else:
        if open_value is not None and closed_value is None:
            closed_value = not open_value
        if closed_value is not None and open_value is None:
            open_value = not closed_value
        if open_value is False or closed_value is True:
            count = 0
    if result.get("reason"):
        reason = str(result["reason"])
    elif result.get("busy") is True and open_value:
        reason = "dialog_busy"
    elif open_value:
        reason = "dialog_open"
    elif closed_value:
        reason = "dialog_closed"
    elif all(result.get(key) is None for key in ("open", "closed", "count", "busy")):
        reason = "not_observed"
    else:
        reason = "dialog_unknown"
    result.update({"open": open_value, "closed": closed_value, "count": count, "reason": reason})
    return result


class LogManager:
    def __init__(self, directory: str | os.PathLike[str]):
        self.directory = Path(directory)
        # Opening the UI must not touch the log folder until there is an event.
        self.jsonl_path = self.directory / "envios.jsonl"
        self.txt_path = self.directory / "envios.txt"
        self.debug_modal_path = self.directory / "debug_modal.json"
        self._lock = threading.RLock()

    @staticmethod
    def now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def record(
        self, submission_id: str, event: str, **fields: Any,
    ) -> dict[str, Any]:
        raw_modal = fields.pop("modal", None)
        modal = normalize_modal(raw_modal) if isinstance(raw_modal, dict) else raw_modal
        reason = fields.pop("reason", None)
        if reason is None and isinstance(modal, dict) and modal.get("reason") not in {"not_observed", "dialog_unknown"}:
            reason = modal.get("reason")
        entry = {
            "ts": self.now(), "log_id": uuid.uuid4().hex,
            "submission_id": submission_id, "event": event,
            "attempt": fields.pop("attempt", 1),
            "strategy": fields.pop("strategy", None),
            "url": fields.pop("url", None),
            "grupo_url": fields.pop("grupo_url", fields.pop("destination", None)),
            "error": fields.pop("error", None),
            "reason": reason,
            "modal": modal,
            **fields,
        }
        line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
        reason = entry.get("reason") or entry.get("error") or "-"
        modal = entry.get("modal") if isinstance(entry.get("modal"), dict) else {}
        txt = (
            f"[{entry['ts']}] id={entry['log_id']} submission={submission_id} "
            f"event={event} attempt={entry['attempt']} strategy={entry.get('strategy')} "
            f"url={entry.get('url') or ''} reason={reason} "
            f"modal_open={modal.get('open')} modal_closed={modal.get('closed')} "
            f"modal_count={modal.get('count')} modal_reason={modal.get('reason') or 'not_observed'}\n"
        )
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            # Both files are written under the same lock and synchronized before
            # the event is acknowledged. An OS error is never hidden as a log
            # success; callers can then preserve the uncertain publication state.
            with self.jsonl_path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
            with self.txt_path.open("a", encoding="utf-8") as handle:
                handle.write(txt)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                directory_fd = os.open(self.directory, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                # Directory fsync is not available on every supported platform;
                # the two file fsync operations above are the required barrier.
                pass
        return entry

    def write_debug_modal(self, payload: dict[str, Any]) -> Path | None:
        """Write the small, whitelisted modal diagnostic only for known failures."""
        reason = str(payload.get("reason") or "")
        if reason not in DEBUG_MODAL_REASONS:
            return None
        count = payload.get("modal_count")
        if isinstance(count, bool):
            count = None
        elif count is not None:
            try:
                count = int(count)
                if count < 0:
                    count = None
            except (TypeError, ValueError):
                count = None
        labels = payload.get("dialog_labels")
        if not isinstance(labels, list):
            labels = []
        safe_labels = [_safe_debug_text(label) for label in labels[:40] if label is not None]
        safe = {
            "url": _safe_debug_url(payload.get("url")),
            "modal_count": count,
            "dialog_labels": safe_labels,
            "composer_found": payload.get("composer_found") is True,
            "post_btn_enabled": payload.get("post_btn_enabled") is True,
            "error": _safe_debug_text(payload.get("error") or payload.get("motivo") or ""),
            "reason": reason,
        }
        temporary = None
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.directory,
                    prefix=self.debug_modal_path.name + ".", suffix=".tmp", delete=False,
                ) as handle:
                    temporary = Path(handle.name)
                    json.dump(safe, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.debug_modal_path)
            finally:
                if temporary and temporary.exists():
                    temporary.unlink()
        return self.debug_modal_path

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
