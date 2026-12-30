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

"""Bound untrusted source parsing and fetch targets before format-specific extractors run."""

from __future__ import annotations

import io
import ipaddress
import platform
import re
import socket
import subprocess
import warnings
import zipfile
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_XML_BYTES = 8 * 1024 * 1024
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000

# Redirect hops a researcher-supplied source URL may follow; every hop is
# re-validated against the address policy below, so the cap only bounds work.
SOURCE_URL_MAX_REDIRECTS = 10


def is_blocked_network_address(address: str) -> bool:
    """True unless ``address`` is a globally routable unicast address.

    Refuses every internal or special-purpose range — loopback, RFC1918,
    link-local (including the cloud metadata address 169.254.169.254),
    unique-local IPv6, multicast, reserved, and unspecified — plus the
    IPv4-mapped IPv6 forms of them. A string that is not an address at all is
    refused too: callers validate addresses, not names.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if not ip.is_global:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_source_url_target(url: str) -> str:
    """Normalize a researcher-supplied source URL and refuse internal targets.

    The scheme must be http(s), the host must resolve (IP literals need no
    DNS), and every resolved address must be globally routable. This closes
    the window in which a researcher-supplied URL — or a redirect from one —
    could reach the server's own loopback API, cloud metadata, or the local
    network. Resolution here and the transport's later resolution are
    separate, so a rebinding DNS answer between the two remains a
    theoretical window; the provider paths (Gutenberg, Wikisource) pin
    hosts instead of addresses.
    """
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Source URL must be an http(s) address.")
    host = parsed.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            answers = socket.getaddrinfo(host, None)
        except (OSError, UnicodeError):
            raise ValueError(
                f"The source URL host {host!r} could not be resolved."
            ) from None
        blocked = not answers or any(
            is_blocked_network_address(str(answer[4][0])) for answer in answers
        )
    else:
        blocked = is_blocked_network_address(host)
    if blocked:
        raise ValueError(
            "Source URLs must resolve to public addresses; internal "
            f"targets are refused (host {host!r})."
        )
    return parsed.geturl()


def check_size(data: bytes, maximum: int = MAX_SOURCE_BYTES) -> None:
    if not data or len(data) > maximum:
        raise ValueError("Source is empty or exceeds the ingestion size limit.")


def tool_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unavailable"


@lru_cache(maxsize=4)
def executable_version(name: str) -> str:
    """Query only fixed extractor executables, never commands from document bytes."""
    if name not in {"tesseract", "ffprobe"}:
        raise ValueError("Unknown extraction tool.")
    try:
        result = subprocess.run(  # noqa: S603 - fixed executable allowlist
            [name, "-version" if name == "ffprobe" else "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return result.stdout.splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError):
        return "unavailable"


def extraction_provenance(
    extractor: str, *, contract: str = "source-extraction-v2"
) -> dict:
    from ..config import APP_VERSION

    return {
        "contract": contract,
        "extractor": extractor,
        "app_version": APP_VERSION,
        "python": platform.python_version(),
        "tools": {
            name: tool_version(name)
            for name in ("PyMuPDF", "Pillow", "httpx", "whisperx")
        },
    }


def safe_xml(data: bytes) -> ET.Element:
    if (
        len(data) > MAX_XML_BYTES
        or b"<!DOCTYPE" in data.upper()
        or b"<!ENTITY" in data.upper()
        or b"\x00" in data
    ):
        raise ValueError("Unsupported or oversized document XML.")
    try:
        return ET.fromstring(data)  # noqa: S314 - byte limit and DTD/entity rejection precede parsing
    except ET.ParseError as exc:
        raise ValueError("Malformed document XML.") from exc


def validate_docx(package: zipfile.ZipFile) -> None:
    entries = package.infolist()
    if (
        len(entries) > 2048
        or sum(item.file_size for item in entries) > MAX_ARCHIVE_BYTES
    ):
        raise ValueError("Word archive exceeds decompression limits.")
    names = [item.filename for item in entries]
    if len(set(names)) != len(names):
        raise ValueError("Duplicate Word archive entries.")
    for item in entries:
        name = item.filename.lower()
        if item.flag_bits & 1 or item.compress_type not in {
            zipfile.ZIP_STORED,
            zipfile.ZIP_DEFLATED,
        }:
            raise ValueError("Unsupported Word archive compression or encryption.")
        if (
            item.file_size > MAX_XML_BYTES
            or item.file_size > max(1, item.compress_size) * 200
        ):
            raise ValueError("Word archive exceeds decompression limits.")
        if any(part in name for part in ("vbaproject", "embeddings/", "activex/")):
            raise ValueError("Embedded active content is unsupported.")
        if name.endswith((".xml", ".rels")):
            root = safe_xml(package.read(item))
            for node in root.iter():
                local = node.tag.rsplit("}", 1)[-1]
                if local in {
                    "object",
                    "oleObject",
                    "altChunk",
                    "fldSimple",
                    "instrText",
                }:
                    raise ValueError("Embedded active content is unsupported.")
                if (
                    local == "Relationship"
                    and node.get("TargetMode", "").lower() == "external"
                ):
                    # Ordinary hyperlinks are inert; linked templates and OLE are not.
                    if not node.get("Type", "").endswith("/hyperlink"):
                        raise ValueError("External document content is unsupported.")


def validate_rtf(data: bytes) -> None:
    check_size(data, MAX_XML_BYTES)
    if not data.startswith(b"{\\rtf"):
        raise ValueError("Malformed RTF header.")
    depth = 0
    for token in re.finditer(rb"\\(?:[a-zA-Z]+-?\d* ?|[^a-zA-Z])|[{}]", data):
        value = token.group()
        if value == b"{":
            depth += 1
        elif value == b"}":
            depth -= 1
        elif re.match(
            rb"\\(?:object|objdata|field|filetbl|datastore|pict|bin)(?:\d|\s|$)",
            value,
            re.I,
        ):
            raise ValueError("Embedded RTF content is unsupported.")
        if depth < 0 or depth > 128:
            raise ValueError("RTF nesting exceeds safe limits.")
    if depth or not data.rstrip().endswith(b"}"):
        raise ValueError("Malformed RTF groups.")


def validate_image(data: bytes) -> None:
    from PIL import Image

    check_size(data)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in {"PNG", "JPEG"}:
                    raise ValueError("Unsupported image format; use PNG or JPEG.")
                if (
                    image.width * image.height > MAX_IMAGE_PIXELS
                    or getattr(image, "n_frames", 1) != 1
                ):
                    raise ValueError("Image exceeds pixel or frame limits.")
                image.verify()
    except Exception as exc:
        raise ValueError("Malformed, unsupported, or oversized image.") from exc
