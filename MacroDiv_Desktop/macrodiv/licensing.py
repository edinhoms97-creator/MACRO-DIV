"""Licenciamento local do MACRODIV (chaves MCR-, sem pagamento no app).

Regras:
- Sem QR Code / chave PIX / checkout de pagamento dentro do app: o pagamento
  acontece 100% fora (link/WhatsApp).  O modal de ativacao apenas mostra o QR
  Code/botao de atendimento (suporte), nunca cobra no aplicativo.
- Chaves aceitas: prefixo ``MCR-`` (``MCR-T7-``, ``MCR-M1-``, ``MCR-M3-``,
  ``MCR-M6-``, ``MCR-M12-``).  A chave e normalizada (maiusculas, sem espacos)
  e comparada somente por SHA-256.
- Chaves ``WAS-`` sao rejeitadas: pertencem ao produto WAS A SENDER; este app
  so aceita chaves com escopo de produto ``macrodiv``.
- Depois de validar, grava ``%LOCALAPPDATA%\\MACRODIV\\license.dat`` com
  ``produto: "macrodiv"``, ``plan_code``, ``key_hash``, datas e status.
- No startup le primeiro o arquivo local; so abre o modal quando ele nao
  existe, esta invalido/corrompido ou expirou (excluir o arquivo permite
  testar outra chave).
- Nenhum token administrativo e embutido no cliente.

A validacao online (opcional) usa SOMENTE a chave publica ``publishable`` do
Supabase e a RPC ``validate_license_macrodiv``.  Falha de rede nunca bloqueia
uma licenca local valida.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable

PRODUCT_CODE = "macrodiv"

# Planos MCR- reconhecidos pela RPC (plan_code) e sua duracao local.
PLAN_DURATIONS = {
    "T7": timedelta(days=7),
    "M1": timedelta(days=31),
    "M3": timedelta(days=92),
    "M6": timedelta(days=183),
    "M12": timedelta(days=366),
}
PLAN_PREFIXES = {"MCR-T7-": "T7", "MCR-M1-": "M1", "MCR-M3-": "M3", "MCR-M6-": "M6", "MCR-M12-": "M12"}

# Chave publica (publishable) — segura no cliente. Nao embutir segredos.
SUPABASE_URL = "https://knwyyngxbjeuxauzibcg.supabase.co"
SUPABASE_PUBLISHABLE_KEY = "sb_publishable_epxzVoI29mId9Z4REcqVnA_foPzhKKi"
VALIDATE_RPC = "validate_license_macrodiv"

_KEY_CHARS = re.compile(r"^[A-Z0-9-]{12,80}$")
_NETWORK_TIMEOUT = 5.0


def normalize_key(value: Any) -> str:
    """Uppercase, strip accents/spaces and unify separators for comparison."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(char for char in text if ord(char) >= 32).strip().upper()
    text = re.sub(r"[\s\u200b-\u200d\ufeff]+", "", text)
    return text


def key_hash(key: Any) -> str:
    return sha256(normalize_key(key).encode("utf-8")).hexdigest()


def detect_plan(key: Any) -> tuple[str, str]:
    """Return (product_scope, plan_code) from the key prefix.

    ``WAS-`` keys resolve to ``("was", "")`` so callers can reject them with a
    product-scope error instead of a generic invalid-key error.
    """
    normalized = normalize_key(key)
    if normalized.startswith("WAS-"):
        return "was", ""
    for prefix, plan in PLAN_PREFIXES.items():
        if normalized.startswith(prefix):
            return PRODUCT_CODE, plan
    if normalized.startswith("MCR-"):
        return PRODUCT_CODE, ""
    return "unknown", ""


def _default_license_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "MACRODIV"
    return Path.home() / ".macrodiv"


def default_license_dir() -> Path:
    return _default_license_dir()


class LicenseManager:
    """Local-first license store with optional online validation."""

    def __init__(
        self,
        directory: str | os.PathLike[str] | None = None,
        now: Callable[[], datetime] | None = None,
        validator: Callable[[str, str], dict[str, Any] | None] | None = None,
    ):
        self.directory = Path(directory) if directory else _default_license_dir()
        self.path = self.directory / "license.dat"
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._validator = validator
        self._serializable = False

    # ------------------------------------------------------------ helpers
    def _now_iso(self) -> str:
        return self._now().astimezone(timezone.utc).isoformat(timespec="seconds")

    def last_diagnostic_path(self) -> str:
        """Path kept for diagnostics/logging (never contains the raw key)."""
        try:
            return str(self.path)
        except Exception:
            return ""

    def _write_local(self, record: dict[str, Any]) -> bool:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, self.path)
            return True
        except Exception:
            return False

    def delete_local(self) -> bool:
        try:
            if self.path.exists():
                self.path.unlink()
            return True
        except Exception:
            return False

    def _parse_expiry(self, value: Any) -> datetime | None:
        if not value:
            return None
        try:
            text = str(value).replace("Z", "+00:00")
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except Exception:
            return None

    def _evaluate_local(self, record: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(record, dict):
            return {"valid": False, "status": "missing", "reason": "license_file_missing"}
        if record.get("produto") != PRODUCT_CODE:
            return {"valid": False, "status": "invalid", "reason": "product_scope_mismatch"}
        plan = str(record.get("plan_code") or "")
        if plan not in PLAN_DURATIONS:
            return {"valid": False, "status": "invalid", "reason": "invalid_plan"}
        stored_hash = str(record.get("key_hash") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", stored_hash or ""):
            return {"valid": False, "status": "invalid", "reason": "invalid_key_hash"}
        status = str(record.get("status") or "")
        if status == "revoked":
            return {"valid": False, "status": "revoked", "reason": "license_revoked"}
        expires = self._parse_expiry(record.get("expires_at"))
        if expires is None:
            return {"valid": False, "status": "invalid", "reason": "invalid_expiry"}
        if expires <= self._now():
            return {
                "valid": False, "status": "expirado", "reason": "license_expired",
                "plan_code": plan, "expires_at": record.get("expires_at"),
            }
        info = {
            "valid": True, "status": "ativa", "plan_code": plan,
            "key_hash": stored_hash, "issued_at": record.get("issued_at"),
            "activated_at": record.get("activated_at"),
            "expires_at": record.get("expires_at"),
            "last_validated_at": record.get("last_validated_at"),
            "path": self.last_diagnostic_path(),
        }
        return info

    # ------------------------------------------------------------ public
    def status(self) -> dict[str, Any]:
        """Read only the local license file (used at startup and in the UI)."""
        record: dict[str, Any] | None = None
        try:
            if self.path.is_file():
                record = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            record = None
        info = self._evaluate_local(record)
        info.setdefault("plan_code", (record or {}).get("plan_code") if isinstance(record, dict) else "")
        info["path"] = self.last_diagnostic_path()
        info["produto"] = PRODUCT_CODE
        return info

    def _validate_online(self, key: str, plan: str) -> dict[str, Any] | None:
        if self._validator is not None:
            try:
                return self._validator(key_hash(key), plan)
            except Exception:
                return None
        if not SUPABASE_PUBLISHABLE_KEY or not SUPABASE_URL:
            return None
        try:
            from urllib.request import Request, urlopen
        except Exception:
            return None
        body = json.dumps({"p_key_hash": key_hash(key), "p_plan_code": plan}).encode("utf-8")
        request = Request(
            f"{SUPABASE_URL}/rest/v1/rpc/{VALIDATE_RPC}",
            data=body,
            headers={
                "apikey": SUPABASE_PUBLISHABLE_KEY,
                "Authorization": f"Bearer {SUPABASE_PUBLISHABLE_KEY}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=_NETWORK_TIMEOUT) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
                return payload if isinstance(payload, dict) else None
        except Exception:
            return None

    def activate(self, raw_key: Any) -> dict[str, Any]:
        """Validate an MCR- key, persist license.dat and return the status."""
        key = normalize_key(raw_key)
        if not key:
            return self._reject("Informe uma chave MCR- válida.", "key_missing")
        if key.startswith("WAS-"):
            return self._reject(
                "Esta chave é do produto WAS A SENDER. Use uma chave MCR- do MACRODIV.",
                "product_scope_mismatch",
            )
        scope, plan = detect_plan(key)
        if scope != PRODUCT_CODE or not plan:
            return self._reject(
                "Chave inválida. Use MCR-T7-, MCR-M1-, MCR-M3-, MCR-M6- ou MCR-M12-.",
                "invalid_key_format",
            )
        if not _KEY_CHARS.match(key):
            return self._reject("Formato de chave inválido.", "invalid_key_format")

        digest = key_hash(key)
        now = self._now().astimezone(timezone.utc)
        online = self._validate_online(key, plan)
        if isinstance(online, dict):
            status = str(online.get("status") or "").lower()
            expires = self._parse_expiry(online.get("expires_at"))
            if online.get("valid") is not True:
                reasons = {
                    "not_found": ("Chave não encontrada no servidor.", "key_not_found"),
                    "revoked": ("Esta licença foi revogada.", "license_revoked"),
                    "expired": ("Esta licença expirou.", "license_expired"),
                    "invalid": ("Chave inválida no servidor.", "invalid_key"),
                }
                message, reason = reasons.get(status, ("Não foi possível validar a chave no servidor.", "online_invalid"))
                return self._reject(message, reason)
            if expires is None:
                expires = now + PLAN_DURATIONS[plan]
            issued_raw = online.get("issued_at")
            activated_raw = online.get("activated_at")
        else:
            # Offline: accept the well-formed MCR- key and derive dates locally.
            expires = now + PLAN_DURATIONS[plan]
            issued_raw = self._now_iso()
            activated_raw = self._now_iso()

        record = {
            "produto": PRODUCT_CODE,
            "plan_code": plan,
            "key_hash": digest,
            "status": "active",
            "issued_at": issued_raw or self._now_iso(),
            "activated_at": activated_raw or self._now_iso(),
            "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "last_validated_at": now.isoformat(timespec="seconds"),
            "validated_offline": not isinstance(online, dict),
            "updated_at": now.isoformat(timespec="seconds"),
        }
        if not self._write_local(record):
            return self._reject("Não foi possível salvar a licença local.", "license_write_failed")
        result = self.status()
        result.update({"ok": True, "message": "Licença ativada.", "activated_now": True})
        return result

    def refresh(self) -> dict[str, Any]:
        """Re-check the local file; if expired try the online validator once."""
        info = self.status()
        if info.get("valid"):
            return info
        record = None
        try:
            if self.path.is_file():
                record = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            record = None
        if isinstance(record, dict) and record.get("produto") == PRODUCT_CODE:
            plan = str(record.get("plan_code") or "")
            digest = str(record.get("key_hash") or "")
            if plan in PLAN_DURATIONS and re.fullmatch(r"[0-9a-f]{64}", digest):
                online = self._validate_online(digest, plan)
                if isinstance(online, dict) and online.get("valid") is True:
                    expires = self._parse_expiry(online.get("expires_at"))
                    if expires is not None and expires > self._now():
                        record.update({
                            "status": "active",
                            "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="seconds"),
                            "last_validated_at": self._now_iso(),
                            "updated_at": self._now_iso(),
                        })
                        self._write_local(record)
                        return self.status()
        return info

    # ------------------------------------------------------------ helpers
    def _reject(self, message: str, reason: str) -> dict[str, Any]:
        return {"ok": False, "valid": False, "status": "invalida", "reason": reason,
                "error": message, "erro": message, "path": self.last_diagnostic_path(),
                "produto": PRODUCT_CODE}

