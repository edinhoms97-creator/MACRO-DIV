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
# Projeto Supabase: knwyyngxbjeuxauzibcg (https://knwyyngxbjeuxauzibcg.supabase.co)
SUPABASE_URL = "https://knwyyngxbjeuxauzibcg.supabase.co"
SUPABASE_PUBLISHABLE_KEY = "sb_publishable_epxzVoI29mId9Z4REcqVnA_foPzhKKi"
# RPC especifica do MACRODIV: filtra product_code='macrodiv' no servidor.
# NAO usar a RPC generica validate_license (o default dela e product_code='was').
VALIDATE_RPC = "validate_license_macrodiv"
# Dentro do JSON, o parametro continua sendo p_plan_code (T7/M1/M3/M6/M12).

_KEY_CHARS = re.compile(r"^[A-Z0-9-]{12,80}$")
_NETWORK_TIMEOUT = 5.0


def normalize_key(value: Any) -> str:
    """Uppercase, strip accents/spaces and unify separators for comparison."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(char for char in text if ord(char) >= 32).strip().upper()
    text = re.sub(r"[\s\u200b-\u200d\ufeff]+", "", text)
    return text


def hash_material(value: Any) -> str:
    """Return the exact ASCII string that is hashed for p_key_hash.

    The whole key is used (including ``MCR`` and the plan, e.g. ``T7``);
    hyphens and spaces are removed, everything is uppercased and only the
    remaining ASCII characters go through SHA-256.  Removing ``MCR``/``T7``
    or keeping the hyphens produces a different digest and the license is
    reported as not found by the RPC.
    """
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(char for char in text if ord(char) >= 32)
    text = re.sub(r"[\s-]+", "", text).upper()
    return text.encode("ascii", "ignore").decode("ascii")


def key_hash(key: Any) -> str:
    """SHA-256 (lowercase hex) of the normalized key material."""
    return sha256(hash_material(key).encode("ascii")).hexdigest()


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

    def _online_payload(self, digest: str, plan: str) -> dict[str, Any]:
        """POST the MACRODIV RPC and classify the outcome explicitly.

        Returns a dict with ``ok`` plus, when ok, the JSON object returned by
        ``validate_license_macrodiv``.  Failures carry a reason:
        ``network_error``, ``http_<status>``, ``invalid_json``,
        ``invalid_response`` or ``rpc_not_configured`` — never collapsed into
        ``not_found``.
        """
        if not SUPABASE_PUBLISHABLE_KEY or not SUPABASE_URL:
            return {"ok": False, "reason": "rpc_not_configured"}
        try:
            from urllib.error import HTTPError, URLError
            from urllib.request import Request, urlopen
        except Exception:
            return {"ok": False, "reason": "rpc_not_configured"}
        body = json.dumps({"p_key_hash": digest, "p_plan_code": plan}).encode("utf-8")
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
                raw = response.read()
        except HTTPError as error:
            # 400/401/403/404 have distinct meanings; never call them not_found.
            return {"ok": False, "reason": f"http_{getattr(error, 'code', 'error')}"}
        except (URLError, OSError, TimeoutError, ValueError):
            return {"ok": False, "reason": "network_error"}
        except Exception:
            return {"ok": False, "reason": "network_error"}
        try:
            payload = json.loads((raw or b"").decode("utf-8") or "{}")
        except Exception:
            return {"ok": False, "reason": "invalid_json"}
        if not isinstance(payload, dict):
            return {"ok": False, "reason": "invalid_response"}
        return {"ok": True, "payload": payload}

    def _validate_online(self, digest: str, plan: str) -> dict[str, Any] | None:
        """Backwards-compatible helper: payload or None (used by refresh())."""
        if self._validator is not None:
            try:
                result = self._validator(digest, plan)
                return result if isinstance(result, dict) else None
            except Exception:
                return None
        outcome = self._online_payload(digest, plan)
        return outcome.get("payload") if outcome.get("ok") else None

    def _online_status(self, digest: str, plan: str) -> dict[str, Any]:
        """Return (payload, error) for activation, keeping diagnostics."""
        if self._validator is not None:
            try:
                result = self._validator(digest, plan)
            except Exception:
                return {"payload": None, "error": "network_error"}
            if result is None:
                return {"payload": None, "error": "network_error"}
            if isinstance(result, dict):
                return {"payload": result, "error": None}
            return {"payload": None, "error": "invalid_response"}
        outcome = self._online_payload(digest, plan)
        if outcome.get("ok"):
            return {"payload": outcome.get("payload"), "error": None}
        return {"payload": None, "error": str(outcome.get("reason") or "network_error")}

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
        online_status = self._online_status(digest, plan)
        online = online_status.get("payload")
        online_error = online_status.get("error")
        if isinstance(online, dict):
            status = str(online.get("status") or "").lower()
            expires = self._parse_expiry(online.get("expires_at"))
            if online.get("valid") is not True:
                # "não encontrada" only when the server says not_found; every
                # other server state keeps its own reason/message.
                reasons = {
                    "not_found": ("Chave não encontrada no servidor.", "key_not_found"),
                    "revoked": ("Esta licença foi revogada.", "license_revoked"),
                    "expired": ("Esta licença expirou.", "license_expired"),
                    "invalid": ("Chave inválida no servidor.", "invalid_key"),
                }
                message, reason = reasons.get(status, ("Não foi possível validar a chave no servidor.", "online_invalid"))
                rejected = self._reject(message, reason)
                rejected["online_status"] = status
                rejected["online_error"] = None
                return rejected
            if expires is None:
                expires = now + PLAN_DURATIONS[plan]
            issued_raw = online.get("issued_at")
            activated_raw = online.get("activated_at")
            # product_code is optional: the current validate_license_macrodiv
            # RPC does not return it. Only reject a contradictory value.
            product = str(online.get("product_code") or "").lower()
            if product and product != PRODUCT_CODE:
                rejected = self._reject(
                    "Esta chave não pertence ao produto MACRODIV.", "product_scope_mismatch",
                )
                rejected["online_status"] = status
                return rejected
        elif online_error in {"http_401", "http_403"}:
            # The publishable key was rejected by the project: say so instead
            # of pretending the key was not found.
            rejected = self._reject(
                "O servidor recusou a chave pública do aplicativo. Verifique a configuração.",
                "server_auth_error",
            )
            rejected["online_error"] = online_error
            return rejected
        else:
            # Offline / transport failure: accept the well-formed MCR- key and
            # derive dates locally, recording why the server was not reached.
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
            "online_error": None if isinstance(online, dict) else online_error,
            "updated_at": now.isoformat(timespec="seconds"),
        }
        if not self._write_local(record):
            return self._reject("Não foi possível salvar a licença local.", "license_write_failed")
        result = self.status()
        result.update({
            "ok": True, "message": "Licença ativada.", "activated_now": True,
            "validated_offline": not isinstance(online, dict),
            "online_error": None if isinstance(online, dict) else online_error,
        })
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
                result = self._online_status(digest, plan)
                online = result.get("payload")
                if isinstance(online, dict):
                    status = str(online.get("status") or "").lower()
                    expires = self._parse_expiry(online.get("expires_at"))
                    if online.get("valid") is True and expires is not None and expires > self._now():
                        update = {
                            "status": "active",
                            "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="seconds"),
                            "last_validated_at": self._now_iso(),
                            "validated_offline": False,
                            "online_error": None,
                            "updated_at": self._now_iso(),
                        }
                        issued = online.get("issued_at")
                        activated = online.get("activated_at")
                        if issued:
                            update["issued_at"] = issued
                        if activated:
                            update["activated_at"] = activated
                        record.update(update)
                        self._write_local(record)
                        return self.status()
                    if status == "revoked":
                        record.update({"status": "revoked", "updated_at": self._now_iso(),
                                       "last_validated_at": self._now_iso()})
                        self._write_local(record)
                        return self.status()
        return info

    # ------------------------------------------------------------ helpers
    def _reject(self, message: str, reason: str) -> dict[str, Any]:
        return {"ok": False, "valid": False, "status": "invalida", "reason": reason,
                "error": message, "erro": message, "path": self.last_diagnostic_path(),
                "produto": PRODUCT_CODE}

    # ------------------------------------------------------- diagnostics
    def validate_current(self) -> dict[str, Any]:
        """Re-validate the stored key hash online and report the raw outcome.

        Used for diagnostics: shows which RPC/params were sent and what the
        server answered, so HTTP/network/JSON problems are not confused with
        a genuine ``not_found``.
        """
        try:
            record = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
        except Exception:
            record = {}
        plan = str(record.get("plan_code") or "") if isinstance(record, dict) else ""
        digest = str(record.get("key_hash") or "") if isinstance(record, dict) else ""
        if plan not in PLAN_DURATIONS or not re.fullmatch(r"[0-9a-f]{64}", digest):
            return {"ok": False, "reason": "license_file_missing", "produto": PRODUCT_CODE}
        outcome = self._online_payload(digest, plan)
        return {
            "ok": bool(outcome.get("ok")),
            "reason": None if outcome.get("ok") else outcome.get("reason"),
            "rpc": VALIDATE_RPC,
            "url": f"{SUPABASE_URL}/rest/v1/rpc/{VALIDATE_RPC}",
            "params": {"p_key_hash": digest, "p_plan_code": plan},
            "response": outcome.get("payload") if outcome.get("ok") else None,
            "produto": PRODUCT_CODE,
        }

