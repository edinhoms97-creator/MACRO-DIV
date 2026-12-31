"""Optional media previews for the local UI.

Attachment previews are read from the same validated media store used by the
publisher. Link previews are best-effort only: they never participate in draft
validation, queueing, publishing, or logging.
"""
from __future__ import annotations

import base64
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from .media import MediaManager

MAX_LINK_PAGE_BYTES = 1024 * 1024
MAX_LINK_IMAGE_BYTES = 5 * 1024 * 1024
MAX_VIDEO_PREVIEW_BYTES = 20 * 1024 * 1024
REQUEST_TIMEOUT = 6
USER_AGENT = "Mozilla/5.0 (compatible; MACRODIV-Preview/1.0)"


class _ImageMetaParser(HTMLParser):
    """Collect the small set of standard link thumbnail metadata fields."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value or "" for key, value in attrs}
        if tag.lower() == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            if key in {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}:
                if values.get("content"):
                    self.images.append(values["content"])
        elif tag.lower() == "link" and "image_src" in values.get("rel", "").lower().split():
            if values.get("href"):
                self.images.append(values["href"])


def _http_url(value: Any) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username or parsed.password:
            return ""
        return str(value).strip()
    except (TypeError, ValueError):
        return ""


def _content_type(response: Any) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    if hasattr(headers, "get_content_type"):
        return headers.get_content_type().lower()
    if hasattr(headers, "get"):
        return str(headers.get("Content-Type", headers.get("content-type", ""))).split(";", 1)[0].lower()
    return ""


def _response_url(response: Any, fallback: str) -> str:
    try:
        return _http_url(response.geturl()) or fallback
    except (AttributeError, TypeError, ValueError):
        return fallback


def _read(response: Any, limit: int, *, truncate: bool = False) -> bytes:
    data = response.read(limit if truncate else limit + 1)
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not truncate and len(data) > limit:
        raise ValueError("Preview exceeds the allowed size.")
    return data[:limit]


def _looks_like_image(data: bytes, content_type: str) -> bool:
    if content_type.startswith("image/"):
        return True
    return (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")
    )


def _image_preview(data: bytes, content_type: str) -> dict[str, str] | None:
    if not data or not _looks_like_image(data, content_type):
        return None
    mime = content_type if content_type.startswith("image/") else ""
    if mime == "image/jpg":
        mime = "image/jpeg"
    if not mime:
        if data.startswith(b"\x89PNG"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        else:
            mime = "image/webp"
    encoded = base64.b64encode(data).decode("ascii")
    return {"kind": "image", "src": f"data:{mime};base64,{encoded}"}


def _fetch_image(url: str) -> dict[str, str] | None:
    url = _http_url(url)
    if not url:
        return None
    try:
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            final_url = _response_url(response, url)
            if not _http_url(final_url):
                return None
            data = _read(response, MAX_LINK_IMAGE_BYTES)
            preview = _image_preview(data, _content_type(response))
            return preview
    except Exception:
        # A thumbnail is optional; network and decoding failures stay out of the
        # publishing flow and are handled by the UI's clean placeholder.
        return None


def attachment_preview(manager: MediaManager, reference: dict[str, Any]) -> dict[str, Any]:
    """Return a self-contained preview without exposing an absolute path."""
    if not isinstance(reference, dict):
        raise ValueError("Anexo inválido para prévia.")
    kind = manager._reference_kind(reference)
    path = manager.resolve(reference)
    name = str(reference.get("name") or path.name)
    if kind == "video" and path.stat().st_size > MAX_VIDEO_PREVIEW_BYTES:
        # Avoid turning a large video into a multi-hundred-MB data URL just for
        # a thumbnail. The UI still identifies the attached video cleanly.
        return {"kind": "video", "name": name}
    portable = manager.portable_media(reference)
    return {"kind": kind, "name": name, "src": portable["dataUrl"]}


def link_thumbnail(url: str) -> dict[str, str] | None:
    """Fetch a link's direct image or standard Open Graph/Twitter thumbnail."""
    url = _http_url(url)
    if not url:
        return None
    try:
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,image/*"})
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            final_url = _response_url(response, url)
            if not _http_url(final_url):
                return None
            content_type = _content_type(response)
            if content_type.startswith("image/"):
                return _image_preview(_read(response, MAX_LINK_IMAGE_BYTES), content_type)
            raw = _read(response, MAX_LINK_PAGE_BYTES, truncate=True)
    except Exception:
        return None

    charset = "utf-8"
    headers = getattr(response, "headers", None)
    if headers is not None and hasattr(headers, "get_content_charset"):
        charset = headers.get_content_charset() or charset
    parser = _ImageMetaParser()
    try:
        parser.feed(raw.decode(charset, errors="replace"))
        parser.close()
    except Exception:
        return None
    for candidate in parser.images:
        preview = _fetch_image(urljoin(final_url, candidate))
        if preview:
            return preview
    return None
