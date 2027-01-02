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

"""Storage must not silently change values or types (R17 / T17).

Why: the metadata codec stored literal strings verbatim, so a Record field
whose value was the literal text ``__json__:42`` read back as the number 42,
and explicit nulls were dropped on write (Chroma itself also discards native
``None`` metadata), collapsing "explicitly null" into "absent". The internal
source-sync fingerprint rode along in every decoded record, reaching browser
comparisons and exports.

How: the versioned storage encoding round-trips the full T17 value matrix —
literal ``__json__:``-prefixed strings, real numbers, explicit nulls, missing
properties, booleans, empty values, lists, dictionaries and nested nulls —
through real Chroma writes, ordinary reads, exports and rebuilds, asserting
each value's type and presence independently of its string representation.
Pre-versioned ambiguous values stay unresolved (stored bytes preserved, no
invented type) until a rebuild corroborates them from the source. The sync
fingerprint stays on the raw row for drift detection and never appears in a
projected record.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "api") not in sys.path:
    sys.path.insert(0, str(ROOT / "api"))

from app import main  # noqa: E402
from app.auth import SESSION_COOKIE, auth_store  # noqa: E402
from app.chroma_codecs import (  # noqa: E402
    StorageEncodingError,
    decode_metadata,
    encode_metadata,
)
from app.services import store as chroma_service  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

pytestmark = pytest.mark.integration

ADMIN_COOKIE = "r17-storage-admin-cookie"
ADMIN_USERNAME = "r17-admin"

SESSION_USERS = {
    ADMIN_COOKIE: SimpleNamespace(id=911, username=ADMIN_USERNAME, role="admin", active=True),
}

EMBEDDING = [0.25, 0.25, 0.25, 0.25]
WORK = "R17 Storage Work"

# The missing-property marker: a field absent from the Record must stay
# absent, distinct from an explicit null.
_MISSING = object()


def _session_client() -> TestClient:
    client = TestClient(main.app)
    client.cookies.set(SESSION_COOKIE, ADMIN_COOKIE)
    return client


@pytest.fixture()
def admin_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An administrator session on the installed application."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client()


def _unique_store_name(node_name: str) -> str:
    digest = hashlib.sha1(node_name.encode("utf-8")).hexdigest()[:12]
    return f"r17-storage-{digest}"


@pytest.fixture()
def store_name(admin_client: TestClient, request: pytest.FixtureRequest):
    """A real isolated collection with precomputed embeddings (no model downloads)."""
    name = _unique_store_name(request.node.name)
    created = admin_client.post(
        "/api/stores",
        json={
            "name": name,
            "description": "R17 storage encoding validation.",
            "embedding_provider": "precomputed",
            "embedding_dimension": 4,
        },
    )
    assert created.status_code == 200, created.text
    yield name
    admin_client.delete(f"/api/stores/{name}", params={"force": "true"})


def _matrix_record(record_id: str = "r17-record") -> dict:
    """One Record carrying the whole T17 value matrix in separate fields."""
    return {
        "record_id": record_id,
        "text": "Différance escapes every attempted determination of the text.",
        "work": WORK,
        "embedding": list(EMBEDDING),
        # Literal strings that collide with the encoding prefixes.
        "literal_json_number": "__json__:42",
        "literal_json_null": "__json__:null",
        "literal_json_garbage": "__json__:not json at all",
        "literal_envelope": "__celf_meta_v1__:{\"t\":\"null\"}",
        # Real scalars.
        "real_number": 42,
        "real_float": 4.5,
        "real_zero": 0,
        "true_value": True,
        "false_value": False,
        # Explicit null. The missing case is the field this Record never
        # carries: "absent_field" must stay absent through every path.
        "explicit_null": None,
        # Empty values.
        "empty_string": "",
        "empty_list": [],
        "empty_dict": {},
        # Structured values with nested nulls.
        "simple_list": ["negation", "affirmation"],
        "simple_dict": {"role": "witness"},
        "nested_nulls": {"a": [None, {"b": None}]},
        # Unicode fidelity.
        "unicode_text": "héllo — 差分 — naïve",
    }


def assert_stored_value(record: dict, field: str, expected: object) -> None:
    """Assert presence and type independently of any string representation."""
    if expected is _MISSING:
        assert field not in record, f"{field!r} must stay absent, not be manufactured"
        return
    assert field in record, f"{field!r} must be present"
    actual = record[field]
    if expected is None:
        assert actual is None, f"{field!r} must decode to an explicit null"
    elif isinstance(expected, bool):
        assert type(actual) is bool, f"{field!r} must keep its boolean type, got {type(actual).__name__}"
        assert actual is expected
    elif isinstance(expected, int):
        assert type(actual) is int, f"{field!r} must keep its integer type, got {type(actual).__name__}"
        assert actual == expected
    elif isinstance(expected, float):
        assert type(actual) is float, f"{field!r} must keep its float type, got {type(actual).__name__}"
        assert actual == expected
    elif isinstance(expected, str):
        assert type(actual) is str, f"{field!r} must keep its string type, got {type(actual).__name__}"
        assert actual == expected, f"{field!r} must keep its exact literal text"
    elif isinstance(expected, list):
        assert type(actual) is list, f"{field!r} must keep its list type, got {type(actual).__name__}"
        assert actual == expected
    elif isinstance(expected, dict):
        assert type(actual) is dict, f"{field!r} must keep its dict type, got {type(actual).__name__}"
        assert actual == expected
    else:  # pragma: no cover - guards against a forgotten matrix entry
        raise AssertionError(f"no assertion rule for {expected!r}")


def _assert_matrix(record: dict) -> None:
    assert_stored_value(record, "literal_json_number", "__json__:42")
    assert_stored_value(record, "literal_json_null", "__json__:null")
    assert_stored_value(record, "literal_json_garbage", "__json__:not json at all")
    assert_stored_value(record, "literal_envelope", "__celf_meta_v1__:{\"t\":\"null\"}")
    assert_stored_value(record, "real_number", 42)
    assert_stored_value(record, "real_float", 4.5)
    assert_stored_value(record, "real_zero", 0)
    assert_stored_value(record, "true_value", True)
    assert_stored_value(record, "false_value", False)
    assert_stored_value(record, "explicit_null", None)
    assert_stored_value(record, "absent_field", _MISSING)
    assert_stored_value(record, "empty_string", "")
    assert_stored_value(record, "empty_list", [])
    assert_stored_value(record, "empty_dict", {})
    assert_stored_value(record, "simple_list", ["negation", "affirmation"])
    assert_stored_value(record, "simple_dict", {"role": "witness"})
    nested = record.get("nested_nulls")
    assert type(nested) is dict
    assert type(nested["a"]) is list
    assert nested["a"][0] is None, "nested null must survive inside a list"
    assert type(nested["a"][1]) is dict
    assert nested["a"][1]["b"] is None, "nested null must survive inside a dictionary"
    assert_stored_value(record, "unicode_text", "héllo — 差分 — naïve")


# ---------------------------------------------------------------------------
# Codec-level round trips (pure functions, no Chroma)
# ---------------------------------------------------------------------------


def test_coding_round_trips_the_full_value_matrix() -> None:
    record = _matrix_record()
    encoded = encode_metadata(record, document_field="text", embedding_field="embedding")
    decoded = decode_metadata(encoded)
    _assert_matrix(decoded)


def test_explicit_null_stays_present_and_missing_stays_absent() -> None:
    record = {"only_null": None, "text": "x"}
    encoded = encode_metadata(record, document_field="text", embedding_field="embedding")
    decoded = decode_metadata(encoded)
    assert "only_null" in decoded
    assert decoded["only_null"] is None
    assert "absent" not in decoded
    # The two must not collapse into the same wire form.
    assert "only_null" in encoded


def test_literal_json_prefixed_strings_round_trip_as_strings() -> None:
    for literal in ("__json__:42", "__json__:null", "__json__:true", "__json__: 42 "):
        encoded = encode_metadata(
            {"field": literal}, document_field="text", embedding_field="embedding"
        )
        decoded = decode_metadata(encoded)
        assert type(decoded["field"]) is str
        assert decoded["field"] == literal


def test_native_scalars_keep_their_types() -> None:
    record = {
        "number": 42,
        "floating": 4.5,
        "zero": 0,
        "yes": True,
        "no": False,
        "text": "plain",
    }
    encoded = encode_metadata(record, document_field="text", embedding_field="embedding")
    decoded = decode_metadata(encoded)
    assert type(decoded["number"]) is int
    assert type(decoded["floating"]) is float
    assert type(decoded["zero"]) is int and decoded["zero"] == 0
    assert decoded["yes"] is True and type(decoded["yes"]) is bool
    assert decoded["no"] is False and type(decoded["no"]) is bool
    # Zero and False must not collapse into one another.
    assert type(decoded["zero"]) is not bool
    assert type(decoded["no"]) is not int


def test_structured_values_and_nested_nulls_round_trip() -> None:
    record = {
        "list": ["a", None, ["b", {"c": None}]],
        "dict": {"k": None, "nested": {"deep": [None]}},
        "empty_list": [],
        "empty_dict": {},
    }
    encoded = encode_metadata(record, document_field="text", embedding_field="embedding")
    decoded = decode_metadata(encoded)
    assert decoded == record


def test_envelope_prefix_collision_round_trips_as_a_literal() -> None:
    literal = "__celf_meta_v1__:{\"t\":\"null\"}"
    encoded = encode_metadata({"field": literal}, document_field="text", embedding_field="embedding")
    assert not encoded["field"].startswith(literal + "extra")
    decoded = decode_metadata(encoded)
    assert type(decoded["field"]) is str
    assert decoded["field"] == literal


def test_unknown_envelope_version_is_refused_clearly() -> None:
    metadata = {"field": "__celf_meta_v2__:{\"t\":\"null\"}"}
    with pytest.raises(StorageEncodingError) as excinfo:
        decode_metadata(metadata)
    assert "version" in str(excinfo.value).lower()
    # Refusal never mutates the stored row.
    assert metadata == {"field": "__celf_meta_v2__:{\"t\":\"null\"}"}


def test_corrupt_envelope_is_refused() -> None:
    for corrupt in (
        "__celf_meta_v1__:not json",
        "__celf_meta_v1__:[1, 2]",
        "__celf_meta_v1__:{\"t\":\"bogus\"}",
        "__celf_meta_v1__:{\"t\":\"str\"}",
        "__celf_meta_v1__:{\"t\":\"str\",\"d\":42}",
    ):
        with pytest.raises(StorageEncodingError):
            decode_metadata({"field": corrupt})


def test_pre_versioned_ambiguous_values_stay_unresolved() -> None:
    """Values the stable bare form can only have produced verbatim stay as stored.

    The pre-versioned encoder JSON-encoded only lists and dictionaries and
    dropped nulls, so a bare ``__json__:`` payload that is not a list/object
    can only be a literal string stored verbatim. The decoder preserves the
    stored bytes instead of inventing a type; a rebuild corroborates from the
    source.
    """
    metadata = {
        "ambiguous_number": "__json__:42",
        "ambiguous_null": "__json__:null",
        "ambiguous_bool": "__json__:true",
        "ambiguous_float": "__json__:4.5",
        "ambiguous_garbage": "__json__:not json",
        "stable_list": "__json__:[1, 2]",
        "stable_dict": "__json__:{\"k\": 1}",
    }
    decoded = decode_metadata(dict(metadata))
    for field in ("ambiguous_number", "ambiguous_null", "ambiguous_bool", "ambiguous_float", "ambiguous_garbage"):
        assert type(decoded[field]) is str, f"{field} must stay an unresolved string"
        assert decoded[field] == metadata[field], f"{field} must keep its stored bytes"
    assert decoded["stable_list"] == [1, 2]
    assert decoded["stable_dict"] == {"k": 1}


def test_internal_telemetry_never_appears_in_decoded_records() -> None:
    metadata = {
        "work": WORK,
        "__derridai_source_fingerprint": "abc123",
        "__derridai_some_other_telemetry": "x",
    }
    decoded = decode_metadata(metadata)
    assert decoded == {"work": WORK}


def test_updates_wire_form_is_unchanged() -> None:
    """The audit-history wire form stays ``__json__:`` + compact JSON."""
    updates = [{"field_name": "stance", "old_value": None, "new_value": "affirm"}]
    encoded = encode_metadata(
        {"updates": updates}, document_field="text", embedding_field="embedding"
    )
    assert encoded["_updates_count"] == 1
    assert encoded["updates"] == "__json__:" + json.dumps(
        updates, ensure_ascii=False, separators=(",", ":")
    )
    assert decode_metadata(encoded)["updates"] == updates


# ---------------------------------------------------------------------------
# Real writes, ordinary reads, exports and rebuilds
# ---------------------------------------------------------------------------


def _raw_row(store_name: str, record_id: str) -> dict:
    collection = chroma_service._collection(store_name)
    payload = collection.get(ids=[record_id], include=["metadatas"])
    ids = payload.get("ids") or []
    assert ids, f"record {record_id!r} vanished from durable storage"
    return payload.get("metadatas", [None])[0] or {}


def test_value_matrix_round_trips_through_real_writes_and_reads(store_name: str) -> None:
    record = _matrix_record()
    chroma_service.upsert_many(
        store_name,
        [record],
        document_field="text",
        id_field="record_id",
        embedding_field="embedding",
    )

    read = chroma_service.get_record(store_name, "r17-record")
    assert read is not None
    _assert_matrix(read)

    listed = chroma_service.get_records(store_name, limit=10, offset=0)
    assert listed["count"] == 1
    _assert_matrix(listed["records"][0])


def test_fingerprint_lives_on_the_row_never_in_projections(store_name: str) -> None:
    record = _matrix_record("r17-fingerprint")
    # The upsert job path injects the browser source fingerprint into the
    # record before the durable write; storage keeps it, projections never see it.
    record["__derridai_source_fingerprint"] = "fingerprint-abc"
    chroma_service.upsert_many(
        store_name,
        [record],
        document_field="text",
        id_field="record_id",
        embedding_field="embedding",
    )

    raw = _raw_row(store_name, "r17-fingerprint")
    assert raw.get("__derridai_source_fingerprint") == "fingerprint-abc"

    for projected in (
        chroma_service.get_record(store_name, "r17-fingerprint"),
        chroma_service.get_records(store_name, limit=10, offset=0)["records"][0],
    ):
        assert projected is not None
        assert "__derridai_source_fingerprint" not in projected

    exported = chroma_service.export_records(store_name)
    assert len(exported) == 1
    assert "__derridai_source_fingerprint" not in exported[0]

    site = chroma_service.export_site_projection(store_name, [WORK])
    assert len(site["records"]) == 1
    assert "__derridai_source_fingerprint" not in site["records"][0]["record"]


def test_patch_preserves_the_row_fingerprint_without_projecting_it(store_name: str) -> None:
    record = _matrix_record("r17-patch")
    record["__derridai_source_fingerprint"] = "fingerprint-xyz"
    chroma_service.upsert_many(
        store_name,
        [record],
        document_field="text",
        id_field="record_id",
        embedding_field="embedding",
    )

    patch = _matrix_record("r17-patch")
    patch["work"] = "R17 Edited Work"
    result = chroma_service.update_existing(
        store_name, "r17-patch", patch, document_field="text", embedding_field="embedding"
    )
    assert result["updated"] == "r17-patch"

    # The sync fingerprint is row bookkeeping: it survives the edit...
    raw = _raw_row(store_name, "r17-patch")
    assert raw.get("__derridai_source_fingerprint") == "fingerprint-xyz"
    # ...but never reaches a projected record.
    assert "__derridai_source_fingerprint" not in result["record"]
    read = chroma_service.get_record(store_name, "r17-patch")
    assert read is not None
    assert "__derridai_source_fingerprint" not in read
    assert read["work"] == "R17 Edited Work"


def test_legacy_ambiguous_row_stays_unresolved_until_rebuilt(store_name: str) -> None:
    collection = chroma_service._collection(store_name)
    # A row written by the pre-versioned encoder: a literal string stored
    # verbatim and an old structured encoding. Nulls never reached storage at
    # all (the old encoder dropped them), so nothing manufactures them now.
    collection.upsert(
        ids=["r17-legacy"],
        documents=["Legacy source text."],
        metadatas=[{
            "record_id": "r17-legacy",
            "_record_id": "r17-legacy",
            "_document_field": "text",
            "work": WORK,
            "ambiguous": "__json__:42",
            "structured": "__json__:[1, 2]",
        }],
        embeddings=[EMBEDDING],
    )

    read = chroma_service.get_record(store_name, "r17-legacy")
    assert read is not None
    # Unresolved: the stored bytes survive and no type is invented.
    assert type(read["ambiguous"]) is str
    assert read["ambiguous"] == "__json__:42"
    # The stable structured form keeps its meaning across eras.
    assert read["structured"] == [1, 2]
    # The pre-versioned encoder dropped nulls; nothing manufactures one now.
    assert "dropped_null" not in read

    # Rebuild from the canonical source bytes: the authoritative value wins.
    canonical = {
        "record_id": "r17-legacy",
        "text": "Canonical source text.",
        "work": WORK,
        "embedding": list(EMBEDDING),
        "ambiguous": 42,
        "explicit_null": None,
    }
    chroma_service.upsert_many(
        store_name,
        [canonical],
        document_field="text",
        id_field="record_id",
        embedding_field="embedding",
    )
    rebuilt = chroma_service.get_record(store_name, "r17-legacy")
    assert rebuilt is not None
    # The source corroborates the true type: the number is a number now.
    assert_stored_value(rebuilt, "ambiguous", 42)
    assert_stored_value(rebuilt, "explicit_null", None)
    # A rebuild must not manufacture values: a property carried by neither
    # the legacy row nor the canonical source stays absent. (Chroma merges
    # metadata on upsert, so previously stored keys may survive a rebuild —
    # staleness is a sync/rebuild-inventory concern, not a manufactured one.)
    assert_stored_value(rebuilt, "never_written_to_this_row", _MISSING)


def test_rebuild_does_not_expose_fingerprints_or_manufacture_values(store_name: str) -> None:
    collection = chroma_service._collection(store_name)
    collection.upsert(
        ids=["r17-rebuild"],
        documents=["Old source text."],
        metadatas=[{
            "record_id": "r17-rebuild",
            "_record_id": "r17-rebuild",
            "_document_field": "text",
            "work": WORK,
            "__derridai_source_fingerprint": "stale-fingerprint",
            "extra_field": "will not survive a rebuild from source",
        }],
        embeddings=[EMBEDDING],
    )

    canonical = {
        "record_id": "r17-rebuild",
        "text": "Canonical source text.",
        "work": WORK,
        "embedding": list(EMBEDDING),
        "nested_nulls": {"a": [None]},
    }
    chroma_service.upsert_many(
        store_name,
        [canonical],
        document_field="text",
        id_field="record_id",
        embedding_field="embedding",
    )

    read = chroma_service.get_record(store_name, "r17-rebuild")
    assert read is not None
    # The internal fingerprint never appears in a projected record, before or
    # after a rebuild.
    assert "__derridai_source_fingerprint" not in read
    assert read["nested_nulls"] == {"a": [None]}
    assert read["nested_nulls"]["a"][0] is None
    # A rebuild must not manufacture values: a property carried by neither
    # the seeded row nor the canonical source stays absent.
    assert "never_written_to_this_row" not in read

    exported = chroma_service.export_records(store_name)
    assert len(exported) == 1
    assert "__derridai_source_fingerprint" not in exported[0]