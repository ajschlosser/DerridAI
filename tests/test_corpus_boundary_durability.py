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

"""Boundary decisions become durable the moment the batch call that produced them completes.

Why: before this increment the segmentation pass collected every chunk's result first and wrote
the decision checkpoint only afterwards, so a crash or cancellation mid-pass discarded every
adjudication made so far — and a resumed pass reused failed and omitted answers as if they were
real adjudications. How: each chunk now commits under the repository's checkpoint lock (the
shared decisions mutation and its serialization happen together, so concurrent workers cannot
interleave one with the other), and the reuse gate re-asks any question whose cached answer
failed, was omitted, or came from a different pipeline. These tests drive the real ``_segment``
path with scripted provider replies: a simulated process crash, a provider failure, omitted
transitions, a pipeline switch, an entry with unknown provenance, an unresolvable pipeline
(cached decisions are unverifiable evidence, never silently reused), a partial final batch,
and barrier-synchronized concurrent commits.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.corpus import corpus_segmentation_execution as cse
from app.corpus.stage_cache import get_stage_store
from app.pipelines import manager as manager_module
from app.pipelines import store as store_module
from app.pipelines.defaults import built_in_pipeline
from app.pipelines.service import pipeline_hash

BUILT_IN = ("corpus.segmentation.current", 1)
REQUEST: dict[str, object] = {"provider": "ollama", "model": "primary-model"}
SOURCE = "A stable philosophical paragraph continues its argument."
SPLIT_B5 = '{"decisions": [{"after": "b5", "decision": "split", "confidence": 0.9, "changes": ["speaker"]}]}'


class _Crash(BaseException):
    """A simulated process death: it slips past every ``except Exception`` in the call chain."""


@pytest.fixture
def traces(monkeypatch):
    saved = []
    monkeypatch.setattr(store_module.pipeline_store, "put_run", lambda trace: saved.append(trace) or trace)
    return saved


@pytest.fixture
def manager(tmp_path: Path):
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)


def _build(manager) -> str:
    return manager.repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1,
        "source_block_count": 12, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 7, "provider": "ollama", "model": "test", "request": {}, "warnings": [],
    })["build_id"]


def _blocks(count: int = 12) -> list[dict[str, object]]:
    return [{"block_id": f"b{i}", "page": 1, "type": "paragraph", "text": SOURCE} for i in range(count)]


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


def _batch(ids: list[str]) -> str:
    return json.dumps({"decisions": [
        {"after": bid, "decision": "split", "confidence": 0.9, "changes": ["speaker"]} for bid in ids
    ]})


def _switch_pipeline(monkeypatch) -> None:
    """Resolve a different segmentation pipeline: same stages, different id and canonical hash."""
    source = built_in_pipeline(*BUILT_IN)
    pipeline = source.model_copy(update={"pipeline_id": "corpus.segmentation.custom", "built_in": False})
    monkeypatch.setattr(
        manager_module.pipeline_manager,
        "resolve",
        lambda _feature: {"pipeline": pipeline.model_dump(mode="json"), "pipeline_hash": pipeline_hash(pipeline)},
    )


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
    candidates = [
        {
            "after_block_id": f"b{i}", "next_block_id": f"b{i + 1}", "signals": ["quotation_frame_change"],
            "candidate_score": 0.6, "source": "test", "index": i, "protected": False,
        }
        for i in indexes
    ]
    monkeypatch.setattr(cse, "_deterministic_boundary_candidates", lambda blocks, profile: candidates)
    # The class attribute is read so a second pass in the same test is unaffected by the first
    # pass's instance patch.
    base = type(manager)._profile_for(manager, build_id)
    merged = {**base, **(profile_overrides or {})}
    monkeypatch.setattr(manager, "_profile_for", lambda _build_id: merged)
    return manager._segment(_blocks(), {}, request or REQUEST, build_id)


def _decisions(manager, build_id: str) -> dict:
    return manager.repo.load_checkpoint(build_id, "local_boundary_state", {}).get("decisions", {})


def test_crash_mid_pass_keeps_committed_decisions_and_never_repeats_work(monkeypatch, manager, traces):
    build_id = _build(manager)
    calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5, _Crash()]})
    with pytest.raises(_Crash):
        _run_pass(manager, monkeypatch, build_id, indexes=(5, 7), profile_overrides={"boundary_batch_size": 1})
    assert len(calls) == 2  # chunk 1 answered; chunk 2 died mid-call

    # The first chunk committed before the crash; the second was in flight when it died.
    assert set(_decisions(manager, build_id)) == {"b5"}

    # Resume: only the transition whose answer was lost is asked again.
    resume_calls = _stub(monkeypatch, {"primary-model": [_batch(["b7"])]})
    boundaries = _run_pass(manager, monkeypatch, build_id, indexes=(5, 7), profile_overrides={"boundary_batch_size": 1})
    assert len(resume_calls) == 1  # the committed b5 decision is never repeated
    sources = {str(b.get("after_block_id")): b.get("source") for b in boundaries}
    assert sources.get("b5") == "cached_local_classifier"
    assert sources.get("b7") == "local_batch_classifier"


def test_concurrent_crash_loses_only_the_in_flight_chunk(monkeypatch, manager, traces):
    build_id = _build(manager)
    # Two chunks, two workers: both calls are in flight at once. The b7 chunk
    # answers first and commits; the b5 chunk's call dies. The pool is waited
    # for before the exception surfaces, so b7's commit is durable by then.
    indexes = (5, 7)
    barrier = threading.Barrier(2)
    bookkeeping = threading.Lock()
    asked: list[str] = []

    def out_of_order_provider(**kwargs):
        match = re.search(r"TRANSITION (b\d+) ->", kwargs["prompt"])
        assert match, f"prompt does not name a transition: {str(kwargs['prompt'])[:200]}"
        bid = match.group(1)
        with bookkeeping:
            asked.append(bid)
        barrier.wait(timeout=30)
        if bid == "b5":
            raise _Crash()
        return _batch([bid])

    monkeypatch.setattr(cbm, "chat_complete", out_of_order_provider)
    concurrent_request = {**REQUEST, "provider": "openai", "max_concurrent_requests": 2}
    with pytest.raises(_Crash):
        _run_pass(
            manager, monkeypatch, build_id, indexes=indexes,
            request=concurrent_request, profile_overrides={"boundary_batch_size": 1},
        )
    assert sorted(asked) == ["b5", "b7"]

    # b7 committed durably before the crash surfaced; b5 was in flight and is lost.
    assert set(_decisions(manager, build_id)) == {"b7"}

    # Resume: exactly the undurable in-flight transition is re-asked.
    resume_calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    boundaries = _run_pass(
        manager, monkeypatch, build_id, indexes=indexes,
        request=concurrent_request, profile_overrides={"boundary_batch_size": 1},
    )
    assert len(resume_calls) == 1
    sources = {str(b.get("after_block_id")): b.get("source") for b in boundaries}
    assert sources.get("b5") == "local_batch_classifier"
    assert sources.get("b7") == "cached_local_classifier"


def test_pre_change_checkpoint_entry_is_reused_without_modification(monkeypatch, manager, traces):
    build_id = _build(manager)
    blocks = _blocks()
    fingerprint = manager._boundary_cache_fingerprint(blocks[5], blocks[6], REQUEST, manifest={})
    # The exact entry shape the pre-change code wrote: pair, failure, fingerprint,
    # and the answering pass's full session identity. The fingerprint algorithm is
    # unchanged, so a file written before this increment matches a resumed pass.
    identity = {**(cse._stable_pipeline_identity(REQUEST) or {}), "trace_id": "legacy-run", "stages": []}
    legacy = {
        "decisions": {
            "b5": {
                "pair": {
                    "after_block_id": "b5", "decision": "split", "confidence": 0.9,
                    "changes": ["speaker"], "source": "local_batch_classifier",
                },
                "failure": None,
                "fingerprint": fingerprint,
                "pipeline": identity,
            }
        }
    }
    manager.repo.save_checkpoint(build_id, "local_boundary_state", legacy)

    # It resumes unchanged: no new call, the stored split is applied.
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, build_id, indexes=(5,))
    assert quiet_calls == []
    assert [b["after_block_id"] for b in boundaries if b.get("source") == "cached_local_classifier"] == ["b5"]


def test_failed_batch_decision_is_never_reused_and_is_replaced_on_success(monkeypatch, manager, traces):
    build_id = _build(manager)
    _stub(monkeypatch, {"primary-model": [RuntimeError("provider down")]})
    _run_pass(manager, monkeypatch, build_id)

    # The failure settled the boundary as KEEP and stays visible.
    build = manager.repo.get_build(build_id)
    assert build["boundary_classifier_failure_count"] == 1
    entry = _decisions(manager, build_id)["b5"]
    assert entry["failure"]  # recorded as a failure, not as an adjudication
    assert entry["pair"]["source"] == cse._OMISSION_SOURCE  # deterministic KEEP fallback

    # Resume: the failed question is asked again instead of being silently settled.
    retry_calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    boundaries = _run_pass(manager, monkeypatch, build_id)
    assert len(retry_calls) == 1
    entry = _decisions(manager, build_id)["b5"]
    assert not entry["failure"] and entry["pair"]["decision"] == "split"
    assert [b["after_block_id"] for b in boundaries if b.get("source") == "local_batch_classifier"] == ["b5"]
    # The cumulative metric still shows the failure happened.
    assert manager.repo.get_build(build_id)["llm_metrics"]["local_boundary_classifier_failures"] == 1

    # A later pass reuses the successful decision without a new call.
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, build_id)
    assert quiet_calls == []
    assert [b["after_block_id"] for b in boundaries if b.get("source") == "cached_local_classifier"] == ["b5"]


def test_omitted_transition_is_counted_and_reasked_instead_of_reused(monkeypatch, manager, traces):
    build_id = _build(manager)
    # One batch of two transitions; the reply answers only the first, omitting the second.
    _stub(monkeypatch, {"primary-model": [_batch(["b5"])]})
    boundaries = _run_pass(manager, monkeypatch, build_id, indexes=(5, 7))

    build = manager.repo.get_build(build_id)
    assert build["boundary_classifier_omission_count"] == 1
    assert build["llm_metrics"]["local_boundary_classifier_omissions"] == 1
    # The omission settled as KEEP: no split boundary was produced for it.
    assert not any(str(b.get("after_block_id")) == "b7" for b in boundaries)

    entry = _decisions(manager, build_id)["b7"]
    assert entry["failure"] is None  # the call itself succeeded; the transition was skipped
    assert entry["pair"]["source"] == cse._OMISSION_SOURCE

    # Resume: an omission is not an adjudication; the transition is asked again.
    retry_calls = _stub(monkeypatch, {"primary-model": [_batch(["b7"])]})
    boundaries = _run_pass(manager, monkeypatch, build_id, indexes=(5, 7))
    assert len(retry_calls) == 1  # b5 was reused; only the omission is re-asked
    entry = _decisions(manager, build_id)["b7"]
    assert entry["pair"]["source"] == "local_batch_classifier" and entry["pair"]["decision"] == "split"
    assert [b["after_block_id"] for b in boundaries if b.get("source") == "local_batch_classifier"] == ["b7"]


def test_pipeline_change_invalidates_cached_decisions(monkeypatch, manager, traces):
    build_id = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, build_id)
    stored = _decisions(manager, build_id)["b5"]["pipeline"]
    assert stored["pipeline_id"] == "corpus.segmentation.current"

    # A different pipeline answers boundary questions now. The cached decision is no longer
    # evidence about this pipeline's behavior, so it is re-asked even though the question
    # fingerprint (prompt, evidence, model, knobs) still matches.
    _switch_pipeline(monkeypatch)
    retry_calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, build_id)
    assert len(retry_calls) == 1
    stored = _decisions(manager, build_id)["b5"]["pipeline"]
    assert stored["pipeline_id"] == "corpus.segmentation.custom"

    # The same pipeline again: the new decision is reused without a call.
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    _run_pass(manager, monkeypatch, build_id)
    assert quiet_calls == []


def test_missing_checkpoint_provenance_is_answered_from_the_layer_instead(monkeypatch, manager, traces):
    build_id = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, build_id)

    # The on-disk shape is unchanged from what passes wrote before the durability increment...
    state = manager.repo.load_checkpoint(build_id, "local_boundary_state", {})
    assert set(state) == {"decisions"}
    assert set(state["decisions"]["b5"]) == {"pair", "failure", "fingerprint", "pipeline"}

    # ...so a resumed build reuses those decisions without a new call...
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    _run_pass(manager, monkeypatch, build_id)
    assert quiet_calls == []

    # ...but an entry whose pipeline provenance is missing cannot be proven to belong to this
    # pipeline through the checkpoint. The cross-build layer can: its key binds the pipeline
    # certification, so a published row IS provenance. The transition is answered from the
    # layer without a model call, and the layer hit does not write back into the build-local
    # checkpoint.
    state = manager.repo.load_checkpoint(build_id, "local_boundary_state", {})
    del state["decisions"]["b5"]["pipeline"]
    manager.repo.save_checkpoint(build_id, "local_boundary_state", state)
    layer_calls = _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, build_id)
    assert layer_calls == []
    sources = {str(b.get("after_block_id")): b.get("source") for b in boundaries}
    assert sources.get("b5") == "cross_build_layer_classifier"
    state = manager.repo.load_checkpoint(build_id, "local_boundary_state", {})
    assert "pipeline" not in state["decisions"]["b5"]


def test_checkpoint_entries_without_pipeline_provenance_are_reasked(monkeypatch, manager, traces):
    build_id = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, build_id)

    state = manager.repo.load_checkpoint(build_id, "local_boundary_state", {})
    del state["decisions"]["b5"]["pipeline"]
    manager.repo.save_checkpoint(build_id, "local_boundary_state", state)
    # Empty the layer store too (retention or a restore can leave exactly this state): with
    # no published row, no source can prove the cached answer belongs to this pipeline, and
    # the transition is conservatively re-asked.
    get_stage_store(manager.repo.root).clear()
    retry_calls = _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, build_id)
    assert len(retry_calls) == 1
    assert "pipeline" in _decisions(manager, build_id)["b5"]


def test_partial_final_batch_is_committed_and_applied(monkeypatch, manager, traces):
    build_id = _build(manager)
    # Five transitions in batches of two: chunks of 2 + 2 + 1, the last one partial.
    indexes = (1, 3, 5, 7, 9)
    calls = _stub(monkeypatch, {"primary-model": [_batch(["b1", "b3"]), _batch(["b5", "b7"]), _batch(["b9"])]})
    boundaries = _run_pass(
        manager, monkeypatch, build_id, indexes=indexes,
        profile_overrides={"boundary_batch_size": 2, "max_llm_boundary_calls_per_100_atoms": 100},
    )
    assert len(calls) == 3
    assert set(_decisions(manager, build_id)) == {"b1", "b3", "b5", "b7", "b9"}
    applied = {str(b.get("after_block_id")) for b in boundaries if b.get("source") == "local_batch_classifier"}
    assert applied == {"b1", "b3", "b5", "b7", "b9"}


def test_concurrent_chunk_commits_never_lose_decisions(monkeypatch, manager, traces):
    build_id = _build(manager)
    # Batch size one makes four independent chunks; four workers run them at once.
    # The provider is OpenAI-compatible on purpose: the Ollama family serializes
    # every call through a process-wide runtime cap, so its chunk calls (and
    # commits) could never overlap. A raised runtime cap or a non-Ollama provider
    # is the configuration where concurrent commits actually race.
    indexes = (1, 3, 5, 7)
    barrier = threading.Barrier(4)
    bookkeeping = threading.Lock()
    asked: list[str] = []
    commits: list[str] = []

    def synchronized_provider(**kwargs):
        match = re.search(r"TRANSITION (b\d+) ->", kwargs["prompt"])
        assert match, f"prompt does not name a transition: {str(kwargs['prompt'])[:200]}"
        with bookkeeping:
            asked.append(match.group(1))
        # Every worker finishes its call at the same instant, so their commits race as
        # tightly as the implementation allows.
        barrier.wait(timeout=30)
        return _batch([match.group(1)])

    monkeypatch.setattr(cbm, "chat_complete", synchronized_provider)
    real_commit = manager.repo.commit_checkpoint

    def counting_commit(build_id_, name, mutate):
        result = real_commit(build_id_, name, mutate)
        with bookkeeping:
            if name == "local_boundary_state":
                commits.append(build_id_)
        return result

    monkeypatch.setattr(manager.repo, "commit_checkpoint", counting_commit)

    _run_pass(
        manager, monkeypatch, build_id, indexes=indexes,
        # OpenAI-compatible family: no process-wide runtime gate, so the four chunk
        # calls genuinely overlap and their commits race (see comment above).
        request={**REQUEST, "provider": "openai", "max_concurrent_requests": 4},
        profile_overrides={"boundary_batch_size": 1},
    )
    assert sorted(asked) == ["b1", "b3", "b5", "b7"]
    assert len(commits) == 4  # one durable commit per chunk; none lost to the race
    assert set(_decisions(manager, build_id)) == {"b1", "b3", "b5", "b7"}


def _break_pipeline(monkeypatch) -> None:
    """Simulate the pipeline becoming unresolvable on a later pass.

    Both the reuse gate's identity helper and session open resolve through
    ``pipeline_manager.resolve`` (this request carries no frozen run bindings),
    so raising here produces the state a removed system assignment — or a
    frozen binding whose strategy version vanished after an upgrade — creates:
    ``_stable_pipeline_identity`` returns None and ``SegmentationSession.open``
    raises.
    """
    def _unresolvable(_feature):
        raise RuntimeError("no segmentation pipeline is resolvable")

    monkeypatch.setattr(manager_module.pipeline_manager, "resolve", _unresolvable)


def test_unresolvable_pipeline_does_not_silently_reuse_cached_decisions(monkeypatch, manager, traces):
    """A cached decision is unverifiable evidence when the pipeline cannot resolve.

    The fingerprint binds prompt, evidence text, model, and knobs — not the
    pipeline registry. When the pipeline becomes unresolvable between passes,
    pipeline equivalence cannot be established, so the cached decision must not
    be silently applied to topology; the question joins the pending set and
    becomes the same visible failure an unresolvable pipeline produces with
    nothing cached (counted, warned, deterministic KEEP). The checkpoint entry
    is preserved for a later pass.
    """
    build_id = _build(manager)
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, build_id)
    assert set(_decisions(manager, build_id)) == {"b5"}

    _break_pipeline(monkeypatch)
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, build_id)

    # The cached SPLIT is not silently applied to topology...
    assert not any(b.get("source") == "cached_local_classifier" for b in boundaries)
    # ...and the question becomes a visible failure instead.
    build = manager.repo.get_build(build_id)
    assert build["boundary_classifier_failure_count"] == 1
    assert build["llm_metrics"]["local_boundary_classifier_failures"] == 1
    assert any("kept without a model call" in str(w) for w in build.get("warnings") or [])
    # No call was possible, and the entry survives for a later pass.
    assert quiet_calls == []
    assert set(_decisions(manager, build_id)) == {"b5"}


def test_unresolvable_pipeline_reasks_cached_and_uncached_questions_alike(monkeypatch, manager, traces):
    build_id = _build(manager)
    # One batch answers b5 and omits b7: b5 is adjudicated, b7 stores an omission.
    _stub(monkeypatch, {"primary-model": [_batch(["b5"])]})
    _run_pass(manager, monkeypatch, build_id, indexes=(5, 7))
    assert set(_decisions(manager, build_id)) == {"b5", "b7"}

    _break_pipeline(monkeypatch)
    _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, build_id, indexes=(5, 7))

    # Both questions are pending — the cached one is unverifiable, the omission
    # was never re-askable — so both count as visible failures.
    build = manager.repo.get_build(build_id)
    assert build["boundary_classifier_failure_count"] == 2
    assert not any(b.get("source") == "cached_local_classifier" for b in boundaries)


def test_cached_decision_is_reusable_once_the_pipeline_resolves_again(monkeypatch, manager, traces):
    build_id = _build(manager)
    original_resolve = manager_module.pipeline_manager.resolve
    _stub(monkeypatch, {"primary-model": [SPLIT_B5]})
    _run_pass(manager, monkeypatch, build_id)

    _break_pipeline(monkeypatch)
    _stub(monkeypatch, {"primary-model": []})
    _run_pass(manager, monkeypatch, build_id)
    # The unverifiable entry is not silently reused on the broken pass either.
    assert manager.repo.get_build(build_id)["boundary_classifier_failure_count"] == 1

    # The pipeline resolves again: the preserved entry is verifiable evidence
    # again (its stored identity matches the current pipeline) and is reused
    # without a new call.
    monkeypatch.setattr(manager_module.pipeline_manager, "resolve", original_resolve)
    quiet_calls = _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, build_id)
    assert quiet_calls == []
    assert [b["after_block_id"] for b in boundaries if b.get("source") == "cached_local_classifier"] == ["b5"]


def test_unresolvable_pipeline_does_not_reuse_entries_without_provenance(monkeypatch, manager, traces):
    build_id = _build(manager)
    blocks = _blocks()
    fingerprint = manager._boundary_cache_fingerprint(blocks[5], blocks[6], REQUEST, manifest={})
    manager.repo.save_checkpoint(build_id, "local_boundary_state", {
        "decisions": {
            "b5": {
                "pair": {
                    "after_block_id": "b5", "decision": "split", "confidence": 0.9,
                    "changes": ["speaker"], "source": "local_batch_classifier",
                },
                "failure": None,
                "fingerprint": fingerprint,
                # No "pipeline" key: the entry shape that predates provenance storage.
            }
        }
    })

    _break_pipeline(monkeypatch)
    _stub(monkeypatch, {"primary-model": []})
    boundaries = _run_pass(manager, monkeypatch, build_id)

    # The stored-provenance check must not depend on the current pipeline being
    # resolvable: an entry with no provenance is unverifiable under any current
    # pipeline state, and the question becomes a visible failure.
    assert not any(b.get("source") == "cached_local_classifier" for b in boundaries)
    assert manager.repo.get_build(build_id)["boundary_classifier_failure_count"] == 1