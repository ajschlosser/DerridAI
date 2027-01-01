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

"""Operations feed management: list, dismiss, clear, and cancel corpus builds as jobs.

The generic Operations feed shows every corpus build as a dismissible job row, distinct
from the scholarly build/record data itself: "dismiss" hides an operation entry without
deleting the underlying build, its source bindings, or a publication. Moved verbatim out
of PdfCorpusBuildManager as a mixin (see corpus_review_actions.py's module docstring for
why a mixin, not free functions, and corpus_build_lifecycle.py's for why every mixin's
mypy stub block must be wrapped in `if TYPE_CHECKING:`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .corpus_record_quality import iso_now
from .corpus_review_actions import _serialize_record_mutation
from .corpus_reviewer_helpers import _operation_from_build


class OperationsMixin:
    """Mixin members declared here exist on PdfCorpusBuildManager, not on this mixin itself.

    See corpus_review_actions.py's identical block for the full explanation, including why
    everything below is wrapped in `if TYPE_CHECKING:`.
    """

    if TYPE_CHECKING:
        repo: Any
        _lock: Any
        _cancel: set[str]

        def _fold_telemetry_buffer(self, build_id: str, build: dict[str, Any]) -> bool: ...
        def _discard_telemetry_buffer(self, build_id: str) -> None: ...
        def _drop_stage_cache_client(self, build_id: str) -> None: ...


    def list_operations(self, limit: int = 200) -> list[dict[str, Any]]:
        listing = self.repo.list_builds(offset=0, limit=max(1, min(1000, limit)))
        return [
            _operation_from_build(build)
            for build in listing["items"]
            if not build.get("operation_hidden")
        ]


    def operation(self, build_id: str) -> dict[str, Any]:
        return _operation_from_build(self.repo.get_build(build_id))


    def delete(self, build_id: str) -> None:
        """Dismiss a finished build from the global Operations feed.

        Corpus builds are scholarly artifacts, not disposable job-log rows. The
        generic Operations "Remove" action therefore hides the operation entry
        without deleting the build, its source bindings, or a publication.
        """
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            raise ValueError("Running corpus builds must be cancelled before they can be dismissed from Operations.")
        build["operation_hidden"] = True
        build["operation_hidden_at"] = iso_now()
        self.repo.save_build(build)


    def clear_finished(self) -> int:
        count = 0
        listing = self.repo.list_builds(offset=0, limit=10000)
        for build in listing["items"]:
            if build.get("status") in {"queued", "running"} or build.get("operation_hidden"):
                continue
            build["operation_hidden"] = True
            build["operation_hidden_at"] = iso_now()
            self.repo.save_build(build)
            count += 1
        return count


    def pause(self, build_id: str) -> dict[str, Any]:
        """Stop after the current step, keeping every checkpoint, so the build can be resumed.

        Mechanically a cancellation that the run loop records as ``paused`` rather than
        ``cancelled``; resume is the same for both.
        """
        # Read-modify-write under the same manager+repository double lock as
        # _update. A snapshot read outside that lock could interleave with a
        # concurrent terminal/telemetry write and clobber it (or be clobbered),
        # so the pause flags are set against the current on-disk state.
        with self._lock, self.repo._lock:
            build = self.repo.get_build(build_id)
            if build.get("status") not in {"queued", "running"}:
                raise ValueError("Only a running build can be paused.")
            self._cancel.add(build_id)
            # The pause acknowledgment is a synchronous-class write: fold any
            # buffered telemetry into it so the ack never lands behind older
            # progress (plan §7 W1 flush trigger).
            self._fold_telemetry_buffer(build_id, build)
            build["cancel_requested"] = True
            build["pause_requested"] = True
            self.repo.save_build(build)
            return build


    def discard_build(self, build_id: str) -> dict[str, Any]:
        """Permanently delete a build workspace. Published JSONL files are kept."""
        build = self.repo.get_build(build_id)
        if build.get("status") in {"queued", "running"}:
            raise ValueError("Pause or cancel a running build before deleting it.")
        self.repo.delete_build_files(build_id)
        with self._lock:
            self._cancel.discard(build_id)
            # The build workspace is gone; its pending telemetry goes with it
            # (plan §7 W1: buffers are discarded at build end and on discard).
            self._discard_telemetry_buffer(build_id)
        # The stage-cache client describes the deleted build: drop it (F07).
        # The shared access ledger flushes, but no build.json write happens —
        # folding the summary would recreate the deleted build.
        self._drop_stage_cache_client(build_id)
        return {"deleted": build_id, "had_publication": bool(build.get("publication"))}


    def discard_source(self, asset_id: str, *, cascade: bool = False) -> dict[str, Any]:
        """Delete a source and the unit-policy variants derived from it.

        Refused while any build on it is active; refused while finished builds still use it
        unless ``cascade`` is set, in which case those builds are deleted too.
        """
        asset = self.repo.get_asset(asset_id)
        origin_id = str(asset.get("derived_from_asset_id") or asset_id)
        family = {origin_id} | {
            str(item["asset_id"]) for item in self.repo.list_assets() if item.get("derived_from_asset_id") == origin_id
        }
        targets = family if origin_id == asset_id else {asset_id}
        builds = [
            item for item in self.repo.list_builds(offset=0, limit=10000)["items"]
            if item.get("asset_id") in targets
        ]
        if any(item.get("status") in {"queued", "running"} for item in builds):
            raise ValueError("A build on this source is running. Pause or cancel it first.")
        if builds and not cascade:
            raise ValueError(f"{len(builds)} build(s) still use this source; delete them too to remove it.")
        for item in builds:
            self.discard_build(str(item["build_id"]))
        for target in targets:
            self.repo.delete_asset_files(target)
        return {"deleted": sorted(targets), "builds_deleted": len(builds)}


    def cancel(self, build_id: str) -> dict[str, Any]:
        """Request cooperative cancellation and persist that intent immediately.

        The in-memory flag gives same-process workers a fast cancellation path.
        The durable flag is equally authoritative so a worker that observes the
        build through persisted state cannot miss a request that already received
        HTTP 200. While work unwinds, expose an explicit cancelling stage instead
        of leaving the UI apparently frozen on the previous stage.
        """
        # Read-modify-write under the same manager+repository double lock as
        # _update. Reading the build outside that lock and writing it back after
        # could resurrect a stale, non-terminal status over a concurrent terminal
        # write (the build finished while cancel held only a stale snapshot). The
        # in-memory flag and the durable flags are set together against current
        # state so the HTTP-200-means-durable contract holds.
        with self._lock, self.repo._lock:
            self._cancel.add(build_id)
            build = self.repo.get_build(build_id)
            if build.get("status") in {"queued", "running"}:
                # The cancel acknowledgment is a synchronous-class write: fold
                # any buffered telemetry into it so the ack never lands behind
                # older progress (plan §7 W1 flush trigger).
                self._fold_telemetry_buffer(build_id, build)
                build["cancel_requested"] = True
                build["cancel_requested_at"] = build.get("cancel_requested_at") or iso_now()
                if not build.get("stage_before_cancel"):
                    build["stage_before_cancel"] = build.get("stage")
                build["stage"] = "cancelling"
                operation = build.get("metadata_operation")
                if isinstance(operation, dict) and operation.get("state") in {"queued", "running"}:
                    operation = dict(operation)
                    operation["state"] = "cancelling"
                    build["metadata_operation"] = operation
                self.repo.save_build(build)
            return build


    @_serialize_record_mutation
    def settle_metadata_unresolved(self, build_id: str) -> dict[str, Any]:
        """Ask active enrichment workers to stop scheduling automatic families.

        The currently executing provider call is allowed to reach its bounded read
        deadline; subsequent families settle as explicit review exceptions. Source
        text, topology, and already completed metadata checkpoints are preserved.
        """
        # The read-modify-write holds the repository lock under the manager lock
        # that _serialize_record_mutation already holds (the same manager→repo
        # order as _update). Record-store writers hold only the repository lock,
        # so a stale snapshot here could revert a concurrent checkpoint's
        # records_projection state — or lose this request to it.
        with self.repo._lock:
            build = self.repo.get_build(build_id)
            if build.get("status") not in {"queued", "running"} or build.get("stage") != "enriching":
                raise ValueError("Metadata can only be settled while enrichment is running.")
            build["metadata_settle_requested"] = True
            build["metadata_settle_requested_at"] = iso_now()
            self.repo.save_build(build)
        return build


    def _cancelled(self, build_id: str) -> bool:
        """Return cancellation from either the live token or durable build state.

        Most checks hit the in-memory set. The persisted fallback closes the gap
        between a successful cancel request and a worker whose live token was
        lost or was not shared, while retaining the existing low-latency path.
        """
        with self._lock:
            if build_id in self._cancel:
                return True
        try:
            cancelled = bool(self.repo.get_build(build_id).get("cancel_requested"))
        except KeyError:
            return False
        if cancelled:
            with self._lock:
                self._cancel.add(build_id)
        return cancelled

