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

"""The write-amplification harness's journal instrumentation, pinned by deterministic fixtures.

Why: the measurement harness must distinguish retained journal size from cumulative write
volume. An autonomous scenario that appended 342 calls into a 250-call retention cap looks
identical on disk to one that appended 187 — retained size alone cannot show the write
volume, the rewrite overhead, or the compaction behaviour the report claims to measure.
These fixtures pin the accounting guarantees the report's ratios rest on: byte-exact
counting with the writer's own serialization options, exactly-once accounting, failures
never counted as successes, tail-repair bytes, cap-triggered and repeated compaction,
concurrency, build isolation, legacy-trace exclusion, and explicit zero denominators.

How: loads scripts/measure_corpus_write_amplification.py by path (the pattern
test_migrate_css_tokens.py uses), with the standard rag stub installed first so the
script's own stub never replaces it, and the environment variables the script sets at
import time restored afterwards. Drives the real repository and the real manager trace
methods in temp roots — no provider, no inference. The large 10,000-call workload lives
in the script's `--journal-benchmark` mode, not here; these tests use small workloads.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

# The standard rag stub (same shape as test_corpus_llm_trace_journal.py): installed
# BEFORE the measurement script loads, so the script's setdefault never replaces it.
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
        spec = importlib.util.spec_from_file_location("app._rag_real", str(ROOT / "api" / "app" / "rag.py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("app._rag_real", module)
        spec.loader.exec_module(module)
        _real_rag = module
    return getattr(_real_rag, name)


rag_stub.__getattr__ = _rag_stub_getattr
sys.modules.setdefault("app.rag", rag_stub)

from app.corpus import corpus_build_lifecycle as cbl  # noqa: E402

# The environment variables the measurement script sets at import time; saved and
# restored around the import so a later test module's imports never see them.
_SCRIPT_ENV_KEYS = (
    "AUTH_DB_PATH",
    "SYSTEM_DB_PATH",
    "CHROMA_DATA_ROOT",
    "CHROMA_PATH",
    "CHROMA_BASE_URL",
    "OLLAMA_BASE_URL",
    "RAG_MODEL_CACHE",
)

_saved_env = {key: os.environ.get(key) for key in _SCRIPT_ENV_KEYS}
try:
    _spec = importlib.util.spec_from_file_location(
        "measure_corpus_write_amplification", ROOT / "scripts" / "measure_corpus_write_amplification.py"
    )
    assert _spec and _spec.loader
    harness = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(harness)
finally:
    for _key, _value in _saved_env.items():
        if _value is None:
            os.environ.pop(_key, None)
        else:
            os.environ[_key] = _value


def _writer_line_bytes(event: dict) -> int:
    """The production writer's own serialization: compact separators plus the LF framing."""
    return len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1


def _build(repo, build_seed: str) -> str:
    return repo.create_build(
        {
            "asset_id": f"synthetic-{build_seed}",
            "source_sha256": f"sha-{build_seed}",
            "source_filename": f"{build_seed}.pdf",
            "source_page_count": 1,
            "source_block_count": 1,
            "schema_version": harness.cb.SCHEMA_VERSION,
            "profile_id": harness.cb.PROFILE_VERSION,
            "profile_version": 2,
            "provider": "ollama",
            "model": "measurement-stub",
            "request": {},
            "warnings": [],
        }
    )["build_id"]


@pytest.fixture()
def repo_manager(tmp_path: Path):
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "harness")
    manager = harness.cbm.PdfCorpusBuildManager(repo, max_workers=1)
    try:
        yield repo, manager, build_id
    finally:
        manager._executor.shutdown(wait=True)


def _drive_call(manager, build_id: str, index: int, *, prompt: str = "p") -> None:
    manager._llm_trace_start(
        build_id,
        call_id=f"{build_id}:{index}",
        schema_name="harness_schema",
        role="segmentation",
        attempt=1,
        provider="stub",
        model="measurement-stub",
        prompt=prompt,
        response_schema={"type": "object"},
        generation={},
        max_tokens=100,
    )
    manager._llm_trace_finish(build_id, f"{build_id}:{index}", raw_response=f'{{"n": {index}}}')


def test_under_cap_workload_counts_appends_exactly(repo_manager):
    """Append-only under the caps: every byte counted once; the ratios are exactly 1."""
    repo, manager, build_id = repo_manager
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    for index in range(5):
        _drive_call(manager, build_id, index, prompt=f"prompt {index}   separator")

    summary = counter.summary()
    events = repo.read_llm_trace_journal(build_id)
    assert summary["appends"] == 10
    assert summary["append_bytes"] == sum(_writer_line_bytes(event) for event in events)
    assert summary["compactions"] == 0 and summary["compaction_bytes"] == 0
    assert summary["repair_bytes"] == 0
    assert summary["append_failures"] == 0 and summary["compaction_failures"] == 0
    assert summary["calls_ever_observed"] == 5 and summary["events_ever_appended"] == 10
    # Nothing was evicted, so retained size equals the cumulative append volume and
    # both ratios are exactly 1.0 — the no-compaction baseline.
    assert summary["retained_journal_bytes"] == summary["append_bytes"]
    assert summary["rewrite_overhead_ratio"] == 1.0
    assert summary["cumulative_to_retained_ratio"] == 1.0


def test_call_cap_compaction_is_counted_once_per_rewrite_and_is_cumulative(repo_manager, monkeypatch):
    """A call-cap compaction is visible in the accounting, and counts survive eviction."""
    repo, manager, build_id = repo_manager
    monkeypatch.setattr(cbl, "LLM_TRACE_CALL_CAP", 4)
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    for index in range(10):
        _drive_call(manager, build_id, index)

    summary = counter.summary()
    # Eviction happened: retained size is below lifetime write volume, which is
    # exactly the gap the old retained-size-only measurement could not see.
    assert summary["compactions"] >= 1
    assert summary["compaction_bytes"] > 0
    assert summary["retained_journal_bytes"] < summary["total_journal_write_bytes"]
    assert summary["rewrite_overhead_ratio"] is not None and summary["rewrite_overhead_ratio"] > 1.0
    # Counts are cumulative for the build's lifetime, not reset by compaction.
    assert summary["appends"] == 20
    assert summary["events_ever_appended"] == 20
    assert summary["calls_ever_observed"] == 10
    assert summary["total_journal_write_bytes"] == (
        summary["append_bytes"] + summary["repair_bytes"] + summary["compaction_bytes"]
    )


def test_byte_cap_compaction_is_counted(repo_manager, monkeypatch):
    """A byte-cap compaction (large events, few calls) is counted like a call-cap one."""
    repo, manager, build_id = repo_manager
    monkeypatch.setattr(cbl, "LLM_TRACE_BYTE_CAP", 2048)
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    # ~600-byte events: the byte cap binds within a handful of calls, long before
    # any call cap could.
    for index in range(12):
        _drive_call(manager, build_id, index, prompt="x" * 400)

    summary = counter.summary()
    assert summary["compactions"] >= 1
    assert summary["compaction_bytes"] > 0
    assert summary["appends"] == 24
    assert summary["calls_ever_observed"] == 12


def test_repeated_compactions_accumulate_without_reset(repo_manager, monkeypatch):
    """Several compaction cycles in one build: every rewrite counted, nothing reset."""
    repo, manager, build_id = repo_manager
    monkeypatch.setattr(cbl, "LLM_TRACE_CALL_CAP", 4)
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    for index in range(20):
        _drive_call(manager, build_id, index)

    summary = counter.summary()
    # A compaction roughly every (cap - watermark) = 1 calls at this cap; 20 calls
    # must produce several rewrites, and the counter must never lose one.
    assert summary["compactions"] >= 3
    assert summary["compaction_bytes"] > 0
    assert summary["appends"] == 40
    assert summary["total_journal_write_bytes"] == (
        summary["append_bytes"] + summary["repair_bytes"] + summary["compaction_bytes"]
    )
    assert summary["retained_journal_bytes"] < summary["total_journal_write_bytes"]


def test_concurrent_appends_never_lose_instrumentation_updates(tmp_path):
    """Parallel writers on one repository: the counter's lock keeps every update."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "concurrent")
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    # Direct repository calls bypass the manager's lock on purpose: this pins the
    # counter's own thread safety, which production concurrency relies on.
    template = {"kind": "start", "call_id": "placeholder", "epoch": "epoch-x", "payload": "p" * 50}

    def append_one(index: int) -> None:
        event = dict(template, call_id=f"c{index}")
        repo.append_llm_trace_event(build_id, event)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(append_one, range(64)))

    summary = counter.summary()
    assert summary["appends"] == 64
    # Exact total: every event's serialized size is known from its own content.
    expected = sum(_writer_line_bytes(dict(template, call_id=f"c{index}")) for index in range(64))
    assert summary["append_bytes"] == expected
    assert summary["calls_ever_observed"] == 64


def test_empty_journal_reports_zero_denominators_as_null(tmp_path):
    """No appends and an empty journal: ratios are null, never a guessed zero."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "empty")
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)

    summary = counter.summary()
    assert summary["appends"] == 0 and summary["append_bytes"] == 0
    assert summary["compactions"] == 0 and summary["compaction_bytes"] == 0
    assert summary["total_journal_write_bytes"] == 0
    assert summary["retained_journal_bytes"] == 0
    assert summary["rewrite_overhead_ratio"] is None
    assert summary["cumulative_to_retained_ratio"] is None


def test_unicode_payloads_count_utf8_bytes_not_characters(tmp_path):
    """Multilingual events are counted in UTF-8 bytes with the writer's framing."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "unicode")
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    event = {
        "kind": "start",
        "call_id": "c1",
        "epoch": "epoch-x",
        "prompt": "中文 العربية Ὁμέρα 𝄞 𐍅   \x85",
    }
    repo.append_llm_trace_event(build_id, event)

    expected = _writer_line_bytes(event)
    summary = counter.summary()
    assert summary["append_bytes"] == expected
    # The serialized text is shorter in characters than in UTF-8 bytes for this
    # content: a character-counting bug would report the smaller number.
    serialized = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    assert expected == len(serialized.encode("utf-8")) + 1
    assert len(serialized) + 1 < expected


def test_torn_tail_repair_bytes_are_counted_separately(tmp_path):
    """A repair newline after a torn tail is its own metric, never an event append."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "recovery")
    c1_event = {"kind": "start", "call_id": "c1", "epoch": "e1"}
    repo.append_llm_trace_event(build_id, c1_event)
    torn = '{"epoch":"e1","call_id":"c2"'
    path = repo.llm_trace_journal_path(build_id)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(torn)  # torn tail, no newline

    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    event = {"kind": "start", "call_id": "c3", "epoch": "e1"}
    repo.append_llm_trace_event(build_id, event)

    summary = counter.summary()
    assert summary["appends"] == 1
    assert summary["append_bytes"] == _writer_line_bytes(event)
    assert summary["repair_bytes"] == 1
    assert summary["total_journal_write_bytes"] == _writer_line_bytes(event) + 1
    # Retained size also holds the bytes written before the counter was installed
    # (the intact c1 event and the torn tail itself); the counter accounts for
    # exactly what it wrote: the c3 event plus the repair newline.
    pre_counter = _writer_line_bytes(c1_event) + len(torn.encode("utf-8"))
    assert summary["retained_journal_bytes"] == pre_counter + summary["total_journal_write_bytes"]


def test_failed_writes_count_as_failures_not_successes(tmp_path):
    """A writer that raises is a failure, never a success: counts stay truthful."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "failures")
    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)

    # An unserializable event makes the real writer raise; the wrapper must not
    # count it and must let the exception propagate.
    with pytest.raises(TypeError):
        repo.append_llm_trace_event(build_id, {"kind": "start", "bad": object()})
    with pytest.raises(TypeError):
        repo.compact_llm_trace_journal(build_id, [{"kind": "start", "bad": object()}])

    summary = counter.summary()
    assert summary["appends"] == 0 and summary["append_bytes"] == 0
    assert summary["compactions"] == 0 and summary["compaction_bytes"] == 0
    assert summary["append_failures"] == 1
    assert summary["compaction_failures"] == 1


def test_two_builds_on_one_repo_keep_separate_counters(tmp_path):
    """Stacked counters on a shared repository (the repeat scenario) never mix volumes."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_a = _build(repo, "build-a")
    build_b = _build(repo, "build-b")
    counter_a = harness.JournalWriteCounter()
    counter_a.wrap_repo(repo, build_a)
    counter_b = harness.JournalWriteCounter()
    counter_b.wrap_repo(repo, build_b)  # stacked on top of counter_a's wrapper

    event_a = {"kind": "start", "call_id": "a1", "epoch": "e1", "payload": "a" * 30}
    event_b = {"kind": "start", "call_id": "b1", "epoch": "e1", "payload": "b" * 70}
    repo.append_llm_trace_event(build_a, event_a)
    repo.append_llm_trace_event(build_b, event_b)

    summary_a = counter_a.summary()
    summary_b = counter_b.summary()
    assert summary_a["appends"] == 1 and summary_a["append_bytes"] == _writer_line_bytes(event_a)
    assert summary_b["appends"] == 1 and summary_b["append_bytes"] == _writer_line_bytes(event_b)
    # Each counter's retained size describes its own build's journal.
    assert summary_a["retained_journal_bytes"] == repo.llm_trace_journal_path(build_a).stat().st_size
    assert summary_b["retained_journal_bytes"] == repo.llm_trace_journal_path(build_b).stat().st_size


def test_failure_attribution_is_per_build(tmp_path):
    """A failed write counts only against the counter for the build that failed it.

    The isolation stacked counters claim must cover failures, not just volumes: a
    failed append or compaction for build B is recorded by B's counter alone, while
    A's counter stays at zero even though its wrapper is in the call chain.
    """
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_a = _build(repo, "build-a")
    build_b = _build(repo, "build-b")
    counter_a = harness.JournalWriteCounter()
    counter_a.wrap_repo(repo, build_a)
    counter_b = harness.JournalWriteCounter()
    counter_b.wrap_repo(repo, build_b)  # stacked on top of counter_a's wrapper

    # A successful append to build A is counted by counter_a alone.
    repo.append_llm_trace_event(build_a, {"kind": "start", "call_id": "a1", "epoch": "e1"})
    # A failed append for build B (unserializable event): only counter_b records it.
    with pytest.raises(TypeError):
        repo.append_llm_trace_event(build_b, {"kind": "start", "bad": object()})
    # A failed compaction for build B: likewise only counter_b records it.
    with pytest.raises(TypeError):
        repo.compact_llm_trace_journal(build_b, [{"kind": "start", "bad": object()}])

    summary_a = counter_a.summary()
    summary_b = counter_b.summary()
    assert summary_a["appends"] == 1
    assert summary_a["append_failures"] == 0 and summary_a["compaction_failures"] == 0
    assert summary_b["appends"] == 0
    assert summary_b["append_failures"] == 1 and summary_b["compaction_failures"] == 1


def test_legacy_checkpoint_entries_are_not_counted_as_journal_writes(tmp_path):
    """Legacy trace data stays out of the journal write accounting when it is read."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "legacy")
    legacy_entry = {"call_id": "c0", "status": "complete", "prompt": "pre-change", "raw_response": "{}"}
    repo.save_checkpoint(build_id, "llm_trace", [legacy_entry])

    counter = harness.JournalWriteCounter()
    counter.wrap_repo(repo, build_id)
    event = {"kind": "start", "call_id": "c1", "epoch": "e1"}
    repo.append_llm_trace_event(build_id, event)

    summary = counter.summary()
    assert summary["appends"] == 1
    assert summary["append_bytes"] == _writer_line_bytes(event)
    # The legacy entry is reported by the retained-size summary, not the writer counts.
    trace = harness._trace_summary(repo, build_id)
    assert trace.get("legacy_entries") == 1
    assert trace["journal_events"] == 1


def test_trace_summary_describes_production_line_sizes(tmp_path):
    """The retained-size distribution uses the writer's exact serialization options."""
    repo = harness.cb.PdfCorpusRepository(tmp_path / "repo")
    build_id = _build(repo, "sizes")
    event = {"kind": "start", "call_id": "c1", "epoch": "e1", "nested": {"a": 1, "b": [2, 3]}}
    repo.append_llm_trace_event(build_id, event)

    trace = harness._trace_summary(repo, build_id)
    expected = _writer_line_bytes(event)
    assert trace["event_size_min"] == expected
    assert trace["event_size_max"] == expected
    # The old default-separator estimate would have been larger (spaces after ","
    # and ":"); the distribution must not overstate production lines.
    overstated = len(json.dumps(event, ensure_ascii=False).encode("utf-8")) + 1
    assert expected < overstated


def test_journal_benchmark_demonstrates_watermark_not_per_call_rewrites(tmp_path, monkeypatch):
    """The bounded benchmark: rewrites stay rare (watermark), never one per call."""
    monkeypatch.setattr(cbl, "LLM_TRACE_CALL_CAP", 100)
    result = harness.run_journal_benchmark(140, root=tmp_path)

    assert result["calls"] == 140
    assert result["appends"] == 280
    assert result["repair_bytes"] == 0  # a clean run produces no tail repairs
    assert result["compactions"] >= 1
    # The watermark guarantee: an order of magnitude fewer rewrites than calls. A
    # per-call rewrite implementation would report compactions == calls.
    assert result["compactions"] * 10 < result["calls"]
    assert result["calls_ever_observed"] == 140
    assert result["total_journal_write_bytes"] == result["append_bytes"] + result["compaction_bytes"]
    assert result["rewrite_overhead_ratio"] is not None and result["rewrite_overhead_ratio"] > 1.0
    assert result["retained_journal_bytes"] < result["total_journal_write_bytes"]


def test_phase_build_json_buckets_attribute_writes_to_stages(repo_manager):
    """Per-phase build.json buckets: markers carry cumulative counts; buckets derive cleanly.

    The write-amplification bound (plan §7 W1) is per phase: a phase's build.json
    writes should equal its synchronous-class events plus the telemetry flushes
    that fell due while it ran. This fixture drives the real manager write paths
    under the real counter and pins the marker/bucket arithmetic: buffered
    telemetry produces no marker and no write, a stage transition produces
    exactly one write and one marker carrying the count observed before it, and
    a mid-phase flush lands in the phase where it happened.
    """
    repo, manager, build_id = repo_manager
    # The manager's startup sweep marks the fixture's queued build "interrupted"
    # (crash recovery); put it back to a fresh non-terminal state so the
    # flush-path assertions below describe a live build.
    stored = repo.get_build(build_id)
    stored["status"] = "queued"
    stored["stage"] = "queued"
    repo.save_build(stored)
    # The periodic timer must not flush mid-test: the bound here is about which
    # caller actions produce writes, not about elapsed time.
    manager._telemetry_flush_interval = 10_000.0
    counter = harness.PersistenceCounter()
    transitions = counter.wrap_stage_tracking(manager)
    counter.install()
    try:
        # Bufferable telemetry only: buffered, no build.json write, no marker.
        manager._update(build_id, progress=0.1)
        manager._increment_metric(build_id, "calls")
        assert not counter.json_writes_by_label.get("build.json")
        # A real stage transition (queued -> structure): one write; its marker
        # carries the count observed before the write (zero so far).
        manager._update(build_id, stage="structure", progress=0.2)
        # Same phase continues: a buffered tick lands via an explicit flush.
        manager._update(build_id, progress=0.3)
        assert manager._flush_telemetry_buffer(build_id) is True
        # The next transition's marker carries the two writes above.
        manager._update(build_id, stage="segmenting")
    finally:
        counter.uninstall()
        manager._telemetry_timer_stop.set()

    total = len(counter.json_writes_by_label.get("build.json") or ())
    assert total == 3
    assert [t["build_json_writes_so_far"] for t in transitions] == [0, 2]
    buckets = harness._phase_build_json_buckets(transitions, total)
    assert buckets == [
        {"stage": "structure", "build_json_writes": 2},
        {"stage": "segmenting", "build_json_writes": 1},
    ]
    assert sum(b["build_json_writes"] for b in buckets) == total


def test_phase_bucket_derivation_covers_pre_transition_and_tail():
    """The derivation itself: a leading bucket, a tail bucket, and honest zero cases."""
    transitions = [
        {"stage": "a", "build_json_writes_so_far": 2},
        {"stage": "b", "build_json_writes_so_far": 5},
    ]
    buckets = harness._phase_build_json_buckets(transitions, 7)
    assert buckets == [
        {"stage": None, "build_json_writes": 2},  # writes before the first marker
        {"stage": "a", "build_json_writes": 3},  # between markers a and b
        {"stage": "b", "build_json_writes": 2},  # after the last marker, to the end
    ]
    assert sum(b["build_json_writes"] for b in buckets) == 7
    # No transitions: every write is one unattributed bucket; zero writes, no buckets.
    assert harness._phase_build_json_buckets([], 4) == [{"stage": None, "build_json_writes": 4}]
    assert harness._phase_build_json_buckets([], 0) == []
