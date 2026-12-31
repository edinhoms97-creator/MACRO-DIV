"""Chrome/Playwright cookie normalization and local persistence."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

SAME_SITE = {
    "no_restriction": "None", "none": "None",
    "lax": "Lax", "strict": "Strict",
}
PLAYWRIGHT_FIELDS = {"name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite"}


def _boolean(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"O campo {field} deve ser booleano.")
    return value


def _expiration(value: Any, session: bool) -> float | None:
    if session or value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("expirationDate/expires inválido.")
    if isinstance(value, str):
        text = value.strip()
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
    if number == -1:
        return None
    if number <= 0:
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
    if not isinstance(domain, str) or not domain.strip() or any(c in domain for c in "/\\\s"):
        raise ValueError(f"Cookie {index + 1}: domain inválido.")
    domain = domain.strip().lower()
    path = raw.get("path", "/")
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048:
        raise ValueError(f"Cookie {index + 1}: path deve começar com /.")
    session = raw.get("session", False)
    _boolean(session, "session")
    expires = _expiration(raw.get("expirationDate", raw.get("expires")), session)
    same_site_raw = raw.get("sameSite", "Lax")
    if not isinstance(same_site_raw, str) or same_site_raw.lower() not in SAME_SITE:
        raise ValueError(f"Cookie {index + 1}: sameSite inválido.")
    same_site = SAME_SITE[same_site_raw.lower()]
    secure = _boolean(raw.get("secure", False), "secure")
    http_only = _boolean(raw.get("httpOnly", False), "httpOnly")
    host_only = raw.get("hostOnly", False)
    _boolean(host_only, "hostOnly")
    store_id = raw.get("storeId")
    if store_id is not None and not isinstance(store_id, str):
        raise ValueError(f"Cookie {index + 1}: storeId inválido.")
    # Keep source metadata for audit/persistence, but remove it before calling
    # Playwright: hostOnly/storeId/session are Chrome fields, not Playwright's
    # Cookie schema. A session cookie simply omits expires.
    normalized = {
        "name": name, "value": value, "domain": domain, "path": path,
        "httpOnly": http_only, "secure": secure, "sameSite": same_site,
        "hostOnly": host_only, "storeId": store_id, "session": expires is None,
    }
    if expires is not None:
        normalized["expires"] = expires
    return normalized


def normalize_cookies(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = value.get("cookies")
    if not isinstance(value, list):
        raise ValueError("O JSON deve ser um array de cookies ou um objeto com cookies.")
    if len(value) > 10000:
        raise ValueError("O arquivo contém mais de 10.000 cookies.")
    result = [normalize_cookie(raw, index) for index, raw in enumerate(value)]
    seen = set()
    for cookie in result:
        key = (cookie["domain"], cookie["path"], cookie["name"])
        if key in seen:
            raise ValueError("O arquivo contém cookies duplicados para domain/path/name.")
        seen.add(key)
    return result


def playwright_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip Chrome-only metadata before context.add_cookies()."""
    return [
        {key: value for key, value in cookie.items() if key in PLAYWRIGHT_FIELDS}
        for cookie in cookies
    ]


def cookie_summary(cookies: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "count": len(cookies),
        "session": sum(bool(cookie.get("session")) for cookie in cookies),
        "domains": sorted({cookie["domain"] for cookie in cookies}),
    }
