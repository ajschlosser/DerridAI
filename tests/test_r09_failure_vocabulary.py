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

"""R09: a failed stage must not look like a completed evaluation.

An attempted operational failure — a timeout, a rejected schema, a crash —
leaves ``evaluation_failed`` on every field the family owed, with the
original failure visible. It is never conflated with a completed negative
(``no_supported_value``), a supported value, a reviewed absence, a skipped
decision, or a family that was never attempted. A completed retry supersedes
the marker with the conclusion the family actually reached.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_builder as cb  # noqa: E402
from app.corpus.corpus_llm_helpers import StructuredOutputError  # noqa: E402
from app.field_assertions import (  # noqa: E402
    confirm_absence,
    create_human_assertion,
    current_assertion_by_name,
    record_evaluation_failure,
)
from app.llm_failures import FailureDisposition  # noqa: E402
from test_metadata_stage_checkpoints import _install_minimal_build  # noqa: E402

TEXT = "Derrida discusses hospitality in his own writing."
REQUEST = {"provider": "ollama", "model": "test-model", "enrichment_mode": "deep"}


def _harness(tmp_path: Path):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = _install_minimal_build(repo)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    return repo, build, manager


def _record(record_id: str = "r1") -> dict:
    return {
        "record_id": record_id,
        "record_revision": 1,
        "text": TEXT,
        "text_length": len(TEXT),
        "source_asset_id": "asset-elephant",
        "source_block_ids": ["b1"],
        "source_spans": [{"block_id": "b1", "page": 1, "confidence": 1.0}],
    }


def _run(manager, build_id: str, record: dict, request: dict | None = None) -> dict:
    return manager._enrich_record(record, {}, request or REQUEST, build_id=build_id)


def _timeout_failure(_request, prompt, *, schema_name, **_kwargs):
    """The discourse family times out; every other family answers successfully."""
    if schema_name == "derridai_record_discourse":
        raise StructuredOutputError(
            "primary provider timed out", failures=["primary timed out"], timed_out=True,
        )
    return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}


def _settle_exhausted(record: dict) -> dict:
    """Pretend the automatic recovery budget is already spent: the next timeout settles as failed."""
    record.setdefault("metadata_execution_ledger", {})["discourse"] = {"automatic_recovery_attempts": 2}
    record["metadata_stage_status"] = {}
    return record


# ---------------------------------------------------------------------------
# T09: one family times out while a sibling succeeds.
# ---------------------------------------------------------------------------


def test_family_timeout_marks_owed_fields_and_never_infers_from_siblings(tmp_path):
    """A discourse timeout settles as failed while the sibling family completes.

    Every field the discourse family owed carries ``evaluation_failed`` with
    the original failure visible; the sibling's completed fields keep their
    own conclusions, and the record is never presented as complete.
    """
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    record = _settle_exhausted(_record())

    out = _run(manager, build["build_id"], record)

    stages = out["metadata_stage_status"]
    assert stages.get("discourse") == "failed"
    # The sibling completed on its own terms; its success says nothing about
    # the failed family, and the failed family's success is never inferred
    # from it.
    for field in ("discourse_role", "region_type", "primary_text", "speaker", "target"):
        assertion = current_assertion_by_name(out, field)
        assert assertion is not None, f"{field} lost its evaluation record entirely"
        assert assertion.evaluation_status == "evaluation_failed", field
        assert assertion.value_status == "unresolved" and assertion.value is None
        assert "provider_timeout" in assertion.reason or "timed out" in assertion.reason
        facts = assertion.legacy_metadata or {}
        assert facts.get("failure_family") == "discourse"
        assert facts.get("failure_code") == "provider_timeout"
    # The original failure stays visible in the ledger and the reviewer's
    # attention list, not only in the assertion.
    ledger_entry = out["metadata_execution_ledger"]["discourse"]
    assert ledger_entry["state"] == "failed"
    assert "timed out" in str(ledger_entry.get("error") or "")
    reasons = out.get("metadata_attention_reasons") or []
    assert any("timed out" in reason for reason in reasons)
    assert not out["metadata_complete"]
    assert "discourse_role" in out["metadata_incomplete_fields"]


def test_no_attempt_family_never_looks_evaluated(tmp_path):
    """A family that was never scheduled leaves its fields without any verdict.

    Compared against the failed family in the sibling test: no attempt is
    neither ``evaluation_failed`` nor a completed negative — the fields simply
    were not evaluated, and no conclusion may be invented for them.
    """
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    record = _record()

    out = _run(
        manager, build["build_id"], record,
        {"provider": "ollama", "model": "test-model", "enrichment_mode": "deep", "families": ["indexing"]},
    )

    assert "discourse" not in out["metadata_stage_status"]
    for field in ("discourse_role", "region_type", "primary_text"):
        assertion = current_assertion_by_name(out, field)
        assert assertion is None or assertion.evaluation_status in {"not_evaluated", "no_supported_value"}
        if assertion is not None:
            assert assertion.evaluation_status != "evaluation_failed"


def test_rejected_schema_marks_evaluation_failed_with_its_own_failure(tmp_path):
    """A schema-rejected answer is an operational failure with its own cause.

    The structured-output failure is terminal (its repair paths already ran),
    so the family settles as failed and the marker carries the rejection —
    distinctly from a timeout.
    """
    repo, build, manager = _harness(tmp_path)

    def rejecting(_request, prompt, *, schema_name, **_kwargs):
        if schema_name == "derridai_record_discourse":
            raise StructuredOutputError(
                "every provider role returned an unsupported schema",
                failures=["schema_invalid"],
                failure_details=[FailureDisposition("structured_output_invalid", "structured_output", False)],
            )
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    manager._chat_json = rejecting
    record = _record()
    out = _run(manager, build["build_id"], record)

    assert out["metadata_stage_status"].get("discourse") == "failed"
    assertion = current_assertion_by_name(out, "discourse_role")
    assert assertion is not None and assertion.evaluation_status == "evaluation_failed"
    assert "unsupported schema" in assertion.reason
    facts = assertion.legacy_metadata or {}
    assert facts.get("failure_code") == "structured_output_invalid"
    assert facts.get("failure_class") == "structured_output"


def test_cancellation_leaves_fields_unevaluated(tmp_path):
    """A cancelled run is the reviewer's decision, not a failed evaluation.

    The interruption propagates and the record keeps its prior state: no
    ``evaluation_failed`` marker is written for a family that was cancelled.
    """
    repo, build, manager = _harness(tmp_path)

    def cancelling(_request, prompt, *, schema_name, **_kwargs):
        if schema_name == "derridai_record_discourse":
            raise InterruptedError("build cancelled")
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    manager._chat_json = cancelling
    record = _record()
    with pytest.raises(InterruptedError):
        _run(manager, build["build_id"], record)

    for field in ("discourse_role", "region_type", "primary_text"):
        assertion = current_assertion_by_name(record, field)
        assert assertion is None or assertion.evaluation_status != "evaluation_failed"


def test_worker_crash_rerun_keeps_the_original_failure_visible(tmp_path):
    """A rerun of a previously settled failure carries the original cause.

    The first run's timeout settled the family as failed. The rerun must not
    flatten that into a generic "previously settled" summary: the marker and
    the review reason still carry the persisted error text and failure code,
    and the identical marker is not stacked twice.
    """
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    record = _settle_exhausted(_record())
    out = _run(manager, build["build_id"], record)
    marker = current_assertion_by_name(out, "discourse_role")
    assert marker is not None and marker.evaluation_status == "evaluation_failed"
    marker_id = marker.assertion_id

    # Rerun: the family is settled; nothing new is attempted for it.
    manager._chat_json = lambda *args, **kwargs: {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}
    rerun = _run(manager, build["build_id"], out)

    assertion = current_assertion_by_name(rerun, "discourse_role")
    assert assertion is not None and assertion.evaluation_status == "evaluation_failed"
    assert assertion.assertion_id == marker_id  # idempotent: no duplicate marker
    assert "primary provider timed out" in assertion.reason
    assert "provider_timeout" in assertion.reason
    reasons = rerun.get("metadata_attention_reasons") or []
    assert any("primary provider timed out" in reason for reason in reasons)


def test_valid_negative_supported_value_and_reviewed_absence_stay_distinct(tmp_path):
    """Completed conclusions are never written as failures, and failures never as conclusions.

    A family that evaluated and found no supported value produces
    ``no_supported_value``; a supported value produces ``value_supported``; a
    human-confirmed absence stays a human decision. None of them carries the
    operational ``evaluation_failed`` vocabulary.
    """
    repo, build, manager = _harness(tmp_path)

    def answering(_request, prompt, *, schema_name, **_kwargs):
        if schema_name == "derridai_record_discourse":
            return {
                "metadata": {"discourse_role": "analysis"},
                "field_evidence": {"discourse_role": {"block_ids": ["b1"], "confidence": 0.9, "reason": "span match"}},
                "field_assessments": {
                    "discourse_role": {"outcome": "supported", "needs_review": False, "confidence": 0.9, "reason": "The passage is the author's own discussion."},
                    "region_type": {"outcome": "no_supported_value", "needs_review": True, "confidence": None, "reason": "No region evidence applies."},
                },
                "review_reason": "",
            }
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    manager._chat_json = answering
    record = _record()
    out = _run(manager, build["build_id"], record)

    supported = current_assertion_by_name(out, "discourse_role")
    assert supported is not None and supported.evaluation_status == "value_supported"
    assert supported.value == "analysis"
    negative = current_assertion_by_name(out, "region_type")
    assert negative is not None and negative.evaluation_status == "no_supported_value"
    for field in ("discourse_role", "region_type", "primary_text"):
        assertion = current_assertion_by_name(out, field)
        if assertion is not None:
            assert assertion.evaluation_status != "evaluation_failed"

    # A human-confirmed absence is a decision, never an evaluation failure.
    repo2, build2, manager2 = _harness(tmp_path / "absence")
    manager2._chat_json = _timeout_failure
    absence_record = _settle_exhausted(_record("r-absent"))
    confirm_absence(absence_record, "discourse_role")
    out2 = _run(manager2, build2["build_id"], absence_record)
    absent = current_assertion_by_name(out2, "discourse_role")
    assert absent is not None
    assert absent.value_status == "confirmed_absent"
    assert absent.evaluation_status != "evaluation_failed"
    # The sibling fields still carry the failure marker.
    other = current_assertion_by_name(out2, "primary_text")
    assert other is not None and other.evaluation_status == "evaluation_failed"


def test_prior_authoritative_value_is_preserved_across_failure(tmp_path):
    """A failed family never replaces a reviewer-owned value or a deterministic one."""
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    record = _settle_exhausted(_record())
    create_human_assertion(record, "discourse_role", "analysis")
    record["discourse_role"] = "analysis"

    out = _run(manager, build["build_id"], record)

    preserved = current_assertion_by_name(out, "discourse_role")
    assert preserved is not None
    assert preserved.authority_status in {"human_confirmed", "human_override"}
    assert preserved.value == "analysis"
    assert preserved.evaluation_status != "evaluation_failed"
    # Fields the reviewer does not own still carry the failure.
    other = current_assertion_by_name(out, "primary_text")
    assert other is not None and other.evaluation_status == "evaluation_failed"


def test_retry_pending_family_is_marked_but_not_yet_a_review_conclusion(tmp_path):
    """A timeout with recovery scheduled marks the fields, defers the conclusion.

    The attempt genuinely failed, so the fields carry ``evaluation_failed``
    with the original failure — but the automatic recovery is still in
    progress, so the operational failure is not yet escalated as a scholarly
    review reason. A successful recovery supersedes the marker (see the retry
    tests); exhaustion settles the family as failed and the marker stands.
    """
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    record = _record()  # no exhausted recovery budget: the timeout schedules one

    out = _run(manager, build["build_id"], record)

    assert out["metadata_stage_status"].get("discourse") == "retry_pending"
    assertion = current_assertion_by_name(out, "discourse_role")
    assert assertion is not None and assertion.evaluation_status == "evaluation_failed"
    assert "timed out" in assertion.reason
    # The recovery is operationally owned: the failure is visible on the
    # fields and the ledger, but not as a reviewer conclusion reason.
    reasons = out.get("metadata_attention_reasons") or []
    assert not any("could not be validated" in reason for reason in reasons)
    ledger_entry = out["metadata_execution_ledger"]["discourse"]
    assert ledger_entry["state"] == "retry_pending"
    assert ledger_entry["retryable"] is True


def test_settled_skip_keeps_its_own_vocabulary(tmp_path):
    """A family the user settled as unresolved is a decision, not a failure.

    The recorded skip stays visible as such; its fields are never rewritten
    into the operational-failure vocabulary.
    """
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    build = repo.get_build(build["build_id"])
    build["metadata_settle_requested"] = True
    repo.save_build(build)
    record = _record()

    out = _run(manager, build["build_id"], record)

    assert out["metadata_stage_status"].get("discourse") == "skipped"
    for field in ("discourse_role", "region_type", "primary_text"):
        assertion = current_assertion_by_name(out, field)
        assert assertion is None or assertion.evaluation_status != "evaluation_failed"


# ---------------------------------------------------------------------------
# T09: retry.
# ---------------------------------------------------------------------------


def test_completed_retry_supersedes_the_failure_marker_with_its_value(tmp_path):
    """A retry that succeeds replaces the marker with the conclusion it reached.

    The new assertion is linked to the marker it supersedes, so the history
    shows the failure was replaced — not that it silently disappeared.
    """
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    record = _settle_exhausted(_record())
    out = _run(manager, build["build_id"], record)
    marker = current_assertion_by_name(out, "discourse_role")
    assert marker is not None and marker.evaluation_status == "evaluation_failed"

    def succeeding(_request, prompt, *, schema_name, **_kwargs):
        if schema_name == "derridai_record_discourse":
            return {
                "metadata": {"discourse_role": "analysis"},
                "field_evidence": {"discourse_role": {"block_ids": ["b1"], "confidence": 0.9, "reason": "span match"}},
                "field_assessments": {"discourse_role": {"outcome": "supported", "needs_review": False, "confidence": 0.9, "reason": "The passage is the author's own discussion."}},
                "review_reason": "",
            }
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    manager._chat_json = succeeding
    out["metadata_stage_status"]["discourse"] = "queued"
    out["metadata_execution_ledger"].pop("discourse", None)
    out["record_revision"] = 2
    retried = _run(manager, build["build_id"], out)

    assertion = current_assertion_by_name(retried, "discourse_role")
    assert assertion is not None
    assert assertion.evaluation_status != "evaluation_failed"
    assert assertion.value == "analysis"
    assert assertion.supersedes_assertion_id == marker.assertion_id
    # The family stayed silent about the other core fields: their markers
    # stand. Silence is never a negative result.
    for field in ("region_type", "primary_text"):
        other = current_assertion_by_name(retried, field)
        assert other is not None and other.evaluation_status == "evaluation_failed"


def test_completed_retry_supersedes_the_failure_marker_with_a_negative(tmp_path):
    """A retry that evaluates to no supported value replaces the marker too.

    The completed negative enters the history as what it is — an evaluation
    that found no supported value — and the operational failure behind it is
    no longer current.
    """
    repo, build, manager = _harness(tmp_path)
    manager._chat_json = _timeout_failure
    record = _settle_exhausted(_record())
    out = _run(manager, build["build_id"], record)
    marker = current_assertion_by_name(out, "discourse_role")
    assert marker is not None and marker.evaluation_status == "evaluation_failed"

    def concluding_negative(_request, prompt, *, schema_name, **_kwargs):
        if schema_name == "derridai_record_discourse":
            return {
                "metadata": {},
                "field_evidence": {},
                "field_assessments": {"discourse_role": {"outcome": "no_supported_value", "needs_review": True, "confidence": None, "reason": "The passage reports speech without assigning it."}},
                "review_reason": "",
            }
        return {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    manager._chat_json = concluding_negative
    out["metadata_stage_status"]["discourse"] = "queued"
    out["metadata_execution_ledger"].pop("discourse", None)
    out["record_revision"] = 2
    retried = _run(manager, build["build_id"], out)

    assertion = current_assertion_by_name(retried, "discourse_role")
    assert assertion is not None
    assert assertion.evaluation_status != "evaluation_failed"
    assert assertion.evaluation_status == "no_supported_value"
    assert assertion.supersedes_assertion_id == marker.assertion_id


# ---------------------------------------------------------------------------
# R06 registry respect + reserved-key safety.
# ---------------------------------------------------------------------------


def test_failure_marker_rejects_reserved_record_keys():
    """The R06 registry governs the new failure seam like every creation path."""
    record = _record()
    with pytest.raises(ValueError, match="source_document_id"):
        record_evaluation_failure(
            record, "source_document_id", family="discourse", reason="x",
        )


def test_failure_marking_skips_reserved_aggregate_keys_in_requested_fields(tmp_path):
    """A family contract naming reserved aggregate keys never crashes marking.

    ``requested_fields`` can list Record machinery keys (confidence
    aggregates). Those are not scholarly fields: the marker covers the real
    field and the reserved key is skipped, not asserted over.
    """
    repo, build, manager = _harness(tmp_path)
    record = _record()
    record["metadata_stage_status"] = {"discourse": "failed"}
    record["metadata_execution_ledger"] = {
        "discourse": {
            "state": "failed", "error": "boom", "failure_code": "provider_timeout",
            "failure_class": "timeout", "retryable": False,
            "requested_fields": ["discourse_role", "attribution_confidence"],
        },
    }
    manager._chat_json = lambda *args, **kwargs: {"metadata": {}, "field_evidence": {}, "field_assessments": {}, "review_reason": ""}

    out = _run(manager, build["build_id"], record)

    assertion = current_assertion_by_name(out, "discourse_role")
    assert assertion is not None and assertion.evaluation_status == "evaluation_failed"
    assert current_assertion_by_name(out, "attribution_confidence") is None
