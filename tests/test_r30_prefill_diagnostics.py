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

"""R30: memory prefill reports similarity as a diagnostic, never as confidence.

Exemplar similarity (``1 / (1 + distance)``), the supporting-exemplar count,
the similarity threshold and the conflict margin are method diagnostics. No
independent confidence method is approved for prefill, so neither the
assertion nor its evidence carries a score, and the downstream indexing
shortcut reads the diagnostics instead of a confidence proxy.

Declared precision: hint similarities round to 3 decimals; the assertion's
``memory_prefill`` diagnostics round to 6 (0.892857 for distance 0.12,
0.952381 for distance 0.05).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import memory_prefill as mp  # noqa: E402
from app.corpus.corpus_metadata_enrichment_execution import (  # noqa: E402
    _field_has_strong_memory_prefill,
)
from app.field_assertions import (  # noqa: E402
    create_human_assertion,
    create_memory_assertion,
    current_assertion_by_name,
)
from app.metadata.metadata_schema import default_schema  # noqa: E402
from test_memory_prefill import (  # noqa: E402
    BLOCKS,
    ROLE_A,
    ROLE_B,
    FakeIndex,
    meta,
    records,
    run,
)

# similarity = 1 / (1 + distance)
ONE_HIT_012 = 1 / 1.12        # 0.892857...
TWO_HITS_005 = 1 / 1.05       # 0.952381...


# ---------------------------------------------------------------------------
# T30: the three retrieval shapes.
# ---------------------------------------------------------------------------


def test_one_hit_at_012_is_only_a_hint():
    """One supporting exemplar never pre-fills, whatever its similarity.

    The hint reports the retrieval diagnostic (similarity at hint precision);
    no assertion — and no confidence — is created.
    """
    record, summary = run([(meta("discourse_role", ROLE_A, "b-old", "x1"), 0.12)])
    assert summary["prefilled"] == 0
    assert current_assertion_by_name(record, "discourse_role") is None
    hint = record["memory_hints"]["discourse_role"][0]
    assert hint["value"] == ROLE_A and hint["support"] == 1
    assert hint["similarity"] == round(ONE_HIT_012, 3) == 0.893


def test_two_agreeing_hits_at_012_prefill_with_declared_precision():
    """Two distinct records agreeing at distance 0.12 pre-fill.

    The assertion carries the similarity diagnostic at six-decimal precision
    (0.892857) and no confidence: the mean similarity is not a score of
    certainty.
    """
    record, summary = run([
        (meta("discourse_role", ROLE_A, "b-old", "x1"), 0.12),
        (meta("discourse_role", ROLE_A, "b-old", "x2"), 0.12),
    ])
    assert summary["prefilled"] == 1
    assertion = current_assertion_by_name(record, "discourse_role")
    assert assertion is not None and assertion.value == ROLE_A
    assert assertion.confidence is None
    diagnostics = (assertion.legacy_metadata or {})["memory_prefill"]
    assert diagnostics["similarity"] == round(ONE_HIT_012, 6) == 0.892857
    assert diagnostics["support"] == 2
    evidence = record["metadata_evidence"]["discourse_role"]
    assert evidence["confidence"] is None


def test_two_hits_at_005_report_their_own_precision():
    """The same diagnostics at distance 0.05: similarity 0.952381."""
    record, summary = run([
        (meta("discourse_role", ROLE_A, "b-old", "x1"), 0.05),
        (meta("discourse_role", ROLE_A, "b-old", "x2"), 0.05),
    ])
    assert summary["prefilled"] == 1
    assertion = current_assertion_by_name(record, "discourse_role")
    assert assertion.confidence is None
    diagnostics = (assertion.legacy_metadata or {})["memory_prefill"]
    assert diagnostics["similarity"] == round(TWO_HITS_005, 6) == 0.952381
    assert diagnostics["best_similarity"] == round(TWO_HITS_005, 6)


# ---------------------------------------------------------------------------
# T30: consensus boundaries stay unlabelled diagnostics.
# ---------------------------------------------------------------------------


def test_a_near_rival_keeps_the_decision_a_hint():
    """A rival value nearly as close blocks the pre-fill; both stay hints.

    The conflict margin is reported as a diagnostic constant, never converted
    into a confidence gap.
    """
    record, summary = run([
        (meta("discourse_role", ROLE_A, "b-old", "x1"), 0.05),
        (meta("discourse_role", ROLE_A, "b-old", "x2"), 0.05),
        (meta("discourse_role", ROLE_B, "b-old", "x3"), 0.04),
    ])
    assert summary["prefilled"] == 0
    assert current_assertion_by_name(record, "discourse_role") is None
    assert len(record["memory_hints"]["discourse_role"]) == 2


def test_thresholds_are_reported_as_diagnostics_not_confidence():
    """The decision thresholds travel with the assertion as method facts."""
    record, _ = run([
        (meta("discourse_role", ROLE_A, "b-old", "x1"), 0.05),
        (meta("discourse_role", ROLE_A, "b-old", "x2"), 0.05),
    ])
    assertion = current_assertion_by_name(record, "discourse_role")
    diagnostics = (assertion.legacy_metadata or {})["memory_prefill"]
    assert diagnostics["similarity_threshold"] == max(mp.OBVIOUS_SIMILARITY, 0.0)
    assert diagnostics["conflict_margin"] == mp.CONFLICT_MARGIN
    assert "confidence" not in diagnostics
    assert "mean similarity" in assertion.reason  # the reason labels similarity honestly


def test_invalid_values_and_absence_precedents_never_create_scored_state():
    """Out-of-vocabulary values and absence precedents produce no scored assertion."""
    record, summary = run([
        (meta("discourse_role", "invented_role", "b-old", "x1"), 0.05),
        (meta("discourse_role", "invented_role", "b-old", "x2"), 0.05),
    ])
    assert summary["prefilled"] == 0
    assert current_assertion_by_name(record, "discourse_role") is None

    record, summary = run([(meta("discourse_role", None, "b-old", "x1", kind="absence"), 0.05)])
    assert summary["prefilled"] == 0
    assertion = current_assertion_by_name(record, "discourse_role")
    assert assertion is None or assertion.confidence is None


def test_prior_reviewer_selection_is_never_replaced():
    """A value a reviewer owns is preserved; prefill adds no competing score."""
    record = records()[0]
    create_human_assertion(record, "discourse_role", ROLE_B)
    record["discourse_role"] = ROLE_B
    summary = mp.prefill_records(
        [record], BLOCKS, default_schema(),
        FakeIndex([(meta("discourse_role", ROLE_A, "b-old", "x1"), 0.05), (meta("discourse_role", ROLE_A, "b-old", "x2"), 0.05)]),
        build_id="b-new",
    )
    assert summary["prefilled"] == 0
    assert record["discourse_role"] == ROLE_B
    preserved = current_assertion_by_name(record, "discourse_role")
    assert preserved is not None and preserved.authority_status in {"human_confirmed", "human_override"}
    assert preserved.value == ROLE_B


# ---------------------------------------------------------------------------
# T30: the downstream indexing shortcut reads diagnostics, not confidence.
# ---------------------------------------------------------------------------


def _strong_record(**diagnostics):
    record = {"record_id": "r1", "record_revision": 1, "text": "x", "metadata_field_status": {}}
    create_memory_assertion(
        record, "topics", ["hospitality"], schema=default_schema(),
        reason="Two reviewed precedents agree.",
        evidence=[{"block_ids": ["b1"], "confidence": None, "reason": "memory match"}],
        legacy_metadata={"memory_prefill": diagnostics} if diagnostics else None,
    )
    record["topics"] = ["hospitality"]
    return record


def test_indexing_shortcut_reads_diagnostics_not_confidence():
    """The shortcut qualifies on similarity + support, never on a score.

    A high confidence without the diagnostics does not qualify (there is no
    approved confidence method to read); weak similarity or single-record
    support does not qualify either.
    """
    strong = _strong_record(
        similarity=0.95, best_similarity=0.95, support=2,
        similarity_threshold=0.88, conflict_margin=0.05, exemplar_ids=["m1", "m2"],
    )
    assert _field_has_strong_memory_prefill(strong, "topics") is True

    confident_but_undocumented = {"record_id": "r1", "record_revision": 1, "text": "x", "metadata_field_status": {}}
    create_memory_assertion(
        confident_but_undocumented, "topics", ["hospitality"], schema=default_schema(),
        confidence=0.99, reason="confident", evidence=[{"block_ids": ["b1"], "confidence": 0.99, "reason": "m"}],
    )
    confident_but_undocumented["topics"] = ["hospitality"]
    assert _field_has_strong_memory_prefill(confident_but_undocumented, "topics") is False

    weak_similarity = _strong_record(similarity=0.5, best_similarity=0.5, support=2, similarity_threshold=0.88, conflict_margin=0.05, exemplar_ids=["m1", "m2"])
    assert _field_has_strong_memory_prefill(weak_similarity, "topics") is False

    single_support = _strong_record(similarity=0.95, best_similarity=0.95, support=1, similarity_threshold=0.88, conflict_margin=0.05, exemplar_ids=["m1"])
    assert _field_has_strong_memory_prefill(single_support, "topics") is False
