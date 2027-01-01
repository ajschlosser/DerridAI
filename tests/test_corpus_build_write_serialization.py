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

"""Build.json read-modify-write writers serialize against each other (plan increment I3 / W1).

Why: ``cancel`` and ``pause`` used to read a build outside any lock, mutate the snapshot, and
write it back. A concurrent writer in that window — most concretely the build finishing and a
terminal status landing — could be clobbered by the stale snapshot, resurrecting a non-terminal
status after the build had finished. These writers now hold the same manager+repository double
lock ``_update`` uses across read-mutate-write, so a concurrent write is either seen (and
respected) or lands after, never silently overwritten. How: the tests drive the real manager
methods on a real repository and, for the race, synchronize a cancel against a concurrent
telemetry write with a barrier; with the lock in place both writers' effects survive in either
interleaving, which is the contract the fix guarantees.

The F4 follow-up extends the same contract to the remaining unlocked read-modify-write sites
the review recorded: the construction-stage summary writes (boundary suspects, second-reader
counters, topology validation, source-unit projection, memory prefill, trash quality) and
metadata settlement. They hold the same double lock, and the new tests force a concurrent
writer into each site's read-write window and require both writers' effects to survive.
"""

from __future__ import annotations

import json
import sys
import threading
import types
from pathlib import Path

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_build_manager as cbm  # noqa: E402
from app.corpus import corpus_builder as cb  # noqa: E402
from app.corpus.corpus_pipeline import BuildScope  # noqa: E402
from test_review_queues import install_repo, ready_record  # noqa: E402


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    mgr = cb.PdfCorpusBuildManager(repo, max_workers=1)
    # No background build execution: these tests drive the operation methods directly.
    monkeypatch.setattr(mgr._executor, "submit", lambda *a, **k: None)
    return mgr


def _running_build(manager) -> str:
    asset = manager.repo.save_asset(b"One paragraph of text.\n\nAnother paragraph.", filename="essay.txt")
    build = manager.create({"asset_id": asset["asset_id"], "provider": "ollama", "model": "m"})
    build_id = build["build_id"]
    stored = manager.repo.get_build(build_id)
    stored["status"] = "running"
    stored["stage"] = "enriching"
    manager.repo.save_build(stored)
    return build_id


def test_cancel_marks_a_running_build_as_cancelling(manager) -> None:
    build_id = _running_build(manager)
    result = manager.cancel(build_id)
    stored = manager.repo.get_build(build_id)
    assert result["cancel_requested"] is True
    assert stored["cancel_requested"] is True
    assert stored["stage"] == "cancelling"
    assert stored["stage_before_cancel"] == "enriching"
    assert manager._cancelled(build_id)


def test_cancel_respects_a_build_that_reached_a_terminal_state(manager) -> None:
    # The build finished while no one held the lock; cancel re-reads under the lock,
    # sees a terminal status, and must not stamp a non-terminal cancelling state over it.
    build_id = _running_build(manager)
    stored = manager.repo.get_build(build_id)
    stored["status"] = "completed"
    stored["stage"] = "review"
    manager.repo.save_build(stored)

    result = manager.cancel(build_id)
    after = manager.repo.get_build(build_id)
    assert after["status"] == "completed"
    assert after.get("cancel_requested") is not True
    assert result["status"] == "completed"


def test_pause_marks_a_running_build(manager) -> None:
    build_id = _running_build(manager)
    result = manager.pause(build_id)
    stored = manager.repo.get_build(build_id)
    assert result["pause_requested"] and result["cancel_requested"]
    assert stored["pause_requested"] is True
    assert stored["cancel_requested"] is True
    assert manager._cancelled(build_id)


def test_cancel_and_a_concurrent_telemetry_write_both_survive(manager) -> None:
    # A cancel races a concurrent _update telemetry write. Whichever order the lock
    # admits, the second writer re-reads the first's committed state, so both effects
    # are present afterwards. An unlocked read-modify-write could lose one of them.
    build_id = _running_build(manager)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def cancelling() -> None:
        try:
            barrier.wait(timeout=30)
            manager.cancel(build_id)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def telemetry() -> None:
        try:
            barrier.wait(timeout=30)
            manager._update(build_id, progress=0.42, metadata_completed=7)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=cancelling), threading.Thread(target=telemetry)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors
    stored = manager.repo.get_build(build_id)
    # The cancel's durable flag and the telemetry write's fields both landed.
    assert stored["cancel_requested"] is True
    assert stored["metadata_completed"] == 7
    assert abs(float(stored.get("progress") or 0.0) - 0.42) < 1e-9


def test_cancel_cannot_clobber_a_telemetry_write_in_its_read_window(manager, monkeypatch) -> None:
    """Deterministic worst-case interleaving: cancel reads, telemetry writes, cancel saves.

    The barrier test above admits any lock-permitted ordering; this test forces the one
    ordering an unlocked read-modify-write loses: cancel reads the build, a telemetry
    write commits, then cancel saves its stale snapshot and the telemetry fields vanish.
    Cancel is paused inside its save (after the read, while still holding the locks) and
    telemetry starts; under the double lock telemetry cannot land in that window — it
    waits for the lock, then re-reads cancel's committed state — so both writers'
    effects survive. Against the pre-fix code (read and write outside any lock) the
    stale save clobbers the telemetry fields and this test fails.
    """
    build_id = _running_build(manager)
    cancel_reached_save = threading.Event()
    release_cancel = threading.Event()
    original_save = manager.repo.save_build

    def guarded_save(build):
        if threading.current_thread().name == "canceller" and not cancel_reached_save.is_set():
            # Cancel has read the build and is about to write; hold it here (inside
            # its locked window) so telemetry can attempt its own write.
            cancel_reached_save.set()
            release_cancel.wait(timeout=30)
        return original_save(build)

    monkeypatch.setattr(manager.repo, "save_build", guarded_save)

    errors: list[BaseException] = []

    def cancelling() -> None:
        try:
            manager.cancel(build_id)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def telemetry() -> None:
        try:
            manager._update(build_id, progress=0.42, metadata_completed=7)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    cancel_thread = threading.Thread(target=cancelling, name="canceller")
    cancel_thread.start()
    assert cancel_reached_save.wait(timeout=30), "cancel never reached its write"

    # Telemetry starts while cancel holds its (stale) snapshot mid-write.
    telemetry_thread = threading.Thread(target=telemetry, name="telemetry")
    telemetry_thread.start()
    # Give telemetry every chance to land in cancel's window: pre-fix it writes
    # immediately; post-fix it blocks on the lock cancel holds until the write lands.
    release_cancel.set()
    cancel_thread.join(timeout=30)
    telemetry_thread.join(timeout=30)

    assert not errors
    stored = manager.repo.get_build(build_id)
    # Both effects survive the forced interleaving.
    assert stored["cancel_requested"] is True
    assert stored["stage"] == "cancelling"
    assert stored["metadata_completed"] == 7
    assert abs(float(stored.get("progress") or 0.0) - 0.42) < 1e-9


@pytest.fixture()
def construction_env(tmp_path):
    """A running build over a three-block asset, for construction-window write tests."""
    repo, build = install_repo(
        tmp_path,
        [ready_record("r1", "b1"), ready_record("r2", "b2"), ready_record("r3", "b3")],
    )
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)
    # The build must not look live before its owner does: the manager's startup
    # sweep marks pre-existing queued/running builds interrupted. Flip it to a
    # running state only after the manager exists — the _running_build idiom
    # above avoids the same trap by having the manager create the build.
    stored = repo.get_build(build["build_id"])
    stored["status"] = "running"
    stored["stage"] = "enriching"
    repo.save_build(stored)
    yield repo, build["build_id"], manager
    manager._executor.shutdown(wait=True)


def _concurrent_writer_during_marker_write(repo, monkeypatch, marker, writer):
    """Run `writer` on a side thread when build.json is written with `marker` in the payload.

    The half-second wait after starting the thread is the discriminator. Against an
    unlocked read-modify-write the site holds no lock, so `writer` completes inside the
    site's read-write window and the site's stale save then clobbers its effect. Under
    the double lock `writer` blocks until the window closes and re-reads afterwards.
    The caller joins the thread before asserting, so both effects must survive either way.
    """
    original_save = repo.save_build
    state: dict = {"fired": False, "thread": None, "done": threading.Event()}

    def guarded_save(build):
        if marker in build and not state["fired"]:
            state["fired"] = True

            def run() -> None:
                try:
                    writer()
                finally:
                    state["done"].set()

            state["thread"] = threading.Thread(target=run, daemon=True)
            state["thread"].start()
            state["done"].wait(timeout=0.5)
        return original_save(build)

    monkeypatch.setattr(repo, "save_build", guarded_save)
    return state


_TOPOLOGY_WRITE_MARKERS = [
    "boundary_suspect_count",
    "boundary_second_reader_count",
    "topology_validation",
    "source_unit_embedding_projection",
    "memory_prefill",
]


@pytest.mark.parametrize("marker", _TOPOLOGY_WRITE_MARKERS)
def test_topology_summary_write_survives_a_concurrent_cancel(
    construction_env, monkeypatch, marker
) -> None:
    """Each construction-stage summary write holds the double lock against a cancel ack.

    The real _construct_build_topology runs; when its write carrying `marker` is
    attempted, a cancel lands concurrently. Pre-fix (no lock) the cancel ack commits
    first and the site's stale snapshot overwrites it, so cancel_requested vanishes.
    Post-fix the cancel waits for the site's window and re-reads, so both survive.
    Segmentation, the suspect-count heuristic, and the optional document-intelligence
    pass are stubbed to keep the drive focused on the write windows; a landed cancel
    may legitimately unwind the pipeline with InterruptedError, which is tolerated.
    """
    repo, build_id, manager = construction_env
    build = repo.get_build(build_id)
    blocks = [
        json.loads(line)
        for line in repo.asset_blocks_path("a").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    scope = BuildScope(
        build=build,
        asset=repo.get_asset("a"),
        manifest=build.get("manifest") or {},
        source_blocks=blocks,
        semantic_blocks=blocks,
        source_quality={},
        source_scope_repair=False,
    )
    monkeypatch.setattr(
        manager,
        "_segment",
        lambda *args, **kwargs: [{
            "after_block_id": "b1", "decision": "split", "confidence": 1.0,
            "changes": [], "source": "test", "boundary_kind": "semantic",
            "semantic_boundary": True,
        }],
    )
    monkeypatch.setattr(cbm, "annotate_boundary_suspects", lambda *args, **kwargs: 2)
    monkeypatch.setattr(manager, "_run_document_intelligence", lambda *args, **kwargs: None)
    state = _concurrent_writer_during_marker_write(
        repo, monkeypatch, marker, lambda: manager.cancel(build_id)
    )

    try:
        manager._construct_build_topology(build_id, {"memory_prefill": False}, False, scope)
    except InterruptedError:
        pass  # a landed cancel unwinds the pipeline; both writes must still survive

    assert state["fired"], f"the {marker} write window never executed"
    state["thread"].join(timeout=10)
    stored = repo.get_build(build_id)
    assert marker in stored
    assert stored.get("cancel_requested") is True


def test_source_illegibility_summary_survives_a_concurrent_cancel(
    construction_env, monkeypatch
) -> None:
    """The trash-quality summary write holds the double lock against a cancel ack.

    Same discrimination as the topology cases: pre-fix the cancel ack commits inside
    the unlocked window and the site's stale snapshot overwrites it; post-fix both
    writers' effects survive.
    """
    repo, build_id, manager = construction_env
    records = repo.load_records(build_id)
    state = _concurrent_writer_during_marker_write(
        repo, monkeypatch, "trash_quality", lambda: manager.cancel(build_id)
    )

    manager._apply_source_illegibility(build_id, records, {}, {}, None)

    assert state["fired"], "the trash_quality write window never executed"
    state["thread"].join(timeout=10)
    stored = repo.get_build(build_id)
    assert "trash_quality" in stored
    assert stored.get("cancel_requested") is True


def test_settle_does_not_clobber_a_concurrent_record_checkpoint(
    construction_env, monkeypatch
) -> None:
    """Settlement holds the repository lock under the manager lock against record writers.

    Record-store writers (save_records and friends) hold only the repository lock, so
    pre-fix a checkpoint committing inside settle's read-write window was reverted by
    settle's stale snapshot. Post-fix the checkpoint waits for settle's window, and
    its records_projection bumps survive alongside the settle request.
    """
    repo, build_id, manager = construction_env
    records = repo.load_records(build_id)
    before = int((repo.get_build(build_id).get("records_projection") or {}).get("revision") or 0)
    state = _concurrent_writer_during_marker_write(
        repo, monkeypatch, "metadata_settle_requested",
        lambda: repo.save_records(build_id, records),
    )

    manager.settle_metadata_unresolved(build_id)

    assert state["fired"], "the settle write never executed"
    state["thread"].join(timeout=10)
    stored = repo.get_build(build_id)
    assert stored["metadata_settle_requested"] is True
    # The concurrent checkpoint's dirty flip survived. Only the dirty=True flip
    # increments the projection revision (the clean flip adds 0), so +1 is the
    # bound one save_records contributes.
    assert int((stored.get("records_projection") or {}).get("revision") or 0) >= before + 1


def test_effectiveness_write_does_not_clobber_a_concurrent_record_checkpoint(
    construction_env, monkeypatch
) -> None:
    """Effectiveness telemetry holds the repository lock under the manager lock.

    The per-provider-call effectiveness writer used to hold only the manager lock
    across its whole-file read-modify-write. A repository-only Record checkpoint
    could therefore commit inside that window and have its ``records_projection``
    state reverted by the stale build snapshot. The real manager method and the
    real repository update are driven here; the checkpoint is started at the
    effectiveness writer's save boundary. With the double lock it must wait, so
    the projection state and the effectiveness counters both survive.
    """
    repo, build_id, manager = construction_env
    record = repo.load_records(build_id)[0]
    before = int((repo.get_build(build_id).get("records_projection") or {}).get("revision") or 0)
    original_save = repo.save_build
    state: dict = {"fired": False, "thread": None, "done": threading.Event()}

    def guarded_save(build):
        if "llm_family_effectiveness" in build and not state["fired"]:
            state["fired"] = True

            def checkpoint() -> None:
                try:
                    repo.update_record(build_id, record)
                finally:
                    state["done"].set()

            state["thread"] = threading.Thread(target=checkpoint, daemon=True)
            state["thread"].start()
            # Bounded scheduling wait, not a correctness threshold: pre-fix the
            # repository-only checkpoint completes inside the unlocked window;
            # post-fix it waits for the effectiveness writer's repository lock.
            state["done"].wait(timeout=0.5)
        return original_save(build)

    monkeypatch.setattr(repo, "save_build", guarded_save)

    manager._record_family_effectiveness(
        build_id,
        "indexing",
        {"metadata": {"title": "A title"}},
        elapsed_ms=12,
        provider_profile_id="profile",
        provider="ollama",
        model="model",
    )

    assert state["fired"], "the effectiveness write never executed"
    state["thread"].join(timeout=10)
    stored = repo.get_build(build_id)
    assert stored["llm_family_effectiveness"]["indexing"]["calls"] == 1
    # The checkpoint's dirty flip and revision bump must not be reverted.
    assert stored["records_projection"]["dirty"] is True
    assert int(stored["records_projection"]["revision"]) >= before + 1