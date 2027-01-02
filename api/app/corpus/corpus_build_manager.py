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

"""The Corpus Builder build manager: one build's orchestration, source to publication.

PdfCorpusBuildManager owns a build's lifecycle: preparation (source
selection, text cleanup, noise assessment, synthetic pagination), the
document-intelligence and segmentation passes, metadata-enrichment
scheduling, review-state reconciliation, exports and publication. Its
behavior is deliberately spread across nine mixin modules (build
lifecycle, editorial memory, manifest workflow, operations, review
actions, enrichment reruns, schema profiles, segmentation execution and
metadata-enrichment execution); the class body here holds the core
orchestration that coordinates them.

Moved verbatim out of corpus_builder.py, which keeps the manager and its
compatibility exports (SemanticProjectionUnavailable,
PUBLICATION_SCHEMA_VERSION) importable from the facade. Persistence lives
in corpus_repository; deterministic text cleanup in corpus_text_cleanup.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
import zipfile
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..autonomous import Policy as AutonomousPolicy
from ..celf_conformance import (
    PUBLICATION_SCHEMA_VERSION,
    build_conformance_claim_package,
    evaluate_celf_conformance,
)
from ..concurrency import (
    PROVIDER_CONCURRENCY_CEILING,
    bounded_as_completed,
    capacity_coordinator,
    provider_capacity_key,
    provider_limit,
)
from ..config import settings
from ..derridai_ledger import write_jsonl_zst
from ..document_intelligence import (
    DEFAULT_DOCUMENT_NLP_PROVIDER,
    DOCUMENT_INTELLIGENCE_VERSION,
    analyze_document,
    booknlp_health_identity,
    booknlp_url_for,
    document_text_for_records,
    project_annotations_to_records,
)
from ..enrichment_cycles import GlobalLearningStore
from ..enrichment_ledger import (
    ACCEPTED,
    BLIND_LABEL,
    CORRECTED,
    REJECTED,
    UNRESOLVED,
    EnrichmentLedger,
)
from ..error_severity import severity as error_severity
from ..field_assertions import (
    create_unresolved_assertion,
    current_assertion_by_name,
    migrate_record_assertions,
    project_record_assertions,
)
from ..language_segmentation import (
    ends_sentence_text,
    starts_mid_sentence_text,
)
from ..language_segmentation import (
    profile_metadata as language_segmentation_profile,
)
from ..llm_failures import (
    FailureDisposition,
    failure_disposition,
)
from ..llm_transport import chat_complete
from ..memory_prefill import prefill_records
from ..metadata.metadata_exemplar_projection import (
    dirty_metadata_exemplar_build_ids,
    project_build_metadata_exemplars,
    record_projection_result,
)
from ..metadata.metadata_exemplar_retrieval import ChromaMetadataExemplarIndex
from ..metadata.metadata_failure_recovery import (
    next_record_recovery_delay,
    pending_recovery_families,
    queue_due_recoveries,
)
from ..metadata.metadata_schema import MetadataSchema
from ..metadata.metadata_schema_store import SchemaStore
from ..models import (
    WorkMetadataRequest,
    WorkMetadataSeed,
)
from ..nlp_annotations import (
    ANNOTATION_VERSION,
    _engine_version,
    _model_name,
    _model_version,
    _schema_fingerprint,
    annotate_record,
    annotation_run_summary,
    annotations_current,
    language_code,
    text_digest,
)
from ..operation_events import (
    note_record_metadata,
    note_resource_changed,
)
from ..persistence_errors import PersistenceBusyError
from ..pipelines.corpus_document_manifest import DocumentManifestSession
from ..pipelines.corpus_page_markers import PageMarkerChoiceSession
from ..pipelines.corpus_text_noise import TextNoiseSession
from ..pipelines.corpus_text_touchup import TextTouchupSession
from ..record_semantic_map import semantic_index
from ..reviewer_context import current_reviewer
from ..run_guidance import find_guidance_matches
from ..semantic_content_graph import (
    build_semantic_content_graph,
    semantic_content_graph_view,
)
from ..semantic_identity import SEMANTIC_IDENTITY_VERSION, ValueEquivalenceResult
from ..semantic_identity_registry import (
    SemanticIdentityRegistry,
    compare_field_values,
    registry_for_record,
)
from ..semantic_identity_store import (
    build_registry,
    review_registry,
)
from ..sentence_boundaries import snap_boundaries_to_sentences
from ..source.source_embeddings import SourceEmbeddingProjection
from ..source.source_quality import page_source_quality_report
from ..structured_completion import (
    StructuredAttemptContext,
    StructuredAttemptOutcome,
    StructuredCompletionError,
    complete_structured_json,
)
from ..system_store import system_store
from ..text_noise import (
    DEFAULT_NOISE_THRESHOLD,
    TEXT_NOISE_LLM_PROMPT,
    TEXT_NOISE_PROMPT_VERSION,
    TextNoiseLlmResult,
    fuse_record_noise,
    should_ask_llm,
)
from ..text_noise import (
    annotate_records as annotate_text_noise,
)
from .corpus_build_lifecycle import BuildLifecycleMixin
from .corpus_citations import _citation_strings
from .corpus_editorial_memory import EditorialMemoryMixin
from .corpus_enrichment_helpers import (
    _initial_enrichment_operation,
    _merge_enrichment_snapshot,
    _merge_preparation_snapshot,
    _metadata_family_states,
    _record_source_matches,
    _semantic_atoms,
)
from .corpus_enrichment_reruns import EnrichmentRerunsMixin
from .corpus_extraction import (
    _apply_synthetic_record_pages,
    _can_use_synthetic_record_pages,
    _one_record_per_estimated_page,
)
from .corpus_llm_helpers import (
    StructuredOutputError,
    _context_window,
    _generation_options,
    _llm_config,
    _provider_roles,
    _sanitize_touchup_output,
    _stage_limits,
    _stage_timeouts,
    provider_role_blocks,
)
from .corpus_manifest_workflow import ManifestWorkflowMixin
from .corpus_metadata_enrichment_execution import MetadataEnrichmentExecutionMixin
from .corpus_models import (
    DocumentManifestModel,
    PageMarkerChoiceModel,
    TextTouchupResponseModel,
)
from .corpus_operations import OperationsMixin
from .corpus_pipeline import (
    BuildScope,
    select_source_pages,
)
from .corpus_publication import (
    build_text_touchup_prompt,
    mark_unreviewed_publication,
    provenance_warnings,
    publication_blocker,
    publishable_records,
    serialize_public_record,
    validate_publication_record,
    warning_key,
)
from .corpus_record_quality import (
    _record_extraction_quality_issues,
    _trash_quality_report,
    iso_now,
)
from .corpus_record_restructure import (
    normalize_source_units,
    reconcile_recoverable_source_unit_references,
    reconcile_redundant_active_source_roots,
    repair_record_source_topology,
    synchronize_record_source_projection,
)
from .corpus_repository import (
    PdfCorpusRepository,
    RecordStateConflict,
    _atomic_replace,
)
from .corpus_review_actions import (
    ReviewActionsMixin,
    _serialize_record_mutation,
)
from .corpus_review_aggregates import record_review_aggregate
from .corpus_review_state import (
    _decorate_review_state,
    _effective_disposition,
    _enforce_review_invariants,
    _metadata_enrichment_finished,
    _queue_counts,
    _sync_record_metadata_state,
)
from .corpus_reviewer_helpers import (
    _present_for_reviewer,
    _scrub_canonical_transport,
)
from .corpus_schema_profile import SchemaProfileMixin
from .corpus_segmentation import (
    _apply_manifest_metadata,
    _construct_records,
    _manifest_main_text_blocks,
    _mark_segmentation_review,
    _record_sizing_policy,
    _topology_quality_report,
    _topology_sanity,
)
from .corpus_segmentation_execution import BuildSegmentationExecutionMixin
from .corpus_text_cleanup import (
    TEXT_CLEANUP_RULES,
    apply_automatic_text_cleanup,
)
from .stage_cache import (
    POLICY_REUSE,
    POLICY_SCRATCH,
    LayerKeyRequest,
    ModelIdentity,
    PublishEntry,
    StageCacheClient,
    build_layer_key,
    get_stage_store,
    merge_stage_cache_summaries,
    tag_model_identity,
)

# PUBLICATION_SCHEMA_VERSION is defined in ..celf_conformance — the single source
# of truth for the publication-format contract version, quoted by every
# conformance report and publication manifest — and is re-exported here so the
# corpus_builder facade keeps it importable (cELF remediation R15).
logger = logging.getLogger(__name__)

# Telemetry coalescing (plan §7 W1, increment I3 stage 2). build.json is rewritten
# wholesale on nearly every build-path event; the plan splits those writes into a
# synchronous class (warnings, stage/workflow transitions, cancel/pause
# acknowledgment, resume-critical fields, milestones, terminal state — visible
# failure and durable-state semantics ride on them) and a bufferable class
# (disposable progress and recoverable counters — understating them by at most one
# flush interval on a crash is an accepted trade).
#
# The allowlist below is deliberately closed: any key not listed here (including
# dynamic keys from `**updates`-style call sites) routes synchronously, so a
# misclassification costs a write, never a silently buffered synchronous field.
# Every listed field was verified display-only or telemetry-only: no control-flow
# reader consumes them (workflow derivations recompute at each write, after the
# buffered values are applied, so disk always holds a consistent pair).
_BUFFERABLE_BUILD_FIELDS = frozenset({
    "progress",
    "preparation_merge_total",
    "preparation_merge_completed",
    "document_intelligence_total",
    "document_intelligence_annotated",
    "document_intelligence_phase",
    "boundary_candidates_completed",
    "boundary_candidate_count",
    "metadata_last_progress_at",
    "metadata_enriched_count",
    "metadata_enrichment_total",
    "metadata_total",
    "metadata_concurrency",
    "metadata_recovery_pending",
    "metadata_recovery_wait_seconds",
})
# Deliberately NOT bufferable, although they look like counters: the
# metadata_tasks_* bucket counters and metadata_active_tasks list are computed
# as absolute values from unlocked disk reads inside the family-checkpoint
# callbacks (_persist_build_metadata_stage), which rely on their own previous
# write being durable before the next callback reads (read-your-writes).
# Buffering them would let a later callback compute from a stale value and
# lose the earlier transition (last-write-wins would overwrite it). The
# plan's bufferable reference for "metadata task counters" is the per-record
# completion update (metadata_enriched_count & co.), which computes from
# loop-local values and is safe; the bucket counters stay synchronous.

# Build statuses whose write ends the run. A flush landing after one of them
# discards the buffer: terminal states win, and metric increments from attempts
# completing after the terminal write are an explicitly accepted drop (plan §7
# W1 post-terminal counter policy).
#
# awaiting_review is deliberately NOT in this set: it ends the automated run,
# but the review phase is interactive work with a live provider — boundary
# adjudication, reviewer-evidence suggestions, and other review-phase calls
# run model calls attributed to the build while the status is awaiting_review.
# Before telemetry buffering existed, every increment persisted regardless of
# status; treating awaiting_review as terminal-for-flush made those
# review-phase calls systematically invisible. Restoring them keeps the
# pre-buffering contract without resurrecting anything: a flush writes only
# the folded telemetry fields (status/stage are never written by _update with
# empty changes, and the cancelling guard only fires for queued/running), so
# no late flush can move the build out of its review state. Increments from
# genuinely terminated runs carry cancelled/failed/interrupted, where the
# accepted drop still applies.
_TERMINAL_BUILD_STATUSES = frozenset({"cancelled", "failed", "interrupted"})

# While bufferable-only updates accumulate, the manager-owned flush timer lands
# them: each buffer's deadline is one interval after its first store, and the
# timer waits for the earliest pending deadline (F17), so nothing pending waits
# longer than this cadence. The frontend re-fetches at >=700 ms intervals plus a
# 30 s reconcile, so a ~2 s progress cadence is invisible to reviewers (plan §7 W1).
_TELEMETRY_FLUSH_INTERVAL_SECONDS = 2.0



class SemanticProjectionUnavailable(RuntimeError):
    """A semantic scope exists but could not be stabilized for this read.

    A concurrent writer advanced the build's semantic generation between
    materialization and validation, so the freshly written projection row is
    already one generation behind. The read is retryable; the Record/build/node
    is not missing, and callers must not translate this into a 404.
    """

    def __init__(self, build_id: str, scope_type: str, scope_id: str) -> None:
        super().__init__(
            f"Semantic projections for {scope_type} '{scope_id}' (build '{build_id}') "
            "are being rebuilt; retry shortly."
        )
        self.build_id = build_id
        self.scope_type = scope_type
        self.scope_id = scope_id


def _effective_stage_cache_policy(build: dict[str, Any]) -> tuple[str, bool]:
    """Resolve a build's stage-cache policy from its persisted state (plan §5, §4.11).

    Precedence is deterministic and documented: the canonical persisted
    location is ``build["request"]["stage_cache_policy"]`` — where
    ``ManifestWorkflowMixin.create`` persists the validated public request,
    and therefore where every production creation path (the API router and
    the headless runner) writes it. The legacy top-level
    ``build["stage_cache_policy"]`` is honored only as a backward-compatible
    fallback for externally produced or legacy artifacts; no production
    writer ever used the top-level key. The first location holding a valid
    policy wins.

    Returns ``(effective_policy, invalid_persisted_value)``. A missing policy
    defaults to the product default ("reuse", decision 1) without marking
    anything invalid. A persisted-but-invalid value with no valid value
    anywhere is build corruption: it is reported so the caller can warn and
    degrade to the default rather than failing the build (§4.8 — cache
    machinery failures never fail the build, and ``StageCacheClient`` would
    otherwise raise on an unknown policy).
    """
    request = build.get("request") if isinstance(build.get("request"), dict) else {}
    invalid = False
    for candidate in (request.get("stage_cache_policy"), build.get("stage_cache_policy")):
        if candidate is None:
            continue
        policy = str(candidate)
        if policy in (POLICY_REUSE, POLICY_SCRATCH):
            return policy, False
        invalid = True
    return POLICY_REUSE, invalid


def metric_stage_of(schema_name: str) -> str:
    """Which part of a build a model call belongs to, for words in the UI."""
    return (
        "manifest" if "manifest" in schema_name else
        "segmentation" if ("boundar" in schema_name or "segment" in schema_name or "reconciliation" in schema_name) else
        "metadata" if "record_" in schema_name else
        "other"
    )


def annotate_boundary_suspects(
    records: list[dict[str, Any]],
    language: str | None = None,
) -> int:
    """Flag likely sentence/quotation cuts without assuming Latin lowercase rules."""

    def record_language(record: dict[str, Any]) -> str | None:
        values = record.get("region_language")
        if isinstance(values, list):
            cleaned = [str(value).strip() for value in values if str(value).strip()]
            if len(cleaned) == 1:
                return cleaned[0]
        elif isinstance(values, str) and values.strip():
            return values.strip()
        return language

    count = 0
    for left, right in zip(records, records[1:]):
        lt = str(left.get("text") or "").rstrip()
        rt = str(right.get("text") or "").lstrip()
        if not lt or not rt:
            continue
        incomplete_left = not ends_sentence_text(lt, record_language(left))
        continuation_right = starts_mid_sentence_text(rt, record_language(right))
        open_quote = (
            (lt.count('"') % 2 == 1)
            or (lt.count("“") > lt.count("”"))
            or (lt.count("「") > lt.count("」"))
            or (lt.count("『") > lt.count("』"))
            or (lt.count("«") > lt.count("»"))
        )
        if incomplete_left and (continuation_right or open_quote):
            reason = "Possible sentence/quotation continuation across this record boundary."
            for row, edge in ((left, "end"), (right, "start")):
                flags = list(row.get("boundary_quality_issues") or [])
                flags.append({"code": "boundary_suspect", "edge": edge, "reason": reason})
                row["boundary_quality_issues"] = flags
                row["needs_review"] = True
                if (
                    not row.get("review_reason")
                    or str(row.get("review_reason")).lower() == "pending human review."
                ):
                    row["review_reason"] = reason
            count += 1
    return count



# The document-manifest stage's response-contract identity (plan §4.3): the schema
# name the provider call declares and the response model that validates it. Both are
# key inputs — a contract change is a miss, never a reinterpretation.
# v2 (Q27/D20): the response contract gained `translation_method`. The version bump
# is the cache-invalidation device: a proposal computed before the method question
# existed must miss rather than be reused as if it had asked about it. Old payloads
# still validate against the current model (the field is additive; a missing value
# stays None), but reusing them would silently stop asking the method question for
# every already-cached document.
_DOCUMENT_MANIFEST_SCHEMA = "derridai-document-manifest-v2"


def _manifest_layer_identity(request: dict[str, Any]) -> ModelIdentity:
    """The resolved tag-level model identity of the manifest call (§4.4).

    Mirrors the boundary layer's identity helper: it binds the RESOLVED provider /
    model / base URL / profile id / model-version label, canonically joined, so two
    configurations resolving to the same model share a layer. (The boundary layer
    carries an identical helper in ``corpus_segmentation_execution``; the logic is
    duplicated per stage rather than shared so each stage's key derivation stays
    local and independently testable. Digest discovery is not landed — tag-only.)
    """
    provider, model, base_url, _api_key, _generation = _llm_config(request)
    return tag_model_identity(
        provider,
        base_url,
        model,
        provider_profile_id=str(request.get("provider_profile_id") or ""),
        model_version=str(request.get("model_version") or ""),
    )


def _manifest_pipeline_identity(request: dict[str, Any]) -> dict[str, Any] | None:
    """The reuse-comparable identity of the document-manifest pipeline, or None.

    The manifest analogue of ``corpus_segmentation_execution._stable_pipeline_identity``:
    it resolves the ``corpus_document_manifest`` pipeline and returns the subset that
    says "the same pipeline" (feature, id, version, resolved hash), excluding the
    per-run trace id and stage paths. None means the pipeline could not be resolved on
    this pass, in which case the manifest layer is neither consulted nor published (no
    certification, no equivalence) and the call falls through to its embedded-metadata
    fallback as it does today.
    """
    try:
        from ..pipelines.corpus_document_manifest import DOCUMENT_MANIFEST_FEATURE
        from ..pipelines.execution_resolution import resolve_execution_pipeline
        from ..pipelines.models import PipelineDefinition
        from ..pipelines.service import pipeline_hash

        resolved = resolve_execution_pipeline(DOCUMENT_MANIFEST_FEATURE, request)
        pipeline = PipelineDefinition.model_validate(resolved["pipeline"])
        return {
            "feature": DOCUMENT_MANIFEST_FEATURE,
            "pipeline_id": pipeline.pipeline_id,
            "pipeline_version": pipeline.version,
            "pipeline_hash": str(resolved.get("pipeline_hash") or pipeline_hash(pipeline)),
        }
    except Exception:  # noqa: BLE001 - an unavailable pipeline is a runtime state, reported as a miss below
        return None


def _manifest_layer_key(
    request: dict[str, Any],
    *,
    media_kind: str,
    metadata: dict[str, Any],
    filename: str,
    reviewed_layout: dict[str, Any],
    sample_text: str,
    pipeline: dict[str, Any],
) -> str:
    """One document's cross-build manifest-proposal key (plan §4.3).

    The key covers everything the prompt actually renders — the media kind, the
    embedded metadata, the filename, the reviewer-confirmed layout, and the strategic
    whole-document sample — plus the stage limit, the full generation options, the
    provider role blocks, and the pipeline certification. The sample digest is the
    right granularity for the sampled text: it binds what the computation actually
    sees, so the sampling budgets only matter through their rendered effect. The
    filename IS rendered into the prompt, so it is bound here (the four §8 matrix
    columns' filename-insensitivity is a different concern). The human-confirmed
    manifest itself is never a layer — only the machine proposal is cacheable, and its
    guidance/layout dependency is bound through digests, never stored (§4.7).
    """
    limits = _stage_limits(request)
    inputs: dict[str, Any] = {
        "media_kind": str(media_kind or ""),
        "metadata_sha256": hashlib.sha256(
            json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest(),
        "filename": str(filename or ""),
        "reviewed_layout_sha256": hashlib.sha256(
            json.dumps(reviewed_layout, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest(),
        "sample_text_sha256": hashlib.sha256(str(sample_text or "").encode("utf-8")).hexdigest(),
        "manifest_num_predict": int(limits["manifest_num_predict"]),
        "response_model": f"{DocumentManifestModel.__module__}.{DocumentManifestModel.__qualname__}",
        "generation": _generation_options(request).model_dump(mode="json"),
        "provider_roles": provider_role_blocks(request),
    }
    return build_layer_key(
        LayerKeyRequest(
            stage="document_manifest",
            contract_versions={"document_manifest_response_schema": _DOCUMENT_MANIFEST_SCHEMA},
            inputs=inputs,
            model_identity=_manifest_layer_identity(request),
            # The pipeline version is an int; the key derivation requires named,
            # non-empty string values. Stringifying is lossless for certification.
            pipeline={key: str(value) for key, value in pipeline.items()},
        )
    )


def _manifest_layer_payload(payload: bytes) -> dict[str, Any] | None:
    """Install-gate validation of a consulted manifest payload (§4.6).

    A hit skips the model call, never the validation: the payload must parse and
    validate against the current ``DocumentManifestModel``. Anything else is a safe
    miss — the caller computes fresh. The deterministic post-processing (embedded
    author, start-page inference, reviewed layout, media rules, ingest metadata) is
    destination-side and is re-applied by the consuming build regardless of hit or
    miss; only the raw machine proposal is cached.
    """
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    try:
        return DocumentManifestModel.model_validate(parsed).model_dump(mode="json")
    except Exception:  # noqa: BLE001 - a payload outside the current contract is a safe miss
        return None


# --- I7: the deterministic NLP stages' cross-build layers (plan §4.3, §13 I7) -----
#
# Document Intelligence and the per-Record NLP annotation pass are deterministic
# local computations (a spaCy pipeline or a BookNLP worker), NOT pipeline-execution
# tasks: there is no pipeline certification to bind. Their layers therefore bind an
# ENGINE identity in the key inputs instead, and publish a tag-only model identity
# purely for ledger disclosure. Reuse is decided deterministically by the key; the
# consult passes ``current_identity=None`` so the identity evaluator never fabricates
# a generation-model comparison that does not exist for these stages.


def _nlp_effective_language(record: dict[str, Any], language: str) -> str:
    """The language code the annotation pass actually uses for one Record.

    Mirrors ``annotate_record``: the manifest language when it resolves, else the
    first resolvable region language on the Record. Binding anything else would
    fragment the key from the payload the engine produces.
    """
    languages = record.get("region_language") if isinstance(record.get("region_language"), list) else []
    return language_code(language) or next(
        (code for code in (language_code(value) for value in languages) if code), ""
    )


def _nlp_engine_identity(code: str) -> dict[str, str]:
    """The installed NLP engine identity an annotation runs through (§4.3).

    Mirrors the fields ``annotate_record`` stamps and ``annotations_current``
    compares: the spaCy library version, the effective model name and its
    distribution version, and the semantic-identity version. These are cheap,
    memoized local lookups — no model inference — so the key can bind them before
    the annotation runs.
    """
    model = _model_name(code) or ""
    return {
        "engine": "spacy",
        "engine_version": _engine_version(),
        "model": model,
        "model_version": _model_version(model),
        "semantic_identity_version": str(SEMANTIC_IDENTITY_VERSION),
    }


def _nlp_layer_model_identity(code: str) -> ModelIdentity:
    """The row-disclosure model identity for an NLP annotation layer (§4.4).

    A local spaCy engine, not a generation model: there is no digest/profile chain
    to establish. The identity discloses the engine tag the layer was produced
    under; the key's engine inputs decide reuse, so consult passes no current
    identity to compare against.
    """
    return tag_model_identity("spacy", None, _model_name(code) or "unconfigured")


def _nlp_layer_key(record: dict[str, Any], asset_id: str, schema: Any, language: str) -> str:
    """One Record's cross-build NLP-annotation key (§4.3, plan I7).

    The ``annotations_current`` key set minus Record-id dependence: asset id,
    block ids, text digest and length, the effective language, the engine
    identity, and the schema fingerprint. ``record_id`` is destination state and
    is never bound (two builds of the same bytes derive different Record ids);
    asset id IS bound and is filename-independent, so identical bytes under
    another filename still hit (matrix row 2).
    """
    code = _nlp_effective_language(record, language)
    text = str(record.get("text") or "")
    block_ids = [str(value) for value in (record.get("source_block_ids") or []) if value]
    return build_layer_key(
        LayerKeyRequest(
            stage="nlp_annotations",
            contract_versions={
                "annotation_version": str(ANNOTATION_VERSION),
                "semantic_identity_version": str(SEMANTIC_IDENTITY_VERSION),
            },
            inputs={
                "asset_id": str(asset_id or ""),
                "block_ids": block_ids,
                "text_sha256": text_digest(text),
                "text_length": len(text),
                "language": code,
                "engine": _nlp_engine_identity(code),
                "schema_fingerprint": _schema_fingerprint(schema),
            },
            model_identity=None,
            pipeline=None,
        )
    )


def _nlp_layer_payload(
    payload: bytes, record: dict[str, Any], schema: Any, language: str
) -> dict[str, Any] | None:
    """Install-gate validation of a consulted NLP payload (§4.6).

    A hit installs the cached candidates only if they are a well-formed
    annotation of the CURRENT contract for this Record's exact text, language,
    and schema. The key already binds these, so a match implies they agree; the
    re-check is the §4.6 defensive validation (it also catches text that changed
    between key derivation and install). ``unavailable`` results are never
    published, so a hit is always ok/skipped; anything else is a safe miss.
    """
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    if str(parsed.get("version") or "") != str(ANNOTATION_VERSION):
        return None
    if str(parsed.get("status") or "") not in {"ok", "skipped"}:
        return None
    text = str(record.get("text") or "")
    if parsed.get("text_sha256") != text_digest(text):
        return None
    if parsed.get("text_length") != len(text):
        return None
    if str(parsed.get("language") or "") != _nlp_effective_language(record, language):
        return None
    if str(parsed.get("schema_fingerprint") or "") != _schema_fingerprint(schema):
        return None
    if str(parsed.get("status") or "") == "ok":
        # Mirror the engine/pack identity checks ``annotations_current`` applies
        # to stored candidates (§4.6 defensive validation): the payload must
        # describe the CURRENT engine and model pack. The key binds the same
        # identity, so a genuine hit implies agreement; this re-check catches a
        # payload whose stamp diverged from its key (a publisher bug or
        # tampering) and never installs it. A ``skipped`` payload has empty
        # text — no model output to go stale — so its identity fields are not
        # compared, exactly as ``annotations_current`` returns early for it.
        if str(parsed.get("engine") or "") != "spacy":
            return None
        if str(parsed.get("engine_version") or "") != _engine_version():
            return None
        if parsed.get("semantic_identity_version") != SEMANTIC_IDENTITY_VERSION:
            return None
        model = _model_name(_nlp_effective_language(record, language)) or ""
        if str(parsed.get("model") or "") != model:
            return None
        if str(parsed.get("model_version") or "") != _model_version(model):
            return None
    return parsed


def _di_locator_digest(records: list[dict[str, Any]]) -> str:
    """The per-Record locator digest the DI key binds (§4.3), excluding record_id.

    Binds each Record's block ids, unit ids, and offset span (start/end/text
    digest) in document order — the documentary locators the whole-document
    analysis consumes — but never ``record_id`` or ``record_revision``
    (destination state). A change to any Record's locators changes the digest
    (matrix rows 6/17); a metadata-only edit does not (rows 16/20).
    """
    _text, spans = document_text_for_records(records)
    locators: list[dict[str, Any]] = []
    for record, span in zip(records, spans, strict=True):
        locators.append({
            "block_ids": [str(value) for value in (record.get("source_block_ids") or []) if value],
            "unit_ids": [str(value) for value in (span.get("source_unit_ids") or []) if value],
            "start": span.get("start"),
            "end": span.get("end"),
            "text_sha256": span.get("text_sha256"),
        })
    return hashlib.sha256(
        json.dumps(locators, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _di_route_code(language: str) -> str:
    """The language code the DI routing decision works with.

    Mirrors ``analyze_document``: the installed language code when there is
    one, otherwise a bare two/three-letter tag (a worker may serve a language
    no local spaCy model covers).
    """
    code = language_code(language) or ""
    tag = str(language or "").strip().lower().replace("_", "-").split("-")[0]
    return code or (tag if len(tag) in (2, 3) and tag.isalpha() else "")


def _di_route(language: str, selected_provider: str) -> str:
    """The engine route the DI analysis runs through for this configuration (§4.3).

    Mirrors ``analyze_document``'s routing decision exactly: an explicit
    BookNLP request or the default auto routing uses the BookNLP worker when
    one is configured for the language; everything else runs through the
    local spaCy engine. The route is part of the bound identity: a fallback
    analysis must never reuse — or be reused under — the preferred route's
    layer (external review F2).
    """
    route_code = _di_route_code(language)
    if selected_provider in {"auto", "booknlp"} and route_code and booknlp_url_for(route_code):
        return "booknlp"
    return "spacy"


def _di_bound_engine_identity(language: str, selected_provider: str) -> dict[str, Any]:
    """The engine identity the DI key binds (§4.3, external review F2).

    The BookNLP route binds the resolved worker endpoint as a digest: the key
    must change when the endpoint changes (worker replacement), and the
    worker's own revision is not guessed into the key — it is verified at
    install against what the configured worker reports right now, so a
    version change behind the same endpoint is a visible miss, never a stale
    install. The spaCy route binds the local engine identity (library
    version, resolved model pack, and its version). The bound route itself
    is part of the identity.
    """
    route = _di_route(language, selected_provider)
    if route == "booknlp":
        url = booknlp_url_for(_di_route_code(language))
        return {
            "route": "booknlp",
            "worker_endpoint": hashlib.sha256(url.encode("utf-8")).hexdigest(),
        }
    model = _model_name(_di_route_code(language)) or ""
    return {
        "route": "spacy",
        "engine_version": _engine_version(),
        "model": model,
        "model_version": _model_version(model),
    }


def _di_selected_provider(request: dict[str, Any]) -> str:
    """The effective document-NLP provider selection for a build request."""
    return str(request.get("document_nlp_provider") or DEFAULT_DOCUMENT_NLP_PROVIDER)


def _di_layer_key(records: list[dict[str, Any]], request: dict[str, Any], manifest: dict[str, Any]) -> str:
    """One document's cross-build Document-Intelligence key (§4.3, plan I7).

    Binds the document text digest, the collective per-Record locator digest,
    ``DOCUMENT_INTELLIGENCE_VERSION``, the profile, the selected provider, the
    ``{include_events, language}`` configuration, and the route-aware engine
    identity (external review F2: the bound route plus the worker endpoint
    digest or the local pack identity). The document-context epoch is a
    build-local staleness signal and is never a key input. Asset identity is
    deliberately not a key input either: keys are content-addressed by the
    text/locator digests, so identical bytes still hit (matrix row 2). The
    analysis's document identity is build-local destination state (§4.7) — it
    never rides in the payload or layer meta, and the install gate re-stamps
    it from the consuming build.
    """
    text, _spans = document_text_for_records(records)
    language = str(manifest.get("language") or "")
    return build_layer_key(
        LayerKeyRequest(
            stage="document_intelligence",
            contract_versions={"document_intelligence_version": str(DOCUMENT_INTELLIGENCE_VERSION)},
            inputs={
                "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "locators": _di_locator_digest(records),
                "profile": str(request.get("document_intelligence_profile") or "scholarly"),
                "selected_provider": _di_selected_provider(request),
                "configuration": {
                    "include_events": bool(request.get("document_nlp_include_events")),
                    "language": language,
                },
                "language_pack": _di_bound_engine_identity(language, _di_selected_provider(request)),
            },
            model_identity=None,
            pipeline=None,
        )
    )


# Fields of a DI analysis that are destination state or build-local identity: they
# are re-derived or freshly generated at install, never cached (§4.7). The cached
# payload carries only the document-level findings. ``source_document_id`` is
# build-local identity: a reused analysis must report the consuming document, not
# the publishing one (the admin DI inspection endpoint reads it).
_DI_NON_CACHEABLE_FIELDS = frozenset({
    "record_spans", "analysis_id", "document_context_epoch", "stale",
    "source_document_id",
})


def _di_layer_payload(
    payload: bytes,
    records: list[dict[str, Any]],
    analysis_id: str,
    context_epoch: str | None,
    source_document_id: str = "",
) -> dict[str, Any] | None:
    """Install-gate validation and destination re-binding of a consulted DI payload.

    A hit skips the whole-document analysis, never the validation. The payload
    must be a well-formed analysis of the current contract with an ok/skipped
    status. The cached findings carry character offsets against the concatenated
    document text; because the key binds the text digest, a hit means the text is
    byte-identical and those offsets remain valid. The destination-bound offset
    map (``record_spans``) is RE-DERIVED from the current Records — installing
    the original build's record ids would make ``project_annotations_to_records``
    mark the analysis stale — and ``analysis_id``/``document_context_epoch`` are
    freshly generated. ``source_document_id`` is build-local identity (§4.7):
    when the consuming build supplies it, the analysis reports the consuming
    document rather than the publishing one. ``stale`` is left for the run path's
    epoch check.
    """
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    if str(parsed.get("version") or "") != str(DOCUMENT_INTELLIGENCE_VERSION):
        return None
    if str(parsed.get("status") or "") not in {"ok", "skipped"}:
        return None
    _text, record_spans = document_text_for_records(records)
    analysis = {key: value for key, value in parsed.items() if key not in _DI_NON_CACHEABLE_FIELDS}
    analysis["record_spans"] = record_spans
    analysis["analysis_id"] = analysis_id
    analysis["document_context_epoch"] = context_epoch
    if source_document_id:
        analysis["source_document_id"] = source_document_id
    return analysis


def _di_layer_payload_bytes(analysis: dict[str, Any]) -> bytes:
    """Serialize the cacheable findings of a DI analysis (destination state stripped)."""
    cacheable = {
        key: value for key, value in analysis.items() if key not in _DI_NON_CACHEABLE_FIELDS
    }
    return json.dumps(cacheable, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _artifact_digests(artifacts: list[Any]) -> list[tuple[str, str, str]]:
    """The comparable identity of a model-artifact manifest: role, name, and the bytes' digest."""
    return sorted(
        (
            str(item.get("role") or ""),
            str(item.get("name") or ""),
            str(item.get("sha256") or ""),
        )
        for item in artifacts
        if isinstance(item, dict)
    )


def _di_layer_identity_matches(analysis: dict[str, Any], language: str, selected_provider: str) -> bool:
    """Install-gate identity verification of a consulted DI payload (§4.3, external review F2).

    The payload records the engine that actually produced it: the route
    (``provider``), the engine revision (``provider_version``), and for
    BookNLP the model-artifact manifest the analysis ran through. The gate
    verifies all of them against the current configuration and worker:

    - The recorded route must be the route the key binds. A spaCy fallback
      answer under a BookNLP-route key is a misattribution, never an install.
    - For the BookNLP route, the worker answering right now must report the
      same version and artifact digests the analysis recorded. A worker
      replaced behind the same endpoint, or one that no longer answers, is a
      visible miss: the analysis is recomputed, never installed under a
      stale identity claim. The probe costs one short HTTP GET per hit —
      proportionate to the whole-document analysis the hit replaces.
    - A skipped analysis ran no engine; it carries no identity to verify.

    The spaCy route's local engine identity is bound by the key itself
    (library version, resolved pack, and pack version), so no payload
    comparison is added: the payload's model naming differs from the key's,
    and the key change on any pack swap is the guarantee.
    """
    executed = str(analysis.get("provider") or "")
    if not executed:
        return True  # Skipped: no engine ran, nothing to misattribute.
    bound_route = _di_route(language, selected_provider)
    if executed != bound_route:
        return False
    if bound_route != "booknlp":
        return True
    health = booknlp_health_identity(booknlp_url_for(_di_route_code(language)))
    if health is None:
        return False  # The worker cannot establish its identity right now.
    if str(analysis.get("provider_version") or "") != str(health.get("version") or ""):
        return False
    payload_artifacts = analysis.get("model_artifacts")
    health_artifacts = health.get("model_artifacts")
    if not isinstance(payload_artifacts, list) or not isinstance(health_artifacts, list):
        return False
    return _artifact_digests(payload_artifacts) == _artifact_digests(health_artifacts)


def _di_layer_model_identity(language: str) -> ModelIdentity:
    """The row-disclosure model identity for a DI layer (§4.4).

    The DI analysis is a local NLP engine computation, not a generation model;
    the identity discloses the language-pack engine tag the layer was produced
    under. Reuse is decided by the key's language-pack inputs.
    """
    code = language_code(language) or ""
    return tag_model_identity("document-intelligence", None, _model_name(code) or "unconfigured")


def _archive_publication(build: dict[str, Any]) -> None:
    """Move the build's current publication into its bounded history.

    Called whenever a new publication supersedes the current one — a fresh
    publish, or a post-publication edit. The history list is a bounded
    convenience (the most recent 20); every publication also keeps a durable
    manifest beside its artifact (written at publish time, R15), so history
    truncation never makes an older snapshot unresolvable.
    """
    publication = build.get("publication")
    if not publication:
        return
    history = list(build.get("publication_history") or [])
    history.append(publication)
    build["publication_history"] = history[-20:]


def _most_recent_publication(build: dict[str, Any]) -> dict[str, Any] | None:
    """The corpus's latest publication: the live pointer, else the newest superseded one.

    Used to record a new publication's predecessor. After an edit demotes the
    live pointer, the newest history entry is the most recent release.
    """
    current = build.get("publication")
    if isinstance(current, dict) and current:
        return current
    history = build.get("publication_history")
    if isinstance(history, list):
        for item in reversed(history):
            if isinstance(item, dict) and item:
                return item
    return None


def _write_json_sidecar(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write one JSON sidecar (a publication manifest) beside its artifact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        _atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _file_digests(path: Path) -> tuple[str, str]:
    """The SHA-256 and SHA-512 hex digests of one file's exact bytes."""
    sha256 = hashlib.sha256()
    sha512 = hashlib.sha512()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            sha256.update(chunk)
            sha512.update(chunk)
    return sha256.hexdigest(), sha512.hexdigest()


def _decompressed_digests(path: Path) -> tuple[str, str]:
    """The SHA-256 and SHA-512 hex digests of a publication's decompressed JSONL bytes."""
    try:
        import zstandard as zstd
    except ImportError as exc:  # pragma: no cover - runtime dependency contract
        raise RuntimeError(
            "Verifying publication content digests requires the zstandard package."
        ) from exc
    sha256 = hashlib.sha256()
    sha512 = hashlib.sha512()
    with path.open("rb") as raw:
        with zstd.ZstdDecompressor().stream_reader(raw, closefd=False) as reader:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                sha256.update(chunk)
                sha512.update(chunk)
    return sha256.hexdigest(), sha512.hexdigest()


class PdfCorpusBuildManager(BuildLifecycleMixin, EditorialMemoryMixin, ManifestWorkflowMixin, OperationsMixin, ReviewActionsMixin, EnrichmentRerunsMixin, SchemaProfileMixin, BuildSegmentationExecutionMixin, MetadataEnrichmentExecutionMixin):
    def __init__(self, repository: PdfCorpusRepository | None = None, max_workers: int = 2) -> None:
        self.repo = repository or PdfCorpusRepository()
        self._lock = threading.RLock()
        # Cache/registry admission never acquires the manager or repository writer
        # locks. Release it before I/O or entering manager -> repository order.
        self._cache_lock = threading.RLock()
        self._cancel: set[str] = set()
        # Resolved provider requests may contain server-owned credentials and must
        # never be serialized into build.json. Keep the current execution contract
        # in memory so a reviewer can hot-swap profiles for subsequently scheduled
        # metadata work while the public build manifest remains secret-free.
        self._runtime_requests: dict[str, dict[str, Any]] = {}
        from ..metadata.metadata_request_coalescer import MetadataRequestCoalescer

        self._metadata_request_coalescer = MetadataRequestCoalescer()
        # Semantic projections are persisted as rebuildable System Data. Per-build
        # locks make generation single-flight so concurrent Record/Work opens join
        # one materialization instead of repeating graph traversal. Persisted
        # projections remain the cache; never retain full projection payloads in
        # process. The one exception is a single per-build working traversal
        # index, validated by (generation, audience) and dropped as soon as
        # either changes: consecutive Record/node/Work opens inside one
        # generation then share the term fold without reloading the build, and
        # no stale derived state can outlive its generation.
        self._semantic_projection_locks: dict[str, threading.RLock] = {}
        self._semantic_index_cache: dict[str, tuple[int, str, Any, dict[str, Any]]] = {}
        self._executor = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="derridai-pdf-corpus")
        # Conventions confirmed independently in several builds; see enrichment_cycles.
        self._global_learning = GlobalLearningStore(self.repo.root / "global_learning.json")
        # Semantic metadata memory is derived and best-effort. The Chroma client is
        # opened lazily only when reviewed exemplars actually exist for retrieval.
        self._progressive_metadata_index = ChromaMetadataExemplarIndex()
        self._progressive_metadata_warning_builds: set[str] = set()
        self._metadata_projection_lock = threading.RLock()
        self._metadata_schedule_lock = threading.RLock()
        self._metadata_scheduled: set[str] = set()
        self._metadata_reschedule: set[str] = set()
        self.repo._metadata_projection_callback = self._schedule_metadata_exemplar_projection
        self._progressive_metadata_index.on_recreated = self._invalidate_all_metadata_exemplar_scopes
        self._ledger = EnrichmentLedger(self.repo.root / "enrichment_ledger.jsonl")
        self._suspended: set[tuple[str, str]] = set()
        self._schemas = SchemaStore(self.repo.root)
        self._schema_cache: dict[str, MetadataSchema] = {}  # a build's schema never changes, so it is parsed once
        # Model calls in flight per build, so the UI can say what it is waiting for instead of showing a frozen bar.
        self._llm_inflight: dict[str, dict[int, dict[str, Any]]] = {}
        self._llm_call_sequence = 0
        # Per-build LLM trace journal counters (event count, byte count, start count) so
        # appends stay O(1) and the retention caps bind without reading the journal.
        self._llm_trace_stats: dict[str, dict[str, Any]] = {}
        # Per-build telemetry buffer (plan §7 W1): bufferable-class field values and
        # llm_metrics deltas wait here between flushes instead of rewriting build.json
        # on every tick. Entries live under the manager lock, are discarded at terminal
        # state and on build discard, and never cross builds. "since" is the monotonic
        # time of the first buffered store; it starts the buffer's deadline (since +
        # one interval), which is what the shared flush timer schedules against (F17).
        # "generation" is the write-state generation the buffer was buffered against
        # (F19): a flush refuses buffers whose generation is stale, so telemetry
        # buffered before a tree replacement does not land on a restored same-ID
        # build. A buffer created AFTER the seal by a worker that outran the 409
        # guard carries the new generation instead; that residual window holds
        # operational telemetry only and is documented at the restore site.
        self._telemetry_buffers: dict[str, dict[str, Any]] = {}
        self._telemetry_flush_interval = _TELEMETRY_FLUSH_INTERVAL_SECONDS
        self._telemetry_timer: threading.Thread | None = None
        self._telemetry_timer_stop = threading.Event()
        # Builds whose telemetry flush is currently failing (F16): the first
        # failure of an episode produces one visible diagnostic; repeats stay
        # quiet until a successful flush ends the episode.
        self._telemetry_flush_warning_builds: set[str] = set()
        # Write-state generation (F19): bumped under the manager lock by the
        # administrative seal and the invalidation hooks before/after a corpus
        # tree replacement. Telemetry buffers are stamped with it at creation
        # and the flush re-validates it under the repository locks before
        # committing, so an in-flight flush cannot land telemetry buffered
        # before the replacement on a restored build that carries the same ID.
        # The check is stamp-based, not worker-provenance-based: a buffer
        # created after the seal carries the new generation, so a flush
        # landing between replacement completion and the post-replacement
        # invalidation bump can still apply it (operational telemetry only).
        self._write_state_generation = 0
        # Per-build Corpus Builder stage-cache clients (§4.9): created lazily the
        # first time a build touches the cache machinery, closed at the build's
        # terminal boundary (access flush + the bounded summary fold into
        # build.json). The dict therefore holds only in-flight builds.
        self._stage_cache_clients: dict[str, StageCacheClient] = {}
        self._loaded_models_cache: tuple[float, str, set[str]] = (0.0, "", set())
        self._provider_epoch: dict[str, int] = {}  # bumped whenever a build's provider is switched, so a running pass can notice
        self._mark_interrupted()
        self._recover_metadata_exemplar_projections()

    def _persist_preparation_records(
        self, build_id: str, base: list[dict[str, Any]], workers: list[dict[str, Any]],
        report_progress: tuple[float, float] | None = None,
    ) -> list[dict[str, Any]]:
        """Merge optional preparation without replacing the canonical Record set.

        The per-record merge is unbounded IO work like the NLP passes, so check
        cooperative cancellation at every record boundary. A caller that owns a
        slice of the construction progress window passes it as
        ``report_progress=(start, end)``: the loop then reports throttled
        sub-progress inside that slice instead of leaving the bar frozen at the
        stage floor while hundreds of records merge. Each slice is a fraction of
        one percentage point, so whole-percent displays cannot show the motion;
        the loop also publishes a live ``preparation_merge_total``/
        ``preparation_merge_completed`` counter pair, which is what proves the
        pass is working. Reports never lower the build's current progress, so a
        resume that preserved a later value is not walked backwards. Callers
        outside a running construction pass nothing and never write progress or
        counters.
        """
        baseline = {str(row["record_id"]): row for row in base}
        allowed = self._allowed_fields(build_id)
        total = len(workers)
        report_every = max(1, total // 20) if report_progress else 0
        progress_low, progress_high = report_progress or (0.0, 0.0)
        if report_progress and total:
            self._update(build_id, preparation_merge_total=total, preparation_merge_completed=0)
        for index, worker in enumerate(workers, start=1):
            if self._cancelled(build_id):
                raise InterruptedError("Corpus build cancelled")
            record_id = str(worker["record_id"])
            if record_id not in baseline:
                raise ValueError("Preparation cannot introduce a new Record identity.")
            for attempt in range(3):
                with self._lock:
                    live = self.repo.get_records(build_id, [record_id], include_queue_version=True)[0]
                    if live is None:
                        break
                    merged = _merge_preparation_snapshot(baseline[record_id], live, worker, allowed)
                    if merged == live:
                        break
                    try:
                        self.repo.update_record(
                            build_id, merged, expected_queue_version=int(live["queue_state_version"]),
                        )
                    except RecordStateConflict:
                        if attempt == 2:
                            raise
                        continue
                    except KeyError:
                        if self.repo.get_records(build_id, [record_id])[0] is None:
                            break
                        raise
                    break
            if report_progress and (index == total or index % report_every == 0):
                changes: dict[str, Any] = {"preparation_merge_completed": index}
                target = round(progress_low + (progress_high - progress_low) * (index / total), 6)
                if target > float(self.repo.get_build(build_id).get("progress") or 0.0):
                    changes["progress"] = target
                self._update(build_id, **changes)
        return self.repo.load_records(build_id)

    def _reusable_document_intelligence(
        self,
        build_id: str,
        records: list[dict[str, Any]],
        manifest: dict[str, Any],
        request: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Return a current persisted analysis when resume has no DI dependency changes."""
        existing = self._document_intelligence_for_records(build_id, records)
        if (
            not existing
            or existing.get("stale")
            or existing.get("status") not in {"ok", "skipped"}
            or int(existing.get("version") or 0) != DOCUMENT_INTELLIGENCE_VERSION
        ):
            return None

        expected_configuration = {
            "include_events": bool(request.get("document_nlp_include_events")),
            "language": str(manifest.get("language") or ""),
        }
        if (
            str(existing.get("profile") or "") != str(request.get("document_intelligence_profile") or "scholarly")
            or str(existing.get("selected_provider") or "") != str(request.get("document_nlp_provider") or "auto")
            or existing.get("configuration") != expected_configuration
        ):
            return None
        return existing


    def _run_document_intelligence(
        self,
        build_id: str,
        records: list[dict[str, Any]],
        manifest: dict[str, Any],
        request: dict[str, Any],
    ) -> dict[str, Any]:
        """Refresh all text-bound linguistic projections without changing scholarly authority."""
        if self._cancelled(build_id):
            raise InterruptedError("Corpus build cancelled")
        # A DI pass owns its own telemetry: clear the previous attempt's counters first so a
        # resumed or rerun pass never presents the earlier run's progress as its own.
        self._update(
            build_id,
            document_intelligence_total=0,
            document_intelligence_annotated=0,
            document_intelligence_phase="",
            preparation_merge_total=0,
            preparation_merge_completed=0,
        )
        profile = str(request.get("document_intelligence_profile") or "scholarly")
        context_epoch = self.repo.document_context(build_id, records)
        analysis_id = uuid.uuid4().hex
        schema = self._schema_for(build_id)
        language = str(manifest.get("language") or "")
        # Per-record annotation and the whole-document pass are unbounded CPU work: neural NLP
        # over every character of the source. Check cooperative cancellation at every record
        # boundary so a cancel request unwinds within one record instead of after the full pass.
        # The "none" profile is the reviewer's explicit Off decision, and analyze_document alone
        # would still leave the equally unbounded per-record pass running, so both passes skip.
        annotation_results = []
        if profile != "none":
            total = len(records)
            # The stage owns progress 0.40-0.42 and the record pass is the part that takes
            # minutes, so report sub-progress and a live counter inside it; the whole-document
            # analysis is one uninterruptible call and stays flat. Persistence is throttled so
            # the pass does not rewrite build.json for every record.
            report_every = max(1, total // 20)
            # Cross-build NLP layer (I7): a repeated build of the same document reuses the
            # candidates an earlier build already computed for this exact text, schema, and
            # engine, instead of re-running the engine per Record. The within-build memo
            # (``annotations_current``) is checked first; only a Record the memo cannot serve
            # consults the shared layer. Fresh computations are collected and published as one
            # batch after the pass (§4.2); a cancellation mid-pass publishes nothing (partial
            # results are never layers, §4.5).
            asset_id = str(self.repo.get_build(build_id).get("asset_id") or "")
            nlp_layer_client = self._stage_cache_client(build_id)
            nlp_publish_entries: list[PublishEntry] = []
            for index, record in enumerate(records, start=1):
                if self._cancelled(build_id):
                    raise InterruptedError("Corpus build cancelled")
                if annotations_current(record, schema, language=language):
                    # Unchanged text, model language, and tag-bound fields since the
                    # last annotation: recomputing identical candidates is pure cost.
                    # This is what makes a resumed or rerun pass O(changed records).
                    annotation_results.append(record["nlp_candidates"])
                    continue
                code = _nlp_effective_language(record, language)
                layer_key = _nlp_layer_key(record, asset_id, schema, language)
                consulted = nlp_layer_client.consult("nlp_annotations", layer_key)
                cached = (
                    _nlp_layer_payload(consulted.payload or b"", record, schema, language)
                    if consulted.hit
                    else None
                )
                if cached is not None:
                    # The payload passed the install gate: this build really
                    # reused the layer, so the origin joins the ledger
                    # (external review F5).
                    nlp_layer_client.record_install_acceptance("nlp_annotations", consulted)
                    record["nlp_candidates"] = cached
                    annotation_results.append(cached)
                else:
                    if consulted.hit:
                        nlp_layer_client.record_install_rejection(
                            "nlp_annotations", layer_key, consulted
                        )
                        self._append_warning(
                            build_id,
                            "An NLP annotation layer hit for Record "
                            f"{record.get('record_id')} failed install-gate validation; the "
                            f"candidates were recomputed (key digest {(consulted.key_digest or '')[:12]}).",
                        )
                    result = annotate_record(record, schema, language=language)
                    annotation_results.append(result)
                    if str(result.get("status") or "") in {"ok", "skipped"}:
                        # Only a genuine engine answer publishes; ``unavailable`` (a model
                        # that was missing at annotation time) is never a layer (§4.5).
                        nlp_publish_entries.append(PublishEntry(
                            layer_key=layer_key,
                            stage="nlp_annotations",
                            model_identity=_nlp_layer_model_identity(code),
                            meta={
                                "annotation_version": str(ANNOTATION_VERSION),
                                "asset_id": asset_id,
                            },
                            payload=json.dumps(result, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                        ))
                if index == total or index % report_every == 0:
                    self._update(
                        build_id,
                        progress=round(0.40 + 0.01 * (index / total), 6),
                        document_intelligence_total=total,
                        document_intelligence_annotated=index,
                        document_intelligence_phase="annotating",
                    )
            if nlp_publish_entries:
                nlp_layer_client.publish("nlp_annotations", nlp_publish_entries)
        linguistic_annotations = annotation_run_summary(annotation_results)
        self._update(
            build_id,
            linguistic_annotations=linguistic_annotations,
            document_intelligence_phase="analyzing" if profile != "none" else "",
        )
        checkpoint_saved = False
        try:
            # Cross-build DI layer (I7): a repeated build of the same document reuses the
            # whole-document analysis an earlier build already computed, instead of re-running
            # the NLP pass. A hit skips the model call, never the install gate or the
            # projection/graph tail below. Only an ok/skipped, non-stale analysis publishes;
            # an unavailable result is never a layer (§4.5).
            #
            # The CONSULT is limited to a build's first DI pass (no build-local checkpoint).
            # A build that already owns a DI checkpoint is recomputing — a rerun or a stale
            # resume — and the "a failed rerun cannot reuse a prior success" gate (§4.5,
            # corpus_build_manager failure-reuse rule) requires it to compute fresh and report
            # a failure honestly; serving it from the shared layer could mask a failed
            # recomputation with an earlier analysis. Publication is NOT gated: a recomputation
            # that succeeds (including a build that recovered from an earlier failure) still
            # contributes its valid analysis to the layer.
            di_layer_key = _di_layer_key(records, request, manifest)
            current_source_document_id = str(
                self.repo.get_build(build_id).get("asset_id") or build_id
            )
            analysis: dict[str, Any] | None = None
            if not self.repo.load_checkpoint(build_id, "document_intelligence", {}):
                di_client = self._stage_cache_client(build_id)
                consulted = di_client.consult("document_intelligence", di_layer_key)
                if consulted.hit:
                    analysis = _di_layer_payload(
                        consulted.payload or b"",
                        records,
                        analysis_id,
                        context_epoch,
                        current_source_document_id,
                    )
                    if analysis is not None and not _di_layer_identity_matches(
                        analysis, language, _di_selected_provider(request)
                    ):
                        # The payload's recorded engine identity no longer
                        # matches the configured route and worker (external
                        # review F2): a visible miss, never a stale install.
                        analysis = None
                    if analysis is not None:
                        # The payload passed the install gate: the origin
                        # joins the ledger at acceptance (external review F5).
                        di_client.record_install_acceptance("document_intelligence", consulted)
                    if analysis is None:
                        di_client.record_install_rejection("document_intelligence", di_layer_key, consulted)
                        self._append_warning(
                            build_id,
                            "A Document Intelligence layer hit failed install-gate validation; the "
                            f"analysis was recomputed (key digest {(consulted.key_digest or '')[:12]}).",
                        )
            di_from_layer = analysis is not None
            if analysis is None:
                analysis = analyze_document(
                    records,
                    source_document_id=current_source_document_id,
                    language=language,
                    request=request,
                )
                # The whole-document pass is one uninterruptible NLP call. A cancel request that
                # arrived during it is honored here, before projection and graph work is spent on
                # an analysis the reviewer no longer wants.
                if self._cancelled(build_id):
                    raise InterruptedError("Corpus build cancelled")
            analysis["analysis_id"] = analysis_id
            analysis["document_context_epoch"] = context_epoch
            if context_epoch is None or self.repo.document_context(build_id) != context_epoch:
                analysis["stale"] = True
                analysis["warnings"] = [
                    *(analysis.get("warnings") or []),
                    "Documentary text, source bindings, or topology changed during analysis; reanalyse the current scope.",
                ]
            # Publish a freshly computed analysis (never a layer hit) once it is a valid
            # ok/skipped result that is not stale. The install gate re-derives record_spans
            # from the consuming build's Records, so the cached payload carries only the
            # document-level findings (§4.7 destination-state exclusion).
            #
            # A temporary fallback stays out of the preferred route's cache
            # (external review F2): when the configured route is BookNLP but
            # the analysis ran through the local spaCy engine, publishing it
            # under the BookNLP-route key would misattribute the answer — a
            # later build would reuse it as if the worker had produced it.
            # A skipped analysis ran no engine and carries no route claim.
            executed_provider = str(analysis.get("provider") or "")
            route_matches = (
                not executed_provider
                or executed_provider == _di_route(language, _di_selected_provider(request))
            )
            if (
                not di_from_layer
                and str(analysis.get("status") or "") in {"ok", "skipped"}
                and not analysis.get("stale")
                and route_matches
            ):
                configuration = analysis.get("configuration") if isinstance(analysis.get("configuration"), dict) else {}
                self._stage_cache_client(build_id).publish("document_intelligence", [PublishEntry(
                    layer_key=di_layer_key,
                    stage="document_intelligence",
                    model_identity=_di_layer_model_identity(language),
                    meta={
                        "document_intelligence_version": str(DOCUMENT_INTELLIGENCE_VERSION),
                        "profile": str(analysis.get("profile") or ""),
                        "language": str(configuration.get("language") or ""),
                        # The route-aware engine identity the key bound,
                        # recorded at publish: the row then discloses which
                        # route and engine produced the analysis without
                        # recomputing the key inputs (external review F2 —
                        # the route plus the worker endpoint digest or the
                        # local pack identity).
                        "engine_identity": _di_bound_engine_identity(
                            language, _di_selected_provider(request)
                        ),
                    },
                    payload=_di_layer_payload_bytes(analysis),
                )])
            projection_counts = project_annotations_to_records(records, analysis)
            self.repo.save_checkpoint(build_id, "document_intelligence", analysis)
            checkpoint_saved = True
            semantic_graph = build_semantic_content_graph(
                records, analysis, schema=schema,
                registry=build_registry(self.repo, build_id, schema=schema, records=records),
            )
            # The full graph is deliberately not checkpointed: reads rebuild it
            # deterministically from Records + the DI checkpoint, and no reader
            # ever loads this file — persisting it wrote a multi-megabyte
            # artifact per build that nothing consumed. The build-level summary
            # below is what the UI reads.
            di_summary = {
                "status": analysis.get("status"),
                "profile": analysis.get("profile"),
                "selected_provider": analysis.get("selected_provider"),
                "provider": analysis.get("provider"),
                "provider_version": analysis.get("provider_version"),
                "model": analysis.get("model"),
                "capabilities": analysis.get("capabilities") or [],
                "entity_clusters": len(analysis.get("entity_clusters") or []),
                "characters": len(analysis.get("characters") or []),
                "entity_mentions": projection_counts.get("entity_mentions", 0),
                "quotations": projection_counts.get("quotations", 0),
                "events": projection_counts.get("events", 0),
                "model_artifacts": analysis.get("model_artifacts") or [],
                "warnings": analysis.get("warnings") or [],
                "reason": analysis.get("reason"),
                "text_sha256": analysis.get("text_sha256"),
                "document_context_epoch": context_epoch,
                "stale": bool(analysis.get("stale")),
                "analysis_id": analysis_id,
            }
            graph_summary = semantic_graph.get("summary") or {}
            # Read-modify-write under the double lock (see _update): this summary
            # write must not clobber a concurrent telemetry/metadata write, nor be
            # clobbered by one.
            with self._lock, self.repo._lock:
                build = self.repo.get_build(build_id)
                build["document_intelligence"] = di_summary
                build["semantic_content_graph"] = graph_summary
                self.repo.save_build(build)
            for warning in analysis.get("warnings") or []:
                self._append_warning(build_id, str(warning))
            return analysis
        except InterruptedError:
            # Optional derived analysis must not fail corpus work, but cancellation is the
            # reviewer's decision: let it unwind the build instead of recording "unavailable".
            raise
        except Exception as exc:  # noqa: BLE001 - optional derived analysis must not fail corpus work
            if checkpoint_saved:
                # The complete analysis is safely checkpointed and its per-record
                # projections are applied; only the graph/summary tail failed.
                # Keep this run's work and report the partial failure instead of
                # destroying the saved analysis on a late error. A failure before
                # the checkpoint save still degrades to "unavailable" on purpose:
                # a failed refresh must never leave an earlier run's analysis
                # looking current (see test_failed_rerun_cannot_reuse_a_previous_
                # successful_checkpoint_or_graph).
                self._append_warning(
                    build_id,
                    f"Semantic graph refresh failed after Document Intelligence was saved; "
                    f"the analysis was kept ({exc}).",
                )
                return analysis
            for record in records:
                record.pop("document_intelligence", None)
            self._append_warning(
                build_id,
                f"Document intelligence was unavailable; corpus work continued without it ({exc}).",
            )
            unavailable = {
                "status": "unavailable",
                "profile": str(request.get("document_intelligence_profile") or "scholarly"),
                "selected_provider": str(request.get("document_nlp_provider") or "auto"),
                "reason": str(exc),
                "document_context_epoch": context_epoch,
                "analysis_id": analysis_id,
            }
            # save_checkpoint carries its own per-build lock; call it outside the
            # repository lock so checkpoint admission is never nested inside it.
            self.repo.save_checkpoint(build_id, "document_intelligence", unavailable)
            # Read-modify-write under the double lock (see _update) so this summary
            # cannot clobber a concurrent write.
            with self._lock, self.repo._lock:
                build = self.repo.get_build(build_id)
                build["document_intelligence"] = unavailable
                self.repo.save_build(build)
            return dict(unavailable)

    def rerun_document_intelligence(self, build_id: str) -> dict[str, Any]:
        """Recompute text-bound annotations and the graph after review/text changes."""
        build = self.repo.get_build(build_id)
        records = self.repo.load_records(build_id)
        preparation_base = json.loads(json.dumps(records))
        manifest = build.get("manifest") if isinstance(build.get("manifest"), dict) else {}
        request = build.get("request") if isinstance(build.get("request"), dict) else {}
        # This interactive pass participates in the stage cache like any other
        # run (the DI layer consults and publishes), and it is the build's last
        # use of the client: the terminal boundary closes it on every exit, so
        # the visibility summary reaches build.json and the registry holds only
        # in-flight builds (external review F4).
        try:
            self._run_document_intelligence(build_id, records, manifest, request)
            self._persist_preparation_records(build_id, preparation_base, records)
            graph = self.semantic_content_graph(build_id)
            return {
                "document_intelligence": self.document_intelligence(build_id),
                "semantic_content_graph": graph,
            }
        finally:
            self._close_stage_cache(build_id)

    def _reapply_reused_document_intelligence(
        self,
        build_id: str,
        records: list[dict[str, Any]],
        analysis: dict[str, Any],
        manifest: dict[str, Any],
    ) -> None:
        """Restore per-record projections when a resume reuses a saved DI checkpoint.

        The whole-document checkpoint is saved before the per-record projections
        reach Record storage, so an interruption between the two leaves the
        stored records without ``nlp_candidates``/``document_intelligence`` while
        the checkpoint still looks reusable. Skipping re-application would
        silently run enrichment with no NLP hints, no indexing candidates, and
        degraded quotation routing. Reapply both: the DI projection is a cheap
        in-memory binding, and record annotation re-runs only for records whose
        candidates are missing or stale (``annotations_current``).
        """
        if str(analysis.get("profile") or "") == "none":
            return
        schema = self._schema_for(build_id)
        language = str(manifest.get("language") or "")
        if analysis.get("status") == "ok":
            project_annotations_to_records(records, analysis)
        results: list[dict[str, Any]] = []
        for record in records:
            if self._cancelled(build_id):
                raise InterruptedError("Corpus build cancelled")
            if annotations_current(record, schema, language=language):
                results.append(record["nlp_candidates"])
            else:
                results.append(annotate_record(record, schema, language=language))
        # The build-level audit summary must describe the projections the stored
        # records actually carry after reapplication, not a stale earlier count.
        self._update(build_id, linguistic_annotations=annotation_run_summary(results))

    def _document_intelligence_for_records(
        self,
        build_id: str,
        records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        value = self.repo.load_checkpoint(build_id, "document_intelligence", {})
        if not isinstance(value, dict):
            return {}
        current_text, _ = document_text_for_records(records)
        current_sha256 = hashlib.sha256(current_text.encode("utf-8")).hexdigest()
        context_epoch = self.repo.document_context(build_id, records)
        return {
            **value,
            "stale": bool(
                value.get("stale")
                or (value.get("text_sha256") and value.get("text_sha256") != current_sha256)
                or (
                    value.get("status") == "ok"
                    and (
                        context_epoch is None
                        or value.get("document_context_epoch") != context_epoch
                    )
                )
            ),
            "current_text_sha256": current_sha256,
        }

    def document_intelligence(self, build_id: str) -> dict[str, Any]:
        """Return the retained annotation run and whether current text has made it stale."""
        self.repo.get_build(build_id)
        return self._document_intelligence_for_records(
            build_id,
            self.repo.load_records(build_id),
        )

    def _semantic_projection_lock(self, build_id: str) -> threading.RLock:
        with self._cache_lock:
            return self._semantic_projection_locks.setdefault(str(build_id), threading.RLock())

    @staticmethod
    def _semantic_projection_audience() -> str:
        """Stable reviewer key for blind-review-safe derived projections."""
        return str(current_reviewer.get() or "")

    def _materialize_semantic_projections(
        self,
        build_id: str,
        *,
        scope_type: str = "graph",
        scope_id: str = "",
    ) -> tuple[int, dict[str, Any]]:
        """Materialize only the semantic projections needed by the current read.

        The graph overview is the common entry point and Document Intelligence has
        already done the expensive document-level annotation. A single
        Record/node/Work read expands exactly its own scope row: the previous
        bulk path wrote every Record/node/Work projection of the build for any
        one read, which on book-sized corpora serialized hundreds of megabytes
        and thousands of rows per click. Consecutive scope reads inside one
        generation share a working traversal index (``_semantic_index``) instead
        of reloading the build.

        Audience separation remains part of both the cache key and the persisted
        rows so blind second-opinion values cannot leak through a projection
        built for another reviewer.
        """
        lock = self._semantic_projection_lock(build_id)
        audience = self._semantic_projection_audience()
        with lock:
            state = system_store.semantic_map_state(build_id)
            generation = int(state["generation"])
            graph_row = system_store.get_semantic_map_projection(
                "graph", build_id, build_id, audience=audience
            )
            graph_is_current = (
                not state.get("dirty")
                and graph_row is not None
                and int(graph_row.get("generation") or 0) == generation
            )

            # Records/analysis the rebuild below computes, reused by the scope
            # expansion so a cold read never loads the build or recomputes the
            # document analysis twice.
            reused: tuple[list[dict[str, Any]], dict[str, Any]] | None = None
            if graph_is_current:
                graph = graph_row["payload"]
            else:
                records = [
                    json.loads(json.dumps(row))
                    for row in self.repo.load_records(build_id)
                ]
                for row in records:
                    _present_for_reviewer(row)
                analysis = self._document_intelligence_for_records(build_id, records)
                schema = self._schema_for(build_id)
                graph = build_semantic_content_graph(
                    records,
                    analysis,
                    schema=schema,
                    registry=build_registry(
                        self.repo,
                        build_id,
                        schema=schema,
                        records=records,
                    ),
                )
                system_store.put_semantic_map_projection(
                    "graph",
                    build_id,
                    build_id,
                    generation,
                    graph,
                    audience=audience,
                )
                # The graph row is complete and current even if the scope
                # expansion below raises for a missing scope: mark clean here so
                # an unknown-scope read cannot strand the build dirty and force
                # every later read to rebuild the graph again. The store-side
                # compare-and-set keeps a concurrent writer that advanced the
                # generation safe.
                system_store.mark_semantic_map_clean(build_id, generation)
                reused = (records, analysis)
            if scope_type == "graph":
                return generation, graph

            requested = system_store.get_semantic_map_projection(
                scope_type,
                scope_id,
                build_id,
                audience=audience,
            )
            if (
                not state.get("dirty")
                and requested is not None
                and int(requested.get("generation") or 0) == generation
            ):
                return generation, requested["payload"]

            index, analysis = self._semantic_index(
                build_id, generation, audience, graph, loaded=reused
            )
            if scope_type == "record":
                stored = index.record_by_id.get(scope_id) or {}
                payload = index.record_map(scope_id, analysis)
                system_store.put_semantic_map_projection(
                    "record",
                    scope_id,
                    build_id,
                    generation,
                    payload,
                    audience=audience,
                    work=str(stored.get("work") or stored.get("document_title") or "").strip() or None,
                )
            elif scope_type == "node":
                payload = index.node_neighborhood(scope_id)
                system_store.put_semantic_map_projection(
                    "node",
                    scope_id,
                    build_id,
                    generation,
                    payload,
                    audience=audience,
                )
            elif scope_type == "work":
                # Scoped projection: compute only the requested Work's
                # sources, never the corpus-wide bulk map.
                payload = index.work_source(scope_id)
                if payload is None:
                    raise KeyError(scope_id)
                system_store.put_semantic_map_projection(
                    "work",
                    scope_id,
                    build_id,
                    generation,
                    payload,
                    audience=audience,
                    # The payload carries the normalized Work key the sources
                    # were grouped under; store that, not the raw request.
                    work=str(payload.get("work") or scope_id),
                )
            else:
                raise ValueError(f"Unknown semantic projection scope: {scope_type!r}")

            return generation, graph

    def _semantic_index(
        self,
        build_id: str,
        generation: int,
        audience: str,
        graph: dict[str, Any],
        *,
        loaded: tuple[list[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        """The build's working traversal index, reused inside one generation.

        Callers hold the per-build projection lock. The index is derived only
        from the current generation's presented Records and graph, and every
        Record mutation advances the generation, so a (generation, audience)
        hit can never serve another generation's or reviewer's derived state.

        ``loaded`` carries the presented Records and document analysis a
        same-lock graph rebuild already computed, so a cold read does not pay
        for loading the build and recomputing the analysis a second time.
        """
        with self._cache_lock:
            cached = self._semantic_index_cache.get(build_id)
        if cached is not None and cached[0] == generation and cached[1] == audience:
            with self._cache_lock:
                # Re-insert on hit so eviction follows least-recently-used
                # builds. Same-build access is serialized by the caller's
                # projection lock, so this entry cannot be newer.
                self._semantic_index_cache.pop(build_id, None)
                self._semantic_index_cache[build_id] = cached
            return cached[2], cached[3]
        if loaded is not None:
            records, analysis = loaded
        else:
            records = [
                json.loads(json.dumps(row))
                for row in self.repo.load_records(build_id)
            ]
            for row in records:
                _present_for_reviewer(row)
            analysis = self._document_intelligence_for_records(build_id, records)
        index = semantic_index(graph, records)
        with self._cache_lock:
            if build_id not in self._semantic_index_cache and len(self._semantic_index_cache) >= 8:
                # Bound the working set; the least recently used build goes.
                self._semantic_index_cache.pop(next(iter(self._semantic_index_cache)), None)
            self._semantic_index_cache[build_id] = (generation, audience, index, analysis)
        return index, analysis

    def _semantic_projection(
        self,
        build_id: str,
        scope_type: str,
        scope_id: str,
    ) -> dict[str, Any]:
        audience = self._semantic_projection_audience()
        raced = False
        for _attempt in range(2):
            state = system_store.semantic_map_state(build_id)
            generation = int(state["generation"])
            row = system_store.get_semantic_map_projection(
                scope_type,
                scope_id,
                build_id,
                audience=audience,
            )
            if (
                not state.get("dirty")
                and row is not None
                and int(row.get("generation") or 0) == generation
            ):
                return row["payload"]

            # An unknown Record/node/Work raises KeyError from materialization:
            # a true 404, not a race, and it must not trigger another rebuild.
            self._materialize_semantic_projections(
                build_id,
                scope_type=scope_type,
                scope_id=scope_id,
            )
            state = system_store.semantic_map_state(build_id)
            row = system_store.get_semantic_map_projection(
                scope_type,
                scope_id,
                build_id,
                audience=audience,
            )
            if (
                not state.get("dirty")
                and row is not None
                and int(row.get("generation") or 0) == int(state["generation"])
            ):
                return row["payload"]
            raced = row is not None

        if raced:
            # The scope exists, but a concurrent writer kept advancing the
            # generation between materialization and validation. That is a
            # retryable conflict, not a missing Record/build/node.
            raise SemanticProjectionUnavailable(build_id, scope_type, scope_id)
        raise KeyError(scope_id)

    def record_semantic_map(self, build_id: str, record_id: str) -> dict[str, Any]:
        """Persisted bounded semantic map centred on one Record."""
        self.repo.get_build(build_id)
        return self._semantic_projection(build_id, "record", record_id)

    def semantic_graph_node(self, build_id: str, node_id: str) -> dict[str, Any]:
        """Persisted node neighbourhood from the current semantic generation."""
        self.repo.get_build(build_id)
        return self._semantic_projection(build_id, "node", node_id)

    def work_semantic_map(self, build_id: str, work: str) -> dict[str, Any]:
        """Visual Work-map sources projected from the canonical semantic graph."""
        self.repo.get_build(build_id)
        return self._semantic_projection(build_id, "work", work)

    def semantic_content_graph(self, build_id: str) -> dict[str, Any]:
        """Return the current persisted semantic graph without rebuilding on read."""
        self.repo.get_build(build_id)
        return self._semantic_projection(build_id, "graph", build_id)

    def semantic_content_graph_view(self, build_id: str, **params: Any) -> dict[str, Any]:
        """Bounded, filterable slice of the persisted current graph."""
        graph = self._semantic_projection(build_id, "graph", build_id)
        return semantic_content_graph_view(graph, **params)

    def _project_metadata_exemplars(
        self,
        build_id: str,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        with self._metadata_projection_lock:
            return project_build_metadata_exemplars(
                self.repo,
                build_id,
                self._progressive_metadata_index,
                force=force,
            )

    def _project_metadata_exemplars_best_effort(self, build_id: str) -> dict[str, Any]:
        """Project reviewed metadata without making human review depend on Chroma.

        The durable SQLite outbox is written before this method is scheduled.
        Projection failures therefore remain dirty for startup/next-review retry
        instead of escaping through executors that run submitted work inline or
        otherwise coupling review success to vector availability.
        """
        try:
            result = self._project_metadata_exemplars(build_id)
            record_projection_result(build_id)
            return result
        except Exception as exc:
            self._report_metadata_projection_failure(build_id, exc)
            return {
                "scope_id": build_id,
                "skipped": False,
                "projected": False,
                "error": str(exc),
            }

    def _report_metadata_projection_failure(self, build_id: str, exc: Exception) -> None:
        record_projection_result(build_id, f"{type(exc).__name__}: {exc}")
        self._append_warning(
            build_id,
            "Metadata exemplar projection is pending. Reviewed metadata was saved; "
            "only the rebuildable semantic example index could not be refreshed. "
            "This projection failure does not block review or publication. Check "
            "vector-store and embedding-provider health; DerridAI will retry the "
            "derived index.",
        )

    def _schedule_metadata_exemplar_projection(self, build_id: str) -> None:
        # Review durability never depends on Chroma. The SQLite outbox is committed
        # first; projection runs best-effort and an unacknowledged item is retried
        # after restart or the next review in this build.
        with self._metadata_schedule_lock:
            if build_id in self._metadata_scheduled:
                self._metadata_reschedule.add(build_id)
                return
            self._metadata_scheduled.add(build_id)
        try:
            self._executor.submit(self._drain_metadata_exemplar_projection, build_id)
        except RuntimeError as exc:
            with self._metadata_schedule_lock:
                self._metadata_scheduled.discard(build_id)
            self._report_metadata_projection_failure(build_id, exc)

    def _drain_metadata_exemplar_projection(self, build_id: str) -> None:
        result: dict[str, Any] = {}
        try:
            result = self._project_metadata_exemplars_best_effort(build_id)
        finally:
            with self._metadata_schedule_lock:
                requested = build_id in self._metadata_reschedule
                self._metadata_reschedule.discard(build_id)
                self._metadata_scheduled.discard(build_id)
        if not result.get("error") and (requested or result.get("pending")):
            self._schedule_metadata_exemplar_projection(build_id)

    def _recover_metadata_exemplar_projections(self) -> None:
        try:
            build_ids = dirty_metadata_exemplar_build_ids(self.repo)
        except Exception as exc:
            record_projection_result("recovery", type(exc).__name__)
            logger.error(
                "Metadata exemplar recovery is pending (%s); inspect operational storage. Canonical review remains available.",
                type(exc).__name__,
            )
            return
        record_projection_result("recovery")
        for build_id in build_ids:
            self._schedule_metadata_exemplar_projection(build_id)

    def _invalidate_all_metadata_exemplar_scopes(self) -> None:
        offset = 0
        while True:
            listing = self.repo.list_builds(offset=offset, limit=100)
            for build in listing["items"]:
                self.repo.invalidate_metadata_exemplars(str(build["build_id"]))
            offset += len(listing["items"])
            if offset >= listing["total"]:
                break

    def _adaptive_family_should_skip(self, build_id: str | None, family: str, request: dict[str, Any]) -> tuple[bool, str]:
        # A selective user-requested rerun is an explicit instruction and must
        # bypass the build's automatic low-yield routing policy.
        if not build_id or request.get("families") or str(request.get("enrichment_mode") or "fast") != "fast":
            return False, ""
        try:
            build = self.repo.get_build(build_id)
        except Exception:
            # Adaptive routing is a performance optimization only. If its metrics
            # cannot be read, run the metadata family rather than suppressing
            # scholarly analysis on the basis of unavailable telemetry.
            return False, ""
        stats = build.get("llm_family_effectiveness") if isinstance(build.get("llm_family_effectiveness"), dict) else {}
        family_stats = stats.get(family) if isinstance(stats.get(family), dict) else {}
        calls = int(family_stats.get("calls") or 0)
        proposed = int(family_stats.get("proposed_fields") or 0)
        human_accepted = int(family_stats.get("human_accepted_fields") or 0)
        human_corrected = int(family_stats.get("human_corrected_fields") or 0)
        # Do not learn from tiny samples. Once a family has repeatedly produced
        # almost no usable material, Fast mode defers it instead of continuing
        # to spend provider time. A human can always explicitly rerun that family.
        if calls >= 5 and proposed / max(1, calls) < 0.25:
            return True, f"Adaptive Fast-mode routing paused {family}: only {proposed} proposed field(s) across {calls} completed call(s)."
        reviewed = human_accepted + human_corrected
        if calls >= 8 and reviewed >= 4 and human_accepted / max(1, reviewed) < 0.20:
            return True, f"Adaptive Fast-mode routing paused {family}: reviewers usually corrected or rejected its suggestions."
        return False, ""

    def _record_family_effectiveness(self, build_id: str | None, family: str, result: dict[str, Any] | None, *, elapsed_ms: int = 0, provider_profile_id: str = "", provider: str = "", model: str = "") -> None:
        if not build_id:
            return
        metadata = result.get("metadata") if isinstance(result, dict) and isinstance(result.get("metadata"), dict) else {}
        proposed = sum(1 for value in metadata.values() if value not in (None, "", []))
        # Repository-only Record checkpoints hold only the repository lock. This
        # whole-file read-modify-write must therefore hold the repository lock
        # under the manager lock; otherwise a checkpoint committing between the
        # read and the save would have its records_projection state reverted.
        with self._lock, self.repo._lock:
            try:
                build = self.repo.get_build(build_id)
            except Exception:
                # Effectiveness telemetry never determines record truth. Losing
                # this optional metric must not fail otherwise valid enrichment.
                return
            stats = build.get("llm_family_effectiveness") if isinstance(build.get("llm_family_effectiveness"), dict) else {}
            family_stats = stats.get(family) if isinstance(stats.get(family), dict) else {}
            family_stats["calls"] = int(family_stats.get("calls") or 0) + 1
            family_stats["proposed_fields"] = int(family_stats.get("proposed_fields") or 0) + proposed
            family_stats["elapsed_ms"] = int(family_stats.get("elapsed_ms") or 0) + int(elapsed_ms or 0)
            family_stats["last_updated_at"] = iso_now()
            stats[family] = family_stats
            build["llm_family_effectiveness"] = stats
            model_stats = build.get("llm_model_effectiveness") if isinstance(build.get("llm_model_effectiveness"), dict) else {}
            model_key = "::".join(value for value in (str(provider_profile_id or ""), str(provider or ""), str(model or "")) if value) or "unknown"
            model_row = model_stats.get(model_key) if isinstance(model_stats.get(model_key), dict) else {}
            model_row["provider_profile_id"] = provider_profile_id or None
            model_row["provider"] = provider or None
            model_row["model"] = model or None
            model_row["calls"] = int(model_row.get("calls") or 0) + 1
            model_row["proposed_fields"] = int(model_row.get("proposed_fields") or 0) + proposed
            model_row["elapsed_ms"] = int(model_row.get("elapsed_ms") or 0) + int(elapsed_ms or 0)
            model_stats[model_key] = model_row
            build["llm_model_effectiveness"] = model_stats
            self.repo.save_build(build)

    def _review_registry(self, build_id: str, record: dict[str, Any] | None, schema: MetadataSchema | None) -> SemanticIdentityRegistry | None:
        """Reviewed aliases for the build plus the Record's own analysis; None if neither can be read."""
        if record is None:
            return None
        try:
            return review_registry(self.repo, build_id, record, schema)
        except (KeyError, RuntimeError):
            return registry_for_record(record)

    def _record_human_llm_feedback(self, build_id: str, field: str, prior_value: Any, new_value: Any, prior_status: dict[str, Any] | None, record: dict[str, Any] | None = None, equivalence: ValueEquivalenceResult | None = None) -> None:
        """Score a reviewer's decision against the model value it replaced.

        ``equivalence`` is computed once at the review boundary. An equivalent surface edit
        is an acceptance; only a ``different`` value is a correction and becomes a remembered
        rejection; an ``unknown`` one is neutral and teaches nothing either way.
        """
        info = prior_status or {}
        method = str(info.get("method") or "")
        state = str(info.get("status") or "")
        if "llm" not in method and state != "model_inferred":
            return
        try:
            schema: MetadataSchema | None = self._schema_for(build_id)
        except (KeyError, ValueError):
            schema = None  # without the build's policy, values compare exactly
        if info.get("blind") and info.get("model") and record is not None:
            sealed = self._ledger.sealed_value(build_id, str(record.get("record_id") or ""), field)
            blind = compare_field_values(schema, field, sealed, new_value, record=record, registry=self._review_registry(build_id, record, schema))
            self._ledger.append(BLIND_LABEL, model=str(info["model"]), field=field, build_id=build_id, record_id=str(record.get("record_id") or ""), value=sealed, new_value=new_value, agreed=blind.same, severity=None if blind.same else error_severity(sealed, new_value), **blind.audit(), **(info.get("conditions") or {}))
            record.setdefault("blind_reveals", {})[field] = sealed  # now that they have decided, the reviewer may see it
            return
        if equivalence is None:
            equivalence = compare_field_values(schema, field, prior_value, new_value, record=record, registry=self._review_registry(build_id, record, schema))
        relation = equivalence.relation
        kept = equivalence.same
        if info.get("model"):
            if relation == "unknown":
                kind = UNRESOLVED
            else:
                kind = ACCEPTED if kept else (REJECTED if new_value in (None, "", []) else CORRECTED)
            self._ledger.append(kind, model=str(info["model"]), field=field, build_id=build_id, record_id=str((record or {}).get("record_id") or ""), confidence=info.get("confidence"), autofilled=bool(info.get("autofilled")), value=prior_value, new_value=new_value, severity=None if kept or relation == "unknown" else error_severity(prior_value, new_value), surface_changed=relation != "exact", **equivalence.audit(), **(info.get("conditions") or {}))
        if relation == "unknown":
            return
        if record is not None and not kept and prior_value not in (None, "", []):
            # Remembered: the next pass is shown this as a value people turned down, and it lowers the
            # model's blended confidence on this field through the ledger.
            rejections = [r for r in record.get("llm_rejections") or [] if isinstance(r, dict)]
            rejections.append({"field": field, "rejected_value": prior_value, "chosen_value": new_value, "model": info.get("model"), "at": iso_now(), **equivalence.audit()})
            record["llm_rejections"] = rejections[-40:]
        family = next((name for name, fields in (schema or self._schema_for(build_id)).family_fields().items() if field in fields), None)
        if not family:
            return
        key = "human_accepted_fields" if kept else "human_corrected_fields"
        with self._lock, self.repo._lock:
            try:
                build = self.repo.get_build(build_id)
            except Exception:
                # Calibration telemetry is advisory analytics only; reviewer-owned
                # metadata has already been committed before this bookkeeping runs.
                return
            stats = build.get("llm_family_effectiveness") if isinstance(build.get("llm_family_effectiveness"), dict) else {}
            family_stats = stats.get(family) if isinstance(stats.get(family), dict) else {}
            family_stats[key] = int(family_stats.get(key) or 0) + 1
            family_stats["last_human_feedback_at"] = iso_now()
            stats[family] = family_stats
            build["llm_family_effectiveness"] = stats
            reported_confidence = info.get("confidence")
            # A boolean confidence is not a score: it reads as unreported, so
            # calibration telemetry never books a fabricated band (D06).
            confidence = (
                reported_confidence
                if isinstance(reported_confidence, (int, float))
                and not isinstance(reported_confidence, bool)
                else None
            )
            calibration = build.get("llm_confidence_calibration") if isinstance(build.get("llm_confidence_calibration"), dict) else {}
            field_stats = calibration.get(field) if isinstance(calibration.get(field), dict) else {}
            if confidence is not None:
                pct = max(0.0, min(1.0, float(confidence)))
                band = "high" if pct >= 0.85 else "medium" if pct >= 0.65 else "low"
                band_stats = field_stats.get(band) if isinstance(field_stats.get(band), dict) else {}
                band_stats["reviewed"] = int(band_stats.get("reviewed") or 0) + 1
                if kept:
                    band_stats["accepted"] = int(band_stats.get("accepted") or 0) + 1
                else:
                    band_stats["corrected"] = int(band_stats.get("corrected") or 0) + 1
                band_stats["acceptance_rate"] = round(int(band_stats.get("accepted") or 0) / max(1, int(band_stats.get("reviewed") or 0)), 4)
                field_stats[band] = band_stats
                calibration[field] = field_stats
                build["llm_confidence_calibration"] = calibration
            self.repo.save_build(build)



    def _update(self, build_id: str, **changes: Any) -> dict[str, Any]:
        # Metadata workers update telemetry and warnings concurrently. Serialize
        # read/modify/write of build.json so one worker cannot erase another
        # worker's metric, progress, or recovery flag.
        with self._lock, self.repo._lock:
            build = self.repo.get_build(build_id)
            if self._route_to_telemetry_buffer_locked(build_id, build, changes):
                return build
            # A synchronous-class write folds any buffered telemetry into the same
            # write (plan §7 W1: the flush folds into it), so a stage transition
            # or warning never lands behind older buffered progress.
            self._fold_telemetry_buffer(build_id, build)
            return self._commit_build_change_locked(build_id, build, changes)

    def _commit_build_change_locked(self, build_id: str, build: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
        """Apply `changes` to an already-read build and persist it.

        The caller holds the manager and repository locks across read and write.
        Shared by the synchronous `_update` path and the telemetry flush so both
        honor the same cancelling guard, build-event log, and workflow refresh.
        """
        prior_stage = str(build.get("stage") or "")
        prior_status = str(build.get("status") or "")
        stage = changes.get("stage")
        progress = changes.get("progress")
        if stage is not None:
            build["stage"] = stage
        if progress is not None:
            build["progress"] = max(0.0, min(1.0, float(progress)))
        build.update(changes)
        # Once cancellation is acknowledged, ordinary worker progress must
        # not visually erase the cancelling state while in-flight work
        # unwinds. Terminal cancellation/failure updates still replace it.
        if (
            build.get("cancel_requested")
            and str(build.get("status") or "") in {"queued", "running"}
            and str(build.get("stage") or "") not in {"cancelled", "paused"}
        ):
            build["stage"] = "cancelling"
        current_stage = str(build.get("stage") or "")
        current_status = str(build.get("status") or "")
        if current_stage != prior_stage or current_status != prior_status:
            events = list(build.get("build_events") or [])
            events.append({
                "at": iso_now(),
                "stage": current_stage,
                "status": current_status,
                "progress": round(float(build.get("progress") or 0.0), 4),
            })
            build["build_events"] = events[-120:]
        self._refresh_workflow_fields(build)
        self.repo.save_build(build)
        return build

    def _route_to_telemetry_buffer_locked(self, build_id: str, build: dict[str, Any], changes: dict[str, Any]) -> bool:
        """Buffer a bufferable-only update instead of rewriting build.json.

        The caller holds the manager and repository locks. Returns True when the
        call was buffered — `build` was then mutated into the would-be view and
        the caller must not write it. Routing is per call: any synchronous-class
        or unknown key, or a real stage/status transition, makes the whole call
        synchronous. A stage/status key equal to the on-disk value is a no-op:
        it is dropped rather than buffered, so a late flush can never resurrect
        a superseded or pre-cancel stage.
        """
        if not changes:
            return False
        buffered: dict[str, Any] = {}
        for key, value in changes.items():
            if key in ("stage", "status"):
                if value == build.get(key):
                    continue  # a no-op transition: not a stage change, and not bufferable
                return False  # a real transition is a synchronous-class write
            if key not in _BUFFERABLE_BUILD_FIELDS:
                return False  # unknown or synchronous-class key: the conservative default
            buffered[key] = value
        if not buffered:
            return False  # every key was a no-op: keep the existing write behavior
        entry: dict[str, Any] = self._telemetry_buffers.get(build_id)
        if entry is None:
            # Stamp the current write-state generation (F19). Merges keep the
            # original stamp, so a buffer buffered against a replaced tree is
            # refused by the flush's generation check instead of landing on
            # the replacement.
            entry = {
                "fields": {},
                "metrics": {},
                "since": time.monotonic(),
                "generation": self._write_state_generation,
            }
            self._telemetry_buffers[build_id] = entry
        for key, value in buffered.items():
            if key == "progress":
                entry["fields"][key] = max(0.0, min(1.0, float(value)))
            else:
                entry["fields"][key] = value
        # The returned view matches what _update returns on the synchronous path:
        # the changes applied, the cancelling guard honored, and the workflow
        # fields recomputed — without a disk write.
        build.update(changes)
        if "progress" in changes:
            build["progress"] = max(0.0, min(1.0, float(changes["progress"])))
        if (
            build.get("cancel_requested")
            and str(build.get("status") or "") in {"queued", "running"}
            and str(build.get("stage") or "") not in {"cancelled", "paused"}
        ):
            build["stage"] = "cancelling"
        self._refresh_workflow_fields(build)
        self._ensure_telemetry_timer_locked()
        return True

    def _apply_telemetry_entry(self, entry: dict[str, Any], build: dict[str, Any]) -> None:
        """Apply a buffer entry's fields and metric deltas to `build`, in memory.

        Field values are last-write-wins; llm_metrics deltas merge additively
        into the on-disk counters, so concurrent increments never lose each
        other. The caller decides what to do with `build` (and whether the
        entry itself stays buffered — the flush applies without popping so a
        failed commit cannot lose the telemetry).
        """
        for key, value in (entry.get("fields") or {}).items():
            if key == "progress":
                build["progress"] = max(0.0, min(1.0, float(value)))
            else:
                build[key] = value
        metrics_delta = entry.get("metrics") or {}
        if metrics_delta:
            metrics = dict(build.get("llm_metrics") or {})
            for key, delta in metrics_delta.items():
                try:
                    base = int(metrics.get(key) or 0)
                except (TypeError, ValueError):
                    # An unreadable on-disk counter (a damaged restore, a
                    # hand edit, or a future writer regression) must not
                    # block the build's telemetry: the true count is
                    # unrecoverable, so the delta lands on a reset counter
                    # and the replacement is a visible diagnostic — never a
                    # silent repair.
                    logger.warning(
                        "build %s llm_metrics counter %r is unreadable (%r); "
                        "resetting it so the buffered delta can land",
                        build.get("build_id"),
                        key,
                        metrics.get(key),
                    )
                    base = 0
                metrics[key] = base + int(delta)
            build["llm_metrics"] = metrics

    def _fold_telemetry_buffer(self, build_id: str, build: dict[str, Any]) -> bool:
        """Apply and clear this build's buffered telemetry into `build`, in memory.

        Takes the manager lock itself (safe to call from writers that already
        hold it: the lock is reentrant). The caller owns `build` — freshly read
        under the double lock — and decides whether to write it. Returns whether
        anything was folded. Consuming the buffer ends any flush-failure
        episode: the folded values are about to ride a durable write, so the
        warning marker is cleared with them.
        """
        with self._lock:
            entry = self._telemetry_buffers.pop(build_id, None)
            self._telemetry_flush_warning_builds.discard(build_id)
        if not entry:
            return False
        self._apply_telemetry_entry(entry, build)
        return True

    def _discard_telemetry_buffer(self, build_id: str) -> None:
        """Drop a build's pending telemetry (build end and build discard)."""
        with self._lock:
            self._telemetry_buffers.pop(build_id, None)
            self._telemetry_flush_warning_builds.discard(build_id)

    def _defer_telemetry_buffer(self, build_id: str, entry: dict[str, Any], *, block: bool) -> None:
        """Push a pending buffer's deadline out one interval after a failed attempt.

        A persistently failing store must not spin: the shared timer schedules
        against the earliest deadline, and pushing `since` out moves that
        deadline a full interval away, so the retry rides the timer cadence
        instead of a busy loop. With ``block``, a direct flush call is also
        refused until the deadline passes — the deferral is explicit, not just
        a deadline computation. The first failure of an episode produces one
        visible diagnostic; repeats stay quiet until a flush succeeds.
        """
        entry["since"] = time.monotonic()
        if block:
            entry["deferred"] = True
        if build_id not in self._telemetry_flush_warning_builds:
            self._telemetry_flush_warning_builds.add(build_id)
            logger.warning(
                "telemetry flush for build %s failed; the buffered telemetry is "
                "retained and the retry is deferred one interval",
                build_id,
            )

    def _defer_telemetry_after_unexpected_error(self, build_id: str) -> None:
        """Defer a buffer whose flush raised an unexpected exception (F-A).

        Same deadline mechanics as the ordinary deferral — pushing `since`
        out is what keeps the shared timer's next delay a full interval away
        instead of zero — but the diagnostic differs: the cause is not a
        known failure class, so the episode's first warning carries the
        traceback. The marker set is shared with the ordinary deferral, so a
        build gets one visible diagnostic per episode either way.
        """
        with self._lock:
            entry = self._telemetry_buffers.get(build_id)
            if entry is None:
                # A terminal fold or a discard raced the failed flush: no
                # buffer is left to defer, only marker bookkeeping remains.
                self._telemetry_flush_warning_builds.discard(build_id)
                return
            entry["since"] = time.monotonic()
            if build_id not in self._telemetry_flush_warning_builds:
                self._telemetry_flush_warning_builds.add(build_id)
                logger.warning(
                    "telemetry flush for build %s raised an unexpected exception; "
                    "the buffered telemetry is retained and the retry is deferred "
                    "one interval",
                    build_id,
                    exc_info=True,
                )

    def _telemetry_committed_locked(self, build_id: str, entry: dict[str, Any], build: dict[str, Any]) -> bool:
        """Whether the folded telemetry reached the file despite a failed write call.

        ``save_build`` can fail before writing (nothing landed) or after (the
        durable commit happened; a post-write side effect raised). The flush
        holds the repository lock across the write, so the file is either
        exactly the committed snapshot or its predecessor: re-read and compare
        the folded fields. A readback that cannot complete is treated as
        "not committed" — retaining the buffer is the safer side of the
        trade-off, because losing at most one interval of telemetry is the
        plan's accepted bound while a blind replay of additive deltas would
        double-count.
        """
        try:
            reloaded = self.repo.get_build(build_id)
        except Exception:
            return False
        for key in entry.get("fields") or {}:
            if reloaded.get(key) != build.get(key):
                return False
        reloaded_metrics = reloaded.get("llm_metrics") or {}
        folded_metrics = build.get("llm_metrics") or {}
        for key in entry.get("metrics") or {}:
            try:
                reloaded_value = int(reloaded_metrics.get(key) or 0)
            except (TypeError, ValueError):
                # The reloaded counter is unreadable (the pre-write file still
                # holds a corrupt value): the comparison cannot complete.
                # Treat it as "not committed" — retaining the buffer is the
                # safe side of the trade-off, the same rule a read error
                # follows.
                return False
            if reloaded_value != int(folded_metrics.get(key) or 0):
                return False
        return True

    def _flush_telemetry_buffer(self, build_id: str) -> bool:
        """Land a build's buffered telemetry in one durable write.

        Re-reads from disk under the manager+repository double lock — a design
        requirement, not an option: a flush holding a stale snapshot would lose
        records_projection or acknowledgment writes that landed since the buffer
        was stored.

        Failure behavior (F16): the buffer is popped only after its durable
        persistence is verified. A write that fails before committing keeps the
        buffer and defers its deadline one interval; a failure after the
        durable commit drops the buffer instead of replaying the additive
        deltas into a double count (the read-back decides which happened). A
        transient build-read error keeps the buffer for a later tick; a
        genuinely missing build drops it quietly (the existing explicit
        policy). A terminal status discards the buffer: terminal states win,
        and post-terminal counter drops are the plan's accepted policy.

        Generation boundary (F19): a buffer stamped against a replaced corpus
        tree is dropped without writing, so telemetry buffered before the
        replacement does not land on a restored build that happens to carry
        the same ID. The check is stamp-based: a buffer created after the
        seal by a worker that outran the 409 guard carries the new generation
        and can land within the window between replacement completion and
        the post-replacement invalidation bump — operational telemetry
        (progress/counters) only, never canonical state.
        """
        with self._lock, self.repo._lock:
            entry = self._telemetry_buffers.get(build_id)
            if not entry:
                return False
            if int(entry.get("generation") or 0) != self._write_state_generation:
                # Buffered against a tree that no longer exists (F19).
                self._telemetry_buffers.pop(build_id, None)
                self._telemetry_flush_warning_builds.discard(build_id)
                return False
            if entry.get("deferred"):
                # A deferred retry is not due yet: the deadline (since + one
                # interval) keeps a failing store from being retried in a
                # tight loop by direct callers.
                if time.monotonic() - float(entry.get("since") or 0.0) < self._telemetry_flush_interval:
                    return False
            try:
                build = self.repo.get_build(build_id)
            except KeyError:
                # A genuinely missing build is a deletion, not a transient
                # failure: drop the buffer quietly.
                self._telemetry_buffers.pop(build_id, None)
                self._telemetry_flush_warning_builds.discard(build_id)
                return False
            except Exception:
                # A transient read error is not a deletion. Keep the buffer
                # for a later tick; push the deadline out so the shared timer
                # retries at its cadence instead of spinning on an always-due
                # entry.
                self._defer_telemetry_buffer(build_id, entry, block=False)
                return False
            if str(build.get("status") or "") in _TERMINAL_BUILD_STATUSES:
                self._telemetry_buffers.pop(build_id, None)
                self._telemetry_flush_warning_builds.discard(build_id)
                return False
            # Apply WITHOUT popping (F16): the buffer must survive a failed
            # commit. The entry object stays in the map untouched, so new
            # increments keep merging into it.
            self._apply_telemetry_entry(entry, build)
            try:
                self._commit_build_change_locked(build_id, build, {})
            except Exception:
                if self._telemetry_committed_locked(build_id, entry, build):
                    # Post-commit failure: the durable write landed. Dropping
                    # the buffer now is what keeps a blind retry from
                    # double-counting the additive deltas; the diagnostic
                    # stays visible.
                    self._telemetry_buffers.pop(build_id, None)
                    self._telemetry_flush_warning_builds.discard(build_id)
                    logger.warning(
                        "telemetry flush for build %s failed after its durable "
                        "commit; the buffer was dropped rather than replayed "
                        "(a retry could double-count metrics)",
                        build_id,
                        exc_info=True,
                    )
                    return True
                # Pre-commit failure: nothing durable landed. Keep the buffer
                # and defer the retry one interval.
                self._defer_telemetry_buffer(build_id, entry, block=True)
                return False
            self._telemetry_buffers.pop(build_id, None)
            self._telemetry_flush_warning_builds.discard(build_id)
            return True

    def _ensure_telemetry_timer_locked(self) -> None:
        """Start the flush timer on the first buffered store. Caller holds the manager lock.

        The thread is a daemon: the manager has no process-shutdown hook, and a
        daemon never blocks interpreter exit. It exits on its own once the buffer
        map is empty (build end, build discard, and folds all empty it), and a
        later store restarts it. The idle-exit check and its None assignment run
        under the manager lock together with the store path's liveness check, so
        a store can never be orphaned by a thread exiting underneath it.
        """
        thread = self._telemetry_timer
        if thread is not None and thread.is_alive():
            return
        self._telemetry_timer_stop.clear()
        thread = threading.Thread(
            target=self._telemetry_timer_loop,
            name="pdf-corpus-telemetry-flush",
            daemon=True,
        )
        self._telemetry_timer = thread
        thread.start()

    def _next_telemetry_flush_delay(self) -> float | None:
        """Seconds until the earliest pending buffer deadline, or None when idle.

        The plan's bound is "unflushed buffered progress/counters (<= one
        flush interval)". A fixed-interval poll cannot meet it: a buffer stored
        just after a poll waits nearly twice the interval. Scheduling the wait
        against the EARLIEST pending deadline meets the bound directly — the
        wait is exactly the time remaining to the nearest deadline, never
        negative. Merges keep the original `since`, so the oldest pending data
        bounds the wait (F17).
        """
        with self._lock:
            if not self._telemetry_buffers:
                return None
            now = time.monotonic()
            return max(
                0.0,
                min(
                    float(entry.get("since") or 0.0) + self._telemetry_flush_interval - now
                    for entry in self._telemetry_buffers.values()
                ),
            )

    def _telemetry_timer_loop(self) -> None:
        while True:
            delay = self._next_telemetry_flush_delay()
            if delay is None:
                # Idle: exit only if the buffer map is still empty under the
                # lock, so a store that raced the idle check is never orphaned
                # (the store path's liveness check and this exit share the
                # manager lock).
                with self._lock:
                    if not self._telemetry_buffers:
                        self._telemetry_timer = None
                        return
                continue
            if self._telemetry_timer_stop.wait(delay):
                return  # shutdown requested while waiting
            try:
                self._flush_due_telemetry()
            except Exception:
                # One build's unexpected failure must never kill the shared
                # timer while work remains (F16). The per-build sweep guard
                # defers any entry whose flush raised, so reaching this
                # branch means the sweep itself failed (deadline
                # bookkeeping). Wait one interval before recomputing the
                # delay: even that cannot become a busy loop over a possibly
                # zero delay (F-A backstop).
                logger.warning(
                    "telemetry flush sweep raised; the flush timer keeps running",
                    exc_info=True,
                )
                if self._telemetry_timer_stop.wait(self._telemetry_flush_interval):
                    return  # shutdown requested while backing off

    def _flush_due_telemetry(self) -> None:
        """Flush every build whose buffer has been pending for at least one interval."""
        now = time.monotonic()
        with self._lock:
            due = [
                build_id
                for build_id, entry in self._telemetry_buffers.items()
                if now - float(entry.get("since") or 0.0) >= self._telemetry_flush_interval
            ]
        for build_id in due:
            try:
                self._flush_telemetry_buffer(build_id)
            except Exception:
                # F16 isolation, second pass (F-A): the handled paths inside
                # _flush_telemetry_buffer cover known failure classes (write,
                # read, commit). An UNEXPECTED exception — a corrupt state
                # value, a future code path — must still neither starve the
                # builds behind it in this sweep nor leave the entry due at
                # zero delay, which is what spun the shared timer. Defer it
                # one interval and keep sweeping.
                self._defer_telemetry_after_unexpected_error(build_id)

    def _append_warning(self, build_id: str, message: str) -> None:
        with self._lock, self.repo._lock:
            build = self.repo.get_build(build_id)
            # A warning is a synchronous-class write (CORE-ID-014 visibility):
            # fold buffered telemetry into it so the warning never lands behind
            # older progress.
            folded = self._fold_telemetry_buffer(build_id, build)
            warnings = list(build.get("warnings") or [])
            if message in warnings:
                # The message is already durable and visible. When nothing
                # buffered needs landing either, skip the write entirely: a
                # warning channel that fires per consultation (the cache
                # client's failure warnings, §4.8) would otherwise cost one
                # full locked build.json rewrite per duplicate consultation.
                # The fold check above guarantees the duplicate optimization
                # can never strand pending telemetry.
                if not folded:
                    return
            else:
                warnings.append(message)
            build["warnings"] = warnings[-100:]
            self.repo.save_build(build)

    def _stage_cache_client(self, build_id: str) -> StageCacheClient:
        """The per-build stage-cache client, created on first touch (§4.9).

        The policy is the build's effective persisted ``stage_cache_policy``
        (canonical request location first, legacy top-level fallback; reuse
        is the default — see ``_effective_stage_cache_policy``). Cache
        warnings ride the established ``_append_warning`` channel (§4.8), so
        they stay visible to reviewers and travel with publications via
        ``provenance_warnings`` like every other build warning. An invalid
        persisted policy degrades to the default with a visible warning
        instead of failing the build (§4.8); the client's summary reports the
        policy it actually runs with, so the folded build summary always
        reflects the effective choice.
        """
        invalid_policy = False
        with self._lock:
            client = self._stage_cache_clients.get(build_id)
            if client is None:
                build = self.repo.get_build(build_id)
                policy, invalid_policy = _effective_stage_cache_policy(build)
                client = StageCacheClient(
                    get_stage_store(self.repo.root),
                    build_id=build_id,
                    policy=policy,
                    warn=lambda message: self._append_warning(build_id, message),
                )
                self._stage_cache_clients[build_id] = client
        if invalid_policy:
            # Outside the creation critical section: the warning is a durable
            # build write, and a corrupt policy must never become a reason to
            # hold the manager lock across extra work (§4.8 keeps it visible).
            self._append_warning(
                build_id,
                f"Build persisted an invalid stage cache policy; defaulting to '{POLICY_REUSE}' "
                "and keeping the cache available. Recreate the build to choose a policy explicitly.",
            )
        return client

    def _close_stage_cache(self, build_id: str) -> None:
        """Close a build's stage-cache participation at its terminal boundary (§4.9, §6).

        Flushes the batched access ledger (the build-end flush), folds the
        bounded visibility summary into build.json, and drops the client so the
        registry holds only in-flight builds. A build that never touched the
        cache machinery has no client and therefore no block: existing builds
        are unaffected. The block is operational telemetry — it never enters
        Records or publication payloads (PUB-ID-004).

        The fold is cumulative: a build can participate in the cache across
        more than one run (resume, hands-free mode, metadata reruns each close
        at their terminal boundary), and the block describes the build's TOTAL
        participation — a later run's summary merges into the earlier one
        instead of replacing it (external review F9).

        The fold is atomic: the read of the current block, the merge, and the
        write all happen under the manager and repository locks (manager-then-
        repository, the established order; both are reentrant, so the commit
        path re-acquiring them is safe). Two overlapping closes of one build
        — a terminal boundary racing a late rerun close, for example — must
        serialize: each reads the total the previous one wrote, and the block
        stays the build's cumulative participation (external review F4). The
        access flush runs before the fold: it is store-side state with its own
        lock, and losing it costs LRU order, never the build.

        The close never raises (F07): it runs while unwinding the terminal
        write, where an optional cache-telemetry failure — or a build deleted
        while its client was still alive — must not surface as a failed or
        corrupted build, and must not recreate a deleted build. The diagnostic
        stays visible instead.
        """
        with self._lock:
            client = self._stage_cache_clients.pop(build_id, None)
        if client is None:
            return
        try:
            client.flush_access()
            with self._lock, self.repo._lock:
                existing = self.repo.get_build(build_id).get("stage_cache")
                self._update(build_id, stage_cache=merge_stage_cache_summaries(existing, client.summary()))
        except Exception:
            logger.warning(
                "stage-cache close for build %s failed; the build state stands",
                build_id,
                exc_info=True,
            )

    def _drop_stage_cache_client(self, build_id: str) -> None:
        """Drop a build's stage-cache client without writing its build state.

        The discard path: the build workspace is deleted, so there is nothing
        to fold the visibility summary into — writing one would recreate the
        deleted build. The shared access ledger still flushes (LRU timestamps
        are store-side state), and any failure stays a visible diagnostic
        (§4.8). Pending telemetry and the flush-failure marker go with the
        client: both describe the discarded build.
        """
        with self._lock:
            client = self._stage_cache_clients.pop(build_id, None)
            self._telemetry_buffers.pop(build_id, None)
            self._telemetry_flush_warning_builds.discard(build_id)
        if client is None:
            return
        try:
            client.flush_access()
        except Exception:
            logger.warning(
                "stage-cache client drop for build %s failed to flush its access ledger",
                build_id,
                exc_info=True,
            )

    def _increment_metric(self, build_id: str, key: str, amount: int = 1) -> None:
        if not build_id:
            return
        # llm_metrics keys are recoverable telemetry counters (plan §7 W1):
        # buffer the delta additively instead of rewriting build.json per
        # attempt. The buffer is manager-only state, so this needs no disk read
        # and no repository lock; the flush merges deltas into the on-disk
        # counters. Unlike the old read-modify-write, a missing build no longer
        # raises here — the delta waits in the buffer and the flush drops it
        # together with the build.
        with self._lock:
            entry: dict[str, Any] = self._telemetry_buffers.get(build_id)
            if entry is None:
                # Stamp the current write-state generation (F19); merges keep
                # the original stamp so a buffer buffered against a replaced
                # tree is refused by the flush's generation check.
                entry = {
                    "fields": {},
                    "metrics": {},
                    "since": time.monotonic(),
                    "generation": self._write_state_generation,
                }
                self._telemetry_buffers[build_id] = entry
            metrics = entry["metrics"]
            metrics[key] = int(metrics.get(key) or 0) + int(amount)
            self._ensure_telemetry_timer_locked()

    def page_marker_chooser(self, request: dict[str, Any]) -> Any:
        """A callable that asks the configured model which candidate lines are printed page numbers."""
        roles = _provider_roles(request)

        def ask(candidates: list[dict[str, Any]]) -> list[int]:
            listing = "\n".join(
                f'{c["id"]}: "{c["text"]}"  (before: "{c["before"]}" | after: "{c["after"]}")' for c in candidates
            )
            prompt = (
                "Below are short lines from a plain-text source, each with the line before and after it. "
                "Choose the lines that are PRINTED PAGE NUMBERS (folios or page markers such as 32, [32], "
                "Page 32, - 32 -, xii), which appear once per page in increasing order. Do NOT choose chapter "
                "numbers, list numbers, footnote numbers, dates, years, verse numbers, or lines that are part of "
                "the text. If you are not confident, return an empty list.\n\n"
                f"{listing}\n\nAnswer as JSON: {{\"page_marker_ids\": [ids]}}"
            )
            def invoke(role: str, attempts: int, escalated: bool) -> dict[str, Any]:
                if role not in roles:
                    raise LookupError("No review provider is configured for this build.")
                return self._chat_json(
                    request, prompt, response_model=PageMarkerChoiceModel, max_tokens=1200,
                    schema_name="page_marker_choice", attempts=attempts,
                    roles=(role,), escalated=escalated,
                )

            # One trace per detection. Every failure, including an unresolvable
            # pipeline, propagates: the ingestion caller keeps the deterministic
            # detection result and records why the model pass failed.
            session = (
                PageMarkerChoiceSession.open(request)
                if request.get("_pipeline_bindings")
                else PageMarkerChoiceSession.open()
            )
            try:
                result = session.run(invoke, response_contract="page_marker_choice", providers=roles)
            except InterruptedError:
                session.finish(cancelled=True)
                raise
            except Exception:
                session.finish()
                raise
            session.finish()
            return [int(i) for i in result.get("page_marker_ids") or []]

        return ask

    def _chat_json(
        self,
        request: dict[str, Any],
        prompt: str,
        *,
        response_model: type[BaseModel],
        max_tokens: int = 4096,
        schema_name: str = "derridai_corpus",
        attempts: int = 2,
        build_id: str = "",
        roles: tuple[str, ...] = ("primary", "review"),
        escalated: bool = False,
    ) -> dict[str, Any]:
        """Generate typed JSON through the shared structured-completion policy.

        Provider-native JSON Schema is requested when supported. Syntax repair,
        cutoff classification, retry prompts, token-budget growth, schema
        validation, and structured-output metrics are centralized in
        complete_structured_json. This method keeps Corpus Builder-specific
        provider escalation, tracing, stage metrics, and cancellation.
        """
        schema = response_model.model_json_schema()
        request_chain: list[tuple[str, dict[str, Any]]] = [("primary", request)] if "primary" in roles else []
        reviewer = request.get("_review_provider")
        if "review" in roles and isinstance(reviewer, dict) and reviewer:
            request_chain.append(("review", reviewer))
        if not request_chain:
            raise LookupError("No review provider is configured for this build.")

        all_failures: list[str] = []
        all_failure_details: list[FailureDisposition] = []
        timed_out = False
        any_truncated = False

        def run_role(
            role: str,
            active_request: dict[str, Any],
            *,
            provider: str,
            model: str,
            base_url: str | None,
            api_key: str | None,
            generation: Any,
            escalating: bool,
        ) -> dict[str, Any]:
            """Run one provider role while keeping trace state scoped to that role."""
            if escalating and build_id:
                self._increment_metric(build_id, "escalations")

            timeout_key = (
                "manifest" if "manifest" in schema_name else
                "reconciliation" if "reconciliation" in schema_name else
                "segmentation" if ("boundar" in schema_name or "segment" in schema_name) else
                "discourse" if "record_discourse" in schema_name else
                "quotation" if "record_quotation" in schema_name else
                "indexing"
            )
            attempt_state: dict[int, tuple[Any, str]] = {}
            capacity_key = provider_capacity_key(
                provider_profile_id=str(active_request.get("provider_profile_id") or "") or None,
                provider=provider,
                base_url=base_url,
                model=model,
            )
            capacity_limit = provider_limit(
                active_request.get("max_concurrent_requests"), default=1, maximum=64
            )

            initial_note = ""
            if escalating:
                initial_note = (
                    "\n\nESCALATION REVIEW: a first-pass model could not produce a valid structured "
                    "answer. Independently perform the task from the supplied source evidence and "
                    "return ONLY one complete JSON object matching the schema."
                )

            def retry_guidance(error: Exception) -> str:
                if "field_evidence" not in str(error):
                    return ""
                return (
                    "The validation error concerns evidence, not the metadata value. For every "
                    "field whose assessment outcome is supported_value and whose schema requires "
                    "evidence, include a field_evidence object with at least one valid current-record "
                    "block_id. Use the block IDs shown in the source context; never invent IDs and "
                    "never omit the evidence object for a supported value."
                )

            def note_metric(name: str, amount: int) -> None:
                if build_id:
                    self._increment_metric(build_id, name, amount)

            def attempt_started(context: StructuredAttemptContext) -> None:
                structured_counter = request.get("_structured_call_counter")
                if isinstance(structured_counter, dict):
                    structured_counter["attempts"] = (
                        int(structured_counter.get("attempts") or 0) + 1
                    )
                    structured_counter["provider_input_chars"] = (
                        int(structured_counter.get("provider_input_chars") or 0)
                        + len(context.prompt)
                    )
                if build_id and self._cancelled(build_id):
                    raise InterruptedError("Corpus build cancelled")
                if build_id:
                    metric_stage = (
                        "manifest" if "manifest" in schema_name else
                        "segmentation" if ("boundar" in schema_name or "segment" in schema_name or "reconciliation" in schema_name) else
                        "metadata" if "record_" in schema_name else
                        "other"
                    )
                    self._increment_metric(build_id, f"{metric_stage}_calls")
                    if "record_discourse" in schema_name:
                        self._increment_metric(build_id, "discourse_calls")
                    elif "record_quotation" in schema_name:
                        self._increment_metric(build_id, "quotation_calls")
                    elif "record_indexing" in schema_name:
                        self._increment_metric(build_id, "indexing_calls")

                call_token = self._note_llm_call_start(
                    build_id, metric_stage_of(schema_name), provider, model, base_url
                )
                call_id = f"{build_id}:{call_token}" if build_id else ""
                attempt_state[context.attempt] = (call_token, call_id)
                if build_id:
                    self._llm_trace_start(
                        build_id,
                        call_id=call_id,
                        schema_name=schema_name,
                        role=role,
                        attempt=context.attempt,
                        provider=provider,
                        model=model,
                        prompt=context.prompt,
                        response_schema=schema,
                        generation=generation,
                        max_tokens=context.max_tokens,
                    )

            def request_once(context: StructuredAttemptContext) -> str:
                call_token, _ = attempt_state[context.attempt]

                def cancelled() -> bool:
                    return bool(build_id and self._cancelled(build_id))

                def waiting(snapshot: Any) -> None:
                    if build_id:
                        self._increment_metric(build_id, "provider_capacity_waits")

                try:
                    with capacity_coordinator.acquire(
                        "provider_generation",
                        capacity_key,
                        capacity_limit,
                        cancelled=cancelled if build_id else None,
                        on_wait=waiting,
                        priority="foreground" if request.get("_capacity_priority") == "foreground" else "background",
                    ) as permit:
                        if build_id and permit.waited_seconds > 0:
                            self._increment_metric(
                                build_id,
                                "provider_capacity_wait_ms",
                                int(round(permit.waited_seconds * 1000)),
                            )

                        def perform_request() -> str:
                            return self._with_transport_retry(
                                build_id,
                                chat_complete,
                                provider=provider,
                                model=model,
                                base_url=base_url,
                                api_key=api_key,
                                prompt=context.prompt,
                                options=generation,
                                json_mode=True,
                                json_schema=schema,
                                schema_name=schema_name,
                                max_tokens=context.max_tokens,
                                cancelled=(lambda: self._cancelled(build_id)) if build_id else None,
                                timeout_seconds=float(_stage_timeouts(active_request).get(timeout_key, 240)),
                                on_delta=(
                                    (lambda piece, token=call_token: self._note_llm_call_delta(build_id, token, piece))
                                    if build_id
                                    else None
                                ),
                            )

                        if provider == "ollama":
                            ollama_limit = capacity_coordinator.configured_limit(
                                "ollama_runtime",
                                "global",
                                fallback=max(1, int(settings.rag_ollama_max_concurrent)),
                            )

                            def waiting_ollama(snapshot: Any) -> None:
                                if build_id:
                                    self._increment_metric(build_id, "ollama_capacity_waits")

                            with capacity_coordinator.acquire(
                                "ollama_runtime",
                                "global",
                                ollama_limit,
                                cancelled=cancelled if build_id else None,
                                on_wait=waiting_ollama,
                                priority="foreground" if request.get("_capacity_priority") == "foreground" else "background",
                            ) as ollama_permit:
                                if build_id and ollama_permit.waited_seconds > 0:
                                    self._increment_metric(
                                        build_id,
                                        "ollama_capacity_wait_ms",
                                        int(round(ollama_permit.waited_seconds * 1000)),
                                    )
                                return perform_request()
                        return perform_request()
                finally:
                    self._note_llm_call_end(build_id, call_token)

            def validate(value: dict[str, Any]) -> dict[str, Any]:
                parsed = response_model.model_validate(value)
                return parsed.model_dump(mode="json")

            def attempt_finished(outcome: StructuredAttemptOutcome[dict[str, Any]]) -> None:
                structured_counter = request.get("_structured_call_counter")
                if isinstance(structured_counter, dict) and outcome.raw_response is not None:
                    structured_counter["provider_output_chars"] = (
                        int(structured_counter.get("provider_output_chars") or 0)
                        + len(outcome.raw_response)
                    )
                    structured_counter["provider_responses"] = (
                        int(structured_counter.get("provider_responses") or 0) + 1
                    )
                if not build_id:
                    return
                _, call_id = attempt_state.pop(outcome.context.attempt, (None, ""))
                if outcome.error is not None:
                    self._llm_trace_finish(
                        build_id,
                        call_id,
                        raw_response=outcome.raw_response,
                        error=f"{type(outcome.error).__name__}: {outcome.error}",
                    )
                    return
                self._llm_trace_finish(
                    build_id,
                    call_id,
                    raw_response=outcome.raw_response,
                    validated_response=outcome.value,
                )

            return complete_structured_json(
                request_once,
                prompt=prompt,
                validate=validate,
                attempts=attempts,
                max_tokens=max_tokens,
                max_token_cap=8192,
                initial_note=initial_note,
                retry_guidance=retry_guidance,
                on_attempt_start=attempt_started,
                on_attempt_finish=attempt_finished,
                on_metric=note_metric,
            )

        for chain_index, (role, active_request) in enumerate(request_chain):
            provider, model, base_url, api_key, generation = _llm_config(active_request)
            try:
                return run_role(
                    role,
                    active_request,
                    provider=provider,
                    model=model,
                    base_url=base_url,
                    api_key=api_key,
                    generation=generation,
                    escalating=chain_index > 0 or escalated,
                )
            except InterruptedError:
                raise
            except StructuredCompletionError as exc:
                failure = exc.last_error or exc
                all_failures.append(f"{role} {provider}/{model}: {failure}")
                all_failure_details.append(failure_disposition(exc))
                timed_out = timed_out or exc.timed_out
                any_truncated = any_truncated or exc.truncated

        raise StructuredOutputError(
            "LLM structured output failed after bounded retry"
            + (" and review-provider escalation" if len(request_chain) > 1 else "")
            + ": " + " | ".join(all_failures),
            failures=all_failures,
            timed_out=timed_out,
            truncated=any_truncated,
            failure_details=all_failure_details,
        )

    def _document_manifest_call(
        self, session: DocumentManifestSession, request: dict[str, Any], prompt: str, *, max_tokens: int, build_id: str,
    ) -> dict[str, Any]:
        """Ask for the document manifest through the corpus_document_manifest pipeline, one provider role per stage."""

        def invoke(role: str, attempts: int, escalated: bool) -> dict[str, Any]:
            if role not in _provider_roles(request):
                raise LookupError("No review provider is configured for this build.")
            return self._chat_json(
                request, prompt, response_model=DocumentManifestModel, max_tokens=max_tokens,
                schema_name="derridai_document_manifest", attempts=attempts, build_id=build_id,
                roles=(role,), escalated=escalated,
            )

        return session.run(invoke, response_contract="derridai_document_manifest", providers=_provider_roles(request))

    def _record_document_manifest_pipeline(self, build_id: str, session: DocumentManifestSession) -> None:
        """Keep which pipeline ran each analysis beside the manifest, not in it.

        The manifest itself is sent verbatim in metadata-enrichment prompts, so the identity
        lives in its own checkpoint.
        """
        if not build_id or not session.last_path:
            return
        runs = list(self.repo.load_checkpoint(build_id, "document_manifest_pipeline", {}).get("runs") or [])
        runs.append({**session.identity(), "recorded_at": iso_now()})
        self.repo.save_checkpoint(build_id, "document_manifest_pipeline", {"runs": runs[-20:]})

    def _document_manifest(self, asset: dict[str, Any], blocks: list[dict[str, Any]], request: dict[str, Any], build_id: str, *, allow_cache_read: bool = True) -> dict[str, Any]:
        """One document-manifest analysis.

        ``allow_cache_read=False`` serves an explicit independent re-evaluation
        (``regenerate_manifest``): it bypasses the cross-build layer read so the
        reviewer gets a freshly executed judgement (§4.5), while a successful fresh
        proposal still publishes for ordinary repeated builds. The build-time path
        (``_prepare_build_scope``) is reuse-eligible.
        """
        metadata = asset.get("metadata") or {}
        media_kind = str(asset.get("media_kind") or "pdf")
        metadata_label = "PDF metadata" if media_kind == "pdf" else "source metadata"
        metadata_method = "pdf_metadata" if media_kind == "pdf" else "source_metadata"
        reviewed_layout = asset.get("document_layout") if isinstance(asset.get("document_layout"), dict) and asset.get("document_layout", {}).get("confirmed_by") == "human" else {}
        # Sample the whole document rather than assuming the front matter is
        # representative. Headings plus front/middle/end blocks reveal later
        # section transitions, notes and bibliographic regions without sending a
        # book-sized prompt.
        chosen: list[dict[str, Any]] = []
        seen: set[str] = set()
        def add_many(items: list[dict[str, Any]]) -> None:
            for block in items:
                block_id = str(block.get("block_id") or "")
                if block_id and block_id not in seen:
                    chosen.append(block)
                    seen.add(block_id)
        add_many(blocks[:40])
        add_many([block for block in blocks if block.get("type") == "heading"][:50])
        midpoint = max(0, len(blocks) // 2 - 15)
        add_many(blocks[midpoint:midpoint + 30])
        add_many(blocks[-40:])
        chosen = sorted(chosen[:140], key=lambda b: (int(b.get("page") or 0), str(b.get("block_id") or "")))
        limits = _stage_limits(request)
        context = _context_window(request)
        # Keep manifest analysis representative across the whole book even on
        # smaller local contexts. We reduce the number/size of excerpts rather
        # than truncating the end of a front-loaded prompt.
        manifest_input_tokens = 12000 if not context else max(2200, min(12000, context - limits["manifest_num_predict"] - 1800))
        sample_char_budget = max(8000, manifest_input_tokens * 4)
        if chosen:
            max_samples = max(12, min(len(chosen), sample_char_budget // 720))
            if len(chosen) > max_samples:
                indices = sorted({round(i * (len(chosen) - 1) / max(1, max_samples - 1)) for i in range(max_samples)})
                chosen = [chosen[index] for index in indices]
        per_excerpt = max(280, min(900, sample_char_budget // max(1, len(chosen)) - 100))
        def excerpt(block: dict[str, Any]) -> str:
            if media_kind == "audio" or block.get("locator_kind") == "time":
                location = block.get("time_label") or f"{block.get('start')}–{block.get('end')} seconds"
                locator = f"audio time={location} speaker={block.get('speaker')!r}"
            elif block.get("page") is not None:
                locator = f"{media_kind} p.{block['page']} label={block.get('printed_page_label')!r}"
            else:
                locator = f"{media_kind} source unit"
            return f"[{block['block_id']} {locator} {block.get('type', 'paragraph')}] {str(block.get('text') or '')[:per_excerpt]}"

        sample_text = "\n".join(excerpt(block) for block in chosen)[:sample_char_budget]
        prompt = f"""You are establishing a source-bound document manifest for an auditable scholarly corpus build.
Use only evidence in the supplied {metadata_label} and source blocks. Use null when unsupported. Never fill bibliographic facts from general knowledge. Distinguish a physical page index from a printed page label. Audio timestamps and source-unit identifiers are not pages. The manifest will be inherited deterministically by generated records, so be conservative.

Source media: {media_kind}
{metadata_label}: {json.dumps(metadata, ensure_ascii=False)}
Filename: {asset.get('filename')}
Reviewer-confirmed document structure (authoritative where present): {json.dumps(reviewed_layout, ensure_ascii=False)}
Strategic whole-document sample:
{sample_text}

Return one JSON object matching the schema. `main_text_start_page` and `main_text_end_page` are physical pages only for PDF/image sources when supported; use null for audio and other media. `document_is_translation` should be null unless the source itself supports that conclusion. `translation_method` must be null or one of "original", "human_translation", "machine_translation"; keep it null unless the source itself supports that conclusion — a translation flag alone never identifies the method, so never default to "original" and never invent a method.
"""
        # Cross-build layer consult (I6): a repeated build of the same document reuses
        # the machine manifest proposal instead of re-asking the model. An explicit
        # re-evaluation (regenerate_manifest) passes allow_cache_read=False and bypasses
        # the read (§4.5), while still publishing its fresh proposal on success. A layer
        # hit skips the model call, never the install gate or the deterministic
        # post-processing below.
        pipeline = _manifest_pipeline_identity(request)
        layer_key = (
            _manifest_layer_key(
                request, media_kind=media_kind, metadata=metadata,
                filename=str(asset.get("filename") or ""), reviewed_layout=reviewed_layout,
                sample_text=sample_text, pipeline=pipeline,
            )
            if pipeline is not None
            else None
        )
        result: dict[str, Any] | None = None
        if allow_cache_read and layer_key is not None:
            manifest_client = self._stage_cache_client(build_id)
            consulted = manifest_client.consult(
                "document_manifest", layer_key, current_identity=_manifest_layer_identity(request),
            )
            if consulted.hit:
                cached = _manifest_layer_payload(consulted.payload or b"")
                if cached is not None:
                    # The payload passed the install gate: the origin joins
                    # the ledger at acceptance (external review F5).
                    manifest_client.record_install_acceptance("document_manifest", consulted)
                    result = cached
                else:
                    manifest_client.record_install_rejection("document_manifest", layer_key, consulted)
                    self._append_warning(
                        build_id,
                        "A document-manifest layer hit failed install-gate validation; the "
                        f"manifest was recomputed (key digest {(consulted.key_digest or '')[:12]}).",
                    )

        # One trace per analysis. If the pipeline cannot be resolved no model is asked and the
        # embedded-metadata fallback below applies, with the reason in the build warning.
        session: DocumentManifestSession | None = None
        model_succeeded = False
        if result is None:
            try:
                session = (
                    DocumentManifestSession.open(request)
                    if request.get("_pipeline_bindings")
                    else DocumentManifestSession.open()
                )
                result = self._document_manifest_call(
                    session, request, prompt, max_tokens=limits["manifest_num_predict"], build_id=build_id,
                )
                model_succeeded = True
            except InterruptedError:
                if session is not None:
                    session.finish(cancelled=True)
                raise
            except Exception as exc:
                self._append_warning(build_id, f"Document manifest used {metadata_label.replace(' ', '-')} fallback: {exc}")
                result = DocumentManifestModel(
                    title=metadata.get("title") or None,
                    document_author=metadata.get("author") or None,
                    notes=f"LLM manifest unavailable; values are limited to embedded {metadata_label}.",
                ).model_dump(mode="json")
            if session is not None:
                session.finish()
                self._record_document_manifest_pipeline(build_id, session)
            # Publish the raw machine proposal only on success — the embedded-metadata
            # fallback is never a layer (§4.5). A publication failure degrades to a
            # visible skip inside the client; it never fails the build.
            if model_succeeded and layer_key is not None:
                self._stage_cache_client(build_id).publish("document_manifest", [PublishEntry(
                    layer_key=layer_key,
                    stage="document_manifest",
                    model_identity=_manifest_layer_identity(request),
                    meta={"response_schema": _DOCUMENT_MANIFEST_SCHEMA},
                    payload=json.dumps(result, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                )])
        # Embedded source metadata is a deterministic source assertion. A model
        # may enrich missing bibliography, but must not replace an author
        # explicitly declared by the source file.
        if metadata.get("author"):
            result["document_author"] = str(metadata["author"]).strip()
            result["document_author_source"] = metadata_method
            result["document_author_assertion"] = {
                "field": "document_author",
                "value": result["document_author"],
                "status": "deterministic",
                "method": metadata_method,
                "checked": True,
                "confidence": 1.0,
                "reason": f"Author value was read from embedded {metadata_label}.",
            }
        # A deterministic start-page inference (only present when it is more than 90% sure) outranks
        # the model's guess; the clues travel with the value so the reviewer can check them.
        inferred = asset.get("main_text_start_inference")
        if isinstance(inferred, dict) and inferred.get("offered") and isinstance(inferred.get("page"), int):
            result["main_text_start_page"] = inferred["page"]
            result["main_text_start_inference"] = {key: inferred.get(key) for key in ("page", "confidence", "clues")}
        # Human-confirmed document structure outranks LLM page-range inference.
        if reviewed_layout:
            layout_start = reviewed_layout.get("main_text_pdf_start")
            bibliography_start = reviewed_layout.get("bibliography_pdf_start")
            if isinstance(layout_start, int):
                result["main_text_start_page"] = layout_start
                # A reviewer-defined start with no bibliography/end marker means
                # the main text remains open-ended; do not preserve an LLM-guessed
                # end page that could reclassify later records as apparatus.
                result["main_text_end_page"] = None
            if isinstance(bibliography_start, int) and bibliography_start > 1:
                result["main_text_end_page"] = bibliography_start - 1
        if asset.get("media_kind", "pdf") not in {"pdf", "image"}:
            result["main_text_start_page"] = None
            result["main_text_end_page"] = None
            result.pop("main_text_start_inference", None)
        result["pdf_metadata"] = metadata
        result["source_asset_id"] = asset["asset_id"]
        result["sampled_block_ids"] = [block["block_id"] for block in chosen]
        from ..source.source_media import apply_deterministic_ingest_metadata
        return apply_deterministic_ingest_metadata(result, asset)

    def _catalog_enrich_manifest(self, manifest: dict[str, Any], request: dict[str, Any], build_id: str) -> dict[str, Any]:
        """Fill missing work-level bibliography through the same multi-catalog LLM path used by Works.

        Source-derived manifest values remain authoritative. Public catalogue values only
        fill blanks and are recorded separately for audit. Catalogue/network failure is
        non-fatal and never pauses corpus construction.
        """
        title = str(manifest.get("title") or manifest.get("document_title") or "").strip()
        if not title:
            return manifest
        current = {
            "document_title": manifest.get("title"),
            "short_title": manifest.get("short_title"),
            "original_title": manifest.get("original_title"),
            "document_author": manifest.get("document_author"),
            "document_type": manifest.get("document_type"),
            "publisher": manifest.get("publisher"),
            "publication_place": manifest.get("publication_place"),
            "publication_year": manifest.get("publication_year"),
            "edition": manifest.get("edition"),
            "translator": manifest.get("translator"),
            "isbn": manifest.get("isbn"),
            "document_language": manifest.get("language"),
            "original_language": manifest.get("original_language"),
            "document_is_translation": manifest.get("document_is_translation"),
        }
        try:
            # Local import keeps the corpus builder lightweight in test/runtime
            # contexts that do not initialize Chroma until the Works tool is used.
            from ..llm_tools import run_work_metadata_lookup
            generation = request.get("generation")
            body = WorkMetadataRequest(
                works=[WorkMetadataSeed(work=title, current_metadata=current)],
                provider=request.get("provider") or "ollama",
                model=request.get("model"),
                base_url=request.get("base_url"),
                api_key=request.get("api_key"),
                generation=generation,
                provider_profile_id=request.get("provider_profile_id"),
            )
            proposal = run_work_metadata_lookup(
                body.works[0], body,
                cancelled=(lambda: self._cancelled(build_id)) if build_id else None,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            self._append_warning(build_id, f"Automatic bibliographic lookup was unavailable; continuing with source-derived metadata ({exc}).")
            return manifest
        changes = proposal.get("changes") if isinstance(proposal.get("changes"), dict) else {}
        mapping = {
            "document_title": "title", "short_title": "short_title", "original_title": "original_title",
            "document_author": "document_author", "document_type": "document_type", "publisher": "publisher",
            "publication_place": "publication_place", "publication_year": "publication_year", "edition": "edition",
            "translator": "translator", "isbn": "isbn", "document_language": "language",
            "original_language": "original_language", "document_is_translation": "document_is_translation",
        }
        applied: dict[str, Any] = {}
        for source_field, manifest_field in mapping.items():
            proposed = changes.get(source_field)
            if proposed in (None, "", []):
                continue
            if manifest.get(manifest_field) in (None, "", []):
                manifest[manifest_field] = proposed
                applied[manifest_field] = proposed
        manifest["catalog_metadata"] = {
            "source": proposal.get("catalog_source"),
            "sources_tried": proposal.get("catalog_sources_tried") or [],
            "confidence": proposal.get("confidence"),
            "match_reason": proposal.get("match_reason") or proposal.get("message"),
            "applied_missing_fields": applied,
        }
        return manifest

    def _llm_text_noise_pass(
        self,
        build_id: str,
        records: list[dict[str, Any]],
        request: dict[str, Any],
        threshold: float,
    ) -> None:
        """Optional second reader: may only raise the deterministic noise score."""
        # One session for the whole pass: one trace covers every Record the pass
        # asked about, and each fused report carries that trace's identity.
        roles = _provider_roles(request)
        try:
            session = (
                TextNoiseSession.open(request)
                if request.get("_pipeline_bindings")
                else TextNoiseSession.open()
            )
        except RuntimeError as exc:
            # An unresolvable assignment keeps every deterministic score.
            self._append_warning(
                build_id,
                f"Text-noise second reader skipped: {exc}; deterministic scores kept.",
            )
            return

        def make_invoke(prompt: str):
            def invoke(role: str, attempts: int, escalated: bool) -> dict[str, Any]:
                if role not in roles:
                    raise LookupError("No review provider is configured for this build.")
                return self._chat_json(
                    request, prompt, response_model=TextNoiseLlmResult, max_tokens=256,
                    schema_name="derridai_text_noise", build_id=build_id,
                    attempts=attempts, roles=(role,), escalated=escalated,
                )
            return invoke

        for record in records:
            current = record.get("text_noise") if isinstance(record.get("text_noise"), dict) else {}
            try:
                det = float(current.get("deterministic_score") or current.get("score") or 0)
            except (TypeError, ValueError):
                det = 0.0
            if not should_ask_llm(det):
                continue
            excerpt = str(record.get("text") or "")[:500]
            try:
                parsed = session.run(
                    make_invoke(f"{TEXT_NOISE_LLM_PROMPT}\n\nTEXT:\n{excerpt}"),
                    response_contract="derridai_text_noise",
                    providers=roles,
                )
            except InterruptedError:
                # Cancellation aborts the pass with a cancelled trace instead of
                # degrading into per-record warnings.
                session.finish(cancelled=True)
                raise
            except Exception as exc:  # noqa: BLE001 - a noise pass must not abort the build
                self._append_warning(
                    build_id,
                    f"{record.get('record_id')}: text-noise LLM pass failed ({exc}); deterministic score kept.",
                )
                continue
            record["text_noise"] = fuse_record_noise(
                current,
                None,
                llm_score=parsed.get("noise"),
                llm_confidence=parsed.get("confidence"),
                threshold=threshold,
            )
            noise = record["text_noise"]
            noise["prompt_version"] = TEXT_NOISE_PROMPT_VERSION
            noise["pipeline"] = session.identity()
            if parsed.get("reason"):
                noise["llm_reason"] = str(parsed.get("reason") or "")[:500]
        session.finish()

    def _apply_source_illegibility(
        self,
        build_id: str,
        records: list[dict[str, Any]],
        request: dict[str, Any],
        source_quality: dict[str, Any],
        pages: list[dict[str, Any]] | None,
        report_progress: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        """Score illegibility, flag source problems, and compute the 10% trash ratio.

        Runs after record construction and deterministic cleanup, before metadata
        enrichment, so garbled OCR is not sent to discourse/quotation/indexing.
        """
        preparation_base = json.loads(json.dumps(records))
        try:
            threshold = float(request.get("noise_unusable_threshold"))
        except (TypeError, ValueError):
            threshold = float(DEFAULT_NOISE_THRESHOLD)
        threshold = max(0.0, min(100.0, threshold))
        self._attach_ingest_noise(records, request, pages, threshold)
        if request.get("llm_assess_text_noise"):
            self._llm_text_noise_pass(build_id, records, request, threshold)
        blocking_pages = set(int(value) for value in (source_quality.get("blocking_pages") or []))
        for record in records:
            record_pages = set(int(value) for value in (record.get("pdf_pages") or []) if isinstance(value, int))
            affected = sorted(record_pages & blocking_pages)
            issues = list(record.get("source_quality_issues") or [])
            if affected:
                page_findings = [item for item in (source_quality.get("issues") or []) if int(item.get("page") or 0) in affected]
                issues.append({
                    "code": "source_quality_blocking", "severity": "blocking", "pages": affected,
                    "message": "The PDF text layer contains replacement or control characters on one or more pages.",
                    "page_findings": page_findings,
                })
            glyph_issues = _record_extraction_quality_issues(record)
            for item in glyph_issues:
                item.setdefault("severity", "blocking")
            issues.extend(glyph_issues)
            noise = record.get("text_noise") if isinstance(record.get("text_noise"), dict) else {}
            if glyph_issues:
                noise["score"] = max(float(noise.get("score") or 0), 88.0)
                noise["unusable"] = float(noise["score"]) >= threshold
                reasons = list(noise.get("reasons") or [])
                if "fragmented_glyph_layout" not in reasons:
                    reasons.append("fragmented_glyph_layout")
                noise["reasons"] = reasons
                record["text_noise"] = noise
            pages_list = sorted(record_pages)
            if noise.get("unusable"):
                reasons = list(noise.get("reasons") or [])
                if "low_raster_quality" in reasons:
                    issues.append({
                        "code": "low_raster_quality",
                        "severity": "blocking",
                        "pages": pages_list,
                        "message": "Embedded page image resolution is too low to trust as a scholarly scan.",
                    })
                if "high_text_noise" in reasons or float(noise.get("score") or 0) >= threshold:
                    issues.append({
                        "code": "illegible_text",
                        "severity": "blocking",
                        "pages": pages_list,
                        "message": "Extracted text does not look like words in a writing system.",
                        "noise": noise.get("score"),
                    })
            # Deduplicate by code so a re-run does not stack identical findings.
            seen: set[str] = set()
            unique: list[dict[str, Any]] = []
            for item in issues:
                code = str(item.get("code") or "")
                if code in seen:
                    continue
                seen.add(code)
                unique.append(item)
            if unique:
                record["source_quality_issues"] = unique
                record["needs_review"] = True
                record["review_reason"] = (
                    "Source extraction issue: inspect the affected source, correct the reviewed "
                    "record text when appropriate, or rebuild/re-extract the source before acceptance."
                )
        records[:] = self._persist_preparation_records(
            build_id, preparation_base, records, report_progress=report_progress,
        )
        trash_quality = _trash_quality_report(records, source_quality)
        # Read-modify-write under the double lock (see _update): a cancel, pause,
        # or telemetry flush landing mid-construction must not be clobbered by
        # this stale snapshot, nor lost to it.
        with self._lock, self.repo._lock:
            current_build = self.repo.get_build(build_id)
            current_build["trash_quality"] = trash_quality
            self.repo.save_build(current_build)
        if trash_quality["exceeds_threshold"]:
            self._append_warning(
                build_id,
                f"{trash_quality['trash_record_count']} of {trash_quality['record_count']} records "
                f"({round(float(trash_quality['trash_ratio']) * 100, 1)}%) appear unusable. "
                "Review the source quality before continuing enrichment.",
            )
        return trash_quality

    def _attach_ingest_noise(
        self,
        records: list[dict[str, Any]],
        request: dict[str, Any],
        pages: list[dict[str, Any]] | None,
        threshold: float,
    ) -> None:
        """Copy page scores computed at PDF ingest onto records; do not rescore text here."""
        asset_id = str(request.get("asset_id") or "")
        extraction_noise: dict[str, Any] | None = None
        if asset_id:
            try:
                extraction_noise = self.repo.get_asset(asset_id).get("extraction_noise")
            except Exception:  # noqa: BLE001
                extraction_noise = None
        page_rows = {
            int(item.get("page") or 0): item
            for item in ((extraction_noise or {}).get("pages") or [])
            if int(item.get("page") or 0) > 0
        }
        if not page_rows:
            annotate_text_noise(records, pages=pages, threshold=threshold)
            return
        unmatched: list[dict[str, Any]] = []
        for record in records:
            rec_pages = [int(value) for value in (record.get("pdf_pages") or []) if isinstance(value, int)]
            hits = [page_rows[page] for page in rec_pages if page in page_rows]
            if not hits:
                unmatched.append(record)
                continue
            best = max(hits, key=lambda item: float(item.get("score") or 0))
            record["text_noise"] = {
                "score": best.get("score"),
                "deterministic_score": best.get("score"),
                "raster_score": None,
                "threshold": threshold,
                "unusable": bool(best.get("unusable")),
                "reasons": list(best.get("reasons") or []),
                "method": "ingest_page",
                "effective_dpi": best.get("effective_dpi"),
            }
        if unmatched:
            annotate_text_noise(unmatched, pages=pages, threshold=threshold)



    def _run(self, build_id: str, request: dict[str, Any], resume: bool = False) -> None:
        """Coordinate checkpointed stages; retain failure/cancellation recovery at one boundary."""
        try:
            self._update(build_id, stage="preparing", text_review_available_at=None)
            scope = self._prepare_build_scope(build_id, request, resume)
            if scope is None:
                return
            self._update(build_id, stage="constructing_topology")
            records = self._construct_build_topology(build_id, request, resume, scope)
            self._update(build_id, stage="enriching")
            records = self._schedule_build_enrichment_with_lock_recovery(
                build_id,
                request,
                scope.manifest,
                records,
            )
            self._update(build_id, stage="finalizing_review")
            self._finalize_build_review(build_id, scope, records)
            if AutonomousPolicy.from_request(request).enabled:
                self.run_autonomous(build_id, request)
        except InterruptedError as exc:
            if self.repo.get_build(build_id).get("pause_requested"):
                self._update(build_id, status="cancelled", stage="paused", finished_at=iso_now(), error=None, resumable=True, paused=True, pause_requested=False, retrying_segmentation=False)
            else:
                self._update(build_id, status="cancelled", stage="cancelled", finished_at=iso_now(), error=str(exc), resumable=True, paused=False, retrying_segmentation=False)
        except Exception as exc:
            # Checkpoints intentionally survive a failed stage. Transient storage
            # contention is operational, so do not turn it into a
            # terminal scholarly build failure after the bounded automatic retry.
            stage = str(self.repo.get_build(build_id).get("stage") or "unknown")
            if isinstance(exc, PersistenceBusyError):
                self._update(
                    build_id,
                    status="interrupted",
                    stage="interrupted",
                    interrupted_stage=stage,
                    finished_at=iso_now(),
                    error=(
                        f"{stage}: Durable storage remained busy while checkpointing. "
                        "Completed enrichment checkpoints were preserved; resume to continue."
                    ),
                    resumable=True,
                    retrying_segmentation=False,
                )
            else:
                self._update(
                    build_id,
                    status="failed",
                    stage="failed",
                    finished_at=iso_now(),
                    error=f"{stage}: {exc}",
                    resumable=True,
                    retrying_segmentation=False,
                )
        finally:
            with self._lock:
                self._cancel.discard(build_id)
            # The run is over and its terminal unwind already folded the buffer
            # into the terminal write; drop anything buffered after it so
            # post-terminal telemetry cannot linger (plan §7 W1 buffer lifetime).
            self._discard_telemetry_buffer(build_id)
            # The build's stage-cache participation ends here: flush the access
            # ledger, fold the bounded summary into build.json, drop the client
            # (§4.9, §6). Stage-wiring increments add their own boundaries for
            # pipelines that outlive this one (a metadata rerun keeps the build
            # open for review).
            self._close_stage_cache(build_id)

    def _prepare_build_scope(self, build_id: str, request: dict[str, Any], resume: bool) -> BuildScope | None:
        """Restore/review the manifest and conserve the authoritative source scope."""
        build = self._update(
            build_id,
            status="running",
            stage="resuming" if resume else "structure",
            progress=max(float(self.repo.get_build(build_id).get("progress") or 0.0), 0.03),
            started_at=self.repo.get_build(build_id).get("started_at") or iso_now(),
            finished_at=None,
            error=None,
            resumable=True,
        )
        asset = self.repo.get_asset(build["asset_id"])
        all_blocks = self.repo.load_blocks(build["asset_id"])
        blocks = [block for block in all_blocks if not block.get("excluded_reason")]
        layout = asset.get("document_layout") if isinstance(asset.get("document_layout"), dict) else {}
        raw_regions = layout.get("layout_regions") if isinstance(layout.get("layout_regions"), list) else []
        if raw_regions:
            from ..document_layout_regions import reading_sequence

            blocks = reading_sequence(
                blocks,
                [str(item.get("id")) for item in raw_regions if isinstance(item, dict) and item.get("id")],
            )

        if not blocks:
            raise ValueError("No SourceUnits were extracted from this source.")

        manifest = self.repo.load_checkpoint(build_id, "manifest") if resume else None
        if not isinstance(manifest, dict):
            manifest = self._document_manifest(asset, blocks, request, build_id)
            if bool(request.get("auto_enrich_work_metadata", True)):
                manifest = self._catalog_enrich_manifest(manifest, request, build_id)
            if isinstance(request.get("work_metadata"), dict) and request["work_metadata"]:
                # Reviewer-supplied, work-wide values travel with the manifest, so they survive resume and edits.
                manifest = {**manifest, "work_metadata": dict(request["work_metadata"])}
            supplied = request.get("document_metadata")
            if isinstance(supplied, dict) and supplied:
                # Supplied because detection on source load could not find them: the reviewer's values outrank
                # model and catalog inference, and are recorded so inherited assertions can say where they came from.
                manifest = {**manifest, **supplied, "reviewer_supplied": dict(supplied)}
            self.repo.save_checkpoint(build_id, "manifest", manifest)
        current_manifest_revision = int(self.repo.get_build(build_id).get("manifest_revision") or 1)
        self._update(build_id, stage="document_review", progress=max(float(build.get("progress") or 0), 0.12), manifest=manifest, manifest_revision=current_manifest_revision)

        # The document manifest describes the complete source. Page scope is a build-level
        # record-construction choice, so apply it only after bibliographic/document analysis
        # has had access to title pages and other work-level evidence.
        source_scope = request.get("source_scope") if isinstance(request.get("source_scope"), dict) else None
        scoped_blocks, selected_source_pages = select_source_pages(blocks, asset, source_scope)
        scoped_pages = [
            page
            for page in (asset.get("pages") or [])
            if not selected_source_pages or int(page.get("pdf_page") or 0) in set(selected_source_pages)
        ]
        if selected_source_pages:
            self._update(
                build_id,
                source_scope={
                    "pages": selected_source_pages,
                    "page_count": len(selected_source_pages),
                    "block_count": len(scoped_blocks),
                },
            )

        manifest_build = self.repo.get_build(build_id)
        prior_main_text_block_count = int(manifest_build.get("main_text_block_count") or 0)
        # The reviewed manifest defines the semantic-analysis region. Source
        # blocks outside it remain in the persisted source asset for audit.
        manifest_bounds_confirmed = bool(manifest_build.get("manifest_confirmed_at"))
        source_blocks = _manifest_main_text_blocks(
            scoped_blocks, manifest, bounds_confirmed=manifest_bounds_confirmed
        )
        # 0.56.0 hotfix: earlier automatic builds could accept an LLM-suggested
        # main-text range before human confirmation.  Dense final pages could
        # satisfy the old block-count plausibility guard and leave only the
        # tail of the PDF in topology.  On resume, detect that persisted scope
        # and rebuild segmentation/records from the full conserved source.
        source_scope_repair = bool(
            resume
            and not selected_source_pages
            and not manifest_bounds_confirmed
            and prior_main_text_block_count > 0
            and prior_main_text_block_count < len(source_blocks)
        )
        if source_scope_repair:
            self.repo.save_checkpoint(build_id, "segmentation_state", {})
            self.repo.save_checkpoint(build_id, "reconciliation_state", {})
            self.repo.save_checkpoint(build_id, "boundaries_partial", [])
            self._append_warning(
                build_id,
                "Recovered a previously truncated automatic main-text scope; segmentation is being rebuilt from the full extracted PDF source."
            )
        source_quality = page_source_quality_report(source_blocks, scoped_pages)
        self._update(build_id, source_quality=source_quality)
        semantic_blocks = _semantic_atoms(source_blocks)
        if len(semantic_blocks) < 2:
            semantic_blocks = source_blocks
        self._update(
            build_id, stage="segmenting", progress=max(float(build.get("progress") or 0), 0.12),
            semantic_atom_count=len(semantic_blocks), main_text_block_count=len(source_blocks),
        )
        return BuildScope(
            build=build,
            asset=asset,
            manifest=manifest,
            source_blocks=source_blocks,
            semantic_blocks=semantic_blocks,
            source_quality=source_quality,
            source_scope_repair=source_scope_repair,
            source_pages=scoped_pages,
        )

    def _construct_build_topology(
        self, build_id: str, request: dict[str, Any], resume: bool, scope: BuildScope,
    ) -> list[dict[str, Any]]:
        """Recover semantic boundaries, construct source-bound records, and checkpoint them."""
        asset, manifest = scope.asset, scope.manifest
        source_blocks, semantic_blocks = scope.source_blocks, scope.semantic_blocks
        source_quality, source_scope_repair = scope.source_quality, scope.source_scope_repair
        source_pages = scope.source_pages
        source_scope = request.get("source_scope") if isinstance(request.get("source_scope"), dict) else {}
        scoped_source = bool(source_scope.get("pages"))
        previous_build = self.repo.get_build(build_id)
        # A segmentation-blocked build intentionally has no authoritative final
        # boundary checkpoint. Resume retries unresolved semantic regions using
        # the currently selected provider/settings instead of reusing the
        # partial topology that caused the block.
        boundaries = None
        if resume and not source_scope_repair and not previous_build.get("segmentation_blocked"):
            boundaries = self.repo.load_checkpoint(build_id, "boundaries")
        topology_policy = request.get("topology_policy") if isinstance(request.get("topology_policy"), dict) else {}
        fixed_unit_records = str(topology_policy.get("mode") or "semantic") == "source_units"
        source_units_per_record = max(1, int(topology_policy.get("source_units_per_record") or 1))
        records_per_page = (
            max(1, int(topology_policy["records_per_page"]))
            if topology_policy.get("records_per_page") is not None
            else None
        )
        page_records = (
            _one_record_per_estimated_page(asset)
            and not fixed_unit_records
            and records_per_page is None
        )
        if fixed_unit_records or page_records or not isinstance(boundaries, list):
            segmentation_clock = time.monotonic()
            if fixed_unit_records:
                from .corpus_segmentation import source_unit_record_boundaries

                boundaries = source_unit_record_boundaries(source_blocks, source_units_per_record)
            elif page_records:
                from .corpus_segmentation import page_record_boundaries

                boundaries = page_record_boundaries(semantic_blocks)
            else:
                boundaries = self._segment(semantic_blocks, manifest, request, build_id)
            self._update(build_id, segmentation_elapsed_ms=int((time.monotonic()-segmentation_clock)*1000))
        if self._cancelled(build_id):
            raise InterruptedError("Corpus build cancelled")
        self._update(build_id, retrying_segmentation=False)
        # Whoever proposed the boundaries (the model, a checkpoint, a heuristic), a record must not
        # start or end mid-sentence. This is deterministic and idempotent, so it also repairs
        # checkpoints written before it existed.
        # The build's own ceiling bounds any join: sentence ends are preferred, never at the cost of the record size
        # the build asked for (the profile's generic limit let a small-record build grow records to 10,500 characters).
        ceiling = _record_sizing_policy(request, self._profile_for(build_id))["absolute_record_chars"]
        segmentation_language = str(
            manifest.get("language")
            or manifest.get("document_language")
            or ""
        ).strip() or None
        sentence_report: dict[str, Any] = {}
        if not page_records and not fixed_unit_records:
            boundaries, sentence_report = snap_boundaries_to_sentences(
                semantic_blocks,
                boundaries,
                hard_max_chars=ceiling,
                language=segmentation_language,
            )
        self._update(
            build_id,
            sentence_boundary_report={key: len(value) for key, value in sentence_report.items()},
            sentence_boundary_language_profile=language_segmentation_profile(
                segmentation_language,
                "\n".join(str(block.get("text") or "") for block in semantic_blocks[:8]),
            ),
        )
        self.repo.save_checkpoint(build_id, "boundaries", boundaries)

        self._update(build_id, stage="constructing_records", progress=max(float(self.repo.get_build(build_id).get("progress") or 0), 0.36))
        records = self.repo.load_records(build_id) if resume and not source_scope_repair else []
        preparation_base = json.loads(json.dumps(records))
        if not records:
            records = _construct_records(asset, source_blocks, boundaries)
            if records_per_page and _can_use_synthetic_record_pages(asset):
                _apply_synthetic_record_pages(records, records_per_page)
            _mark_segmentation_review(records, list(self.repo.get_build(build_id).get("segmentation_unresolved_regions") or []))
            boundary_suspect_count = (
                0
                if fixed_unit_records
                else annotate_boundary_suspects(records, segmentation_language)
            )
            if boundary_suspect_count:
                # Read-modify-write under the double lock (see _update): a cancel,
                # pause, or telemetry flush landing mid-construction must not be
                # clobbered by this stale snapshot, nor lost to it.
                with self._lock, self.repo._lock:
                    current_build = self.repo.get_build(build_id)
                    current_build["boundary_suspect_count"] = boundary_suspect_count
                    self.repo.save_build(current_build)
            # A bounded second-reader pass checks only heuristically suspicious
            # or already-demonstrated risky seams. It never rewrites source
            # topology on its own; it corroborates KEEP or creates an explicit
            # human-review recommendation with an exact source-block seam.
            # Suspicious-boundary second reading is advisory and must not delay first
            # record availability. Reviewers can invoke the boundary adjudicator on demand.
            second_reader = {"audited": 0, "keep": 0, "move": 0, "uncertain": 0, "failed": 0, "deferred": boundary_suspect_count}
            # Read-modify-write under the double lock (see _update): a cancel,
            # pause, or telemetry flush landing mid-construction must not be
            # clobbered by this stale snapshot, nor lost to it.
            with self._lock, self.repo._lock:
                current_build = self.repo.get_build(build_id)
                current_build.update({
                    "boundary_second_reader_count": int(second_reader.get("audited") or 0),
                    "boundary_second_reader_keep_count": int(second_reader.get("keep") or 0),
                    "boundary_second_reader_move_count": int(second_reader.get("move") or 0),
                    "boundary_second_reader_uncertain_count": int(second_reader.get("uncertain") or 0),
                    "boundary_second_reader_failure_count": int(second_reader.get("failed") or 0),
                    "boundary_second_reader_deferred_count": int(second_reader.get("deferred") or 0),
                })
                self.repo.save_build(current_build)
            nlp_schema = self._schema_for(build_id)
            for record in records:
                _apply_manifest_metadata(record, manifest)
                inline, full = _citation_strings(record)
                record["inline_citation"] = inline
                record["full_citation"] = full
            # Validate topology before spending time on metadata enrichment.
            # At this point all source-derived text and boundaries are deterministic;
            # any failure is therefore an implementation/topology problem, not an
            # invitation to burn more LLM calls and ask the user to clean it up.
            active_profile = self._profile_for(build_id)
            sizing_policy = _record_sizing_policy(request, active_profile)
            topology_validation = _topology_sanity(records, sizing_policy, source_blocks)
            topology_quality = _topology_quality_report(records, source_blocks, sizing_policy, topology_validation)
            # Records above the absolute ceiling are not a build failure: keep them, flag them
            # for review, and let the reviewer split them (a single block may be larger than
            # any configured ceiling, and a reviewer's small targets are legitimate).
            oversize = {
                str(f.get("record_id")): f for f in topology_validation.get("findings") or []
                if f.get("code") == "topology.over_absolute_limit"
            }
            for record in records:
                found = oversize.get(str(record.get("record_id")))
                if found:
                    record["needs_review"] = True
                    record["review_reason"] = (
                        f"Record is {found['params'].get('chars')} characters, above the "
                        f"{found['params'].get('limit')}-character ceiling; split it during review."
                    )
            # Read-modify-write under the double lock (see _update): a cancel,
            # pause, or telemetry flush landing mid-construction must not be
            # clobbered by this stale snapshot, nor lost to it.
            with self._lock, self.repo._lock:
                current_build = self.repo.get_build(build_id)
                current_build["topology_validation"] = topology_validation
                current_build["topology_quality"] = topology_quality
                current_build["record_sizing_policy"] = sizing_policy
                current_build["topology_policy"] = {
                    "mode": "source_units" if fixed_unit_records else "semantic",
                    "source_units_per_record": source_units_per_record,
                    "records_per_page": records_per_page,
                }
                self.repo.save_build(current_build)
            if not topology_validation.get("valid"):
                raw_issues = [str(issue) for issue in topology_validation.get("issues") or []]
                counts = {issue: raw_issues.count(issue) for issue in dict.fromkeys(raw_issues)}
                issues = [
                    f"{issue} ({count} records)" if count > 1 else issue
                    for issue, count in counts.items()
                ]
                detail = ", ".join(issues or ["unknown topology error"])
                if "topology.over_absolute_limit" in raw_issues:
                    detail += (
                        ". One or more source units exceed the absolute character ceiling; "
                        "choose a finer evidence-unit rule or split the affected unit during review."
                    )
                raise RuntimeError(
                    "Deterministic topology sanity check failed before metadata enrichment: " + detail
                )
            # Optionally clean obvious extraction/layout noise before metadata
            # enrichment. The immutable extracted text remains bound in
            # source_extracted_text and the transformation is revisioned.
            if bool(request.get("auto_clean_text", False)):
                cleanup_rules = request.get("text_cleanup_rules") or sorted(TEXT_CLEANUP_RULES)
                cleanup_report = apply_automatic_text_cleanup(records, cleanup_rules, [current_build.get("manifest", {}).get(key) for key in ("title", "short_title", "original_title")])
                # Read-modify-write under the double lock (see _update) so the
                # cleanup report cannot clobber a concurrent write. The cleanup
                # itself runs on Records outside the lock.
                with self._lock, self.repo._lock:
                    current_build = self.repo.get_build(build_id)
                    current_build["text_cleanup"] = cleanup_report
                    self.repo.save_build(current_build)
            else:
                with self._lock, self.repo._lock:
                    current_build = self.repo.get_build(build_id)
                    current_build["text_cleanup"] = {"enabled": False, "rules": [], "records_changed": 0, "changes": 0, "removed_lines": 0}
                    self.repo.save_build(current_build)
            # Persist deterministic records before any metadata call. A provider
            # failure can therefore never discard successful segmentation work.
            self.repo.save_records(build_id, records)
            self._update(
                build_id, record_count=len(records), boundary_count=len(boundaries),
                topology_persisted_at=self.repo.get_build(build_id).get("topology_persisted_at") or iso_now(),
                text_review_available_at=iso_now(),
            )
            records = self.repo.load_records(build_id)
            preparation_base = json.loads(json.dumps(records))
            # Text review is available; metadata and structural decisions still wait.
            source_projection = SourceEmbeddingProjection(self._progressive_metadata_index.store)
            try:
                provider, model = source_projection.store.default_embedding_spec()
                source_embedding_projection = source_projection.sync(
                    str(asset.get("asset_id") or build_id),
                    source_blocks,
                    provider=provider,
                    model=model,
                    # A build-specific page subset must not delete embeddings for
                    # source units outside that build's documentary scope.
                    prune=not scoped_source,
                    # Embedding a whole book's source units is bounded CPU work;
                    # check cancellation between provider batches so a cancel
                    # request unwinds instead of finishing the full projection.
                    cancelled=lambda: self._cancelled(build_id),
                )
            except InterruptedError:
                raise
            except Exception as exc:
                source_embedding_projection = {
                    "status": "unavailable", "error": f"{type(exc).__name__}: {exc}"[:300],
                }
                self._append_warning(
                    build_id,
                    "Source-unit semantic indexing is unavailable; canonical source and records remain intact. "
                    + str(source_embedding_projection["error"]),
                )
            # Read-modify-write under the double lock (see _update): a cancel,
            # pause, or telemetry flush landing mid-construction must not be
            # clobbered by this stale snapshot, nor lost to it.
            with self._lock, self.repo._lock:
                current_build = self.repo.get_build(build_id)
                current_build["source_unit_embedding_projection"] = source_embedding_projection
                self.repo.save_build(current_build)
            memory_prefill = (
                prefill_records(records, source_blocks, nlp_schema, self._progressive_metadata_index, build_id=build_id, registry=build_registry(self.repo, build_id, schema=nlp_schema), request=request, cancelled=lambda: self._cancelled(build_id))
                if bool(request.get("memory_prefill", True))
                else {"status": "disabled"}
            )
            if memory_prefill.get("status") == "unavailable":
                self._append_warning(
                    build_id,
                    "Metadata memory could not pre-fill fields (embedding provider or vector store unavailable). "
                    "The build continues without it: " + str(memory_prefill.get("error") or ""),
                )
            # Read-modify-write under the double lock (see _update): a cancel,
            # pause, or telemetry flush landing mid-construction must not be
            # clobbered by this stale snapshot, nor lost to it.
            with self._lock, self.repo._lock:
                current_build = self.repo.get_build(build_id)
                current_build["memory_prefill"] = memory_prefill
                self.repo.save_build(current_build)
        else:
            # Recheck conserved source coverage, not an old readiness timestamp.
            # Reviewed text and split/merge identities remain authoritative.
            sizing_policy = _record_sizing_policy(request, self._profile_for(build_id))
            validation_records = [
                {**record, "text_length": len(str(record.get("text") or ""))}
                for record in records
            ]
            topology_validation = _topology_sanity(validation_records, sizing_policy, source_blocks)
            source_ids = {str(block["block_id"]) for block in source_blocks}
            unknown_source_ids = sorted({
                str(block_id)
                for record in records
                for block_id in record.get("source_block_ids") or []
                if str(block_id) not in source_ids
            })
            if unknown_source_ids:
                topology_validation["valid"] = False
                topology_validation["issues"].append("topology.unknown_source")
                topology_validation["findings"].append({
                    "code": "topology.unknown_source", "severity": "error",
                    "record_id": None, "auto_repairable": False,
                    "params": {"count": len(unknown_source_ids), "block_ids": unknown_source_ids[:50]},
                })
            self._update(
                build_id,
                topology_validation=topology_validation,
                topology_quality=_topology_quality_report(records, source_blocks, sizing_policy, topology_validation),
                record_count=len(records),
                text_review_available_at=iso_now() if topology_validation["valid"] else None,
            )
        records = self._persist_preparation_records(build_id, preparation_base, records)
        preparation_base = json.loads(json.dumps(records))
        guidance = request.get("run_guidance") if isinstance(request.get("run_guidance"), dict) else {}
        for record in records:
            matches = find_guidance_matches(str(record.get("text") or ""), guidance)
            if matches:
                record["metadata_guidance_matches"] = matches
            else:
                record.pop("metadata_guidance_matches", None)

        # Whole-document intelligence runs only after deterministic text cleanup, so
        # its offsets and record-local projections are bound to the exact text that
        # metadata enrichment will see. It is optional and never authoritative.
        self._update(
            build_id,
            stage="document_intelligence",
            record_count=len(records),
            progress=max(float(self.repo.get_build(build_id).get("progress") or 0), 0.40),
        )
        reusable_intelligence = (
            self._reusable_document_intelligence(build_id, records, manifest, request)
            if resume
            else None
        )
        if reusable_intelligence is None:
            self._run_document_intelligence(build_id, records, manifest, request)
            # The stage is complete: clear the live phase so the reviewer-facing detail
            # does not keep claiming annotation/analysis while the merge passes below run.
            self._update(build_id, document_intelligence_resume_reused=False, document_intelligence_phase="")
        else:
            # Resume should return to unfinished enrichment, not redo a whole-document
            # NLP pass whose source text, topology and DI configuration are unchanged.
            # Reuse completes the stage immediately, so the previous attempt's live
            # counters must not linger as if annotation were still running.
            # The checkpoint may have been saved before the previous attempt's
            # per-record projections reached storage; reapply them so enrichment
            # never silently runs without NLP hints and candidates.
            self._reapply_reused_document_intelligence(
                build_id, records, reusable_intelligence, manifest,
            )
            self._update(
                build_id,
                document_intelligence_resume_reused=True,
                document_intelligence_total=0,
                document_intelligence_annotated=0,
                document_intelligence_phase="",
                preparation_merge_total=0,
                preparation_merge_completed=0,
            )

        # The construction window after the document-intelligence stage floor owns
        # 0.41-0.42: the DI record pass reports up to 0.41 and enrichment takes the
        # 0.42 floor. Both merge passes are hundreds of unbounded per-record writes,
        # so each reports throttled sub-progress inside its half instead of letting
        # the bar freeze at the stage floor for minutes.
        records = self._persist_preparation_records(
            build_id, preparation_base, records, report_progress=(0.41, 0.415),
        )
        trash_quality = self._apply_source_illegibility(
            build_id, records, request, source_quality, source_pages,
            report_progress=(0.415, 0.42),
        )
        self._update(
            build_id, stage="enriching",
            progress=max(float(self.repo.get_build(build_id).get("progress") or 0), 0.42),
            boundary_count=len(boundaries), record_count=len(records),
            source_problem_count=sum(1 for record in records if record.get("source_quality_issues")),
            trash_quality=trash_quality,
            preparation_merge_total=0, preparation_merge_completed=0,
            review_available_at=self.repo.get_build(build_id).get("review_available_at") or iso_now(),
        )

        return records


    def _persist_build_metadata_stage(
        self, build_id: str, metadata_task_total: int, snapshot: dict[str, Any],
        task_name: str, state: str, error_text: str | None,
    ) -> None:
        """Checkpoint one family with Record-targeted persistence and incremental counters.

        The old path reparsed and rewrote the entire corpus on every running/terminal
        family transition. Initial counters are already derived once when enrichment is
        scheduled, so under the manager lock each later callback can move exactly one
        task between counter buckets while updating only the affected Record.
        """
        del error_text  # the snapshot's execution ledger already carries the bounded error text
        record_id = str(snapshot.get("record_id") or "")
        if not record_id:
            return

        counter_for_state = {
            "complete": "metadata_tasks_completed",
            "failed": "metadata_tasks_failed",
            "needs_review": "metadata_tasks_failed",
            "skipped": "metadata_tasks_skipped",
            "running": "metadata_tasks_running",
            "queued": "metadata_tasks_queued",
            "retry_pending": "metadata_tasks_queued",
        }
        with self._lock:
            allowed_fields = self._allowed_fields(build_id)
            prior_state = ""
            applied = False
            copy = json.loads(json.dumps(snapshot))
            copy["metadata_enrichment_state"] = (
                "running"
                if state == "running"
                else str(copy.get("metadata_enrichment_state") or "running")
            )

            def merge_stage(rows: list[dict[str, Any]]) -> None:
                nonlocal prior_state, applied
                if not rows or not _record_source_matches(rows[0], copy):
                    return
                live_record = rows[0]
                row_status = (
                    live_record.get("metadata_stage_status")
                    if isinstance(live_record.get("metadata_stage_status"), dict)
                    else {}
                )
                enrichment_state = str(live_record.get("metadata_enrichment_state") or "").strip().casefold()
                prior_state = str(
                    row_status.get(task_name)
                    or ("complete" if enrichment_state == "complete" else "queued")
                )
                # A sibling may have advanced since this worker's snapshot.
                # Merge only the callback's own status and ledger entry.
                for map_key in ("metadata_stage_status", "metadata_execution_ledger"):
                    live_map = (
                        dict(live_record.get(map_key) or {})
                        if isinstance(live_record.get(map_key), dict)
                        else {}
                    )
                    worker_map = (
                        dict(copy.get(map_key) or {})
                        if isinstance(copy.get(map_key), dict)
                        else {}
                    )
                    if task_name in worker_map:
                        live_map[task_name] = worker_map[task_name]
                    copy[map_key] = live_map
                rows[0] = _merge_enrichment_snapshot(live_record, copy, allowed_fields)
                applied = True

            current = self.repo.reconcile_records(build_id, merge_stage, record_ids=[record_id])
            if not applied:
                if current:
                    logger.warning("Discarded stale initial metadata checkpoint for build %s record %s", build_id, record_id)

                # A reviewer can change a Record after this family entered the
                # running state. The canonical Record is then requeued and this
                # worker's terminal checkpoint is correctly rejected as stale.
                # The build-level active-task summary is a separate operational
                # projection, though: without clearing the matching old run it
                # can leave the Record displayed as "active" for the rest of a
                # book-length pass. Remove only the exact run identified by the
                # callback's started_at value so a newer requeued run for the
                # same Record/family cannot be hidden or have its counter stolen.
                terminal_states = {"complete", "failed", "needs_review", "skipped"}
                callback_ledger = (
                    copy.get("metadata_execution_ledger")
                    if isinstance(copy.get("metadata_execution_ledger"), dict)
                    else {}
                )
                callback_entry = (
                    callback_ledger.get(task_name)
                    if isinstance(callback_ledger.get(task_name), dict)
                    else {}
                )
                callback_started_at = str(callback_entry.get("started_at") or "")
                if state in terminal_states and callback_started_at:
                    build = self.repo.get_build(build_id)
                    active_before = list(build.get("metadata_active_tasks") or [])
                    stale_active = [
                        item
                        for item in active_before
                        if (
                            str(item.get("record_id") or "") == record_id
                            and str(item.get("task") or "") == task_name
                            and str(item.get("started_at") or "") == callback_started_at
                        )
                    ]
                    if stale_active:
                        stale_updates: dict[str, Any] = {
                            "metadata_active_tasks": [
                                item
                                for item in active_before
                                if item not in stale_active
                            ][:32],
                            "metadata_tasks_running": max(
                                0, int(build.get("metadata_tasks_running") or 0) - 1
                            ),
                            "metadata_last_progress_at": iso_now(),
                        }
                        live_record = current[0] if current else {}
                        live_status = (
                            live_record.get("metadata_stage_status")
                            if isinstance(live_record.get("metadata_stage_status"), dict)
                            else {}
                        )
                        if (
                            live_record.get("metadata_requeue_requested")
                            and str(live_status.get(task_name) or "") == "queued"
                        ):
                            stale_updates["metadata_tasks_queued"] = (
                                int(build.get("metadata_tasks_queued") or 0) + 1
                            )
                        self._update(build_id, **stale_updates)
                return
            merged = current[0]

            build = self.repo.get_build(build_id)
            updates: dict[str, Any] = {"metadata_tasks_total": metadata_task_total}
            prior_counter = counter_for_state.get(prior_state)
            settled_state = str((merged.get("metadata_stage_status") or {}).get(task_name) or state)
            next_counter = counter_for_state.get(settled_state)
            if prior_counter != next_counter:
                if prior_counter:
                    updates[prior_counter] = max(0, int(build.get(prior_counter) or 0) - 1)
                if next_counter:
                    updates[next_counter] = int(build.get(next_counter) or 0) + 1

            active = [
                item
                for item in (build.get("metadata_active_tasks") or [])
                if not (
                    str(item.get("record_id") or "") == record_id
                    and str(item.get("task") or "") == task_name
                )
            ]
            if settled_state == "running":
                ledger = (
                    merged.get("metadata_execution_ledger")
                    if isinstance(merged.get("metadata_execution_ledger"), dict)
                    else {}
                )
                entry = ledger.get(task_name) if isinstance(ledger.get(task_name), dict) else {}
                active.append({
                    "record_id": record_id,
                    "task": task_name,
                    "started_at": entry.get("started_at"),
                })
            updates["metadata_active_tasks"] = active[:32]
            if settled_state in {"complete", "failed", "needs_review", "skipped", "retry_pending"}:
                updates["metadata_last_progress_at"] = iso_now()
            self._update(build_id, **updates)


    def _initialize_build_enrichment(
        self, build_id: str, request: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Recover interrupted work without requeueing completed review-pending passes."""
        updates: dict[str, Any] = {}

        def check_cancelled() -> bool:
            if self._cancelled(build_id):
                raise InterruptedError("Corpus build cancelled")
            return True

        def initialize_current(rows: list[dict[str, Any]]) -> None:
            nonlocal updates
            check_cancelled()
            for record in rows:
                enrichment_state = str(record.get("metadata_enrichment_state") or "").strip().casefold()
                if enrichment_state == "complete":
                    record["metadata_enrichment_state"] = "complete"
                else:
                    # Scholarly metadata completeness is not execution completion.
                    # Deterministic/inherited values can satisfy the schema before
                    # this Record's scheduled LLM enrichment pass has run.
                    record["metadata_enrichment_state"] = "queued"
                    record.setdefault("metadata_stage_status", {})
            states = _metadata_family_states(rows)
            updates = {
                "metadata_enriched_count": sum(
                    1 for row in rows if row.get("metadata_enrichment_state") == "complete"
                ),
                "metadata_enrichment_total": len(rows),
                "metadata_concurrency": self._effective_metadata_concurrency(build_id, request),
                "metadata_tasks_total": len(rows) * 3,
                "metadata_tasks_completed": sum(1 for value in states if value == "complete"),
                "metadata_tasks_failed": sum(1 for value in states if value in {"failed", "needs_review"}),
                "metadata_tasks_skipped": sum(1 for value in states if value == "skipped"),
                "metadata_tasks_running": 0,
                "metadata_tasks_queued": sum(
                    1 for value in states if value in {"queued", "retry_pending"}
                ),
                "metadata_active_tasks": [],
            }

        def committed() -> None:
            current = self.repo.get_build(build_id)
            self._update(
                build_id, **updates,
                metadata_started_at=current.get("metadata_started_at") or iso_now(),
                metadata_last_progress_at=iso_now(),
                metadata_settle_requested=bool(current.get("metadata_settle_requested")),
            )

        try:
            return self.repo.reconcile_records(
                build_id, initialize_current, optimistic=True, coordination_lock=self._lock,
                is_current=check_cancelled, on_commit=committed,
            )
        except RecordStateConflict as exc:
            raise RecordStateConflict(
                "Records changed during enrichment queue setup; retry against the current corpus."
            ) from exc

    def _schedule_build_enrichment_with_lock_recovery(
        self,
        build_id: str,
        request: dict[str, Any],
        manifest: dict[str, Any],
        records: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Retry transient storage contention without discarding enrichment progress.

        Each enrichment family and completed Record is checkpointed independently.
        If a competing review/projection writer temporarily owns storage, rerunning
        the scheduler is safe: completed families remain complete and unfinished
        Records are reconstructed from the canonical store before the next attempt.
        """

        delays = (0.25, 0.75, 1.5, 3.0)
        current_records = records
        for attempt in range(len(delays) + 1):
            try:
                return self._schedule_build_enrichment(
                    build_id,
                    request,
                    manifest,
                    current_records,
                )
            except PersistenceBusyError:
                if attempt >= len(delays):
                    raise
                delay = delays[attempt]
                self._append_warning(
                    build_id,
                    (
                        "Metadata checkpoint storage was temporarily busy; "
                        f"retrying enrichment from saved checkpoints in {delay:g}s."
                    ),
                )
                self._update(
                    build_id,
                    stage="enriching",
                    metadata_last_progress_at=iso_now(),
                    resumable=True,
                )
                time.sleep(delay)
                current_records = self.repo.load_records(build_id)
        raise AssertionError("unreachable")


    def _schedule_build_enrichment(
        self, build_id: str, request: dict[str, Any], manifest: dict[str, Any], records: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Schedule unfinished passes, not completed passes awaiting scholarly review."""
        records = self._initialize_build_enrichment(build_id, request)
        total = max(1, len(records))
        pending = [
            index for index, record in enumerate(records)
            if record.get("metadata_enrichment_state") != "complete"
        ]
        priority_ids = {str(value) for value in request.get("_priority_record_ids", [])}
        pending.sort(key=lambda index: (0 if str(records[index].get("record_id") or "") in priority_ids else 1, index))
        already_complete = len(records) - len(pending)
        metadata_task_total = len(records) * 3

        def persist_metadata_stage(snapshot: dict[str, Any], task_name: str, state: str, error_text: str | None) -> None:
            self._persist_build_metadata_stage(build_id, metadata_task_total, snapshot, task_name, state, error_text)

        if pending:
            # Records share the bounded family pool. Family checkpoints and
            # completed results persist through targeted canonical-store writes; JSONL
            # remains a dirty-tracked projection until explicit refresh/export.
            #
            # Both ceilings are the hard concurrency cap (the same bound the
            # per-call provider gate enforces), not the pass-start limit: a
            # mid-pass provider switch must be able to raise live concurrency
            # without rebuilding the executors. Threads spawn lazily per submit,
            # so the live thread count tracks the live window; the pending
            # window below — re-read from the runtime request on every refill —
            # is the admission control, and the shared capacity coordinator
            # remains authoritative per provider key.
            def live_metadata_concurrency() -> int:
                return self._effective_metadata_concurrency(build_id, request)

            with (
                ThreadPoolExecutor(
                    max_workers=PROVIDER_CONCURRENCY_CEILING,
                    thread_name_prefix="pdf-corpus-meta",
                ) as pool,
                ThreadPoolExecutor(
                    max_workers=PROVIDER_CONCURRENCY_CEILING,
                    thread_name_prefix="pdf-corpus-family",
                ) as family_pool,
            ):
                def submit_record(index: int):
                    record = dict(records[index])
                    previous_text = str(records[index - 1].get("text") or "") if index > 0 else ""
                    next_text = str(records[index + 1].get("text") or "") if index + 1 < len(records) else ""
                    return pool.submit(
                        self._enrich_record,
                        record,
                        manifest,
                        request,
                        previous_text=previous_text,
                        next_text=next_text,
                        build_id=build_id,
                        stage_callback=persist_metadata_stage,
                        family_executor=family_pool,
                    )
                completed = already_complete
                for index, future in bounded_as_completed(
                    pending, submit_record, max_pending=live_metadata_concurrency,
                    cancelled=lambda: self._cancelled(build_id),
                ):
                    if self._cancelled(build_id):
                        raise InterruptedError("Corpus build cancelled")
                    baseline = records[index]
                    try:
                        completed_record = future.result()
                        completed_record["metadata_enrichment_state"] = "complete"
                        records[index] = completed_record
                    except Exception as exc:
                        # A programming/provider failure in one metadata worker
                        # must never discard the other successfully enriched
                        # records in a book-length build. Preserve the immutable
                        # source-derived record and route this item to review.
                        fallback = dict(records[index])
                        fallback["metadata_complete"] = False
                        fallback["metadata_needs_attention"] = True
                        profile_for_failure = self._profile_for(build_id)
                        required_failure_fields = list(profile_for_failure.get("required_metadata_fields") or [])
                        schema_for_failure = self._schema_for(build_id)
                        migrate_record_assertions(fallback, schema_for_failure)
                        for field in required_failure_fields:
                            current = current_assertion_by_name(fallback, field)
                            if current is not None and current.derivation_method == "deterministic":
                                continue
                            create_unresolved_assertion(
                                fallback,
                                field,
                                schema=schema_for_failure,
                                derivation_method="model",
                                evaluation_status="evaluation_failed",
                                method="llm",
                                reason=f"Metadata worker failed before this field could be validated: {exc}",
                                legacy_metadata={"reason_code": "llm_failed"},
                            )
                        project_record_assertions(fallback)
                        fallback["metadata_incomplete_fields"] = [
                            field
                            for field in required_failure_fields
                            if (
                                (current_assertion_by_name(fallback, field) is None)
                                or current_assertion_by_name(fallback, field).value_status in {"unresolved", "invalid"}
                                or fallback.get(field) in (None, "", [])
                            )
                        ]
                        fallback["metadata_stage_status"] = {**(fallback.get("metadata_stage_status") or {}), "worker": "needs_review"}
                        reasons = list(fallback.get("metadata_attention_reasons") or [])
                        reasons.append(f"Metadata worker failed and requires review: {exc}")
                        fallback["metadata_attention_reasons"] = list(dict.fromkeys(reason for reason in reasons if reason))[:50]
                        fallback["metadata_enrichment_state"] = "failed"
                        records[index] = fallback
                        self._append_warning(build_id, f"{fallback.get('record_id')}: metadata worker failed; the source-bound record was preserved for review.")
                    completed += 1
                    # Merge only this completion into the latest authoritative row.
                    # Human decisions and family checkpoints share the manager lock.
                    # The final handoff reloads all rows once, including other edits.
                    completed_id = str(records[index].get("record_id") or "")
                    with self._lock:
                        allowed_fields = self._allowed_fields(build_id)
                        applied = False

                        def merge_completion(
                            rows: list[dict[str, Any]], baseline: dict[str, Any] = baseline,
                            worker: dict[str, Any] = records[index], allowed: set[str] = allowed_fields,
                        ) -> None:
                            nonlocal applied
                            if rows and _record_source_matches(rows[0], baseline):
                                rows[0] = _merge_enrichment_snapshot(
                                    rows[0], worker, allowed,
                                )
                                applied = True

                        current = self.repo.reconcile_records(
                            build_id, merge_completion, record_ids=[completed_id],
                        )
                        if not applied:
                            # Retired identities and changed documentary snapshots
                            # cannot install stale assertions or completion state.
                            if current:
                                logger.warning("Discarded stale initial metadata completion for build %s record %s", build_id, completed_id)
                            continue
                        records[index] = current[0]
                        build = self.repo.get_build(build_id)
                        if not build.get("metadata_first_settled_at"):
                            self._update(build_id, metadata_first_settled_at=iso_now())
                    # The terminal realtime hint means a subsequent read can observe
                    # the enriched Record. Emit it only after the durable merge/save.
                    note_record_metadata(build_id, completed_id, "record_completed")
                    self._update(
                        build_id,
                        stage="enriching",
                        progress=0.42 + 0.43 * (completed / total),
                        metadata_enriched_count=completed,
                        metadata_enrichment_total=len(records),
                        metadata_total=len(records),
                        metadata_concurrency=live_metadata_concurrency(),
                    )
                if self._cancelled(build_id):
                    raise InterruptedError("Corpus build cancelled")

        settled_records = self.repo.load_records(build_id)
        requeued = [row for row in settled_records if row.get("metadata_requeue_requested")]
        if requeued:
            # A boundary edit may arrive while the first worker pass is still
            # running. Clear the one-shot marker and immediately schedule the
            # changed records again against their new reviewed text.
            priority_ids = [str(row.get("record_id") or "") for row in requeued]
            def clear_requeue(rows: list[dict[str, Any]]) -> None:
                for row in rows:
                    row.pop("metadata_requeue_requested", None)
            self.repo.reconcile_records(build_id, clear_requeue, record_ids=priority_ids)
            settled_records = self.repo.load_records(build_id)
            prioritized_request = dict(request)
            prioritized_request["_priority_record_ids"] = priority_ids
            return self._schedule_build_enrichment(build_id, prioritized_request, manifest, settled_records)

        # Provider outages are operational failures, not scholarly conclusions.
        # Let the rest of the corpus settle first, then retry only due families.
        # The retry-pending state and its absolute not-before timestamp are durable,
        # so a process restart/resume continues from this point without repeating
        # already-completed sibling families.
        recovery_rows = [
            row for row in settled_records if pending_recovery_families(row)
        ]
        if recovery_rows:
            delays = [
                delay
                for row in recovery_rows
                if (delay := next_record_recovery_delay(row)) is not None
            ]
            wait_seconds = min(delays) if delays else 0.0
            self._update(
                build_id,
                metadata_recovery_pending=sum(
                    len(pending_recovery_families(row)) for row in recovery_rows
                ),
                metadata_recovery_wait_seconds=round(wait_seconds, 3),
                metadata_last_progress_at=iso_now(),
            )
            if wait_seconds > 0:
                deadline = time.monotonic() + wait_seconds
                while time.monotonic() < deadline:
                    if self._cancelled(build_id):
                        raise InterruptedError("Corpus build cancelled")
                    time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))

            recovery_ids = [str(row.get("record_id") or "") for row in recovery_rows]
            promoted_ids: list[str] = []
            promoted_family_count = 0

            def promote_due_recoveries(rows: list[dict[str, Any]]) -> None:
                nonlocal promoted_family_count
                for row in rows:
                    due = queue_due_recoveries(row)
                    if due:
                        promoted_ids.append(str(row.get("record_id") or ""))
                        promoted_family_count += len(due)

            self.repo.reconcile_records(
                build_id,
                promote_due_recoveries,
                record_ids=recovery_ids,
            )
            promoted_ids = list(dict.fromkeys(value for value in promoted_ids if value))
            if promoted_ids:
                prioritized_request = dict(request)
                prioritized_request["_priority_record_ids"] = promoted_ids
                self._update(
                    build_id,
                    metadata_recovery_pending=max(
                        0,
                        sum(len(pending_recovery_families(row)) for row in recovery_rows)
                        - promoted_family_count,
                    ),
                    metadata_recovery_wait_seconds=0.0,
                    metadata_last_progress_at=iso_now(),
                )
                return self._schedule_build_enrichment(
                    build_id,
                    prioritized_request,
                    manifest,
                    self.repo.load_records(build_id),
                )

        settled_states = _metadata_family_states(settled_records)
        self._update(
            build_id,
            metadata_tasks_total=metadata_task_total,
            metadata_tasks_completed=sum(1 for value in settled_states if value == "complete"),
            metadata_tasks_failed=sum(1 for value in settled_states if value in {"failed", "needs_review"}),
            metadata_tasks_skipped=sum(1 for value in settled_states if value == "skipped"),
            metadata_tasks_running=0,
            metadata_tasks_queued=0,
            metadata_active_tasks=[],
            metadata_last_progress_at=iso_now(),
        )

        return settled_records

    def _finalize_build_review(self, build_id: str, scope: BuildScope, records: list[dict[str, Any]]) -> None:
        """Revalidate settled records and publish the authoritative handoff to review."""
        # All automatic workers have now settled. Recompute the authoritative
        # record/metadata queues once before handing control to human review so
        # the first review screen is already internally consistent.
        self._reconcile_and_validate(build_id)
        with self._lock:
            if self._cancelled(build_id):
                raise InterruptedError("Corpus build cancelled")
            current = self.repo.get_build(build_id)
            records = self.repo.load_records(build_id)
            existing_op = current.get("metadata_operation") if isinstance(current.get("metadata_operation"), dict) else {}
            if str(existing_op.get("state") or "") in {"queued", "running"}:
                operation = existing_op
            else:
                operation = _initial_enrichment_operation(
                    build_id, records, started_at=str(current.get("metadata_started_at") or "") or None,
                )
            # Keep the coherent validation already saved, including any later
            # targeted human edit; the worker's BuildScope is not current truth.
            self._update(
                build_id,
                status="awaiting_review",
                stage="review",
                progress=0.90,
                finished_at=iso_now(),
                record_count=len(records),
                needs_review_count=sum(1 for record in records if record.get("needs_review")),
                boundary_review_count=len(current.get("segmentation_boundary_reviews") or []),
                accepted_count=sum(1 for record in records if record.get("accepted")),
                rejected_count=sum(1 for record in records if str(record.get("review_disposition") or "") == "rejected"),
                source_problem_count=sum(1 for record in records if record.get("source_quality_issues")),
                resumable=False,
                retrying_segmentation=False,
                metadata_operation=operation,
            )


    def _rewrite_and_validate(
        self,
        build_id: str,
        records: list[dict[str, Any]],
        *,
        persist_records: bool = True,
    ) -> dict[str, Any]:
        build = self.repo.get_build(build_id)
        self._validate_record_states(build, records)
        if persist_records:
            self.repo.save_records(build_id, records)
        self.repo.save_build(build)
        return build

    def reconcile_review_state(self, build_id: str) -> dict[str, Any]:
        """Recompute authoritative review aggregates and publication validation.

        Interactive review keeps individual writes small. This explicit post-run
        reconciliation is where DerridAI deliberately pays the document-wide
        validation cost and derives publication readiness from persisted Records.
        """
        build = self.repo.get_build(build_id)
        if str(build.get("status") or "") in {"queued", "running"}:
            raise ValueError(
                "Wait for the active corpus operation to finish before reconciling publication readiness."
            )
        return self._reconcile_and_validate(build_id)

    def _reconcile_and_validate(
        self,
        build_id: str,
        *,
        repair_source_topology: bool = False,
        source_reconciliation_id: str = "",
    ) -> dict[str, Any]:
        """Validate current topology without restoring a settled worker snapshot.

        Autonomous publication may additionally reconcile stale references from
        retired SourceUnits to provably equivalent active descendants. The repair
        is deterministic, preserves the retired lineage rows, and records every
        changed Record mapping in its audit history.
        """
        base: dict[str, Any] = {}
        build: dict[str, Any] = {}
        reconciliation_id = source_reconciliation_id or (
            f"publication-finalize-{uuid.uuid4().hex[:12]}"
            if repair_source_topology
            else ""
        )

        def validate_current(records: list[dict[str, Any]]) -> None:
            nonlocal base, build
            with self._lock:
                base = self.repo.get_build(build_id)
            build = json.loads(json.dumps(base))
            if repair_source_topology:
                source_units = self.repo.source_units_for_validation(build_id)
                if source_units:
                    reconcile_recoverable_source_unit_references(
                        records,
                        source_units,
                        transaction_id=reconciliation_id,
                    )
                    # Older/edited builds can also contain duplicated active
                    # bindings or stale IDs with no direct retired-unit pointer.
                    # Repair those only when immutable-root lineage plus the
                    # retained extraction projection identify one exact,
                    # contiguous active SourceUnit window. The helper records
                    # before/after bindings and hashes; ambiguous cases remain
                    # validation blockers.
                    repair_record_source_topology(
                        records,
                        source_units,
                        transaction_id=reconciliation_id,
                    )
            self._validate_record_states(build, records)

        def committed() -> None:
            build["records_projection"] = self.repo.get_build(build_id).get("records_projection")
            self.repo.save_build(build)

        self.repo.reconcile_records(
            build_id, validate_current, optimistic=True, coordination_lock=self._lock,
            is_current=lambda: self.repo.get_build(build_id) == base, on_commit=committed,
        )
        return build

    def _bounded_review_delta(
        self,
        build_id: str,
        mutate: Callable[[list[dict[str, Any]]], None],
    ) -> dict[str, Any]:
        """Commit a bounded review mutation with document-wide validation (plan W4).

        Interactive review edits change a few Records, but review invariants and
        build aggregates are still derived over the whole list. The callback
        mutates the current database rows in place and runs that validation
        inside the callback — the placement the settlement reconciliation uses —
        so untouched Records keep derived fields that agree with the build
        summary the reviewer sees. Only rows that actually changed are
        committed; the on-disk JSONL projection stays stale-but-flagged until an
        explicit refresh completes it. Concurrent writers are handled by the
        same optimistic retry discipline settlement uses, and the summary is
        saved after the records commit, so a failing summary save stays visible
        without hiding committed Records.
        """
        base: dict[str, Any] = {}
        build: dict[str, Any] = {}

        def validate_current(records: list[dict[str, Any]]) -> None:
            nonlocal base, build
            with self._lock:
                base = self.repo.get_build(build_id)
            build = json.loads(json.dumps(base))
            mutate(records)
            self._validate_record_states(build, records)

        def committed() -> None:
            build["records_projection"] = self.repo.get_build(build_id).get("records_projection")
            self.repo.save_build(build)

        self.repo.reconcile_records(
            build_id, validate_current, optimistic=True, coordination_lock=self._lock,
            is_current=lambda: self.repo.get_build(build_id) == base, on_commit=committed,
        )
        return build

    def _validate_record_states(self, build: dict[str, Any], records: list[dict[str, Any]]) -> None:
        """Derive validation and review state without performing durable writes."""
        automation_running = str(build.get("status") or "") in {"queued", "running"} and str(build.get("stage") or "") in {"enriching", "metadata_retry"}
        # A re-run pass overlaps review too. Its records already finished their first
        # enrichment, so it only needs the running state preserved (below), not the
        # per-record "still enriching" handling that automation_running drives.
        pass_running = str(build.get("status") or "") in {"queued", "running"} and str(build.get("stage") or "") == "metadata_enrichment_rerun"
        for record in records:
            if not record.get("review_disposition"):
                record["review_disposition"] = _effective_disposition(record)
            record["rejected"] = str(record.get("review_disposition")) == "rejected"
        blocks = [
            block for block in self.repo.load_blocks(build["asset_id"])
            if not block.get("excluded_reason")
        ]
        blocks = _manifest_main_text_blocks(
            blocks, build.get("manifest") or {}, bounds_confirmed=bool(build.get("manifest_confirmed_at"))
        )
        build["source_quality"] = page_source_quality_report(blocks)
        profile = self._profile_of_build(build)
        source_units = self.repo.source_units_for_validation(str(build["build_id"]))
        # source_extracted_text is a deterministic projection of the authoritative
        # SourceUnits. Reconcile it before validation so structural edits are not
        # judged against stale legacy block projections. Legacy builds without an
        # explicit SourceUnit topology stay mutation-free during validation.
        if source_units:
            synchronize_record_source_projection(records, source_units)
        validation_profile = {
            **profile,
            "_validation_source_units": source_units,
            "_check_corpus_conservation": True,
        }
        # Keep the public three-argument validate_records call shape. Several
        # coordination tests and integrations wrap this method to observe/retry
        # validation, and topology support must not bypass that seam.
        validation = self.validate_records(blocks, records, validation_profile)
        build["record_count"] = len(records)
        build["validation"] = validation
        # Metadata completion is derived from persisted record state, never from a
        # stale worker counter. This makes retries, human edits, refreshes, and
        # publication gating agree on the same truth.
        build["metadata_total"] = len(records)
        # Required-metadata completeness is derived from unresolved/review queues.
        # This prevents stale worker booleans from contradicting an empty issue list.
        for record in records:
            if not (automation_running and not _metadata_enrichment_finished(record)):
                _sync_record_metadata_state(record, profile)
                _enforce_review_invariants(record)
            _decorate_review_state(record)
        # Review counts are derived only after metadata state and review invariants
        # have been synchronized. Otherwise a record reopened by validation could
        # still be reported as accepted until the next request, which is exactly
        # the kind of stale state that makes review appear to "come back."
        self._apply_review_aggregates(
            build, records, validation,
            automation_running=automation_running, pass_running=pass_running,
        )
        self._refresh_workflow_fields(build)

    def _record_review_aggregate(self, record: dict[str, Any], automation_running: bool) -> dict[str, Any]:
        return record_review_aggregate(record, automation_running)

    def _apply_review_aggregates(
        self,
        build: dict[str, Any],
        records: list[dict[str, Any]],
        validation: dict[str, Any],
        *,
        automation_running: bool,
        pass_running: bool,
    ) -> None:
        """Derive every build-level review/metadata aggregate from persisted Record state."""
        build["needs_review_count"] = sum(1 for record in records if record.get("needs_review"))
        build["accepted_count"] = sum(1 for record in records if str(record.get("review_disposition") or "") == "accepted")
        build["rejected_count"] = sum(1 for record in records if str(record.get("review_disposition") or "") == "rejected")
        build["source_problem_count"] = sum(1 for record in records if bool(record.get("source_quality_issues")))
        build["metadata_completed"] = sum(1 for record in records if bool(record.get("metadata_complete")))
        issue_records: list[dict[str, Any]] = []
        issue_rows: list[dict[str, Any]] = []
        by_field: Counter[str] = Counter()
        by_reason: Counter[str] = Counter()
        invalid_by_field: Counter[str] = Counter()
        retryable_record_ids: set[str] = set()
        human_record_ids: set[str] = set()
        contribution: Counter[str] = Counter()
        llm_elapsed_ms = 0
        llm_family_calls = 0
        for record in records:
            part = self._record_review_aggregate(record, automation_running)
            by_field.update(part["by_field"])
            by_reason.update(part["by_reason"])
            invalid_by_field.update(part["invalid_by_field"])
            contribution.update(part["contribution"])
            llm_elapsed_ms += part["llm_elapsed_ms"]
            llm_family_calls += part["llm_family_calls"]
            rid = str(record.get("record_id") or "")
            for row in part["rows"]:
                issue_rows.append(row)
                (retryable_record_ids if row["retryable"] else human_record_ids).add(rid)
            if part["incomplete"]:
                issue_records.append({
                    "record_id": record.get("record_id"),
                    "fields": part["incomplete"],
                    "issues": part["rows"],
                    "page_start": record.get("page_start"),
                    "page_end": record.get("page_end"),
                })
        build["metadata_issue_summary"] = {
            "records_incomplete": len(issue_records),
            "fields_unresolved": sum(by_field.values()),
            "by_field": dict(sorted(by_field.items())),
            "by_reason": dict(sorted(by_reason.items())),
            "invalid_by_field": dict(sorted(invalid_by_field.items())),
            "auto_retry_records": len(retryable_record_ids),
            "human_review_records": len(human_record_ids),
            "auto_retry_fields": sum(1 for row in issue_rows if row["retryable"]),
            "human_review_fields": sum(1 for row in issue_rows if not row["retryable"]),
            "issues": issue_rows[:1000],
            "records": issue_records[:250],
        }
        # Measure automation by useful, persisted contribution rather than merely
        # counting successful HTTP/model calls. These metrics let the UI make the
        # cost/benefit of enrichment visible to reviewers.
        useful = int(contribution.get("llm_fields_usable") or 0) + int(contribution.get("llm_fields_proposed") or 0)
        build["llm_contribution"] = {
            **dict(contribution),
            "family_calls": llm_family_calls,
            "elapsed_ms": llm_elapsed_ms,
            "useful_fields_per_minute": round(useful / max(1 / 60, llm_elapsed_ms / 60000), 2) if llm_elapsed_ms else 0.0,
            "enrichment_mode": str((build.get("request") or {}).get("enrichment_mode") or "fast"),
            "semantic_indexing": bool((build.get("request") or {}).get("semantic_indexing")),
        }
        build["review_queue_counts"] = _queue_counts(records)
        build["boundary_review_count"] = len(build.get("segmentation_boundary_reviews") or build.get("segmentation_unresolved_regions") or [])
        # Any human/topology edit after publication creates a new unpublished
        # revision. Keep the old publication in history rather than presenting
        # a stale JSONL as if it represented the edited records.
        if build.get("publication"):
            _archive_publication(build)
            build["publication"] = None
            build["publication_status"] = "unpublished"
        self._apply_review_workflow(
            build, validation, automation_running=automation_running, pass_running=pass_running,
        )

    def _apply_review_workflow(
        self, build: dict[str, Any], validation: dict[str, Any], *, automation_running: bool, pass_running: bool,
    ) -> None:
        if (
            str(build.get("status") or "") in {"queued", "running"}
            and str(build.get("stage") or "") in {"constructing_records", "document_intelligence"}
            and build.get("text_review_available_at")
            and (build.get("topology_validation") or {}).get("valid") is True
        ):
            return
        # A paused, cancelled, or interrupted build is a resumable suspension owned by the
        # build manager: the worker — not a review click — chooses the next status, stage,
        # and progress when it settles or resumes. Reviewing records while suspended is
        # supported (the record aggregates still update), but rewriting the suspension into
        # a review handoff fabricated a 0.90 progress that survived the next resume and read
        # as a stuck build while the worker was actually mid-construction.
        if str(build.get("status") or "") in {"cancelled", "interrupted"}:
            return
        reviewed_count = min(build["record_count"], build["accepted_count"] + build["rejected_count"])
        review_fraction = reviewed_count / max(1, build["record_count"])
        blockers = bool(build["needs_review_count"] or build["boundary_review_count"] or not validation.get("valid"))
        records_accepted = bool(build["accepted_count"] > 0 and build["accepted_count"] + build.get("rejected_count", 0) == build["record_count"] and not build["needs_review_count"] and not build["boundary_review_count"])
        metadata_total = int(build.get("metadata_total") or 0)
        metadata_completed = int(build.get("metadata_completed") or 0)
        metadata_complete = metadata_total == 0 or metadata_completed >= metadata_total
        all_ready = bool(records_accepted and metadata_complete and not blockers)
        # Automated construction owns the first 90% of lifecycle progress. Human
        # review may begin progressively during book-length metadata enrichment,
        # but a review mutation must never make the build look as though the
        # background enrichment job has stopped. Preserve the running stage until
        # the coordinator itself performs the final handoff to review.
        if automation_running or pass_running:
            build["status"] = "running"
            build["stage"] = str(build.get("stage") or "enriching")
            build["progress"] = max(float(build.get("progress") or 0.42), 0.42)
        elif all_ready:
            build["progress"] = 0.98
            build["status"] = "ready"
            build["stage"] = "ready"
        else:
            # Metadata decisions are part of record review in v11; there is no
            # second, opaque post-review metadata phase.
            build["progress"] = 0.90 + 0.06 * review_fraction
            build["status"] = "awaiting_review"
            build["stage"] = "review"

    def _rewrite_targeted_record(
        self,
        build_id: str,
        record: dict[str, Any],
        previous: dict[str, Any],
        *,
        validate_record: bool = True,
    ) -> dict[str, Any]:
        """Persist one ordinary review edit and refresh its inexpensive aggregates.

        Structural edits continue through ``_rewrite_and_validate`` because they
        change topology. Text, metadata, and evidence edits still run record-local
        validation. A disposition-only decision can skip that validation: loading
        and filtering every source block for a book-length document made a simple
        Accept/Reject wait on document-scale work. Full source coverage and
        text-fidelity validation is recomputed by ``reconcile_review_state``
        before publication.
        """
        build = self.repo.get_build(build_id)
        profile = self._profile_of_build(build)
        _sync_record_metadata_state(record, profile)
        _enforce_review_invariants(record)
        if validate_record:
            blocks = [
                block for block in self.repo.load_blocks(str(build["asset_id"]))
                if not block.get("excluded_reason")
            ]
            blocks = _manifest_main_text_blocks(
                blocks,
                build.get("manifest") or {},
                bounds_confirmed=bool(build.get("manifest_confirmed_at")),
            )
            local_profile = {
                **profile,
                "_validation_source_units": self.repo.source_units_for_validation(build_id),
                "_check_corpus_conservation": False,
            }
            local = self.validate_records(blocks, [record], local_profile)
            existing = dict(build.get("validation") or {})
            record_id = str(record.get("record_id") or "")
            list_fields = (
                "source_reference_errors", "text_fidelity_errors",
                "source_order_errors", "page_mapping_errors",
                "printed_page_label_errors", "metadata_schema_errors",
                "relationship_errors", "human_ownership_errors",
                "record_content_errors", "citation_errors",
                "suspicious_record_sizes", "metadata_evidence_errors",
            )
            for field in list_fields:
                prior = existing.get(field)
                if not isinstance(prior, list):
                    continue
                retained = [
                    item for item in prior
                    if str(item.get("record_id") if isinstance(item, dict) else item) != record_id
                ]
                additions = local.get(field)
                if isinstance(additions, list):
                    existing[field] = retained + additions
            existing["metadata_valid"] = not any(
                existing.get(field) for field in (
                    "metadata_evidence_errors", "metadata_schema_errors",
                    "relationship_errors", "human_ownership_errors",
                    "record_content_errors", "citation_errors",
                    "printed_page_label_errors",
                )
            )
            existing["valid"] = bool(
                existing.get("source_valid", True) and existing["metadata_valid"]
            )
            build["validation"] = existing
        if build.get("publication"):
            _archive_publication(build)
            build["publication"] = None
            build["publication_status"] = "unpublished"
        for field in ("needs_review_count", "accepted_count", "rejected_count", "source_problem_count", "metadata_completed"):
            before = bool(previous.get("needs_review")) if field == "needs_review_count" else (
                str(previous.get("review_disposition") or "") == "accepted" if field == "accepted_count" else
                str(previous.get("review_disposition") or "") == "rejected" if field == "rejected_count" else
                bool(previous.get("source_quality_issues")) if field == "source_problem_count" else
                bool(previous.get("metadata_complete"))
            )
            after = bool(record.get("needs_review")) if field == "needs_review_count" else (
                str(record.get("review_disposition") or "") == "accepted" if field == "accepted_count" else
                str(record.get("review_disposition") or "") == "rejected" if field == "rejected_count" else
                bool(record.get("source_quality_issues")) if field == "source_problem_count" else
                bool(record.get("metadata_complete"))
            )
            build[field] = max(0, int(build.get(field) or 0) + int(after) - int(before))
        persisted = self.repo.update_record(build_id, record)
        record.clear()
        record.update(persisted)
        running = str(build.get("status") or "") in {"queued", "running"}
        stage = str(build.get("stage") or "")
        automation_running = running and stage in {"enriching", "metadata_retry"}
        build.update(self.repo.review_build_aggregates(build_id, automation_running=automation_running))
        build["llm_contribution"].update({
            "enrichment_mode": str((build.get("request") or {}).get("enrichment_mode") or "fast"),
            "semantic_indexing": bool((build.get("request") or {}).get("semantic_indexing")),
        })
        build["boundary_review_count"] = len(build.get("segmentation_boundary_reviews") or build.get("segmentation_unresolved_regions") or [])
        self._apply_review_workflow(
            build, build.get("validation") or {}, automation_running=automation_running,
            pass_running=running and stage == "metadata_enrichment_rerun",
        )
        self._refresh_workflow_fields(build)
        self.repo.save_build(build)
        return build

    @_serialize_record_mutation
    def _write_start_page_to_layout(self, asset_id: str, start_page: Any) -> None:
        """Keep one answer for "where does the main text start" per PDF.

        The reviewer-confirmed layout plan on the source asset is the authority (it also drives
        printed page numbers and region labels), so a start page edited on the document manifest is
        written through to it. A PDF with no confirmed layout has only the manifest value.
        """
        try:
            layout = self.repo.get_asset(asset_id).get("document_layout")
        except Exception:  # noqa: BLE001 - a missing asset means there is no layout to keep in step
            return
        if not isinstance(layout, dict) or layout.get("confirmed_by") != "human":
            return
        if layout.get("main_text_pdf_start") == start_page:
            return
        self.repo.update_document_layout(asset_id, {**layout, "main_text_pdf_start": start_page})

    def create_unfinished_export(self, build_id: str) -> dict[str, Any]:
        """Create an inspectable point-in-time archive without publishing it.

        This deliberately bypasses publication readiness. The archive is not a
        cELF publication and must never be registered as one. It includes the
        current Records, immutable extraction blocks, current SourceUnits,
        validation/build state, and structural-review checkpoints so a researcher
        can inspect an unfinished corpus without losing provenance or flattening
        the source topology.
        """
        with self._lock, self.repo._lock:
            build = json.loads(json.dumps(self.repo.get_build(build_id)))
            records = json.loads(json.dumps(self.repo.load_records(build_id)))
            blocks = json.loads(
                json.dumps(self.repo.load_blocks(str(build["asset_id"])))
            )
            source_unit_path = self.repo.build_source_units_path(build_id)
            persisted_source_units: list[dict[str, Any]] = []
            if source_unit_path.exists():
                with source_unit_path.open("r", encoding="utf-8") as handle:
                    persisted_source_units = [
                        json.loads(line)
                        for line in handle
                        if line.strip()
                    ]
            source_units = normalize_source_units(
                persisted_source_units,
                blocks,
                source_document_id=str(build["asset_id"]),
            )
            source_units = json.loads(json.dumps(source_units))
            persisted_source_units = json.loads(
                json.dumps(persisted_source_units)
            )
            retired_records = self.repo.load_checkpoint(
                build_id,
                "retired_records",
                {},
            )
            evidence_remap_pending = self.repo.load_checkpoint(
                build_id,
                "evidence_remap_pending",
                {},
            )

        reviewer_filter_applied = False
        if current_reviewer.get():
            # FileResponse bodies bypass the ordinary JSON response scrubber.
            # Apply the same blind-second-opinion presentation rule explicitly
            # before writing an inspection archive for the current reviewer.
            from ..response_filters import scrub_second_opinions

            reviewer_filter_applied = scrub_second_opinions(
                {
                    "records": records,
                    "retired_records": retired_records,
                }
            )

        export_id = f"unfinished-{build_id.removeprefix('build-')}-{uuid.uuid4().hex[:8]}"
        created_at = iso_now()
        directory = self.repo.build_path(build_id).parent / "exports"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{export_id}.zip"
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")

        export_manifest = {
            "artifact_kind": "unfinished_corpus_export",
            "celf_publication": False,
            "publication_ready": bool(
                (build.get("publication_readiness") or {}).get("can_publish")
            ),
            "build_id": build_id,
            "asset_id": build.get("asset_id"),
            "created_at": created_at,
            "record_count": len(records),
            "source_block_count": len(blocks),
            "source_unit_count": len(source_units),
            "persisted_source_unit_count": len(persisted_source_units),
            "source_unit_store_present": source_unit_path.exists(),
            "reviewer_filter_applied": reviewer_filter_applied,
            "build_status": build.get("status"),
            "build_stage": build.get("stage"),
            "validation": build.get("validation") or {},
            "warning": (
                "Inspection artifact only. This archive may contain unresolved, "
                "rejected, incomplete, or non-conformant Records and is not an "
                "immutable cELF publication."
            ),
        }
        readme = """DerridAI unfinished corpus export

This is a point-in-time inspection artifact, not a published corpus.

Contents:
- export_manifest.json: artifact identity, counts, and validation state
- build.json: current build/workflow state
- records.jsonl: every current Record, including pending/rejected/internal audit data
- source_units.jsonl: normalized validation view of the current SourceUnit topology
- source_units_persisted.jsonl: exact persisted SourceUnit rows (empty for legacy builds with no store)
- source_blocks.jsonl: immutable extraction blocks used by the build
- retired_records.json: structural-edit tombstones, when present
- evidence_remap_pending.json: unresolved structural evidence remaps, when present

Nothing in this archive is promoted, accepted, flattened, or marked cELF-conformant
by the act of downloading it. Blind second-opinion values that the current reviewer
is not permitted to see are filtered exactly as they are in the interactive review UI.
"""

        def jsonl(rows: list[dict[str, Any]]) -> str:
            return "".join(
                json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                for row in rows
            )

        try:
            with zipfile.ZipFile(
                temporary,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
            ) as archive:
                archive.writestr(
                    "export_manifest.json",
                    json.dumps(export_manifest, ensure_ascii=False, indent=2, sort_keys=True),
                )
                archive.writestr(
                    "build.json",
                    json.dumps(build, ensure_ascii=False, indent=2, sort_keys=True),
                )
                archive.writestr("records.jsonl", jsonl(records))
                archive.writestr("source_units.jsonl", jsonl(source_units))
                archive.writestr(
                    "source_units_persisted.jsonl",
                    jsonl(persisted_source_units),
                )
                archive.writestr("source_blocks.jsonl", jsonl(blocks))
                archive.writestr(
                    "retired_records.json",
                    json.dumps(retired_records, ensure_ascii=False, indent=2, sort_keys=True),
                )
                archive.writestr(
                    "evidence_remap_pending.json",
                    json.dumps(
                        evidence_remap_pending,
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    ),
                )
                archive.writestr("README.txt", readme)
            _atomic_replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

        source_stem = Path(str(build.get("source_filename") or "corpus")).stem
        return {
            "path": path,
            "filename": f"{source_stem}.unfinished-corpus.zip",
            "export_id": export_id,
            "created_at": created_at,
            "record_count": len(records),
        }


    def preview_record(self, build_id: str, record_id: str) -> dict[str, Any]:
        records = self.repo.load_records(build_id)
        record = next((row for row in records if row.get("record_id") == record_id), None)
        if record is None:
            raise KeyError(record_id)
        blinded = _present_for_reviewer(record)  # the preview is built from the record as this reviewer may see it
        public = serialize_public_record(record)
        if blinded:
            _scrub_canonical_transport(public)
        build = self.repo.get_build(build_id)
        pinned_schema = build.get("schema") if isinstance(build.get("schema"), dict) else None
        errors = validate_publication_record(public, schema=pinned_schema)
        unresolved = list(dict.fromkeys([str(v) for v in (record.get("metadata_incomplete_fields") or []) + (record.get("metadata_review_fields") or [])]))
        return {
            "record": public,
            "jsonl": json.dumps(public, ensure_ascii=False),
            "validation_errors": errors,
            "unresolved_fields": unresolved,
            "would_publish": str(record.get("review_disposition") or "pending") == "accepted" and not errors and not unresolved,
        }

    def touchup_record_text(self, build_id: str, record_id: str, request: dict[str, Any], instructions: str = "", text_override: str | None = None) -> dict[str, Any]:
        records = self.repo.load_records(build_id)
        record = next((row for row in records if row.get("record_id") == record_id), None)
        if record is None:
            raise KeyError(record_id)
        current_text = str(text_override if text_override is not None else record.get("text") or "")
        if not current_text.strip():
            raise ValueError("Record text is empty.")
        _ = self.repo.get_build(build_id).get("request") or {}
        active_request = self._interactive_llm_request(build_id, request or None)
        prompt = build_text_touchup_prompt(current_text, instructions)
        max_tokens = min(8192, max(2048, len(current_text)//3))

        def invoke(role: str, attempts: int, escalated: bool) -> dict[str, Any]:
            if role not in _provider_roles(active_request):
                raise LookupError("No review provider is configured for this build.")
            return self._chat_json(
                active_request, prompt, response_model=TextTouchupResponseModel, max_tokens=max_tokens,
                schema_name="record_text_touchup", attempts=attempts, build_id=build_id,
                roles=(role,), escalated=escalated,
            )

        # One trace per proposal. Without a resolvable pipeline no model is asked and the request fails
        # with the reason, as any failed touch-up does; reviewed text is never touched here.
        try:
            session = (
                TextTouchupSession.open(active_request)
                if active_request.get("_pipeline_bindings")
                else TextTouchupSession.open()
            )
        except RuntimeError as exc:
            raise ValueError(str(exc)) from exc
        try:
            result = session.run(invoke, response_contract="record_text_touchup", providers=_provider_roles(active_request))
        except InterruptedError:
            session.finish(cancelled=True)
            raise
        except Exception:
            session.finish()
            raise
        session.finish()
        proposed = _sanitize_touchup_output(str(result.get("text") or ""), current_text)
        if not proposed:
            raise ValueError("LLM text touch-up returned empty text.")
        no_change = proposed == current_text
        provider, model, _, _, _ = _llm_config(active_request)
        return {
            "record_id": record_id,
            "proposal_id": f"touchup-{uuid.uuid4().hex[:12]}",
            "run_id": str(request.get("run_id") or f"touchup-run-{uuid.uuid4().hex[:12]}"),
            "source_text": current_text,
            "proposed_text": proposed,
            "no_change": no_change,
            "changes": list(result.get("changes") or []),
            "warnings": list(result.get("warnings") or []),
            "provider": provider,
            "model": model,
            "pipeline": session.identity(),
            "created_at": iso_now(),
        }

    @_serialize_record_mutation
    def set_text_touchup_proposal_status(self, build_id: str, record_id: str, status: str) -> dict[str, Any]:
        if status not in {"pending_review", "dismissed"}:
            raise ValueError("Proposal status must be pending_review or dismissed.")

        def apply_status(records: list[dict[str, Any]]) -> None:
            # Guards and mutation judge the current rows, so a record that
            # changed since the request started is judged on its current state.
            record = next((row for row in records if row.get("record_id") == record_id), None)
            if record is None:
                raise KeyError(record_id)
            proposal = record.get("text_touchup_proposal")
            if not isinstance(proposal, dict) or not proposal.get("proposed_text"):
                raise ValueError("This record has no text touch-up proposal.")
            proposal["status"] = status
            proposal["updated_at"] = iso_now()
            record["text_touchup_proposal"] = proposal
            if status == "dismissed":
                reasons = [
                    reason
                    for reason in record.get("metadata_attention_reasons") or []
                    if "text touch-up proposal" not in str(reason).casefold()
                ]
                record["metadata_attention_reasons"] = reasons
                if not record.get("metadata_review_fields") and not record.get("metadata_incomplete_fields"):
                    record["metadata_needs_attention"] = False
                    record["needs_review"] = bool(record.get("source_quality_issues"))
            else:
                record["metadata_needs_attention"] = True
                record["needs_review"] = True

        self._bounded_review_delta(build_id, apply_status)
        return next(
            row for row in self.repo.load_records(build_id)
            if row.get("record_id") == record_id
        )

    @_serialize_record_mutation
    def save_text_touchup_proposal(self, build_id: str, record_id: str, proposal: dict[str, Any]) -> dict[str, Any]:
        # The proposal payload comes from the caller, not the rows, so it is
        # built once; an optimistic retry re-applies the same content to the
        # current rows (a stable proposal_id across retries).
        proposal_state: dict[str, Any] = {
            "proposal_id": str(proposal.get("proposal_id") or f"touchup-{uuid.uuid4().hex[:12]}"),
            "run_id": str(proposal.get("run_id") or ""),
            "status": "pending_review",
            "source_text": str(proposal.get("source_text") or ""),
            "proposed_text": str(proposal.get("proposed_text") or ""),
            "changes": list(proposal.get("changes") or []),
            "warnings": list(proposal.get("warnings") or []),
            "provider": str(proposal.get("provider") or ""),
            "model": str(proposal.get("model") or ""),
            "created_at": iso_now(),
        }
        if isinstance(proposal.get("pipeline"), dict):
            proposal_state["pipeline"] = dict(proposal["pipeline"])

        def apply_proposal(records: list[dict[str, Any]]) -> None:
            record = next((row for row in records if row.get("record_id") == record_id), None)
            if record is None:
                raise KeyError(record_id)
            record["text_touchup_proposal"] = proposal_state
            record["needs_review"] = True
            record["metadata_needs_attention"] = True
            reasons = list(record.get("metadata_attention_reasons") or [])
            reasons.append("An LLM text touch-up proposal is available for review; reviewed text remains unchanged until approved.")
            record["metadata_attention_reasons"] = list(dict.fromkeys(reasons))[-50:]

        self._bounded_review_delta(build_id, apply_proposal)
        return next(row for row in self.repo.load_records(build_id) if row.get("record_id") == record_id)

    @_serialize_record_mutation
    def acknowledge_warnings(self, build_id: str, warnings: list[str], actor: str) -> dict[str, Any]:
        """Record that a person has seen these build warnings. The warnings stay; they travel with the corpus."""
        with self._lock, self.repo._lock:
            build = self.repo.get_build(build_id)
            current = {str(item) for item in build.get("warnings") or []}
            unknown = [text for text in warnings if text not in current]
            if unknown:
                raise ValueError(f"Not a warning of this build: {unknown[0][:120]}")
            acknowledgements = dict(build.get("warning_acknowledgements") or {})
            now = iso_now()
            for text in warnings:
                acknowledgements.setdefault(
                    warning_key(text),
                    {"warning": text, "acknowledged_by": actor, "acknowledged_at": now},
                )
            build["warning_acknowledgements"] = acknowledgements
            self.repo.save_build(build)
            return build

    def publish(self, build_id: str, *, require_acceptance: bool = True, accept_unreviewed: bool = False) -> dict[str, Any]:
        """Publish an immutable snapshot of the build's non-rejected records.

        With `accept_unreviewed`, every eligible suggestion is selected in the immutable
        snapshot without mutating stored review state. The publication records autonomous
        decision provenance and evaluates cELF conformance independently of review mode.
        """
        build = self.repo.get_build(build_id)
        if self.repo.records_projection_dirty(build_id):
            self.repo.refresh_records_projection(build_id)
        # "Use suggestions as-is" owns a final authoritative reconciliation.
        # The web client normally requests it first, but direct API callers and
        # stale readiness state must not evaluate autonomous publication against
        # obsolete legacy topology. Strict reviewed publication keeps its existing
        # lifecycle and relies on the normal readiness reconciliation.
        if (
            accept_unreviewed
            and str(build.get("status") or "") not in {"queued", "running"}
        ):
            reconciliation_id = f"publication-finalize-{uuid.uuid4().hex[:12]}"
            # Some older SourceUnit stores retained an immutable compatibility
            # root as active alongside exact replacement descendants. That shape
            # is redundant rather than lossy, but it looks uncovered to strict
            # ownership validation. Retire only roots whose descendants exactly
            # conserve their text, preserve the root row, and record the migration.
            with self._lock, self.repo._lock:
                source_units = self.repo.load_source_units(build_id)
                if reconcile_redundant_active_source_roots(
                    source_units,
                    transaction_id=reconciliation_id,
                ):
                    self.repo.save_source_units(build_id, source_units)
            build = self._reconcile_and_validate(
                build_id,
                repair_source_topology=True,
                source_reconciliation_id=reconciliation_id,
            )
        records = self.repo.load_records(build_id)
        validation = build.get("validation") or {}
        self._refresh_workflow_fields(build)
        publishable = publishable_records(records)
        blocker = publication_blocker(
            build, publishable, validation, require_acceptance=require_acceptance, accept_unreviewed=accept_unreviewed
        )
        if blocker:
            raise ValueError(blocker)
        bypassed_review = accept_unreviewed and publication_blocker(
            build, publishable, validation, require_acceptance=True
        )
        unreviewed_count = accepted_field_count = 0
        if accept_unreviewed:
            publishable, unreviewed_count, accepted_field_count = mark_unreviewed_publication(publishable)
            bypassed_review = bypassed_review or (
                f"{accepted_field_count} suggested field value(s) were accepted without review." if accepted_field_count else False
            )
        publication_id = f"publication-{build_id.removeprefix('build-')}-{uuid.uuid4().hex[:8]}"
        created_at = iso_now()
        # Warnings are provenance: those about a record are published with it, the rest with the publication.
        build_warnings, record_warnings = provenance_warnings(
            build, {str(record.get("record_id") or "") for record in publishable}
        )
        publishable = [
            {**record, "provenance_warnings": record_warnings[str(record.get("record_id") or "")]}
            if str(record.get("record_id") or "") in record_warnings
            else record
            for record in publishable
        ]
        conformance = evaluate_celf_conformance(build, publishable)
        human_reviewed_count = 0
        autonomous_count = 0
        for record in publishable:
            review_status = str(record.get("publication_review_status") or "")
            actor_kind = str(record.get("acceptance_actor_kind") or "").casefold()
            accepted_by = str(record.get("accepted_by") or "").casefold()
            autonomous = (
                review_status == "unreviewed_suggestion"
                or actor_kind == "policy"
                or accepted_by == "autonomous"
                or bool(record.get("autonomous_decision"))
            )
            if autonomous:
                autonomous_count += 1
                continue
            reviewed = (
                review_status == "reviewer_accepted"
                or actor_kind == "human"
                or bool(accepted_by)
                or bool(record.get("accepted"))
                or str(record.get("review_disposition") or "") == "accepted"
            )
            if reviewed:
                human_reviewed_count += 1
        if autonomous_count and human_reviewed_count:
            review_mode = "hybrid"
        elif autonomous_count:
            review_mode = "autonomous"
        else:
            review_mode = "reviewed"
        # Durable corpus identity (cELF remediation R15; owner ruling D16;
        # SPECIFICATION.md CorpusPublication). A publication is issued under a
        # stable corpus identifier with an immutable publication identifier and
        # a monotonic publication version. The version counter is reserved
        # durably BEFORE any artifact is written: a failed or interrupted
        # attempt consumes its version (versions are never reused) and leaves
        # the last valid release untouched, because the build pointer moves
        # only after every artifact and the manifest are committed.
        corpus_id = str(build.get("corpus_id") or f"corpus-{build_id.removeprefix('build-')}")
        publication_version = int(build.get("publication_version_count") or 0) + 1
        predecessor = _most_recent_publication(build)
        build["corpus_id"] = corpus_id
        build["publication_version_count"] = publication_version
        # This build copy predates the dirty-projection refresh at the top of
        # publish(), which wrote records_projection state to disk after it was
        # captured. Carry the on-disk state into the reservation save so the
        # refresh's cleared flag is not clobbered back to stale — the same
        # guard the final commit below uses.
        build["records_projection"] = self.repo.get_build(build_id).get("records_projection")
        self.repo.save_build(build)

        path = self.repo.publication_path(publication_id)
        integrity_path = self.repo.publication_integrity_path(publication_id)
        manifest_path = self.publication_manifest_path(publication_id)
        pre_existing = {
            candidate for candidate in (path, integrity_path, manifest_path)
            if candidate.exists()
        }
        # The publication gate applies the build's pinned schema: a strict
        # choice vocabulary declared by the schema is enforced here, not just
        # at review-edit time (cELF remediation R13, P32).
        pinned_schema = build.get("schema") if isinstance(build.get("schema"), dict) else None
        try:
            result = write_jsonl_zst(
                path,
                publishable,
                serialize_record=serialize_public_record,
                validate_record=lambda row: validate_publication_record(row, schema=pinned_schema),
                compression_level=10,
            )
            integrity_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_integrity = integrity_path.with_name(f".{integrity_path.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary_integrity.write_text(
                    f"{result.archive_sha512}  {path.name}\n",
                    encoding="ascii",
                )
                _atomic_replace(temporary_integrity, integrity_path)
            finally:
                temporary_integrity.unlink(missing_ok=True)
            schema_identity = None
            if isinstance(pinned_schema, dict):
                declared = {
                    key: str(pinned_schema[key])
                    for key in ("id", "schema_version")
                    if pinned_schema.get(key) not in (None, "")
                }
                schema_identity = declared or None
            manifest = {
                "manifest_schema": "derridai-publication-manifest-v1",
                "corpus_id": corpus_id,
                "build_id": build_id,
                "asset_id": build.get("asset_id"),
                "publication_id": publication_id,
                "publication_version": publication_version,
                "predecessor": (
                    {
                        "publication_id": str(predecessor.get("publication_id") or ""),
                        "publication_version": predecessor.get("publication_version"),
                    }
                    if predecessor
                    else None
                ),
                "created_at": created_at,
                "specification_version": conformance.get("spec_version"),
                "publication_format": PUBLICATION_SCHEMA_VERSION,
                "metadata_schema": schema_identity,
                "record_count": result.record_count,
                "content_references": {
                    "archive_filename": path.name,
                    "integrity_filename": integrity_path.name,
                    "manifest_filename": manifest_path.name,
                    "compression": "zstd",
                    "media_type": "application/zstd",
                    "uncompressed_bytes": result.uncompressed_bytes,
                    "compressed_bytes": result.compressed_bytes,
                },
                # Every digest is labelled by algorithm, scope (content vs.
                # compressed archive) and representation, so a consumer can
                # verify exactly the bytes it holds (R15).
                "digests": [
                    {"algorithm": "sha256", "scope": "content", "representation": "jsonl", "hex": result.content_sha256},
                    {"algorithm": "sha512", "scope": "content", "representation": "jsonl", "hex": result.content_sha512},
                    {"algorithm": "sha256", "scope": "archive", "representation": "jsonl.zst", "hex": result.archive_sha256},
                    {"algorithm": "sha512", "scope": "archive", "representation": "jsonl.zst", "hex": result.archive_sha512},
                ],
                "review_mode": review_mode,
                "celf_conformance": conformance,
                # The claim package travels with the artifact: a reviewer
                # holding only this sidecar can verify which claims the
                # publisher was permitted to make, and against which report
                # digest, without recomputing anything (R16 remainder).
                "celf_claim_package": build_conformance_claim_package(conformance),
            }
            _write_json_sidecar(manifest_path, manifest)
        except BaseException:
            # An interrupted publication must leave nothing resolvable and
            # supersede nothing: remove the artifacts this attempt created
            # (never ones that predate it) and re-raise. The previous release's
            # pointer, bytes and manifest are untouched by this attempt.
            for candidate in (path, integrity_path, manifest_path):
                if candidate in pre_existing:
                    continue
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        publication = {
            "publication_id": publication_id,
            "corpus_id": corpus_id,
            "publication_version": publication_version,
            "predecessor": (
                {
                    "publication_id": str(predecessor.get("publication_id") or ""),
                    "publication_version": predecessor.get("publication_version"),
                }
                if predecessor
                else None
            ),
            "filename": f"{Path(build.get('source_filename') or 'corpus').stem}.jsonl.zst",
            # Preserve the historical meaning of sha256 as the hash of the
            # canonical decompressed JSONL content; archive_sha256 identifies
            # the exact compressed artifact. The labelled `digests` array is
            # the authoritative form; the flat keys are its projections.
            "sha256": result.content_sha256,
            "archive_sha256": result.archive_sha256,
            "sha512": result.archive_sha512,
            "content_sha512": result.content_sha512,
            "archive_sha512": result.archive_sha512,
            "integrity_filename": integrity_path.name,
            "manifest_filename": manifest_path.name,
            "digests": manifest["digests"],
            "compression": "zstd",
            "media_type": "application/zstd",
            "record_count": result.record_count,
            "excluded_rejected_count": len(records) - len(publishable),
            "uncompressed_bytes": result.uncompressed_bytes,
            "compressed_bytes": result.compressed_bytes,
            "created_at": created_at,
            "provenance_warnings": build_warnings,
            "record_warning_count": sum(len(items) for items in record_warnings.values()),
            "review_mode": review_mode,
            "decision_mode": review_mode,
            "human_reviewed_record_count": human_reviewed_count,
            "autonomous_record_count": autonomous_count,
            "celf_conformance": conformance,
            "celf_conformant": conformance["conformant"],
            "unreviewed_record_count": unreviewed_count,
            "unreviewed_accepted_field_count": accepted_field_count,
            "bypassed_review_blocker": bypassed_review or None,
        }
        # Document Intelligence stays build-scoped storage; remember which build each
        # published record came from so its semantic map can be resolved after publish.
        for record in publishable:
            record_id = str(record.get("record_id") or "").strip()
            if record_id:
                system_store.set_record_build_provenance(
                    record_id, build_id, work=record.get("work")
                )
        # The superseded publication moves to history rather than vanishing;
        # its durable manifest keeps it resolvable beyond the bounded history.
        _archive_publication(build)
        build["publication"] = publication
        # Build lifecycle and publication lifecycle are separate. A publication is
        # an immutable snapshot of a ready build, not a new build-processing state.
        build["publication_status"] = "published"
        build["status"] = "ready"
        build["stage"] = "ready"
        build["progress"] = 1.0
        build["published_at"] = created_at
        build["finished_at"] = created_at
        # The dirty-projection refresh above wrote records_projection state
        # after this build copy was captured. Carry the on-disk state into the
        # save so the refresh's cleared flag is not clobbered back to stale —
        # the same guard the settlement and bounded-delta commits use.
        build["records_projection"] = self.repo.get_build(build_id).get("records_projection")
        self.repo.save_build(build)
        note_resource_changed("corpus_records")
        return publication

    def publication_manifest_path(self, publication_id: str) -> Path:
        """The durable manifest path for one publication, beside its artifact.

        Every publication keeps its own manifest (cELF remediation R15):
        corpus, build and publication identities, the publication version,
        specification and schema versions, creation time, predecessor, content
        references and labelled digests. The manifest outlives the build's
        bounded publication history, so an older snapshot stays resolvable
        from its own record.
        """
        return self.repo.publication_path(publication_id).with_name(
            f"{publication_id}.manifest.json"
        )

    def load_publication_manifest(self, publication_id: str) -> dict[str, Any]:
        """Resolve one publication's retained manifest.

        Raises ``ValueError`` clearly when no manifest was retained or it cannot
        be read. This never substitutes a newer publication's record: an
        unresolvable publication stays visibly unresolvable.
        """
        path = self.publication_manifest_path(publication_id)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(
                f"No retained publication manifest for {publication_id}."
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"The publication manifest for {publication_id} is unreadable: {exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise ValueError(
                f"The publication manifest for {publication_id} is not an object."
            )
        return payload

    def verify_publication(self, publication_id: str) -> dict[str, Any]:
        """Verify a publication's exact bytes against its detached digests.

        Checks the compressed archive against the SHA-256/SHA-512 values in its
        retained manifest (archive scope) and against the detached integrity
        sidecar, and the decompressed JSONL bytes against the manifest's
        content-scope digests. Every digest outcome is reported with its
        algorithm, scope and representation; altered bytes fail the matching
        outcomes and the overall ``verified`` flag. Raises ``ValueError`` when
        the manifest or the archive cannot be resolved.
        """
        manifest = self.load_publication_manifest(publication_id)
        archive_path = self.repo.publication_path(publication_id)
        if not archive_path.is_file():
            raise ValueError(
                f"Publication {publication_id} has a manifest but no archive artifact."
            )
        archive_sha256, archive_sha512 = _file_digests(archive_path)
        content_sha256, content_sha512 = _decompressed_digests(archive_path)
        computed = {
            ("sha256", "archive"): archive_sha256,
            ("sha512", "archive"): archive_sha512,
            ("sha256", "content"): content_sha256,
            ("sha512", "content"): content_sha512,
        }
        errors: list[str] = []
        digest_outcomes: list[dict[str, Any]] = []
        declared = manifest.get("digests")
        if not isinstance(declared, list) or not declared:
            errors.append("The manifest declares no digests.")
            declared = []
        for entry in declared:
            if not isinstance(entry, dict):
                errors.append(f"Manifest digest entry is not an object: {entry!r}")
                continue
            algorithm = str(entry.get("algorithm") or "")
            scope = str(entry.get("scope") or "")
            expected = str(entry.get("hex") or "")
            actual = computed.get((algorithm, scope))
            matches = actual is not None and actual == expected
            digest_outcomes.append({
                "algorithm": algorithm,
                "scope": scope,
                "representation": str(entry.get("representation") or ""),
                "matches": matches,
            })
            if actual is None:
                errors.append(
                    f"Unsupported digest label {algorithm}/{scope}; it cannot be verified."
                )
            elif not matches:
                errors.append(
                    f"Digest mismatch for {algorithm} over the {scope}: "
                    f"expected {expected}, computed {actual}."
                )
        sidecar_path = self.repo.publication_integrity_path(publication_id)
        sidecar_present = sidecar_path.is_file()
        sidecar_matches: bool | None = None
        if sidecar_present:
            try:
                sidecar_text = sidecar_path.read_text(encoding="ascii").strip()
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"The integrity sidecar is unreadable: {exc}")
                sidecar_text = ""
            detached = sidecar_text.split()[0] if sidecar_text.split() else ""
            sidecar_matches = bool(detached) and detached == archive_sha512
            if not sidecar_matches:
                errors.append(
                    "The detached integrity sidecar does not match the archive bytes."
                )
        else:
            errors.append("No detached integrity sidecar exists for this publication.")
        return {
            "publication_id": publication_id,
            "corpus_id": manifest.get("corpus_id"),
            "publication_version": manifest.get("publication_version"),
            "archive": {
                "filename": archive_path.name,
                "present": True,
                "bytes": archive_path.stat().st_size,
            },
            "integrity_sidecar": {
                "filename": sidecar_path.name,
                "present": sidecar_present,
                "matches": sidecar_matches,
            },
            "digests": digest_outcomes,
            "verified": not errors,
            "errors": errors,
        }
