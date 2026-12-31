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
"""

from __future__ import annotations

import sys
import threading
import types
from pathlib import Path

import pytest

sys.modules.setdefault("chromadb", types.SimpleNamespace())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from app.corpus import corpus_builder as cb  # noqa: E402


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