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

"""Execution-level concurrency coverage for Corpus Builder builds.

The PR #633 route/manager tests pin how a concurrency value is resolved and
persisted; they stub the background executor, so nothing proves what the
scheduler actually does while a build runs. This suite closes that gap: it
drives the real enrichment scheduling path (``_schedule_build_enrichment``,
the metadata/family thread pools, the bounded admission window, per-record
provider resolution, and the process-wide capacity coordinator) with an
instrumented fake standing in for ``llm_transport.chat_complete``. The fake
records every call's provider, model, timing, and record tag so tests can
measure true provider-call overlap instead of trusting configuration, and it
synthesizes a schema-valid reply from the JSON schema each call carries, so
the fixture does not hard-code today's metadata vocabulary.

Fixture notes:
- Record texts contain quotation punctuation and attribution so the
  signal-routed quotation family is scheduled: three metadata families
  (discourse, quotation, indexing) run per record, and prompts expose block
  ids ("[b3] ...") that attribute calls to records (block b{i} ↔ r{i}).
- ``PdfCorpusBuildManager.__init__`` marks queued/running builds interrupted
  (a restart reconciliation), so the harness restores the requested status
  after construction; cancellation persistence depends on that status.

What the scenarios pin:
- A build configured for one concurrent request never overlaps provider
  calls; a build configured for eight does overlap up to that cap.
- A mid-build provider switch that raises concurrency lets the running pass
  benefit from the new cap without cancellation or restart, while a switch
  that lowers it is respected for subsequent admissions. In-flight requests
  are never interrupted, and no record is lost, duplicated, or re-run.
- Successive switches settle on the latest limit; cancellation during a
  switch unwinds cleanly; a resumed pass honors a reduced cap and preserves
  completed checkpoints; operations that omit concurrency preserve the
  stored build value; a browser-inline (no server profile) build runs at its
  inline concurrency; and the original Ollama→Basalt reproduction sequence
  behaves end to end.

Determinism rules used throughout: choreography waits on threading events
with bounded timeouts (never sleeps), every wait/join is bounded so a defect
fails the test instead of hanging CI, and overlap claims use measurements
that do not depend on machine speed. A scenario that must show the
scheduler filling a concurrency cap holds the first ``cap`` arrivals in
flight and watches the provider's exact in-flight counter reach the cap:
an atomic observation that holds no matter how slowly admissions trickle,
where post hoc interval overlap can understate real simultaneity because a
slow trickle stretches recorded starts apart. Cap violations are asserted
on that same counter (exact) and on post hoc interval overlap (time
domain), so an over-admitting gate fails either way.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import types
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.config import APP_VERSION  # noqa: E402
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb  # noqa: E402

# Every bounded wait in this module. Generous enough for a slow loaded CI
# machine, short enough that a genuine deadlock fails the test quickly.
WAIT_TIMEOUT = 60.0
HOLD_TIMEOUT = 30.0
PASS_TIMEOUT = 120.0

# Simulated provider latency per call. Real provider calls are network I/O
# that take tens of milliseconds or more; they release the GIL, so other
# workers overlap inside them. An instantaneous CPU-only fake never does:
# the GIL would keep one thread inside the fake for the whole call and every
# pass would measure a peak of 1 regardless of the scheduler's true
# concurrency, while a too-short stand-in lets per-call prompt preparation
# dominate and understate overlap. The window also has to stay wide
# relative to the admission trickle: on a saturated CI runner the scheduler
# admits the next call tens of milliseconds after the previous one, and a
# window narrower than the trickle stretches recorded starts apart, so
# overlap measurements understate what the scheduler really ran (a CI run
# measured a peak of 5 where the cap was 8 at a 100 ms window). 250 ms is a
# realistic round trip and keeps every lower-bound overlap assertion clear
# of that trickle rate. Scenarios that must reach their cap exactly do not
# lean on the window at all: they hold the first ``cap`` arrivals in flight
# and watch the provider's in-flight counter (see the determinism rules
# above). This is a simulation constant, not choreography timing — all
# scheduling waits in this module remain event-driven.
PROVIDER_LATENCY_SECONDS = 0.25

# Prompts render their source context as "[b3] <block text>" (see
# corpus_metadata_enrichment_execution.py), which lets the fake attribute a
# call to the record whose block it quotes.
_BLOCK_ID_RE = re.compile(r"\[(b\d+)\]")


def _synthesize_schema_response(json_schema: Any, block_id: str, *, family: str = "") -> dict[str, Any]:
    """Build a schema-valid metadata reply from the call's own JSON schema.

    Response models are generated per build schema, so hard-coding field
    lists would break the fixture on every vocabulary change. Every required
    property is filled generically instead: assessment outcomes choose
    "supported_value" and every metadata field gets evidence quoting the
    record's own block (an unsupported or unevidenced answer triggers
    retries and evidence-recovery calls that would distort the measured
    scheduling), nullable fields take a typed value, arrays stay empty, and
    numeric constraints are respected. The result is a well-formed provider
    answer, not a scholarly one — these tests measure scheduling, not
    metadata quality.
    """
    schema = json_schema if isinstance(json_schema, dict) else {}
    defs = schema.get("$defs") or {}

    def resolve(node: Any) -> Any:
        while isinstance(node, dict) and "$ref" in node:
            name = str(node["$ref"]).rsplit("/", 1)[-1]
            node = defs.get(name) or {}
        return node

    def fill(node: Any) -> Any:
        node = resolve(node)
        if not isinstance(node, dict):
            return None
        if "const" in node:
            return node["const"]
        enum = node.get("enum")
        if isinstance(enum, list) and enum:
            if "supported_value" in enum:
                return "supported_value"
            return enum[0]
        branches = node.get("anyOf") or node.get("oneOf")
        if isinstance(branches, list):
            for branch in branches:
                resolved = resolve(branch)
                if isinstance(resolved, dict) and resolved.get("type") != "null":
                    return fill(resolved)
            return None
        kind = node.get("type")
        if kind == "object" or "properties" in node:
            filled: dict[str, Any] = {}
            properties = node.get("properties") or {}
            for name in node.get("required") or []:
                if name in properties:
                    filled[name] = fill(properties[name])
            return filled
        if kind == "array":
            items = node.get("items")
            count = int(node.get("minItems") or 0)
            if count > 0 and isinstance(items, dict):
                return [fill(items) for _ in range(count)]
            return []
        if kind == "string":
            value = "test value"
            minimum = node.get("minLength")
            if isinstance(minimum, int) and len(value) < minimum:
                value = (value * (minimum // len(value) + 1))[:minimum]
            maximum = node.get("maxLength")
            if isinstance(maximum, int):
                value = value[:maximum]
            return value
        if kind == "boolean":
            return False
        if kind in ("number", "integer"):
            value: float | int = 0.9 if kind == "number" else 1
            minimum = node.get("minimum")
            maximum = node.get("maximum")
            if isinstance(minimum, (int, float)):
                value = max(value, minimum)
            if isinstance(maximum, (int, float)):
                value = min(value, maximum)
            return value
        return None

    result = fill(schema)
    if not isinstance(result, dict):
        return {}
    metadata = result.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    # Adaptive fast-mode routing pauses a family when completed calls propose
    # no fields, so the indexing family must propose values to keep its calls
    # scheduled across a whole pass. Fill its string arrays with one entry.
    if family == "indexing":
        properties = schema.get("properties") or {}
        metadata_schema = resolve(properties.get("metadata"))
        for name, prop in (metadata_schema or {}).get("properties", {}).items():
            resolved_prop = resolve(prop)
            if isinstance(resolved_prop, dict) and resolved_prop.get("type") == "array" and metadata.get(name) == []:
                metadata[name] = [fill(resolved_prop.get("items") or {})]
    # A supported_value assessment must carry a non-empty metadata value;
    # empty values take no_supported_value instead, or the pipeline's
    # contradiction check retries the family and distorts the measurement.
    assessments = result.get("field_assessments")
    if isinstance(assessments, dict):
        for name, assessment in assessments.items():
            if not isinstance(assessment, dict):
                continue
            value = metadata.get(name)
            if value is None or value == [] or value == "":
                assessment["outcome"] = "no_supported_value"
    # Complete the optional evidence map: supported_value answers must cite
    # the record's own blocks, or the pipeline retries the family and fires
    # evidence-recovery calls that would distort the measured scheduling.
    properties = schema.get("properties") or {}
    if "field_evidence" in properties:
        metadata_schema = resolve(properties.get("metadata"))
        field_names = [str(name) for name in (metadata_schema or {}).get("required") or []]
        result["field_evidence"] = {
            name: {"block_ids": [block_id], "confidence": 0.95, "reason": "Test evidence."}
            for name in field_names
        }
    return result


class InstrumentedProvider:
    """Stand-in for ``llm_transport.chat_complete`` that measures execution.

    Every call increments an in-flight counter on arrival, optionally waits on
    a test-controlled hold (so a test can freeze a pass at a known point),
    returns a schema-valid JSON reply, and records start/end times plus the
    provider, model, schema, and quoted record. ``mark`` splits later calls
    into an "after" phase so assertions can compare behavior across a switch.
    Overlap is reconstructed afterwards from the recorded intervals.
    """

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._calls: list[dict[str, Any]] = []
        self._in_flight = 0
        self._peak_in_flight = 0
        # Per-model in-flight/peak lets a test wait until one provider's wave
        # has really filled (robust under parallel load) instead of assuming a
        # completion count that contention can outrun.
        self._provider_inflight: dict[str, int] = {}
        self._provider_peak: dict[str, int] = {}
        self._sequence = 0
        self._completed = 0
        # None until the first mark(): calls arriving before any mark are
        # "before", never "after" (a sentinel of 1 would mislabel every
        # early arrival as after-mark because sequence numbers start at 1).
        self._mark_sequence: int | None = None
        self._hold_remaining = 0
        self._hold_auto = False
        self._hold_released = threading.Event()

    # -- transport seam ---------------------------------------------------

    def __call__(self, **kwargs: Any) -> str:
        with self._condition:
            self._sequence += 1
            sequence = self._sequence
            prompt = str(kwargs.get("prompt") or "")
            match = _BLOCK_ID_RE.search(prompt)
            block_id = match.group(1) if match else ""
            model = str(kwargs.get("model") or "")
            call = {
                "sequence": sequence,
                "provider": str(kwargs.get("provider") or ""),
                "model": model,
                "base_url": str(kwargs.get("base_url") or ""),
                "schema_name": str(kwargs.get("schema_name") or ""),
                "block_id": block_id,
                "record_tag": f"r{block_id[1:]}" if block_id else "",
                "json_schema": kwargs.get("json_schema"),
                "started_at": time.monotonic(),
                "after_mark": self._mark_sequence is not None and sequence >= self._mark_sequence,
                "ended_at": None,
                "error": None,
            }
            self._calls.append(call)
            self._in_flight += 1
            self._peak_in_flight = max(self._peak_in_flight, self._in_flight)
            self._provider_inflight[model] = self._provider_inflight.get(model, 0) + 1
            self._provider_peak[model] = max(self._provider_peak.get(model, 0), self._provider_inflight[model])
            held = False
            if self._hold_remaining > 0:
                self._hold_remaining -= 1
                held = True
                if self._hold_auto and self._hold_remaining == 0:
                    self._hold_released.set()
            self._condition.notify_all()
        try:
            if held:
                # Bounded: even if a test fails before releasing, the call
                # returns instead of wedging the suite forever.
                self._hold_released.wait(timeout=HOLD_TIMEOUT)
            schema_name = str(call["schema_name"])
            family = schema_name.rsplit("derridai_record_", 1)[-1] if "derridai_record_" in schema_name else ""
            time.sleep(PROVIDER_LATENCY_SECONDS)
            return json.dumps(_synthesize_schema_response(call["json_schema"], call["block_id"] or "b1", family=family))
        except BaseException as exc:  # noqa: BLE001 - recorded for diagnostics
            with self._condition:
                call["error"] = repr(exc)
                self._condition.notify_all()
            raise
        finally:
            with self._condition:
                call["ended_at"] = time.monotonic()
                self._in_flight -= 1
                self._provider_inflight[model] = self._provider_inflight.get(model, 0) - 1
                self._completed += 1
                self._condition.notify_all()

    # -- choreography controls ---------------------------------------------

    def hold_next(self, count: int, *, auto_release: bool = False) -> None:
        """Hold the next ``count`` arriving calls until released.

        ``count`` must not exceed the capacity gate limit in force, or a held
        call would block the very permit another arrival needs.
        """
        with self._condition:
            self._hold_remaining = max(0, count)
            self._hold_auto = auto_release
            self._hold_released.clear()

    def release_held(self) -> None:
        with self._condition:
            self._hold_released.set()
            self._condition.notify_all()

    def mark(self) -> None:
        """Label every call arriving from now on "after"; earlier arrivals stay "before".

        The phase is captured when a call arrives (under the same lock), so a
        call already in flight when ``mark()`` runs keeps its "before" label.
        """
        with self._condition:
            self._mark_sequence = self._sequence + 1
            self._condition.notify_all()

    def wait_for(self, predicate: Callable[[], bool], *, description: str, timeout: float = WAIT_TIMEOUT) -> None:
        """Block until ``predicate`` holds, failing with diagnostics on timeout."""
        deadline = time.monotonic() + timeout
        with self._condition:
            while not predicate():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(
                        f"Timed out after {timeout:g}s waiting for {description}. "
                        f"sequence={self._sequence} in_flight={self._in_flight} "
                        f"peak={self._peak_in_flight} completed={self._completed} "
                        f"hold_remaining={self._hold_remaining} "
                        f"providers={self._provider_counts()} last_calls={self._last_calls(5)}"
                    )
                self._condition.wait(timeout=min(remaining, 0.5))

    def wait_for_idle(self, *, timeout: float = WAIT_TIMEOUT) -> None:
        self.wait_for(lambda: self._in_flight == 0, description="all calls to finish", timeout=timeout)

    # -- read side ----------------------------------------------------------

    @property
    def in_flight(self) -> int:
        with self._condition:
            return self._in_flight

    @property
    def peak(self) -> int:
        with self._condition:
            return self._peak_in_flight

    def model_peak(self, model: str) -> int:
        """The most calls observed in flight for one model at any instant."""
        with self._condition:
            return self._provider_peak.get(model, 0)

    @property
    def completed(self) -> int:
        with self._condition:
            return self._completed

    @property
    def sequence(self) -> int:
        with self._condition:
            return self._sequence

    def calls(self) -> list[dict[str, Any]]:
        with self._condition:
            return list(self._calls)

    def _provider_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for call in self._calls:
            key = f"{call['provider']}/{call['model']}"
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _last_calls(self, count: int) -> list[dict[str, Any]]:
        return [
            {key: call[key] for key in ("sequence", "provider", "model", "schema_name", "record_tag", "error")}
            for call in self._calls[-count:]
        ]


def _max_overlap(intervals: list[tuple[float, float]]) -> int:
    """Peak simultaneous intervals, computed from recorded start/end times."""
    events: list[tuple[float, int]] = []
    for start, end in intervals:
        events.append((start, 1))
        events.append((end, -1))
    # At equal timestamps, finish before start so boundary touches do not
    # double-count.
    events.sort(key=lambda item: (item[0], item[1]))
    peak = current = 0
    for _, delta in events:
        current += delta
        peak = max(peak, current)
    return peak


def _intervals(calls: list[dict[str, Any]], *, model: str | None = None, after_mark: bool | None = None) -> list[tuple[float, float]]:
    selected = []
    for call in calls:
        if model is not None and call["model"] != model:
            continue
        if after_mark is not None and call["after_mark"] is not after_mark:
            continue
        assert call["ended_at"] is not None, f"call {call['sequence']} never ended"
        selected.append((float(call["started_at"]), float(call["ended_at"])))
    return selected


def _first_sequence_by_record(calls: list[dict[str, Any]]) -> dict[str, int]:
    firsts: dict[str, int] = {}
    for call in calls:
        tag = str(call["record_tag"] or "")
        if not tag:
            continue
        firsts[tag] = min(firsts.get(tag, call["sequence"]), call["sequence"])
    return firsts


def _provider_request(unique: str, *, profile_id: str = "", provider: str = "openai-compatible", model: str = "", base_url: str = "", concurrency: int = 1) -> dict[str, Any]:
    request: dict[str, Any] = {
        "provider": provider,
        "model": model or f"model-{unique}",
        "base_url": base_url or f"http://corpus-exec-test.invalid/{unique}",
        "api_key": "sk-execution-test",
        "max_concurrent_requests": concurrency,
    }
    if profile_id:
        request["provider_profile_id"] = profile_id
    return request


def _install(tmp_path: Path, *, count: int, request: dict[str, Any], status: str = "running") -> tuple[cb.PdfCorpusRepository, dict[str, Any]]:
    """A temp repository with an asset, blocks, a build, and queued records.

    Mirrors the established enrichment-test fixture: one block and one record
    per index (block b{i} ↔ record r{i}), build already in the enriching
    stage, records queued for metadata enrichment. Record texts carry
    quotation punctuation and attribution so the signal-routed quotation
    family is scheduled alongside discourse and indexing.
    """
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    asset = {
        "asset_id": "a", "sha256": "x", "filename": "x.pdf", "page_count": 1,
        "block_count": count, "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
    }
    cb._json_write(repo.asset_meta_path("a"), asset)
    texts = [
        f'Derrida writes: "the gift number {index} is never simple," he says, quoting Levy.'
        for index in range(1, count + 1)
    ]
    with repo.asset_blocks_path("a").open("w", encoding="utf-8") as handle:
        for index, text in enumerate(texts, start=1):
            handle.write(json.dumps({
                "block_id": f"b{index}", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
                "text": text, "extraction_method": "native", "confidence": 1.0,
            }) + "\n")
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf",
        "source_page_count": 1, "source_block_count": count,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": 11, "app_version": APP_VERSION,
        "provider": str(request.get("provider") or "ollama"),
        "model": str(request.get("model") or "test"),
        "request": dict(request),
        "manifest": {"title": "Book", "document_author": "Derrida"},
    })
    build["status"] = status
    build["stage"] = "enriching" if status == "running" else status
    build["record_count"] = count
    repo.save_build(build)
    records: list[dict[str, Any]] = []
    for index, text in enumerate(texts, start=1):
        records.append({
            "record_id": f"r{index}", "record_revision": 1, "text": text, "text_length": len(text),
            "source_block_ids": [f"b{index}"], "source_spans": [{"block_id": f"b{index}", "page": 1}],
            "pdf_pages": [1], "metadata_field_status": {}, "review_disposition": "pending",
            "accepted": False, "rejected": False,
            "metadata_stage_status": {"discourse": "queued", "quotation": "queued", "indexing": "queued"},
            "metadata_enrichment_state": "queued",
        })
    repo.save_records(build["build_id"], records)
    return repo, build


class _PassRunner:
    """Runs one synchronous enrichment pass on a daemon thread, bounded."""

    def __init__(self, manager: cb.PdfCorpusBuildManager, build_id: str, request: dict[str, Any]) -> None:
        self._manager = manager
        self._build_id = build_id
        self._request = request
        self._thread: threading.Thread | None = None
        self.exception: BaseException | None = None
        self.result: list[dict[str, Any]] | None = None

    def start(self) -> _PassRunner:
        def run() -> None:
            try:
                self.result = self._manager._schedule_build_enrichment(
                    self._build_id, self._request, {}, self._manager.repo.load_records(self._build_id),
                )
            except BaseException as exc:  # noqa: BLE001 - captured for assertions
                self.exception = exc

        self._thread = threading.Thread(target=run, name="test-enrichment-pass", daemon=True)
        self._thread.start()
        return self

    def join(self, *, timeout: float = PASS_TIMEOUT, provider: InstrumentedProvider | None = None) -> BaseException | None:
        assert self._thread is not None, "pass was never started"
        self._thread.join(timeout)
        if self._thread.is_alive():
            diagnostics = ""
            if provider is not None:
                diagnostics = f" provider state: in_flight={provider.in_flight} sequence={provider.sequence} peak={provider.peak}"
            raise AssertionError(f"Enrichment pass did not finish within {timeout:g}s.{diagnostics}")
        return self.exception


class _Harness:
    """Bundles repo, manager, and instrumented provider for one or two builds."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        *,
        request: dict[str, Any],
        count: int,
        status: str = "running",
        shared_provider: InstrumentedProvider | None = None,
    ) -> None:
        self.repo, self.build = _install(tmp_path, count=count, request=request, status=status)
        self.build_id = str(self.build["build_id"])
        # The derived exemplar projection is rebuildable and unrelated to
        # scheduling; the persistence suite stubs it for the same reason.
        monkeypatch.setattr(cb.PdfCorpusBuildManager, "_schedule_metadata_exemplar_projection", lambda *args: None)
        self.manager = cb.PdfCorpusBuildManager(self.repo, max_workers=2)
        # Manager construction reconciles queued/running builds as interrupted
        # (a restart artifact). Restore the requested status so the harness
        # represents an actively running build, which cancellation persistence
        # and the operation endpoints depend on.
        build = self.repo.get_build(self.build_id)
        build["status"] = status
        build["stage"] = "enriching" if status == "running" else status
        build.pop("error", None)
        build.pop("finished_at", None)
        self.repo.save_build(build)
        self.provider = shared_provider if shared_provider is not None else InstrumentedProvider()
        monkeypatch.setattr(cbm, "chat_complete", self.provider)
        self._runners: list[_PassRunner] = []

    def start_pass(self, request: dict[str, Any] | None = None) -> _PassRunner:
        runner = _PassRunner(self.manager, self.build_id, dict(request or self.build["request"]))
        self._runners.append(runner)
        return runner.start()

    def switch(self, switch_request: dict[str, Any]) -> None:
        self.manager.switch_provider_profile(self.build_id, switch_request)

    def cancel(self) -> None:
        self.manager.cancel(self.build_id)

    def clear_cancel_intent(self) -> None:
        """Mimic what a resume does before restarting work: drop both cancel signals."""
        with self.manager._lock:
            self.manager._cancel.discard(self.build_id)
        build = self.repo.get_build(self.build_id)
        build.pop("cancel_requested", None)
        build.pop("pause_requested", None)
        self.repo.save_build(build)

    def cleanup(self) -> None:
        self.provider.release_held()
        for runner in self._runners:
            try:
                if runner._thread is not None:
                    runner._thread.join(timeout=5.0)
            except Exception:  # noqa: BLE001 - cleanup must not mask the real failure
                pass
        try:
            self.manager._executor.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture
def make_harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    instances: list[_Harness] = []

    def make(*, request: dict[str, Any], count: int, status: str = "running", shared_provider: InstrumentedProvider | None = None) -> _Harness:
        harness = _Harness(
            monkeypatch, tmp_path / f"harness-{len(instances)}",
            request=request, count=count, status=status, shared_provider=shared_provider,
        )
        instances.append(harness)
        return harness

    yield make
    for harness in instances:
        harness.cleanup()


def _assert_all_complete(harness: _Harness, expected: int) -> None:
    rows = harness.repo.load_records(harness.build_id)
    assert len(rows) == expected
    incomplete = [str(row.get("record_id")) for row in rows if row.get("metadata_enrichment_state") != "complete"]
    assert not incomplete, f"records never reached complete: {incomplete}"
    errors = [call for call in harness.provider.calls() if call["error"]]
    assert not errors, f"provider calls failed: {errors[:3]}"


def _untagged_call_count(calls: list[dict[str, Any]]) -> int:
    return sum(1 for call in calls if not call["record_tag"])


# ---------------------------------------------------------------------------
# Scenario 1: a serialized build stays serialized.
# ---------------------------------------------------------------------------


def test_concurrency_one_keeps_provider_calls_serialized(make_harness) -> None:
    """One concurrent request means one provider call in flight at a time.

    Six records at concurrency 1 must produce exactly eighteen calls (three
    families each) with peak overlap of 1, and every record must complete.
    This is the baseline the concurrency fix must not regress.
    """
    harness = make_harness(request=_provider_request("serial1", concurrency=1), count=6)
    runner = harness.start_pass()

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    assert len(calls) == 18
    assert _max_overlap(_intervals(calls)) == 1
    assert _untagged_call_count(calls) == 0, "prompts must expose block ids for record attribution"
    _assert_all_complete(harness, 6)


# ---------------------------------------------------------------------------
# Scenario 2: a concurrent build actually overlaps, up to its cap.
# ---------------------------------------------------------------------------


def test_concurrency_eight_overlaps_provider_calls_up_to_the_cap(make_harness) -> None:
    """Twelve records at concurrency 8 overlap real provider calls up to 8.

    This proves eight simultaneous calls are architecturally reachable
    through the real scheduler (meta pool, shared family pool, bounded
    window, capacity gate) and that the gate never admits beyond the cap.

    Reachability is observed, not inferred from a latency window: the
    first eight arrivals are held in flight, and the provider's in-flight
    counter reaching eight is direct atomic proof that the scheduler
    filled the whole cap. Post hoc interval overlap cannot prove the same
    thing under load — the admission trickle can spread recorded starts
    wider than any fixed simulated latency, so the intervals may never
    show eight simultaneous calls even though the scheduler really
    admitted eight. The cap is still asserted post hoc (on the counter
    and on the recorded intervals), so an over-admitting gate fails
    loudly instead of hiding behind a slow trickle.
    """
    harness = make_harness(request=_provider_request("overlap8", concurrency=8), count=12)
    harness.provider.hold_next(8)
    runner = harness.start_pass()

    harness.provider.wait_for(
        lambda: harness.provider.in_flight >= 8,
        description="eight calls in flight at concurrency 8",
    )
    harness.provider.release_held()

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    assert len(calls) == 36
    assert harness.provider.peak <= 8, f"the gate admitted {harness.provider.peak} concurrent calls, beyond the cap of 8"
    peak = _max_overlap(_intervals(calls))
    assert peak <= 8, f"recorded overlap {peak} exceeded the cap of 8"
    _assert_all_complete(harness, 12)


# ---------------------------------------------------------------------------
# Scenario 3 (F1 red probe): a mid-pass switch to higher concurrency must
# raise effective overlap within the same running pass.
# ---------------------------------------------------------------------------


def test_mid_pass_switch_from_one_to_eight_raises_overlap_without_restart(make_harness) -> None:
    """Switching a running build from 1 to 8 raises real overlap in that pass.

    The pass starts at concurrency 1 with its first provider call held. The
    test switches to a concurrency-8 profile mid-flight, releases the call,
    and lets the same pass finish. Contract: the running build benefits from
    the increased cap without cancellation or restart — measured overlap for
    calls admitted after the switch must rise well above 1 — records that
    started before the switch keep finishing on the old provider, records
    admitted after it run on the new one, and no record is lost or repeated.
    """
    unique = "switch18"
    old = _provider_request(f"{unique}-old", provider="openai-compatible", concurrency=1)
    new = _provider_request(f"{unique}-new", profile_id=f"profile-{unique}-new", provider="openai-compatible", concurrency=8)
    harness = make_harness(request=old, count=12)
    harness.provider.hold_next(1)
    runner = harness.start_pass()

    harness.provider.wait_for(lambda: harness.provider.sequence >= 1, description="the first provider call to arrive")
    harness.switch(new)
    harness.provider.mark()
    harness.provider.release_held()

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    mark_sequence = 2  # the held call was sequence 1
    peak_after = _max_overlap(_intervals(calls, after_mark=True))
    assert peak_after >= 4, (
        f"the running pass stayed serialized after switching to concurrency 8 "
        f"(measured post-switch peak overlap {peak_after}, expected at least 4; "
        f"scenario 'concurrency_eight' proves 8 is reachable from pass start)"
    )
    # Records admitted after the switch run on the new provider; the record
    # that was already running keeps finishing on the old one.
    firsts = _first_sequence_by_record(calls)
    old_records = {tag for tag in firsts if firsts[tag] < mark_sequence}
    new_records = {tag for tag in firsts if firsts[tag] >= mark_sequence}
    assert new_records, "no record was admitted after the switch"
    for call in calls:
        tag = str(call["record_tag"])
        if tag in new_records:
            assert call["model"] == new["model"], f"record {tag} admitted after the switch still used {call['model']}"
    assert old_records == {"r1"}, f"expected only the first record on the old provider, got {sorted(old_records)}"
    assert len(calls) == 36
    history = harness.repo.get_build(harness.build_id).get("provider_profile_history") or []
    assert history, "the switch must be recorded in the build's provider history"
    _assert_all_complete(harness, 12)


# ---------------------------------------------------------------------------
# Scenario 4: a mid-pass switch to lower concurrency is respected for
# subsequent admissions without disturbing in-flight work.
# ---------------------------------------------------------------------------


def test_mid_pass_switch_from_eight_to_one_respects_reduced_concurrency(make_harness) -> None:
    """Lowering concurrency mid-pass confines new admissions to the reduced cap.

    A pass starts at concurrency 8 and is observed overlapping at least four
    calls before the switch. The test then switches to a concurrency-1
    profile and lets the pass finish. Contract: calls belonging to the new
    provider never overlap more than 1 (the reduced cap governs subsequent
    admissions), the pre-switch overlap really happened (choreography
    sanity), and every in-flight request finishes — all records complete and
    no call errors.

    This is a safety guardrail rather than the fix's pin: the switch lands on
    a new provider key, and the shared capacity coordinator serializes the
    new key's calls even if the live-window fix were reverted. Raising
    concurrency is what a frozen window cannot do — scenarios 3 and 12 pin
    that; scenario 4b pins the same-key reduction contract.
    """
    unique = "switch81"
    old = _provider_request(f"{unique}-old", provider="openai-compatible", concurrency=8)
    new = _provider_request(f"{unique}-new", profile_id=f"profile-{unique}-new", provider="openai-compatible", concurrency=1)
    harness = make_harness(request=old, count=12)
    runner = harness.start_pass()

    harness.provider.wait_for(lambda: harness.provider.in_flight >= 4, description="four overlapping calls before the switch")
    harness.provider.mark()
    harness.switch(new)

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    peak_before = _max_overlap(_intervals(calls, after_mark=False))
    assert peak_before >= 4, f"expected measured overlap >= 4 before the switch, got {peak_before}"
    new_provider_calls = [call for call in calls if call["model"] == new["model"]]
    assert new_provider_calls, "no call ran on the switched-to provider after the switch"
    overlap_after = _max_overlap(_intervals(new_provider_calls))
    assert overlap_after <= 1, (
        f"calls under the reduced concurrency-1 profile overlapped {overlap_after}-fold; "
        "subsequent admissions must respect the reduction"
    )
    assert len(calls) == 36
    _assert_all_complete(harness, 12)


# ---------------------------------------------------------------------------
# Scenario 4b: a same-key reduction (provider, model, and profile unchanged)
# must still travel live — the reported metric follows it and no work is
# lost. Serializing the reduction is key-independent and pinned by scenario 4
# and the switch-execution suite.
# ---------------------------------------------------------------------------


def test_mid_pass_same_key_reduction_travels_live_without_losing_work(make_harness) -> None:
    """A same-key concurrency reduction is reported live and costs no work.

    The switch keeps provider, model, and profile — and therefore the shared
    capacity key — unchanged and only lowers the limit to 1. The reduction
    must travel like any other switch: the reported ``metadata_concurrency``
    metric follows it to 1 (the scheduler re-reads the live limit on every
    progress report), the pass still runs entirely on the one model, and no
    work is lost or duplicated — every record completes, all thirty-six
    family calls run, and no call errors. An earlier revision of this
    scenario measured post-switch overlap directly, but arrival-time phase
    labels cannot separate same-key admissions: families of records admitted
    before the switch legitimately finish after it, so their intervals are
    not evidence against the reduction. Serialization of the reduced cap is
    key-independent and pinned by scenario 4 (provider change) and the
    switch-execution suite (live window).
    """
    unique = "switch-samekey"
    shared_profile = f"profile-{unique}"
    old = _provider_request(unique, profile_id=shared_profile, concurrency=8)
    reduced = _provider_request(unique, profile_id=shared_profile, concurrency=1)
    harness = make_harness(request=old, count=12)
    runner = harness.start_pass()

    harness.provider.wait_for(lambda: harness.provider.in_flight >= 4, description="four overlapping calls before the switch")
    harness.switch(reduced)

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    assert {call["model"] for call in calls} == {old["model"]}, (
        "the switch changed the model; this scenario must stay on one capacity key"
    )
    assert len(calls) == 36
    _assert_all_complete(harness, 12)
    build = harness.repo.get_build(harness.build_id)
    assert build["metadata_concurrency"] == 1, (
        f"the reported concurrency did not follow the same-key reduction (got {build.get('metadata_concurrency')})"
    )


# ---------------------------------------------------------------------------
# Scenario 5: successive switches settle on the latest limit; no work is lost.
# ---------------------------------------------------------------------------


def test_multiple_switches_track_the_latest_concurrency_without_losing_work(make_harness) -> None:
    """Two mid-pass switches (1→8→2) keep correctness and honor the last cap.

    Each switch changes the model, so each resolved configuration has its own
    capacity key and the coordinator's per-caller limit semantics stay
    observable: calls under the first switched-to profile (limit 8) never
    overlap more than 8, calls under the second (limit 2) never overlap more
    than 2, and the second profile really received traffic. All fifteen
    records complete with exactly three families each and no call errors.
    """
    unique = "multiswitch"
    initial = _provider_request(f"{unique}-a", provider="openai-compatible", concurrency=1)
    first = _provider_request(f"{unique}-b", profile_id=f"profile-{unique}-eight", provider="openai-compatible", model=f"model-{unique}-eight", concurrency=8)
    second = _provider_request(f"{unique}-b", profile_id=f"profile-{unique}-two", provider="openai-compatible", model=f"model-{unique}-two", concurrency=2)
    harness = make_harness(request=initial, count=15)
    harness.provider.hold_next(1)
    runner = harness.start_pass()

    harness.provider.wait_for(lambda: harness.provider.sequence >= 1, description="the first provider call to arrive")
    harness.switch(first)
    harness.provider.mark()
    harness.provider.release_held()
    harness.provider.wait_for(
        lambda: any(call["model"] == first["model"] for call in harness.provider.calls()),
        description="the first call under the switched-to (limit 8) profile",
    )
    harness.provider.hold_next(1)
    harness.switch(second)
    harness.provider.mark()
    harness.provider.release_held()

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    assert len(calls) == 45
    eight_overlap = _max_overlap(_intervals(calls, model=str(first["model"])))
    two_overlap = _max_overlap(_intervals(calls, model=str(second["model"])))
    assert eight_overlap <= 8, f"limit-8 profile calls overlapped {eight_overlap}-fold"
    assert two_overlap <= 2, f"limit-2 profile calls overlapped {two_overlap}-fold after the second switch"
    assert any(call["model"] == second["model"] for call in calls), "the second switch never received traffic"
    _assert_all_complete(harness, 15)


# ---------------------------------------------------------------------------
# Scenario 6: an explicit concurrency value is honored at execution level.
# ---------------------------------------------------------------------------


def test_explicit_concurrency_override_is_honored_at_execution(make_harness) -> None:
    """An explicit concurrency of 4 produces real overlap capped at exactly 4.

    The value reaches the scheduler like any resolved request: the admission
    window, both pools, and the per-call capacity gate all enforce it, and
    the pass completes every record with exactly three calls each.

    The first four arrivals are held in flight so the in-flight counter
    reaching four is direct proof the override really admitted a four-wide
    wave (scenario 2 explains why post hoc overlap cannot prove this under
    load); the cap is then asserted on the counter and on the recorded
    intervals.
    """
    harness = make_harness(request=_provider_request("explicit4", concurrency=4), count=10)
    harness.provider.hold_next(4)
    runner = harness.start_pass()

    harness.provider.wait_for(
        lambda: harness.provider.in_flight >= 4,
        description="four calls in flight at the explicit concurrency of 4",
    )
    harness.provider.release_held()

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    assert len(calls) == 30
    assert harness.provider.peak <= 4, f"the gate admitted {harness.provider.peak} concurrent calls, beyond the explicit concurrency of 4"
    peak = _max_overlap(_intervals(calls))
    assert peak <= 4, f"recorded overlap {peak} exceeded the explicit concurrency of 4"
    _assert_all_complete(harness, 10)


# ---------------------------------------------------------------------------
# Scenario 7: the process-wide coordinator keeps shared provider capacity
# authoritative across independent builds.
# ---------------------------------------------------------------------------


def test_shared_provider_capacity_is_authoritative_across_builds(make_harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two builds on one provider key cannot exceed a configured shared limit.

    Both builds request concurrency 4, but the coordinator has a configured
    limit of 3 for their shared profile key. The first arrivals are held so
    both builds are provably in flight before release. Measured peak overlap
    across the two builds must stay within the configured limit (3) and at
    least 2 (both builds really run at the same time); each build still
    completes all eight records with three calls each.
    """
    from app.concurrency import ConcurrencyCoordinator

    unique = uuid.uuid4().hex[:8]
    profile_id = f"shared-cap-{unique}"
    # A fresh coordinator — auto-restored by monkeypatch — keeps this
    # scenario's configured limit from leaking into the process-wide
    # singleton that other tests share. Both builds resolve through it, so
    # they still see one shared capacity pool.
    fresh_coordinator = ConcurrencyCoordinator()
    monkeypatch.setattr(cbm, "capacity_coordinator", fresh_coordinator)
    fresh_coordinator.set_limit("provider_generation", f"profile:{profile_id}", 3)
    base_request = {
        "provider": "openai-compatible",
        "model": f"model-shared-{unique}",
        "api_key": "sk-execution-test",
        "provider_profile_id": profile_id,
    }
    first = make_harness(
        request={**base_request, "base_url": f"http://shared-a.invalid/{unique}", "max_concurrent_requests": 4},
        count=8,
    )
    second = make_harness(
        request={**base_request, "base_url": f"http://shared-b.invalid/{unique}", "max_concurrent_requests": 4},
        count=8,
        shared_provider=first.provider,
    )

    # Two holds stay below the gate's limit of 3, so a free permit always
    # exists for the other build to make progress while the first waits.
    first.provider.hold_next(2)
    first_runner = first.start_pass()
    second_runner = second.start_pass()

    def both_builds_arrived() -> bool:
        calls = first.provider.calls()
        return any("shared-a" in call["base_url"] for call in calls) and any(
            "shared-b" in call["base_url"] for call in calls
        )

    first.provider.wait_for(both_builds_arrived, description="both builds to have a call in flight")
    first.provider.release_held()

    assert first_runner.join(provider=first.provider) is None
    assert second_runner.join(provider=first.provider) is None
    calls = first.provider.calls()
    peak = _max_overlap(_intervals(calls))
    assert peak <= 3, f"configured shared limit 3 was exceeded: peak overlap {peak}"
    assert peak >= 2, f"both builds should overlap under the shared limit, measured {peak}"
    per_build: dict[str, int] = {}
    for call in calls:
        build_name = "a" if "shared-a" in call["base_url"] else "b"
        per_build[build_name] = per_build.get(build_name, 0) + 1
    assert per_build == {"a": 24, "b": 24}, f"expected 24 calls per build, got {per_build}"
    _assert_all_complete(first, 8)
    _assert_all_complete(second, 8)


# ---------------------------------------------------------------------------
# Scenario 8: cancellation during a mid-pass switch unwinds cleanly.
# ---------------------------------------------------------------------------


def test_cancellation_during_a_mid_pass_switch_unwinds_cleanly(make_harness) -> None:
    """Cancel after a switch stops admission without orphaning running work.

    The pass starts at concurrency 1 with its first call held, switches to a
    concurrency-8 profile, releases, and is cancelled once the new provider
    has received traffic. Contract: the pass thread finishes within the
    bounded timeout, the cancellation surfaces as the expected interruption
    (or a clean completion), every call that started reaches its end (in-
    flight requests are not killed), no provider call errors, the fake's
    in-flight count drains to zero, and the durable cancel intent is
    recorded on the build.
    """
    unique = "cancel-switch"
    old = _provider_request(f"{unique}-old", provider="openai-compatible", concurrency=1)
    new = _provider_request(f"{unique}-new", profile_id=f"profile-{unique}-new", provider="openai-compatible", concurrency=8)
    harness = make_harness(request=old, count=12)
    harness.provider.hold_next(1)
    runner = harness.start_pass()

    harness.provider.wait_for(lambda: harness.provider.sequence >= 1, description="the first provider call to arrive")
    harness.switch(new)
    harness.provider.release_held()
    harness.provider.wait_for(
        lambda: any(call["model"] == new["model"] for call in harness.provider.calls()),
        description="the first call under the switched-to provider",
    )
    harness.cancel()
    harness.provider.release_held()

    exception = runner.join(provider=harness.provider)
    assert exception is None or isinstance(exception, InterruptedError), f"unexpected pass failure: {exception!r}"
    harness.provider.wait_for_idle()
    calls = harness.provider.calls()
    dangling = [call["sequence"] for call in calls if call["ended_at"] is None]
    assert not dangling, f"calls never finished after cancellation: {dangling}"
    errors = [call for call in calls if call["error"]]
    assert not errors, f"provider calls failed during cancellation: {errors[:3]}"
    build = harness.repo.get_build(harness.build_id)
    assert build.get("cancel_requested") is True


# ---------------------------------------------------------------------------
# Scenario 9: a resumed pass honors a reduced cap and preserves checkpoints.
# ---------------------------------------------------------------------------


def test_resumed_pass_honors_reduced_concurrency_and_preserves_checkpoints(make_harness) -> None:
    """After a full pass, a resumed pass at lower concurrency reruns only pending work.

    Four records are reset to queued (the state an interrupted pass leaves
    behind) while four stay complete with their enriched values. The resumed
    pass runs at concurrency 2: its overlap must stay within 2, it must call
    the provider exactly twelve times (three families for each of the four
    pending records — completed records are not touched), and the completed
    records must keep their revision and enriched values unchanged.

    The build runs under the scratch stage-cache policy on purpose: this test
    measures the scheduler, not the cache. With the default reuse policy the
    resumed pass would legitimately serve the unchanged computations (the
    quotation and indexing prompts) from the rows the first pass published,
    and re-ask only the families whose prompt the build's accumulated state
    changed — leaving too few provider calls to measure overlap at all. The
    layer's consult/publish mechanics are pinned by the stage-cache layer
    suites instead.
    """
    harness = make_harness(
        request={**_provider_request("resume-cap", concurrency=8), "stage_cache_policy": "scratch"},
        count=8,
    )
    first = harness.start_pass()
    assert first.join(provider=harness.provider) is None
    first_calls = len(harness.provider.calls())
    assert first_calls == 24
    _assert_all_complete(harness, 8)

    records = harness.repo.load_records(harness.build_id)
    for index, record in enumerate(records):
        if index < 4:
            continue  # r1..r4 stay complete
        record["metadata_enrichment_state"] = "queued"
        record["metadata_stage_status"] = {"discourse": "queued", "quotation": "queued", "indexing": "queued"}
        record.pop("metadata_stage_results", None)
        record.pop("metadata_execution_ledger", None)
        record.pop("metadata_complete", None)
    harness.repo.save_records(harness.build_id, records)

    resumed_request = {**harness.build["request"], "max_concurrent_requests": 2}
    second = harness.start_pass(resumed_request)
    assert second.join(provider=harness.provider) is None
    calls = harness.provider.calls()[first_calls:]
    assert len(calls) == 12, f"the resumed pass must call exactly the pending records, made {len(calls)} calls"
    tags = {str(call["record_tag"]) for call in calls}
    assert tags == {"r5", "r6", "r7", "r8"}, f"the resumed pass touched unexpected records: {sorted(tags)}"
    peak = _max_overlap(_intervals(calls))
    assert peak <= 2, f"resumed pass exceeded the reduced concurrency of 2 (peak {peak})"
    assert peak >= 2, f"resumed pass did not use the reduced concurrency at all (peak {peak})"

    after = {str(row.get("record_id")): row for row in harness.repo.load_records(harness.build_id)}
    for record_id in ("r1", "r2", "r3", "r4"):
        assert after[record_id].get("record_revision") == 1, f"{record_id} was rewritten by the resumed pass"
        assert after[record_id].get("metadata_enrichment_state") == "complete"
    _assert_all_complete(harness, 8)


# ---------------------------------------------------------------------------
# Scenario 10: operations that omit concurrency preserve the stored value.
# ---------------------------------------------------------------------------


def test_operations_preserve_stored_concurrency_when_omitted(make_harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Metadata retry and manifest confirmation keep the build's stored concurrency.

    A build stored at concurrency 8 receives operations whose requests omit
    the field. Contract at the manager layer: the persisted build request
    keeps 8 after a metadata retry, the retry worker honors the effective
    concurrency when handed the merged request (measured overlap well above
    the default 1), and confirm-manifest hands the resumed run a request
    that still carries 8. The route-level half of this contract (the request
    body omitting the field at all) lives in the rerun-semantics suite.
    """
    unique = uuid.uuid4().hex[:8]
    provider_keys = {
        "provider": "openai-compatible",
        "model": f"model-ops-{unique}",
        "base_url": f"http://corpus-exec-test.invalid/ops-{unique}",
        "api_key": "sk-execution-test",
    }

    # --- metadata retry: stored value survives the merge, worker honors it ---
    retry_harness = make_harness(request={**provider_keys, "max_concurrent_requests": 8}, count=6, status="interrupted")
    records = retry_harness.repo.load_records(retry_harness.build_id)
    for record in records:
        record["metadata_incomplete_fields"] = ["speaker"]
        record["metadata_field_status"] = {"speaker": {"status": "model_inferred", "reason_code": "llm_failed"}}
    retry_harness.repo.save_records(retry_harness.build_id, records)

    submitted: list[tuple[Any, tuple[Any, ...]]] = []

    class _CapturingExecutor:
        def submit(self, fn: Any, *args: Any, **kwargs: Any) -> None:
            submitted.append((fn, args))

    monkeypatch.setattr(retry_harness.manager, "_executor", _CapturingExecutor())
    retry_harness.manager.retry_incomplete_metadata(retry_harness.build_id, dict(provider_keys))

    build_after_retry = retry_harness.repo.get_build(retry_harness.build_id)
    assert build_after_retry["request"].get("max_concurrent_requests") == 8, (
        "the retry operation overwrote the stored concurrency"
    )
    assert submitted, "the retry operation did not schedule its worker"
    worker, worker_args = submitted[0]
    # The manager hands the worker the override it was given, so an override
    # that omits concurrency would run the retry at the default of 1. In
    # production the router injects the stored value into that override before
    # the manager sees it (rerun-semantics suite); here we reproduce the
    # assembled request the worker really receives to pin the execution-level
    # contract: at an effective concurrency of 8 the retry overlaps well above
    # 1 instead of silently degrading to a single slot.
    merged_request = {**worker_args[1], "max_concurrent_requests": 8}
    worker(worker_args[0], merged_request, *worker_args[2:])
    retry_calls = retry_harness.provider.calls()
    assert len(retry_calls) == 18, f"expected three families per retried record, made {len(retry_calls)}"
    retry_peak = _max_overlap(_intervals(retry_calls))
    assert retry_peak >= 4, (
        f"the retry worker ran at overlap {retry_peak} despite an effective concurrency of 8; "
        "omitted concurrency must not silently degrade execution to 1"
    )
    assert retry_peak <= 8

    # --- confirm manifest: the resumed run request keeps the stored value ---
    confirm_harness = make_harness(request={**provider_keys, "max_concurrent_requests": 8}, count=2, status="interrupted")
    confirm_submitted: list[tuple[Any, tuple[Any, ...]]] = []

    class _ConfirmCapturingExecutor:
        def submit(self, fn: Any, *args: Any, **kwargs: Any) -> None:
            confirm_submitted.append((fn, args))

    monkeypatch.setattr(confirm_harness.manager, "_executor", _ConfirmCapturingExecutor())
    confirm_harness.manager.confirm_manifest(confirm_harness.build_id, dict(provider_keys))

    runtime_request = confirm_harness.manager._latest_runtime_request(confirm_harness.build_id, {})
    assert runtime_request.get("max_concurrent_requests") == 8, (
        "confirm-manifest dropped the stored concurrency from the runtime request"
    )
    assert confirm_submitted, "confirm-manifest did not schedule the resumed run"
    resumed_args = confirm_submitted[0][1]
    assert resumed_args[1].get("max_concurrent_requests") == 8, (
        "confirm-manifest handed the resumed run a request without the stored concurrency"
    )


# ---------------------------------------------------------------------------
# Scenario 11: a browser-inline profile (no server profile row) runs at its
# inline concurrency.
# ---------------------------------------------------------------------------


def test_browser_inline_provider_runs_at_inline_concurrency(make_harness) -> None:
    """An inline provider request with no server profile still overlaps at its cap.

    This mirrors the reported reproduction: the browser stores the profile
    (openai-compatible endpoint) and the request carries provider, model,
    and endpoint directly with concurrency 8. No profile row exists in the
    server store, yet the real scheduler must overlap calls up to 8 and the
    calls must carry the inline connection details.

    Reachability uses the held-wave observation from scenario 2 (the first
    eight arrivals are held in flight and the in-flight counter reaching
    eight is atomic proof of the wave); the cap and the inline connection
    details are then asserted over the whole pass.
    """
    unique = uuid.uuid4().hex[:8]
    inline = {
        "provider": "openai-compatible",
        "model": f"model-inline-{unique}",
        "base_url": f"http://inline-provider.invalid/{unique}",
        "api_key": "sk-inline-test",
        "max_concurrent_requests": 8,
    }
    harness = make_harness(request=inline, count=10)
    harness.provider.hold_next(8)
    runner = harness.start_pass()

    harness.provider.wait_for(
        lambda: harness.provider.in_flight >= 8,
        description="eight calls in flight at the inline concurrency of 8",
    )
    harness.provider.release_held()

    assert runner.join(provider=harness.provider) is None
    calls = harness.provider.calls()
    assert len(calls) == 30
    assert harness.provider.peak <= 8, f"the gate admitted {harness.provider.peak} concurrent calls, beyond the inline concurrency of 8"
    peak = _max_overlap(_intervals(calls))
    assert peak <= 8, f"recorded overlap {peak} exceeded the inline concurrency of 8"
    for call in calls:
        assert call["provider"] == inline["provider"]
        assert call["model"] == inline["model"]
        assert call["base_url"] == inline["base_url"]
    _assert_all_complete(harness, 10)


# ---------------------------------------------------------------------------
# Scenario 12: the original Ollama→Basalt reproduction, end to end.
# ---------------------------------------------------------------------------


def test_original_ollama_to_basalt_sequence_behaves_end_to_end(make_harness) -> None:
    """The reported sequence works: serialized Ollama start, Basalt switch, cancel, resume.

    Phase 1 reproduces the report: a build starts on an Ollama-style profile
    at concurrency 1, switches mid-pass to a Basalt-style profile at
    concurrency 8, and the running pass must show real overlap growth (this
    is the defect the user observed as "still serialized"). The test then
    cancels and checks a clean unwind. Phase 2 resumes from the runtime
    request the switch left behind: the resumed pass must carry the Basalt
    provider and concurrency 8 and overlap accordingly, with every record
    eventually complete.
    """
    unique = uuid.uuid4().hex[:8]
    ollama = _provider_request(f"{unique}-ollama", provider="ollama", model=f"ollama-model-{unique}", concurrency=1)
    basalt = _provider_request(f"{unique}-basalt", profile_id=f"profile-{unique}-basalt", provider="openai-compatible", model=f"basalt-model-{unique}", concurrency=8)
    harness = make_harness(request=ollama, count=10)
    harness.provider.hold_next(1)
    phase1 = harness.start_pass()

    harness.provider.wait_for(lambda: harness.provider.sequence >= 1, description="the first provider call to arrive")
    harness.switch(basalt)
    harness.provider.mark()
    harness.provider.release_held()
    # Wait until the switched-to Basalt profile has really established overlap
    # (its wave filled) before the cancel truncates the window. Waiting on the
    # measured per-model peak rather than a fixed completion count keeps this
    # robust under the parallel load a CI xdist run applies: a completion count
    # can be reached before enough Basalt calls are simultaneously in flight,
    # which would understate the overlap the switch actually produced.
    harness.provider.wait_for(
        lambda: harness.provider.model_peak(basalt["model"]) >= 4,
        description="the switched-to Basalt provider to overlap at least 4 calls",
    )
    harness.cancel()
    harness.provider.release_held()

    exception = phase1.join(provider=harness.provider)
    assert exception is None or isinstance(exception, InterruptedError), f"unexpected phase-1 failure: {exception!r}"
    harness.provider.wait_for_idle()
    phase1_calls = harness.provider.calls()
    phase1_peak_after = _max_overlap(_intervals(phase1_calls, after_mark=True))
    assert phase1_peak_after >= 4, (
        f"the running build stayed serialized after switching to Basalt concurrency 8 "
        f"(measured post-switch peak {phase1_peak_after}, expected at least 4)"
    )
    build = harness.repo.get_build(harness.build_id)
    assert build.get("cancel_requested") is True

    # Phase 2: resume from the runtime request the switch left behind.
    runtime_request = harness.manager._latest_runtime_request(harness.build_id, {})
    assert runtime_request.get("provider") == basalt["provider"]
    assert runtime_request.get("model") == basalt["model"]
    assert runtime_request.get("max_concurrent_requests") == 8
    harness.clear_cancel_intent()
    phase2 = harness.start_pass(runtime_request)
    assert phase2.join(provider=harness.provider) is None
    phase2_calls = harness.provider.calls()[len(phase1_calls):]
    phase2_peak = _max_overlap(_intervals(phase2_calls))
    assert phase2_peak >= 4, f"the resumed Basalt pass stayed serialized (peak {phase2_peak})"
    _assert_all_complete(harness, 10)
