"""Persistent media files with strict type and size validation."""
from __future__ import annotations

import base64
import binascii
import mimetypes
import os
import uuid
from pathlib import Path
from typing import Any

from .storage import AppPaths

IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
VIDEO_TYPES = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/x-m4v": ".m4v"}
MAX_IMAGE = 10 * 1024 * 1024
MAX_VIDEO = 200 * 1024 * 1024


class MediaManager:
    def __init__(self, paths: AppPaths):
        self.paths = paths

    def _destination(self, media_id: str, suffix: str) -> Path:
        if not media_id or any(c not in "abcdef0123456789-" for c in media_id.lower()):
            raise ValueError("ID de mídia inválido.")
        return self.paths.media_dir / f"{media_id}{suffix}"

    @staticmethod
    def _reference_kind(reference: dict[str, Any] | str) -> str:
        if not isinstance(reference, dict):
            return "image"
        kind = reference.get("kind")
        if kind is None:
            mime = str(reference.get("type") or "").lower()
            kind = "video" if mime.startswith("video/") else "image"
        if kind not in {"image", "video"}:
            raise ValueError("Tipo de mídia inválido.")
        return kind

    def resolve(self, reference: dict[str, Any] | str) -> Path:
        media_id = reference.get("id") if isinstance(reference, dict) else str(reference)
        kind = self._reference_kind(reference)
        suffixes = IMAGE_TYPES if kind == "image" else VIDEO_TYPES
        for suffix in suffixes.values():
            candidate = self._destination(str(media_id), suffix)
            if candidate.exists() and candidate.is_file():
                # Resolve also protects against a symlink escaping media_dir.
                resolved = candidate.resolve()
                if self.paths.media_dir.resolve() not in resolved.parents:
                    raise ValueError("Caminho de mídia inválido.")
                return resolved
        raise FileNotFoundError("O anexo salvo não foi encontrado. Selecione-o novamente.")

    def _save_bytes(self, data: bytes, name: str, mime: str) -> dict[str, Any]:
        if mime not in IMAGE_TYPES and mime not in VIDEO_TYPES:
            raise ValueError("Use PNG, JPG, WEBP, MP4, MOV ou M4V.")
        kind = "image" if mime in IMAGE_TYPES else "video"
        maximum = MAX_IMAGE if kind == "image" else MAX_VIDEO
        if not data or len(data) > maximum:
            raise ValueError(f"O anexo deve ter entre 1 byte e {maximum // (1024 * 1024)} MB.")
        media_id = uuid.uuid4().hex
        suffix = (IMAGE_TYPES if kind == "image" else VIDEO_TYPES)[mime]
        self.paths.media_dir.mkdir(parents=True, exist_ok=True)
        target = self._destination(media_id, suffix)
        target.write_bytes(data)
        return {
            "id": media_id, "kind": kind, "name": str(name or ("foto" + suffix if kind == "image" else "video" + suffix))[:200],
            "size": len(data), "type": mime, "path": str(target),
        }

    def add_file(self, source: str | os.PathLike[str], name: str | None = None, mime: str | None = None) -> dict[str, Any]:
        path = Path(source).expanduser()
        if not path.is_file():
            raise ValueError("Selecione um arquivo existente.")
        guessed_mime = mime or mimetypes.guess_type(path.name)[0] or ""
        # Some Windows systems report MOV/M4V differently; extension fallback
        # keeps the accepted formats explicit rather than trusting a URL.
        if guessed_mime not in IMAGE_TYPES and guessed_mime not in VIDEO_TYPES:
            guessed_mime = {
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/x-m4v",
            }.get(path.suffix.lower(), guessed_mime)
        return self._save_bytes(path.read_bytes(), name or path.name, guessed_mime)

    def add_data_url(self, data_url: str, name: str = "anexo") -> dict[str, Any]:
        if not isinstance(data_url, str) or not data_url.startswith("data:"):
            raise ValueError("O anexo deve ser enviado como data URL.")
        try:
            header, encoded = data_url.split(",", 1)
            mime = header[5:].split(";", 1)[0].lower()
            if ";base64" not in header.lower():
                raise ValueError("O anexo deve estar em base64.")
            data = base64.b64decode("".join(encoded.split()), validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("O anexo está corrompido ou tem codificação inválida.") from exc
        return self._save_bytes(data, name, mime)

    def public_metadata(self, reference: dict[str, Any]) -> dict[str, Any]:
        # Never expose an absolute path to the webview JavaScript.
        return {key: reference.get(key) for key in ("id", "kind", "name", "size", "type") if reference.get(key) is not None}

    def portable_media(self, reference: dict[str, Any]) -> dict[str, Any]:
        """Return a self-contained JSON media object for message bundles."""
        path = self.resolve(reference)
        kind = self._reference_kind(reference)
        mime = str(reference.get("type") or mimetypes.guess_type(path.name)[0] or "")
        allowed = IMAGE_TYPES if kind == "image" else VIDEO_TYPES
        if mime not in allowed:
            mime = {
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/x-m4v",
            }.get(path.suffix.lower(), mime)
        if mime not in allowed:
            raise ValueError("O tipo do anexo salvo não pode ser exportado.")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return {
            "kind": kind, "name": str(reference.get("name") or path.name)[:200],
            "size": path.stat().st_size, "type": mime,
            "dataUrl": f"data:{mime};base64,{encoded}",
        }

    def remove(self, media_id: str) -> None:
        for suffix in list(IMAGE_TYPES.values()) + list(VIDEO_TYPES.values()):
            try:
                self._destination(media_id, suffix).unlink(missing_ok=True)
            except ValueError:
                raise
