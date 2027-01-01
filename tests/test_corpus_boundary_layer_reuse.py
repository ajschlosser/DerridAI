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

"""The boundary stage consumes the cross-build stage cache (plan increment I6).

Why: the build-local checkpoint only helps a resumed build. A repeated build of the same
content re-asked every ambiguous boundary question, even though an earlier build had
already adjudicated exactly those transitions under exactly the same certification. How:
each pending transition consults a per-transition layer key (§4.3 — the prompt version,
both blocks' ids and rendered text digests, manifest context, profile dimensions,
candidate signals, the response contract, stage limits, the full generation dump, the
provider role blocks, and the pipeline certification), and each chunk's genuine model
adjudications publish on arrival. These tests drive the real ``_segment`` path with
scripted provider replies: the §8 matrix rows as they apply to the boundary column
(identical build, moved identity, profile dimensions, batch composition, model, prompt
contract bump, pipeline certification), the scratch policy's zero-read contract, mixed
hit/miss batches, the CORE-ID-014 guards through the layer (failures and omissions
never publish), first-valid-publisher-wins under a real publication race, ledger
origin reporting, the install gate's re-validation of a tampered payload, and the
unresolvable-pipeline discipline (no certification, no consult, no publication).

The sibling-sensitivity characterization gate (I6) resolved batch composition and
sibling transitions as deliberate non-dependencies of the key; these tests pin that
resolution where it is observable.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.corpus import corpus_segmentation_execution as cse
from app.corpus import stage_cache as sc
from app.corpus.corpus_models import segmentation_dimensions_for_profile
from app.corpus.stage_cache import get_stage_store
from app.pipelines import manager as manager_module
from app.pipelines import store as store_module
from app.pipelines.defaults import built_in_pipeline
from app.pipelines.service import pipeline_hash

BUILT_IN = ("corpus.segmentation.current", 1)
REQUEST: dict[str, object] = {"provider": "ollama", "model": "primary-model"}
SOURCE = "A stable philosophical paragraph continues its argument."
SPLIT_B5 = '{"decisions": [{"after": "b5", "decision": "split", "confidence": 0.9, "changes": ["speaker"]}]}'
SPLIT_B7 = '{"decisions": [{"after": "b7", "decision": "split", "confidence": 0.9, "changes": ["speaker"]}]}'


@pytest.fixture
def traces(monkeypatch):
    saved = []
    monkeypatch.setattr(store_module.pipeline_store, "put_run", lambda trace: saved.append(trace) or trace)
    return saved


@pytest.fixture
def manager(tmp_path: Path):
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)


def _build(manager, *, asset_id: str = "a", filename: str = "x.pdf", policy: str | None = None) -> str:
    request = {"stage_cache_policy": policy} if policy else {}
    return manager.repo.create_build({
        "asset_id": asset_id, "source_sha256": "x", "source_filename": filename, "source_page_count": 1,
        "source_block_count": 12, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 7, "provider": "ollama", "model": "test", "request": request, "warnings": [],
    })["build_id"]


def _blocks(count: int = 12) -> list[dict[str, object]]:
    return [{"block_id": f"b{i}", "page": 1, "type": "paragraph", "text": SOURCE} for i in range(count)]


def _candidate(index: int) -> dict[str, object]:
    return {
        "after_block_id": f"b{index}", "next_block_id": f"b{index + 1}",
        "signals": ["quotation_frame_change"], "candidate_score": 0.6,
        "source": "test", "index": index, "protected": False,
    }


def _stub(monkeypatch, replies: dict[str, list[object]]) -> list[dict[str, str]]:
    """Script one reply queue per model; a BaseException instance is raised, anything else is returned."""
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


def _use_profile(manager, monkeypatch, build_id: str, overrides: dict[str, object] | None = None) -> None:
    base = type(manager)._profile_for(manager, build_id)
    merged = {**base, **(overrides or {})}
    monkeypatch.setattr(manager, "_profile_for", lambda _build_id: merged)


def _run_pass(
    manager,
    monkeypatch,
    build_id: str,
    *,
    indexes: tuple[int, ...] = (5,),
    request: dict[str, object] | None = None,
    profile_overrides: dict[str, object] | None = None,
) -> list[dict]:
    """Run one real segmentation pass over scripted candidates for an existing build."""
    candidates = [_candidate(i) for i in indexes]
    monkeypatch.setattr(cse, "_deterministic_boundary_candidates", lambda blocks, profile: candidates)
    _use_profile(manager, monkeypatch, build_id, profile_overrides)
    return manager._segment(_blocks(), {}, request or REQUEST, build_id)


def _layer_key(
    manager,
    build_id: str,
    *,
    index: int = 5,
    request: dict[str, object] | None = None,
    profile_overrides: dict[str, object] | None = None,
) -> str:
    """The exact boundary layer key the integration computes for one transition."""
    request = request or REQUEST
    base = type(manager)._profile_for(manager, build_id)
    merged = {**base, **(profile_overrides or {})}
    blocks = _blocks()
    pipeline = cse._stable_pipeline_identity(request)
    assert pipeline is not None
    return cse._boundary_layer_key(
        _candidate(index), blocks[index], blocks[index + 1], request, {},
        boundary_dimensions=segmentation_dimensions_for_profile(merged),
        profile=merged, pipeline=pipeline,
    )


def _sources(boundaries: list[dict]) -> dict[str, str]:
    return {str(b.get("after_block_id")): str(b.get("source")) for b in boundaries}


def _warnings(manager, build_id: str) -> str:
    return " ".join(str(w) for w in manager.repo.get_build(build_id).get("warnings") or [])


def _stage_block(manager, build_id: str) -> dict | None:
    return manager.repo.get_build(build_id).get("stage_cache", {}).get("stages", {}).get("boundary")


# --- §8 matrix rows, boundary column -------------------------------------------------


def test_identical_repeated_build_answers_from_the_layer(monkeypatch, manager, traces):
    """Matrix row 1: an identical repeated build reuses the layer instead of re-asking."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    first_boundaries = _run_pass(manager, monkeypatch, first)
    assert _sources(first_boundaries).get("b5") == "local_batch_classifier"

    second = _build(manager)
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    second_boundaries = _run_pass(manager, monkeypatch, second)
    assert quiet_calls == []  # the transition was never re-asked
    assert _sources(second_boundaries).get("b5") == "cross_build_layer_classifier"
    # The layer hit installed the split exactly as a fresh adjudication would.
    assert any(str(b.get("after_block_id")) == "b5" for b in second_boundaries)


def test_build_and_asset_identity_do_not_leak_into_the_key(monkeypatch, manager, traces):
    """Matrix row 2: identical content under another build/asset identity still hits.

    The boundary key binds block ids and rendered text digests — never Record ids,
    filenames, build ids, or asset ids — so a repeated build of the same content
    reuses the layer even though every identity above the blocks moved.
    """
    first = _build(manager, asset_id="asset-a", filename="first.pdf")
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)

    second = _build(manager, asset_id="asset-b", filename="second.pdf")
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    second_boundaries = _run_pass(manager, monkeypatch, second)
    assert quiet_calls == []
    assert _sources(second_boundaries).get("b5") == "cross_build_layer_classifier"


def test_profile_dimension_change_misses_the_layer(monkeypatch, manager, traces):
    """Matrix row 7: boundary dimensions are a key input — changing them is a miss."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)

    second = _build(manager)
    changed_dimensions = {
        "segmentation_contract": {
            "profile": "derrida_scholarly",
            "boundary_dimensions": ["speaker", "stance", "target", "quotation_frame", "discourse_role"],
        },
    }
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, second, profile_overrides=changed_dimensions)
    assert len(calls) == 1  # re-asked: the profile's segmentation semantics changed
    store = get_stage_store(manager.repo.root)
    assert len(store.listing()) == 2  # both dimension sets now hold their own row


def test_batch_composition_change_still_hits(monkeypatch, manager, traces):
    """Matrix row 7: budget/routing move batch composition, which is not a key input.

    The first build adjudicated both transitions in single-transition batches; the
    second would need one batched call. The per-transition keys (the sibling-
    sensitivity gate's resolution) let both hits stand without any call.
    """
    first = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5, SPLIT_B7]})
    _run_pass(manager, monkeypatch, first, indexes=(5, 7), profile_overrides={"boundary_batch_size": 1})
    assert len(calls) == 2  # two single-transition batches

    second = _build(manager)
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    second_boundaries = _run_pass(
        manager, monkeypatch, second, indexes=(5, 7), profile_overrides={"boundary_batch_size": 6}
    )
    assert quiet_calls == []
    sources = _sources(second_boundaries)
    assert sources.get("b5") == "cross_build_layer_classifier"
    assert sources.get("b7") == "cross_build_layer_classifier"


def test_model_change_misses_the_layer(monkeypatch, manager, traces):
    """Matrix row 8: the segmentation model is a key input — a different model misses."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)

    second = _build(manager)
    other_request = {**REQUEST, "model": "other-model"}
    calls = _stub(monkeypatch, {"other-model": [SPLIT_B5]})
    second_boundaries = _run_pass(manager, monkeypatch, second, request=other_request)
    assert len(calls) == 1  # re-asked under the new model
    assert _sources(second_boundaries).get("b5") == "local_batch_classifier"

    # The original model's layer is intact and still answers the original model.
    third = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    third_boundaries = _run_pass(manager, monkeypatch, third)
    assert quiet == []
    assert _sources(third_boundaries).get("b5") == "cross_build_layer_classifier"


def test_reviewer_generation_change_misses_the_layer(monkeypatch, manager, traces):
    """The review role's generation options are part of the computation identity.

    An escalated decision is answered with the review role's own generation
    settings (the execution path passes the whole role configuration through),
    so two builds whose review roles differ only in decoding parameters compute
    under different responder settings and must not share a layer (external
    review F3). Identical review settings still hit.
    """
    reviewer = {"provider": "ollama", "model": "review-model", "generation": {"temperature": 0.1}}
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first, request={**REQUEST, "_review_provider": reviewer})

    second = _build(manager)
    changed = {**REQUEST, "_review_provider": {**reviewer, "generation": {"temperature": 0.7}}}
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    second_boundaries = _run_pass(manager, monkeypatch, second, request=changed)
    assert len(calls) == 1  # re-asked: the review role's decoding changed
    assert _sources(second_boundaries).get("b5") == "local_batch_classifier"

    # Identical review settings reuse what the changed-settings build published.
    third = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    third_boundaries = _run_pass(manager, monkeypatch, third, request=changed)
    assert quiet == []
    assert _sources(third_boundaries).get("b5") == "cross_build_layer_classifier"


def test_prompt_contract_bump_is_a_guaranteed_miss(monkeypatch, manager, traces):
    """Matrix row 14 / DoD: a contract bump is a miss for the bumped contract, never a reinterpretation."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)

    # Bump the segmentation prompt contract version for one build only.
    bumper = pytest.MonkeyPatch()
    bumper.setattr(cse, "SEGMENTATION_PROMPT_VERSION", "test-bump-v99")
    try:
        second = _build(manager)
        calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
        _run_pass(manager, monkeypatch, second)
        assert len(calls) == 1  # the bumped contract cannot reuse the old layer
    finally:
        bumper.undo()

    store = get_stage_store(manager.repo.root)
    assert len(store.listing()) == 2  # each contract version holds its own row
    # The original contract's layer is intact and still answers.
    third = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    _run_pass(manager, monkeypatch, third)
    assert quiet == []


def test_pipeline_change_misses_and_leaves_the_other_certification_intact(monkeypatch, manager, traces):
    """Matrix rows 21/22: the pipeline certification is a key input — conservative by design."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)

    # Resolve a different segmentation pipeline: same stages, different id and canonical hash.
    switcher = pytest.MonkeyPatch()
    source = built_in_pipeline(*BUILT_IN)
    pipeline = source.model_copy(update={"pipeline_id": "corpus.segmentation.custom", "built_in": False})
    switcher.setattr(
        manager_module.pipeline_manager,
        "resolve",
        lambda _feature: {"pipeline": pipeline.model_dump(mode="json"), "pipeline_hash": pipeline_hash(pipeline)},
    )
    try:
        second = _build(manager)
        calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
        _run_pass(manager, monkeypatch, second)
        assert len(calls) == 1  # a decision under a different certification is not evidence
    finally:
        switcher.undo()

    store = get_stage_store(manager.repo.root)
    assert len(store.listing()) == 2  # both certifications now hold a row
    # The original pipeline still hits its own row.
    third = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    _run_pass(manager, monkeypatch, third)
    assert quiet == []


# --- policy, batch filter, and the CORE-ID-014 guards --------------------------------


def test_scratch_build_never_reads_the_store_but_still_publishes(monkeypatch, manager, traces):
    """DoD: a scratch-policy build gets ZERO store reads; its own results still publish (decision 2)."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)

    store = get_stage_store(manager.repo.root)
    reads: list[str] = []
    original_read = store.read

    def counting_read(layer_key):
        reads.append(layer_key)
        return original_read(layer_key)

    monkeypatch.setattr(store, "read", counting_read)

    scratch = _build(manager, policy="scratch")
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B7]})
    scratch_boundaries = _run_pass(manager, monkeypatch, scratch, indexes=(7,))
    assert reads == []  # the consult bypassed the store entirely
    assert len(calls) == 1  # the question was asked
    assert _sources(scratch_boundaries).get("b7") == "local_batch_classifier"

    manager._close_stage_cache(scratch)
    block = _stage_block(manager, scratch)
    assert block is not None
    assert block["bypassed"] == 1 and block["hits"] == 0 and block["misses"] == 0
    assert block["published"] == 1  # decision 2: a scratch build still publishes its own results
    assert len(store.listing()) == 2  # b5's row + b7's row


def test_mixed_batch_asks_only_the_misses(monkeypatch, manager, traces):
    """A batch with one layer hit re-asks only the miss; the hit never reaches the provider."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first, indexes=(5,))

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B7]})
    second_boundaries = _run_pass(
        manager, monkeypatch, second, indexes=(5, 7), profile_overrides={"boundary_batch_size": 6}
    )
    assert len(calls) == 1
    prompt = calls[0]["prompt"]
    assert "TRANSITION b7 -> b8" in prompt
    assert "TRANSITION b5 -> b6" not in prompt  # the layer hit never reached the provider
    sources = _sources(second_boundaries)
    assert sources.get("b5") == "cross_build_layer_classifier"
    assert sources.get("b7") == "local_batch_classifier"


def test_omitted_transition_is_reasked_and_never_published(monkeypatch, manager, traces):
    """CORE-ID-014 through the layer: an omitted transition's KEEP fallback is not an adjudication."""
    first = _build(manager)
    # One batched call that answers b5 but omits b7.
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first, indexes=(5, 7), profile_overrides={"boundary_batch_size": 6})

    store = get_stage_store(manager.repo.root)
    assert len(store.listing()) == 1  # only b5's genuine adjudication published

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B7]})
    second_boundaries = _run_pass(
        manager, monkeypatch, second, indexes=(5, 7), profile_overrides={"boundary_batch_size": 6}
    )
    assert len(calls) == 1
    prompt = calls[0]["prompt"]
    assert "TRANSITION b7 -> b8" in prompt
    assert "TRANSITION b5 -> b6" not in prompt  # b5 hit the layer
    sources = _sources(second_boundaries)
    assert sources.get("b5") == "cross_build_layer_classifier"
    assert sources.get("b7") == "local_batch_classifier"  # b7 re-asked; the real answer published


def test_failed_batch_publishes_nothing(monkeypatch, manager, traces):
    """A failed call is not an adjudication: nothing publishes, and the next build re-asks."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [RuntimeError("provider down")]})
    _run_pass(manager, monkeypatch, first)
    assert get_stage_store(manager.repo.root).listing() == []

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    second_boundaries = _run_pass(manager, monkeypatch, second)
    assert len(calls) == 1  # re-asked
    assert _sources(second_boundaries).get("b5") == "local_batch_classifier"


# --- concurrency, ledger, install gate, and the unresolvable pipeline ----------------


def test_two_builds_racing_the_same_publication_keep_one_row(monkeypatch, manager, traces):
    """§4.11 first-valid-publisher-wins through the real segmentation path.

    Both builds consult before either publishes (the barrier in the stub guarantees
    it: a build reaches the model call only after its consult missed, and it cannot
    publish before the other build reaches the barrier). One row survives; the
    loser's ledger reports the winner's origin.

    Two capacity gates would otherwise serialize the calls and a barrier under
    serialization only times out: the per-provider ``provider_generation`` gate
    (limit from ``max_concurrent_requests``, default 1) and, for provider
    "ollama" only, a PROCESS-WIDE ``ollama_runtime`` gate that no request can
    raise. The race therefore uses a non-ollama provider and raises the
    per-provider limit, so both builds' calls are genuinely in flight at once.
    Neither knob is a layer-key input, so both builds still compute the same key
    and race it.
    """
    build_a = _build(manager)
    build_b = _build(manager)
    candidate = _candidate(5)
    monkeypatch.setattr(cse, "_deterministic_boundary_candidates", lambda _blocks, _profile: [candidate])
    _use_profile(manager, monkeypatch, build_a)
    racing_request = {**REQUEST, "provider": "vllm", "max_concurrent_requests": 2}

    barrier = threading.Barrier(2)

    def racing_chat_complete(**_kwargs):
        barrier.wait(timeout=30)
        return SPLIT_B5

    monkeypatch.setattr(cbm, "chat_complete", racing_chat_complete)

    errors: list[BaseException] = []

    def run(build_id: str) -> None:
        try:
            manager._segment(_blocks(), {}, racing_request, build_id)
        except BaseException as exc:  # noqa: BLE001 - surfaced in the main thread below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(bid,)) for bid in (build_a, build_b)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors
    assert not any(thread.is_alive() for thread in threads)

    rows = get_stage_store(manager.repo.root).listing()
    assert len(rows) == 1  # one row survived the race
    winner = rows[0].origin_build_id
    assert winner in {build_a, build_b}

    manager._close_stage_cache(build_a)
    manager._close_stage_cache(build_b)
    accounting = {bid: _stage_block(manager, bid) for bid in (build_a, build_b)}
    assert all(block is not None for block in accounting.values())
    published_total = sum(block["published"] for block in accounting.values())  # type: ignore[index]
    skipped_total = sum(block["publication_skipped"] for block in accounting.values())  # type: ignore[index]
    assert published_total == 1 and skipped_total == 1
    loser = build_b if winner == build_a else build_a
    loser_origins = {origin["build_id"] for origin in accounting[loser]["origins"]}  # type: ignore[index]
    assert winner in loser_origins  # the ledger says who won


def test_ledger_reports_hits_and_origins(monkeypatch, manager, traces):
    """DoD: the build ledger shows where a reused decision came from (and that a hit does not republish)."""
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)
    manager._close_stage_cache(first)
    first_block = _stage_block(manager, first)
    assert first_block is not None and first_block["published"] == 1

    second = _build(manager)
    quiet = _stub(monkeypatch, {"primary-model": []})
    _run_pass(manager, monkeypatch, second)
    assert quiet == []
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None
    assert block["hits"] == 1
    assert block["misses"] == 0
    assert block["published"] == 0  # a layer hit is never re-published
    origins = {origin["build_id"] for origin in block["origins"]}
    assert first in origins  # the ledger says which build the decision came from
    assert block["identity_strengths"].get("tag-only") == 1


def test_corrupt_layer_payload_is_a_safe_miss_with_a_warning(monkeypatch, manager, traces):
    """The install gate re-validates: a payload outside the current contract is a visible miss, never an install."""
    build_id = _build(manager)
    key = _layer_key(manager, build_id)
    store = get_stage_store(manager.repo.root)
    store.publish_batch([sc.PublishEntry(
        layer_key=key,
        stage="boundary",
        model_identity=cse._boundary_layer_identity(REQUEST),
        meta={"tampered": True},
        payload=json.dumps({
            "after_block_id": "b5", "decision": "explode", "confidence": 0.9, "changes": [],
        }).encode("utf-8"),
    )])

    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    boundaries = _run_pass(manager, monkeypatch, build_id)
    assert len(calls) == 1  # the install gate rejected the payload; the transition was re-asked
    assert _sources(boundaries).get("b5") == "local_batch_classifier"
    assert "install-gate" in _warnings(manager, build_id)


def test_unresolvable_pipeline_neither_consults_nor_publishes(monkeypatch, manager, traces):
    """No certification, no equivalence: the layer is not consulted, and nothing publishes.

    The question becomes the same visible failure an unresolvable pipeline
    produces with nothing cached — never a silent layer hit.
    """
    first = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, first)

    store = get_stage_store(manager.repo.root)
    reads: list[str] = []
    original_read = store.read

    def counting_read(layer_key):
        reads.append(layer_key)
        return original_read(layer_key)

    monkeypatch.setattr(store, "read", counting_read)

    def _unresolvable(_feature):
        raise RuntimeError("no segmentation pipeline is resolvable")

    monkeypatch.setattr(manager_module.pipeline_manager, "resolve", _unresolvable)

    second = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, second)
    assert calls == []  # the question became a visible failure, not a cache hit
    assert reads == []  # and not even a consult: no certification, no equivalence
    assert not any(b.get("source") == "cross_build_layer_classifier" for b in boundaries)
    assert "kept without a model call" in _warnings(manager, second)
    manager._close_stage_cache(second)
    # A build that never touched the cache machinery has no client and no block.
    assert _stage_block(manager, second) is None
