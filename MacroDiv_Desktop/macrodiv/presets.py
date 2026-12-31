"""Portable message preset validation shared by the local Desktop API.

The extension reference uses ``schema: 1`` with ``photos`` and ``video``
objects containing data URLs. The Desktop also accepts its earlier
``format: macrodiv-messages`` / ``media`` representation. No filesystem paths
are accepted from a preset: every attachment must be self-contained JSON.
"""
from __future__ import annotations

import base64
import binascii
import re
from datetime import datetime, timezone
from typing import Any

from .urls import normalize_mode, text_key, valid_message

SCHEMA = 1
APP = "MACRODIV"
# Existing schema-1 files used the previous display name.  Accept them on
# import, but always export the new MACRODIV identifier.
LEGACY_APP = "Macro Divulgações"
FORMAT = "macrodiv-messages"
MAX_MESSAGES = 6
MAX_PHOTOS = 10
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 30 * 1024 * 1024
MAX_VIDEO_BYTES = 200 * 1024 * 1024
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
VIDEO_TYPES = {"video/mp4", "video/quicktime", "video/x-m4v"}
_DATA_URL = re.compile(r"^data:([^;,]+)(?:;[^,]*)?;base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)
_SAFE_ID = re.compile(r"[^A-Za-z0-9-]")


def safe_id(value: Any, fallback: str) -> str:
    result = _SAFE_ID.sub("-", str(value or fallback))[:100]
    return result or fallback


def unique_id(value: Any, fallback: str, used: set[str]) -> str:
    """Return a unique safe ID without ever exceeding the validator limit."""
    base = safe_id(value, fallback)
    candidate = base
    counter = 2
    while candidate in used:
        suffix = f"-{counter}"
        candidate = f"{base[:100 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate)
    return candidate


def _attachment(value: Any, index: int, kind: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("dataUrl"), str):
        raise ValueError(f"Anexo {index + 1} sem conteúdo JSON autocontido.")
    data_url = value["dataUrl"]
    if data_url.startswith(("file:", "/", "\\\\")):
        raise ValueError("O preset não pode referenciar caminhos de outro computador.")
    match = _DATA_URL.fullmatch(data_url)
    if not match:
        raise ValueError(f"Anexo {index + 1} está corrompido ou não está em base64.")
    mime = match.group(1).lower()
    allowed = IMAGE_TYPES if kind == "image" else VIDEO_TYPES
    if mime not in allowed:
        raise ValueError("O tipo do anexo não corresponde ao tipo esperado.")
    if value.get("kind") not in (None, kind):
        raise ValueError(f"Anexo {index + 1} tem kind inválido.")
    if value.get("type") not in (None, "", mime):
        raise ValueError(f"Anexo {index + 1} tem tipo declarados diferente do dataUrl.")
    encoded = "".join(match.group(2).split())
    # Avoid decoding an unbounded malicious input before applying the size
    # limit. The exact byte count is checked again after base64 decoding.
    maximum = MAX_IMAGE_BYTES if kind == "image" else MAX_VIDEO_BYTES
    if len(encoded) > ((maximum + 2) // 3) * 4 + 8:
        raise ValueError("O anexo excede o tamanho máximo permitido.")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(f"Anexo {index + 1} está corrompido.") from exc
    if not data or len(data) > maximum:
        raise ValueError("O anexo está vazio ou excede o tamanho máximo.")
    declared_size = value.get("size")
    if declared_size is not None:
        if not isinstance(declared_size, int) or isinstance(declared_size, bool) or declared_size != len(data):
            raise ValueError(f"Anexo {index + 1} tem tamanho declarados diferente do conteúdo.")
    return {
        "kind": kind, "name": str(value.get("name") or ("foto" if kind == "image" else "video"))[:200],
        "size": len(data), "type": mime, "dataUrl": f"data:{mime};base64,{encoded}", "bytes": data,
    }


def build_message_bundle(draft: dict[str, Any], media_manager: Any, include_attachments: bool = True) -> dict[str, Any]:
    """Build the extension-compatible JSON bundle from a saved Desktop draft."""
    if not isinstance(draft, dict):
        raise ValueError("Rascunho inválido.")
    variations = draft.get("variations") or []
    if not isinstance(variations, list):
        raise ValueError("As variações devem ser uma lista.")
    if not variations and str(draft.get("message") or "").strip():
        variations = [{"id": "draft", "text": draft.get("message"), "photos": draft.get("photos") or [], "video": draft.get("video")}]
    if not variations:
        raise ValueError("Não há mensagens configuradas para salvar.")
    if len(variations) > MAX_MESSAGES:
        raise ValueError(f"Use no máximo {MAX_MESSAGES} mensagens.")
    messages = []
    seen_texts = set()
    used_ids = set()
    for index, variation in enumerate(variations):
        if not isinstance(variation, dict):
            raise ValueError(f"A mensagem {index + 1} é inválida.")
        text = valid_message(variation.get("text", variation.get("message", "")))
        key = text_key(text)
        if key in seen_texts:
            raise ValueError("As mensagens devem ser diferentes antes de exportar.")
        seen_texts.add(key)
        message = {
            "id": unique_id(variation.get("id"), f"draft-{index + 1}", used_ids),
            "text": text, "photos": [], "video": None,
        }
        if include_attachments:
            photos = variation.get("photos")
            if photos is None or (not photos and variation.get("media")):
                photos = variation.get("media") or photos or []
            if not isinstance(photos, list):
                raise ValueError(f"Os anexos da mensagem {index + 1} são inválidos.")
            # A legacy media list may contain a video as well as images.
            video_ref = variation.get("video")
            if video_ref is None and photos and all(isinstance(ref, dict) and ref.get("kind") == "video" for ref in photos):
                if len(photos) == 1:
                    video_ref, photos = photos[0], []
            message["photos"] = [media_manager.portable_media(ref) for ref in photos]
            if video_ref is not None:
                message["video"] = media_manager.portable_media(video_ref)
            if message["photos"] and message["video"] is not None:
                raise ValueError("Use fotos ou um vídeo por mensagem.")
        messages.append(message)
    return {
        "schema": SCHEMA, "app": APP, "format": FORMAT, "version": 1,
        "exportedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "includeMedia": bool(include_attachments), "mode": normalize_mode(draft.get("mode", "common")),
        "messages": messages,
    }


def parse_message_bundle(payload: Any, include_attachments: bool = True) -> dict[str, Any]:
    """Validate a complete bundle before any media or draft is written."""
    if not isinstance(payload, dict):
        raise ValueError("O arquivo não é um preset MACRODIV.")
    extension_format = payload.get("schema") == SCHEMA and payload.get("app") in {APP, LEGACY_APP}
    desktop_format = payload.get("format") == FORMAT and payload.get("version") == 1
    if not extension_format and not desktop_format:
        raise ValueError("Este não é um arquivo de mensagens do MACRODIV.")
    if payload.get("version", 1) != 1 or payload.get("schema", 1) != 1:
        raise ValueError("A versão do preset não é suportada.")
    raw_messages = payload.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages or len(raw_messages) > MAX_MESSAGES:
        raise ValueError(f"O arquivo deve conter de 1 a {MAX_MESSAGES} mensagens.")
    messages = []
    ids = set()
    texts = set()
    for index, raw in enumerate(raw_messages):
        if not isinstance(raw, dict):
            raise ValueError(f"A mensagem {index + 1} é inválida.")
        text = valid_message(raw.get("text", raw.get("message", "")))
        key = text_key(text)
        if key in texts:
            raise ValueError("As mensagens devem ser diferentes. Revise os textos duplicados.")
        texts.add(key)
        message_id = unique_id(raw.get("id"), f"import-{index + 1}", ids)
        raw_photos = raw.get("photos")
        raw_media = raw.get("media")
        if raw_photos is None and isinstance(raw_media, list):
            raw_photos = raw_media
        if raw_photos is None:
            raw_photos = []
        if not isinstance(raw_photos, list) or len(raw_photos) > MAX_PHOTOS:
            raise ValueError(f"Os anexos da mensagem {index + 1} são inválidos.")
        raw_video = raw.get("video")
        if raw_video is None and isinstance(raw_media, dict) and raw_media.get("kind") == "video":
            raw_video = raw_media
        if raw_video is None and raw_photos and all(isinstance(ref, dict) and ref.get("kind") == "video" for ref in raw_photos):
            if len(raw_photos) == 1:
                raw_video, raw_photos = raw_photos[0], []
        # Validate the complete bundle even when the caller elects not to
        # import media. Otherwise a corrupt attachment could pass validation
        # merely because include_attachments was false.
        photos = [_attachment(ref, photo_index, "image") for photo_index, ref in enumerate(raw_photos)]
        video = _attachment(raw_video, 0, "video") if raw_video is not None else None
        if photos and video is not None:
            raise ValueError("Use fotos ou um vídeo por mensagem.")
        total = sum(photo["size"] for photo in photos)
        if total > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("As fotos de uma mensagem devem totalizar no máximo 30 MB.")
        if not include_attachments:
            photos, video = [], None
        messages.append({"id": message_id, "text": text, "photos": photos, "video": video})
    mode = normalize_mode(payload.get("mode", "common")) if payload.get("mode") is not None else None
    return {
        "messages": messages, "mode": mode,
        "includeMedia": payload.get("includeMedia") is not False,
    }


MARKETPLACE_FORMAT = "macrodiv-marketplace"


def _valid_marketplace_text(value: Any, label: str, maximum: int, required: bool = True) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ValueError(f"Informe {label} no preset do Marketplace.")
    if len(text) > maximum:
        raise ValueError(f"{label.capitalize()} excede o limite de {maximum} caracteres.")
    return text


def build_marketplace_bundle(
    draft: dict[str, Any], media_manager: Any, include_attachments: bool = True,
) -> dict[str, Any]:
    """Build a self-contained JSON preset for Marketplace/sale slots only."""
    if not isinstance(draft, dict):
        raise ValueError("Rascunho do Marketplace inválido.")
    raw_items = draft.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("Não há anúncios do Marketplace configurados para salvar.")
    if len(raw_items) > MAX_MESSAGES:
        raise ValueError(f"Use no máximo {MAX_MESSAGES} anúncios no Marketplace.")
    items = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ValueError(f"O anúncio {index + 1} é inválido.")
        photos = raw.get("fotos")
        if photos is None:
            photos = raw.get("photos") or raw.get("media") or []
        if not isinstance(photos, list):
            raise ValueError(f"Os anexos do anúncio {index + 1} são inválidos.")
        if len(photos) > MAX_PHOTOS:
            raise ValueError(f"Use até {MAX_PHOTOS} fotos por anúncio.")
        portable = []
        if include_attachments:
            total = 0
            for photo in photos:
                if not isinstance(photo, dict):
                    raise ValueError("Salve as fotos pela interface antes de salvar o JSON do Marketplace.")
                if photo.get("kind") == "video":
                    raise ValueError("Os fluxos de venda aceitam somente fotos.")
                entry = media_manager.portable_media(photo)
                if entry["kind"] != "image":
                    raise ValueError("Os fluxos de venda aceitam somente fotos.")
                total += int(entry["size"] or 0)
                portable.append(entry)
            if total > MAX_TOTAL_IMAGE_BYTES:
                raise ValueError("As fotos de um anúncio devem totalizar no máximo 30 MB.")
        preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
        def preference(field, key):
            if raw.get(field) is not None:
                return raw.get(field) is True
            if key in preferences:
                return preferences[key] is True
            return False
        items.append({
            "titulo": _valid_marketplace_text(raw.get("titulo", raw.get("title")), "o título", 100),
            "preco": str(raw.get("preco", raw.get("price", "")) or ""),
            "condicao": normalize_condition_code(raw.get("condicao", raw.get("condition", "good"))),
            "categoria": _valid_marketplace_text(raw.get("categoria", raw.get("category", "Diversos")), "a categoria", 150),
            "descricao": str(raw.get("descricao", raw.get("description", raw.get("message", ""))) or ""),
            "disponibilidade": str(raw.get("disponibilidade", raw.get("availability", "Anunciar como item único")) or "Anunciar como item único"),
            "localizacao": _valid_marketplace_text(raw.get("localizacao", raw.get("location")), "a localização", 150),
            "fotos": portable,
            "encontro_publico": preference("encontro_publico", "public"),
            "retirada": preference("retirada", "pickup"),
            "entrega": preference("entrega", "delivery"),
            "rotulo_ia": raw.get("rotulo_ia") is True,
            "promover_apos_publicar": raw.get("promover_apos_publicar") is True,
            "grupos_extra": [str(group) for group in (raw.get("grupos_extra") or [])][:20],
        })
    def number(value, fallback):
        try:
            return float(fallback if value is None or value == "" else value)
        except (TypeError, ValueError):
            return float(fallback)
    return {
        "schema": SCHEMA, "app": APP, "format": MARKETPLACE_FORMAT, "version": 1,
        "exportedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "includeMedia": bool(include_attachments),
        "mode": "sale" if draft.get("mode") == "sale" else "marketplace",
        "quantity": max(1, min(6, int(number(draft.get("quantity", 1), 1)))),
        "rotation": str(draft.get("rotation", "sequential") or "sequential"),
        "interval_min": number(draft.get("interval_min"), 45),
        "interval_max": number(draft.get("interval_max"), 105),
        "group_urls": [str(url) for url in (draft.get("group_urls") or [])],
        "items": items,
    }


def normalize_condition_code(value: Any) -> str:
    raw = str(value or "good").strip()
    lowered = raw.lower()
    if lowered in {"good", "new", "like_new", "fair"}:
        return lowered
    if lowered == "novo" or lowered == "new":
        return "new"
    if "como novo" in lowered or "estado de novo" in lowered or "like new" in lowered:
        return "like_new"
    if "razo" in lowered or "fair" in lowered:
        return "fair"
    return "good"


def parse_marketplace_bundle(payload: Any, include_attachments: bool = True) -> dict[str, Any]:
    """Validate a marketplace preset before any draft or media is written."""
    if not isinstance(payload, dict):
        raise ValueError("O arquivo não é um preset do Marketplace do MACRODIV.")
    if payload.get("format") != MARKETPLACE_FORMAT:
        raise ValueError("Este arquivo é um JSON de mensagens comuns; use Carregar JSON em Publicações.")
    if payload.get("app") not in {APP, LEGACY_APP} or payload.get("schema") != SCHEMA or payload.get("version", 1) != 1:
        raise ValueError("A versão do preset do Marketplace não é suportada.")
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items or len(raw_items) > MAX_MESSAGES:
        raise ValueError(f"O arquivo deve conter de 1 a {MAX_MESSAGES} anúncios do Marketplace.")
    mode = payload.get("mode", "marketplace")
    mode = "sale" if str(mode).lower() in {"sale", "grupo", "grupo-de-vendas"} else "marketplace"
    try:
        quantity = int(payload.get("quantity", 1))
    except (TypeError, ValueError):
        quantity = 1
    if quantity < 1:
        quantity = 1
    rotation = str(payload.get("rotation", "sequential") or "sequential").lower()
    if rotation not in {"sequential", "random", "off"}:
        rotation = "sequential"
    try:
        interval_min = float(payload.get("interval_min", 45) if payload.get("interval_min") not in (None, "") else 45)
        interval_max = float(payload.get("interval_max", 105) if payload.get("interval_max") not in (None, "") else 105)
    except (TypeError, ValueError):
        interval_min, interval_max = 45, 105
    if interval_min < 0 or interval_max < 0 or interval_min > interval_max:
        raise ValueError("Os intervalos do preset do Marketplace são inválidos.")
    items = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ValueError(f"O item {index + 1} do Marketplace é inválido.")
        raw_photos = raw.get("fotos", raw.get("photos", raw.get("media", []))) or []
        if not isinstance(raw_photos, list) or len(raw_photos) > MAX_PHOTOS:
            raise ValueError(f"Os anexos do item {index + 1} são inválidos.")
        photos = []
        if include_attachments:
            for photo_index, photo in enumerate(raw_photos):
                entry = _attachment(photo, photo_index, "image")
                photos.append(entry)
            if sum(photo["size"] for photo in photos) > MAX_TOTAL_IMAGE_BYTES:
                raise ValueError("As fotos de um anúncio devem totalizar no máximo 30 MB.")
        preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
        def preference(field, key):
            if raw.get(field) is not None:
                return raw.get(field) is True
            if key in preferences:
                return preferences[key] is True
            return False
        groups = raw.get("grupos_extra")
        items.append({
            "titulo": _valid_marketplace_text(raw.get("titulo", raw.get("title")), "o título", 100),
            "preco": str(raw.get("preco", raw.get("price", "")) or ""),
            "condicao": normalize_condition_code(raw.get("condicao", raw.get("condition", "good"))),
            "categoria": _valid_marketplace_text(raw.get("categoria", raw.get("category", "Diversos")), "a categoria", 150),
            "descricao": str(raw.get("descricao", raw.get("description", raw.get("message", ""))) or ""),
            "disponibilidade": str(raw.get("disponibilidade", raw.get("availability", "Anunciar como item único")) or "Anunciar como item único"),
            "localizacao": _valid_marketplace_text(raw.get("localizacao", raw.get("location")), "a localização", 150),
            "fotos": photos,
            "encontro_publico": preference("encontro_publico", "public"),
            "retirada": preference("retirada", "pickup"),
            "entrega": preference("entrega", "delivery"),
            "rotulo_ia": raw.get("rotulo_ia") is True,
            "promover_apos_publicar": raw.get("promover_apos_publicar") is True,
            "grupos_extra": [] if mode == "marketplace" else [str(group) for group in (groups or [])][:20],
        })
    urls = payload.get("group_urls") or []
    if not isinstance(urls, list):
        raise ValueError("A seleção de grupos do preset é inválida.")
    return {
        "mode": mode, "quantity": quantity, "rotation": rotation,
        "interval_min": interval_min, "interval_max": interval_max,
        "group_urls": [str(url) for url in urls] if mode == "sale" else [],
        "items": items, "includeMedia": payload.get("includeMedia") is not False,
    }
