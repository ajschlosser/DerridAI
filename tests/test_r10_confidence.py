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

"""R10: an empty score set must not become maximum confidence.

Unavailable confidence stays distinct from genuine numerical endpoints: a
family that scored nothing reports no aggregate, an unscored deterministic
rule reports no comparison strength, and neither may silently outrank or
disqualify a candidate. Blind-review masking is preserved, and historical
explicit scores are never blanket-replaced.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_builder as cb  # noqa: E402
from app.corpus.corpus_publication import serialize_public_record  # noqa: E402
from app.field_assertions import (  # noqa: E402
    create_deterministic_assertion,
    create_unresolved_assertion,
    project_record_assertions,
)


def _manager(tmp_path: Path):
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"))


def _reconcile(tmp_path: Path, result: dict, *, request: dict | None = None, record: dict | None = None, family: str = "quotation"):
    m = _manager(tmp_path)
    base = record if record is not None else {"record_id": "r1", "text": "x", "metadata_field_status": {}}
    profile = cb.CORPUS_PROFILES[cb.PROFILE_VERSION]
    return m._reconcile_metadata_results(
        base, profile, ["b1"], [(family, result, None)], False,
        request=request if request is not None else {"model": "q"}, build_id="b",
    )


def _quotation_result(evidence_confidence, *, block_ids=("b1",)):
    """A quotation-family answer scoring the attribution field ``quoted_speaker``."""
    return {
        "metadata": {"quoted_speaker": "Derrida"},
        "field_evidence": {
            "quoted_speaker": {"block_ids": list(block_ids), "confidence": evidence_confidence, "reason": "quote"},
        },
        "field_assessments": {"quoted_speaker": {"outcome": "supported", "needs_review": False, "confidence": evidence_confidence, "reason": "clear"}},
        "review_reason": "",
    }


# ---------------------------------------------------------------------------
# Empty score sets and missing evidence.
# ---------------------------------------------------------------------------


def test_empty_score_set_is_not_maximum_confidence(tmp_path):
    """No attribution field was scored, so the aggregate reports no score at all.

    The semantic aggregate may still carry its own scores; the attribution
    aggregate must not invent 1.0 from emptiness.
    """
    result = {
        "metadata": {"discourse_role": "assertion"},
        "field_evidence": {"discourse_role": {"block_ids": ["b1"], "confidence": 0.9, "reason": "quote"}},
        "field_assessments": {"discourse_role": {"outcome": "supported", "needs_review": False, "confidence": 0.9, "reason": "clear"}},
        "review_reason": "",
    }
    out = _reconcile(tmp_path, result, family="discourse")
    assert out["attribution_confidence"] is None
    assert out["semantic_classification_confidence"] == 0.9


def test_scored_attribution_field_keeps_its_real_aggregate(tmp_path):
    """A genuine score survives: the aggregate is the minimum of real scores."""
    out = _reconcile(tmp_path, _quotation_result(0.8))
    assert out["attribution_confidence"] == 0.8


def test_missing_block_ids_never_leave_a_score_behind(tmp_path):
    """Once block-id validation removes every bound span, there is no evidence
    object for the score to qualify: the confidence is unavailable, not kept."""
    out = _reconcile(tmp_path, _quotation_result(0.9, block_ids=("not-a-block",)))
    assert out["metadata_evidence"]["quoted_speaker"]["confidence"] is None
    assert out["attribution_confidence"] is None


def test_genuine_zero_and_one_endpoints_survive(tmp_path):
    """Unavailable is not 0 and not 1: real endpoint scores are preserved."""
    out = _reconcile(tmp_path, _quotation_result(0.0))
    assert out["attribution_confidence"] == 0.0
    out = _reconcile(tmp_path / "one", _quotation_result(1.0))
    assert out["attribution_confidence"] == 1.0


def test_blind_review_masks_the_aggregate_and_the_value(tmp_path):
    """Blind masking is preserved: a blind review reports no aggregate score
    and hides the model's value."""
    out = _reconcile(tmp_path, _quotation_result(0.99), request={"model": "q", "blind_rate": 1.0})
    assert out["attribution_confidence"] is None
    assert out["semantic_classification_confidence"] is None
    assert out["quoted_speaker"] is None
    assert out["metadata_field_status"]["quoted_speaker"]["blind"] is True


# ---------------------------------------------------------------------------
# Omitted vs null vs numeric: the three confidence states stay distinct.
# ---------------------------------------------------------------------------


def test_unevaluated_confidence_is_omitted_and_evaluated_null_is_kept(tmp_path):
    """D06: unevaluated confidence is omitted; evaluated-but-unscored is null."""
    record = {"record_id": "r1", "text": "x", "metadata_field_status": {}}
    create_unresolved_assertion(
        record, "speaker", evaluation_status="not_evaluated", method="m", reason="never asked",
    )
    create_unresolved_assertion(
        record, "target", evaluation_status="no_supported_value", method="m", reason="asked, nothing found",
    )
    project_record_assertions(record)
    statuses = record["metadata_field_status"]
    assert "confidence" not in statuses["speaker"]  # omitted, not a fake null
    assert "confidence" in statuses["target"] and statuses["target"]["confidence"] is None


def test_deterministic_assertion_default_is_unscored(tmp_path):
    """D07: a deterministic rule without a documented numerical basis reports
    no confidence; an explicit documented score is preserved."""
    record = {"record_id": "r1", "text": "x", "metadata_field_status": {}}
    unscored = create_deterministic_assertion(record, "region_type", "main_text", method="page_layout_rule")
    assert unscored.confidence is None
    scored = create_deterministic_assertion(record, "region_type", "main_text", method="page_layout_rule", confidence=0.92)
    assert scored.confidence == 0.92


def test_deterministic_assertion_rejects_reserved_field_names(tmp_path):
    """The R06 registry governs the deterministic creation seam like every other."""
    record = {"record_id": "r1", "text": "x", "metadata_field_status": {}}
    with pytest.raises(ValueError, match="source_document_id"):
        create_deterministic_assertion(record, "source_document_id", "X", method="test")


# ---------------------------------------------------------------------------
# Comparison strength: unavailable must not outrank or disqualify.
# ---------------------------------------------------------------------------


def _deterministic_record(method: str, confidence, value: str = "main_text") -> dict:
    status = {"status": "deterministic", "method": method, "reason": f"{method} selected {value}."}
    if confidence is not None:
        status["confidence"] = confidence
    return {
        "record_id": "r1",
        "text": "x",
        "metadata_field_status": {"region_type": status},
        "region_type": value,
    }


def _disagreeing_result(value: str = "paratext") -> dict:
    return {
        "metadata": {"region_type": value},
        "field_evidence": {"region_type": {"block_ids": ["b1"], "confidence": 0.9, "reason": "layout"}},
        "field_assessments": {"region_type": {"outcome": "supported", "needs_review": False, "confidence": 0.9, "reason": "different structure"}},
        "review_reason": "",
    }


def test_unscored_deterministic_candidate_is_not_outranked_by_the_model(tmp_path):
    """An unscored deterministic candidate has no comparison strength.

    Reading the missing score as a weak 0.0 would silently let the model's
    competing value replace it. The disagreement stays visible for review and
    the deterministic value remains selected.
    """
    out = _reconcile(tmp_path, _disagreeing_result(), record=_deterministic_record("page_layout_heuristic", None))
    assert out["region_type"] == "main_text"
    status = out["metadata_field_status"]["region_type"]
    assert status["reason_code"] == "deterministic_llm_disagreement"
    assert status["prefilled_candidate"] == "deterministic"
    assert status["auto_populated"] is False


def test_weak_scored_deterministic_candidate_can_still_be_outranked(tmp_path):
    """A documented weak score keeps its existing meaning: the model's more
    confident value may be pre-filled over it."""
    out = _reconcile(tmp_path, _disagreeing_result(), record=_deterministic_record("page_layout_heuristic", 0.5))
    assert out["region_type"] == "paratext"
    status = out["metadata_field_status"]["region_type"]
    assert status["prefilled_candidate"] == "llm" and status["auto_populated"] is True


def test_documented_weak_manifest_range_keeps_its_override(tmp_path):
    """manifest_page_range is documented as a weak structural method; its
    override does not depend on a comparison score."""
    out = _reconcile(tmp_path, _disagreeing_result(), record=_deterministic_record("manifest_page_range", None))
    assert out["region_type"] == "paratext"
    status = out["metadata_field_status"]["region_type"]
    assert status["prefilled_candidate"] == "llm" and status["auto_populated"] is True


def test_strong_structural_disagreement_never_replaces_the_structural_value(tmp_path):
    """A reviewer-defined structural value stays selected regardless of scores."""
    out = _reconcile(
        tmp_path, _disagreeing_result("main_text"),
        record=_deterministic_record("document_layout_rule", 0.1, value="paratext"),
    )
    # The model suggests main_text against a strong structural paratext: the
    # structural value remains, even though its score is low.
    assert out["region_type"] == "paratext"
    status = out["metadata_field_status"]["region_type"]
    assert status["reason_code"] == "deterministic_llm_disagreement"
    assert status["prefilled_candidate"] == "deterministic"


# ---------------------------------------------------------------------------
# Publication.
# ---------------------------------------------------------------------------


def test_publication_reports_unscored_instead_of_maximum(tmp_path):
    """An unscored attribution aggregate is published as null, never as 1.0."""
    record = {"record_id": "r1", "text": "x", "attribution_confidence": None}
    public = serialize_public_record(record)
    assert public["attribution_confidence"] is None
