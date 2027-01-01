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

"""The metadata families consume the cross-build stage cache (plan increment I8).

Why: a repeated build of the same document re-asks every metadata family through the
provider even though an earlier build already produced valid machine proposals for the
identical prompt, schema, provider configuration, and source block. How:
``_run_metadata_tasks`` consults a per-Record × family layer keyed by the §4.3 inputs
(the contract, family, full prompt text, response schema, max tokens, per-role provider
blocks, timeout, pipeline certification, and the source block minus record-scoped
fields) and publishes a fresh valid proposal on success.

These tests drive the real ``_execute_metadata_tasks`` path with a scripted provider
(and, for the install-gate test, the full ``_enrich_record`` path). They cover the §8
matrix rows I8 verifies (1 identical rebuild hit; 11 metadata model change misses; 12
one-family change leaves siblings hitting; 13 schema change misses the affected family;
16 a cached proposal never overwrites a human-confirmed value; 17 changed source
locators miss; 18 a changed prompt/guidance scope misses; 20 an app-version-only change
does not miss; 21/22 a pipeline-version change misses) and the negative scenarios:
explicit family reruns and blind records bypass the layer, failed and contradictory
results never publish, a payload outside the contract is a visible safe miss, and the
scratch policy's zero-read contract.

The layer carries machine proposals only. A hit installs through the ordinary
reconciliation, so the destination's authority policy, evidence binding, and autofill
policy apply unchanged; the install-gate test pins that routing end to end.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.corpus import corpus_metadata_enrichment_execution as enrichment
from app.corpus import stage_cache as sc
from app.corpus.stage_cache import get_stage_store
from app.pipelines import manager as manager_module
from app.pipelines import store as store_module
from app.pipelines.corpus_metadata_enrichment import EnrichmentSession
from app.pipelines.defaults import built_in_pipeline
from app.pipelines.service import pipeline_hash
from pydantic import BaseModel, Field

REQUEST: dict[str, object] = {"provider": "ollama", "model": "primary-model"}
FAST_REQUEST: dict[str, object] = {
    "provider": "ollama", "model": "primary-model",
    "enrichment_mode": "fast", "semantic_indexing": False,
}
SOURCE = "Derrida discusses hospitality without a direct citation."
REPLY = '{"metadata": {"label": "ok"}}'
FAMILIES = ("discourse", "quotation", "indexing")
PROMPTS = {
    "discourse": "Classify the discourse role of this record.",
    "quotation": "Identify any quotation in this record.",
    "indexing": "Assign semantic indexing fields to this record.",
}
SCHEMAS = {family: f"derridai_record_{family}" for family in FAMILIES}


class FamilyMetadata(BaseModel):
    """The family contract the real response models carry: a ``metadata`` object."""

    label: str


class FamilyAnswer(BaseModel):
    metadata: FamilyMetadata
    field_evidence: dict[str, Any] = Field(default_factory=dict)
    review_reason: str = ""


class AssessedAnswer(FamilyAnswer):
    field_assessments: dict[str, dict[str, str]] = Field(default_factory=dict)


# What a validated proposal looks like after the install gate's model_dump: the
# scripted reply plus the contract's defaults.
VALIDATED_REPLY = FamilyAnswer.model_validate(json.loads(REPLY)).model_dump(mode="json")


# --- fixtures / helpers ----------------------------------------------------------


@pytest.fixture
def traces(monkeypatch):
    saved = []
    monkeypatch.setattr(store_module.pipeline_store, "put_run", lambda trace: saved.append(trace) or trace)
    return saved


@pytest.fixture
def manager(tmp_path: Path):
    mgr = cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)
    yield mgr
    mgr._executor.shutdown(wait=True)


def _build(manager, *, policy: str | None = None) -> str:
    request = {"stage_cache_policy": policy} if policy else {}
    return manager.repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1,
        "source_block_count": 1, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 7, "provider": "ollama", "model": "test", "request": request, "warnings": [],
    })["build_id"]


def _record(rid: str = "r1", *, revision: int = 1, blocks: tuple[str, ...] = ("b1",), text: str = SOURCE) -> dict:
    """One enrichment-bound Record: the source block the family key binds (minus identity)."""
    return {
        "record_id": rid, "record_revision": revision, "text": text, "text_length": len(text),
        "source_asset_id": "a", "source_block_ids": list(blocks),
        "source_spans": [{"block_id": block, "page": 1} for block in blocks], "pdf_pages": [1],
    }


def _tasks(*families: str, prompts: dict[str, str] | None = None, models: dict[str, type[BaseModel]] | None = None) -> list:
    prompts = prompts or PROMPTS
    models = models or {}
    return [
        (family, prompts[family], models.get(family, FamilyAnswer), 512, SCHEMAS[family])
        for family in families
    ]


def _stub(monkeypatch, replies: dict[str, list[object]]) -> list[dict[str, str]]:
    """Script one reply queue per model; a BaseException instance is raised, anything else returned."""
    calls: list[dict[str, str]] = []

    def fake_chat_complete(**kwargs):
        calls.append({"model": kwargs["model"], "prompt": kwargs["prompt"]})
        queue = replies.setdefault(kwargs["model"], [])
        if not queue:
            raise AssertionError(f"unexpected provider call beyond the scripted replies for {kwargs['model']}")
        reply = queue.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(cbm, "chat_complete", fake_chat_complete)
    return calls


def _run(manager, record: dict, request: dict, tasks: list, build_id: str):
    return manager._execute_metadata_tasks(record, request, tasks, build_id, None)


def _family_key(record: dict, request: dict, *, family: str = "discourse", prompts: dict[str, str] | None = None, models: dict[str, type[BaseModel]] | None = None) -> str:
    """The exact metadata-family layer key the integration computes for one task."""
    session = EnrichmentSession.open(request)
    identity = enrichment._metadata_family_layer_model_identity(
        enrichment.provider_role_blocks(request)
    )
    assert identity is not None
    prompt = (prompts or PROMPTS)[family]
    model = (models or {}).get(family, FamilyAnswer)
    return enrichment._metadata_family_layer_key(
        record, request, family, prompt, model, 512, SCHEMAS[family], session, identity,
    )


def _stage_block(manager, build_id: str) -> dict | None:
    return manager.repo.get_build(build_id).get("stage_cache", {}).get("stages", {}).get("metadata_family")


def _warnings(manager, build_id: str) -> str:
    return " ".join(str(w) for w in manager.repo.get_build(build_id).get("warnings") or [])


# --- matrix row 1: identical repeated build hits ----------------------------------


def test_identical_repeated_build_reuses_family_proposals(monkeypatch, manager, traces):
    """§8 row 1: a repeated build of the same document reuses each family's proposal."""
    calls = _stub(monkeypatch, {"primary-model": [REPLY] * 3})
    first = _build(manager)
    tasks = _tasks(*FAMILIES)
    results = _run(manager, _record(), REQUEST, tasks, first)
    assert len(calls) == 3
    assert [name for name, _, error in results] == list(FAMILIES)
    assert all(error is None for _, _, error in results)
    manager._close_stage_cache(first)
    block = _stage_block(manager, first)
    assert block is not None and block["published"] == 3

    second = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    results2 = _run(manager, _record(), REQUEST, tasks, second)
    assert quiet == []  # no provider call at all: every family hit the layer
    assert all(error is None for _, _, error in results2)
    assert [row[1] for row in results2] == [row[1] for row in results]  # same proposals
    manager._close_stage_cache(second)
    block2 = _stage_block(manager, second)
    assert block2 is not None
    assert block2["hits"] == 3 and block2["misses"] == 0 and block2["published"] == 0


def test_record_identity_and_revision_are_not_key_inputs(monkeypatch, manager, traces):
    """§4.3: identical bytes under another Record identity or revision still hit."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record("r1"), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    rebound = _record("r1-rebound-as-second-build", revision=2)
    results = _run(manager, rebound, REQUEST, _tasks("discourse"), second)
    assert quiet == []
    assert results[0][1] == VALIDATED_REPLY


# --- matrix rows 11-13: computation-identity changes miss -------------------------


def test_provider_model_change_misses(monkeypatch, manager, traces):
    """§8 row 11: a metadata model change misses the layer; the family recomputes."""
    _stub(monkeypatch, {"primary-model": [REPLY] * 3})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks(*FAMILIES), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    calls = _stub(monkeypatch, {"other-model": [REPLY] * 3})
    results = _run(manager, _record(), {**REQUEST, "model": "other-model"}, _tasks(*FAMILIES), second)
    assert len(calls) == 3  # every family recomputed under the new model
    assert all(error is None for _, _, error in results)
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None and block["hits"] == 0 and block["published"] == 3


def test_one_family_change_leaves_siblings_hitting(monkeypatch, manager, traces):
    """§8 row 12: one family's prompt change misses only that family."""
    _stub(monkeypatch, {"primary-model": [REPLY] * 3})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks(*FAMILIES), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    prompts = {**PROMPTS, "quotation": "Identify any DIRECT quotation in this record."}
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(manager, _record(), REQUEST, _tasks(*FAMILIES, prompts=prompts), second)
    assert [row[0] for row in results if row[2] is None] == list(FAMILIES)
    assert len(calls) == 1  # only quotation re-asked; its siblings hit the layer
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None
    assert block["hits"] == 2 and block["misses"] == 1 and block["published"] == 1


def test_schema_change_misses_affected_family(monkeypatch, manager, traces):
    """§8 row 13: a response-schema change misses the affected family only."""

    class ExtendedAnswer(FamilyAnswer):
        note: str = ""

    _stub(monkeypatch, {"primary-model": [REPLY] * 3})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks(*FAMILIES), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(
        manager, _record(), REQUEST,
        _tasks(*FAMILIES, models={"indexing": ExtendedAnswer}), second,
    )
    assert len(calls) == 1  # only indexing's schema changed; discourse/quotation hit
    assert results[2][1] is not None
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None and block["hits"] == 2 and block["misses"] == 1


def test_app_version_change_does_not_miss(monkeypatch, manager, traces):
    """§8 row 20: a non-semantic app-version change must not miss the layer."""
    _stub(monkeypatch, {"primary-model": [REPLY] * 3})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks(*FAMILIES), first)
    manager._close_stage_cache(first)

    monkeypatch.setattr(enrichment, "APP_VERSION", "99.0.0-layer-test")
    second = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    results = _run(manager, _record(), REQUEST, _tasks(*FAMILIES), second)
    assert quiet == []  # the cross-build key excludes the app version
    assert all(error is None for _, _, error in results)


def test_contract_bump_is_a_guaranteed_miss(monkeypatch, manager, traces):
    """§8 row 14: a family-contract bump misses; the fresh result re-publishes."""
    _stub(monkeypatch, {"primary-model": [REPLY] * 3})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks(*FAMILIES), first)
    manager._close_stage_cache(first)

    monkeypatch.setattr(enrichment, "_METADATA_FAMILY_CONTRACT", "metadata-family-checkpoint-v4")
    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY] * 3})
    results = _run(manager, _record(), REQUEST, _tasks(*FAMILIES), second)
    assert len(calls) == 3
    assert all(error is None for _, _, error in results)
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None and block["hits"] == 0 and block["published"] == 3


def test_pipeline_version_change_misses(monkeypatch, manager, traces):
    """§8 rows 21/22: the pipeline certification is a key dimension."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    source = built_in_pipeline("corpus.metadata_enrichment.current", 2)
    pipeline = source.model_copy(update={
        "pipeline_id": "corpus.metadata_enrichment.custom", "built_in": False,
    })
    monkeypatch.setattr(
        manager_module.pipeline_manager,
        "resolve",
        lambda _feature: {
            "pipeline": pipeline.model_dump(mode="json"),
            "pipeline_hash": pipeline_hash(pipeline),
        },
    )
    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(manager, _record(), REQUEST, _tasks("discourse"), second)
    assert len(calls) == 1  # the certification changed: the family recomputed
    assert results[0][2] is None


# --- matrix rows 17/18: source and prompt scope changes miss ----------------------


def test_source_locator_change_misses(monkeypatch, manager, traces):
    """§8 row 17: changed source locators are a guaranteed miss (evidence binding)."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(manager, _record(blocks=("b2",)), REQUEST, _tasks("discourse"), second)
    assert len(calls) == 1
    assert results[0][2] is None


def test_text_change_misses(monkeypatch, manager, traces):
    """A changed text digest is a guaranteed miss: reuse follows the bytes."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(manager, _record(text="A different philosophical paragraph."), REQUEST, _tasks("discourse"), second)
    assert len(calls) == 1
    assert results[0][2] is None


def test_guidance_change_misses(monkeypatch, manager, traces):
    """§8 row 18: the prompt binds guidance, so a guidance-scope change misses."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(
        manager, _record(), REQUEST,
        _tasks("discourse", prompts={"discourse": PROMPTS["discourse"] + " Prefer the analysis role."}),
        second,
    )
    assert len(calls) == 1
    assert results[0][2] is None


# --- bypasses: explicit reruns, blind records, scratch policy ---------------------


def test_explicit_family_rerun_bypasses_read_but_publishes(monkeypatch, manager, traces):
    """§4.5: an explicit rerun computes fresh, but a successful result still publishes."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(manager, _record(), {**REQUEST, "families": ["discourse"]}, _tasks("discourse"), second)
    assert len(calls) == 1  # the read was bypassed; the family recomputed
    assert results[0][2] is None
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None
    assert block["hits"] == 0 and block["misses"] == 0  # the layer was never consulted
    # The fresh proposal publishes, but first-valid-publisher-wins retains the row
    # the first build already placed for this computation identity (§4.11).
    assert block["published"] == 0 and block["publication_skipped"] == 1


def test_blind_record_neither_reads_nor_publishes(monkeypatch, manager, traces):
    """§4.11: a blind record's values are sealed for measurement independence.

    The blind record neither consults nor publishes: the store sees no read and
    holds no row from this build. The family still computes fresh.
    """
    store = get_stage_store(manager.repo.root)
    reads: list[str] = []
    original_read = store.read
    monkeypatch.setattr(store, "read", lambda layer_key: reads.append(layer_key) or original_read(layer_key))
    build = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(manager, _record(), {**REQUEST, "blind_rate": 1.0}, _tasks("discourse"), build)
    assert len(calls) == 1  # computed fresh
    assert results[0][2] is None
    assert reads == []  # the layer was never consulted
    assert store.listing() == []  # and a blind build never publishes
    manager._close_stage_cache(build)  # a build that never touched the cache has no block


def test_scratch_build_never_reads_but_publishes(monkeypatch, manager, traces):
    """The scratch policy bypasses reads entirely; a scratch build still publishes."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    store = get_stage_store(manager.repo.root)
    reads: list[str] = []
    original_read = store.read
    monkeypatch.setattr(store, "read", lambda layer_key: reads.append(layer_key) or original_read(layer_key))
    second = _build(manager, policy="scratch")
    # A distinct prompt keeps the scratch build's own computation identity, so its
    # publication wins its own row instead of racing the first build's row.
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results = _run(
        manager, _record(), REQUEST,
        _tasks("discourse", prompts={"discourse": PROMPTS["discourse"] + " Scratch pass."}),
        second,
    )
    assert reads == []  # the consult bypassed the store entirely
    assert len(calls) == 1  # the family was asked fresh
    assert results[0][2] is None
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None
    assert block["bypassed"] == 1 and block["hits"] == 0 and block["misses"] == 0
    assert block["published"] == 1  # decision 2: a scratch build still publishes


# --- failure discipline and the install gate --------------------------------------


def test_failed_family_never_publishes(monkeypatch, manager, traces):
    """§4.5: a failed family is not a layer; the next build re-asks honestly."""
    _stub(monkeypatch, {"primary-model": [RuntimeError("provider down")] * 6})
    first = _build(manager)
    results = _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    assert results[0][1] is None  # the family failed after its retry budget
    manager._close_stage_cache(first)
    assert get_stage_store(manager.repo.root).listing() == []  # nothing published

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    results2 = _run(manager, _record(), REQUEST, _tasks("discourse"), second)
    assert len(calls) == 1
    assert results2[0][2] is None


def test_install_gate_rejects_a_payload_outside_the_contract(monkeypatch, manager, traces):
    """§4.6 + §4.5: a foreign payload re-asks, counts as a miss, and stops shadowing.

    A hit skips the model call, never validation. The rejected installation is
    then treated as a miss (§4.5): the counts report it as one, the observed
    row is invalidated so the recomputed valid result replaces it, and a
    later build gets a genuine hit instead of recomputing forever.
    """
    record = _record()
    store = get_stage_store(manager.repo.root)
    store.publish_batch([sc.PublishEntry(
        layer_key=_family_key(record, REQUEST),
        stage="metadata_family",
        model_identity=enrichment._metadata_family_layer_model_identity(
            enrichment.provider_role_blocks(REQUEST)
        ),
        meta={"tampered": True},
        payload=json.dumps({"not": "a family answer"}).encode("utf-8"),
    )])
    calls = _stub(monkeypatch, {"primary-model": [REPLY]})
    build = _build(manager)
    results = _run(manager, record, REQUEST, _tasks("discourse"), build)
    assert len(calls) == 1  # the install gate rejected the payload; the family was re-asked
    assert results[0][1] == VALIDATED_REPLY
    assert "install-gate" in _warnings(manager, build)

    # Accurate reporting: the rejection is a miss with the invalidation reason,
    # not a hit, and the recomputed valid result published over the repaired key.
    manager._close_stage_cache(build)
    block = _stage_block(manager, build)
    assert block is not None
    assert block["hits"] == 0 and block["misses"] == 1
    assert block["invalidation_reasons"].get("install_gate_rejected") == 1
    assert block["published"] == 1

    # Successful subsequent reuse: the third build hits the repaired row with
    # no provider call.
    third = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    results3 = _run(manager, _record(), REQUEST, _tasks("discourse"), third)
    assert quiet == []
    assert results3[0][1] == VALIDATED_REPLY


def test_layer_payload_validation_is_the_install_gate():
    """The consult-time validator: only a current-schema, contradiction-free proposal installs."""
    assert enrichment._metadata_family_layer_payload(b"not json", FamilyAnswer) is None
    assert enrichment._metadata_family_layer_payload(b"[1, 2, 3]", FamilyAnswer) is None
    assert enrichment._metadata_family_layer_payload(b'{"no": "metadata"}', FamilyAnswer) is None
    assert enrichment._metadata_family_layer_payload(REPLY.encode("utf-8"), FamilyAnswer) == VALIDATED_REPLY
    contradictory = json.dumps({
        "metadata": {"label": "ok"},
        "field_assessments": {"speaker": {"reason": "Structured-output contradiction: the value conflicts."}},
    }).encode("utf-8")
    validated = enrichment._metadata_family_layer_payload(contradictory, AssessedAnswer)
    assert validated is not None
    assert enrichment._structured_output_contradiction_fields(validated) == ["speaker"]


def test_published_payload_is_a_machine_proposal_only(monkeypatch, manager, traces):
    """§4.7: the layer carries the machine proposal — never assertions or reviewer state."""
    recorded: list[dict] = []
    real_entry = sc.PublishEntry

    def spy(**kwargs):
        recorded.append(kwargs)
        return real_entry(**kwargs)

    monkeypatch.setattr(enrichment, "PublishEntry", spy)
    _stub(monkeypatch, {"primary-model": [REPLY]})
    build = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), build)
    assert recorded, "a valid proposal should have published"
    payload = json.loads(recorded[0]["payload"])
    assert set(payload) == set(FamilyAnswer.model_fields)  # only the response model's fields


# --- ledger disclosure and within-build follow-on reuse ---------------------------


def test_ledger_reports_origin_and_identity_strength(monkeypatch, manager, traces):
    """§4.9: the reused entry discloses its origin build and the reuse basis."""
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, _record(), REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    second = _build(manager)
    record = _record()
    _stub(monkeypatch, {"primary-model": []})
    _run(manager, record, REQUEST, _tasks("discourse"), second)
    entry = record["metadata_execution_ledger"]["discourse"]
    assert entry["state"] == "complete"
    assert entry["model_invocations"] == 0  # no model call was made
    assert entry["reuse_origin_build_id"] == first
    assert entry["reuse_identity_strength"] == "tag-only"
    assert entry["reuse_published_at"]
    # The within-build follow-on reuse inputs: the materialized gate can serve a
    # later pass in THIS build without consulting the layer again.
    assert entry["dependency_fingerprint"]
    assert entry["requested_fields"] == ["label"]
    assert not entry["residual_contradiction_fields"]
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None
    origins = {origin["build_id"] for origin in block["origins"]}
    assert first in origins
    assert block["identity_strengths"].get("tag-only") == 1


def test_a_resumed_build_reuses_its_own_published_rows(monkeypatch, manager, traces):
    """The layer is build-agnostic: a resumed build reuses its own earlier rows.

    The within-build checkpoint gate serves the ordinary resume; this pins the
    case where the within-build state is gone (a lost or reset ledger) and the
    build's own published proposals are the only memory left. The origin build
    is the build itself.
    """
    build = _build(manager)
    _stub(monkeypatch, {"primary-model": [REPLY]})
    _run(manager, _record(), REQUEST, _tasks("discourse"), build)  # computes and publishes

    record = _record()
    quiet = _stub(monkeypatch, {"primary-model": []})
    results = _run(manager, record, REQUEST, _tasks("discourse"), build)
    assert quiet == []  # the build's own row served the family
    assert results[0][1] == VALIDATED_REPLY
    entry = record["metadata_execution_ledger"]["discourse"]
    assert entry["state"] == "complete"
    assert entry["reuse_origin_build_id"] == build
    assert entry["model_invocations"] == 0
    manager._close_stage_cache(build)
    block = _stage_block(manager, build)
    assert block is not None and block["hits"] == 1


# --- the install gate end to end: human authority beats a cached proposal ---------


def _install_review_repo(tmp_path: Path) -> cbm.PdfCorpusRepository:
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = {
        "asset_id": "a", "sha256": "sha-a", "filename": "x.pdf",
        "page_count": 1, "block_count": 1, "ocr_pages": 0, "warnings": [],
        "metadata": {}, "pages": [{"page": 1, "width": 612, "height": 792}],
    }
    cb._json_write(repo.asset_meta_path(asset["asset_id"]), asset)
    repo.asset_blocks_path(asset["asset_id"]).write_text(
        json.dumps({
            "block_id": "b1", "page": 1, "bbox": [0, 0, 100, 100], "type": "paragraph",
            "text": SOURCE, "extraction_method": "native", "confidence": 1.0,
        }) + "\n", encoding="utf-8",
    )
    return repo


def _full_record(rid: str, **overrides) -> dict:
    record = {
        "record_id": rid, "record_revision": 1, "text": SOURCE, "text_length": len(SOURCE),
        "source_asset_id": "a", "source_block_ids": ["b1"],
        "source_spans": [{"block_id": "b1", "page": 1, "confidence": 1.0}],
        "pdf_pages": [1], "review_disposition": "pending", "accepted": False, "rejected": False,
        "metadata_field_status": {},
    }
    record.update(overrides)
    return record


def _create_build(repo, request: dict) -> str:
    return repo.create_build({
        "asset_id": "a", "source_sha256": "sha-a", "source_filename": "x.pdf",
        "source_page_count": 1, "source_block_count": 1,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": int(cb.CORPUS_PROFILES[cb.PROFILE_VERSION]["version"]),
        "provider": "ollama", "model": "test-model", "request": request, "manifest": {},
    })["build_id"]


def test_human_edit_changes_the_key_and_the_install_gate_keeps_the_human_value(tmp_path, monkeypatch, traces):
    """§8 row 16 / CORE-ID-011: a reviewer edit is honored, never overwritten by a layer.

    The family prompt binds the record's human-owned fields ("do not propose
    replacements"), so a human edit changes the computation identity: the layer
    cannot serve a proposal computed against a different prompt state, and the
    family recomputes. The fresh proposal installs through the ordinary
    reconciliation, where the human-confirmed speaker is kept.
    """
    repo = _install_review_repo(tmp_path)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    called: list[str] = []

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        called.append(schema_name)
        return {
            "metadata": {
                "speaker": "Model speaker", "region_type": "main_text",
                "primary_text": True, "discourse_role": "analysis",
            },
            "field_evidence": {}, "review_reason": "",
        }

    monkeypatch.setattr(manager, "_chat_json", fake)
    first = _create_build(repo, FAST_REQUEST)
    record_a = _full_record("r1")
    repo.save_records(first, [record_a])
    manager._enrich_record(record_a, {}, FAST_REQUEST, build_id=first)
    assert called == ["derridai_record_discourse"]
    manager._close_stage_cache(first)

    second = _create_build(repo, FAST_REQUEST)
    record_b = _full_record("r1", speaker="Human reviewer")
    record_b["metadata_field_status"]["speaker"] = {"status": "human_confirmed", "method": "human"}
    repo.save_records(second, [record_b])
    called.clear()
    manager._enrich_record(record_b, {}, FAST_REQUEST, build_id=second)
    # The human-owned binding changed the prompt: the layer did not serve the
    # first build's proposal; the family recomputed.
    assert called == ["derridai_record_discourse"]
    # The install gate (ordinary reconciliation) keeps the human-confirmed value.
    assert record_b["speaker"] == "Human reviewer"
    assert record_b["metadata_field_status"]["speaker"]["status"] == "human_confirmed"
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None
    assert block["hits"] == 0 and block["misses"] == 1  # the changed key missed
    assert block["published"] == 1  # the fresh proposal re-published under its own key

# --- F4: origin provenance and the producer-path claim ----------------------------


def test_reuse_entry_is_layer_sourced_and_never_claims_another_calls_path(monkeypatch, manager, traces):
    """F4: the reuse ledger entry discloses origin provenance and claims no path.

    The thread-local last path belongs to whichever call ran last on the
    thread: when a family's reuse entry is written after a sibling family
    computed, claiming ``session.identity()`` would attribute the sibling's
    producer path to the reused entry. The entry now marks its pipeline
    identity layer-sourced with an empty stage path, while a fresh entry in
    the same run still claims its own real path. The origin production
    provenance is disclosed from the row itself — it survives the origin
    build's deletion.
    """
    # Build 1 publishes only the discourse layer.
    record = _record()
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, record, REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)

    row = get_stage_store(manager.repo.root).read(_family_key(record, REQUEST)).row
    assert row is not None
    assert row.meta["origin_recovery_kind"] is None
    assert row.meta["origin_recovery_calls"] == 0
    assert row.meta["origin_escalated"] is False

    # Build 2 runs quotation (fresh — sets the thread-local path) BEFORE
    # discourse (reuse): the reuse entry must not pick up quotation's path.
    _stub(monkeypatch, {"primary-model": [REPLY]})
    second = _build(manager)
    reused = _record()
    _run(manager, reused, REQUEST, _tasks("quotation", "discourse"), second)
    ledger = reused["metadata_execution_ledger"]
    discourse_entry = ledger["discourse"]
    assert discourse_entry["reused_at"]
    assert discourse_entry["pipeline"]["layer_sourced"] is True
    assert discourse_entry["pipeline"]["stages"] == []
    assert discourse_entry["pipeline"]["pipeline_id"]  # session-level identity stays truthful
    assert discourse_entry["origin_recovery_kind"] is None
    assert discourse_entry["origin_recovery_calls"] == 0
    assert discourse_entry["origin_escalated"] is False
    # The fresh sibling in the same run still claims its own real path.
    quotation_entry = ledger["quotation"]
    assert "layer_sourced" not in quotation_entry["pipeline"]
    assert quotation_entry["pipeline"]["stages"]


def test_publish_records_truncation_recovery_provenance(monkeypatch, manager, traces):
    """F4: the origin meta records a recovered answer.

    A truncation failure recovered by the repair prompt is part of how the
    published answer was produced; the layer row discloses it so a reusing
    build's ledger can carry the provenance.
    """
    record = _record()
    truncated = RuntimeError("the response was truncated before its closing brace")
    _stub(monkeypatch, {"primary-model": [truncated, REPLY]})
    first = _build(manager)
    _run(manager, record, REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)
    row = get_stage_store(manager.repo.root).read(_family_key(record, REQUEST)).row
    assert row is not None
    assert row.meta["origin_recovery_kind"] == "truncated_output"
    assert row.meta["origin_recovery_calls"] == 1


def test_publish_records_escalation_provenance(monkeypatch, manager, traces):
    """F4: the origin meta records an escalated answer.

    When the primary role fails and the review role produces the answer, the
    escalation is part of the origin provenance disclosed on the row.
    """
    record = _record()
    review_request = {**REQUEST, "_review_provider": {"provider": "ollama", "model": "review-model"}}
    _stub(monkeypatch, {
        "primary-model": [RuntimeError("the primary provider exploded")],
        "review-model": [REPLY],
    })
    first = _build(manager)
    _run(manager, record, review_request, _tasks("discourse"), first)
    manager._close_stage_cache(first)
    row = get_stage_store(manager.repo.root).read(_family_key(record, review_request)).row
    assert row is not None
    assert row.meta["origin_escalated"] is True
    assert row.meta["origin_recovery_kind"] is None
    assert row.meta["origin_recovery_calls"] == 0


def test_publish_records_the_answering_role_for_a_direct_answer(monkeypatch, manager, traces):
    """F5: the origin identity names the role that answered.

    A direct primary answer discloses the primary role and the safe provider/
    model identifier — carried separately from the consumer configuration a
    reusing build's ledger context already holds.
    """
    record = _record()
    _stub(monkeypatch, {"primary-model": [REPLY]})
    first = _build(manager)
    _run(manager, record, REQUEST, _tasks("discourse"), first)
    manager._close_stage_cache(first)
    row = get_stage_store(manager.repo.root).read(_family_key(record, REQUEST)).row
    assert row is not None
    assert row.meta["origin_escalated"] is False
    assert row.meta["origin_answered_by_role"] == "primary"
    assert row.meta["origin_provider"] == "ollama"
    assert row.meta["origin_model"] == "primary-model"


def test_publish_records_the_answering_role_for_an_escalated_answer(monkeypatch, manager, traces):
    """F5: an escalated answer discloses the review role that produced it."""
    record = _record()
    review_request = {**REQUEST, "_review_provider": {"provider": "ollama", "model": "review-model"}}
    _stub(monkeypatch, {
        "primary-model": [RuntimeError("the primary provider exploded")],
        "review-model": [REPLY],
    })
    first = _build(manager)
    _run(manager, record, review_request, _tasks("discourse"), first)
    manager._close_stage_cache(first)
    row = get_stage_store(manager.repo.root).read(_family_key(record, review_request)).row
    assert row is not None
    assert row.meta["origin_escalated"] is True
    assert row.meta["origin_answered_by_role"] == "review"
    assert row.meta["origin_provider"] == "ollama"
    assert row.meta["origin_model"] == "review-model"


def test_review_first_pipeline_discloses_the_answering_role(monkeypatch, manager, traces):
    """F5: a review-first pipeline's direct answer names the review role.

    The pipeline compile rule only requires the two roles to differ, so a
    review-first configuration is legal: one step answers, the escalation
    flag stays False, yet the answer came from the review role. The flag
    alone cannot identify the responder; the role field can (external
    review F5).
    """
    record = _record()
    review_request = {**REQUEST, "_review_provider": {"provider": "ollama", "model": "review-model"}}
    source = built_in_pipeline("corpus.metadata_enrichment.current", 2)
    pipeline = source.model_copy(deep=True)
    role_swap = {"primary": "review", "review": "primary"}
    for stage in pipeline.stages:
        stage.config = {
            **stage.config,
            "provider_role": role_swap[str(stage.config.get("provider_role") or "")],
        }
    pipeline = pipeline.model_copy(update={
        "pipeline_id": "corpus.metadata_enrichment.review-first", "built_in": False,
    })
    monkeypatch.setattr(
        manager_module.pipeline_manager,
        "resolve",
        lambda _feature: {
            "pipeline": pipeline.model_dump(mode="json"),
            "pipeline_hash": pipeline_hash(pipeline),
        },
    )
    first = _build(manager)
    calls = _stub(monkeypatch, {"review-model": [REPLY]})
    _run(manager, record, review_request, _tasks("discourse"), first)
    assert [call["model"] for call in calls] == ["review-model"]  # the entry role answered
    manager._close_stage_cache(first)
    row = get_stage_store(manager.repo.root).read(_family_key(record, review_request)).row
    assert row is not None
    assert row.meta["origin_escalated"] is False  # one step answered...
    assert row.meta["origin_answered_by_role"] == "review"  # ...but it was the review role
    assert row.meta["origin_provider"] == "ollama"
    assert row.meta["origin_model"] == "review-model"


def test_reuse_after_origin_deletion_discloses_the_answering_identity(monkeypatch, manager, traces):
    """F5: the origin identity survives the origin build's deletion.

    A later build reuses the row after the origin's workspace is gone: the
    reuse ledger entry still names the role and the safe provider/model
    identifier that produced the published answer — disclosed from the row
    itself — and keeps them separate from the consumer's own configuration.
    """
    record = _record()
    review_request = {**REQUEST, "_review_provider": {"provider": "ollama", "model": "review-model"}}
    _stub(monkeypatch, {
        "primary-model": [RuntimeError("the primary provider exploded")],
        "review-model": [REPLY],
    })
    first = _build(manager)
    _run(manager, record, review_request, _tasks("discourse"), first)
    manager._close_stage_cache(first)
    manager.repo.delete_build_files(first)

    second = _build(manager)
    quiet = _stub(monkeypatch, {})
    reused = _record("r2")
    _run(manager, reused, review_request, _tasks("discourse"), second)
    assert quiet == []  # the layer served the family; no provider call at all
    entry = reused["metadata_execution_ledger"]["discourse"]
    assert entry["reuse_origin_build_id"] == first
    assert entry["origin_escalated"] is True
    assert entry["origin_answered_by_role"] == "review"
    assert entry["origin_provider"] == "ollama"
    assert entry["origin_model"] == "review-model"
    # The ledger context still describes the consumer's configuration —
    # the origin identity is carried separately (external review F5).
    assert entry["provider"] == "ollama"
    assert entry["model"] == "primary-model"
