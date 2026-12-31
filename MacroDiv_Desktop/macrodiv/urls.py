"""URL, texto e validacoes deterministicas usadas pelo Desktop.

Nenhuma funcao aqui executa acao no Facebook. As validacoes são deliberadamente
estritas: um link de grupo diferente não pode herdar a permisão de outro destino.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

FACEBOOK_HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com"}
RESERVED_GROUP_IDS = {
    "feed", "joins", "discover", "search", "create", "your_groups",
    "notifications", "groups", "marketplace",
}
GROUP_PATH = re.compile(r"^/groups/([\w.-]+)(?:/|$)")
DIRECT_GROUP_PATH = re.compile(r"^/groups/([\w.-]+)/?$")
POST_PATH = re.compile(
    r"^/groups/[^/]+/(?:posts|permalink)/(?:\d+|pfbid[A-Za-z0-9]{15,250})/?$"
)
MARKETPLACE_URL = "https://www.facebook.com/marketplace/create/item/"


def group_search_url(query: Any) -> str:
    """Build a Facebook group-search URL without leaving query delimiters raw."""
    text = str(query or "").strip()
    if not text:
        raise ValueError("Informe uma palavra para buscar grupos.")
    if len(text) > 200:
        raise ValueError("A busca de grupos deve ter no máximo 200 caracteres.")
    # quote(..., safe="") is equivalent to encodeURIComponent for the query
    # value: spaces, slashes, ampersands, question marks and hashes cannot
    # truncate or add parameters to the Facebook request.
    return "https://www.facebook.com/search/groups/?q=" + quote(text, safe="")


def group_search_fallback_urls(query: Any) -> list[str]:
    """Return the canonical URL and Facebook's no-trailing-slash variant."""
    canonical = group_search_url(query)
    parsed = urlsplit(canonical)
    alternate = urlunsplit(("https", "www.facebook.com", "/search/groups", parsed.query, ""))
    return [canonical] if alternate == canonical else [canonical, alternate]


def normalize_text(value: Any) -> str:
    """Normalize only for comparisons, never for the message that is sent."""
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(char for char in text if unicodedata.category(char) != "Mn")
    text = text.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    return " ".join(text.split()).strip().lower()


def exact_text(value: Any) -> str:
    """Preserve message content; only CRLF representation is normalized."""
    return str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")


def valid_message(value: Any, max_length: int = 10000) -> str:
    if not isinstance(value, str):
        raise ValueError("A mensagem deve ser um texto.")
    message = exact_text(value)
    if not message.strip():
        raise ValueError("A mensagem está vazia ou contém somente espaços.")
    if len(message) > max_length:
        raise ValueError(f"A mensagem deve ter no máximo {max_length} caracteres.")
    return message


def _facebook_parts(value: Any):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = urlsplit(value.strip())
    except (TypeError, ValueError):
        return None
    try:
        if parsed.scheme.lower() != "https" or parsed.hostname not in FACEBOOK_HOSTS:
            return None
        if parsed.port or parsed.username or parsed.password:
            return None
    except (TypeError, ValueError):
        return None
    return parsed


def group_id(value: Any) -> str:
    parsed = _facebook_parts(value)
    if not parsed:
        return ""
    match = GROUP_PATH.match(parsed.path)
    if not match or match.group(1) in RESERVED_GROUP_IDS:
        return ""
    return match.group(1)


def group_base_url(value: Any) -> str:
    """Return the canonical group URL for a group page or one of its subpages."""
    group = group_id(value)
    if not group:
        return ""
    return f"https://www.facebook.com/groups/{group}/"


def group_url(value: Any) -> str:
    """Validate a user-supplied direct group link, rejecting subpages."""
    parsed = _facebook_parts(value)
    if not parsed:
        return ""
    match = DIRECT_GROUP_PATH.match(parsed.path)
    if not match or match.group(1) in RESERVED_GROUP_IDS:
        return ""
    # Query strings are not needed to identify a group and can carry tracking
    # data. They are discarded rather than allowed to change tab identity.
    return f"https://www.facebook.com/groups/{match.group(1)}/"


def same_group(url: Any, destination: Any) -> bool:
    expected = group_base_url(destination)
    return bool(expected) and group_base_url(url) == expected


def same_marketplace_create(value: Any) -> bool:
    """Identify only the initial Marketplace item-creation destination."""
    parsed = _facebook_parts(value)
    return bool(parsed and parsed.path.rstrip("/") == "/marketplace/create/item")


def same_destination(url: Any, destination: Any) -> bool:
    """Compare a group or Marketplace destination without weakening its identity.

    Marketplace may redirect to the created item after a successful post, so
    this broader comparison is intentionally limited to post-observation.
    Initial tab selection uses :func:`same_marketplace_create` instead.
    """
    if destination == MARKETPLACE_URL:
        parsed = _facebook_parts(url)
        return bool(parsed and parsed.path.startswith("/marketplace/"))
    return same_group(url, destination)


def url_key(value: Any) -> str:
    """Normalize harmless URL spelling differences, not group identity."""
    parsed = _facebook_parts(value)
    if not parsed:
        return ""
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    return urlunsplit(("https", parsed.hostname or "", path, parsed.query, ""))


def valid_post_url(value: Any, destination: Any) -> str:
    parsed = _facebook_parts(value)
    if not parsed or not POST_PATH.match(parsed.path):
        return ""
    group = group_base_url(destination)
    if not group or not parsed.path.startswith(group.rstrip("/") + "/"):
        return ""
    return urlunsplit(("https", "www.facebook.com", parsed.path.rstrip("/") + "/", "", ""))


def destination_url(value: Any, mode: str = "common") -> str:
    if mode == "marketplace":
        return MARKETPLACE_URL
    if mode in {"common", "groups", "discussion", "sale"}:
        return group_url(value)
    raise ValueError("Modo de publicação inválido.")


def normalize_mode(value: Any) -> str:
    mode = str(value or "common")
    if mode in {"groups", "discussion"}:
        return "common"
    if mode not in {"common", "sale", "marketplace"}:
        raise ValueError("Modo de publicação inválido.")
    return mode


def text_key(value: Any) -> str:
    return normalize_text(value)


def variation_index(count: int, previous: int = -1, random_value: float = 0.5) -> int:
    """Choose randomly without an immediate repeat when another row exists."""
    if not isinstance(count, int) or count <= 0:
        return -1
    if not isinstance(previous, int):
        previous = -1
    # Clamp a malformed random source instead of allowing an invalid index.
    random_value = min(0.999999999, max(0.0, float(random_value)))
    first = min(count - 1, max(0, int(random_value * count)))
    if count == 1 or previous < 0 or previous >= count:
        return first
    offset = 1 + min(count - 2, max(0, int(random_value * (count - 1))))
    return (previous + offset) % count


def parse_price(value: Any) -> str | None:
    """Return the canonical "1234.56" representation of a price.

    The input is never re-masked: a value already formatted (``32``, ``32.5``,
    ``1.234,56``) keeps its own decimal places instead of being multiplied or
    divided.  Only unambiguous locale rules are applied: ``1.234,56`` is a dot
    thousands separator with a decimal comma, ``32,50`` is a decimal comma, and
    a dot followed by 1-2 digits is always a decimal point.
    """
    text = str(value if value is not None else "").strip()
    text = re.sub(r"^R\$\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", "", text)
    if not text:
        return None
    has_comma = "," in text
    if has_comma:
        # A comma can only be a decimal separator in the supported locales.
        if text.count(",") > 1:
            return None
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})*,\d{1,2}", text):
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d+,\d{1,2}", text):
            text = text.replace(",", ".")
        else:
            return None
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", text):
        # "1.234" / "2.300" without decimals is a dot thousands separator.
        text = text.replace(".", "")
    elif not re.fullmatch(r"\d+(?:\.\d{1,2})?", text):
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if not 0 <= number <= 999999999.99:
        return None
    return f"{number:.2f}"


def price_field_value(value: Any) -> str | None:
    """Return the value to type into the Facebook ``Preço`` field.

    Never re-applies a mask to an already formatted value: ``32`` stays ``32``
    and ``32.50`` stays ``32,50`` (the locale format accepted by the form).
    Returns ``None`` when the value is not a valid price so the caller can
    report it instead of typing a distorted number.
    """
    canonical = parse_price(value)
    if canonical is None:
        return None
    whole, _, decimals = canonical.partition(".")
    raw = re.sub(r"\s+", "", str(value if value is not None else ""))
    raw = re.sub(r"^R\$", "", raw, flags=re.IGNORECASE)
    # Keep the decimals the user actually typed (even ",00"); only drop the
    # default ".00" when the input had no decimal part at all.
    typed_decimals = bool(re.search(r"[.,]\d{1,2}$", raw)) and bool(
        re.fullmatch(r"\d{1,3}(?:\.\d{3})*[.,]\d{1,2}", raw)
        or re.fullmatch(r"\d+[.,]\d{1,2}", raw)
    )
    if decimals == "00" and not typed_decimals:
        return whole
    return f"{whole},{decimals}"


def price_matches(actual: Any, expected: Any) -> bool:
    """Compare a price read back from the form with the requested value."""
    left = parse_price(actual)
    right = parse_price(expected)
    return bool(left is not None and right is not None and left == right)


def validate_listing(value: dict[str, Any], mode: str = "sale") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Dados do anúncio inválidos.")
    kind = str(value.get("kind") or "item")
    if kind not in {"item", "vehicle", "property", "event"}:
        raise ValueError("Tipo de classificado inválido.")
    if mode == "marketplace" and kind != "item":
        raise ValueError("O Marketplace automático aceita somente Item para venda.")
    if kind != "item":
        return {"kind": kind}
    title = str(value.get("title") or "").strip()
    price = parse_price(value.get("price"))
    category = str(value.get("category") or "").strip()
    condition = str(value.get("condition") or "")
    location = str(value.get("location") or "").strip()
    if not title or len(title) > 100:
        raise ValueError("Informe um título de até 100 caracteres.")
    if price is None:
        raise ValueError("Informe um preço válido; use 0 para grátis.")
    if condition not in {"new", "like_new", "good", "fair"}:
        raise ValueError("Selecione o estado do item.")
    if not location or len(location) > 150:
        raise ValueError("Informe a cidade e o estado do item.")
    if mode == "marketplace" and (not category or len(category) > 150):
        raise ValueError("Informe a categoria do Marketplace.")
    preferences = {
        key: value.get("preferences", {}).get(key) is True
        for key in ("public", "pickup", "delivery")
    }
    return {
        "kind": kind, "title": title, "price": price, "category": category,
        "condition": condition, "location": location, "preferences": preferences,
    }
