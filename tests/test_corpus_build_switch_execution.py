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

"""Mid-pass provider-switch execution tests for corpus metadata enrichment.

A reviewer can switch a running build's LLM provider profile while metadata
enrichment is in flight. The switch must travel live to the execution layer:
the scheduler's pending window and the reported ``metadata_concurrency``
metric follow the switched-to limit without restarting the build, cancelling
in-flight requests, or losing or duplicating work. The metadata/family thread
pools carry a fixed lazy-spawn ceiling (``PROVIDER_CONCURRENCY_CEILING``) so
the pool is never the binding constraint; admission control — the pending
window and the shared capacity coordinator — is what tracks the limit. These
tests drive the real manager, scheduler, metadata pipeline, provider
resolution, and shared capacity coordinator; only the HTTP transport seam
(``chat_complete``) is replaced, and the replacement synchronizes on events
instead of sleeping.

The retry/rerun workers share the same execution contract: when an operation
request omits ``max_concurrent_requests``, the effective limit comes from the
persisted build request rather than silently dropping to one slot.
"""

from __future__ import annotations

import json
import sys
import threading
import types
from collections import Counter
from concurrent.futures import Future
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

# Isolate these tests from vector-store dependencies the same way
# test_corpus_build_resilience.py does: attributes the stub omits fall through
# to the real app.rag so other test modules in the same worker keep working.
rag_stub = types.ModuleType("app.rag")
rag_stub._extract_json = lambda value: json.loads(value)
rag_stub._citation_strings = lambda record: (
    f"({record.get('document_author') or 'Unknown'}, {record.get('year') or 'n.d.'}: {record.get('page_start') or '?'})",
    f"{record.get('document_author') or 'Unknown'}. {record.get('work') or 'Untitled'}.",
)
rag_stub.chat_complete = lambda **kwargs: "{}"
rag_stub.run_rag_pipeline = lambda *args, **kwargs: {}

_real_rag = None


def _rag_stub_getattr(name):
    global _real_rag
    if _real_rag is None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "app._rag_real", str(ROOT / "api" / "app" / "rag.py")
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("app._rag_real", module)
        spec.loader.exec_module(module)
        _real_rag = module
    return getattr(_real_rag, name)


rag_stub.__getattr__ = _rag_stub_getattr
sys.modules.setdefault("app.rag", rag_stub)

from app.concurrency import ConcurrencyCoordinator, bounded_as_completed  # noqa: E402
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb  # noqa: E402

# Bounds for every synchronization point in this file. Gates are released by
# the test body or by the harness teardown, so these are backstops, not waits.
_GATE_TIMEOUT = 30.0
_JOIN_TIMEOUT = 30.0
_WAIT_TIMEOUT = 5.0
# The orchestrator's suite contract requires transport overlap >= 4 after a
# 1->8 switch; the permit arithmetic in test 1 pins the exact value.
_MIN_OVERLAP = 4

_RECORD_ANCHOR = "CURRENT REVIEWED RECORD TEXT:"

# Valid responses for the three metadata families, with every group key and
# assessment the schema requires. "fixture" reasons never trigger the
# contradiction-repair path (that keys off a structured prefix).
_FIXTURE_PAYLOADS = {
    "derridai_record_discourse": {
        "metadata": {
            "region_type": None, "primary_text": None, "discourse_role": None,
            "region_author": None, "speaker": None, "position_holder": None,
            "target": None, "stance": None, "proposition_status": None,
            "claim_scope": None, "semantic_function": [],
        },
        "field_assessments": {
            "region_type": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "primary_text": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain", "assessed_value": None},
            "discourse_role": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "speaker": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "position_holder": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "target": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "stance": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "proposition_status": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "claim_scope": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
        },
        "review_reason": "",
    },
    "derridai_record_quotation": {
        "metadata": {
            "is_direct_quote": None, "quoted_speaker": None, "quoted_author": None,
            "quoted_work": None, "quoted_position_holder": None, "quoted_addressee": None,
            "quoted_referent": None, "quotation_chain": [],
        },
        "field_assessments": {
            "is_direct_quote": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain", "assessed_value": None},
            "quoted_speaker": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "quoted_author": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "quoted_work": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "quoted_position_holder": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "quoted_addressee": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "quoted_referent": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "quotation_chain": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
        },
        "review_reason": "",
    },
    "derridai_record_indexing": {
        "metadata": {"topics": [], "concepts": [], "persons": [], "works_referenced": []},
        "field_assessments": {
            "topics": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "concepts": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "persons": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
            "works_referenced": {"confidence": None, "needs_review": True, "reason": "fixture", "outcome": "uncertain"},
        },
        "review_reason": "",
    },
}


def _record_text(index: int) -> str:
    # A quotation marker plus quote tokens route all three metadata families,
    # and the RECMARK token lets the fake transport attribute each call to the
    # record whose text it saw (the prompt embeds neighbour texts too, so the
    # record's own text must be located after the record-text anchor).
    return f"RECMARK-{index:02d}: Derrida writes that \"différance\" never simply defers presence."


def _marker_in(prompt: str) -> str:
    start = prompt.find(_RECORD_ANCHOR)
    section = prompt[start + len(_RECORD_ANCHOR):] if start >= 0 else prompt
    for token in section.split():
        if token.startswith("RECMARK-"):
            return token.rstrip(":,.")
    return "unknown"


class _SwitchHarness:
    """A real build driven through the real scheduler with a fake transport.

    ``hold`` blocks the first N calls per model on one event; ``wave`` blocks
    the first N calls for one model (excluding the given record markers) on a
    second event. Holding calls freezes the pass at a known state so the test
    can switch the provider at a deterministic point, then release the freeze.
    """

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        records: int,
        limit: int,
        status: str = "running",
        stage: str = "enriching",
        hold: dict[str, int] | None = None,
        wave: tuple[str, int, frozenset[str]] | None = None,
    ) -> None:
        self.repo = cb.PdfCorpusRepository(tmp_path / "repo")
        self.manager = cb.PdfCorpusBuildManager(self.repo, max_workers=1)
        # Reentrant: Condition.wait_for evaluates predicates while holding the
        # lock, and the instrumentation properties/predicates re-acquire it.
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._hold_gate = threading.Event()
        self._wave_gate = threading.Event()
        self._hold: dict[str, int] = dict(hold or {})
        self._hold_entered: dict[str, int] = {}
        self._wave = wave
        self._wave_entered = 0
        self.calls: list[dict[str, str]] = []
        self._inflight = 0
        self.peak = 0
        self.provider_peak: dict[str, int] = {}
        self._provider_inflight: dict[str, int] = {}
        self.scheduler_error: BaseException | None = None
        self.scheduler_result: list[dict] | None = None
        self._scheduler_done = threading.Event()
        self._thread: threading.Thread | None = None

        count = records
        blocks = []
        record_rows = []
        for index in range(count):
            rid = f"r{index + 1}"
            text = _record_text(index + 1)
            record_rows.append({
                "record_id": rid,
                "record_revision": 1,
                "text": text,
                "text_length": len(text),
                "source_block_ids": [f"b{index + 1}"],
                "source_spans": [{"block_id": f"b{index + 1}", "page": 1}],
                "pdf_pages": [1],
                "metadata_field_status": {},
                "review_disposition": "pending",
                "accepted": False,
                "rejected": False,
                "metadata_stage_status": {"discourse": "queued", "quotation": "queued", "indexing": "queued"},
                "metadata_enrichment_state": "queued",
            })
            blocks.append({
                "block_id": f"b{index + 1}", "page": 1, "printed_page_label": "1",
                "type": "paragraph", "text": text, "bbox": [10.0, 10.0 + index, 500.0, 20.0 + index],
                "extraction_method": "native", "confidence": 1.0,
            })
        asset = {
            "asset_id": "pdf-test", "sha256": "abc", "filename": "test.pdf", "page_count": 1,
            "block_count": count, "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
        }
        cb._json_write(self.repo.asset_meta_path("pdf-test"), asset)
        with self.repo.asset_blocks_path("pdf-test").open("w", encoding="utf-8") as handle:
            for block in blocks:
                handle.write(json.dumps(block) + "\n")
        self.request = {
            "provider": "openai",
            "model": "model-a",
            "base_url": "https://model-a.example/v1",
            "api_key": "sk-a",
            "provider_profile_id": "profile-a",
            "max_concurrent_requests": limit,
            "enrichment_mode": "deep",
        }
        build = self.repo.create_build({
            "asset_id": "pdf-test", "source_sha256": "abc", "source_filename": "test.pdf",
            "source_page_count": 1, "source_block_count": count, "schema_version": cb.SCHEMA_VERSION,
            "profile_id": cb.PROFILE_VERSION, "profile_version": 11, "provider": "openai",
            "model": "model-a", "request": dict(self.request), "warnings": [],
            "manifest": {"title": "Book", "document_author": "Derrida"},
        })
        self.build_id = build["build_id"]
        build["status"] = status
        build["stage"] = stage
        build["record_count"] = count
        self.repo.save_build(build)
        self.repo.save_records(self.build_id, record_rows)
        self.manager._runtime_requests[self.build_id] = dict(self.request)
        # A fresh coordinator per test keeps shared provider capacity isolated.
        monkeypatch.setattr(cbm, "capacity_coordinator", ConcurrencyCoordinator())
        monkeypatch.setattr(cbm, "chat_complete", self._fake_chat_complete)

    # -- instrumentation ---------------------------------------------------

    def _fake_chat_complete(self, **kwargs):
        prompt = str(kwargs.get("prompt") or "")
        model = str(kwargs.get("model") or "")
        marker = _marker_in(prompt)
        hold_for = ""
        with self._cond:
            self.calls.append({
                "schema": str(kwargs.get("schema_name") or ""),
                "marker": marker,
                "model": model,
            })
            self._inflight += 1
            self.peak = max(self.peak, self._inflight)
            self._provider_inflight[model] = self._provider_inflight.get(model, 0) + 1
            self.provider_peak[model] = max(self.provider_peak.get(model, 0), self._provider_inflight[model])
            self._cond.notify_all()
            held = self._hold.get(model, 0)
            if held and self._hold_entered.get(model, 0) < held:
                self._hold_entered[model] = self._hold_entered.get(model, 0) + 1
                hold_for = "hold"
            elif (
                self._wave is not None
                and model == self._wave[0]
                and marker not in self._wave[2]
                and self._wave_entered < self._wave[1]
            ):
                self._wave_entered += 1
                hold_for = "wave"
        try:
            if hold_for == "hold":
                if not self._hold_gate.wait(timeout=_GATE_TIMEOUT):
                    raise RuntimeError("hold gate was never released")
            elif hold_for == "wave":
                if not self._wave_gate.wait(timeout=_GATE_TIMEOUT):
                    raise RuntimeError("wave gate was never released")
            payload = _FIXTURE_PAYLOADS.get(str(kwargs.get("schema_name") or ""))
            return json.dumps(payload) if payload is not None else "{}"
        finally:
            with self._cond:
                self._inflight -= 1
                self._provider_inflight[model] -= 1
                self._cond.notify_all()

    def wait_until(self, predicate, timeout: float = _WAIT_TIMEOUT) -> bool:
        # Condition.wait_for evaluates predicates while the caller holds the
        # lock and releases it only inside wait(); the RLock lets the
        # instrumentation predicates re-acquire it on the same thread.
        with self._cond:
            return self._cond.wait_for(predicate, timeout)

    @property
    def inflight(self) -> int:
        with self._lock:
            return self._inflight

    def release_hold(self) -> None:
        self._hold_gate.set()

    def release_wave(self) -> None:
        self._wave_gate.set()

    # -- build/run control --------------------------------------------------

    def build_state(self) -> dict:
        return self.repo.get_build(self.build_id)

    def record_rows(self) -> list[dict]:
        return self.repo.load_records(self.build_id)

    def switch(self, model: str, *, limit: int, profile: str) -> None:
        self.manager.switch_provider_profile(self.build_id, {
            "provider_profile_id": profile,
            "provider": "openai",
            "model": model,
            "base_url": f"https://{model}.example/v1",
            "api_key": f"sk-{model}",
            "max_concurrent_requests": limit,
        })

    def start_scheduler(self) -> None:
        """Run the real enrichment scheduler on a dedicated daemon thread."""
        manifest = self.build_state().get("manifest") or {}
        rows = self.record_rows()

        def run() -> None:
            try:
                self.scheduler_result = self.manager._schedule_build_enrichment(
                    self.build_id, self.request, manifest, rows,
                )
            except BaseException as exc:
                # Reported to the test; the thread must still signal completion.
                self.scheduler_error = exc
            finally:
                self._scheduler_done.set()

        self._thread = threading.Thread(target=run, daemon=True, name="switch-execution-test-scheduler")
        self._thread.start()

    def join(self, timeout: float = _JOIN_TIMEOUT) -> bool:
        if self._thread is not None:
            self._thread.join(timeout)
        return not self._thread.is_alive() if self._thread else True

    def wait_scheduler(self, timeout: float = _WAIT_TIMEOUT) -> bool:
        return self._scheduler_done.wait(timeout)

    def wait_operation(self, timeout: float = _WAIT_TIMEOUT) -> str:
        """Wait for a retry/rerun operation to settle; return its state."""

        def state() -> str:
            operation = self.build_state().get("metadata_operation") or {}
            return str(operation.get("state") or "")

        self.wait_until(lambda: state() in {"completed", "failed", "cancelled"}, timeout)
        return state()

    def shutdown(self) -> None:
        """Release every gate and reap threads so a failing test cannot hang."""
        self._hold_gate.set()
        self._wave_gate.set()
        if self._thread is not None:
            self._thread.join(_JOIN_TIMEOUT)
        self.manager._executor.shutdown(wait=True, cancel_futures=True)


@pytest.fixture
def harness_factory(tmp_path, monkeypatch):
    created: list[_SwitchHarness] = []

    def make(**kwargs):
        harness = _SwitchHarness(tmp_path, monkeypatch, **kwargs)
        created.append(harness)
        return harness

    yield make
    for harness in created:
        harness.shutdown()


def _assert_every_record_enriched_once(harness: _SwitchHarness) -> None:
    """Each record ran exactly its three metadata families, with no repeats."""
    per_record = Counter(call["marker"] for call in harness.calls)
    expected = {f"RECMARK-{index:02d}" for index in range(1, 13)}
    assert set(per_record) == expected, f"unexpected record markers: {sorted(per_record)}"
    assert all(count == 3 for count in per_record.values()), f"family counts: {dict(per_record)}"
    pairs = Counter((call["marker"], call["schema"]) for call in harness.calls)
    assert all(count == 1 for count in pairs.values()), "a record ran the same family twice"
    rows = {str(row.get("record_id")): row for row in harness.record_rows()}
    assert len(rows) == 12
    assert all(row.get("metadata_enrichment_state") == "complete" for row in rows.values())


# -- the switch must travel live to the execution layer ---------------------


def test_increased_concurrency_mid_pass_reaches_transport_overlap_without_restart(
    tmp_path, monkeypatch, harness_factory,
):
    """A 1->8 switch raises the window, pools, and metric live, in one pass.

    The first record's call is held so the switch lands mid-pass. After the
    switch, the held record finishes on the old model, the next wave of records
    is admitted at the switched-to concurrency, and transport-level overlap on
    the new provider reaches at least four (the permit arithmetic here pins
    exactly eight). The reported metric becomes the new limit, every record
    still runs its three families exactly once, and the build is never
    restarted or cancelled.
    """
    harness = harness_factory(records=12, limit=1, hold={"model-a": 1}, wave=("model-b", 8, frozenset({"RECMARK-01"})))
    harness.start_scheduler()
    assert harness.wait_until(lambda: harness.inflight == 1), "the first record never reached the transport"
    assert harness.peak == 1
    assert harness.build_state()["metadata_concurrency"] == 1

    harness.switch("model-b", limit=8, profile="profile-b")
    harness.release_hold()

    assert harness.wait_until(
        lambda: harness.provider_peak.get("model-b", 0) >= _MIN_OVERLAP, timeout=2.5,
    ), f"post-switch calls never overlapped >= {_MIN_OVERLAP} (peak={harness.provider_peak.get('model-b', 0)})"
    # Tasks reach the transport one at a time (each does lock-protected
    # checkpoint/trace work first), so wait for the wave to fill: eight blocked
    # calls hold every permit, which makes the overlap deterministic.
    assert harness.wait_until(
        lambda: harness.provider_peak.get("model-b", 0) >= 8, timeout=8.0,
    ), f"the post-switch wave never filled (peak={harness.provider_peak.get('model-b', 0)})"
    harness.release_wave()
    assert harness.join(), "the scheduler thread did not finish"
    assert harness.scheduler_error is None

    # Eight records in flight x the new limit of eight permits: the first eight
    # model-b calls hold every permit, so overlap is exactly eight, not merely
    # "at least four".
    assert harness.provider_peak.get("model-b") == 8
    assert harness.build_state()["metadata_concurrency"] == 8
    assert {call["model"] for call in harness.calls} == {"model-a", "model-b"}
    _assert_every_record_enriched_once(harness)
    assert harness.inflight == 0


def test_decreased_concurrency_mid_pass_reports_reduced_limit_and_serializes_new_admissions(
    tmp_path, monkeypatch, harness_factory,
):
    """An 8->1 switch is honored: the metric drops to one and new work serializes.

    Eight records are held in flight at the transport. After the switch to a
    one-slot profile, calls on the new provider never overlap more than one,
    and the reported concurrency becomes one. (In-flight work on the old
    provider finishes undisturbed; that is the documented switch contract.)
    """
    harness = harness_factory(records=12, limit=8, hold={"model-a": 8})
    harness.start_scheduler()
    assert harness.wait_until(lambda: harness.inflight == 8, timeout=8.0), (
        "eight records never reached the transport"
    )
    assert harness.peak == 8
    assert harness.build_state()["metadata_concurrency"] == 8

    harness.switch("model-b", limit=1, profile="profile-b")
    harness.release_hold()
    assert harness.join(), "the scheduler thread did not finish"
    assert harness.scheduler_error is None

    assert harness.provider_peak.get("model-b", 0) <= 1
    # The pre-fix code froze the metric at the pass-start limit; a correct
    # implementation reports the reduced limit.
    assert harness.build_state()["metadata_concurrency"] == 1
    assert {call["model"] for call in harness.calls} == {"model-a", "model-b"}
    _assert_every_record_enriched_once(harness)
    assert harness.inflight == 0


def test_two_mid_pass_switches_last_limit_governs_subsequent_admissions_without_losing_work(
    tmp_path, monkeypatch, harness_factory,
):
    """1->8->2 with distinct capacity keys: the last limit governs what follows.

    The first switch admits a wave at eight; a second switch to a two-slot
    profile lands mid-wave. Calls on the second new provider never overlap
    more than two, the first wave still reached eight, and all twelve records
    still run exactly their three families once each: no work lost or
    duplicated across the switches.
    """
    harness = harness_factory(
        records=12, limit=1, hold={"model-a": 1}, wave=("model-b", 8, frozenset({"RECMARK-01"})),
    )
    harness.start_scheduler()
    assert harness.wait_until(lambda: harness.inflight == 1), "the first record never reached the transport"
    harness.switch("model-b", limit=8, profile="profile-b")
    harness.release_hold()
    assert harness.wait_until(
        lambda: harness.provider_peak.get("model-b", 0) >= _MIN_OVERLAP, timeout=2.5,
    ), f"the first wave never overlapped >= {_MIN_OVERLAP}"
    # Wait for the wave to fill (eight blocked calls hold every permit) before
    # landing the second switch; see the increase test for why tasks trickle.
    assert harness.wait_until(
        lambda: harness.provider_peak.get("model-b", 0) >= 8, timeout=8.0,
    ), f"the first wave never filled (peak={harness.provider_peak.get('model-b', 0)})"

    # Land the second switch while the first wave is still held in flight.
    harness.switch("model-c", limit=2, profile="profile-c")
    harness.release_wave()
    assert harness.join(), "the scheduler thread did not finish"
    assert harness.scheduler_error is None

    assert harness.provider_peak.get("model-b") == 8
    assert harness.provider_peak.get("model-c", 0) <= 2
    assert {call["model"] for call in harness.calls} == {"model-a", "model-b", "model-c"}
    _assert_every_record_enriched_once(harness)
    assert harness.inflight == 0


# -- retry/rerun must not drop an omitted concurrency to one slot ------------


def test_retry_with_omitted_concurrency_uses_stored_build_limit(tmp_path, monkeypatch, harness_factory):
    """A metadata retry whose request omits concurrency keeps the build's limit.

    Three records carry retryable incomplete fields. The operation request
    omits ``max_concurrent_requests``; the persisted build request carries
    eight. The retry worker's execution window and pools must follow the
    build's limit — the three records' families overlap at the transport
    instead of serializing at the one-slot default — and the operation must
    settle without losing work.
    """
    harness = harness_factory(records=3, limit=8, status="awaiting_review", stage="review", hold={"model-a": 3})
    # Make the retryable-field contract explicit: llm_failed issue codes.
    rows = harness.record_rows()
    for row in rows:
        row["metadata_incomplete_fields"] = ["speaker", "quoted_speaker"]
        row["metadata_field_status"] = {
            "speaker": {"reason_code": "llm_failed"},
            "quoted_speaker": {"reason_code": "llm_failed"},
        }
    harness.repo.save_records(harness.build_id, rows)
    result = harness.manager.retry_incomplete_metadata(harness.build_id, {
        "provider": "openai", "model": "model-a",
    })
    assert result["status"] == "running"

    assert harness.wait_until(lambda: harness.inflight >= 3, timeout=5.0), (
        f"retry never scheduled records concurrently (inflight={harness.inflight})"
    )
    harness.release_hold()
    state = harness.wait_operation(timeout=15)
    assert state == "completed", f"retry operation did not complete: {harness.build_state().get('warnings')}"
    assert len(harness.calls) == 9
    per_record = Counter(call["marker"] for call in harness.calls)
    assert set(per_record) == {"RECMARK-01", "RECMARK-02", "RECMARK-03"}
    assert all(count == 3 for count in per_record.values())


def test_rerun_with_omitted_concurrency_uses_stored_build_limit(tmp_path, monkeypatch, harness_factory):
    """An enrichment rerun whose request omits concurrency keeps the build's limit.

    Same contract as the retry path, exercised through the multi-pass rerun
    worker: three records, an operation request without
    ``max_concurrent_requests``, and a stored build limit of eight. The pass's
    execution window and pools must follow the build's limit — families of the
    three records overlap at the transport instead of serializing at the
    one-slot default — and the pass must merge results without losing work.
    """
    harness = harness_factory(records=3, limit=8, status="awaiting_review", stage="review", hold={"model-a": 3})
    result = harness.manager.rerun_metadata_enrichment(harness.build_id, {
        "provider": "openai", "model": "model-a", "scope": "all", "passes": 1,
    })
    assert result["status"] == "running"

    assert harness.wait_until(lambda: harness.inflight >= 3, timeout=2.5), (
        f"rerun never scheduled records concurrently (inflight={harness.inflight})"
    )
    harness.release_hold()
    state = harness.wait_operation(timeout=15)
    assert state == "completed", f"rerun operation did not complete: {harness.build_state().get('warnings')}"
    assert len(harness.calls) == 9
    per_record = Counter(call["marker"] for call in harness.calls)
    assert set(per_record) == {"RECMARK-01", "RECMARK-02", "RECMARK-03"}
    assert all(count == 3 for count in per_record.values())


# -- cancellation must stay clean under the live window ----------------------


def test_cancelled_mid_pass_stops_admitting_and_leaves_no_orphan_workers(tmp_path, monkeypatch, harness_factory):
    """Cancellation stops new admissions and attempts, and leaves no threads behind.

    One record is held in flight at the transport. Cancelling the build must
    stop the scheduler from admitting further records and stop new provider
    attempts for the held record, let the in-flight call finish, terminate the
    scheduler thread, and shut the metadata/family pools down completely.
    """
    harness = harness_factory(records=12, limit=1, hold={"model-a": 1})
    harness.start_scheduler()
    assert harness.wait_until(lambda: harness.inflight == 1), "the first record never reached the transport"

    harness.manager.cancel(harness.build_id)
    harness.release_hold()
    assert harness.wait_scheduler(timeout=15), "scheduler never terminated"

    markers = {call["marker"] for call in harness.calls}
    assert markers == {"RECMARK-01"}, f"cancelled pass admitted more records: {sorted(markers)}"
    assert len(harness.calls) <= 3
    assert harness.scheduler_error is None or isinstance(harness.scheduler_error, InterruptedError)
    # No pool threads from this pass may survive the scheduler's shutdown.
    leftover = [
        thread.name for thread in threading.enumerate()
        if thread.name.startswith(("pdf-corpus-meta", "pdf-corpus-family"))
    ]
    assert leftover == [], f"orphaned executor threads: {leftover}"


# -- the window primitive the fix relies on -----------------------------------


def test_bounded_window_follows_a_live_limit():
    """bounded_as_completed re-reads a callable max_pending on every refill.

    The window starts at one slot; after the first result is yielded the limit
    grows to three, and the next refill must admit three items at once. This
    is the primitive the metadata scheduler uses so a mid-pass provider switch
    can change the pending window without reconstructing the executor.
    """
    submitted: list[int] = []
    snapshots: list[list[int]] = []
    limit_state = {"value": 1}

    def submit(item: int) -> Future:
        submitted.append(item)
        future: Future = Future()
        future.set_result(item)
        return future

    def generator():
        yield from bounded_as_completed(range(6), submit, max_pending=lambda: limit_state["value"])

    results = generator()
    seen: list[int] = []
    for item, future in results:
        future.result()
        seen.append(item)
        snapshots.append(list(submitted))
        if len(snapshots) == 1:
            # The window was one; raise it before the next refill runs.
            limit_state["value"] = 3
    assert seen == list(range(6))
    assert snapshots[0] == [0], "the initial window did not admit exactly one item"
    assert snapshots[1] == [0, 1, 2, 3], "the refill did not follow the raised limit"
    assert submitted == list(range(6))


def test_bounded_window_clamps_a_live_limit_to_one():
    """A callable window returning zero is clamped, never a crash or a stall."""
    submitted: list[int] = []

    def submit(item: int) -> Future:
        submitted.append(item)
        future: Future = Future()
        future.set_result(item)
        return future

    results = bounded_as_completed(range(3), submit, max_pending=lambda: 0)
    seen = [item for item, _ in results]
    assert seen == [0, 1, 2]
    assert submitted == [0, 1, 2]