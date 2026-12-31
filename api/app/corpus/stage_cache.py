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
  verifies the payload digest; a corrupt row is a safe miss and is deleted on
  sight so a later publisher can replace it.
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
from collections.abc import Callable, Iterator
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
BYPASS_REASON_SCRATCH = "scratch_policy"

POLICY_REUSE = "reuse"
POLICY_SCRATCH = "scratch"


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
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            # A row whose identity cannot be parsed carries no verifiable
            # identity; the strongest honest statement is a bare tag claim.
            return cls(strength=IDENTITY_TAG, value="")
        if not isinstance(parsed, dict):
            return cls(strength=IDENTITY_TAG, value="")
        strength = str(parsed.get("strength") or IDENTITY_TAG)
        if strength not in {IDENTITY_DIGEST, IDENTITY_LABEL, IDENTITY_TAG}:
            strength = IDENTITY_TAG
        digest = parsed.get("digest")
        return cls(
            strength=strength,
            value=str(parsed.get("value") or ""),
            digest=str(digest) if digest else None,
        )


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
    """What happened to one publication attempt (first-valid-publisher-wins, §4.11)."""

    layer_key: str
    published: bool
    retained_origin_build_id: str | None = None
    retained_created_at: str | None = None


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


class StageCacheError(RuntimeError):
    """An operational cache failure. Callers degrade to a miss; builds never fail on it."""


class _StoreAbsentError(StageCacheError):
    """The store file does not exist yet. A cold cache is a normal miss, not a failure."""


class _ForeignFormatStoreError(StageCacheError):
    """The store file carries a format version this code must not reinterpret (§4.12)."""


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
        self._access_ledger: dict[str, dict[str, str]] = {}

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
        # initialization boundary, mirroring the record store.
        connection.execute("PRAGMA journal_mode=WAL")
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
                                PublishResult(layer_key=entry.layer_key, published=True)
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
                                )
                            )
        except sqlite3.Error as exc:
            raise StageCacheError(
                f"stage cache publication failed: {type(exc).__name__}"
            ) from exc
        return results

    def read(self, layer_key: str) -> ReadOutcome:
        """Fetch one layer, verifying its payload digest (§4.2 integrity).

        A digest mismatch is a safe miss: the row is deleted on sight so a later
        publisher can replace it, and a corrupt first publication can never
        poison a key. Reads never touch ``last_accessed`` — access accounting is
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
                payload = bytes(row[9])
                if hashlib.sha256(payload).hexdigest() != str(row[5]):
                    connection.execute(
                        "DELETE FROM stage_layers WHERE layer_key = ?", (layer_key,)
                    )
                    connection.commit()
                    return ReadOutcome(row=None, reason=MISS_REASON_CORRUPT)
                return ReadOutcome(
                    row=LayerRow(
                        layer_key=str(row[0]),
                        stage=str(row[1]),
                        created_at=str(row[2]),
                        last_accessed=str(row[3]),
                        size_bytes=int(row[4]),
                        payload_sha256=str(row[5]),
                        origin_build_id=str(row[6]) if row[6] else None,
                        model_identity=ModelIdentity.from_json(str(row[7])),
                        meta=json.loads(str(row[8])),
                        payload=payload,
                    ),
                    reason=None,
                )
        except _StoreAbsentError:
            # A cold store has no layers: an ordinary miss, never a warned failure.
            return ReadOutcome(row=None, reason=MISS_REASON_MISSING)
        except (sqlite3.Error, ValueError) as exc:
            raise StageCacheError(
                f"stage cache read failed: {type(exc).__name__}"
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
        self, build_id: str, layer_key: str, *, accessed_at: str | None = None
    ) -> None:
        """Note one access in the in-memory ledger. No store write happens here (§6)."""
        with self._lock:
            self._access_ledger.setdefault(build_id, {})[layer_key] = (
                accessed_at or iso_now()
            )

    def flush_access(self, build_id: str) -> int:
        """Persist the build's ledger in one transaction and clear it.

        A flush whose target row was concurrently evicted is a silent 0-row
        no-op: the access is lost, so the row may be evicted despite recent
        access. That is the accepted consequence of approximate LRU, not a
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
                    for layer_key, accessed_at in pending.items():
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
        choice as a cache failure. A digest mismatch against the current build
        identity is a guaranteed miss (§4.4 rule 3); any other operational
        failure degrades to a miss with a warning (§4.8).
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
            self._warn_bounded(
                f"stage cache {stage} lookup failed ({key_digest[:12]}): {exc}"
            )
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
        self._store.record_access(self._build_id, layer_key)
        with self._lock:
            counters.hits += 1
            counters.identity_strengths[strength] = (
                counters.identity_strengths.get(strength, 0) + 1
            )
            self._remember_key(counters, key_digest)
            if row.origin_build_id:
                self._remember_origin(counters, row.origin_build_id, row.created_at)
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
            for entry, result in zip(entries, results, strict=True):
                self._remember_key(
                    counters,
                    hashlib.sha256(entry.layer_key.encode("utf-8")).hexdigest(),
                )
                origin = (
                    entry.origin_build_id
                    if result.published
                    else result.retained_origin_build_id
                )
                if origin:
                    self._remember_origin(
                        counters, origin, result.retained_created_at or iso_now()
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
        """
        with self._lock:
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
