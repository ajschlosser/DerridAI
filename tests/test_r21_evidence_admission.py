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

"""Evidence admission: one resolution policy, every requested pin dispositioned.

Why (cELF remediation R21; audit Q16, C16, C28, F06): a workspace Record
passed sufficiency without a source, spans or revision; selecting one
available and one missing Record returned only the available pin; and a
mismatched span from a second document was saved under the first document's
identity — the binding writer copied the parent source instead of rejecting
the conflict. The recovery gate required source identity, but the selection
and binding paths did not apply the equivalent resolution.

How (T21): the binding is held fixed and supplied with no document, D and D2
— only a unique authorized match may validate. A mixed selection request
reports the exact missing pin without leaking inaccessible data. Orphan
records, conflicting spans, permitted unambiguous inheritance and valid
sources are compared. Direct spans without a Record are refused explicitly;
cross-document spans are rejected, not relabelled; a later Record link leaves
authority unchanged. The recovery path enforces the same source-identity
policy, and the backward trace stays owner-scoped (D13).
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

sys.modules.setdefault("chromadb", types.SimpleNamespace())
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "api") not in sys.path:
    sys.path.insert(0, str(ROOT / "api"))

import app.provenance_memory as memory_module
import pytest
from app.celf_queries import records as record_queries
from app.celf_queries.access import AccessContext
from app.jobs.job_rag import RAGJobManager
from app.models import RAGEvidenceSelection, RAGRunRequest
from app.pipelines.evidence_recovery import (
    MISSING_SOURCE_DOCUMENT,
    execute_evidence_recovery,
)
from app.provenance_memory import (
    SOURCE_ADVISORY,
    SOURCE_MISSING_IDENTITY,
    SOURCE_RESOLVED,
    SupportBinding,
    resolve_evidence_source,
    resolve_support_binding,
)
from app.rag import _selected_evidence_candidates


@pytest.fixture()
def captured_bindings(monkeypatch):
    """Capture persisted binding payloads instead of touching the store."""
    captured: list[dict] = []
    monkeypatch.setattr(memory_module.system_store, "put_generated_claim", lambda payload: None)
    monkeypatch.setattr(
        memory_module.system_store, "put_claim_support_binding",
        lambda payload: captured.append(payload),
    )
    return captured


def _record(**overrides: Any) -> dict:
    record: dict = {
        "record_id": "r1",
        "record_revision": 7,
        "text": "The cited passage.",
        "source_document_id": "doc-a",
        "source_spans": [{"source_document_id": "doc-a", "source_unit_id": "u1"}],
    }
    record.update(overrides)
    return record


def _write(result: dict) -> dict:
    """Run the real claim-binding writer over a generation result."""
    return RAGJobManager._persist_response_provenance(
        result, run_id="run-1", response_record_id="resp-1", owner="owner-1",
    )


# --- The single source-resolution policy ----------------------------------------


def test_source_resolution_policy_outcomes() -> None:
    """One policy governs every admission path: resolved, advisory, or refused."""
    resolved = resolve_evidence_source(_record())
    assert resolved["status"] == SOURCE_RESOLVED
    assert resolved["record_id"] == "r1"
    assert resolved["source_document_id"] == "doc-a"
    assert resolved["record_revision"] == 7

    # A Record that declares only its source asset still resolves to one document.
    asset_record = _record()
    asset_record.pop("source_document_id")
    asset_record["source_asset_id"] = "asset-9"
    assert resolve_evidence_source(asset_record)["source_document_id"] == "asset-9"

    # No source document: the material stays clearly advisory, never sourced.
    unsourced = _record()
    unsourced.pop("source_document_id")
    assert resolve_evidence_source(unsourced)["status"] == SOURCE_ADVISORY

    # No Record identity: direct spans without a Record are refused explicitly.
    assert resolve_evidence_source({"text": "span", "source_spans": [{"source_unit_id": "u1"}]})[
        "status"
    ] == SOURCE_MISSING_IDENTITY

    # An absent revision stays absent; it is never substituted with 1.
    assert resolve_evidence_source(_record(record_revision=None))["record_revision"] is None


# --- T21: hold the binding fixed — no document, D and D2 -------------------------


def _fixed_binding(source_document_id: str | None) -> SupportBinding:
    return SupportBinding(
        claim_id="claim-1", owner="owner-1", record_id="r1",
        record_revision=1, source_document_id=source_document_id, relation="supports",
    )


def test_only_a_unique_authorized_match_validates() -> None:
    """S03/T21: the fixed binding is supplied with no document, D and D2 in turn.

    An identified binding validates only against its own document. An
    unidentified binding has no unique authorized match at all — matching
    everything is not a unique match — so it stays unresolved against every
    candidate instead of validating against the first one supplied.
    """
    orphan = {"record_id": "r1", "record_revision": 1, "text": "Passage."}
    identified_d = {**orphan, "source_document_id": "D",
                    "source_spans": [{"source_document_id": "D", "source_unit_id": "U"}]}
    identified_d2 = {**identified_d, "source_document_id": "D2",
                     "source_spans": [{"source_document_id": "D2", "source_unit_id": "U"}]}

    scoped = _fixed_binding("D")
    assert resolve_support_binding(scoped, lambda _requested: orphan).validation_status == "stale"
    assert resolve_support_binding(scoped, lambda _requested: identified_d).validation_status == "validated"
    assert resolve_support_binding(scoped, lambda _requested: identified_d2).validation_status == "stale"

    unscoped = _fixed_binding(None)
    for candidate in (orphan, identified_d, identified_d2):
        assert resolve_support_binding(unscoped, lambda _requested, c=candidate: c).validation_status == "unresolved"


# --- Writer: span provenance is preserved, never copied over ---------------------


def test_orphan_record_binding_is_advisory_never_sourced(captured_bindings: list[dict]) -> None:
    """A Record without a source document binds as clearly advisory material."""
    orphan = _record()
    orphan.pop("source_document_id")
    orphan["source_spans"] = []
    outcome = _write({
        "raw_answer": "The claim is supported [E0].",
        "evidence": [{"evidence_id": "E0", "record": orphan}],
    })
    assert len(outcome["support_bindings"]) == 1
    binding = outcome["support_bindings"][0]
    assert binding["source_document_id"] is None
    disposition = outcome["pin_dispositions"][0]
    assert disposition["status"] == "bound"
    assert disposition["advisory"] is True
    assert disposition["reason"] == "missing_source_document"
    # Advisory material never validates as sourced support.
    resolved = resolve_support_binding(
        SupportBinding.model_validate(binding), lambda _requested: orphan
    )
    assert resolved.validation_status == "unresolved"


def test_conflicting_span_is_refused_not_relabeled(captured_bindings: list[dict]) -> None:
    """C28/T21: a span from another document is never saved under the parent ID."""
    conflicting = _record(
        source_spans=[
            {"source_document_id": "doc-a", "source_unit_id": "u1"},
            {"source_document_id": "d2", "source_unit_id": "u2"},
        ],
    )
    outcome = _write({
        "raw_answer": "The claim is supported [E0].",
        "evidence": [{"evidence_id": "E0", "record": conflicting}],
    })
    # No binding is persisted under a false identity.
    assert outcome["support_bindings"] == []
    disposition = outcome["pin_dispositions"][0]
    assert disposition["status"] == "conflict"
    assert disposition["reason"] == "cross_document_span"
    # The conflicting span's own provenance is preserved in the report.
    assert disposition["conflicting_source_document_ids"] == ["d2"]
    assert disposition["source_document_id"] == "doc-a"


def test_unambiguous_span_inheritance_is_permitted(captured_bindings: list[dict]) -> None:
    """A span without its own document inherits the Record's document unambiguously."""
    inheriting = _record(
        source_spans=[{"source_unit_id": "u1"}, {"source_document_id": "doc-a", "source_unit_id": "u2"}],
    )
    outcome = _write({
        "raw_answer": "The claim is supported [E0].",
        "evidence": [{"evidence_id": "E0", "record": inheriting}],
    })
    binding = outcome["support_bindings"][0]
    documents = {span["source_document_id"] for span in binding["source_spans"]}
    assert documents == {"doc-a"}
    assert outcome["pin_dispositions"][0]["status"] == "bound"

    # A Record with no document at all: the span keeps its own identity and
    # the binding stays advisory (no parent exists to inherit from).
    orphan = _record()
    orphan.pop("source_document_id")
    orphan["source_spans"] = [{"source_document_id": "doc-x", "source_unit_id": "u9"}]
    outcome_two = _write({
        "raw_answer": "The claim is supported [E1].",
        "evidence": [{"evidence_id": "E1", "record": orphan}],
    })
    span_document = outcome_two["support_bindings"][0]["source_spans"][0]["source_document_id"]
    assert span_document == "doc-x"
    assert outcome_two["pin_dispositions"][0]["advisory"] is True


def test_direct_span_without_record_is_refused_explicitly(captured_bindings: list[dict]) -> None:
    """T21: direct spans without a Record are unsupported and refused explicitly."""
    outcome = _write({
        "raw_answer": "The claim is supported [E0] and [E1].",
        "evidence": [
            # A direct span carrying no Record identity at all.
            {"evidence_id": "E0", "record": {"text": "span text", "source_spans": [{"source_unit_id": "u1"}]}},
            # A cited marker with no evidence item behind it.
        ],
    })
    assert outcome["support_bindings"] == []
    dispositions = {item["evidence_id"]: item for item in outcome["pin_dispositions"]}
    assert dispositions["E0"]["status"] == "unresolved"
    assert dispositions["E0"]["reason"] == "record_identity_required"
    # A marker whose evidence item is missing is reported exactly, not dropped.
    outcome_two = _write({
        "raw_answer": "The claim is supported [E7].",
        "evidence": [],
    })
    assert outcome_two["pin_dispositions"][0]["reason"] == "not_in_evidence"


def test_absent_revision_stays_advisory(captured_bindings: list[dict]) -> None:
    """T21: a Record without a revision binds without one and stays advisory."""
    unversioned = _record(record_revision=None)
    outcome = _write({
        "raw_answer": "The claim is supported [E0].",
        "evidence": [{"evidence_id": "E0", "record": unversioned}],
    })
    binding = outcome["support_bindings"][0]
    assert binding["record_revision"] is None
    disposition = outcome["pin_dispositions"][0]
    assert disposition["advisory"] is True
    assert disposition["reason"] == "absent_record_revision"
    resolved = resolve_support_binding(
        SupportBinding.model_validate(binding), lambda _requested: unversioned
    )
    assert resolved.validation_status == "unresolved"


# --- Mixed requests: the exact missing pin, nothing else --------------------------


class _FakeStore:
    def __init__(self, records: dict[tuple[str, str], dict]) -> None:
        self._records = records

    def get_record(self, collection: str, chroma_id: str) -> dict | None:
        return self._records.get((collection, chroma_id))


def _selection_request(*selections: dict) -> RAGRunRequest:
    return RAGRunRequest(
        prompt="What does the passage say?",
        selected_evidence=[RAGEvidenceSelection.model_validate(item) for item in selections],
    )


def test_mixed_request_reports_the_exact_missing_pin_without_leaking() -> None:
    """T21/D12: one available and one missing pin — both dispositions, no leak.

    The report names exactly the pin that failed (the caller's own collection
    and id) and carries nothing else: no record content, no text, no data
    belonging to another scope.
    """
    store = _FakeStore({
        ("corpus", "c1"): _record(record_id="r1", source_document_id="doc-a"),
    })
    request = _selection_request(
        {"collection": "corpus", "chroma_id": "c1"},
        {"collection": "corpus", "chroma_id": "absent-id"},
        {"record": {"text": "Workspace material without identity."}},
        {"record": {"record_id": "w1", "text": "Workspace material.", "source_document_id": "doc-w"}},
    )
    candidates, dispositions = _selected_evidence_candidates(request, store)
    assert [item["record"]["record_id"] for item in candidates] == ["r1", "w1"]
    by_status = [(item["status"], item.get("reason")) for item in dispositions]
    assert by_status == [
        ("bound", None),
        ("unresolved", "record_not_found"),
        ("unresolved", "record_identity_required"),
        ("bound", None),
    ]
    missing = dispositions[1]
    # The exact missing pin is the requester's own identifier — nothing more.
    assert missing["pin"] == {"collection": "corpus", "chroma_id": "absent-id"}
    assert set(missing) == {"pin", "status", "reason", "advisory", "record_id", "record_revision", "source_document_id"}
    assert missing["record_id"] is None
    # A duplicate selection is reported as such, never silently dropped.
    _, duplicates = _selected_evidence_candidates(
        _selection_request(
            {"collection": "corpus", "chroma_id": "c1"},
            {"collection": "corpus", "chroma_id": "c1"},
        ),
        store,
    )
    assert [item["status"] for item in duplicates] == ["bound", "duplicate"]


def test_unsourced_selection_stays_advisory_in_the_packet() -> None:
    """An unsourced workspace selection remains clearly advisory (D12)."""
    store = _FakeStore({})
    request = _selection_request(
        {"record": {"record_id": "w1", "text": "Unsourced workspace material."}},
    )
    candidates, dispositions = _selected_evidence_candidates(request, store)
    assert len(candidates) == 1
    assert dispositions[0]["status"] == "bound"
    assert dispositions[0]["advisory"] is True
    assert dispositions[0]["reason"] == "missing_source_document"
    assert dispositions[0]["source_document_id"] is None


# --- Resolver: conflicts and later links ------------------------------------------


def test_cross_document_span_binding_is_stale_not_validated() -> None:
    """A binding whose span names another document never validates silently."""
    binding = SupportBinding(
        claim_id="claim-1", owner="owner-1", record_id="r1",
        record_revision=7, source_document_id="doc-a", relation="supports",
        source_spans=[
            memory_module.EvidenceSpan(source_document_id="doc-a", source_unit_ids=["u1"]),
            memory_module.EvidenceSpan(source_document_id="d2", source_unit_ids=["u2"]),
        ],
    )
    record = _record(source_spans=[
        {"source_document_id": "doc-a", "source_unit_id": "u1"},
        {"source_document_id": "d2", "source_unit_id": "u2"},
    ])
    resolved = resolve_support_binding(binding, lambda _requested: record)
    assert resolved.validation_status == "stale"
    # The binding object itself is untouched: the outcome is a visible status.
    assert binding.source_document_id == "doc-a"


def test_later_record_link_leaves_authority_unchanged() -> None:
    """T21: a Record link added after binding cannot supply a missing pin.

    Evidence bound while the Record had no source document stays unresolved
    even after the Record is later linked to one: the binding's authority is
    what it was when bound, and the resolver never substitutes a document.
    """
    orphan = _record(record_revision=1)
    orphan.pop("source_document_id")
    outcome = _write({
        "raw_answer": "The claim is supported [E0].",
        "evidence": [{"evidence_id": "E0", "record": orphan}],
    })
    binding = SupportBinding.model_validate(outcome["support_bindings"][0])
    assert binding.source_document_id is None

    # The Record is later linked to a source document.
    linked = _record(record_revision=1, source_document_id="doc-late")
    resolved = resolve_support_binding(binding, lambda _requested: linked)
    assert resolved.validation_status == "unresolved"


# --- Recovery path: the same policy ------------------------------------------------


def test_recovery_path_requires_source_identity_explicitly() -> None:
    """Q16: recovery applies the same source-identity policy, explicitly."""
    recovery = execute_evidence_recovery(
        value="The speaker address matters.",
        blocks=[{"block_id": "b1", "text": "The speaker address matters."}],
        field="speaker",
        field_metadata=None,
        source_document_id="",
        projection=None,
        llm_skip_reason="not needed",
    )
    assert recovery.entry is None
    assert recovery.status.get("skipped") == MISSING_SOURCE_DOCUMENT
    # The refusal is explicit about why, not a silent empty result.
    assert "source document" in str(recovery.status.get("reason", ""))


# --- Backward trace access (D13) ----------------------------------------------------


def test_backward_trace_is_owner_scoped(tmp_path: Path, monkeypatch) -> None:
    """D13/T21: the owner completes the authorized trace; another account cannot.

    The trace runs claim → support binding → Record → source. Bindings are
    listed per owner, so a second account receives no bindings and no claims
    from the first account's trace — the identifiers cannot even be probed.
    """
    import app.system_store as store_module
    from app.persistence import SQLiteSystemRepository
    from app.system_store import SystemStore

    monkeypatch.setattr(
        store_module, "system_repository", SQLiteSystemRepository(tmp_path / "system.sqlite3")
    )
    store = SystemStore()
    # Both the writer (provenance_memory) and the trace reader (celf_queries)
    # resolve through their module-level store binding; point both at the
    # temporary repository.
    monkeypatch.setattr(memory_module, "system_store", store)
    monkeypatch.setattr(record_queries, "system_store", store)

    outcome = RAGJobManager._persist_response_provenance(
        {
            "raw_answer": "The claim is supported [E0].",
            "evidence": [{"evidence_id": "E0", "record": _record()}],
        },
        run_id="run-1", response_record_id="resp-1", owner="ann",
    )
    binding_id = outcome["support_bindings"][0]["support_binding_id"]

    record = _record()
    owner_access = AccessContext(username="ann", role="user")
    other_access = AccessContext(username="bob", role="user")

    owner_bindings = record_queries.resolved_support_bindings(record, owner_access)
    assert [item["support_binding_id"] for item in owner_bindings] == [binding_id]

    other_bindings = record_queries.resolved_support_bindings(record, other_access)
    assert other_bindings == []

    # The claim side is owner-scoped the same way: another account's trace
    # finds no claims, and a missing claim is indistinguishable from an
    # invisible one (no identifier probing).
    claim_ids = [item["claim_id"] for item in owner_bindings]
    assert store.get_generated_claims(claim_ids, owner="ann") != {}
    assert store.get_generated_claims(claim_ids, owner="bob") == {}