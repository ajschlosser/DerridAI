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

"""Single-record metadata reruns must not lose a concurrent writer's edits.

Why: ``rerun_metadata`` holds the manager lock through its provider call and then
commits the enriched snapshot. A writer that does not take the manager lock (the
document-manifest patch reached the repository directly) could land edits inside
that window and have them silently replaced; a rerun started while enrichment
work was still active could likewise be overwritten by a stale worker
completion. Reviewers must never lose either edit.
How: these tests drive the production methods with a stubbed provider. The
concurrency tests use Events and bounded joins; the durability tests simulate a
repository-level writer inside the provider call — the same level the pre-fix
lock-free writers used — to pin the merge guarantees directly.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import types
from pathlib import Path

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.config import APP_VERSION
from app.corpus import corpus_builder as cb

BOUND = 10  # seconds; every wait in this file is bounded so a regression hangs nothing


def install_review_build(tmp_path: Path, record: dict):
    """Create a temp repository and an awaiting-review build with one record (r1).

    Mirrors the helper in ``test_human_overrides_and_reruns.py``; test modules
    here are self-contained by convention.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = {
        "asset_id": "asset-fox", "sha256": "sha-fox", "filename": "fox.pdf",
        "page_count": 1, "block_count": 1, "ocr_pages": 0, "warnings": [],
        "metadata": {}, "pages": [{"page": 1, "width": 612, "height": 792}],
    }
    cb._json_write(repo.asset_meta_path(asset["asset_id"]), asset)
    source_text = str(record.get("source_extracted_text") or record.get("text") or "Original extraction")
    repo.asset_blocks_path(asset["asset_id"]).write_text(
        json.dumps({
            "block_id": "b1", "page": 1, "bbox": [0, 0, 100, 100], "type": "paragraph",
            "text": source_text, "extraction_method": "native", "confidence": 1.0,
        }) + "\n", encoding="utf-8",
    )
    build = repo.create_build({
        "asset_id": asset["asset_id"], "source_sha256": asset["sha256"],
        "source_filename": asset["filename"], "source_page_count": 1, "source_block_count": 1,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "app_version": APP_VERSION, "provider": "ollama", "model": "test-model",
        "request": {"enrichment_mode": "fast", "semantic_indexing": False},
        "manifest": {}, "status": "awaiting_review", "stage": "review",
    })
    record.setdefault("record_id", "r1")
    record.setdefault("record_revision", 1)
    record.setdefault("text", source_text)
    record.setdefault("text_length", len(record["text"]))
    record.setdefault("source_asset_id", asset["asset_id"])
    record.setdefault("source_block_ids", ["b1"])
    record.setdefault("source_spans", [{"block_id": "b1", "page": 1, "confidence": 1.0}])
    record.setdefault("pdf_pages", [1])
    record.setdefault("review_disposition", "pending")
    record.setdefault("accepted", False)
    record.setdefault("rejected", False)
    record.setdefault("metadata_field_status", {})
    repo.save_records(build["build_id"], [record])
    build = repo.get_build(build["build_id"])
    build.update({"status": "awaiting_review", "stage": "review", "record_count": 1, "metadata_total": 1, "metadata_completed": 1})
    repo.save_build(build)
    return repo, build


def _stub_metadata(speaker: str = "Model speaker") -> dict:
    return {
        "metadata": {
            "speaker": speaker, "region_type": "main_text", "primary_text": True,
            "discourse_role": "analysis",
        },
        "field_evidence": {}, "review_reason": "",
    }


def test_record_rerun_during_the_main_pass_defers_to_the_pass_machinery(tmp_path: Path, monkeypatch):
    """A rerun requested while the main enrichment pass runs must not race it.

    The record row is replaced from a pre-provider snapshot, so a rerun that ran
    inline during the main pass would fight the pass's tail writers and any
    stale worker completion. The designed answer is the requeue path: priority
    plus feedback for the pass machinery, and no row write from the rerun.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    called: list[str] = []

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        called.append(schema_name)
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    active = repo.get_build(build["build_id"])
    active.update({"status": "running", "stage": "enriching"})
    repo.save_build(active)

    manager.rerun_metadata(build["build_id"], "r1", {"provider": "ollama", "model": "test"})

    assert called == [], "the immediate rerun path must not run while the main pass is active"
    updated = repo.get_build(build["build_id"])
    assert updated["metadata_priority_record_ids"] == ["r1"]
    assert updated["metadata_review_feedback"][-1]["source"] == "human_requeue"
    row = repo.load_records(build["build_id"])[0]
    assert "speaker" not in row, "the deferred rerun must not touch the record row"


def test_defer_rerun_keeps_a_newer_projection_checkpoint(tmp_path: Path, monkeypatch):
    """The defer write must merge into the latest build, not a stale snapshot.

    A repository-only writer — the reconcile checkpoint advances
    ``records_projection`` under the repository lock alone, which the manager
    lock does not exclude — can land between the rerun's build read and the
    defer's save. The same stale-write pattern existed inline before PR #640
    and moved into ``_defer_rerun_to_active_work`` with 8c599a901; the defer
    now re-reads under the manager-then-repository lock and applies only its
    priority and feedback changes. The newer projection state must survive
    alongside them.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    called: list[str] = []

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        called.append(schema_name)
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    active = repo.get_build(build["build_id"])
    active.update({"status": "running", "stage": "enriching"})
    repo.save_build(active)
    before = repo.get_build(build["build_id"]).get("records_projection") or {}

    # Inject the repository-only checkpoint between the rerun's build read and
    # its defer write: load_records runs right after get_build, so wrapping it
    # makes the interleaving deterministic without a race window.
    original_load = repo.load_records
    injected = {"done": False}

    def load_with_checkpoint(build_id: str):
        if not injected["done"]:
            injected["done"] = True
            repo._set_records_projection_state(build_id, dirty=True)
        return original_load(build_id)

    monkeypatch.setattr(repo, "load_records", load_with_checkpoint)

    manager.rerun_metadata(build["build_id"], "r1", {"provider": "ollama", "model": "test"})

    assert called == [], "the deferred rerun must not run while the main pass is active"
    updated = repo.get_build(build["build_id"])
    projection = updated.get("records_projection") or {}
    assert projection.get("dirty") is True, "the defer write reverted the newer projection checkpoint"
    assert int(projection.get("revision") or 0) == int(before.get("revision") or 0) + 1
    assert updated["metadata_priority_record_ids"] == ["r1"]
    assert updated["metadata_review_feedback"][-1]["source"] == "human_requeue"


def test_parallel_family_rerun_runs_without_holding_the_manager_lock(tmp_path: Path, monkeypatch):
    """A two-family rerun must not deadlock on the manager lock (external review F1).

    rerun_metadata held the manager lock across the provider call (the
    whole-method _serialize_record_mutation decorator). Family workers are
    separate threads that take the same manager lock briefly at task start, so
    with max_concurrent_requests >= 2 and two families the orchestrator waited
    on futures no worker could produce. The pattern predates PR #640. The
    provider section now runs lock-free: both families reach the provider
    while the calls are still blocked (the second event can only set while the
    first waits — proof they ran concurrently), an unrelated manager operation
    that needs the lock proceeds while the provider waits, and a concurrent
    human edit survives the commit.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    started = {
        "derridai_record_discourse": threading.Event(),
        "derridai_record_quotation": threading.Event(),
    }
    release = threading.Event()

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        event = started.get(schema_name)
        if event is not None:
            event.set()
            assert release.wait(BOUND), "the test must release the provider calls"
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    errors: list[BaseException] = []

    def run_rerun():
        try:
            manager.rerun_metadata(
                build["build_id"], "r1",
                {"provider": "ollama", "model": "test", "max_concurrent_requests": 2,
                 "families": ["discourse", "quotation"]},
            )
        except BaseException as exc:  # noqa: BLE001 - reported to the assertions
            errors.append(exc)

    rerun_thread = threading.Thread(target=run_rerun, name="rerun-caller")
    rerun_thread.start()
    assert started["derridai_record_discourse"].wait(BOUND), "the discourse worker never reached the provider"
    assert started["derridai_record_quotation"].wait(BOUND), (
        "the quotation worker never reached the provider: the parallel-family "
        "rerun deadlocked on the manager lock"
    )

    # An unrelated manager operation that needs the manager lock must proceed
    # while the provider calls wait (pre-fix the rerun caller held it forever).
    lock_probe_done = threading.Event()

    def probe_lock():
        manager._latest_runtime_request(build["build_id"], {})
        lock_probe_done.set()

    probe = threading.Thread(target=probe_lock, name="lock-probe")
    probe.start()
    assert lock_probe_done.wait(BOUND), "an unrelated manager operation blocked while the provider waited"

    # A concurrent human edit to a family field must survive the commit.
    records = repo.load_records(build["build_id"])
    records[0]["speaker"] = "Human reviewer"
    repo.save_records(build["build_id"], records)

    release.set()
    rerun_thread.join(BOUND)
    probe.join(BOUND)
    assert not errors, f"the parallel-family rerun raised: {errors!r}"
    assert not rerun_thread.is_alive(), "the rerun deadlocked"

    row = repo.load_records(build["build_id"])[0]
    assert row.get("speaker") == "Human reviewer", "the concurrent human edit was clobbered"
    assert row.get("discourse_role") == "analysis", "the rerun result still applies to untouched fields"


def test_manifest_patch_and_record_rerun_keep_both_edits(tmp_path: Path, monkeypatch):
    """A manifest patch landing during a rerun's provider call must survive.

    The manifest patch rewrites every record's inherited fields and bumps each
    record revision; the rerun commits from a pre-provider snapshot. The
    provider section runs without the manager lock (external review F1), so
    the patch can land while the provider call is in flight — and its record
    rewrite materializes the deterministic source projections
    (source_extracted_text, source_unit_ids), which the staleness guard must
    not read as a documentary move. Whichever order they reach the store, the
    other edit must remain visible: the commit's optimistic reconciliation
    re-reads under the lock and the three-way merge applies each edit where
    the live row has not moved it.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    provider_started = threading.Event()
    release_provider = threading.Event()

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        provider_started.set()
        assert release_provider.wait(BOUND), "the test must release the provider call"
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    outcomes: dict[str, object] = {}

    def run_rerun():
        outcomes["rerun"] = manager.rerun_metadata(
            build["build_id"], "r1", {"provider": "ollama", "model": "test"},
        )

    def run_patch():
        outcomes["patch"] = manager.patch_manifest(build["build_id"], {"title": "Patched title"})

    rerun_thread = threading.Thread(target=run_rerun, name="rerun-worker")
    rerun_thread.start()
    assert provider_started.wait(BOUND), "the rerun must reach its provider call"
    patch_thread = threading.Thread(target=run_patch, name="patch-worker")
    patch_thread.start()
    # Give a pre-fix unsynchronized patch every chance to land inside the window.
    time.sleep(0.2)
    release_provider.set()
    rerun_thread.join(BOUND)
    patch_thread.join(BOUND)
    assert not rerun_thread.is_alive() and not patch_thread.is_alive()

    row = repo.load_records(build["build_id"])[0]
    saved = repo.get_build(build["build_id"])
    assert saved["manifest"]["title"] == "Patched title"
    assert row.get("document_title") == "Patched title", "the manifest patch's inherited value was lost"
    assert row.get("speaker") == "Model speaker", "the rerun's enrichment was lost"
    assert row.get("record_revision") == 3, (
        "each real content change must move the revision: the applied rerun (1→2) "
        "then the manifest patch (2→3)"
    )
    assert row.get("needs_review") is True, "the manifest patch reopens the record for review"


def test_rerun_commit_preserves_concurrent_repository_edits(tmp_path: Path, monkeypatch):
    """Edits that reach the record row inside the provider window must survive.

    This simulates a repository-level writer inside the provider call — the same
    level the pre-fix lock-free writers used — to pin the merge guarantee
    directly: the rerun result applies only where the live row still agrees with
    the pre-call snapshot; anything else belongs to whoever changed it.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    wrote = threading.Event()

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        if not wrote.is_set():
            wrote.set()
            records = repo.load_records(build["build_id"])
            records[0]["speaker"] = "Concurrent reviewer"
            records[0]["needs_review"] = True
            records[0]["record_revision"] = 2
            repo.save_records(build["build_id"], records)
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    manager.rerun_metadata(build["build_id"], "r1", {"provider": "ollama", "model": "test"})

    row = repo.load_records(build["build_id"])[0]
    assert row.get("speaker") == "Concurrent reviewer", "the concurrent edit to a family field was clobbered"
    assert row.get("needs_review") is True, "the concurrent review flag was clobbered"
    assert row.get("discourse_role") == "analysis", "the rerun result still applies to untouched fields"
    assert row.get("record_revision") == 3, "the applied rerun bumps the concurrently bumped revision"
    assert row.get("text") == "Derrida discusses hospitality."


def test_rerun_result_is_deferred_when_the_record_text_changes_mid_call(tmp_path: Path, monkeypatch):
    """A rerun whose result is stale against changed text must defer, not apply.

    If the record's documentary text changed while the provider call was in
    flight, the fresh metadata describes the OLD text. Applying it would attach
    metadata to a document state it was never computed for; the record must keep
    its new text and the request must defer to the pass machinery.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    wrote = threading.Event()
    changed_text = "A corrected passage about the gift of death."

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        if not wrote.is_set():
            wrote.set()
            records = repo.load_records(build["build_id"])
            records[0]["text"] = changed_text
            records[0]["text_length"] = len(changed_text)
            repo.save_records(build["build_id"], records)
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    result = manager.rerun_metadata(build["build_id"], "r1", {"provider": "ollama", "model": "test"})

    row = repo.load_records(build["build_id"])[0]
    assert row.get("text") == changed_text, "the concurrent text change was replaced by the stale snapshot"
    assert row.get("speaker") != "Model speaker", "stale enrichment must not be applied to new text"
    assert result.get("metadata_priority_record_ids") == ["r1"], "the request defers through the priority marker"
    assert result["metadata_review_feedback"][-1]["source"] == "human_requeue"


def test_rerun_without_concurrency_still_applies_the_full_result(tmp_path: Path, monkeypatch):
    """Behavior pin: with no concurrent writer, the rerun applies as before.

    The merge and the deferral rules must not weaken the ordinary single-record
    rerun: the model's values land, the selected family's bookkeeping is
    refreshed, other families keep their state, and human-owned values survive.
    """
    record = {
        "text": "Derrida discusses hospitality.",
        "speaker": "Human reviewer",
        "metadata_field_status": {"speaker": {"status": "human_confirmed", "method": "human"}},
        "metadata_stage_status": {"discourse": "complete", "quotation": "complete", "indexing": "complete"},
        "metadata_execution_ledger": {
            "discourse": {"state": "complete"}, "quotation": {"state": "complete"}, "indexing": {"state": "complete"},
        },
    }
    repo, build = install_review_build(tmp_path, record)
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    called: list[str] = []

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        called.append(schema_name)
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    updated = manager.rerun_metadata(
        build["build_id"], "r1",
        {"provider": "ollama", "model": "test", "enrichment_mode": "fast", "families": ["discourse"]},
    )

    assert called == ["derridai_record_discourse"]
    assert updated["speaker"] == "Human reviewer", "human ownership survives the rerun"
    assert updated["metadata_stage_status"]["quotation"] == "complete"
    assert updated["metadata_stage_status"]["indexing"] == "complete"
    assert updated["text"] == "Derrida discusses hospitality."
    assert updated["record_revision"] == 2, "the applied rerun moves the record revision"


def test_rerun_metadata_releases_its_stage_cache_client(tmp_path: Path, monkeypatch):
    """F9: a single-record rerun on a finished build re-registers the stage-cache client.

    The family execution publishes the fresh proposal through the build's
    client; after the build's terminal close dropped it, this call's terminal
    boundary must fold the participation into the build's cumulative block
    and release the client, so the registry holds only in-flight builds.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    build_id = build["build_id"]
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)
    manager.rerun_metadata(build_id, "r1", {"provider": "ollama", "model": "test", "families": ["discourse"]})

    assert build_id not in manager._stage_cache_clients, "the rerun leaked its stage-cache client"
    block = repo.get_build(build_id).get("stage_cache") or {}
    published = (block.get("stages", {}).get("metadata_family", {}) or {}).get("published")
    assert published == 1, "the rerun's cache participation was never folded"


def _failed_family_record() -> dict:
    """One record whose discourse and quotation families both settled as failed."""
    return {
        "text": "Derrida discusses hospitality.",
        "metadata_stage_status": {"discourse": "failed", "quotation": "failed"},
        "metadata_execution_ledger": {
            family: {"state": "failed", "error": "previous pass failed", "finished_at": "2027-01-01T00:00:00Z"}
            for family in ("discourse", "quotation")
        },
    }


def _family_stub(metadata: dict, evidence: dict) -> dict:
    return {"metadata": metadata, "field_evidence": evidence, "review_reason": ""}


def _evidence_choice_stub() -> dict:
    return {"block_ids": ["b1"], "reason": "The source block supports the value."}


def test_concurrent_family_reruns_keep_both_families_execution_records(tmp_path: Path, monkeypatch):
    """Two concurrent single-record reruns must not lose a family's execution record.

    The single-record route allows two requests to take the same initial
    snapshot, and the provider section deliberately runs without the manager
    lock (external review F1). A second rerun of a DIFFERENT family therefore
    commits against the first's committed row. Comparing the family-keyed
    operational maps (stage status, execution ledger) as whole dictionaries
    read the first family's committed change as "the live row moved" and
    dropped the second family's own entries: both families' field values
    survived while the successful family still showed the previous failed
    status and ledger entry. The merge now reconciles those maps entry by
    entry, so after reloading from storage both families keep their values,
    terminal states, ledger entries, and dependency fingerprints, the record
    revision moved once per committed change, and a concurrent human edit
    survives. The commit order is pinned deterministically: both providers
    are in flight on the same snapshot before either commit runs.
    """
    repo, build = install_review_build(tmp_path, _failed_family_record())
    build_id = build["build_id"]
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    started = {
        "derridai_record_discourse": threading.Event(),
        "derridai_record_quotation": threading.Event(),
    }
    release = {
        "derridai_record_discourse": threading.Event(),
        "derridai_record_quotation": threading.Event(),
    }
    errors: list[BaseException] = []
    outcomes: dict[str, dict] = {}

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        if schema_name in started:
            started[schema_name].set()
            assert release[schema_name].wait(BOUND), f"the test must release the {schema_name} call"
            if schema_name == "derridai_record_discourse":
                return _family_stub(
                    {"speaker": "Discourse model speaker", "region_type": "main_text",
                     "primary_text": True, "discourse_role": "analysis"},
                    {"speaker": {"block_ids": ["b1"], "confidence": 0.9, "reason": "Named in the passage."}},
                )
            return _family_stub(
                {"is_direct_quote": True, "quoted_speaker": "Quoted voice"},
                {"quoted_speaker": {"block_ids": ["b1"], "confidence": 0.9, "reason": "Quoted in the passage."}},
            )
        if schema_name == "evidence_choice":
            return _evidence_choice_stub()
        return _stub_metadata()

    monkeypatch.setattr(manager, "_chat_json", fake)

    def run(family: str):
        try:
            outcomes[family] = manager.rerun_metadata(
                build_id, "r1", {"provider": "ollama", "model": "test", "families": [family]},
            )
        except BaseException as exc:  # noqa: BLE001 - reported to the assertions
            errors.append(exc)

    discourse_thread = threading.Thread(target=run, args=("discourse",), name="rerun-discourse")
    quotation_thread = threading.Thread(target=run, args=("quotation",), name="rerun-quotation")
    discourse_thread.start()
    assert started["derridai_record_discourse"].wait(BOUND), "the discourse rerun never reached the provider"
    quotation_thread.start()
    assert started["derridai_record_quotation"].wait(BOUND), (
        "the quotation rerun never reached the provider: both requests must hold "
        "the same initial snapshot concurrently"
    )

    # A concurrent human edit to a family field must survive the commits.
    records = repo.load_records(build_id)
    records[0]["speaker"] = "Human reviewer"
    repo.save_records(build_id, records)

    # Pin the interleaving: the discourse rerun commits fully before the
    # quotation rerun's provider is released, so the quotation commit merges
    # against the discourse-committed row — the exact shape that dropped the
    # second family's ledger entries under the whole-dictionary comparison.
    release["derridai_record_discourse"].set()
    discourse_thread.join(BOUND)
    assert not discourse_thread.is_alive(), "the discourse rerun hung"
    release["derridai_record_quotation"].set()
    quotation_thread.join(BOUND)
    assert not quotation_thread.is_alive(), "the quotation rerun hung"

    assert not errors, f"the concurrent reruns raised: {errors!r}"
    for family in ("discourse", "quotation"):
        assert outcomes[family].get("record_id") == "r1", f"the {family} rerun did not return the committed row"

    row = repo.load_records(build_id)[0]
    assert row.get("discourse_role") == "analysis", "the discourse rerun's value was lost"
    assert row.get("speaker") == "Human reviewer", "the concurrent human edit was clobbered"
    assert row.get("is_direct_quote") is True, "the quotation rerun's value was lost"
    assert row.get("quoted_speaker") == "Quoted voice", "the quotation rerun's value was lost"
    status = row.get("metadata_stage_status") or {}
    assert status.get("discourse") == "complete", f"the discourse family's terminal state was lost: {status!r}"
    assert status.get("quotation") == "complete", f"the quotation family's terminal state was lost: {status!r}"
    ledger = row.get("metadata_execution_ledger") or {}
    for family in ("discourse", "quotation"):
        entry = ledger.get(family)
        assert isinstance(entry, dict) and entry.get("state") == "complete", (
            f"the {family} family's execution record was lost: {ledger.get(family)!r}"
        )
        assert entry.get("dependency_fingerprint"), (
            f"the {family} family's ledger entry lost its dependency fingerprint"
        )
    fingerprints = {ledger[family]["dependency_fingerprint"] for family in ("discourse", "quotation")}
    assert len(fingerprints) == 2, "each family's ledger entry must carry its own dependency fingerprint"
    assert row.get("record_revision") == 3, (
        "each committed rerun must move the revision: the first commit (1→2) then the second (2→3)"
    )
    saved = repo.get_build(build_id)
    assert "r1" not in (saved.get("metadata_priority_record_ids") or []), (
        "a committed rerun must not also enqueue a deferral"
    )
    assert not [
        item for item in saved.get("metadata_review_feedback") or []
        if item.get("source") == "human_requeue"
    ], "a committed rerun must not record a requeue feedback entry"


def test_committed_rerun_attempt_defines_the_response_after_a_reconciliation_retry(tmp_path: Path, monkeypatch):
    """A rerun whose commit was retried must answer with the committed attempt.

    The optimistic reconciliation may run the commit callback more than once:
    an attempt that saw changed text defers, a concurrent writer's change is
    undone, and the retry commits against the restored state. The staleness
    flag is attempt-local state: it must reset on every callback invocation,
    so the attempt that actually commits alone determines the response and
    the priority queue. Pre-fix, the first attempt's stale flag survived into
    the committed second attempt, which returned a deferral — a priority
    marker and a requeue feedback entry — for a result already committed.
    """
    repo, build = install_review_build(tmp_path, {"text": "Derrida discusses hospitality."})
    build_id = build["build_id"]
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    source_text = "Derrida discusses hospitality."
    changed_text = "A corrected passage about the gift of death."

    def fake(_request, prompt, *, response_model, max_tokens, schema_name, build_id="", **_kwargs):
        if schema_name == "evidence_choice":
            return _evidence_choice_stub()
        return _family_stub(
            {"speaker": "Model speaker", "region_type": "main_text",
             "primary_text": True, "discourse_role": "analysis"},
            {"speaker": {"block_ids": ["b1"], "confidence": 0.9, "reason": "Named in the passage."}},
        )

    monkeypatch.setattr(manager, "_chat_json", fake)

    def two_attempt_delta(build_id_: str, mutate):  # noqa: ANN001
        # Attempt 1: a concurrent writer changed the text before this attempt
        # loaded the rows; the callback must defer on it.
        rows = repo.load_records(build_id_)
        rows[0]["text"] = changed_text
        rows[0]["text_length"] = len(changed_text)
        mutate(rows)
        # The change is undone before the retry reloads the rows.
        records = repo.load_records(build_id_)
        records[0]["text"] = source_text
        records[0]["text_length"] = len(source_text)
        repo.save_records(build_id_, records)
        # Attempt 2: fresh rows with the original text; the callback commits.
        rows = repo.load_records(build_id_)
        mutate(rows)
        repo.save_records(build_id_, rows)
        return repo.get_build(build_id_)

    monkeypatch.setattr(manager, "_bounded_review_delta", two_attempt_delta)
    result = manager.rerun_metadata(build_id, "r1", {"provider": "ollama", "model": "test"})

    row = repo.load_records(build_id)[0]
    assert row.get("speaker") == "Model speaker", "the committed attempt's result must be in storage"
    assert row.get("text") == source_text, "the undone text change must not reappear"
    assert row.get("record_revision") == 2, "the committed attempt moves the revision once"
    assert result.get("record_id") == "r1", "the response must be the committed row, not a deferral"
    saved = repo.get_build(build_id)
    assert "r1" not in (saved.get("metadata_priority_record_ids") or []), (
        "the committed attempt must not also enqueue a priority deferral"
    )
    assert not [
        item for item in saved.get("metadata_review_feedback") or []
        if item.get("source") == "human_requeue"
    ], "the committed attempt must not record a requeue feedback entry"


def test_rerun_staleness_guard_compares_effective_source_unit_ids(tmp_path: Path):
    """The staleness guard must compare effective source-unit ids on both sides.

    The family prompts and the evidence check consume the record's effective
    source-unit ids — ``source_unit_ids or source_block_ids or []``. Excluding
    ``source_unit_ids`` from the guard entirely accepted a true re-anchor
    (u1 → u2): the result computed for the old bindings would apply to a
    record re-bound to different units. Comparing the effective ids keeps the
    F1 rationale intact: a concurrent writer materializing the deterministic
    projection onto a row that only carried block ids yields equivalent ids
    and passes, while a genuine unit change defers.
    """
    from app.corpus.corpus_enrichment_reruns import _rerun_result_stale

    def row(**changes) -> dict:
        base = {
            "record_id": "r1", "record_revision": 1, "text": "Derrida discusses hospitality.",
            "source_document_id": "d1", "source_asset_id": "a1",
            "source_spans": [{"block_id": "b1", "page": 1}],
            "source_block_ids": ["b1"],
        }
        base.update(changes)
        return base

    # A true unit re-anchor: u1 → u2 with every other key identical.
    assert _rerun_result_stale(
        row(source_unit_ids=["u2"]), row(source_unit_ids=["u1"]),
    ), "a true source_unit_ids change must defer the stale result"
    # The same move expressed through the legacy block fallback.
    assert _rerun_result_stale(
        row(source_block_ids=["u2"]), row(source_block_ids=["u1"]),
    ), "a true source_block_ids change must defer the stale result"
    # Materialization equivalence: the snapshot carried block ids only and a
    # concurrent writer materialized the same ids as source_unit_ids.
    assert not _rerun_result_stale(
        row(source_unit_ids=["b1"]), row(),
    ), "materializing the deterministic projection must not read as staleness"
    # The F1 exclusion of the projection text stays intact.
    assert not _rerun_result_stale(
        row(source_extracted_text="Derrida discusses hospitality."), row(),
    ), "materializing source_extracted_text must not read as staleness"
