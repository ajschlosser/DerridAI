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

"""Time offsets stay time offsets through every hop (cELF remediation R08 / T08).

Why: an audio span from 12.5 to 19.25 seconds was stored as character
positions 12 to 19. The evidence-binding writer consumed the generic
``start``/``end`` seconds as integer character offsets, dropping the
coordinate system and the fractions together, and the research object
graph did the same for historical spans no marker resolved. A consumer
could then highlight unrelated text or miss the cited audio entirely.

How: the locator contract (``app.locator_contract``) is exercised at
every hop the acceptance requires — source intake, Record, binding,
lookup, API and export — with the audit's cases: the 12.5–19.25 second
round trip preserving both fractions and the source unit, zero bounds,
inverted bounds, multiple spans, printed iv versus physical page 6, a
true text-offset control, and a historical ambiguous pair that must
surface for review rather than be guessed. Invented character positions
stay absent everywhere.
"""

from __future__ import annotations

import app.provenance_memory as memory_module
import pytest
from app.corpus.corpus_publication import serialize_public_record
from app.corpus.corpus_segmentation import _construct_records
from app.jobs.job_rag import RAGJobManager
from app.locator_contract import (
    AMBIGUOUS_OFFSETS,
    INVALID_CHARACTER_OFFSETS,
    INVALID_TIME_OFFSETS,
    locator_fields,
)
from app.metadata.metadata_schema import MetadataSchema, SchemaField, SchemaGroup
from app.provenance_memory import (
    EvidenceSpan,
    SupportBinding,
    persist_record_decision,
    resolve_support_binding,
)
from app.research.research_object_graph import build_record_graph
from app.source.source_audio import _segment_level_block

# --- Fixtures ------------------------------------------------------------------

@pytest.fixture()
def captured_bindings(monkeypatch):
    """Capture persisted binding payloads instead of touching the store."""
    captured: list[dict] = []
    monkeypatch.setattr(
        memory_module.system_store, "put_memory_binding",
        lambda payload, **kwargs: captured.append(payload),
    )
    monkeypatch.setattr(
        memory_module.system_store, "put_generated_claim", lambda payload: None,
    )
    monkeypatch.setattr(
        memory_module.system_store, "put_claim_support_binding",
        lambda payload: captured.append(payload),
    )
    return captured


def _schema() -> MetadataSchema:
    return MetadataSchema(
        id="schema-1",
        name="Notes",
        groups=[SchemaGroup(key="discourse", label="Discourse", intro="Read it.")],
        fields=[SchemaField(name="speaker", label="Speaker")],
    )


def _audio_record() -> dict:
    """A Record built by the real segmentation hop from real intake blocks.

    The intake blocks come from the transcription block builder, so the
    locator shape under test is the one source intake actually produces:
    ``locator_kind="time"`` with ``start``/``end`` seconds and fractions.
    """
    blocks = [
        _segment_level_block(
            {"start": 12.5, "end": 19.25, "text": "The cited passage."}, [], 3
        ),
    ]
    asset = {"asset_id": "audio-asset-1", "media_kind": "audio", "filename": "clip.wav"}
    return _construct_records(asset, blocks, [])[0]


def _audio_span() -> dict:
    record = _audio_record()
    return record["source_spans"][0]


def _graph_span_details(record: dict) -> dict:
    graph = build_record_graph(record)
    node = next(
        node for node in graph["nodes"] if node["object_type"] == "SourceSpan"
    )
    return node["details"]


# --- Intake → Record -----------------------------------------------------------


def test_intake_to_record_preserves_time_bounds() -> None:
    """Intake seconds reach the Record span unchanged: kind, fractions, unit."""
    span = _audio_span()
    assert span["locator_kind"] == "time"
    assert span["start"] == 12.5
    assert span["end"] == 19.25
    assert isinstance(span["start"], float) and isinstance(span["end"], float)


# --- Record → binding ----------------------------------------------------------


def test_decision_binding_keeps_time_coordinates(captured_bindings) -> None:
    """A reviewer decision on audio evidence binds seconds, never characters."""
    record = _audio_record()
    record["metadata_evidence"] = {
        "speaker": {
            "block_ids": [record["source_spans"][0]["source_unit_id"]],
            "source_document_id": record["source_document_id"],
        }
    }
    binding = persist_record_decision(
        record=record, schema=_schema(), field_name="speaker", value="SPEAKER_01"
    )
    span = binding.evidence[0]
    assert span.locator_kind == "time"
    assert span.time_start == 12.5
    assert span.time_end == 19.25
    # Invented character positions stay absent.
    assert span.character_start is None
    assert span.character_end is None
    assert span.physical_page_start is None
    assert span.locator_review is None


def test_support_binding_keeps_time_coordinates(captured_bindings) -> None:
    """A RAG claim support binding keeps the audio coordinate system."""
    record = _audio_record()
    record["record_id"] = "audio-asset-1-00001"
    record["record_revision"] = 4
    result = {
        "raw_answer": "The claim is supported [[E1]].",
        "evidence": [{"evidence_id": "E1", "record": record}],
    }
    outcome = RAGJobManager._persist_response_provenance(
        result, run_id="run-1", response_record_id="resp-1", owner=None
    )
    span = EvidenceSpan.model_validate(outcome["support_bindings"][0]["source_spans"][0])
    assert span.locator_kind == "time"
    assert span.time_start == 12.5
    assert span.time_end == 19.25
    assert span.character_start is None
    assert span.character_end is None


def test_decision_binding_surfaces_ambiguous_pair_without_inventing(captured_bindings) -> None:
    """A historical generic pair surfaces for review; no position is invented."""
    record = _audio_record()
    record["source_spans"] = [
        {"source_document_id": record["source_document_id"], "source_unit_id": "legacy-1",
         "start": 12.5, "end": 19.25},
    ]
    record["metadata_evidence"] = {
        "speaker": {"block_ids": ["legacy-1"], "source_document_id": record["source_document_id"]},
    }
    binding = persist_record_decision(
        record=record, schema=_schema(), field_name="speaker", value="SPEAKER_01"
    )
    span = binding.evidence[0]
    assert span.source_unit_ids == ["legacy-1"]
    assert span.character_start is None
    assert span.character_end is None
    assert span.time_start is None
    assert span.time_end is None
    assert span.locator_review == AMBIGUOUS_OFFSETS


# --- Binding → lookup ----------------------------------------------------------


def test_lookup_validates_a_matching_time_binding(captured_bindings) -> None:
    """A time binding whose kinds agree with the Record resolves and is kept."""
    record = _audio_record()
    record["record_id"] = "audio-asset-1-00001"
    record["record_revision"] = 4
    binding = SupportBinding(
        claim_id="claim-1",
        record_id="audio-asset-1-00001",
        record_revision=4,
        source_document_id="audio-asset-1",
        source_spans=[
            EvidenceSpan(
                source_document_id="audio-asset-1",
                source_unit_ids=["p00003-b0001"],
                locator_kind="time",
                time_start=12.5,
                time_end=19.25,
            )
        ],
        relation="supports",
    )
    resolved = resolve_support_binding(binding, lambda _rid: record)
    assert resolved.validation_status == "validated"
    assert resolved.source_spans[0].time_start == 12.5
    assert resolved.source_spans[0].time_end == 19.25


def test_lookup_marks_a_fabricated_character_binding_stale(captured_bindings) -> None:
    """A legacy binding of character positions on audio evidence cannot validate."""
    record = _audio_record()
    record["record_id"] = "audio-asset-1-00001"
    record["record_revision"] = 4
    fabricated = SupportBinding(
        claim_id="claim-1",
        record_id="audio-asset-1-00001",
        record_revision=4,
        source_document_id="audio-asset-1",
        source_spans=[
            EvidenceSpan(
                source_document_id="audio-asset-1",
                source_unit_ids=["p00003-b0001"],
                character_start=12,
                character_end=19,
            )
        ],
        relation="supports",
    )
    resolved = resolve_support_binding(fabricated, lambda _rid: record)
    assert resolved.validation_status == "stale"


# --- API / object graph --------------------------------------------------------


def test_graph_projects_time_without_pages_or_characters() -> None:
    """The graph shows the audio span by time, never by page or character offset."""
    record = _audio_record()
    record["source_spans"][0]["page"] = 3  # legacy navigation junk on a time span
    record["source_spans"][0]["speaker"] = "SPEAKER_01"
    details = _graph_span_details(record)
    assert details["locator_kind"] == "time"
    assert details["time_start"] == 12.5
    assert details["time_end"] == 19.25
    assert "physical_page_start" not in details
    assert "character_start" not in details
    assert details["speaker"] == "SPEAKER_01"


def test_graph_surfaces_an_ambiguous_historical_pair() -> None:
    """Unmarked historical seconds surface for review; they are not characters."""
    record = {
        "record_id": "legacy-1",
        "record_revision": 1,
        "source_document_id": "doc-legacy",
        "source_spans": [
            {"source_unit_id": "b1", "start": 12.5, "end": 19.25},
        ],
    }
    graph = build_record_graph(record)
    node = next(node for node in graph["nodes"] if node["object_type"] == "SourceSpan")
    assert "character_start" not in node["details"]
    assert "character_end" not in node["details"]
    assert "time_start" not in node["details"]
    assert node["details"]["locator_review"] == AMBIGUOUS_OFFSETS
    assert "review" in node["summary"].lower()


def test_graph_keeps_printed_label_and_physical_page_separate() -> None:
    """Printed iv and physical page 6 are distinct axes, neither substituted."""
    record = {
        "record_id": "page-1",
        "record_revision": 1,
        "source_document_id": "doc-page",
        "source_spans": [
            {"source_unit_id": "b2", "page": 6, "printed_page_label": "iv"},
        ],
    }
    details = _graph_span_details(record)
    assert details["physical_page_start"] == 6
    assert details["physical_page_end"] == 6
    assert details["printed_page_start"] == "iv"
    assert details["printed_page_end"] == "iv"
    assert "time_start" not in details
    assert "character_start" not in details


# --- T08 boundary cases --------------------------------------------------------


def test_zero_bounds_survive_every_hop(captured_bindings) -> None:
    """Zero is a real bound: it is carried, not dropped as falsy."""
    record = _audio_record()
    record["source_spans"][0]["start"] = 0.0
    record["source_spans"][0]["end"] = 5.5
    record["record_id"] = "audio-asset-1-00001"
    record["metadata_evidence"] = {
        "speaker": {"block_ids": ["p00003-b0001"], "source_document_id": "audio-asset-1"},
    }
    binding = persist_record_decision(
        record=record, schema=_schema(), field_name="speaker", value="SPEAKER_01"
    )
    span = binding.evidence[0]
    assert span.time_start == 0.0
    assert span.time_end == 5.5
    details = _graph_span_details(record)
    assert details["time_start"] == 0.0


def test_inverted_bounds_are_carried_as_recorded(captured_bindings) -> None:
    """Inverted bounds are never silently reordered; they stay as recorded."""
    record = _audio_record()
    record["source_spans"][0]["start"] = 19.25
    record["source_spans"][0]["end"] = 12.5
    record["record_id"] = "audio-asset-1-00001"
    record["metadata_evidence"] = {
        "speaker": {"block_ids": ["p00003-b0001"], "source_document_id": "audio-asset-1"},
    }
    binding = persist_record_decision(
        record=record, schema=_schema(), field_name="speaker", value="SPEAKER_01"
    )
    span = binding.evidence[0]
    assert span.time_start == 19.25
    assert span.time_end == 12.5
    details = _graph_span_details(record)
    assert details["time_start"] == 19.25
    assert details["time_end"] == 12.5


def test_multiple_spans_keep_their_own_bounds(captured_bindings) -> None:
    """Each span of a multi-span Record keeps its own time bounds."""
    record = _audio_record()
    record["source_spans"].append({
        "source_document_id": record["source_document_id"],
        "source_unit_id": "p00009-b0001",
        "block_id": "p00009-b0001",
        "locator_kind": "time",
        "start": 30.25,
        "end": 45.5,
        "speaker": "SPEAKER_02",
    })
    record["record_id"] = "audio-asset-1-00001"
    record["metadata_evidence"] = {
        "speaker": {
            "block_ids": ["p00003-b0001", "p00009-b0001"],
            "source_document_id": "audio-asset-1",
        },
    }
    binding = persist_record_decision(
        record=record, schema=_schema(), field_name="speaker", value="SPEAKER_01"
    )
    by_unit = {tuple(span.source_unit_ids): span for span in binding.evidence}
    first = by_unit[("p00003-b0001",)]
    second = by_unit[("p00009-b0001",)]
    assert (first.time_start, first.time_end) == (12.5, 19.25)
    assert (second.time_start, second.time_end) == (30.25, 45.5)
    graph = build_record_graph(record)
    span_nodes = [node for node in graph["nodes"] if node["object_type"] == "SourceSpan"]
    assert len(span_nodes) == 2


def test_true_text_offsets_remain_characters() -> None:
    """A genuine character-offset control stays a character offset."""
    span = {
        "source_unit_id": "t1",
        "page": 6,
        "char_start": 100,
        "char_end": 160,
    }
    fields = locator_fields(span)
    assert fields["locator_kind"] == "char"
    assert fields["character_start"] == 100
    assert fields["character_end"] == 160
    assert fields["physical_page_start"] == 6
    assert fields["time_start"] is None
    assert fields["time_end"] is None
    assert fields["locator_review"] is None


# --- Export --------------------------------------------------------------------


def test_export_preserves_time_spans() -> None:
    """Publication carries the time span with kind, fractions and unit intact."""
    record = _audio_record()
    record["record_id"] = "audio-asset-1-00001"
    public = serialize_public_record(record)
    span = public["source_spans"][0]
    assert span["locator_kind"] == "time"
    assert span["start"] == 12.5
    assert span["end"] == 19.25


# --- End-to-end round trip (T08 headline) -------------------------------------


def test_round_trip_keeps_the_audio_locator_intact(captured_bindings) -> None:
    """12.5–19.25 seconds survive intake → Record → binding → lookup → API → export.

    Both fractions and the source unit are preserved at every hop, and no
    hop invents a character position for audio evidence.
    """
    record = _audio_record()
    record["record_id"] = "audio-asset-1-00001"
    record["record_revision"] = 4
    # Record hop.
    span = record["source_spans"][0]
    assert (span["locator_kind"], span["start"], span["end"]) == ("time", 12.5, 19.25)
    # Binding hop.
    binding = SupportBinding(
        claim_id="claim-rt",
        record_id="audio-asset-1-00001",
        record_revision=4,
        source_document_id="audio-asset-1",
        source_spans=[
            EvidenceSpan(
                source_document_id="audio-asset-1",
                source_unit_ids=[span["source_unit_id"]],
                **locator_fields(span),
            )
        ],
        relation="supports",
    )
    assert binding.source_spans[0].time_start == 12.5
    assert binding.source_spans[0].character_start is None
    # Lookup hop.
    resolved = resolve_support_binding(binding, lambda _rid: record)
    assert resolved.validation_status == "validated"
    assert resolved.source_spans[0].time_end == 19.25
    # API hop.
    details = _graph_span_details(record)
    assert details["time_start"] == 12.5 and details["time_end"] == 19.25
    assert "character_start" not in details
    # Export hop.
    public_span = serialize_public_record(record)["source_spans"][0]
    assert public_span["start"] == 12.5 and public_span["end"] == 19.25


# --- Contract unit cases -------------------------------------------------------


def test_fractional_character_offsets_are_not_truncated() -> None:
    """A fractional character bound is invalid data, never truncated to an int."""
    fields = locator_fields({"char_start": 12.5, "char_end": 19.25})
    assert fields["character_start"] is None
    assert fields["character_end"] is None
    assert fields["locator_review"] == INVALID_CHARACTER_OFFSETS


def test_invalid_time_offsets_are_flagged_not_dropped_silently() -> None:
    """An unparseable time bound carries the review marker; nothing is guessed."""
    fields = locator_fields({"locator_kind": "time", "start": "not-a-time", "end": 5.0})
    assert fields["time_start"] is None
    assert fields["time_end"] == 5.0
    assert fields["locator_review"] == INVALID_TIME_OFFSETS


def test_boolean_values_are_not_bounds() -> None:
    """True/False are not numeric bounds in any axis."""
    fields = locator_fields({"locator_kind": "time", "start": True, "end": False})
    assert fields["time_start"] is None
    assert fields["time_end"] is None
    assert fields["locator_review"] == INVALID_TIME_OFFSETS