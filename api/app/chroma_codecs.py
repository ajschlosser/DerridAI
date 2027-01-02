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

Why: the metadata encoding, record compaction for transport, and Chroma
query-payload shaping are shared by the store, the RAG and response cache
paths, and several non-store modules. Keeping them here means those consumers
no longer import the whole store (and chromadb) just to encode or decode a
payload.

How: pure functions only - no chromadb, no I/O, no settings. chroma_store
re-exports every name, so existing import paths keep working.

The storage encoding (cELF remediation R17) must never silently change a
value's type or presence. Chroma metadata can only carry str/int/float/bool,
and storage itself drops ``None`` values, so the encoder distinguishes four
kinds of property on the wire:

* **native scalars** — strings, booleans and numbers are stored as-is;
* **structured values** — lists and dictionaries are stored as ``__json__:``
  plus the compact JSON of the value. This wire form is pinned by the
  research-filter contract: filter suggestions surface raw metadata values and
  Chroma ``where`` filters match them as whole strings, so the bare form may
  not change;
* **explicit nulls** — stored as a versioned envelope (``__celf_meta_v1__:``)
  because native ``None`` would be dropped by storage;
* **absent properties** — a key that is not in the record is simply not in
  the metadata, which stays distinct from an explicit null.

A literal string that happens to start with an encoding prefix (for example
``__json__:42``) is wrapped in the versioned envelope as a string, so it
round-trips as a string instead of being re-read as a number. Pre-existing
values that do not carry the current version envelope are *not* reinterpreted:
under the bare ``__json__:`` form only JSON list/object payloads decode to
structured values; every other payload predates the versioned encoding and is
returned exactly as stored (unresolved) until a rebuild corroborates it from
the source bytes. Unknown or corrupt versioned envelopes raise
:class:`StorageEncodingError` instead of being guessed at.

Finally, internal server telemetry (``__derridai_*`` keys, including the
per-row source-sync fingerprint the upsert jobs inject) is stripped from every
decoded record: it belongs to storage bookkeeping, never to scholarly data,
exports, or browser comparisons. The write path owns keeping the fingerprint
on the row; the read path owns keeping it out of projections.
"""

from __future__ import annotations

import json
from typing import Any

# Stable structured-value form: ``__json__:`` + compact JSON of a list/dict.
# Pinned by the research-filter contract (raw values double as filter operands)
# and by existing audit-history readers; the bare form must not change.
_JSON_PREFIX = "__json__:"

# Versioned envelope for values Chroma metadata cannot carry unambiguously on
# its own: explicit nulls and literal strings that collide with an encoding
# prefix. The version lives in the prefix; a decoder that does not know the
# version refuses the value clearly rather than guessing (owner decision D19:
# only the most current spec/format, unsupported data rejected clearly).
_ENVELOPE_FAMILY = "__celf_meta_v"
_ENVELOPE_VERSION = 1
_ENVELOPE_PREFIX = f"{_ENVELOPE_FAMILY}{_ENVELOPE_VERSION}__:"

# Internal server telemetry namespace. Stored rows may carry these keys (the
# upsert jobs inject the source-sync fingerprint), but projected records never
# may: they are storage bookkeeping, not scholarly data.
_INTERNAL_TELEMETRY_PREFIX = "__derridai_"

# Canonical name of the per-row source-sync fingerprint written by the upsert
# job path. ChromaStore._RECORD_FINGERPRINT_KEY mirrors the same literal for
# the store's own bookkeeping; drift detection reads it from raw metadata and
# is unaffected by the decode-side strip below.
_INTERNAL_SYNC_FINGERPRINT_KEY = "__derridai_source_fingerprint"


class StorageEncodingError(ValueError):
    """A stored metadata value cannot be decoded under the current encoding.

    Raised for corrupt versioned envelopes and for values written under an
    unsupported encoding version. The stored row is never modified by the
    error; messages name the encoding problem without echoing stored content.
    """


def _encode_json_form(value: Any) -> str:
    return _JSON_PREFIX + json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _encode_string(value: str) -> Any:
    """Encode one string, wrapping prefix-colliding literals in the envelope.

    A literal string that starts with ``__json__:`` (or the envelope family)
    would otherwise be indistinguishable from an encoded value on read. The
    versioned envelope stores it as a string payload, so it round-trips as the
    exact string the reviewer wrote.
    """
    if value.startswith(_JSON_PREFIX) or value.startswith(_ENVELOPE_FAMILY):
        return _ENVELOPE_PREFIX + json.dumps(
            {"t": "str", "d": value},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return value


def _decode_envelope(payload: str) -> Any:
    """Decode a current-version envelope payload; refuse anything malformed."""
    try:
        document = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise StorageEncodingError(
            "Stored metadata carries a corrupt versioned value envelope; the row "
            "was preserved unchanged and needs a rebuild from its source."
        ) from exc
    if not isinstance(document, dict):
        raise StorageEncodingError(
            "Stored metadata carries a corrupt versioned value envelope "
            "(expected a JSON object); the row was preserved unchanged."
        )
    tag = document.get("t")
    if tag == "null":
        return None
    if tag == "str":
        data = document.get("d")
        if not isinstance(data, str):
            raise StorageEncodingError(
                "Stored metadata carries a corrupt versioned value envelope "
                "(string tag without a string payload); the row was preserved "
                "unchanged."
            )
        return data
    raise StorageEncodingError(
        f"Stored metadata carries a versioned value envelope with an unknown "
        f"type tag ({tag!r}); the row was preserved unchanged."
    )


def _decode_bare_json_form(value: str) -> Any:
    """Decode the stable bare ``__json__:`` structured form.

    Only JSON list/object payloads decode to structured values: that is the
    one shape the stable form has always meant, in every encoding era. Any
    other payload (a scalar, a string, or text that is not JSON at all) can
    only originate from a pre-versioned encoder storing a literal string
    verbatim, so the stored bytes are returned unchanged — the value stays
    unresolved instead of being silently retyped. A rebuild from the source
    bytes replaces it with the authoritative value.
    """
    payload = value[len(_JSON_PREFIX):]
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError:
        return value
    if isinstance(parsed, (list, dict)):
        return parsed
    return value


def _decode_metadata_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if value.startswith(_ENVELOPE_PREFIX):
        return _decode_envelope(value[len(_ENVELOPE_PREFIX):])
    if value.startswith(_ENVELOPE_FAMILY):
        marker = value.split(":", 1)[0]
        raise StorageEncodingError(
            f"Stored metadata uses an unsupported storage encoding version "
            f"({marker!r}); only version {_ENVELOPE_VERSION} is supported. The "
            "row was preserved unchanged and needs a rebuild from its source."
        )
    if value.startswith(_JSON_PREFIX):
        return _decode_bare_json_form(value)
    return value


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
        if key == "updates" and isinstance(value, list):
            metadata["_updates_count"] = len(value)
        if value is None:
            # Explicit null: storage itself drops native None values, so the
            # value travels in the versioned envelope and stays present.
            metadata[key] = _ENVELOPE_PREFIX + json.dumps(
                {"t": "null"},
                separators=(",", ":"),
            )
        elif isinstance(value, str):
            metadata[key] = _encode_string(value)
        elif isinstance(value, (bool, int, float)):
            metadata[key] = value
        else:
            metadata[key] = _encode_json_form(value)
    return metadata


def decode_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not metadata:
        return {}
    out: dict[str, Any] = {}
    for key, value in metadata.items():
        if isinstance(key, str) and key.startswith(_INTERNAL_TELEMETRY_PREFIX):
            # Internal sync telemetry never rides on a projected record.
            continue
        out[key] = _decode_metadata_value(value)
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
