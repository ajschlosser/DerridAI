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

"""Stored edits must not bypass scholarly safeguards (R05 / T05).

Why: the administrator store routes (POST /records, PATCH /records/{id},
POST /records/bulk) historically accepted arbitrary payloads: a Record with no
text or source binding, blank text, spans pointing at a foreign document,
Boolean-valued fields sent as strings, identity patches that changed the Record
or source-document ID, forged ``initiated_by`` actors, edits with no audit
entry, and stale revisions all persisted. A derived store could then carry the
only copy of an override whose assertions and audit trail disagreed with it.

How: every case drives the installed routes through a real authenticated
session against isolated real Chroma storage (precomputed embeddings, no
model downloads). Rejections are asserted as precise errors AND as durable
state: the second reader is a direct collection read plus the query-path GET,
never only the HTTP response, so a rejection that silently half-wrote would
fail here.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "api") not in sys.path:
    sys.path.insert(0, str(ROOT / "api"))

from app import main  # noqa: E402
from app.auth import SESSION_COOKIE, auth_store  # noqa: E402
from app.chroma_codecs import decode_metadata  # noqa: E402
from app.field_assertions import field_identity  # noqa: E402
from app.services import store as chroma_service  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

pytestmark = pytest.mark.integration

ADMIN_COOKIE = "r05-write-admin-cookie"
RESEARCHER_COOKIE = "r05-write-researcher-cookie"
ADMIN_USERNAME = "r05-admin"
RESEARCHER_USERNAME = "r05-researcher"

SESSION_USERS = {
    ADMIN_COOKIE: SimpleNamespace(id=901, username=ADMIN_USERNAME, role="admin", active=True),
    RESEARCHER_COOKIE: SimpleNamespace(id=902, username=RESEARCHER_USERNAME, role="researcher", active=True),
}

EMBEDDING = [0.25, 0.25, 0.25, 0.25]
DOCUMENT_ID = "doc-r05-source"


def _session_client(cookie: str | None) -> TestClient:
    client = TestClient(main.app)
    if cookie:
        client.cookies.set(SESSION_COOKIE, cookie)
    return client


@pytest.fixture()
def admin_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An administrator session on the installed application."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client(ADMIN_COOKIE)


@pytest.fixture()
def researcher_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A non-administrator session on the installed application."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client(RESEARCHER_COOKIE)


@pytest.fixture()
def anonymous_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """An unauthenticated session on the installed application."""
    monkeypatch.setattr(
        auth_store, "user_for_session", lambda token: SESSION_USERS.get(token or "")
    )
    return _session_client(None)


def _unique_store_name(node_name: str, *, primary: bool = False) -> str:
    digest = hashlib.sha1(node_name.encode("utf-8")).hexdigest()[:12]
    stem = f"r05-{'primary-' if primary else ''}write-{digest}"
    return stem


@pytest.fixture()
def store_name(admin_client: TestClient, request: pytest.FixtureRequest):
    """A real isolated collection, created and removed through the installed routes.

    Precomputed embeddings keep the suite free of model downloads: every
    record carries its own vector, which the write path validates and stores.
    """
    name = _unique_store_name(request.node.name)
    created = admin_client.post(
        "/api/stores",
        json={
            "name": name,
            "description": "R05 store write-contract validation.",
            "embedding_provider": "precomputed",
            "embedding_dimension": 4,
        },
    )
    assert created.status_code == 200, created.text
    yield name
    admin_client.delete(f"/api/stores/{name}", params={"force": "true"})


@pytest.fixture()
def mirrored_store_name(admin_client: TestClient, request: pytest.FixtureRequest):
    """A primary collection with derived language children, for mirror checks."""
    name = _unique_store_name(request.node.name, primary=True)
    created = admin_client.post(
        "/api/stores",
        json={
            "name": name,
            "description": "R05 mirror validation.",
            "embedding_provider": "precomputed",
            "embedding_dimension": 4,
        },
    )
    assert created.status_code == 200, created.text
    derived = admin_client.post(
        f"/api/stores/{name}/derive-languages",
        json={"overwrite": True},
    )
    assert derived.status_code == 200, derived.text
    yield name
    for child in (f"{name}_en", f"{name}_fr"):
        admin_client.delete(f"/api/stores/{child}", params={"force": "true"})
    admin_client.delete(f"/api/stores/{name}", params={"force": "true"})


def make_record(record_id: str = "r05-record-1", **overrides: object) -> dict:
    """A complete, valid Record under the cELF core contract."""
    record: dict[str, object] = {
        "record_id": record_id,
        "source_document_id": DOCUMENT_ID,
        "text": "Différance escapes every attempted determination of the text.",
        "source_spans": [
            {
                "source_document_id": DOCUMENT_ID,
                "source_unit_id": "block-0001",
                "block_id": "block-0001",
                "page": 1,
            }
        ],
        "needs_review": False,
        "embedding": list(EMBEDDING),
    }
    record.update(overrides)
    return record


def create_record(client: TestClient, store_name: str, record: dict) -> object:
    return client.post(f"/api/stores/{store_name}/records", json={"record": record})


def patch_record(
    client: TestClient,
    store_name: str,
    record_id: str,
    changes: dict,
    **extra: object,
) -> object:
    body = {"changes": changes, **extra}
    return client.patch(f"/api/stores/{store_name}/records/{record_id}", json=body)


def read_row(store_name: str, record_id: str) -> dict | None:
    """Second reader: the raw durable row, independent of any HTTP response."""
    collection = chroma_service._collection(store_name)
    payload = collection.get(ids=[record_id], include=["documents", "metadatas"])
    ids = payload.get("ids") or []
    if not ids:
        return None
    metadata = decode_metadata(payload.get("metadatas", [None])[0] or {})
    return {
        "document": (payload.get("documents") or [""])[0],
        "metadata": metadata,
    }


def read_record(client: TestClient, store_name: str, record_id: str) -> dict:
    """The query-path read an administrator sees, including audit history."""
    response = client.get(
        f"/api/stores/{store_name}/records/{record_id}",
        params={"include_updates": "true"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def stored_updates(store_name: str, record_id: str) -> list:
    row = read_row(store_name, record_id)
    assert row is not None, f"record {record_id!r} vanished from durable storage"
    updates = row["metadata"].get("updates")
    return updates if isinstance(updates, list) else []


# ---------------------------------------------------------------------------
# Create (POST /api/stores/{store}/records)
# ---------------------------------------------------------------------------


def test_create_with_id_only_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """A Record with only an ID must not reach storage (CORE-ID-003)."""
    response = create_record(admin_client, store_name, {"record_id": "r05-id-only", "embedding": list(EMBEDDING)})
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "source_document_id" in detail
    assert "text" in detail
    assert "source_spans" in detail
    assert read_row(store_name, "r05-id-only") is None


def test_create_with_blank_text_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """Blank text is not Record content and must be refused before any write."""
    response = create_record(admin_client, store_name, make_record(text="   \n  "))
    assert response.status_code == 400, response.text
    assert "text" in response.json()["detail"]
    assert read_row(store_name, "r05-record-1") is None


def test_create_without_source_spans_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """A Record without SourceSpans has no source binding (CORE-ID-003)."""
    response = create_record(
        admin_client, store_name, make_record(source_spans=[])
    )
    assert response.status_code == 400, response.text
    assert "source_spans" in response.json()["detail"]
    assert read_row(store_name, "r05-record-1") is None


def test_create_with_foreign_document_span_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """Every span must identify the Record's own SourceDocument (CORE-ID-004)."""
    foreign_span = {
        "source_document_id": "doc-somebody-else",
        "source_unit_id": "block-0001",
        "block_id": "block-0001",
    }
    response = create_record(admin_client, store_name, make_record(source_spans=[foreign_span]))
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "source_spans[0]" in detail
    assert "source_document_id" in detail
    assert read_row(store_name, "r05-record-1") is None


def test_create_with_invalid_region_type_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """A controlled field outside its vocabulary is refused, without echoing content."""
    marker = "SECRET-MARKER-NOT-A-REGION"
    response = create_record(admin_client, store_name, make_record(region_type=marker))
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "region_type" in detail
    # The rejection names the field and the vocabulary; it never echoes the value.
    assert marker not in detail
    assert read_row(store_name, "r05-record-1") is None


def test_create_with_boolean_string_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """A string is not a Boolean: needs_review must carry a real boolean."""
    response = create_record(admin_client, store_name, make_record(needs_review="false"))
    assert response.status_code == 400, response.text
    assert "needs_review" in response.json()["detail"]
    assert read_row(store_name, "r05-record-1") is None


def test_create_rejects_client_injected_assertion_state(admin_client: TestClient, store_name: str) -> None:
    """Assertion state is server-derived; a payload may not inject it directly."""
    stance_field_id = field_identity("stance")
    response = create_record(
        admin_client,
        store_name,
        make_record(
            field_assertions={stance_field_id: [{"assertion_id": "forged", "field_id": stance_field_id}]},
        ),
    )
    assert response.status_code == 400, response.text
    assert "field_assertions" in response.json()["detail"]
    assert read_row(store_name, "r05-record-1") is None


def test_create_rejects_internal_storage_keys(admin_client: TestClient, store_name: str) -> None:
    """Underscore-prefixed keys are internal storage bookkeeping, not Record content."""
    response = create_record(admin_client, store_name, make_record(_updates_count=99))
    assert response.status_code == 400, response.text
    assert "_updates_count" in response.json()["detail"]
    assert read_row(store_name, "r05-record-1") is None


def test_create_valid_record_succeeds(admin_client: TestClient, store_name: str) -> None:
    """The happy path still works: a complete Record is stored and readable."""
    response = create_record(admin_client, store_name, make_record())
    assert response.status_code == 200, response.text
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert row["document"] == make_record()["text"]
    assert row["metadata"]["source_document_id"] == DOCUMENT_ID


# ---------------------------------------------------------------------------
# Patch (PATCH /api/stores/{store}/records/{chroma_id})
# ---------------------------------------------------------------------------


def _seed_via_create(admin_client: TestClient, store_name: str, **overrides: object) -> None:
    response = create_record(admin_client, store_name, make_record(**overrides))
    assert response.status_code == 200, response.text


def test_patch_changing_record_id_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """Identity patches are refused before mutation: the Record ID is immutable."""
    _seed_via_create(admin_client, store_name)
    response = patch_record(admin_client, store_name, "r05-record-1", {"record_id": "r05-impostor"})
    assert response.status_code == 400, response.text
    assert "record_id" in response.json()["detail"]
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert row["metadata"]["record_id"] == "r05-record-1"
    assert read_row(store_name, "r05-impostor") is None


def test_patch_changing_source_document_id_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """Rebinding a Record to another SourceDocument is not an edit (CORE-ID-001)."""
    _seed_via_create(admin_client, store_name)
    response = patch_record(
        admin_client, store_name, "r05-record-1", {"source_document_id": "doc-somebody-else"}
    )
    assert response.status_code == 400, response.text
    assert "source_document_id" in response.json()["detail"]
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert row["metadata"]["source_document_id"] == DOCUMENT_ID


def test_patch_rejects_source_provenance_and_management_keys(admin_client: TestClient, store_name: str) -> None:
    """Source provenance, audit history, and assertion state are server-managed."""
    _seed_via_create(admin_client, store_name)
    for changes in (
        {"source_spans": []},
        {"source_unit_ids": ["block-0009"]},
        {"updates": [{"field_name": "speaker"}]},
        {"field_assertions": {}},
        {"_updates_count": 3},
    ):
        response = patch_record(admin_client, store_name, "r05-record-1", changes)
        assert response.status_code == 400, (changes, response.text)
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert stored_updates(store_name, "r05-record-1") == []


def test_patch_with_forged_actor_is_rejected(admin_client: TestClient, store_name: str) -> None:
    """An audit entry attributing the edit to another user is refused outright."""
    _seed_via_create(admin_client, store_name)
    response = patch_record(
        admin_client,
        store_name,
        "r05-record-1",
        {"speaker": "Derrida"},
        audit_entries=[
            {
                "field_name": "speaker",
                "old_value": None,
                "new_value": "Derrida",
                "timestamp": "2027-01-01T00:00:00+00:00",
                "source": "manual",
                "initiated_by": "somebody-else",
            }
        ],
    )
    assert response.status_code == 400, response.text
    assert "initiated_by" in response.json()["detail"]
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert "speaker" not in row["metadata"]
    assert stored_updates(store_name, "r05-record-1") == []


def test_patch_without_audit_entries_gets_server_generated_entry(admin_client: TestClient, store_name: str) -> None:
    """An edit with no client audit entry still produces a server-generated delta.

    The generated entry carries the pre-edit value, so the original state
    stays reconstructable (CORE-007) even though the client supplied nothing.
    """
    _seed_via_create(admin_client, store_name, speaker="Hegel")
    response = patch_record(
        admin_client, store_name, "r05-record-1", {"speaker": "Derrida"}
    )
    assert response.status_code == 200, response.text
    updates = stored_updates(store_name, "r05-record-1")
    assert len(updates) == 1
    entry = updates[0]
    assert entry["field_name"] == "speaker"
    assert entry["old_value"] == "Hegel"
    assert entry["new_value"] == "Derrida"
    assert entry["initiated_by"] == ADMIN_USERNAME
    assert entry["timestamp"]


def test_patch_missing_initiated_by_is_stamped(admin_client: TestClient, store_name: str) -> None:
    """A client entry without an actor is stamped with the authenticated admin."""
    _seed_via_create(admin_client, store_name)
    response = patch_record(
        admin_client,
        store_name,
        "r05-record-1",
        {"speaker": "Derrida"},
        audit_entries=[
            {
                "field_name": "speaker",
                "old_value": None,
                "new_value": "Derrida",
                "timestamp": "2027-01-01T00:00:00+00:00",
                "source": "manual",
            }
        ],
    )
    assert response.status_code == 200, response.text
    updates = stored_updates(store_name, "r05-record-1")
    assert len(updates) == 1
    assert updates[0]["initiated_by"] == ADMIN_USERNAME


def test_patch_matching_audit_entry_actor_is_accepted(admin_client: TestClient, store_name: str) -> None:
    """The browser's normal flow (actor equals the admin) keeps working."""
    _seed_via_create(admin_client, store_name)
    response = patch_record(
        admin_client,
        store_name,
        "r05-record-1",
        {"speaker": "Derrida"},
        audit_entries=[
            {
                "field_name": "speaker",
                "old_value": None,
                "new_value": "Derrida",
                "timestamp": "2027-01-01T00:00:00+00:00",
                "source": "chroma_manual",
                "batch_id": "batch-r05-1",
                "initiated_by": ADMIN_USERNAME,
            }
        ],
    )
    assert response.status_code == 200, response.text
    updates = stored_updates(store_name, "r05-record-1")
    assert len(updates) == 1
    assert updates[0]["initiated_by"] == ADMIN_USERNAME
    assert updates[0]["batch_id"] == "batch-r05-1"


def test_patch_valid_edit_preserves_identity_and_content(admin_client: TestClient, store_name: str) -> None:
    """A legitimate edit changes only what it names and keeps identity intact."""
    _seed_via_create(admin_client, store_name)
    original = read_record(admin_client, store_name, "r05-record-1")
    response = patch_record(
        admin_client, store_name, "r05-record-1", {"speaker": "Derrida"}
    )
    assert response.status_code == 200, response.text
    updated = read_record(admin_client, store_name, "r05-record-1")
    assert updated["speaker"] == "Derrida"
    assert updated["record_id"] == original["record_id"]
    assert updated["source_document_id"] == original["source_document_id"]
    assert updated["text"] == original["text"]


@pytest.mark.parametrize(
    "changes",
    [
        {"region_type": "not-a-region"},
        {"discourse_role": "not-a-role"},
        {"stance": "not-a-stance"},
        {"needs_review": "true"},
        {"page_start": "twelve"},
    ],
)
def test_patch_resulting_record_is_validated(
    admin_client: TestClient, store_name: str, changes: dict
) -> None:
    """The merged Record must satisfy the contract, not only the patch shape."""
    _seed_via_create(admin_client, store_name)
    before = read_row(store_name, "r05-record-1")
    assert before is not None
    response = patch_record(admin_client, store_name, "r05-record-1", changes)
    assert response.status_code == 400, (changes, response.text)
    after = read_row(store_name, "r05-record-1")
    assert after is not None
    # The rejection left the durable row exactly as it was.
    assert after["metadata"] == before["metadata"]
    assert after["document"] == before["document"]


def test_patch_stale_revision_conflicts(admin_client: TestClient, store_name: str) -> None:
    """An edit naming a revision that no longer matches is a 409 conflict."""
    _seed_via_create(admin_client, store_name, record_revision=2)
    stale = patch_record(
        admin_client, store_name, "r05-record-1", {"speaker": "Derrida"},
        expected_record_revision=1,
    )
    assert stale.status_code == 409, stale.text
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert "speaker" not in row["metadata"]
    current = patch_record(
        admin_client, store_name, "r05-record-1", {"speaker": "Derrida"},
        expected_record_revision=2,
    )
    assert current.status_code == 200, current.text


def test_patch_advances_revision_so_stale_edits_conflict(admin_client: TestClient, store_name: str) -> None:
    """After one edit, the pre-edit revision expectation must no longer match."""
    _seed_via_create(admin_client, store_name, record_revision=1)
    first = patch_record(admin_client, store_name, "r05-record-1", {"speaker": "Derrida"})
    assert first.status_code == 200, first.text
    second = patch_record(
        admin_client, store_name, "r05-record-1", {"speaker": "Hegel"},
        expected_record_revision=1,
    )
    assert second.status_code == 409, second.text


def test_patch_of_identical_content_is_a_true_no_op(admin_client: TestClient, store_name: str) -> None:
    """Re-applying unchanged values must not mint a phantom revision (R03)."""
    _seed_via_create(admin_client, store_name, record_revision=3, speaker="Derrida")
    response = patch_record(admin_client, store_name, "r05-record-1", {"speaker": "Derrida"})
    assert response.status_code == 200, response.text
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert row["metadata"]["record_revision"] == 3


def test_patch_selected_assertion_stays_consistent(admin_client: TestClient, store_name: str) -> None:
    """Editing a field must move its selected assertion with it (no silent divergence).

    The audit demo: the stored stance changed to a new value while the selected
    assertion still said the old one. After the fix, the edit supersedes the
    selected assertion and the projected Record agrees with it.

    The D08 boundary (owner ruling): the assertion records the decision ROLE,
    never the editing administrator's identity — assertion containers are
    declared provenance that publications carry through — while the identity
    stays in the audit trail, an internal store.
    """
    stance_field_id = field_identity("stance")
    seeded = make_record(
        stance="affirm",
        updates=[],
        field_assertions={
            stance_field_id: [
                {
                    "assertion_id": "assertion-r05-stance-seed",
                    "record_id": "r05-record-1",
                    "field_id": stance_field_id,
                    "field_name": "stance",
                    "value": "affirm",
                    "derivation_method": "model",
                    "evaluation_status": "value_supported",
                    "authority_status": "unreviewed",
                    "value_status": "present",
                    "method": "llm",
                    "confidence": 0.9,
                }
            ]
        },
        current_field_assertions={stance_field_id: "assertion-r05-stance-seed"},
    )
    # Seed through the durable write path directly: the seeded record carries
    # assertion state that the hardened create route would refuse to accept.
    chroma_service.upsert_many(
        store_name,
        [seeded],
        document_field="text",
        id_field="record_id",
        embedding_field="embedding",
    )
    response = patch_record(
        admin_client, store_name, "r05-record-1", {"stance": "reject"}
    )
    assert response.status_code == 200, response.text
    record = read_record(admin_client, store_name, "r05-record-1")
    assert record["stance"] == "reject"
    from app.field_assertions import HUMAN_ACTOR_TYPE, current_assertion_by_name

    current = current_assertion_by_name(record, "stance")
    assert current is not None
    assert current.value == "reject"
    assert current.derivation_method == "human"
    assert current.authority_status == "human_override"
    # D08: role type on the assertion, identity only in the internal audit trail.
    assert current.actor == HUMAN_ACTOR_TYPE
    assert current.supersedes_assertion_id == "assertion-r05-stance-seed"
    audit = stored_updates(store_name, "r05-record-1")
    assert any(entry.get("initiated_by") == ADMIN_USERNAME for entry in audit)


def test_patch_envelope_rejects_malformed_audit_entries(admin_client: TestClient, store_name: str) -> None:
    """The typed audit-entry envelope refuses malformed or unknown entry shapes."""
    _seed_via_create(admin_client, store_name)
    response = patch_record(
        admin_client, store_name, "r05-record-1", {"speaker": "Derrida"},
        audit_entries=[{"no_field_name": True, "surprise": 1}],
    )
    assert response.status_code == 422, response.text
    row = read_row(store_name, "r05-record-1")
    assert row is not None
    assert "speaker" not in row["metadata"]


# ---------------------------------------------------------------------------
# Bulk (POST /api/stores/{store}/records/bulk)
# ---------------------------------------------------------------------------


def test_bulk_rejects_whole_batch_when_one_item_is_invalid(admin_client: TestClient, store_name: str) -> None:
    """Bulk is all-or-nothing: one invalid item refuses every item in the batch."""
    response = admin_client.post(
        f"/api/stores/{store_name}/records/bulk",
        json={
            "items": [
                {"record": make_record("r05-bulk-good")},
                {"record": {"record_id": "r05-bulk-id-only", "embedding": list(EMBEDDING)}},
            ]
        },
    )
    assert response.status_code == 400, response.text
    assert read_row(store_name, "r05-bulk-good") is None
    assert read_row(store_name, "r05-bulk-id-only") is None


def test_bulk_rejects_forged_actor(admin_client: TestClient, store_name: str) -> None:
    """A bulk audit entry attributing the edit to another user refuses the batch."""
    response = admin_client.post(
        f"/api/stores/{store_name}/records/bulk",
        json={
            "items": [
                {
                    "record": make_record("r05-bulk-actor"),
                    "audit_entries": [
                        {
                            "field_name": "speaker",
                            "old_value": None,
                            "new_value": "Derrida",
                            "timestamp": "2027-01-01T00:00:00+00:00",
                            "source": "manual",
                            "initiated_by": "somebody-else",
                        }
                    ],
                }
            ]
        },
    )
    assert response.status_code == 400, response.text
    assert "initiated_by" in response.json()["detail"]
    assert read_row(store_name, "r05-bulk-actor") is None


def test_bulk_valid_items_succeed(admin_client: TestClient, store_name: str) -> None:
    """Two complete Records in one batch are stored together."""
    response = admin_client.post(
        f"/api/stores/{store_name}/records/bulk",
        json={
            "items": [
                {"record": make_record("r05-bulk-a")},
                {"record": make_record("r05-bulk-b", text="A second complete Record.")},
            ]
        },
    )
    assert response.status_code == 200, response.text
    assert read_row(store_name, "r05-bulk-a") is not None
    assert read_row(store_name, "r05-bulk-b") is not None


def test_bulk_replace_updates_still_enforce_actor_integrity(admin_client: TestClient, store_name: str) -> None:
    """An explicit history replacement carries the same actor-integrity contract."""
    forged = admin_client.post(
        f"/api/stores/{store_name}/records/bulk",
        json={
            "items": [
                {
                    "record": make_record("r05-bulk-replace"),
                    "replace_updates": [
                        {
                            "field_name": "speaker",
                            "old_value": None,
                            "new_value": "Derrida",
                            "timestamp": "2027-01-01T00:00:00+00:00",
                            "source": "manual",
                            "initiated_by": "somebody-else",
                        }
                    ],
                }
            ]
        },
    )
    assert forged.status_code == 400, forged.text
    assert "initiated_by" in forged.json()["detail"]
    assert read_row(store_name, "r05-bulk-replace") is None

    accepted = admin_client.post(
        f"/api/stores/{store_name}/records/bulk",
        json={
            "items": [
                {
                    "record": make_record("r05-bulk-replace"),
                    "replace_updates": [
                        {
                            "field_name": "speaker",
                            "old_value": None,
                            "new_value": "Derrida",
                            "timestamp": "2027-01-01T00:00:00+00:00",
                            "source": "manual",
                        }
                    ],
                }
            ]
        },
    )
    assert accepted.status_code == 200, accepted.text
    updates = stored_updates(store_name, "r05-bulk-replace")
    assert len(updates) == 1
    assert updates[0]["initiated_by"] == ADMIN_USERNAME


def test_create_discards_submitted_audit_history(admin_client: TestClient, store_name: str) -> None:
    """A payload's ``updates`` list never reaches storage; history is server-managed."""
    response = create_record(
        admin_client,
        store_name,
        make_record(
            updates=[
                {
                    "field_name": "speaker",
                    "old_value": None,
                    "new_value": "Someone else",
                    "timestamp": "2020-01-01T00:00:00+00:00",
                    "source": "manual",
                    "initiated_by": "somebody-else",
                }
            ]
        ),
    )
    assert response.status_code == 200, response.text
    assert stored_updates(store_name, "r05-record-1") == []


def test_patch_missing_record_is_not_found(admin_client: TestClient, store_name: str) -> None:
    """Patching an absent Record stays a 404, not a validation or server error."""
    response = patch_record(admin_client, store_name, "r05-absent", {"speaker": "Derrida"})
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# Access boundary and mirrors
# ---------------------------------------------------------------------------


def test_non_admin_and_anonymous_callers_are_denied(
    researcher_client: TestClient,
    anonymous_client: TestClient,
    store_name: str,
) -> None:
    """The existing auth boundary still denies non-admins and anonymous callers.

    An authenticated non-admin is refused with 403; an anonymous caller is not
    authenticated at all, so the boundary answers 401. Neither may write.
    """
    record = make_record("r05-denied")
    for client, expected_status in ((researcher_client, 403), (anonymous_client, 401)):
        created = create_record(client, store_name, record)
        assert created.status_code == expected_status, created.text
        patched = client.patch(
            f"/api/stores/{store_name}/records/r05-record-1",
            json={"changes": {"speaker": "Derrida"}},
        )
        assert patched.status_code == expected_status, patched.text
        bulk = client.post(
            f"/api/stores/{store_name}/records/bulk",
            json={"items": [{"record": record}]},
        )
        assert bulk.status_code == expected_status, bulk.text
    assert read_row(store_name, "r05-denied") is None


def test_rejected_patch_leaves_language_mirror_untouched(
    admin_client: TestClient, mirrored_store_name: str
) -> None:
    """A rejected edit must not touch the primary store or its language children."""
    _seed_via_create(
        admin_client, mirrored_store_name, document_language="en", speaker="Hegel"
    )
    child_id_row = read_row(f"{mirrored_store_name}_en", "r05-record-1")
    assert child_id_row is not None, "the valid seed record should be mirrored"
    child_document_before = child_id_row["document"]

    response = patch_record(
        admin_client, mirrored_store_name, "r05-record-1", {"text": "   "}
    )
    assert response.status_code == 400, response.text

    row = read_row(mirrored_store_name, "r05-record-1")
    assert row is not None
    assert "   " not in row["document"]
    assert row["metadata"].get("speaker") == "Hegel"
    assert stored_updates(mirrored_store_name, "r05-record-1") == []
    child_row = read_row(f"{mirrored_store_name}_en", "r05-record-1")
    assert child_row is not None
    assert child_row["document"] == child_document_before