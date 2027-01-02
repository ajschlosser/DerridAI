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

"""The document-manifest stage consumes the cross-build stage cache (plan increment I6).

Why: every build that does not carry a manifest checkpoint re-asks the model for the
same document's manifest, even though an earlier build of the same content already
proposed one. How: `_document_manifest` consults a per-document layer key covering
everything the prompt renders (media kind, embedded metadata, filename, the
reviewer-confirmed layout, the strategic sample, the stage limit, the generation
options, the provider role blocks, and the pipeline certification), and publishes the
RAW machine proposal on success. These tests drive the real `_document_manifest` path
with a scripted provider: the identical-rebuild hit, deterministic post-processing
still running on a hit, the embedded-metadata fallback never publishing, an explicit
re-evaluation bypassing the read, filename/model/contract sensitivity, the scratch
policy's zero-read contract, ledger origin, and the install gate rejecting a payload
outside the current contract.

The manifest build-time path is live (unlike the second-reader pass, which production
defers), so this layer has a real consumer: a repeated build reuses the proposal
instead of re-asking.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.corpus import stage_cache as sc
from app.corpus.stage_cache import get_stage_store
from app.pipelines import store as store_module

REQUEST: dict[str, object] = {"provider": "ollama", "model": "primary-model"}
SOURCE = "A stable philosophical paragraph continues its argument."
ASSET = {"asset_id": "a", "filename": "x.pdf", "metadata": {"title": "Embedded title"}, "media_kind": "pdf"}
MANIFEST = '{"title": "Model title", "language": "fr"}'


@pytest.fixture
def traces(monkeypatch):
    saved = []
    monkeypatch.setattr(store_module.pipeline_store, "put_run", lambda trace: saved.append(trace) or trace)
    return saved


@pytest.fixture
def manager(tmp_path: Path):
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)


def _build(manager, *, policy: str | None = None) -> str:
    request = {"stage_cache_policy": policy} if policy else {}
    return manager.repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1,
        "source_block_count": 3, "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 7, "provider": "ollama", "model": "test", "request": request, "warnings": [],
    })["build_id"]


def _blocks():
    return [{"block_id": f"b{i}", "page": 1, "type": "paragraph", "text": SOURCE} for i in range(3)]


def _provider(monkeypatch, replies: dict[str, list[object]]):
    """Script each model's replies in order; an Exception instance is raised instead of returned."""
    calls: list[dict[str, object]] = []

    def fake_chat_complete(**kwargs):
        calls.append({"model": kwargs["model"], "prompt": kwargs["prompt"], "max_tokens": kwargs["max_tokens"]})
        queue = replies.setdefault(kwargs["model"], [])
        if not queue:
            raise AssertionError(f"unexpected provider call beyond the scripted replies for {kwargs['model']}")
        reply = queue.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(cbm, "chat_complete", fake_chat_complete)
    return calls


def _analyse(manager, request, build_id, *, asset=ASSET, allow_cache_read: bool = True):
    return manager._document_manifest(asset, _blocks(), request, build_id, allow_cache_read=allow_cache_read)


def _warnings(manager, build_id: str) -> str:
    return " ".join(str(w) for w in manager.repo.get_build(build_id).get("warnings") or [])


def _stage_block(manager, build_id: str) -> dict | None:
    return manager.repo.get_build(build_id).get("stage_cache", {}).get("stages", {}).get("document_manifest")


# --- the hit path and its invariants --------------------------------------------------


def test_identical_repeated_build_reuses_the_manifest_proposal(monkeypatch, manager, traces):
    """Matrix row 1: a repeated build of the same document reuses the proposal, no model call."""
    first = _build(manager)
    calls = _provider(monkeypatch, {"primary-model": [MANIFEST]})
    first_manifest = _analyse(manager, REQUEST, first)
    assert len(calls) == 1
    assert first_manifest["title"] == "Model title"

    second = _build(manager)
    quiet = _provider(monkeypatch, {"primary-model": []})
    second_manifest = _analyse(manager, REQUEST, second)
    assert quiet == []  # the manifest was never re-asked
    # The cached proposal installs; deterministic post-processing still runs on top.
    assert second_manifest["title"] == "Model title"
    assert second_manifest["language"] == "fr"


def test_hit_skips_the_model_call_but_post_processing_still_runs(monkeypatch, manager, traces):
    """A layer hit skips the model call, never the deterministic destination-side rules."""
    authored = {**ASSET, "metadata": {"title": "Embedded title", "author": "Embedded author"}}
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, first, asset=authored)

    second = _build(manager)
    quiet = _provider(monkeypatch, {"primary-model": []})
    second_manifest = _analyse(manager, REQUEST, second, asset=authored)
    assert quiet == []
    # The embedded author outranks the model even on a cache hit (§4.6 human authority).
    assert second_manifest["document_author"] == "Embedded author"
    assert second_manifest["document_author_source"] == "pdf_metadata"
    # Owner ruling D27: the standalone confidence scalar was removed — nothing
    # consumed it, and a bare 1.0 beside the assertion invites reading it as a
    # calibration the system never performs. The structured assertion remains
    # the authoritative record of the deterministic read.
    assert "document_author_confidence" not in second_manifest
    assertion = second_manifest["document_author_assertion"]
    assert assertion["status"] == "deterministic"
    assert assertion["confidence"] == 1.0


def test_filename_is_a_key_input(monkeypatch, manager, traces):
    """The filename is rendered into the prompt, so a rename is a miss (§4.3 judgment call)."""
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, first)

    second = _build(manager)
    renamed = {**ASSET, "filename": "renamed.pdf"}
    calls = _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, second, asset=renamed)
    assert len(calls) == 1  # re-asked: the prompt renders the filename


def test_model_change_misses(monkeypatch, manager, traces):
    """The segmentation/manifest model is a key input — a different model misses."""
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, first)

    second = _build(manager)
    other = {**REQUEST, "model": "other-model"}
    calls = _provider(monkeypatch, {"other-model": [MANIFEST]})
    _analyse(manager, other, second)
    assert len(calls) == 1  # re-asked under the new model


def test_reviewer_generation_change_misses(monkeypatch, manager, traces):
    """The review role's generation options are a key input — a decoding change re-asks.

    The manifest chain may escalate to the review role, and an escalated
    proposal is answered with the review role's own generation settings; two
    builds whose review roles differ only in decoding parameters must not share
    a layer (external review F3). Identical review settings still hit.
    """
    reviewer = {"provider": "ollama", "model": "review-model", "generation": {"temperature": 0.1}}
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, {**REQUEST, "_review_provider": reviewer}, first)

    second = _build(manager)
    changed = {**REQUEST, "_review_provider": {**reviewer, "generation": {"temperature": 0.7}}}
    calls = _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, changed, second)
    assert len(calls) == 1  # re-asked: the review role's decoding changed

    third = _build(manager)
    quiet = _provider(monkeypatch, {"primary-model": []})
    _analyse(manager, changed, third)
    assert quiet == []  # identical review settings reuse the published proposal


def test_prompt_contract_bump_is_a_guaranteed_miss(monkeypatch, manager, traces):
    """Matrix row 14 / DoD: a contract bump is a miss for the bumped contract, never a reinterpretation."""
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, first)

    bumper = pytest.MonkeyPatch()
    bumper.setattr(cbm, "_DOCUMENT_MANIFEST_SCHEMA", "derridai_document_manifest_v2")
    try:
        second = _build(manager)
        calls = _provider(monkeypatch, {"primary-model": [MANIFEST]})
        _analyse(manager, REQUEST, second)
        assert len(calls) == 1  # the bumped contract cannot reuse the old layer
    finally:
        bumper.undo()
    assert len(get_stage_store(manager.repo.root).listing()) == 2  # each contract holds its own row


# --- what is never published, and the independence path -------------------------------


def test_fallback_is_never_published(monkeypatch, manager, traces):
    """The embedded-metadata fallback on model failure is not a machine proposal: nothing publishes."""
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [RuntimeError("provider down")]})
    fallback = _analyse(manager, REQUEST, first)
    assert fallback["title"] == "Embedded title"  # the fallback kept the embedded metadata
    assert get_stage_store(manager.repo.root).listing() == []  # a failure is not a layer

    second = _build(manager)
    calls = _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, second)
    assert len(calls) == 1  # the next build re-asks


def test_explicit_reevaluation_bypasses_the_read(monkeypatch, manager, traces):
    """An independent re-evaluation (allow_cache_read=False) recomputes even when the layer holds a row."""
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, first)
    assert len(get_stage_store(manager.repo.root).listing()) == 1

    # A reviewer's re-analysis bypasses the read (§4.5) and makes a fresh call.
    rerun = _build(manager)
    calls = _provider(monkeypatch, {"primary-model": [MANIFEST]})
    fresh = _analyse(manager, REQUEST, rerun, allow_cache_read=False)
    assert len(calls) == 1  # recomputed despite the existing row
    assert fresh["title"] == "Model title"
    # The fresh publication loses to the retained row (first-valid-publisher-wins).
    assert len(get_stage_store(manager.repo.root).listing()) == 1


# --- policy, ledger, and the install gate --------------------------------------------


def test_scratch_build_never_reads_the_store_but_still_publishes(monkeypatch, manager, traces):
    """DoD: a scratch-policy build gets ZERO store reads; its own proposal still publishes (decision 2)."""
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, first)

    store = get_stage_store(manager.repo.root)
    reads: list[str] = []
    original_read = store.read

    def counting_read(layer_key):
        reads.append(layer_key)
        return original_read(layer_key)

    monkeypatch.setattr(store, "read", counting_read)

    scratch = _build(manager, policy="scratch")
    calls = _provider(monkeypatch, {"primary-model": [MANIFEST]})
    # A different document so the scratch build's own proposal is a NEW row:
    # decision 2 says a scratch build still publishes its own result (the
    # boundary suite reads the same way). A same-key publish would lose to the
    # retained row and count as publication_skipped instead.
    _analyse(manager, REQUEST, scratch, asset={**ASSET, "filename": "scratch.pdf"})
    assert reads == []  # the consult bypassed the store entirely (policy-driven, any key)
    assert len(calls) == 1  # the manifest was asked

    manager._close_stage_cache(scratch)
    block = _stage_block(manager, scratch)
    assert block is not None
    assert block["bypassed"] == 1 and block["hits"] == 0 and block["misses"] == 0
    assert block["published"] == 1  # decision 2: a scratch build still publishes its own result


def test_ledger_reports_hits_and_origins(monkeypatch, manager, traces):
    """DoD: the build ledger shows where a reused manifest came from (and that a hit does not republish)."""
    first = _build(manager)
    _provider(monkeypatch, {"primary-model": [MANIFEST]})
    _analyse(manager, REQUEST, first)
    manager._close_stage_cache(first)
    first_block = _stage_block(manager, first)
    assert first_block is not None and first_block["published"] == 1

    second = _build(manager)
    quiet = _provider(monkeypatch, {"primary-model": []})
    _analyse(manager, REQUEST, second)
    assert quiet == []
    manager._close_stage_cache(second)
    block = _stage_block(manager, second)
    assert block is not None
    assert block["hits"] == 1
    assert block["misses"] == 0
    assert block["published"] == 0  # a layer hit is never re-published
    origins = {origin["build_id"] for origin in block["origins"]}
    assert first in origins  # the ledger says which build the proposal came from


def test_install_gate_rejects_a_payload_outside_the_contract():
    """The install gate re-validates: a payload outside DocumentManifestModel is a safe miss."""
    valid = sc.PublishEntry  # noqa: F841 - keep the import meaningful; the gate takes raw bytes
    assert cbm._manifest_layer_payload(MANIFEST.encode("utf-8")) is not None
    assert cbm._manifest_layer_payload(b'{"not": "a manifest field"}') is None  # extra="forbid"
    assert cbm._manifest_layer_payload(b"not json") is None
    assert cbm._manifest_layer_payload(b"[1, 2, 3]") is None  # not an object
