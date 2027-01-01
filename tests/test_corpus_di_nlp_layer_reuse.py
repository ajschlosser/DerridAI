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

"""The deterministic NLP stages consume the cross-build stage cache (plan increment I7).

Why: a repeated build of the same document re-runs the whole-document analysis and the
per-Record annotation engine even though an earlier build already produced valid
results for the identical text, locators, and engine. How: `_run_document_intelligence`
consults a per-document Document-Intelligence layer and a per-Record NLP-annotation
layer, each keyed by the §4.3 inputs (content digests, locators, contract versions,
engine identity, configuration), and publishes the computed result on success.

These tests drive the real `_run_document_intelligence` path with stubbed engines. They
cover the §8 matrix rows I7 verifies (1 identical rebuild hit; 9 DI-configuration
change misses; 10 NLP engine/model change misses; 15 embedding-model change leaves both
unaffected), the epoch/text-hash invalidation gate, the per-Record annotation reuse
gate, the `unavailable`-never-cached and failed-rerun-never-reuses-a-success rules, the
scratch policy's zero-read contract, ledger origin, contract bumps, and the DI install
gate's record_spans re-derivation.

DI and NLP are deterministic local computations, not pipeline-execution tasks, so their
layers bind engine identity rather than pipeline certification (recorded judgment call).
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

import pytest
from app import document_intelligence as di
from app import nlp_annotations as na
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.corpus import stage_cache as sc
from app.corpus.stage_cache import get_stage_store
from test_review_queues import install_repo, ready_record

MANIFEST = {"language": "en"}
REQUEST: dict[str, object] = {"provider": "ollama", "model": "primary-model"}


# --- engine stubs ---------------------------------------------------------------


def _di_analysis(records, **kwargs):
    """A deterministic whole-document analysis with one entity inside each Record."""
    text, spans = di.document_text_for_records(records)
    return {
        "version": di.DOCUMENT_INTELLIGENCE_VERSION,
        "status": "ok",
        "provider": "spacy",
        "profile": "scholarly",
        "selected_provider": "auto",
        "model": "test-model",
        "provider_version": "1.0",
        "capabilities": ["entities"],
        "configuration": {"include_events": False, "language": "en"},
        "text_sha256": di._sha256(text),
        "text_length": len(text),
        "record_spans": spans,
        "entity_clusters": [
            {"cluster_id": "c1", "canonical": "Advisory person", "entity_type": "PERSON"}
        ],
        "entities": [
            {
                "cluster_id": "c1",
                "start_char": span["start"],
                "end_char": min(span["start"] + 4, span["end"]),
                "text": text[span["start"]:min(span["start"] + 4, span["end"])],
                "entity_type": "PERSON",
                "mention_type": "named",
            }
            for span in spans
            if span["end"] > span["start"]
        ],
        "quotations": [],
        "characters": [],
        "warnings": [],
    }


def _stub_di(monkeypatch, *, status: str = "ok", fail: bool = False):
    calls: list[int] = []

    def fake(records, **kwargs):
        calls.append(1)
        if fail:
            raise RuntimeError("Analyzer failed")
        analysis = _di_analysis(records, **kwargs)
        analysis["status"] = status
        return analysis

    monkeypatch.setattr(cbm, "analyze_document", fake)
    return calls


def _stub_nlp(monkeypatch, *, status: str = "ok"):
    calls: list[int] = []

    def fake_annotate(record, schema, *, language: str = ""):
        calls.append(1)
        code = cbm._nlp_effective_language(record, language)
        text = str(record.get("text") or "")
        # Stamp the same engine identity the real annotate_record stamps and the
        # install gate compares: the memoized engine version and the resolved
        # model pack for the Record's effective language.
        model = na._model_name(code) or ""
        result = {
            "version": na.ANNOTATION_VERSION,
            "status": status,
            "engine": "spacy",
            "engine_version": na._engine_version(),
            "language": code,
            "model": model,
            "model_version": na._model_version(model),
            "fields": {},
            "terms": [],
            "text_sha256": na.text_digest(text),
            "text_length": len(text),
            "schema_fingerprint": na._schema_fingerprint(schema),
            "semantic_identity_version": na.SEMANTIC_IDENTITY_VERSION,
            "truncated": False,
        }
        record["nlp_candidates"] = result
        return result

    monkeypatch.setattr(cbm, "annotate_record", fake_annotate)
    return calls


# --- fixtures / helpers ----------------------------------------------------------


@pytest.fixture
def manager(tmp_path: Path):
    repo, _build = install_repo(tmp_path, [ready_record("r1", "b1"), ready_record("r2", "b2")])
    mgr = cb.PdfCorpusBuildManager(repo, max_workers=1)
    yield mgr
    mgr._executor.shutdown(wait=True)


def _new_build(manager, records, *, policy: str | None = None, request: dict | None = None) -> str:
    """Create a fresh build over the shared asset with its own Records."""
    repo = manager.repo
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 2,
        "source_block_count": len(records), "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION,
        "profile_version": int(cb.CORPUS_PROFILES[cb.PROFILE_VERSION]["version"]),
        "provider": "ollama", "model": "test",
        "request": {"stage_cache_policy": policy} if policy else (request or {}),
        "manifest": dict(MANIFEST), "validation": {"valid": True},
    })
    repo.save_records(build["build_id"], records)
    return build["build_id"]


def _run(manager, build_id: str, records, request: dict | None = None, manifest: dict | None = None):
    base = copy.deepcopy(records)
    analysis = manager._run_document_intelligence(
        build_id, records, MANIFEST if manifest is None else manifest, request or REQUEST,
    )
    manager._persist_preparation_records(build_id, base, records)
    return analysis


def _stage_block(manager, build_id: str, stage: str) -> dict | None:
    return manager.repo.get_build(build_id).get("stage_cache", {}).get("stages", {}).get(stage)


def _listing(manager) -> list:
    return get_stage_store(manager.repo.root).listing()


def _rebind_records(records, *, suffix: str):
    """Same text/locators, different Record ids (as a second build of the same bytes)."""
    rebound = []
    for record in records:
        clone = copy.deepcopy(record)
        clone["record_id"] = f"{record['record_id']}{suffix}"
        rebound.append(clone)
    return rebound


# --- matrix row 1: identical repeated build hits ----------------------------------


def test_identical_repeated_build_reuses_the_di_analysis(monkeypatch, manager):
    """§8 row 1 (DI): a repeated build of the same document reuses the analysis."""
    di_calls = _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    first = _new_build(manager, [ready_record("r1", "b1"), ready_record("r2", "b2")])
    _run(manager, first, manager.repo.load_records(first))
    assert len(di_calls) == 1

    second = _new_build(manager, _rebind_records([ready_record("r1", "b1"), ready_record("r2", "b2")], suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    assert len(di_calls) == 1  # the whole-document analysis was never re-run
    manager._close_stage_cache(second)
    block = _stage_block(manager, second, "document_intelligence")
    assert block is not None and block["hits"] == 1 and block["published"] == 0


def test_identical_repeated_build_reuses_nlp_annotations(monkeypatch, manager):
    """§8 row 1 (NLP): a repeated build reuses per-Record candidates."""
    _stub_di(monkeypatch)
    nlp_calls = _stub_nlp(monkeypatch)
    first = _new_build(manager, [ready_record("r1", "b1"), ready_record("r2", "b2")])
    _run(manager, first, manager.repo.load_records(first))
    assert len(nlp_calls) == 2  # one engine run per Record

    second = _new_build(manager, _rebind_records([ready_record("r1", "b1"), ready_record("r2", "b2")], suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    assert len(nlp_calls) == 2  # the engine never re-ran: both Records hit the layer
    manager._close_stage_cache(second)
    block = _stage_block(manager, second, "nlp_annotations")
    assert block is not None and block["hits"] == 2 and block["published"] == 0


# --- matrix row 9: DI configuration change misses ---------------------------------


@pytest.mark.parametrize("change", ["include_events", "language", "profile", "provider"])
def test_di_configuration_change_misses(monkeypatch, manager, change):
    """§8 row 9: a DI configuration change misses the DI layer (siblings unaffected)."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    di_calls: list[int] = []
    _stub_di_counting(monkeypatch, di_calls)
    request = dict(REQUEST)
    manifest = MANIFEST
    if change == "include_events":
        request["document_nlp_include_events"] = True
    elif change == "language":
        manifest = {"language": "fr"}
    elif change == "profile":
        request["document_intelligence_profile"] = "brief"
    elif change == "provider":
        request["document_nlp_provider"] = "booknlp"

    second = _new_build(manager, _rebind_records(records, suffix="b"))
    _run(manager, second, manager.repo.load_records(second), request=request, manifest=manifest)
    assert len(di_calls) == 1  # the DI analysis was re-run under the new configuration


def _stub_di_counting(monkeypatch, calls: list[int]):
    def fake(records, **kwargs):
        calls.append(1)
        return _di_analysis(records, **kwargs)

    monkeypatch.setattr(cbm, "analyze_document", fake)
    return calls


# --- matrix row 10: NLP engine/model change misses --------------------------------


def test_nlp_engine_change_misses(monkeypatch, manager):
    """§8 row 10: an NLP engine/model change misses the annotation layer."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    nlp_calls: list[int] = []
    _stub_nlp_counting(monkeypatch, nlp_calls)
    bumper = pytest.MonkeyPatch()
    bumper.setattr(cbm, "_model_name", lambda code: "a-different-model")
    try:
        second = _new_build(manager, _rebind_records(records, suffix="b"))
        _run(manager, second, manager.repo.load_records(second))
    finally:
        bumper.undo()
    assert len(nlp_calls) == 2  # both Records re-annotated under the new engine identity


def _stub_nlp_counting(monkeypatch, calls: list[int]):
    def fake_annotate(record, schema, *, language: str = ""):
        calls.append(1)
        code = cbm._nlp_effective_language(record, language)
        text = str(record.get("text") or "")
        # A different model by design (the stub's purpose), but a coherent engine
        # identity: the version stamps mirror what the install gate compares.
        model = "a-different-model"
        result = {
            "version": na.ANNOTATION_VERSION, "status": "ok", "engine": "spacy",
            "engine_version": na._engine_version(), "language": code, "model": model,
            "model_version": na._model_version(model), "fields": {}, "terms": [],
            "text_sha256": na.text_digest(text), "text_length": len(text),
            "schema_fingerprint": na._schema_fingerprint(schema),
            "semantic_identity_version": na.SEMANTIC_IDENTITY_VERSION, "truncated": False,
        }
        record["nlp_candidates"] = result
        return result

    monkeypatch.setattr(cbm, "annotate_record", fake_annotate)
    return calls


# --- matrix row 15: embedding model change leaves DI/NLP unaffected ---------------


def test_embedding_model_change_leaves_di_and_nlp_unaffected(monkeypatch, manager):
    """§8 row 15: an embedding-model change is not a DI/NLP key input — both still hit."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    di_calls: list[int] = []
    nlp_calls: list[int] = []
    _stub_di_counting(monkeypatch, di_calls)
    _stub_nlp_counting(monkeypatch, nlp_calls)
    # The embedding model is unrelated to the DI/NLP computation; bind a different one.
    request = {**REQUEST, "embedding_model": "a-different-embedding-model"}
    second = _new_build(manager, _rebind_records(records, suffix="b"))
    _run(manager, second, manager.repo.load_records(second), request=request)
    assert di_calls == [] and nlp_calls == []  # neither stage re-ran


# --- epoch / text-hash invalidation ------------------------------------------------


def test_text_change_misses_di_and_nlp(monkeypatch, manager):
    """The text digest is a key input: editing a Record's text misses both layers."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    di_calls: list[int] = []
    nlp_calls: list[int] = []
    _stub_di_counting(monkeypatch, di_calls)
    _stub_nlp_counting(monkeypatch, nlp_calls)
    edited = _rebind_records(records, suffix="b")
    edited[0]["text"] = edited[0]["text"] + " A reviewer addition."
    second = _new_build(manager, edited)
    _run(manager, second, manager.repo.load_records(second))
    assert len(di_calls) == 1  # the whole-document text digest changed: DI re-ran
    assert len(nlp_calls) == 1  # only the edited Record's annotation key changed


# --- what is never published, and the independence gates --------------------------


def test_di_unavailable_is_never_published(monkeypatch, manager):
    """§4.5: an unavailable DI analysis is not a layer; the next build re-runs."""
    _stub_di(monkeypatch, fail=True)
    _stub_nlp(monkeypatch)
    first = _new_build(manager, [ready_record("r1", "b1"), ready_record("r2", "b2")])
    result = _run(manager, first, manager.repo.load_records(first))
    assert result["status"] == "unavailable"
    assert [row for row in _listing(manager) if row.stage == "document_intelligence"] == []

    di_calls = _stub_di_counting(monkeypatch, [])
    second = _new_build(manager, _rebind_records([ready_record("r1", "b1"), ready_record("r2", "b2")], suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    assert len(di_calls) == 1  # re-ran: nothing was cached


def test_nlp_unavailable_is_never_published(monkeypatch, manager):
    """§4.5: an unavailable annotation is not a layer; the next build re-runs."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch, status="unavailable")
    first = _new_build(manager, [ready_record("r1", "b1"), ready_record("r2", "b2")])
    _run(manager, first, manager.repo.load_records(first))
    assert [row for row in _listing(manager) if row.stage == "nlp_annotations"] == []

    nlp_calls: list[int] = []
    _stub_nlp_counting(monkeypatch, nlp_calls)
    second = _new_build(manager, _rebind_records([ready_record("r1", "b1"), ready_record("r2", "b2")], suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    assert len(nlp_calls) == 2  # re-annotated: nothing was cached


def test_failed_rerun_cannot_reuse_a_prior_di_success(monkeypatch, manager):
    """§4.5 gate: a build that owns a DI checkpoint recomputes; a failure stays honest.

    The cross-build DI consult is limited to a build's first pass. A rerun of a build
    that already succeeded must not be served from the shared layer — when its own
    analysis fails, the build reports unavailable rather than masking the failure with
    an earlier analysis.
    """
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    build = _new_build(manager, records)
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    _run(manager, build, manager.repo.load_records(build))  # first pass: publishes + checkpoints
    assert [row for row in _listing(manager) if row.stage == "document_intelligence"]

    # Rerun the SAME build with a failing analyzer: it must recompute, not reuse.
    _stub_di(monkeypatch, fail=True)
    result = _run(manager, build, manager.repo.load_records(build))
    assert result["status"] == "unavailable"
    assert manager.document_intelligence(build)["status"] == "unavailable"


# --- scratch policy, ledger, contract bumps ---------------------------------------


def test_scratch_build_never_reads_the_di_nlp_store(monkeypatch, manager):
    """DoD: a scratch-policy build gets ZERO store reads for both stages."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    store = get_stage_store(manager.repo.root)
    reads: list[str] = []
    original_read = store.read

    def counting_read(layer_key):
        reads.append(layer_key)
        return original_read(layer_key)

    monkeypatch.setattr(store, "read", counting_read)
    scratch = _new_build(manager, _rebind_records(records, suffix="b"), policy="scratch")
    _run(manager, scratch, manager.repo.load_records(scratch))
    assert reads == []  # neither stage consulted the store
    manager._close_stage_cache(scratch)
    for stage in ("document_intelligence", "nlp_annotations"):
        block = _stage_block(manager, scratch, stage)
        assert block is not None and block["bypassed"] >= 1 and block["hits"] == 0 and block["misses"] == 0


def test_di_layer_ledger_reports_origin(monkeypatch, manager):
    """DoD: the build ledger shows where a reused DI analysis came from."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))
    manager._close_stage_cache(first)
    first_block = _stage_block(manager, first, "document_intelligence")
    assert first_block is not None and first_block["published"] == 1

    second = _new_build(manager, _rebind_records(records, suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    manager._close_stage_cache(second)
    block = _stage_block(manager, second, "document_intelligence")
    assert block is not None and block["hits"] == 1 and block["published"] == 0
    assert first in {origin["build_id"] for origin in block["origins"]}


def test_di_publish_records_the_origin_engine_identity(monkeypatch, manager):
    """§4.3 provenance: the published layer records the identity its key bound.

    The DI key binds the route-aware engine identity — the bound route plus
    the worker endpoint digest (BookNLP) or the local engine identity
    (external review F2). The row records the same identity at publish, so
    an inspector can see which route and engine produced a reused analysis
    without recomputing the key inputs.
    """
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    loaded = manager.repo.load_records(first)
    _run(manager, first, loaded)
    manager._close_stage_cache(first)
    key = cbm._di_layer_key(loaded, REQUEST, MANIFEST)
    row = get_stage_store(manager.repo.root).read(key).row
    assert row is not None
    assert row.meta["engine_identity"] == cbm._di_bound_engine_identity(
        "en", cbm._di_selected_provider(REQUEST)
    )


def _booknlp_worker_identity(version: str = "1.0.8", digest: str = "a" * 64) -> dict:
    """A worker's reported /health identity: version plus model-artifact digests."""
    return {
        "version": version,
        "model_artifacts": [{"role": "entity", "name": "entity.model", "sha256": digest}],
    }


def test_booknlp_route_reuse_requires_a_matching_worker_identity(monkeypatch, manager):
    """F2: a BookNLP-route layer is reused only when the worker still matches.

    The key binds the route and the worker endpoint digest; the install gate
    verifies the analysis's recorded revision against what the configured
    worker reports right now (external review F2). An unchanged identity
    reuses; the same endpoint serving a different pack revision is a visible
    miss — the analysis recomputes, the replacement row serves later builds,
    and the stale row never installs.
    """
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://booknlp-worker.test")
    _stub_nlp(monkeypatch)
    health = _booknlp_worker_identity()
    monkeypatch.setattr(cbm, "booknlp_health_identity", lambda url: dict(health))

    di_calls: list[int] = []

    def fake_di(records, **kwargs):
        di_calls.append(1)
        analysis = _di_analysis(records, **kwargs)
        analysis.update(
            provider="booknlp",
            provider_version=health["version"],
            model_artifacts=health["model_artifacts"],
        )
        return analysis

    monkeypatch.setattr(cbm, "analyze_document", fake_di)

    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))
    manager._close_stage_cache(first)
    assert len(di_calls) == 1

    # The same worker identity: the second build reuses the layer.
    second = _new_build(manager, _rebind_records(records, suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    manager._close_stage_cache(second)
    assert len(di_calls) == 1, "an unchanged worker identity must reuse the layer"
    checkpoint = manager.repo.load_checkpoint(second, "document_intelligence", {})
    assert checkpoint.get("provider") == "booknlp"

    # The same endpoint now serves a different pack revision.
    health["version"] = "1.0.9"
    third = _new_build(manager, _rebind_records(records, suffix="c"))
    _run(manager, third, manager.repo.load_records(third))
    manager._close_stage_cache(third)
    assert len(di_calls) == 2, (
        "a worker revision change behind the same endpoint must not reuse the old analysis"
    )
    checkpoint = manager.repo.load_checkpoint(third, "document_intelligence", {})
    assert checkpoint.get("provider_version") == "1.0.9"

    # The replacement row (recorded under the current revision) serves later builds.
    fourth = _new_build(manager, _rebind_records(records, suffix="d"))
    _run(manager, fourth, manager.repo.load_records(fourth))
    manager._close_stage_cache(fourth)
    assert len(di_calls) == 2, "the recomputed analysis should have replaced the stale row"


def test_worker_endpoint_change_is_a_guaranteed_miss(monkeypatch, manager):
    """F2: replacing the worker's endpoint changes the key (external review F2).

    The endpoint is administrator configuration, not a stable engine fact:
    pointing the language at a different worker URL must miss, never reuse
    the former endpoint's analysis.
    """
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://worker-one.test")
    _stub_nlp(monkeypatch)
    monkeypatch.setattr(cbm, "booknlp_health_identity", lambda url: _booknlp_worker_identity())
    di_calls: list[int] = []

    def fake_di(records, **kwargs):
        di_calls.append(1)
        analysis = _di_analysis(records, **kwargs)
        analysis.update(
            provider="booknlp",
            provider_version="1.0.8",
            model_artifacts=_booknlp_worker_identity()["model_artifacts"],
        )
        return analysis

    monkeypatch.setattr(cbm, "analyze_document", fake_di)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))
    manager._close_stage_cache(first)

    # The language is rerouted to a different worker.
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://worker-two.test")
    second = _new_build(manager, _rebind_records(records, suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    manager._close_stage_cache(second)
    assert len(di_calls) == 2, "a changed worker endpoint must not reuse the old layer"


def test_fallback_analysis_never_enters_the_preferred_routes_layer(monkeypatch, manager):
    """F2: a temporary fallback stays out of the BookNLP-route cache.

    With the worker configured but the analysis running through the local
    spaCy fallback, the result must not publish under the preferred route's
    key — a later build would reuse it as if the worker had produced it
    (external review F2). The fallback stays visible in the consuming build
    (checkpoint and warning, CORE-ID-014); when the worker route resumes,
    its own analysis publishes and is reused.
    """
    monkeypatch.setenv("DOCUMENT_NLP_BASE_URL", "http://booknlp-worker.test")
    _stub_nlp(monkeypatch)
    monkeypatch.setattr(cbm, "booknlp_health_identity", lambda url: None)
    di_calls: list[int] = []

    def fallback_di(records, **kwargs):
        di_calls.append(1)
        analysis = _di_analysis(records, **kwargs)
        analysis.update(
            provider="spacy",  # the worker was unavailable; the fallback ran
            warnings=[*(analysis.get("warnings") or []), "BookNLP unavailable: worker down"],
        )
        return analysis

    monkeypatch.setattr(cbm, "analyze_document", fallback_di)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))
    manager._close_stage_cache(first)
    assert len(di_calls) == 1
    checkpoint = manager.repo.load_checkpoint(first, "document_intelligence", {})
    assert checkpoint.get("provider") == "spacy", "the fallback must stay visible in the build"
    assert any("BookNLP unavailable" in str(w) for w in checkpoint.get("warnings") or [])
    key = cbm._di_layer_key(manager.repo.load_records(first), REQUEST, MANIFEST)
    assert get_stage_store(manager.repo.root).read(key).row is None, (
        "a fallback analysis must not enter the preferred route's layer"
    )

    # The worker route resumes: its own analysis publishes and is reused.
    monkeypatch.setattr(
        cbm, "booknlp_health_identity", lambda url: _booknlp_worker_identity()
    )

    def recovered_di(records, **kwargs):
        di_calls.append(1)
        analysis = _di_analysis(records, **kwargs)
        analysis.update(
            provider="booknlp",
            provider_version="1.0.8",
            model_artifacts=_booknlp_worker_identity()["model_artifacts"],
        )
        return analysis

    monkeypatch.setattr(cbm, "analyze_document", recovered_di)
    second = _new_build(manager, _rebind_records(records, suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    manager._close_stage_cache(second)
    assert len(di_calls) == 2, "the fallback was never reusable: the route recomputed"
    third = _new_build(manager, _rebind_records(records, suffix="c"))
    _run(manager, third, manager.repo.load_records(third))
    manager._close_stage_cache(third)
    assert len(di_calls) == 2, "the worker's own analysis is now reused"
    """§8 row 14 / DoD: a DI contract bump is a miss for the DI stage only."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    di_calls: list[int] = []
    _stub_di_counting(monkeypatch, di_calls)
    bumper = pytest.MonkeyPatch()
    bumper.setattr(cbm, "DOCUMENT_INTELLIGENCE_VERSION", di.DOCUMENT_INTELLIGENCE_VERSION + 1)
    try:
        second = _new_build(manager, _rebind_records(records, suffix="b"))
        _run(manager, second, manager.repo.load_records(second))
    finally:
        bumper.undo()
    assert len(di_calls) == 1  # the bumped contract cannot reuse the old layer


def test_nlp_contract_bump_is_a_guaranteed_miss(monkeypatch, manager):
    """§8 row 14 / DoD: an annotation-contract bump is a miss for the NLP stage only."""
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    nlp_calls: list[int] = []
    _stub_nlp_counting(monkeypatch, nlp_calls)
    bumper = pytest.MonkeyPatch()
    bumper.setattr(cbm, "ANNOTATION_VERSION", na.ANNOTATION_VERSION + 1)
    try:
        second = _new_build(manager, _rebind_records(records, suffix="b"))
        _run(manager, second, manager.repo.load_records(second))
    finally:
        bumper.undo()
    assert len(nlp_calls) == 2  # the bumped contract cannot reuse the old layer


# --- DI install gate: record_spans re-derivation -----------------------------------


def test_di_install_gate_rederives_record_spans(monkeypatch, manager):
    """The cached findings install against the CURRENT Records, never the origin's.

    The layer payload carries only the document-level findings; record_spans is
    re-derived from the consuming build's Records at install (§4.7). The reused
    analysis must project onto the second build's Record ids and not be marked stale.
    """
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))

    second_records = _rebind_records(records, suffix="b")
    second = _new_build(manager, second_records)
    analysis = _run(manager, second, manager.repo.load_records(second))
    assert analysis["status"] == "ok"
    assert not analysis.get("stale")
    stored = manager.repo.load_records(second)
    # The projections landed on the SECOND build's Record ids, not the first's.
    assert all("document_intelligence" in row for row in stored)
    assert {row["record_id"] for row in stored} == {"r1b", "r2b"}
    assert any(
        node.get("label") == "Advisory person"
        for node in manager.semantic_content_graph(second)["nodes"]
    )


# --- install-gate validation of foreign payloads -----------------------------------


def test_di_layer_payload_rejects_a_foreign_contract():
    """The DI install gate re-validates: a payload outside the contract is a safe miss."""
    records = [ready_record("r1", "b1")]
    good = _di_analysis(records)
    assert cbm._di_layer_payload(
        cbm._di_layer_payload_bytes(good), records, "aid", "epoch"
    ) is not None
    assert cbm._di_layer_payload(b"not json", records, "aid", "epoch") is None
    assert cbm._di_layer_payload(b"[1, 2, 3]", records, "aid", "epoch") is None
    bumped = {**good, "version": di.DOCUMENT_INTELLIGENCE_VERSION + 1}
    assert cbm._di_layer_payload(
        cbm._di_layer_payload_bytes(bumped), records, "aid", "epoch"
    ) is None
    unavailable = {**good, "status": "unavailable"}
    assert cbm._di_layer_payload(
        cbm._di_layer_payload_bytes(unavailable), records, "aid", "epoch"
    ) is None


def test_di_layer_payload_restamps_the_consuming_documents_identity():
    """A reused analysis reports the consuming document, never the publishing one.

    ``source_document_id`` is build-local destination state (§4.7): it must never
    ride in the cached payload, and the install gate re-stamps it from the
    consuming build, so the admin DI inspection endpoint cannot attribute a
    reused analysis to the wrong document (review finding F2, 2027-01-01).
    """
    records = [ready_record("r1", "b1")]
    good = {**_di_analysis(records), "source_document_id": "pdf-publisher-asset"}
    serialized = cbm._di_layer_payload_bytes(good)
    assert b"pdf-publisher-asset" not in serialized
    installed = cbm._di_layer_payload(
        serialized, records, "aid", "epoch", "pdf-consumer-asset"
    )
    assert installed is not None
    assert installed["source_document_id"] == "pdf-consumer-asset"
    # Without a supplied identity the key stays absent rather than foreign.
    unstamped = cbm._di_layer_payload(serialized, records, "aid", "epoch")
    assert unstamped is not None
    assert "source_document_id" not in unstamped


def test_nlp_layer_payload_rejects_a_foreign_payload(monkeypatch, manager):
    """The NLP install gate re-validates the cached candidates against the Record."""
    build = _new_build(manager, [ready_record("r1", "b1")])
    schema = manager._schema_for(build)
    record = manager.repo.load_records(build)[0]
    fingerprint = na._schema_fingerprint(schema)

    model = cbm._model_name("en") or ""

    def payload(**overrides):
        good = {
            "version": na.ANNOTATION_VERSION, "status": "ok", "engine": "spacy",
            "engine_version": cbm._engine_version(), "language": "en",
            "model": model, "model_version": cbm._model_version(model),
            "fields": {}, "terms": [], "text_sha256": na.text_digest(record["text"]),
            "text_length": len(record["text"]), "schema_fingerprint": fingerprint,
            "semantic_identity_version": na.SEMANTIC_IDENTITY_VERSION, "truncated": False,
        }
        good.update(overrides)
        return json.dumps(good).encode("utf-8")

    # A well-formed current-contract payload for this Record installs.
    assert cbm._nlp_layer_payload(payload(), record, schema, "en") is not None
    # Foreign / stale / mismatched payloads are safe misses.
    assert cbm._nlp_layer_payload(b"not json", record, schema, "en") is None
    assert cbm._nlp_layer_payload(b"[1,2,3]", record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(version=na.ANNOTATION_VERSION - 1), record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(status="unavailable"), record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(text_sha256="deadbeef"), record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(language="fr"), record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(schema_fingerprint="foreign"), record, schema, "en") is None
    # The engine/pack identity is re-checked even when every other field verifies
    # (external review F5: the install gate mirrors annotations_current's engine
    # checks — a payload stamped under a different engine never installs).
    assert cbm._nlp_layer_payload(payload(engine="booknlp"), record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(engine_version="stale"), record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(model="an-older-model"), record, schema, "en") is None
    assert cbm._nlp_layer_payload(payload(model_version="0"), record, schema, "en") is None
    assert cbm._nlp_layer_payload(
        payload(semantic_identity_version=na.SEMANTIC_IDENTITY_VERSION + 1), record, schema, "en"
    ) is None
    # A skipped payload has empty text — no model output to go stale — so its
    # identity fields are not compared, exactly as annotations_current returns
    # early for non-ok statuses.
    assert cbm._nlp_layer_payload(payload(status="skipped", engine_version="stale"), record, schema, "en") is not None


def test_cold_pack_activation_shifts_key_and_gate(monkeypatch, manager):
    """A cold pack activation shifts the NLP key and gate together with the loader.

    External review F3: the loader gives an installed managed pack precedence
    over the bundled default, while the cold model identity answered the
    configured default. With the pack registry simulated, a build annotated
    under the default must not keep its layer once the pack becomes the
    loader's first candidate: the key changes (the consultation misses before
    any gate runs), and a default-stamped payload no longer passes the gate.
    """
    from app import document_nlp_packs as packs

    build = _new_build(manager, [ready_record("r1", "b1")])
    schema = manager._schema_for(build)
    record = manager.repo.load_records(build)[0]

    monkeypatch.setattr(na, "_loaded_names", {})
    monkeypatch.delenv("SPACY_MODEL_EN", raising=False)
    monkeypatch.setattr(packs, "installed_spacy_model", lambda language: None)

    default_model = na.DEFAULT_MODELS["en"]
    default_key = cbm._nlp_layer_key(record, "a", schema, "en")

    def stamp(model):
        return json.dumps({
            "version": na.ANNOTATION_VERSION, "status": "ok", "engine": "spacy",
            "engine_version": cbm._engine_version(), "language": "en",
            "model": model, "model_version": na._model_version(model),
            "fields": {}, "terms": [], "text_sha256": na.text_digest(record["text"]),
            "text_length": len(record["text"]),
            "schema_fingerprint": na._schema_fingerprint(schema),
            "semantic_identity_version": na.SEMANTIC_IDENTITY_VERSION, "truncated": False,
        }).encode("utf-8")

    # While the default is the effective model, its stamp passes the gate.
    assert cbm._nlp_layer_payload(stamp(default_model), record, schema, "en") is not None

    # The managed pack is activated; the loader's first candidate is now the pack.
    monkeypatch.setattr(
        packs,
        "installed_spacy_model",
        lambda language: ("/models/en", "managed-en-pack (language pack)"),
    )
    # The key changes: a layer published under the default-identity key is no
    # longer consulted for this Record.
    assert cbm._nlp_layer_key(record, "a", schema, "en") != default_key
    # And the gate now expects the pack: the default-stamped payload is rejected.
    assert cbm._nlp_layer_payload(stamp(default_model), record, schema, "en") is None
    assert (
        cbm._nlp_layer_payload(stamp("managed-en-pack (language pack)"), record, schema, "en")
        is not None
    )


def test_nlp_install_gate_rejection_recomputes_and_replaces(monkeypatch, manager):
    """§4.5/§4.6: a payload whose stamp diverges from its key is rejected at install.

    The row verifies by digest, but the payload's engine stamp disagrees with
    the identity the key binds (a publisher bug or tampering). The gate
    rejects it: the consultation is reclassified as a miss carrying the
    invalidation reason, the candidates are recomputed, and the valid result
    replaces the row for later builds (external review F5 + F6/§4.5).
    """
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    first_records = manager.repo.load_records(first)
    _run(manager, first, first_records)

    # Replace one Record's published row with a digest-valid payload whose
    # engine stamp is stale.
    store = get_stage_store(manager.repo.root)
    schema = manager._schema_for(first)
    key = cbm._nlp_layer_key(first_records[0], "a", schema, "en")
    row = store.read(key).row
    assert row is not None
    stale = json.loads(row.payload)
    stale["engine_version"] = "stale-engine"
    with sqlite3.connect(store.database_path) as connection:
        connection.execute("DELETE FROM stage_layers WHERE layer_key = ?", (key,))
        connection.commit()
    store.publish_batch([sc.PublishEntry(
        layer_key=key,
        stage="nlp_annotations",
        model_identity=cbm._nlp_layer_model_identity("en"),
        meta={},
        payload=json.dumps(stale, ensure_ascii=False, sort_keys=True).encode("utf-8"),
    )])

    nlp_calls: list[int] = []
    _stub_nlp_counting(monkeypatch, nlp_calls)
    second = _new_build(manager, _rebind_records(records, suffix="b"))
    _run(manager, second, manager.repo.load_records(second))
    assert len(nlp_calls) == 1  # only the stale-stamped Record re-annotated
    manager._close_stage_cache(second)
    block = _stage_block(manager, second, "nlp_annotations")
    assert block is not None
    assert block["hits"] == 1  # the other Record hit its intact row
    assert block["misses"] == 1
    assert block["invalidation_reasons"]["install_gate_rejected"] == 1
    assert block["published"] == 1  # the recomputed candidates replaced the row
    warnings = " ".join(str(w) for w in manager.repo.get_build(second).get("warnings") or [])
    assert "install-gate" in warnings


def test_close_folds_cumulatively_across_runs_and_releases_the_client(monkeypatch, manager):
    """F9: a build's stage_cache block describes TOTAL participation across its runs.

    Phase 1 publishes and closes. Phase 2 re-registers the client (as a
    resume, hands-free run, or rerun would after the terminal close),
    consults the published layer, publishes a probe, and closes again: the
    second fold merges into the first block instead of replacing it, and
    the registry ends holding no client for the finished build.
    """
    _stub_di(monkeypatch)
    _stub_nlp(monkeypatch)
    records = [ready_record("r1", "b1"), ready_record("r2", "b2")]
    first = _new_build(manager, records)
    _run(manager, first, manager.repo.load_records(first))
    manager._close_stage_cache(first)
    block1 = _stage_block(manager, first, "document_intelligence")
    assert block1 is not None and block1["published"] == 1
    nlp1 = _stage_block(manager, first, "nlp_annotations")
    assert nlp1 is not None and nlp1["published"] == 2

    # Phase 2: a later run re-registers, consults, and publishes a probe.
    client = manager._stage_cache_client(first)
    listing = get_stage_store(manager.repo.root).listing()
    di_row = next(row for row in listing if row.stage == "document_intelligence")
    assert client.consult("document_intelligence", di_row.layer_key).hit
    client.publish("nlp_annotations", [sc.PublishEntry(
        layer_key="f9-merge-probe",
        stage="nlp_annotations",
        model_identity=cbm._nlp_layer_model_identity("en"),
        meta={},
        payload=b"{}",
    )])
    manager._close_stage_cache(first)

    assert first not in manager._stage_cache_clients  # the registry is released
    block2 = manager.repo.get_build(first).get("stage_cache", {})
    di2 = block2["stages"]["document_intelligence"]
    assert di2["hits"] == 1  # the phase-2 consult folded in
    assert di2["published"] == 1  # phase 1's publication survived the merge
    nlp2 = block2["stages"]["nlp_annotations"]
    assert nlp2["published"] == 3  # phase 1's two + the phase-2 probe