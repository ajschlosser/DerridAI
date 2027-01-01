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

"""The Corpus Builder stage cache: a content-addressed SQLite layer store.

A *layer* is one stage's validated output for one input scope, stored
content-addressed so a later build of the same source can reuse it instead of
recomputing. This module is the infrastructure: the store, the publication and
integrity discipline, the per-build access accounting, and the client wrapper
that stages will consult. Which stages actually consult it lands with their own
increments (boundary layers, Document Intelligence/NLP layers, metadata
families); nothing here changes build behavior on its own.

Design authorities (docs/CORPUS_BUILDER_CACHE_AND_WRITE_AMPLIFICATION_PLAN.md):

- §4.2 storage: one SQLite file (``stage_cache/layers-v1.sqlite3``) inside the
  corpus tree, WAL mode with a busy timeout. Publication is
  create-if-absent in one transaction (first-valid-publisher-wins); every read
  verifies the row's full integrity (payload digest, declared size, metadata
  shape, model identity); a corrupt row is a safe miss and is removed on sight
  — compare-before-delete, so a replacement published between the reader's
  snapshot and the removal survives — letting a later publisher replace it.
- §4.5 reuse semantics: a cache hit skips the model call, never the validation.
  Failures, unavailable results, and partial results are never published —
  that discipline belongs to the publishing stage; the store publishes what it
  is given.
- §4.8 invalidation: cache access failure never fails a build. Every operational
  failure degrades to a miss with a visible warning (the caller supplies the
  warning sink; the build manager folds warnings into the build summary). This
  module deliberately does NOT copy the record store's busy-error translation
  into a build-interrupting exception.
- §4.10 authorization: the corpus domain is admin-only; the cache operates
  inside that boundary and grants no access the build's own authorization does
  not already grant. Layer metadata (origin build ids, timestamps) is
  informational provenance for admins, never an authorization input, and never
  source text, prompts, or secrets. REVISIT TRIGGER (documented assumption): if
  DerridAI ever introduces per-user corpus scoping, non-admin build ownership,
  or an erasure flow, the text-bearing layer classes (Document Intelligence,
  NLP annotations, second-reader and metadata-family payloads) must gain
  owner/content-scope isolation and purge-on-erasure behavior before
  cross-user sharing is enabled. The layer ``meta`` field is bounded JSON
  precisely so an isolation dimension can be added without a format break.
- §6 lifecycle: retention sees the store through ``data_retention``;
  ``last_accessed`` doubles as the retention ``created_at`` (approximate LRU),
  updated from an in-memory per-build access ledger flushed at stage boundaries
  and on build end — bounded writes per build, never per hit.

Model identity (§4.4): a provider/model tag can refer to different weights over
time. Layers record the identity strength their publisher could establish
(digest-verified, explicit label, or tag-only). ``evaluate_identity_strength``
implements the reuse rules: digests known on both sides decide; a digest known
on one side only reuses with its limitation recorded, including the
mixed-strength case where the layer was published under a known digest but the
current build's discovery failed (``identity-strength-downgraded``). Digest
discovery itself belongs to the first publishing stage, not to this module.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .corpus_record_quality import iso_now

logger = logging.getLogger(__name__)

# The store file name carries the format version (§4.12): a format change ships
# as a new file version; older versions are ignored, never reinterpreted.
STAGE_CACHE_DIR_NAME = "stage_cache"
STORE_FILE_NAME = "layers-v1.sqlite3"
STORE_SCHEMA_VERSION = 1

# Layer metadata is bounded JSON (§4.7): contract versions, input digests,
# asset identity, and stage facts — never source text, prompts, or secrets.
# The bound keeps one oversized field from dominating the store; a publisher
# that exceeds it degrades to a visible warning, never a silent truncation.
META_MAX_BYTES = 64 * 1024

BUSY_TIMEOUT_MS = 30_000
DELETE_BATCH = 500

# Visibility surfaces (§4.9) report layer-key digests and origins, bounded so a
# long build cannot grow the build summary without bound.
MAX_REPORTED_KEYS = 32
MAX_REPORTED_ORIGINS = 32

# Identity strengths (§4.4).
IDENTITY_DIGEST = "digest"
IDENTITY_LABEL = "label"
IDENTITY_TAG = "tag"
IDENTITY_STRENGTH_DIGEST_VERIFIED = "digest-verified"
IDENTITY_STRENGTH_LABEL = "label"
IDENTITY_STRENGTH_TAG_ONLY = "tag-only"
IDENTITY_STRENGTH_DOWNGRADED = "identity-strength-downgraded"
IDENTITY_MISMATCH = "digest-mismatch"

# Miss and bypass reasons surfaced through the client and the build ledger.
MISS_REASON_MISSING = "missing"
MISS_REASON_CORRUPT = "corrupt_payload"
MISS_REASON_STORE_UNAVAILABLE = "store_unavailable"
MISS_REASON_MODEL_IDENTITY = "model_identity_mismatch"
MISS_REASON_CACHE_ERROR = "cache_error"
MISS_REASON_STAGE_MISMATCH = "stage_mismatch"
# The row was intact but its content failed the consumer's install gate
# (§4.6): the consultation is reclassified from hit to miss and the observed
# row is invalidated so a later valid publisher can replace it.
MISS_REASON_INSTALL_REJECTED = "install_gate_rejected"
BYPASS_REASON_SCRATCH = "scratch_policy"

POLICY_REUSE = "reuse"
POLICY_SCRATCH = "scratch"

# Layer key derivation (§4.1). The key is the SHA-256 of canonical JSON over
# the stage's computation-input identity — every dimension whose change must
# produce a miss. Bumping LAYER_KEY_VERSION changes every derived key (a
# guaranteed miss, never a reinterpretation), which is the intended semantics
# for a key-derivation change.
LAYER_KEY_VERSION = 1

# Failure-warning aggregation (§4.8 + plan §7 W1): a persistently failing
# store must not emit one unique warning per consultation — that would turn
# cache failure into build.json write amplification, one persistent rewrite
# per failed lookup. Warnings aggregate by (stage, failure class): the first
# failure of a class warns immediately so genuine failures stay visible; an
# updated aggregate then re-emits every FAILURE_WARNING_INTERVAL failures,
# carrying the exact running total and at most FAILURE_WARNING_SAMPLES
# representative key digests (never raw keys). Exact per-class counts live
# in the summary block.
FAILURE_WARNING_SAMPLES = 3
FAILURE_WARNING_INTERVAL = 100


def _checked_identity(
    strength: Any, value: Any, digest: Any
) -> tuple[str, str, str | None]:
    """Validate the identity fields shared by the row parser and the key builder.

    Raises ValueError on anything malformed: an unknown strength is a future
    format inside a v1 store (§4.12: a format change ships as a new store
    version, never reinterpreted here), a missing value makes the claim
    vacuous, and a digest-strength identity without its digest is
    self-contradictory. Unknown EXTRA fields are tolerated so additive
    extensions never invalidate a row.
    """
    if not isinstance(strength, str) or strength not in {
        IDENTITY_DIGEST,
        IDENTITY_LABEL,
        IDENTITY_TAG,
    }:
        raise ValueError(f"Unknown model identity strength: {strength!r}")
    if not isinstance(value, str) or not value:
        raise ValueError("A model identity needs a non-empty value.")
    if digest is not None and (not isinstance(digest, str) or not digest):
        raise ValueError("A model identity digest must be a non-empty string.")
    if strength == IDENTITY_DIGEST and digest is None:
        raise ValueError("A digest-strength model identity must carry its digest.")
    return strength, value, digest


@dataclass(frozen=True)
class ModelIdentity:
    """The identity a publisher could establish for the model behind a layer.

    ``strength`` is one of the IDENTITY_* constants; ``value`` is the
    provider/model/tag string as configured; ``digest`` is the content digest
    when the provider exposed one (§4.4 rule 2). No credentials belong here.
    """

    strength: str
    value: str
    digest: str | None = None

    def to_json(self) -> str:
        return json.dumps(
            {"strength": self.strength, "value": self.value, "digest": self.digest},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> ModelIdentity:
        """Parse a stored identity strictly (§4.4).

        A row whose identity cannot be parsed or validated is corrupt and its
        reader must treat the row as a safe miss. The previous silent
        downgrade to a bare tag claim was unsafe: a layer published under a
        known digest, corrupted into an unparseable identity, would reuse as
        an unverifiable tag match instead of missing.
        """
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("Model identity is not valid JSON.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Model identity is not a JSON object.")
        strength, value, digest = _checked_identity(
            parsed.get("strength"), parsed.get("value"), parsed.get("digest")
        )
        return cls(strength=strength, value=value, digest=digest)


def evaluate_identity_strength(
    layer: ModelIdentity, current: ModelIdentity | None
) -> str:
    """Return the reuse basis for a layer under the current build's identity (§4.4 rule 3).

    Callers have already matched the key-level identity (provider, base URL,
    tag, profile, knobs); this decides only what the digest dimension adds:

    - Digest known on both sides and equal: ``digest-verified``.
    - Digest known and different: ``digest-mismatch`` — a guaranteed miss
      (the weights changed behind an identical tag).
    - Layer digest known, current unknown: reuse is allowed while the
      tag-level match holds, but the entry must carry both identities and be
      flagged ``identity-strength-downgraded``. A transient discovery failure
      must not silently upgrade an unverifiable reuse.
    - Digest unknown on at least one side with the tag-level match: reuse is
      allowed and the layer's recorded strength stands (``tag-only`` for
      tag-matched layers), limitation carried, never presented as stronger
      reproducibility than the identifier actually known.
    """
    if current is None:
        # The current build established no identity to compare against; the
        # layer's own recorded strength is the only basis available.
        if layer.strength == IDENTITY_DIGEST and layer.digest:
            return IDENTITY_STRENGTH_DOWNGRADED
        if layer.strength == IDENTITY_LABEL:
            return IDENTITY_STRENGTH_LABEL
        return IDENTITY_STRENGTH_TAG_ONLY
    if layer.digest and current.digest:
        return (
            IDENTITY_STRENGTH_DIGEST_VERIFIED
            if layer.digest == current.digest
            else IDENTITY_MISMATCH
        )
    if layer.digest and not current.digest:
        # Mixed strength (§4.4 rule 3): the layer was published under a known
        # digest, but this build cannot verify it. Record the downgrade.
        return IDENTITY_STRENGTH_DOWNGRADED
    if layer.strength == IDENTITY_LABEL:
        return IDENTITY_STRENGTH_LABEL
    return IDENTITY_STRENGTH_TAG_ONLY


def tag_model_identity(
    provider: str,
    base_url: str | None,
    model: str,
    *,
    provider_profile_id: str = "",
    model_version: str = "",
) -> ModelIdentity:
    """The tag-level model identity a build can establish for a stage call (§4.4).

    Binds the §4.4 rule-1 chain the caller can always establish: provider, base
    URL, the resolved model tag, the provider profile id, and the operator's
    model-version label when set — canonically joined, empty parts omitted. The
    values must be the RESOLVED ones (the model the call would actually use),
    not raw request spellings, so two configurations that resolve to the same
    model share a key.

    Digest discovery (§4.4 rule 2) is not landed: every layer publishes
    tag-only and consults evaluate against tag-level identity, so a reuse
    carries the recorded limitation instead of implying stronger
    reproducibility (§4.4 rule 3). No credentials belong here or in any part
    of the joined value.
    """
    value = "::".join(
        part
        for part in (
            str(provider or "").strip(),
            str(base_url or "").strip(),
            str(model or "").strip(),
            str(provider_profile_id or "").strip(),
            str(model_version or "").strip(),
        )
        if part
    )
    if not value:
        raise ValueError("A tag-level model identity needs at least a provider or a model.")
    return ModelIdentity(strength=IDENTITY_TAG, value=value)


@dataclass(frozen=True)
class LayerKeyRequest:
    """One layer's computation-input identity (plan §4.1, §4.3).

    The request carries only inputs to the stage computation: dimensions
    whose change must make reuse impossible. Destination state — record ids,
    record revisions, reviewer decisions, and any topology that embeds
    either — and volatile or incidental values — timestamps, build ids,
    batch composition, application version — must never appear here. They
    either describe the destination the install gate validates (§4.6) or
    would fragment sharing without changing what was computed.

    ``inputs`` is the stage's input fingerprint: per §4.3 it binds content
    digests and revisions of the scope the stage consumes (per-boundary text
    digests, a per-document text digest, per-record block ids and text
    digest), never the destination row's identity. Pass bounded facts —
    digests and structured configuration — never raw corpora: key derivation
    must stay O(scope), never O(corpus), with no whole-corpus hashing or
    quadratic fingerprinting.

    Stage-specific responsibilities before I6 enables production consumers
    (what each stage must bind in ``inputs``, per §4.3):

    - Boundary decisions: prompt version, both blocks' ids/text/language,
      manifest context, the profile's effective boundary dimensions and
      profile id/version, the candidate signals, the response schema and
      response-model identity, the stage limits and the full generation
      dump, and pipeline certification. Batch composition, sibling
      transitions, and the confidence threshold are deliberate
      non-dependencies (§4.3).
    - Document Intelligence: the document text digest, per-record locator
      digests excluding record ids, ``DOCUMENT_INTELLIGENCE_VERSION``,
      profile, provider, ``{include_events, language}``, and the installed
      language-pack identity/version. The document-context epoch is a
      within-build staleness signal, never a key input.
    - NLP annotations: asset id, block ids, text digest and length,
      language, engine identity, and schema fingerprint.
    - Metadata families: contract version, family, the full prompt text,
      the response schema and schema name, max tokens, the per-role
      provider blocks, timeout, pipeline certification, and the source
      block minus record-scoped fields (``record_id`` and
      ``record_revision`` are destination state). The materialized-family
      fingerprint is an install-time verification input, never a key input.

    The builder enforces only the dimensions every stage shares: a stage
    identity, at least one contract version, a non-empty input fingerprint,
    and a well-formed model identity when the stage is model-computed.
    """

    stage: str
    contract_versions: Mapping[str, str]
    inputs: Mapping[str, Any]
    model_identity: ModelIdentity | None = None
    pipeline: Mapping[str, str] | None = None
    configuration: Mapping[str, Any] | None = None


def build_layer_key(request: LayerKeyRequest) -> str:
    """Derive one layer's content-addressed key (plan §4.1).

    Canonical JSON (sorted keys, compact separators) over the key derivation
    version, the store format version, the stage identity and contract
    versions, the pipeline certification, the registered stage configuration,
    the model identity, and the stage's input fingerprint. Two computations
    with the same identity dimensions derive the same key regardless of
    mapping order; a change in any dimension derives a different key, so a
    changed content revision is a guaranteed miss, never a reuse.
    """
    if not isinstance(request.stage, str) or not request.stage:
        raise ValueError("A layer key needs a stage identity.")
    contract_versions = dict(request.contract_versions or {})
    if not contract_versions:
        raise ValueError(
            f"Stage {request.stage!r} must declare its contract versions (plan §4.1)."
        )
    for name, version in contract_versions.items():
        if not name or not isinstance(version, str) or not version:
            raise ValueError(
                f"Stage {request.stage!r} contract versions must be named and non-empty."
            )
    inputs = dict(request.inputs or {})
    if not inputs:
        raise ValueError(
            f"Stage {request.stage!r} must bind a non-empty input fingerprint (plan §4.3)."
        )
    if request.model_identity is not None:
        _checked_identity(
            request.model_identity.strength,
            request.model_identity.value,
            request.model_identity.digest,
        )
    pipeline = dict(request.pipeline) if request.pipeline else None
    if pipeline is not None:
        for name, value in pipeline.items():
            if not name or not isinstance(value, str) or not value:
                raise ValueError(
                    f"Stage {request.stage!r} pipeline certification must be named and non-empty."
                )
    configuration = dict(request.configuration) if request.configuration else None
    canonical: dict[str, Any] = {
        "key_version": LAYER_KEY_VERSION,
        "store_format": STORE_SCHEMA_VERSION,
        "stage": request.stage,
        "contract_versions": contract_versions,
        "inputs": inputs,
        "model_identity": None,
        "pipeline": pipeline,
        "configuration": configuration,
    }
    if request.model_identity is not None:
        canonical["model_identity"] = {
            "strength": request.model_identity.strength,
            "value": request.model_identity.value,
            "digest": request.model_identity.digest,
        }
    payload = json.dumps(
        canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PublishEntry:
    """One layer publication request. The store derives size and digest itself."""

    layer_key: str
    stage: str
    model_identity: ModelIdentity
    meta: dict[str, Any]
    payload: bytes
    origin_build_id: str | None = None


@dataclass(frozen=True)
class PublishResult:
    """What happened to one publication attempt (first-valid-publisher-wins, §4.11).

    ``published_at`` is the effective publication time of the row that now
    holds the key: the winner's insert time, or the retained row's creation
    time for a loser. Callers account origins with it so the same origin
    build never appears twice with approximate timestamps.
    """

    layer_key: str
    published: bool
    retained_origin_build_id: str | None = None
    retained_created_at: str | None = None
    published_at: str | None = None


@dataclass(frozen=True)
class LayerRow:
    """A stored layer with its payload, as read back from the store."""

    layer_key: str
    stage: str
    created_at: str
    last_accessed: str
    size_bytes: int
    payload_sha256: str
    origin_build_id: str | None
    model_identity: ModelIdentity
    meta: dict[str, Any]
    payload: bytes


@dataclass(frozen=True)
class LayerListing:
    """The payload-free view retention and storage reporting consume."""

    layer_key: str
    stage: str
    created_at: str
    last_accessed: str
    size_bytes: int
    payload_sha256: str
    origin_build_id: str | None


@dataclass(frozen=True)
class ReadOutcome:
    """A read result: the row on a hit, or the reason the read cannot install."""

    row: LayerRow | None
    reason: str | None  # None on a hit; see the MISS_REASON_* constants otherwise.


@dataclass(frozen=True)
class ConsultResult:
    """What a stage learns from consulting the cache for one layer key."""

    hit: bool
    payload: bytes | None = None
    reason: str | None = None
    origin_build_id: str | None = None
    published_at: str | None = None
    model_identity: ModelIdentity | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    key_digest: str | None = None
    # The reuse basis under the current build's identity (§4.4), set on a hit:
    # one of the IDENTITY_STRENGTH_* tokens. A stage recording the reuse in its
    # ledger discloses this per entry, not just per stage (§4.9).
    identity_strength: str | None = None


def reuse_disclosure(result: ConsultResult) -> dict[str, Any]:
    """The per-entry ledger disclosure fields for one cache-sourced reuse (§4.9).

    A stage that records a cache-sourced reuse in its execution ledger adds
    these fields to that ledger entry, so a reviewer inspecting one reused
    value can see where it came from and how strongly its model identity is
    known — digest-verified, explicit label, tag-only, or flagged
    ``identity-strength-downgraded`` when the layer was published under a
    known digest the current build could not verify. Aggregate per-stage
    strength alone is not disclosure at the point of consumption.

    The fields are build-ledger disclosures: canonical Record provenance
    keeps its own model strings (assertion identity is never transferred),
    and the ledger never reaches publication payloads (PUB-ID-004).
    ``reuse_published_at`` is the layer's publication timestamp; the age at
    reuse derives from it. A miss carries no disclosure.
    """

    if not result.hit:
        return {}
    disclosure: dict[str, Any] = {}
    if result.origin_build_id:
        disclosure["reuse_origin_build_id"] = result.origin_build_id
    if result.identity_strength:
        disclosure["reuse_identity_strength"] = result.identity_strength
    if result.published_at:
        disclosure["reuse_published_at"] = result.published_at
    return disclosure


def merge_stage_cache_summaries(existing: Any, incoming: dict[str, Any]) -> dict[str, Any]:
    """Fold one run's summary into the build's previously folded summary (§4.9).

    A build can participate in the stage cache across more than one run: a
    resumed build, hands-free mode, and metadata reruns each close at their
    terminal boundary. The build's ``stage_cache`` block describes the build's
    TOTAL participation, so a later close merges into the earlier block instead
    of replacing it: counters and per-class aggregates sum, and bounded lists
    concatenate with deduplication under the same caps the client enforces.
    A missing or malformed earlier block degrades to the incoming summary —
    the block is disposable telemetry, never reinterpreted or migrated.
    """
    if not isinstance(existing, dict):
        return incoming
    old_stages = existing.get("stages") if isinstance(existing.get("stages"), dict) else {}
    new_stages = incoming.get("stages") if isinstance(incoming.get("stages"), dict) else {}
    merged_stages: dict[str, Any] = {}
    for stage in sorted(set(old_stages) | set(new_stages)):
        old = old_stages.get(stage)
        new = new_stages.get(stage)
        old = old if isinstance(old, dict) else {}
        new = new if isinstance(new, dict) else {}
        merged_stages[stage] = {
            **{
                counter: _count_value(old.get(counter)) + _count_value(new.get(counter))
                for counter in ("hits", "misses", "bypassed", "published", "publication_skipped")
            },
            "invalidation_reasons": _merge_count_mapping(
                old.get("invalidation_reasons"), new.get("invalidation_reasons")
            ),
            "identity_strengths": _merge_count_mapping(
                old.get("identity_strengths"), new.get("identity_strengths")
            ),
            "layer_key_digests": _merge_bounded(
                old.get("layer_key_digests"), new.get("layer_key_digests"), MAX_REPORTED_KEYS
            ),
            "origins": _merge_bounded(old.get("origins"), new.get("origins"), MAX_REPORTED_ORIGINS),
            "failure_warnings": _merge_failure_warnings(
                old.get("failure_warnings"), new.get("failure_warnings")
            ),
        }
    return {"policy": incoming.get("policy"), "stages": merged_stages}


def _count_value(value: Any) -> int:
    """One counter value from a folded block; anything malformed counts as zero."""
    return value if isinstance(value, int) else 0


def _merge_count_mapping(old: Any, new: Any) -> dict[str, int]:
    """Sum two per-key count mappings (invalidation reasons, identity strengths)."""
    merged: dict[str, int] = {}
    for mapping in (old, new):
        if not isinstance(mapping, dict):
            continue
        for key, value in mapping.items():
            if isinstance(key, str):
                merged[key] = merged.get(key, 0) + (value if isinstance(value, int) else 0)
    return merged


def _merge_bounded(old: Any, new: Any, cap: int) -> list[Any]:
    """Concatenate two bounded lists, deduplicating and keeping the newest entries.

    The client keeps the most recent ``cap`` entries (oldest dropped on
    overflow); a merge keeps the same window across both runs — oldest first,
    duplicates removed, the tail beyond the cap dropped.
    """
    merged: list[Any] = []
    for values in (old, new):
        if not isinstance(values, list):
            continue
        for value in values:
            if value not in merged:
                merged.append(value)
    return merged[-cap:] if cap > 0 else merged


def _merge_failure_warnings(old: Any, new: Any) -> list[dict[str, Any]]:
    """Sum two runs' failure-warning aggregates by failure class.

    The channel aggregates exact counts per class with a bounded set of
    representative key digests; the merge keeps that shape — counts sum, the
    representative sets union under the client's sample cap, classes sorted.
    """
    merged: dict[str, dict[str, Any]] = {}
    for warnings in (old, new):
        if not isinstance(warnings, list):
            continue
        for entry in warnings:
            if not isinstance(entry, dict):
                continue
            failure_class = str(entry.get("failure_class") or "")
            if not failure_class:
                continue
            aggregate = merged.setdefault(
                failure_class,
                {"failure_class": failure_class, "count": 0, "representative_keys": []},
            )
            aggregate["count"] += _count_value(entry.get("count"))
            keys = entry.get("representative_keys")
            if isinstance(keys, list):
                for key in keys:
                    if (
                        key not in aggregate["representative_keys"]
                        and len(aggregate["representative_keys"]) < FAILURE_WARNING_SAMPLES
                    ):
                        aggregate["representative_keys"].append(key)
    return [merged[failure_class] for failure_class in sorted(merged)]


class StageCacheError(RuntimeError):
    """An operational cache failure. Callers degrade to a miss; builds never fail on it."""


class _StoreAbsentError(StageCacheError):
    """The store file does not exist yet. A cold cache is a normal miss, not a failure."""


class _ForeignFormatStoreError(StageCacheError):
    """The store file carries a format version this code must not reinterpret (§4.12)."""


class _CorruptRowError(ValueError):
    """A stored row violates its integrity contract (§4.2): never installable.

    Distinct from a transient store failure (``sqlite3.Error``): corruption
    is a property of the row this reader saw, so the row is removed for a
    later publisher, while a transient failure must preserve it.
    """


class StageCacheStore:
    """The SQLite layer store for one corpus tree.

    Connections are opened per operation (the record store's pattern) with WAL
    and a busy timeout; the in-memory access ledger is the only state held
    between operations, and ``reset`` clears it for bulk-replacement paths
    (§4.8). A store whose file declares a newer format version refuses to read
    or write: older and newer formats are ignored, never reinterpreted.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()
        # build_id -> {layer_key -> last-accessed timestamp}, flushed in batches
        # at stage boundaries and on build end (§6 approximate LRU).
        self._access_ledger: dict[str, dict[str, tuple[str, str | None]]] = {}

    @property
    def directory(self) -> Path:
        return self.root / STAGE_CACHE_DIR_NAME

    @property
    def database_path(self) -> Path:
        return self.directory / STORE_FILE_NAME

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        path = self.database_path
        if not path.exists():
            raise _StoreAbsentError("stage cache store file is absent")
        connection = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000)
        try:
            connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > STORE_SCHEMA_VERSION:
                raise _ForeignFormatStoreError(
                    f"stage cache store version {version} is newer than supported version {STORE_SCHEMA_VERSION}"
                )
            if version < STORE_SCHEMA_VERSION:
                self._initialize(connection)
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _initialize(connection: sqlite3.Connection) -> None:
        # Journal mode is persistent on the database file; set it only at the
        # initialization boundary, mirroring the record store. The pragma does
        # not queue on the busy handler the way ordinary statements do: a
        # concurrent initializer holding the write lock makes it fail
        # immediately with SQLITE_BUSY. That single failure is safe to
        # tolerate — the journal mode is a persistent file property the
        # concurrent initializer will set, and this connection's own
        # statements are atomic and queue correctly under busy_timeout
        # regardless of the mode in effect. Any other error propagates.
        try:
            connection.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS stage_layers (
                layer_key       TEXT PRIMARY KEY,
                stage           TEXT NOT NULL,
                created_at      TEXT NOT NULL,
                last_accessed   TEXT NOT NULL,
                size_bytes      INTEGER NOT NULL,
                payload_sha256  TEXT NOT NULL,
                origin_build_id TEXT,
                model_identity  TEXT NOT NULL,
                meta            TEXT NOT NULL,
                payload         BLOB NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_stage_layers_stage_accessed "
            "ON stage_layers (stage, last_accessed)"
        )
        connection.execute(f"PRAGMA user_version={STORE_SCHEMA_VERSION}")
        connection.commit()

    def _require_store_file(self) -> None:
        """Ensure the store file exists for write paths (lazily created)."""
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self.database_path.exists():
            connection = sqlite3.connect(
                self.database_path, timeout=BUSY_TIMEOUT_MS / 1000
            )
            try:
                connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
                self._initialize(connection)
            finally:
                connection.close()

    def publish_batch(self, entries: list[PublishEntry]) -> list[PublishResult]:
        """Commit one stage pass's publications in a single transaction (§4.2).

        Publication is create-if-absent: the first validated publisher wins and
        a losing insert is ignored, with the retained row read back so the
        caller can report the origin it did NOT become. An empty payload or an
        oversized ``meta`` raises before anything is written.
        """
        if not entries:
            return []
        serialized: list[tuple[PublishEntry, str]] = []
        for entry in entries:
            if not entry.layer_key or not entry.stage:
                raise ValueError("A layer publication needs a layer key and a stage.")
            if not entry.payload:
                # An empty payload is never a validated stage result (§4.5):
                # failures, unavailable results, and partial results are not
                # publishable. Reject the whole batch before any row is
                # written, so a stage pass stays atomic. A stage that
                # legitimately needs an empty result must define a
                # serialized representation for it first.
                raise ValueError(
                    f"A layer publication for stage {entry.stage} needs a non-empty payload."
                )
            try:
                meta_json = json.dumps(
                    entry.meta,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"Layer metadata for {entry.stage} is not bounded JSON: {type(exc).__name__}"
                ) from exc
            if len(meta_json.encode("utf-8")) > META_MAX_BYTES:
                raise ValueError(
                    f"Layer metadata for {entry.stage} exceeds the {META_MAX_BYTES}-byte bound."
                )
            serialized.append((entry, meta_json))
        self._require_store_file()
        now = iso_now()
        results: list[PublishResult] = []
        try:
            with self._connect() as connection:
                with connection:
                    for entry, meta_json in serialized:
                        digest = hashlib.sha256(entry.payload).hexdigest()
                        cursor = connection.execute(
                            "INSERT OR IGNORE INTO stage_layers "
                            "(layer_key, stage, created_at, last_accessed, size_bytes, payload_sha256, "
                            "origin_build_id, model_identity, meta, payload) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                entry.layer_key,
                                entry.stage,
                                now,
                                now,
                                len(entry.payload),
                                digest,
                                entry.origin_build_id,
                                entry.model_identity.to_json(),
                                meta_json,
                                sqlite3.Binary(entry.payload),
                            ),
                        )
                        if cursor.rowcount:
                            results.append(
                                PublishResult(
                                    layer_key=entry.layer_key,
                                    published=True,
                                    published_at=now,
                                )
                            )
                        else:
                            retained = connection.execute(
                                "SELECT created_at, origin_build_id FROM stage_layers WHERE layer_key = ?",
                                (entry.layer_key,),
                            ).fetchone()
                            results.append(
                                PublishResult(
                                    layer_key=entry.layer_key,
                                    published=False,
                                    retained_origin_build_id=str(retained[1])
                                    if retained and retained[1]
                                    else None,
                                    retained_created_at=str(retained[0])
                                    if retained
                                    else None,
                                    published_at=str(retained[0]) if retained else None,
                                )
                            )
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache publication failed: {type(exc).__name__}"
            ) from exc
        return results

    def read(self, layer_key: str) -> ReadOutcome:
        """Fetch one layer, verifying the row's full integrity (§4.2).

        Every declared field is checked against what it describes: the
        payload digest, the declared size, the metadata shape, and the model
        identity. A row failing any check is a safe miss (``MISS_REASON_CORRUPT``):
        the corrupt row is removed so a later publisher can replace it — a
        corrupt first publication can never permanently poison a key — and a
        corrupt identity is never silently downgraded into a weaker claim
        that could match and reuse. Removal is compare-before-delete, so a
        replacement published between this reader's snapshot and the removal
        survives. Reads never touch ``last_accessed`` — access accounting is
        batched through the client ledger (§6), never per hit.
        """
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT layer_key, stage, created_at, last_accessed, size_bytes, payload_sha256, "
                    "origin_build_id, model_identity, meta, payload "
                    "FROM stage_layers WHERE layer_key = ?",
                    (layer_key,),
                ).fetchone()
                if row is None:
                    return ReadOutcome(row=None, reason=MISS_REASON_MISSING)
                try:
                    parsed = self._parse_row(row)
                except _CorruptRowError:
                    self._remove_corrupt_row(connection, row)
                    return ReadOutcome(row=None, reason=MISS_REASON_CORRUPT)
                return ReadOutcome(row=parsed, reason=None)
        except _StoreAbsentError:
            # A cold store has no layers: an ordinary miss, never a warned failure.
            return ReadOutcome(row=None, reason=MISS_REASON_MISSING)
        except (sqlite3.Error, ValueError) as exc:
            raise StageCacheError(
                f"stage cache read failed: {type(exc).__name__}"
            ) from exc

    @staticmethod
    def _parse_row(row: tuple) -> LayerRow:
        """Validate every declared field of a stored row; raise on corruption."""
        try:
            payload = bytes(row[9])
        except (TypeError, ValueError) as exc:
            raise _CorruptRowError("payload is not a byte string") from exc
        declared_digest = str(row[5])
        if hashlib.sha256(payload).hexdigest() != declared_digest:
            raise _CorruptRowError("payload does not match its declared digest")
        try:
            size_bytes = int(row[4])
        except (TypeError, ValueError) as exc:
            raise _CorruptRowError("declared size is not an integer") from exc
        if size_bytes != len(payload):
            raise _CorruptRowError("declared size does not match the payload length")
        try:
            meta = json.loads(str(row[8]))
        except (TypeError, ValueError) as exc:
            raise _CorruptRowError("metadata is not valid JSON") from exc
        if not isinstance(meta, dict):
            raise _CorruptRowError("metadata is not a JSON object")
        try:
            identity = ModelIdentity.from_json(str(row[7]))
        except (TypeError, ValueError) as exc:
            raise _CorruptRowError("model identity is malformed") from exc
        return LayerRow(
            layer_key=str(row[0]),
            stage=str(row[1]),
            created_at=str(row[2]),
            last_accessed=str(row[3]),
            size_bytes=size_bytes,
            payload_sha256=declared_digest,
            origin_build_id=str(row[6]) if row[6] else None,
            model_identity=identity,
            meta=meta,
            payload=payload,
        )

    @staticmethod
    def _remove_corrupt_row(
        connection: sqlite3.Connection, row: tuple
    ) -> None:
        """Delete the exact corrupt row this reader saw (compare-before-delete).

        An unconditional ``DELETE WHERE layer_key`` would race the
        replacement: retention could evict the corrupt row and a publisher
        could install a valid one between this reader's snapshot and the
        delete, and the unconditional delete would destroy the valid row —
        re-poisoning the key it exists to free. Comparing the corrupt row's
        full declared signature makes the delete a no-op against any
        replacement.
        """
        connection.execute(
            "DELETE FROM stage_layers WHERE layer_key = ? AND created_at = ? "
            "AND size_bytes = ? AND payload_sha256 = ? AND payload = ?",
            (row[0], row[2], row[4], row[5], row[9]),
        )
        connection.commit()

    def invalidate_observed(self, layer_key: str, *, payload: bytes, created_at: str) -> bool:
        """Delete the exact row a consumer observed after its install gate rejected it.

        Plan §4.5: a rejected installation is a miss — the row delivered an
        unusable answer. Left in place it would shadow every later valid
        publisher (``INSERT OR IGNORE`` keeps the first row), so the key would
        recompute forever and the store would carry content no consumer can
        install. Removal is compare-before-delete against the full declared
        signature the consumer observed (created_at, size, digest, payload),
        mirroring the corrupt-row discipline: a concurrent repair that already
        replaced the row survives untouched. Returns whether the observed row
        was deleted.
        """
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    "DELETE FROM stage_layers WHERE layer_key = ? AND created_at = ? "
                    "AND size_bytes = ? AND payload_sha256 = ? AND payload = ?",
                    (
                        layer_key,
                        created_at,
                        len(payload),
                        hashlib.sha256(payload).hexdigest(),
                        payload,
                    ),
                )
                deleted = cursor.rowcount > 0
                connection.commit()
            return deleted
        except _StoreAbsentError:
            # A cold store has no rows: nothing observed to invalidate.
            return False
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache invalidation failed: {type(exc).__name__}"
            ) from exc

    def listing(self) -> list[LayerListing]:
        """The payload-free view of every row (retention and storage reporting)."""
        try:
            with self._connect() as connection:
                return [
                    LayerListing(
                        layer_key=str(row[0]),
                        stage=str(row[1]),
                        created_at=str(row[2]),
                        last_accessed=str(row[3]),
                        size_bytes=int(row[4]),
                        payload_sha256=str(row[5]),
                        origin_build_id=str(row[6]) if row[6] else None,
                    )
                    for row in connection.execute(
                        "SELECT layer_key, stage, created_at, last_accessed, size_bytes, payload_sha256, "
                        "origin_build_id FROM stage_layers"
                    )
                ]
        except _StoreAbsentError:
            return []
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache listing failed: {type(exc).__name__}"
            ) from exc

    def delete(self, keys: list[str]) -> int:
        """Delete rows by key in batches; return how many rows actually went."""
        if not keys:
            return 0
        self._require_store_file()
        removed = 0
        try:
            with self._connect() as connection:
                for start in range(0, len(keys), DELETE_BATCH):
                    batch = keys[start : start + DELETE_BATCH]
                    placeholders = ",".join("?" for _ in batch)
                    with connection:
                        cursor = connection.execute(
                            f"DELETE FROM stage_layers WHERE layer_key IN ({placeholders})",  # noqa: S608 - fixed fragments; values bound
                            batch,
                        )
                    removed += cursor.rowcount
        except _StoreAbsentError:
            # The file was replaced or removed between the existence check and
            # the delete; a row that cannot exist cannot be removed.
            return 0
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache delete failed: {type(exc).__name__}"
            ) from exc
        return removed

    def clear(self) -> int:
        """Delete every row in batches and report the count (§6 manual clear).

        Snapshot isolation means a concurrent in-flight read completes on its
        consistent view; the count reported is what actually went.
        """
        if not self.database_path.exists():
            return 0
        removed = 0
        try:
            while True:
                with self._connect() as connection:
                    keys = [
                        str(row[0])
                        for row in connection.execute(
                            "SELECT layer_key FROM stage_layers LIMIT ?",
                            (DELETE_BATCH,),
                        )
                    ]
                if not keys:
                    return removed
                removed += self.delete(keys)
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache clear failed: {type(exc).__name__}"
            ) from exc

    def stats(self) -> dict[str, Any]:
        """Row count and payload bytes — the storage-visibility surface (§6)."""
        if not self.database_path.exists():
            return {"count": 0, "bytes": 0}
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM stage_layers"
                ).fetchone()
            return {"count": int(row[0]), "bytes": int(row[1])}
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache stats failed: {type(exc).__name__}"
            ) from exc

    def record_access(
        self,
        build_id: str,
        layer_key: str,
        *,
        accessed_at: str | None = None,
        row_created_at: str | None = None,
    ) -> None:
        """Note one access in the in-memory ledger. No store write happens here (§6).

        ``row_created_at`` scopes the access to the observed row: the ledger
        records which publication the consultation saw, so a flush cannot
        attribute the access to a different row that replaced it in the
        meantime (external review F5).
        """
        with self._lock:
            self._access_ledger.setdefault(build_id, {})[layer_key] = (
                accessed_at or iso_now(), row_created_at
            )

    def flush_access(self, build_id: str) -> int:
        """Persist the build's ledger in one transaction and clear it.

        A flush whose target row was concurrently evicted is a silent 0-row
        no-op: the access is lost, so the row may be evicted despite recent
        access. A row-scoped access whose row was replaced (its creation time
        moved) is a 0-row no-op for the same reason — the replacement is a
        different publication and must not absorb an access it never saw.
        Both are the accepted consequence of approximate LRU, not a
        correctness issue (§6).
        """
        with self._lock:
            pending = self._access_ledger.pop(build_id, {})
        if not pending:
            return 0
        if not self.database_path.exists():
            return 0
        updated = 0
        try:
            with self._connect() as connection:
                with connection:
                    for layer_key, (accessed_at, row_created_at) in pending.items():
                        if row_created_at:
                            cursor = connection.execute(
                                "UPDATE stage_layers SET last_accessed = ? "
                                "WHERE layer_key = ? AND created_at = ?",
                                (accessed_at, layer_key, row_created_at),
                            )
                        else:
                            cursor = connection.execute(
                                "UPDATE stage_layers SET last_accessed = ? WHERE layer_key = ?",
                                (accessed_at, layer_key),
                            )
                        updated += cursor.rowcount
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache access flush failed: {type(exc).__name__}"
            ) from exc
        return updated

    def reset(self) -> None:
        """Drop in-memory state after an external tree replacement (§4.8).

        Connections are per-operation, so there are no handles to close; the
        access ledger is the disposable state that could otherwise describe a
        store that no longer exists.
        """
        with self._lock:
            self._access_ledger.clear()


_STORES: dict[Path, StageCacheStore] = {}
_REGISTRY_LOCK = threading.Lock()


def get_stage_store(root: Path) -> StageCacheStore:
    """The process-wide store for one corpus tree (lazy; nothing is created yet)."""
    resolved = Path(root).expanduser().resolve()
    with _REGISTRY_LOCK:
        store = _STORES.get(resolved)
        if store is None:
            store = StageCacheStore(resolved)
            _STORES[resolved] = store
        return store


def invalidate_stage_cache_state() -> None:
    """Reset every registered store's in-memory state after a bulk replacement.

    Called from the manager's write-state invalidation hook (administrative
    restore and destructive reset replace the corpus tree under the live
    process); clearing only ever forces recomputation, never loses scholarship.
    """
    with _REGISTRY_LOCK:
        stores = list(_STORES.values())
    for store in stores:
        store.reset()


@dataclass
class _StageCounters:
    hits: int = 0
    misses: int = 0
    bypassed: int = 0
    published: int = 0
    publication_skipped: int = 0
    invalidations: dict[str, int] = field(default_factory=dict)
    key_digests: list[str] = field(default_factory=list)
    origins: list[dict[str, str]] = field(default_factory=list)
    identity_strengths: dict[str, int] = field(default_factory=dict)


@dataclass
class _FailureWarningState:
    """One (stage, failure class) aggregate for the bounded warning channel.

    ``count`` is the exact failure total; ``samples`` are at most
    FAILURE_WARNING_SAMPLES representative key digests (never raw keys).
    """

    count: int = 0
    samples: list[str] = field(default_factory=list)


class StageCacheClient:
    """The per-build view of the store that stage runners will consult.

    The client owns the discipline the store must not assume: a scratch build
    bypasses reads for its lifetime while still publishing its validated
    results (§4.11, decision 2); every operational failure degrades to a miss
    with a visible warning and never raises into the build (§4.8); access
    accounting is batched, never per hit (§6). Counters accumulate for the
    build summary's bounded ``stage_cache`` block (§4.9); the block lives in
    build.json operational state and never enters Records or publications
    (PUB-ID-004).
    """

    def __init__(
        self,
        store: StageCacheStore,
        *,
        build_id: str,
        policy: str = POLICY_REUSE,
        warn: Callable[[str], None] | None = None,
    ) -> None:
        if policy not in {POLICY_REUSE, POLICY_SCRATCH}:
            raise ValueError(f"Unknown stage cache policy: {policy}")
        self._store = store
        self._build_id = build_id
        self._policy = policy
        self._warn = warn
        self._lock = threading.Lock()
        self._stages: dict[str, _StageCounters] = {}
        # (stage, failure class) -> aggregate for the bounded warning channel
        # (§4.8 + plan §7 W1): consult-path failures aggregate so a persistent
        # store failure cannot emit one unique warning — and trigger one
        # build.json rewrite — per consultation.
        self._failure_warnings: dict[tuple[str, str], _FailureWarningState] = {}

    @property
    def build_id(self) -> str:
        return self._build_id

    @property
    def policy(self) -> str:
        return self._policy

    def _counters(self, stage: str) -> _StageCounters:
        with self._lock:
            return self._stages.setdefault(stage, _StageCounters())

    def _warn_bounded(self, message: str) -> None:
        if self._warn is None:
            return
        try:
            self._warn(message)
        except Exception as exc:  # noqa: BLE001 - a broken warning sink must not fail the build (§4.8)
            logger.warning("Stage cache warning sink failed: %s", type(exc).__name__)

    def _warn_failure(
        self,
        stage: str,
        failure_class: str,
        detail: str,
        key_digest: str | None = None,
    ) -> None:
        """Aggregate one operational failure into the bounded warning channel.

        The first failure of a (stage, failure class) pair warns immediately,
        so a genuine failure is visible the moment it happens; afterwards an
        updated aggregate re-emits every FAILURE_WARNING_INTERVAL failures,
        carrying the exact running total and at most FAILURE_WARNING_SAMPLES
        representative key digests. The caller must hold no lock: state
        mutates under the client lock and the sink is called outside it.
        """
        with self._lock:
            state = self._failure_warnings.setdefault(
                (stage, failure_class), _FailureWarningState()
            )
            state.count += 1
            if key_digest is not None and len(state.samples) < FAILURE_WARNING_SAMPLES:
                sample = key_digest[:12]
                if sample not in state.samples:
                    state.samples.append(sample)
            due = state.count == 1 or state.count % FAILURE_WARNING_INTERVAL == 0
            if not due:
                return
            message = f"stage cache {stage} {failure_class}: {state.count} total"
            if state.samples:
                message += f" (representative keys: {', '.join(state.samples)})"
            message += f"; latest: {detail}"
        self._warn_bounded(message)

    def consult(
        self,
        stage: str,
        layer_key: str,
        *,
        current_identity: ModelIdentity | None = None,
    ) -> ConsultResult:
        """One layer consultation: a validated-instance hit, or a visible miss.

        A scratch build bypasses the read entirely (decision 2) — the bypass is
        counted separately from misses so the ledger never presents a policy
        choice as a cache failure. A layer key is stage-scoped (§4.1): a row
        published under a different stage is a caller contract violation, a
        visible validation miss that leaves the other stage's entry intact. A
        digest mismatch against the current build identity is a guaranteed
        miss (§4.4 rule 3); any other operational failure degrades to a miss
        with a bounded, aggregated warning (§4.8, plan §7 W1).
        """
        counters = self._counters(stage)
        key_digest = hashlib.sha256(layer_key.encode("utf-8")).hexdigest()
        if self._policy == POLICY_SCRATCH:
            with self._lock:
                counters.bypassed += 1
            return ConsultResult(
                hit=False, reason=BYPASS_REASON_SCRATCH, key_digest=key_digest
            )
        try:
            outcome = self._store.read(layer_key)
        except Exception as exc:  # noqa: BLE001 - §4.2: the catch is broad; any failure is a warned miss, never a build failure
            with self._lock:
                counters.misses += 1
                counters.invalidations[MISS_REASON_CACHE_ERROR] = (
                    counters.invalidations.get(MISS_REASON_CACHE_ERROR, 0) + 1
                )
            # Aggregated, not per-key: a persistent failure warns once per
            # class and re-emits on a bounded cadence, never one unique
            # message (and one build.json rewrite) per consultation (§7 W1).
            self._warn_failure(stage, type(exc).__name__, str(exc), key_digest)
            return ConsultResult(
                hit=False, reason=MISS_REASON_CACHE_ERROR, key_digest=key_digest
            )
        if outcome.reason is not None or outcome.row is None:
            reason = outcome.reason or MISS_REASON_MISSING
            with self._lock:
                counters.misses += 1
                counters.invalidations[reason] = (
                    counters.invalidations.get(reason, 0) + 1
                )
                self._remember_key(counters, key_digest)
            return ConsultResult(hit=False, reason=reason, key_digest=key_digest)
        row = outcome.row
        if row.stage != stage:
            # A layer key is stage-scoped (§4.1): the same key consulted under
            # another stage is a caller contract violation, never a hit. The
            # other stage's entry stays intact; the consultation degrades to
            # a visible validation miss carrying no provenance from the layer.
            with self._lock:
                counters.misses += 1
                counters.invalidations[MISS_REASON_STAGE_MISMATCH] = (
                    counters.invalidations.get(MISS_REASON_STAGE_MISMATCH, 0) + 1
                )
                self._remember_key(counters, key_digest)
            self._warn_failure(
                stage,
                MISS_REASON_STAGE_MISMATCH,
                f"consulted a layer published under stage {row.stage}; "
                "the layer was not used and remains intact",
                key_digest,
            )
            return ConsultResult(
                hit=False, reason=MISS_REASON_STAGE_MISMATCH, key_digest=key_digest
            )
        strength = evaluate_identity_strength(row.model_identity, current_identity)
        if strength == IDENTITY_MISMATCH:
            with self._lock:
                counters.misses += 1
                counters.invalidations[MISS_REASON_MODEL_IDENTITY] = (
                    counters.invalidations.get(MISS_REASON_MODEL_IDENTITY, 0) + 1
                )
                self._remember_key(counters, key_digest)
            return ConsultResult(
                hit=False, reason=MISS_REASON_MODEL_IDENTITY, key_digest=key_digest
            )
        # The access is scoped to the observed row (its creation time), so a
        # replacement row cannot absorb it at flush (external review F5). The
        # origin is NOT recorded here: a consulted hit whose payload the
        # install gate rejects was never reused, and the origin list must
        # disclose builds whose layers the build actually used. Acceptance
        # recording rides ``record_install_acceptance`` at each consult site.
        self._store.record_access(self._build_id, layer_key, row_created_at=row.created_at)
        with self._lock:
            counters.hits += 1
            counters.identity_strengths[strength] = (
                counters.identity_strengths.get(strength, 0) + 1
            )
            self._remember_key(counters, key_digest)
        return ConsultResult(
            hit=True,
            payload=row.payload,
            origin_build_id=row.origin_build_id,
            published_at=row.created_at,
            model_identity=row.model_identity,
            meta=row.meta,
            key_digest=key_digest,
            identity_strength=strength,
        )

    def record_install_rejection(self, stage: str, layer_key: str, consulted: ConsultResult) -> None:
        """Reclassify a consulted hit whose install gate rejected the payload.

        Plan §4.5: a rejected installation is a miss — the layer delivered an
        unusable answer. The consultation's optimistic hit is reclassified
        into a miss carrying the install-gate invalidation reason, so the
        stage's reported counts match what the build actually reused. The
        observed row is invalidated (compare-before-delete, §4.6) so a later
        valid publisher can replace it; an invalidation failure degrades to
        the bounded operational warning channel and never masks the
        rejection. Callers keep their own per-event warning; this method adds
        none beyond that.
        """
        if not consulted.hit:
            return
        counters = self._counters(stage)
        with self._lock:
            counters.hits = max(0, counters.hits - 1)
            counters.misses += 1
            counters.invalidations[MISS_REASON_INSTALL_REJECTED] = (
                counters.invalidations.get(MISS_REASON_INSTALL_REJECTED, 0) + 1
            )
            strength = consulted.identity_strength
            if strength:
                counters.identity_strengths[strength] = max(
                    0, counters.identity_strengths.get(strength, 0) - 1
                )
        if consulted.payload is None or not consulted.published_at:
            # Defensive: a hit always carries both; nothing observed to invalidate.
            return
        try:
            self._store.invalidate_observed(
                layer_key, payload=consulted.payload, created_at=consulted.published_at
            )
        except StageCacheError as exc:
            self._warn_failure(stage, "invalidation", str(exc), consulted.key_digest)

    def record_install_acceptance(self, stage: str, consulted: ConsultResult) -> None:
        """Record a consulted hit whose payload passed the install gate.

        The origin ledger discloses the builds whose layers this build
        actually used, so the origin is recorded at acceptance — not at
        consultation, where the payload's fate is still unknown (external
        review F5). A miss, or a hit with no origin, records nothing; this
        never raises and never changes the hit/miss counts (they were
        decided at consultation and at rejection).
        """
        if not consulted.hit or not consulted.origin_build_id or not consulted.published_at:
            return
        counters = self._counters(stage)
        with self._lock:
            self._remember_origin(
                counters, consulted.origin_build_id, consulted.published_at
            )

    def publish(self, stage: str, entries: list[PublishEntry]) -> list[PublishResult]:
        """Publish one stage pass's validated results (first-valid-publisher-wins).

        Failures, unavailable results, and partial results are never published
        — the publishing stage's discipline (§4.5). An operational failure
        degrades to a visible warning with an empty result list; a losing
        publication (an existing layer was retained) is reported per entry so
        the ledger can say so (§4.11), and is not an error.
        """
        counters = self._counters(stage)
        if not entries:
            return []
        # A client always publishes as its own build; an explicit origin is
        # honored, the default is this build's identity.
        stamped = [
            entry
            if entry.origin_build_id
            else replace(entry, origin_build_id=self._build_id)
            for entry in entries
        ]
        try:
            results = self._store.publish_batch(stamped)
        except Exception as exc:  # noqa: BLE001 - §4.2: publication failures degrade to a visible skip, never a build failure
            with self._lock:
                counters.publication_skipped += len(entries)
            self._warn_bounded(f"stage cache {stage} publication skipped: {exc}")
            return []
        with self._lock:
            counters.published += sum(1 for result in results if result.published)
            counters.publication_skipped += sum(
                1 for result in results if not result.published
            )
            # Account from the STAMPED entries: a default-stamped publication
            # belongs to this build's identity even though the caller passed
            # no origin, and the result's effective publication time keeps
            # the origin deduplicated across the publish and consult paths.
            for stamped_entry, result in zip(stamped, results, strict=True):
                self._remember_key(
                    counters,
                    hashlib.sha256(stamped_entry.layer_key.encode("utf-8")).hexdigest(),
                )
                origin = (
                    stamped_entry.origin_build_id
                    if result.published
                    else result.retained_origin_build_id
                )
                if origin:
                    self._remember_origin(
                        counters, origin, result.published_at or iso_now()
                    )
        return results

    def record_access(self, layer_key: str) -> None:
        """Note an access for the batched ledger (no store write; §6)."""
        self._store.record_access(self._build_id, layer_key)

    def flush_access(self) -> int:
        """Flush this build's access ledger (call at stage boundaries and build end)."""
        try:
            return self._store.flush_access(self._build_id)
        except Exception as exc:  # noqa: BLE001 - a lost access flush costs LRU order, never the build (§6)
            self._warn_bounded(f"stage cache access flush skipped: {exc}")
            return 0

    def summary(self) -> dict[str, Any]:
        """The bounded per-stage visibility block for the build summary (§4.9).

        These are operational fields: they belong to build.json and never to
        Records or publication payloads (PUB-ID-004). Key digests and origins
        are capped so a long build cannot grow the summary without bound.
        ``failure_warnings`` is the terminal summary of the bounded warning
        channel: exact per-class failure totals with bounded representative
        key digests, so aggregating warnings never hides how often a class
        failed.
        """
        with self._lock:
            failure_warnings = {
                stage: [
                    {
                        "failure_class": failure_class,
                        "count": state.count,
                        "representative_keys": list(state.samples),
                    }
                    for (stage_key, failure_class), state in sorted(
                        self._failure_warnings.items()
                    )
                    if stage_key == stage
                ]
                for stage in self._stages
            }
            stages = {
                stage: {
                    "hits": counters.hits,
                    "misses": counters.misses,
                    "bypassed": counters.bypassed,
                    "published": counters.published,
                    "publication_skipped": counters.publication_skipped,
                    "invalidation_reasons": dict(counters.invalidations),
                    "layer_key_digests": list(counters.key_digests),
                    "origins": [dict(origin) for origin in counters.origins],
                    "identity_strengths": dict(counters.identity_strengths),
                    "failure_warnings": failure_warnings[stage],
                }
                for stage, counters in sorted(self._stages.items())
            }
        return {"policy": self._policy, "stages": stages}

    @staticmethod
    def _remember_key(counters: _StageCounters, key_digest: str) -> None:
        if key_digest not in counters.key_digests:
            counters.key_digests.append(key_digest)
            if len(counters.key_digests) > MAX_REPORTED_KEYS:
                del counters.key_digests[
                    : len(counters.key_digests) - MAX_REPORTED_KEYS
                ]

    @staticmethod
    def _remember_origin(
        counters: _StageCounters, origin_build_id: str, published_at: str
    ) -> None:
        entry = {"build_id": origin_build_id, "published_at": published_at}
        if entry not in counters.origins:
            counters.origins.append(entry)
            if len(counters.origins) > MAX_REPORTED_ORIGINS:
                del counters.origins[: len(counters.origins) - MAX_REPORTED_ORIGINS]
