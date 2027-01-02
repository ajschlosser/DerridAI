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

"""LLM metadata values must arrive and auto-fill above the confidence threshold.

Why: the response schema used to make `metadata` optional, so small models replied with
confidence assessments only and no values (nothing was auto-filled, and deterministic fields
were never corroborated). These tests pin the fix and the >65% rule.
How: schema tests validate Pydantic models directly; behavior tests fake the LLM call and run the
real enrichment path (`_enrich_record`).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from app.corpus import corpus_builder as cb
from pydantic import ValidationError
from test_metadata_stage_checkpoints import _install_minimal_build

NULL_DISCOURSE = {name: None for name in cb.DiscourseMetadataModel.model_fields}
NULL_DISCOURSE["semantic_function"] = []


@pytest.fixture(autouse=True)
def _release_chroma_state(monkeypatch):
    """Keep this file's build-manager Chroma work from leaking into later files.

    PdfCorpusBuildManager opens chromadb clients for two derived projections:
    the background metadata-exemplar projection and the synchronous
    evidence-cascade source-embedding projection. chromadb reference-counts one
    shared System per persistence path and releases it only when the last client
    for that path is closed; these clients are never closed, so a path-keyed
    System (with its open SQLite handle under CHROMA_PATH) would outlive this
    file. The admin backup/restore suite later nukes and reopens that same path
    and would reuse the stale System, making every Chroma write fail with
    SQLITE_READONLY_DBMOVED ("attempt to write a readonly database"). Suppress
    the background scheduling and release Chroma state after each test.
    """
    # Stop the async exemplar projection from opening Chroma clients mid-test
    # (the same suppression conftest's isolated_metadata_projection applies).
    monkeypatch.setattr(
        cb.PdfCorpusBuildManager, "_schedule_metadata_exemplar_projection",
        lambda *args: None,
    )
    yield
    # Release the Chroma state this file opened (the sync evidence-projection
    # client and any residue) so no stale System survives into later test
    # files. Stopping every System would stale the app store's cached client,
    # so drop that cache too: the next file that resolves it builds a fresh
    # client instead of reusing a handle on a stopped System.
    from app import services

    services.store._client = None
    try:
        from chromadb.api.shared_system_client import SharedSystemClient
    except Exception:  # chromadb stubbed/absent: nothing to release.
        return
    for system in list(SharedSystemClient._identifier_to_system.values()):
        try:
            system.stop()
        except Exception:
            pass
    SharedSystemClient.clear_system_cache()


def test_structured_output_cannot_return_assessments_without_metadata():
    """The response schema rejects assessments-only and partial metadata replies.

    Assessments with no `metadata` object, or a metadata object missing fields, must fail
    validation; an all-null (but complete) metadata object is valid. Why: this is the exact reply
    shape that used to leave every field empty while looking like a confident inference.
    """
    # Assessments-only replies are what small models produce under constrained
    # decoding when `metadata` is optional; the values were silently lost.
    with pytest.raises(ValidationError):
        cb.DiscourseMetadataResponseModel.model_validate({"field_assessments": {"speaker": {"confidence": 0.95}}})
    with pytest.raises(ValidationError):
        cb.DiscourseMetadataResponseModel.model_validate({"metadata": {"speaker": "Derrida"}})
    with pytest.raises(ValidationError):
        cb.DiscourseMetadataResponseModel.model_validate({"metadata": NULL_DISCOURSE})
    parsed = cb.DiscourseMetadataResponseModel.model_validate({"metadata": NULL_DISCOURSE, "field_assessments": {}})
    assert parsed.metadata.speaker is None


def test_confident_llm_value_is_auto_resolved_and_low_confidence_is_populated_for_review(tmp_path: Path, monkeypatch):
    """Confidence controls verification, not whether a valid proposal is visible.

    speaker at high confidence is populated and auto-resolved. stance at 50% is also
    populated, but remains unresolved until a reviewer confirms it.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = _install_minimal_build(repo)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    record = {"record_id": "r1", "record_revision": 1, "text": "Derrida discusses hospitality.", "text_length": 30,
              "source_asset_id": "asset-elephant", "source_block_ids": ["b1"],
              "source_spans": [{"block_id": "b1", "page": 1, "confidence": 1.0}]}

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        if schema_name == "derridai_record_discourse":
            evidence = {"block_ids": ["b1"], "confidence": 0.95, "reason": "explicit"}
            return {
                "metadata": {**NULL_DISCOURSE, "region_type": "main_text", "primary_text": True,
                             "discourse_role": "analysis", "speaker": "Jacques Derrida", "stance": "describe"},
                "field_evidence": {name: evidence for name in ("region_type", "primary_text", "discourse_role", "speaker", "stance")},
                "field_assessments": {
                    "speaker": {"confidence": 0.95, "needs_review": False, "reason": "explicit", "outcome": "supported_value"},
                    "stance": {"confidence": 0.5, "needs_review": False, "reason": "weak", "outcome": "supported_value"},
                },
                "review_reason": "",
            }
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    monkeypatch.setattr(manager, "_chat_json", fake)
    manager._enrich_record(record, {}, {"provider": "ollama", "model": "test-model"}, build_id=build["build_id"])

    assert record["speaker"] == "Jacques Derrida"
    assert record["metadata_field_status"]["speaker"]["verification_status"] == "auto_resolved"
    assert record["stance"] == "describe"
    assert record["metadata_field_status"]["stance"]["proposed_value"] == "describe"
    assert record["metadata_field_status"]["stance"]["auto_populated"] is True
    assert record["metadata_field_status"]["stance"]["autofilled"] is False
    assert record["metadata_field_status"]["stance"]["verification_status"] == "pending_review"
    assert record["metadata_field_status"]["stance"]["status"] == "unresolved"


def _record():
    """Minimal one-block record used by the enrichment tests."""
    return {"record_id": "r1", "record_revision": 1, "text": "Derrida discusses hospitality.", "text_length": 30,
            "source_asset_id": "asset-elephant", "source_block_ids": ["b1"],
            "source_spans": [{"block_id": "b1", "page": 1, "confidence": 1.0}]}


def _discourse_reply(**metadata):
    """Fake discourse reply: given fields set, others null, all assessed at 95% confidence."""
    evidence = {"block_ids": ["b1"], "confidence": 0.95, "reason": "explicit"}
    return {
        "metadata": {**NULL_DISCOURSE, **metadata},
        "field_evidence": {name: evidence for name, value in metadata.items() if value is not None},
        "field_assessments": {
            name: {"confidence": 0.95, "needs_review": False, "reason": "model says explicit", "outcome": "supported_value"}
            for name in ("region_type", "primary_text", "discourse_role", "speaker", "position_holder", "target", "stance")
        },
        "review_reason": "",
    }


def _enrich(tmp_path: Path, monkeypatch, record: dict, reply: dict):
    """Run enrichment on a record with the given fake discourse reply and return the record."""
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = _install_minimal_build(repo)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        if schema_name == "derridai_record_discourse":
            return reply
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    monkeypatch.setattr(manager, "_chat_json", fake)
    manager._enrich_record(record, {}, {"provider": "ollama", "model": "test-model"}, build_id=build["build_id"])
    return record


def test_explicit_confident_supported_absence_can_auto_resolve_an_optional_field(tmp_path: Path, monkeypatch):
    """A supported absence is different from a failed/omitted value."""
    reply = _discourse_reply(region_type="main_text", primary_text=True, discourse_role="analysis")
    reply["field_assessments"]["speaker"] = {
        "confidence": 0.95, "needs_review": False, "reason": "No distinct speaker is supported.", "outcome": "no_supported_value",
    }
    record = _enrich(tmp_path, monkeypatch, _record(), reply)

    status = record["metadata_field_status"]["speaker"]
    assert record.get("speaker") in (None, "")
    assert status["status"] == "model_inferred"
    assert status["reason_code"] == "no_supported_value"
    assert status["verification_status"] == "auto_resolved"
    assert status["autofilled"] is False


def test_middle_confidence_populates_but_does_not_bypass_calibrated_autofill(tmp_path: Path, monkeypatch):
    reply = _discourse_reply(
        region_type="main_text", primary_text=True, discourse_role="analysis", speaker="Jacques Derrida",
    )
    reply["field_assessments"]["speaker"] = {
        "confidence": 0.80, "needs_review": False, "reason": "plausible", "outcome": "supported_value",
    }
    reply["field_evidence"]["speaker"] = {"block_ids": ["b1"], "confidence": 0.80, "reason": "speaker cue"}
    record = _enrich(tmp_path, monkeypatch, _record(), reply)
    status = record["metadata_field_status"]["speaker"]
    assert record["speaker"] == "Jacques Derrida"
    assert status["auto_populated"] is True
    assert status["autofilled"] is False
    assert status["verification_status"] == "pending_review"
    assert status["status"] == "unresolved"
    assert status["reason_code"] == "autofill_not_approved"


def test_high_confidence_uncertain_outcome_never_autofills(tmp_path: Path, monkeypatch):
    """Structured uncertainty is a hard autofill stop even at very high confidence.

    Boolean self-contradictions are normalized to outcome=uncertain by the response
    validator, so this invariant prevents a contradictory value from becoming
    auto-resolved if bounded consistency repair cannot fix the model response.
    """
    reply = _discourse_reply(
        region_type="main_text",
        primary_text=True,
        discourse_role="analysis",
        speaker="Jacques Derrida",
    )
    reply["field_assessments"]["speaker"] = {
        "confidence": 0.99,
        "needs_review": True,
        "reason": "Conflicting attribution cues remain.",
        "outcome": "uncertain",
    }
    reply["field_evidence"]["speaker"] = {
        "block_ids": ["b1"],
        "confidence": 0.99,
        "reason": "The candidate is explicit but attribution is unresolved.",
    }

    record = _enrich(tmp_path, monkeypatch, _record(), reply)

    status = record["metadata_field_status"]["speaker"]
    assert record["speaker"] == "Jacques Derrida"
    assert status["status"] == "unresolved"
    assert status["reason_code"] == "ambiguous"
    assert status["auto_populated"] is True
    assert status["autofilled"] is False
    assert status["verification_status"] == "pending_review"


def test_null_confidence_populates_value_but_keeps_it_in_review(tmp_path: Path, monkeypatch):
    """An explicit confidence=null must not hide a valid model proposal."""
    reply = _discourse_reply(
        region_type="main_text", primary_text=True, discourse_role="analysis", speaker="Jacques Derrida",
    )
    reply["field_assessments"]["speaker"] = {
        "confidence": None, "needs_review": True, "reason": "Attribution is plausible but not certain.", "outcome": "supported_value",
    }
    reply["field_evidence"]["speaker"] = {"block_ids": ["b1"], "confidence": None, "reason": "speaker cue"}
    record = _enrich(tmp_path, monkeypatch, _record(), reply)

    status = record["metadata_field_status"]["speaker"]
    assert record["speaker"] == "Jacques Derrida"
    assert status["status"] == "unresolved"
    assert status["reason_code"] in {"ambiguous", "confidence_missing"}
    assert status["auto_populated"] is True
    assert status["autofilled"] is False
    assert status["verification_status"] == "pending_review"
    assert status["llm_checked"] is True



def test_canonical_source_unit_ids_feed_evidence_prompt_and_deterministic_fallback(tmp_path: Path, monkeypatch):
    """Evidence remains available when a Record carries canonical source_unit_ids only.

    Regression: metadata enrichment still read the legacy source_block_ids key in two places.
    Records using the canonical source_unit_ids therefore supplied no candidate blocks to the
    prompt or evidence cascade, so valid proposals could complete with no evidence suggestion.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = _install_minimal_build(repo)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    record = _record()
    record["source_unit_ids"] = record.pop("source_block_ids")
    prompts: list[str] = []

    reply = _discourse_reply(
        region_type="main_text",
        primary_text=True,
        discourse_role="analysis",
        speaker="Derrida",
    )
    reply["field_evidence"] = {}
    reply["field_assessments"]["speaker"] = {
        "confidence": 0.95,
        "needs_review": False,
        "reason": "The name appears explicitly in the record.",
        "outcome": "supported_value",
    }

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        prompts.append(prompt)
        if schema_name == "derridai_record_discourse":
            return reply
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    monkeypatch.setattr(manager, "_chat_json", fake)
    manager._enrich_record(
        record,
        {},
        {"provider": "ollama", "model": "test-model"},
        build_id=build["build_id"],
    )

    assert any("[b1] Derrida discusses hospitality." in prompt for prompt in prompts)
    evidence = record["metadata_evidence"]["speaker"]
    assert evidence["block_ids"] == ["b1"]
    assert evidence["method"] == "deterministic-lexical-v1"
    assert evidence["backfilled"] is True

    # Persistence must retain the valid source-unit binding for the reviewer-facing record.
    repo.save_records(build["build_id"], [record])
    restored = repo.load_records(build["build_id"])[0]
    assert restored["source_unit_ids"] == ["b1"]
    assert restored["metadata_evidence"]["speaker"]["block_ids"] == ["b1"]


def test_deterministic_structure_is_corroborated_by_a_matching_llm_value(tmp_path: Path, monkeypatch):
    """A matching LLM value corroborates reviewer-defined region_type and primary_text.

    The fields stay "deterministic" but are marked llm_checked True and llm_corroborates True.
    This is the case that stayed empty ("never checked") when the model returned no metadata.
    """
    record = _record()
    record.update(region_type="main_text", primary_text=True)
    record["metadata_field_status"] = {
        name: {"status": "deterministic", "method": "human_document_layout", "confidence": 1.0, "reason": "reviewer-defined layout"}
        for name in ("region_type", "primary_text")
    }
    record = _enrich(tmp_path, monkeypatch, record, _discourse_reply(region_type="main_text", primary_text=True, discourse_role="analysis"))

    for name in ("region_type", "primary_text"):
        status = record["metadata_field_status"][name]
        assert status["status"] == "deterministic"
        assert status["llm_checked"] is True
        assert status["llm_corroborates"] is True
    assert record["region_type"] == "main_text"
