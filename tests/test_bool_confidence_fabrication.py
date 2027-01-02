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

"""A model's boolean confidence is never a score.

Why: pydantic's lax mode coerces Python's ``True`` (an ``int`` subclass) into
``1.0``, so a model answering ``"confidence": true`` used to fabricate maximum
certainty at the response-model boundary — the exact false certainty D06's
confidence contract forbids. These tests pin the boundary fix (a boolean
reads as "not reported") and the enrichment behavior that follows from it.
How: schema tests validate the response models directly; the behavior test
fakes the LLM call and runs the real enrichment path (``_enrich_record``),
reusing the discourse-reply harness from test_confident_autofill.
"""

from __future__ import annotations

from pathlib import Path

from app.corpus.corpus_models import (
    BoundaryDecisionModel,
    FieldEvidenceModel,
    RecordFieldAssessmentModel,
)
from test_confident_autofill import (
    _discourse_reply,
    _enrich,
    _record,
    _release_chroma_state,  # noqa: F401 - autouse fixture, imported for isolation
)


def test_boolean_confidence_reads_as_unreported_at_every_response_boundary():
    """True is not a score: every model-output confidence boundary reads it as unreported.

    Pydantic's lax mode used to coerce True into 1.0 — maximum certainty the
    model never expressed. Each boundary now reads a boolean as if the model
    had not reported confidence: None for the score fields, and the
    boundary-decision model's own absent default (0.0). Genuine numeric
    scores are untouched, including the 0 and 1 endpoints (R10: endpoints
    arrive as scores, not as emptiness).
    """
    evidence = FieldEvidenceModel.model_validate({"block_ids": ["b1"], "confidence": True})
    assert evidence.confidence is None

    assessment = RecordFieldAssessmentModel.model_validate(
        {"confidence": True, "needs_review": False, "reason": "explicit", "outcome": "uncertain"}
    )
    assert assessment.confidence is None

    boundary = BoundaryDecisionModel.model_validate(
        {"after_block_id": "b1", "decision": "split", "confidence": True}
    )
    assert boundary.confidence == 0.0

    assert FieldEvidenceModel.model_validate({"confidence": 1}).confidence == 1.0
    assert FieldEvidenceModel.model_validate({"confidence": 0}).confidence == 0.0
    assert FieldEvidenceModel.model_validate({"confidence": 0.95}).confidence == 0.95


def test_boolean_confidence_is_treated_exactly_like_unreported_confidence(
    tmp_path: Path, monkeypatch
):
    """A model answering confidence=true reads exactly like a model that stayed silent.

    Before the fix, "confidence": true coerced to 1.0 at the execution sites
    and the field could auto-resolve on fabricated certainty. A boolean is
    not a score: enrichment must now produce the identical field state for
    ``true`` and for an explicit ``null`` — proposal visible, no autofill on
    fabricated confidence.
    """

    def reply_with(confidence: object) -> dict:
        reply = _discourse_reply(
            region_type="main_text",
            primary_text=True,
            discourse_role="analysis",
            speaker="Jacques Derrida",
        )
        reply["field_assessments"]["speaker"] = {
            "confidence": confidence,
            "needs_review": False,
            "reason": "model says explicit",
            "outcome": "supported_value",
        }
        reply["field_evidence"]["speaker"] = {
            "block_ids": ["b1"],
            "confidence": confidence,
            "reason": "speaker cue",
        }
        return reply

    bool_record = _enrich(tmp_path / "bool", monkeypatch, _record(), reply_with(True))
    null_record = _enrich(tmp_path / "null", monkeypatch, _record(), reply_with(None))

    assert bool_record["speaker"] == "Jacques Derrida"  # the proposal stays visible
    bool_status = bool_record["metadata_field_status"]["speaker"]
    assert bool_status == null_record["metadata_field_status"]["speaker"]
    assert bool_status["verification_status"] != "auto_resolved"
    assert bool_status["autofilled"] is False