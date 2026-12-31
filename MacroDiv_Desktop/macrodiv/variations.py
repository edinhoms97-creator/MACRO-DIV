"""Validated message variations and portable media references."""
from __future__ import annotations

import uuid
from typing import Any

from .urls import text_key, valid_message

MAX_VARIATIONS = 6
MAX_IMAGES = 10
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 30 * 1024 * 1024
MAX_VIDEO_BYTES = 200 * 1024 * 1024


def validate_variations(value: Any, require_content: bool = True) -> list[dict[str, Any]]:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise ValueError("As variações devem ser uma lista.")
    if len(value) > MAX_VARIATIONS:
        raise ValueError("Use no máximo 6 mensagens.")
    result = []
    seen_ids = set()
    seen_texts = set()
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise ValueError(f"A variação {index + 1} é inválida.")
        variation_id = str(raw.get("id") or uuid.uuid4().hex)
        if len(variation_id) > 100 or variation_id in seen_ids:
            raise ValueError("IDs de variação ausentes, longos ou duplicados.")
        seen_ids.add(variation_id)
        message = valid_message(raw.get("text", raw.get("message", "")))
        key = text_key(message)
        if key in seen_texts:
            raise ValueError("As mensagens devem ser diferentes.")
        seen_texts.add(key)
        photos = raw.get("photos", raw.get("media", [])) or []
        if not isinstance(photos, list) or len(photos) > MAX_IMAGES:
            raise ValueError("Use até 10 fotos por mensagem.")
        normalized_photos = []
        total = 0
        for photo in photos:
            if not isinstance(photo, dict):
                raise ValueError("Anexo de imagem inválido.")
            media_id = str(photo.get("id") or photo.get("media_id") or "")
            if not media_id:
                raise ValueError("Todo anexo precisa ter sido salvo no Desktop.")
            size = photo.get("size", 0)
            if not isinstance(size, int) or isinstance(size, bool) or size < 0 or size > MAX_IMAGE_BYTES:
                raise ValueError("Cada imagem deve ter até 10 MB.")
            total += size
            normalized_photos.append({
                "id": media_id, "kind": "image", "size": size,
                **({"name": str(photo.get("name"))[:200]} if photo.get("name") is not None else {}),
                **({"type": str(photo.get("type"))[:100]} if photo.get("type") is not None else {}),
            })
        if total > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("As fotos de uma mensagem devem totalizar no máximo 30 MB.")
        video = raw.get("video")
        if video is not None:
            if not isinstance(video, dict) or not str(video.get("id") or video.get("media_id") or ""):
                raise ValueError("Anexo de vídeo inválido.")
            if normalized_photos:
                raise ValueError("Use fotos ou um vídeo por mensagem, não os dois.")
            size = video.get("size", 0)
            if not isinstance(size, int) or isinstance(size, bool) or size < 0 or size > MAX_VIDEO_BYTES:
                raise ValueError("O vídeo deve ter até 200 MB.")
            video = {
                "id": str(video.get("id") or video.get("media_id")), "kind": "video", "size": size,
                **({"name": str(video.get("name"))[:200]} if video.get("name") is not None else {}),
                **({"type": str(video.get("type"))[:100]} if video.get("type") is not None else {}),
            }
        result.append({"id": variation_id, "text": message, "photos": normalized_photos, "video": video})
    if require_content and not result:
        raise ValueError("Escreva pelo menos uma mensagem.")
    return result


def select_variation(variations: list[dict[str, Any]], index: int) -> dict[str, Any]:
    if not variations or not 0 <= index < len(variations):
        raise ValueError("A variação selecionada não existe.")
    return variations[index]
