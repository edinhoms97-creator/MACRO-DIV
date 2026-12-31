"""Chrome/Playwright cookie normalization and local persistence.

Chrome exports contain fields that are not part of Playwright's cookie schema.
The normalizer accepts those exports, keeps useful source metadata in the local
repository, and removes Chrome-only fields immediately before ``add_cookies``.
"""
from __future__ import annotations

import copy
import math
import re
from datetime import datetime, timezone
from typing import Any

# ``None`` means that Chromium should choose its own default. In particular,
# Chrome's ``unspecified`` must not invalidate an otherwise valid export.
SAME_SITE = {
    "no_restriction": "None", "none": "None", "lax": "Lax", "strict": "Strict",
    "unspecified": None, "default": None, "": None,
}
PLAYWRIGHT_FIELDS = {"name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite"}
_SOURCE_FIELDS = {
    "name", "value", "domain", "path", "expires", "expirationDate", "expiration_date",
    "httpOnly", "secure", "sameSite", "session", "isSession", "hostOnly", "storeId",
}
_DOMAIN = re.compile(r"^[a-z0-9._-]+$", re.IGNORECASE)


def _boolean(value: Any, field: str) -> bool:
    """Accept JSON booleans and the 0/1/string spellings used by exporters."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1"}:
            return True
        if normalized in {"false", "0"}:
            return False
    raise ValueError(f"O campo {field} deve ser booleano.")


def _expiration(value: Any, session: bool) -> float | None:
    # A session cookie can carry any expirationDate in a Chrome export. It is
    # not a persistent expiry and must not make the batch fail.
    if session:
        return None
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("expirationDate/expires inválido.")
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in {"-1", "0", "none", "null", "unspecified"}:
            return None
        try:
            value = float(text)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                value = parsed.timestamp()
            except ValueError as exc:
                raise ValueError("expirationDate/expires deve ser timestamp ou data ISO.") from exc
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("expirationDate/expires inválido.") from exc
    if not math.isfinite(number):
        raise ValueError("expirationDate/expires deve ser finito.")
    # Chrome exports seconds; accept milliseconds as a convenience for JSON
    # produced by other tools without changing the Playwright representation.
    if number > 100_000_000_000:
        number /= 1000
    if number in {-1, 0}:
        return None
    if number < 0:
        raise ValueError("A expiração deve ser positiva ou -1 para sessão.")
    return number


def normalize_cookie(raw: Any, index: int = 0) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"Cookie {index + 1} deve ser um objeto JSON.")
    name = raw.get("name")
    value = raw.get("value")
    domain = raw.get("domain")
    if not isinstance(name, str) or not name or len(name) > 512:
        raise ValueError(f"Cookie {index + 1}: nome inválido.")
    if not isinstance(value, str) or len(value) > 1024 * 1024:
        raise ValueError(f"Cookie {index + 1}: valor inválido.")
    if not isinstance(domain, str) or not domain.strip() or not _DOMAIN.fullmatch(domain.strip()):
        raise ValueError(f"Cookie {index + 1}: domain inválido.")
    domain = domain.strip().lower()
    path = raw.get("path", "/") or "/"
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048:
        raise ValueError(f"Cookie {index + 1}: path deve começar com /.")
    session_value = raw.get("session", raw.get("isSession", False))
    session = _boolean(session_value, "session")
    expires = _expiration(raw.get("expirationDate", raw.get("expiration_date", raw.get("expires"))), session)
    if expires is None:
        session = True
    same_site_raw = raw.get("sameSite", "unspecified")
    if same_site_raw is None:
        same_site_raw = "unspecified"
    if not isinstance(same_site_raw, str):
        raise ValueError(f"Cookie {index + 1}: sameSite inválido.")
    same_site_key = same_site_raw.strip().lower().replace("-", "_").replace(" ", "_")
    if same_site_key not in SAME_SITE:
        raise ValueError(f"Cookie {index + 1}: sameSite inválido.")
    same_site = SAME_SITE[same_site_key]
    secure = _boolean(raw.get("secure", False), "secure")
    http_only = _boolean(raw.get("httpOnly", False), "httpOnly")
    host_only = _boolean(raw.get("hostOnly", False), "hostOnly")
    store_id = raw.get("storeId")
    if store_id is not None:
        if isinstance(store_id, bool):
            raise ValueError(f"Cookie {index + 1}: storeId inválido.")
        store_id = str(store_id)
    # Preserve unknown Chrome/export metadata in the local JSON for audit and
    # future imports. playwright_cookies below whitelists the actual schema, so
    # these fields can never leak into Playwright.
    normalized = {
        key: copy.deepcopy(raw_value)
        for key, raw_value in raw.items() if key not in _SOURCE_FIELDS
    }
    normalized.update({
        "name": name, "value": value, "domain": domain, "path": path,
        "httpOnly": http_only, "secure": secure,
        "hostOnly": host_only, "storeId": store_id, "session": session,
    })
    if same_site is not None:
        normalized["sameSite"] = same_site
    else:
        normalized.pop("sameSite", None)
    if expires is not None:
        normalized["expires"] = expires
    else:
        normalized.pop("expires", None)
    return normalized


def normalize_cookies(value: Any, *, allow_duplicates: bool = False) -> list[dict[str, Any]]:
    if isinstance(value, dict) and "cookies" in value:
        value = value.get("cookies")
    elif isinstance(value, dict) and "name" in value and "domain" in value:
        # Also accept a single exported cookie object.
        value = [value]
    if not isinstance(value, list):
        raise ValueError("O JSON deve ser um array de cookies ou um objeto com cookies.")
    if len(value) > 10000:
        raise ValueError("O arquivo contém mais de 10.000 cookies.")
    result: list[dict[str, Any]] = []
    positions: dict[tuple[str, str, str], int] = {}
    for index, raw in enumerate(value):
        cookie = normalize_cookie(raw, index)
        key = (cookie["domain"], cookie["path"], cookie["name"])
        if key in positions:
            if not allow_duplicates:
                raise ValueError("O arquivo contém cookies duplicados para domain/path/name.")
            # Chrome can export the same cookie from more than one store. The
            # last exported value wins; the strict API retains duplicate checks
            # for callers that need an audit.
            result[positions[key]] = cookie
        else:
            positions[key] = len(result)
            result.append(cookie)
    return result


def playwright_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip Chrome-only metadata and optional values before injection."""
    result = []
    for cookie in cookies:
        injected = {
            key: copy.deepcopy(value)
            for key, value in cookie.items()
            if key in PLAYWRIGHT_FIELDS and value is not None
        }
        if injected.get("sameSite") not in {"None", "Lax", "Strict"}:
            injected.pop("sameSite", None)
        result.append(injected)
    return result


def cookie_summary(cookies: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "count": len(cookies),
        "session": sum(bool(cookie.get("session")) for cookie in cookies),
        "domains": sorted({cookie.get("domain", "") for cookie in cookies if cookie.get("domain")}),
    }


def cookie_metadata(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return display-safe metadata without cookie values or secrets."""
    fields = ("name", "domain", "path", "session", "expires", "secure", "httpOnly", "sameSite")
    return [
        {key: copy.deepcopy(cookie[key]) for key in fields if key in cookie}
        for cookie in cookies
    ]
