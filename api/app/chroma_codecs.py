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

"""Pure serialization helpers for Chroma payloads and record metadata.

Why: the metadata JSON-prefix format, record compaction for transport, and
Chroma query-payload shaping are shared by the store, the RAG and response
cache paths, and several non-store modules. Keeping them here means those
consumers no longer import the whole store (and chromadb) just to encode or
decode a payload.

How: pure functions only - no chromadb, no I/O, no settings. chroma_store
re-exports every name, so existing import paths keep working.
"""

from __future__ import annotations

import json
from typing import Any

_JSON_PREFIX = "__json__:"


def encode_metadata(
    record: dict[str, Any],
    *,
    document_field: str,
    embedding_field: str,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for key, value in record.items():
        if key in {document_field, embedding_field, "_chroma_id"} or key.startswith("_chroma_"):
            continue
        if value is None:
            continue
        if key == "updates" and isinstance(value, list):
            metadata["_updates_count"] = len(value)
        if isinstance(value, (str, int, float, bool)):
            metadata[key] = value
        else:
            metadata[key] = _JSON_PREFIX + json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
            )
    return metadata


def decode_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not metadata:
        return {}
    out: dict[str, Any] = {}
    for key, value in metadata.items():
        if isinstance(value, str) and value.startswith(_JSON_PREFIX):
            try:
                out[key] = json.loads(value[len(_JSON_PREFIX):])
            except json.JSONDecodeError:
                out[key] = value
        else:
            out[key] = value
    return out


def _first_embedding_batch(payload: dict[str, Any]) -> Any:
    """Return Chroma's first embedding batch without expanding NumPy arrays.

    Chroma commonly returns embeddings as a dense NumPy array. Calling tolist()
    on a deep candidate set converts every float32 element into a Python float,
    multiplying the transient heap footprint. Retrieval selectors only need a
    sequence, so preserve the backend's compact representation until selection
    finishes.
    """

    values = payload.get("embeddings")
    if values is None:
        return ()
    try:
        if len(values) == 0:
            return ()
        return values[0]
    except (TypeError, ValueError, IndexError):
        return ()


def compact_record_payload(record: dict[str, Any], *, include_updates: bool = False) -> dict[str, Any]:
    """Return a record suitable for ordinary API/RAG transport.

    ``updates`` is intentionally omitted unless a caller explicitly asks for
    history.  A tiny count is retained so list/search UIs can still indicate
    that history exists without shipping the history itself.
    """
    out = dict(record)
    updates = out.get("updates")
    if not include_updates:
        out.pop("updates", None)
        if isinstance(updates, list) and updates:
            out["_updates_count"] = len(updates)
    return out


def compact_nested_record_payloads(value: Any) -> Any:
    """Compact record objects nested inside transport/cache payloads.

    RAG evidence and selected-evidence request entries wrap records under a
    ``record`` key.  Older response-cache rows can therefore still contain a
    historical ``updates`` array even after ordinary store reads became
    compact.  Walk only those explicit record wrappers rather than deleting an
    unrelated field named ``updates`` from arbitrary application data.
    """
    if isinstance(value, list):
        return [compact_nested_record_payloads(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, item in value.items():
        if key == "record" and isinstance(item, dict):
            out[key] = compact_record_payload(item, include_updates=False)
        else:
            out[key] = compact_nested_record_payloads(item)
    return out
