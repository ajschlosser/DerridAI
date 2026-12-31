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

"""Cache-independence and negative-scenario conformance (plan §11, §12).

Why: §12 requires a dedicated acceptance test establishing that scholarly
correctness never depends on the continued existence of the computational
cache, plus the negative scenarios that must behave safely and never silently.
This file adapts both to the infrastructure level: no stage consults the cache
yet, so layers are published and consulted synthetically through the client,
and these tests become load-bearing as the stage wiring (increments I6-I8)
lands. What is stage-level — the install gate's validation, the revision
checks, the human-authority merge — is named here as a pin on the client and
ledger surface, not re-implemented.
How: builds on temporary corpus trees driving the real repository and manager
where the step needs them (publish, export, discard); store-level promises are
driven directly over the public store API.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import types
import zipfile
from pathlib import Path

import pytest

try:
    import chromadb  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.corpus import stage_cache as sc

pytestmark = pytest.mark.usefixtures("isolated_metadata_projection")


def _entry(key: str, *, payload: bytes = b'{"decision": "keep"}', origin: str | None = None):
    return sc.PublishEntry(
        layer_key=key,
        stage="boundary",
        model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value="model-x"),
        meta={"contract_version": "boundary-v1"},
        payload=payload,
        origin_build_id=origin,
    )


def _publishable_build(repo, asset_id: str = "pdf-test") -> str:
    """A ready build with two accepted complete records (the acceptance-file idiom)."""
    from app.corpus import corpus_builder as cb

    asset = {
        "asset_id": asset_id, "sha256": "source-sha", "filename": "test.pdf",
        "page_count": 1, "block_count": 2, "ocr_pages": 0, "warnings": [],
        "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path(asset_id), asset)
    repo.asset_blocks_path(asset_id).write_text(
        "".join(
            json.dumps({
                "block_id": block_id, "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
                "text": text, "extraction_method": "native", "confidence": 1.0,
            }) + "\n"
            for block_id, text in (("b1", "Record text"), ("b2", "Second record text"))
        ),
        encoding="utf-8",
    )
    build = repo.create_build({
        "asset_id": asset_id, "source_sha256": "source-sha", "source_filename": "test.pdf",
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 8, "app_version": "0.60.0",
        "document_prompt_version": cb.DOCUMENT_PROMPT_VERSION,
        "segmentation_prompt_version": cb.SEGMENTATION_PROMPT_VERSION,
        "metadata_prompt_version": cb.METADATA_PROMPT_VERSION,
        "provider": "ollama", "model": "profile-model",
        "request": {"provider_profile_id": "primary", "record_sizing": {"preferred_record_chars": 1750}},
        "manifest": {"title": "Test Book", "document_author": "Test Author"},
        "validation": {"valid": True},
    })
    bid = build["build_id"]
    review_fields = {
        "region_type": {"status": "human_confirmed"},
        "primary_text": {"status": "human_confirmed"},
        "discourse_role": {"status": "human_confirmed"},
    }
    repo.save_records(bid, [
        {
            "record_id": record_id, "record_revision": 1, "text": text, "text_length": len(text),
            "source_asset_id": asset_id, "source_block_ids": [block_id],
            "source_spans": [{"block_id": block_id, "page": 1}],
            "accepted": True, "review_disposition": "accepted", "needs_review": False,
            "region_type": "main_text", "primary_text": True, "discourse_role": "assertion",
            "metadata_complete": True, "metadata_incomplete_fields": [],
            "metadata_field_status": dict(review_fields),
        }
        for record_id, block_id, text in (
            ("r1", "b1", "Record text"), ("r2", "b2", "Second record text"),
        )
    ])
    build = repo.get_build(bid)
    build.update({
        "record_count": 2, "accepted_count": 2, "rejected_count": 0, "needs_review_count": 0,
        "validation": {"valid": True}, "status": "ready", "stage": "ready", "progress": 0.98,
    })
    repo.save_build(build)
    return bid


def test_cache_independence_scholarship_never_depends_on_the_store(tmp_path):
    """§12 (adapted to the infrastructure level): correctness never depends on the cache.

    The plan's eleven steps, adapted because no stage consults the cache yet:

    1-2. Build A completes its computation and publishes layers; build B (reuse
         policy) consults them and records the per-entry disclosures.
    3.   Human review state lands on build B.
    4.   The entire stage-cache store is removed (disposable by design).
    5.   Build A's workspace is discarded; build B is untouched — B's own
         provenance resolves through B (the semantic-map clarification: the
         discard degrades only A's published map, a pre-existing condition the
         plan acknowledges in §4.10; the infrastructure-level pin is that B's
         workspace and records do not move).
    6-7. The restart analogue: in-process cache state is invalidated and the
         build is reopened from disk.
    8.   B's scholarly state and its per-entry reuse disclosures survive the
         deletion (the ledger is build state, not cache state).
    9.   Review continues: a record edit commits without the store.
    10.  B validates and publishes without the store.
    11.  B exports without the store; the export carries the scholarly values.
    """
    from app.corpus import corpus_builder as cb

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        # Steps 1-2: build A publishes layers; build B consults and discloses.
        build_a = repo.create_build({"asset_id": "asset-a", "source_sha256": "sha-a"})
        bid_a = build_a["build_id"]
        client_a = sc.StageCacheClient(sc.get_stage_store(repo.root), build_id=bid_a)
        client_a.publish(
            "boundary",
            [_entry(f"boundary:{i}", origin=bid_a) for i in range(3)],
        )
        bid_b = _publishable_build(repo)
        client_b = sc.StageCacheClient(sc.get_stage_store(repo.root), build_id=bid_b)
        disclosures = {}
        for i in range(3):
            hit = client_b.consult("boundary", f"boundary:{i}")
            assert hit.hit, "build B must reuse build A's layers"
            disclosures[f"boundary:{i}"] = sc.reuse_disclosure(hit)
        assert all(
            entry["reuse_origin_build_id"] == bid_a for entry in disclosures.values()
        )

        # Step 3: human review state on build B — acceptance is the fixture's;
        # the reuse disclosure and a reviewer marker land in B's own records.
        def review(rows: list[dict]) -> None:
            rows[0]["metadata_execution_ledger"] = {
                "boundary": {"state": "complete", **disclosures["boundary:0"]}
            }
            rows[0]["reviewer_note"] = "confirmed during build B's own review"

        repo.reconcile_records(bid_b, review)

        # Step 4: remove the entire store (SQLite file and any sidecars).
        for suffix in ("", "-wal", "-shm"):
            Path(str(sc.get_stage_store(repo.root).database_path) + suffix).unlink(
                missing_ok=True
            )

        # Step 5: discard build A's workspace; build B does not move.
        b_build_before = repo.get_build(bid_b)
        b_records_before = repo.load_records(bid_b)
        # discard_build refuses a queued/running build; A's computation is done.
        finished_a = repo.get_build(bid_a)
        finished_a["status"] = "awaiting_review"
        repo.save_build(finished_a)
        manager.discard_build(bid_a)
        assert not (repo.root / "builds" / bid_a).exists()  # A's workspace is gone
        assert repo.get_build(bid_b) == b_build_before  # B did not move
        assert repo.load_records(bid_b) == b_records_before

        # Steps 6-7: the restart analogue — in-process cache state invalidated,
        # build B reopened from disk.
        sc.invalidate_stage_cache_state()
        reopened = repo.get_build(bid_b)
        assert reopened["build_id"] == bid_b

        # Step 8: scholarly state and per-entry disclosures survive the deletion.
        stored = {row["record_id"]: row for row in repo.load_records(bid_b)}
        entry = stored["r1"]["metadata_execution_ledger"]["boundary"]
        assert entry["reuse_origin_build_id"] == bid_a
        assert entry["reuse_identity_strength"] == sc.IDENTITY_STRENGTH_TAG_ONLY
        assert entry["reuse_published_at"]
        assert stored["r1"]["reviewer_note"] == "confirmed during build B's own review"
        assert stored["r1"]["accepted"] is True
        assert stored["r1"]["metadata_field_status"]["discourse_role"]["status"] == "human_confirmed"

        # Step 9: review continues without the store — a record edit commits.
        def edit(rows: list[dict]) -> None:
            rows[1]["text"] = rows[1]["text"] + " (edited after cache deletion)"
            rows[1]["text_length"] = len(rows[1]["text"])

        repo.reconcile_records(bid_b, edit)
        edited = next(row for row in repo.load_records(bid_b) if row["record_id"] == "r2")
        assert edited["text"].endswith("(edited after cache deletion)")

        # Step 10: validate and publish build B without the store.
        publication = manager.publish(bid_b)
        assert publication["publication_id"]

        # Step 11: export build B without the store; scholarly values travel.
        export = manager.create_unfinished_export(bid_b)
        with zipfile.ZipFile(export["path"]) as archive:
            rows = [
                json.loads(line)
                for line in archive.read("records.jsonl").decode("utf-8").splitlines()
            ]
        assert len(rows) == 2
        r2 = next(row for row in rows if row.get("record_id") == "r2")
        assert r2["text"].endswith("(edited after cache deletion)")
        assert r2["accepted"] is True
    finally:
        manager._executor.shutdown(wait=True)


def test_an_interrupted_publication_leaves_no_row_and_the_next_publisher_wins(tmp_path):
    """§11/§12 row: interrupted cache publication — the transaction is absent or
    complete, no partial row survives, and the next publisher can win."""
    store = sc.StageCacheStore(tmp_path / "corpus")
    # A batch whose second entry fails inside the transaction (an identity value
    # that cannot serialize): the first entry's row must not survive the rollback.
    broken = sc.PublishEntry(
        layer_key="k2",
        stage="boundary",
        model_identity=sc.ModelIdentity(strength=sc.IDENTITY_TAG, value=object()),
        meta={},
        payload=b"x",
    )
    with pytest.raises(TypeError):
        store.publish_batch([_entry("k1"), broken])
    assert store.read("k1").row is None  # absent, not partial
    # The next publisher wins: the same keys publish cleanly afterwards.
    results = store.publish_batch([_entry("k1"), _entry("k2")])
    assert [result.published for result in results] == [True, True]
    assert store.read("k1").row is not None
    assert store.read("k2").row is not None


def test_a_missing_payload_with_surviving_metadata_is_a_safe_miss(tmp_path):
    """§11/§12 row: missing payload with surviving metadata — metadata alone
    never installs; the digest check fails and the row is removed on sight.

    The schema keeps the payload column NOT NULL, so the infrastructure-level
    instantiation of the row is a payload replaced with empty bytes while the
    metadata rows survive; the read must treat it exactly as corruption.
    """
    store = sc.StageCacheStore(tmp_path / "corpus")
    store.publish_batch([_entry("k1")])
    connection = sqlite3.connect(store.database_path)
    try:
        connection.execute("UPDATE stage_layers SET payload = ? WHERE layer_key = ?", (b"", "k1"))
        connection.commit()
    finally:
        connection.close()
    outcome = store.read("k1")
    assert outcome.row is None
    assert outcome.reason == sc.MISS_REASON_CORRUPT
    # Removed on sight: the key is not poisoned, and a later publisher replaces it.
    assert store.read("k1").reason == sc.MISS_REASON_MISSING
    store.publish_batch([_entry("k1", payload=b'{"decision": "replace"}')])
    assert store.read("k1").row is not None


def test_concurrent_clearing_completes_reads_and_reports_the_count(tmp_path):
    """§11/§12 row: concurrent cache clearing — snapshot isolation: in-flight
    reads complete on a consistent view; the clear reports what went."""
    store = sc.StageCacheStore(tmp_path / "corpus")
    store.publish_batch([_entry(f"k{i}") for i in range(120)])
    assert store.read("k0").row is not None  # the pre-clear view

    errors: list[BaseException] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                store.read("k0")  # a hit or a miss: either is a completed consistent view
            except BaseException as exc:  # noqa: BLE001 - the test asserts none escape
                errors.append(exc)
                return

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        removed = store.clear()
    finally:
        stop.set()
        thread.join(timeout=10)
    assert errors == []
    assert not thread.is_alive()
    assert removed == 120
    assert store.stats() == {"count": 0, "bytes": 0}
    # A publisher racing the clear re-creates its row (§6).
    store.publish_batch([_entry("k0")])
    assert store.read("k0").row is not None


def test_the_client_surface_carries_no_confirmation_or_authority_channel(tmp_path):
    """§11/§12 row + CORE-ID-016 pin at the client/ledger level: a proposal
    human-confirmed in build A installs into build B as machine data only.

    The client and its disclosure surface carry no confirmation, authority, or
    assertion-identity channel: whatever authority build B's values acquire,
    they acquire through B's own writers under B's authority policy. The full
    install-gate rule 5 (§4.6) lands with the stage wiring; this pins the
    surface the wiring builds on.
    """
    store = sc.StageCacheStore(tmp_path / "corpus")
    client_a = sc.StageCacheClient(store, build_id="build-a")
    confirmed_payload = json.dumps(
        {
            "proposal": "a reading",
            "confirmed_by": "reviewer-A",
            "assertion_id": "assertion-A-1",
        }
    ).encode()
    client_a.publish("boundary", [_entry("k1", payload=confirmed_payload, origin="build-a")])

    client_b = sc.StageCacheClient(store, build_id="build-b")
    hit = client_b.consult("boundary", "k1")
    assert hit.hit
    disclosure = sc.reuse_disclosure(hit)
    # The disclosure carries origin, strength, and publication timestamp only —
    # never confirmation, authority, or assertion identity.
    assert set(disclosure) == {
        "reuse_origin_build_id",
        "reuse_identity_strength",
        "reuse_published_at",
    }
    # The client's result surface has no confirmation channel either: adding one
    # would require a deliberate field on the dataclass.
    surface = set(hit.__dataclass_fields__)
    assert not surface & {
        "confirmed_by",
        "authority",
        "assertion_id",
        "review_disposition",
        "accepted",
    }
    # The payload passes through as machine data: build B's writers decide what
    # authority, if any, it may carry into B's scholarly state.
    assert json.loads(hit.payload or b"{}")["proposal"] == "a reading"


def test_a_client_on_one_corpus_tree_never_sees_another_trees_layers(tmp_path):
    """§4.10 authorization/isolation pin (unit level): the cache is scoped to
    its corpus tree. A build on tree B never sees tree A's layers — the cache
    adds no access the build's own corpus tree does not already grant. The
    executable cross-user isolation test is the §4.10 revisit trigger.
    """
    store_a = sc.get_stage_store(tmp_path / "tree-a")
    store_a.publish_batch([_entry("k1")])
    store_b = sc.get_stage_store(tmp_path / "tree-b")
    assert store_a.database_path != store_b.database_path
    client_b = sc.StageCacheClient(store_b, build_id="build-b")
    assert client_b.consult("boundary", "k1").reason == sc.MISS_REASON_MISSING
    # The registry keys stores by tree: the same root returns the same store.
    assert sc.get_stage_store(tmp_path / "tree-a") is store_a


def test_a_stress_pass_keeps_the_store_summary_and_accounting_bounded(tmp_path):
    """§13 I5 gate: no unbounded growth in a stress pass. Two thousand layers
    with four thousand consultations: the visibility summary stays bounded, the
    store file stays near its payload bytes, the access ledger flushes in one
    bounded transaction per flush, and the retention cap evicts under load."""
    from app.data_retention import RetentionService

    store = sc.StageCacheStore(tmp_path / "corpus")
    client = sc.StageCacheClient(store, build_id="build-stress")
    payload = b"x" * 1024
    total = 2000
    for start in range(0, total, 500):
        client.publish(
            "boundary",
            [_entry(f"k{i}", payload=payload, origin="build-stress") for i in range(start, start + 500)],
        )
    for _ in range(2):
        for i in range(total):
            assert client.consult("boundary", f"k{i}").hit
        client.flush_access()

    # The summary is bounded and exact where it counts.
    stage = client.summary()["stages"]["boundary"]
    assert len(stage["layer_key_digests"]) <= sc.MAX_REPORTED_KEYS
    assert len(stage["origins"]) <= sc.MAX_REPORTED_ORIGINS
    assert stage["hits"] == 2 * total
    assert stage["misses"] == 0 and stage["bypassed"] == 0
    # The ledger drains in bounded flushes: a second flush has nothing pending.
    assert store.flush_access("build-stress") == 0
    # The store file stays near payload bytes: no unbounded overhead. SQLite's
    # page structure and the bounded per-row fields (key, digest, identity and
    # meta JSON) ride on top of the payload; the bound catches unbounded growth
    # (duplicated payloads, unbounded per-row state), not that fixed factor.
    size = store.database_path.stat().st_size
    assert size < total * len(payload) * 2.0

    # The retention cap binds under load: a small cap evicts, LRU-first.
    class _Settings:
        def __init__(self):
            self.values = {}

        def get_setting(self, key):
            return self.values.get(key)

        def put_setting(self, key, value):
            self.values[key] = value

    from app.pipelines.store import PipelineStore

    service = RetentionService(
        settings_repository=_Settings(),
        pipeline_database=PipelineStore(tmp_path / "system.sqlite3").database,
        job_managers=lambda: [],
        response_cache_collection=lambda: None,
        known_trace_features=lambda: [],
        stage_cache_store=lambda: store,
    )
    from app.data_retention import RetentionPolicy, RetentionRule

    service.save_policy(
        RetentionPolicy(stores={"corpus_stage_cache": RetentionRule(mode="max_size_gb", value=0.001)})
    )  # a 1 MB cap (the schema minimum) against ~2 MB of payload
    result = service.apply(store_ids={"corpus_stage_cache"})
    row = next(item for item in result["stores"] if item["store_id"] == "corpus_stage_cache")
    assert row["removed_count"] > 0
    assert store.stats()["count"] < total
