# This file is part of DerridAI, a cELF-compliant research workspace
# Copyright © 2026  Aaron John Schlosser, PhD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Corpus source detection and the public ingest API.

Text, audio, and Project Gutenberg implementations live in sibling modules.
This module keeps the names callers already import.
"""
from __future__ import annotations

import codecs
from pathlib import Path
from typing import Any

from .source_audio import extract_audio, spans_from_transcript
from .source_gutenberg import (
    fetch_source_url,
    load_gutenberg_etext,
    search_project_gutenberg,
    search_wikisource,
)
from .source_kinds import AUDIO_SUFFIXES, IMAGE_SUFFIXES, TEXT_SUFFIXES
from .source_provider import charset_of
from .source_text import (
    _looks_like_text,
    apply_deterministic_ingest_metadata,
    decode_plain_text,
    document_from_text,
    docx_to_text,
    html_to_text,
    infer_initial_metadata,
    ole_doc_to_text,
    png_text_metadata,
    prepare_text,
    prose_to_blocks,
    rtf_to_text,
)

__all__ = [
    "AUDIO_SUFFIXES",
    "IMAGE_SUFFIXES",
    "TEXT_SUFFIXES",
    "apply_deterministic_ingest_metadata",
    "clamp_illegibility",
    "content_suffix_for",
    "decode_plain_text",
    "declared_text_charset",
    "detect_media_kind",
    "document_from_text",
    "extract_non_pdf",
    "fetch_source_url",
    "html_to_text",
    "infer_initial_metadata",
    "load_gutenberg_etext",
    "media_type_for",
    "native_text_ocr_threshold",
    "png_text_metadata",
    "prepare_text",
    "prose_to_blocks",
    "search_project_gutenberg",
    "search_wikisource",
    "spans_from_transcript",
]


def clamp_illegibility(value: Any) -> float:
    """Source illegibility is a 0–100 reviewer setting. 100 forces OCR."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    if number != number or number in {float("inf"), float("-inf")}:
        return 0.0
    return max(0.0, min(100.0, number))


def native_text_ocr_threshold(source_illegibility: Any) -> int:
    """How many native characters a page may contain before OCR is skipped.

    Zero preserves the historical PDF behavior (OCR below 24 characters).
    One hundred treats the source as illegible and always OCRs.
    """
    level = clamp_illegibility(source_illegibility) / 100.0
    if level >= 0.999:
        return 10**9
    return int(round(24 + level * 5000))


# The legacy decode paths already target utf-8 optimally (utf-8-sig, then
# utf-8, then a conservative chain), so utf-8-family declarations route
# through them: that preserves historical asset identities (Wikisource
# captures declare charset=utf-8) and today's best-effort decoding for
# bytes that fail utf-8.
_UTF8_FAMILY = {"utf-8", "utf-8-sig"}


def _usable_declared_charset(charset: str) -> str:
    """Canonical name of a declared charset that should drive text decoding, else "".

    An empty result means "no usable declaration": an unknown codec, or a
    utf-8-family name the legacy paths already handle optimally. Canonicalizing
    through ``codecs.lookup`` keeps two spellings of one codec from splitting
    an asset's identity.
    """
    if not charset:
        return ""
    try:
        canonical = codecs.lookup(charset).name
    except LookupError:
        return ""
    return "" if canonical in _UTF8_FAMILY else canonical


def declared_text_charset(content_type: str) -> str:
    """The charset a declared content type should honor for text decoding, else "".

    Used both to choose the decode and - when non-empty - to version the asset
    identity: a usable declared charset changes the decoded text, so the asset
    must differ from the legacy forced decode and from other declarations.
    """
    return _usable_declared_charset(charset_of(content_type, default=""))


def detect_media_kind(filename: str, data: bytes, content_type: str = "") -> str:
    name = str(filename or "").lower()
    suffix = Path(name).suffix
    head = data[:16]
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    if name.endswith(".pdf") or head.startswith(b"%PDF") or kind == "application/pdf":
        return "pdf"
    if name.endswith(".docx") or kind == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return "docx"
    if name.endswith(".rtf") or data[:5] == b"{\\rtf" or kind == "application/rtf":
        return "rtf"
    if name.endswith(".doc") or head.startswith(b"\xd0\xcf\x11\xe0") or kind == "application/msword":
        return "doc"
    if suffix in IMAGE_SUFFIXES or head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8") or kind.startswith("image/"):
        return "image"
    if suffix in AUDIO_SUFFIXES or kind.startswith("audio/") or kind.startswith("video/"):
        return "audio"
    if kind == "text/html" or suffix in {".html", ".htm"}:
        return "html"
    if suffix in TEXT_SUFFIXES or kind.startswith("text/"):
        return "text"
    if not suffix and _looks_like_text(data):
        return "text"
    raise ValueError("Unsupported source format.")


def content_suffix_for(kind: str, filename: str) -> str:
    suffix = Path(str(filename or "")).suffix.lower()
    if kind == "pdf":
        return ".pdf"
    if kind == "image" and suffix in IMAGE_SUFFIXES:
        return suffix
    if kind == "audio" and suffix in AUDIO_SUFFIXES:
        return suffix
    return {
        "docx": ".docx", "doc": ".doc", "rtf": ".rtf", "html": ".html",
        "text": ".txt", "gutenberg": ".txt", "url": ".html",
    }.get(kind, suffix or ".bin")


def media_type_for(kind: str, filename: str) -> str:
    suffix = content_suffix_for(kind, filename)
    return {
        ".pdf": "application/pdf",
        ".txt": "text/plain; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc": "application/msword",
        ".rtf": "application/rtf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".flac": "audio/flac",
        ".webm": "audio/webm",
        ".mp4": "video/mp4",
    }.get(suffix, "application/octet-stream")


def extract_non_pdf(
    data: bytes,
    *,
    filename: str,
    kind: str,
    catalog: dict[str, Any] | None = None,
    detect_page_numbers: bool = True,
    page_llm: Any = None,
    audio_diarization: bool = True,
    charset: str = "",
) -> dict[str, Any]:
    from .source_safety import check_size

    check_size(data)
    if kind not in {"audio", "docx", "doc", "rtf", "html", "image", "text", "gutenberg", "url"}:
        raise ValueError("Unsupported source format.")
    # A declared charset drives the html and plain-text decodes below; an
    # unusable declaration (unknown codec, utf-8 family) is indistinguishable
    # from none, and the legacy paths stay in charge.
    charset = _usable_declared_charset(charset)
    if kind == "audio":
        return extract_audio(
            data,
            filename=filename,
            catalog=catalog,
            diarize=audio_diarization,
        )
    if kind == "docx":
        text, embedded = docx_to_text(data)
        method = "docx"
    elif kind == "doc":
        text, embedded = ole_doc_to_text(data)
        method = "doc"
    elif kind == "rtf":
        text, embedded = rtf_to_text(data)
        method = "rtf"
    elif kind == "html":
        decoded = (
            data.decode(charset, errors="replace")
            if charset
            else data.decode("utf-8", errors="replace")
        )
        text, embedded = html_to_text(decoded)
        method = "html"
    elif kind == "image":
        raise ValueError("Images are extracted through the PDF OCR path.")
    else:
        text = data.decode(charset, errors="replace") if charset else decode_plain_text(data)
        embedded = {}
        method = "text"
        kind = "text" if kind not in {"gutenberg", "url"} else kind
    indexable, metadata_text = prepare_text(text)
    if not indexable.strip():
        raise ValueError("The source did not contain extractable text.")
    return document_from_text(
        indexable,
        filename=filename,
        extraction_method=method,
        embedded=embedded,
        media_kind=kind if kind != "text" else "text",
        metadata_text=metadata_text,
        catalog=catalog,
        detect_pages=detect_page_numbers,
        page_llm=page_llm,
    )
