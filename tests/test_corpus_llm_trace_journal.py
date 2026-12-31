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

"""Corpus Builder LLM trace journal (plan increment I1, W3): append-only `.jsonl` storage.

Why: the trace used to be a whole-array checkpoint rewritten twice per provider attempt
(start and finish each loaded, modified, and saved the full list). A book-scale build
rewrote a kilobyte-to-megabyte diagnostic array hundreds of times for no scholarly
reason. The journal appends one line per event and joins start+completion at read time.

How: drives the manager's trace methods directly on a temp repository and inspects the
journal file; unit-tests the compaction selector for cap/watermark/epoch behavior.
Note: installs the same `app.rag` stub as test_corpus_build_resilience.py so these tests
need no vector-store dependencies.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

# Isolate Corpus Builder tests from optional vector-store dependencies, mirroring
# test_corpus_build_resilience.py: attributes the stub omits fall through to the real
# app.rag so other imports in the same worker keep working.
rag_stub = types.ModuleType("app.rag")
rag_stub._extract_json = lambda value: json.loads(value)
rag_stub._citation_strings = lambda record: (
    f"({record.get('document_author') or 'Unknown'}, {record.get('year') or 'n.d.'}: {record.get('page_start') or '?'})",
    f"{record.get('document_author') or 'Unknown'}. {record.get('work') or 'Untitled'}."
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

from app.corpus import corpus_build_lifecycle as cbl
from app.corpus import corpus_builder as cb
from app.structured_completion import complete_structured_json


def _manager(tmp_path: Path) -> cb.PdfCorpusBuildManager:
    return cb.PdfCorpusBuildManager(cb.PdfCorpusRepository(tmp_path / "repo"), max_workers=1)


def _build(repo: cb.PdfCorpusRepository) -> dict:
    return repo.create_build({
        "asset_id": "pdf-test",
        "source_sha256": "abc",
        "source_filename": "test.pdf",
        "source_page_count": 3,
        "source_block_count": 30,
        "schema_version": cb.SCHEMA_VERSION,
        "profile_id": cb.PROFILE_VERSION,
        "profile_version": 2,
        "provider": "ollama",
        "model": "test",
        "request": {},
        "warnings": [],
    })


def _start(manager: cb.PdfCorpusBuildManager, build_id: str, call_id: str, *, prompt: str = "p") -> None:
    manager._llm_trace_start(
        build_id,
        call_id=call_id,
        schema_name="trace_schema",
        role="segmentation",
        attempt=1,
        provider="ollama",
        model="test",
        prompt=prompt,
        response_schema={"type": "object"},
        generation={},
        max_tokens=100,
    )


def _finish(manager: cb.PdfCorpusBuildManager, build_id: str, call_id: str, **kwargs) -> None:
    manager._llm_trace_finish(build_id, call_id, **kwargs)


def test_journal_appends_one_line_per_event_and_joins_at_read(tmp_path: Path):
    """One start append + one completion append per call; the reader joins them into the legacy shape."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]

    _start(manager, build_id, f"{build_id}:1", prompt="rendered prompt text")
    # Mid-call: the running call is visible without a completion event.
    running = manager.llm_trace(build_id)
    assert running["total"] == 1
    assert running["items"][0]["status"] == "running"
    assert running["items"][0]["prompt"] == "rendered prompt text"

    _finish(manager, build_id, f"{build_id}:1", raw_response='{"boundaries": []}', validated_response={"boundaries": []})
    trace = manager.llm_trace(build_id)
    assert trace["total"] == 1
    entry = trace["items"][0]
    assert entry["status"] == "complete"
    assert entry["schema_name"] == "trace_schema"
    assert entry["provider"] == "ollama"
    assert entry["model"] == "test"
    assert entry["raw_response"] == '{"boundaries": []}'
    assert entry["validated_response"] == {"boundaries": []}
    assert entry["error"] is None
    # The journal holds exactly two one-line events; nothing else was written.
    lines = repo.llm_trace_journal_path(build_id).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    kinds = [json.loads(line)["kind"] for line in lines]
    assert kinds == ["start", "complete"]
    # No legacy whole-array checkpoint was created.
    assert not repo.build_checkpoint_path(build_id, "llm_trace").exists()


def test_append_is_o_1_and_never_rewrites_or_checkpoints(tmp_path: Path, monkeypatch):
    """The write-amplification regression test: appends grow the file by their own size only.

    No event may trigger a whole-file rewrite (compaction) or fall back to the legacy
    checkpoint mechanism while the journal is under its caps.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]

    compact_calls: list[list] = []
    checkpoint_calls: list[tuple] = []
    monkeypatch.setattr(repo, "compact_llm_trace_journal", lambda build_id_, keep: compact_calls.append(keep))
    monkeypatch.setattr(repo, "save_checkpoint", lambda *args, **kwargs: checkpoint_calls.append((args, kwargs)))

    # Capture each append's own byte count so the growth assertion can be exact.
    appended_bytes: list[int] = []
    original_append = repo.append_llm_trace_event

    def counting_append(build_id_: str, event: dict) -> int:
        count = original_append(build_id_, event)
        appended_bytes.append(count)
        return count

    monkeypatch.setattr(repo, "append_llm_trace_event", counting_append)

    path = repo.llm_trace_journal_path(build_id)
    for index in range(1, 11):
        before = path.stat().st_size if path.exists() else 0
        _start(manager, build_id, f"{build_id}:{index}", prompt=f"prompt {index}")
        size_after_start = path.stat().st_size
        # The file grew by exactly the appended line's byte count — no rewrite.
        assert size_after_start == before + appended_bytes[-1]
        _finish(manager, build_id, f"{build_id}:{index}", raw_response=f"{{'n': {index}}}")
        assert path.stat().st_size == size_after_start + appended_bytes[-1]

    assert compact_calls == [], "appends under the caps must never rewrite the journal"
    assert checkpoint_calls == [], "appends must never fall back to the legacy checkpoint"
    trace = manager.llm_trace(build_id)
    assert trace["total"] == 10


def test_failed_call_records_error_status(tmp_path: Path):
    """A call that ends in an error stays visibly failed; the error text survives the join."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    _finish(manager, build_id, f"{build_id}:1", raw_response="truncated {", error="JSONDecodeError: expected key")
    entry = manager.llm_trace(build_id)["items"][0]
    assert entry["status"] == "failed"
    assert entry["error"] == "JSONDecodeError: expected key"
    assert entry["raw_response"] == "truncated {"


def test_legacy_json_checkpoint_stays_readable_alongside_journal(tmp_path: Path):
    """Dual-read: a build that straddles the change shows legacy entries first, then journal calls."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    legacy_entry = {
        "call_id": f"{build_id}:0",
        "schema_name": "legacy_schema",
        "status": "complete",
        "prompt": "pre-change prompt",
        "raw_response": "{}",
    }
    repo.save_checkpoint(build_id, "llm_trace", [legacy_entry])
    _start(manager, build_id, f"{build_id}:1")
    _finish(manager, build_id, f"{build_id}:1", raw_response="{}")

    trace = manager.llm_trace(build_id)
    assert trace["total"] == 2
    assert trace["items"][0]["schema_name"] == "legacy_schema"
    assert trace["items"][1]["schema_name"] == "trace_schema"
    # The legacy checkpoint is left exactly as written (readable, never migrated in place).
    assert repo.load_checkpoint(build_id, "llm_trace") == [legacy_entry]


def test_incomplete_start_reads_running_for_current_epoch_and_interrupted_for_dead_epoch(tmp_path: Path):
    """A start without a completion is 'running' only while its epoch is this process."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    # Simulate a start appended by a process that is no longer running.
    repo.append_llm_trace_event(build_id, {
        "epoch": "dead-epoch-0000",
        "call_id": f"{build_id}:0",
        "kind": "start",
        "schema_name": "trace_schema",
        "prompt": "older process",
        "started_at": "2026-01-01T00:00:00Z",
    })
    items = manager.llm_trace(build_id)["items"]
    by_call = {item["call_id"]: item for item in items}
    assert by_call[f"{build_id}:1"]["status"] == "running"
    assert by_call[f"{build_id}:0"]["status"] == "interrupted"


def test_torn_final_line_is_ignored(tmp_path: Path):
    """A crash mid-append can leave a partial final line; the reader skips it, the intact tail joins."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    _finish(manager, build_id, f"{build_id}:1", raw_response="{}")
    _start(manager, build_id, f"{build_id}:2")
    # Append a torn line (no trailing newline, truncated JSON) as a crash would leave it.
    with repo.llm_trace_journal_path(build_id).open("a", encoding="utf-8") as handle:
        handle.write('{"epoch":"x","call_id":"' )
    trace = manager.llm_trace(build_id)
    assert trace["total"] == 2
    statuses = [item["status"] for item in trace["items"]]
    assert statuses == ["complete", "running"]


def test_call_cap_compacts_to_watermark_and_stays_rare(tmp_path: Path, monkeypatch):
    """Over the call cap, compaction evicts to the watermark; the gap keeps rewrites rare.

    Regression shape: after one compaction the trigger counter must reflect the retained
    journal, not the pre-compaction count — otherwise every following append rewrites the
    whole file (one rewrite per event), the exact amplification the journal removes.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    cap = 8
    watermark = max(1, int(cap * cbl.LLM_TRACE_KEEP_WATERMARK_FRACTION))
    monkeypatch.setattr(cbl, "LLM_TRACE_CALL_CAP", cap)

    compactions: list[int] = []
    original_compact = repo.compact_llm_trace_journal
    monkeypatch.setattr(
        repo,
        "compact_llm_trace_journal",
        lambda build_id_, keep: (compactions.append(len(keep)), original_compact(build_id_, keep)),
    )

    # Complete `cap + 1` calls. The (cap+1)-th start binds the cap and compacts.
    for index in range(1, cap + 2):
        _start(manager, build_id, f"{build_id}:{index}")
        if index <= cap:
            _finish(manager, build_id, f"{build_id}:{index}", raw_response="{}")
    assert len(compactions) == 1
    # One compaction evicts to the watermark; the in-flight (cap+1)-th start survives.
    # A completed call is two events (start + completion), so the keep list holds
    # `watermark` pairs plus the one running start.
    assert compactions[0] == 2 * watermark + 1
    trace = manager.llm_trace(build_id)
    assert trace["total"] == watermark + 1
    statuses = [item["status"] for item in trace["items"]]
    assert statuses.count("running") == 1
    assert statuses[-1] == "running"
    # The oldest completed pair is gone; the newest are kept.
    call_ids = [item["call_id"] for item in trace["items"]]
    assert call_ids == [f"{build_id}:{index}" for index in range(cap + 2 - (watermark + 1), cap + 2)]

    # Three more appends after the compaction must not rewrite again: the watermark gap
    # absorbs them (counter reset to retained starts).
    _finish(manager, build_id, f"{build_id}:{cap + 1}", raw_response="{}")
    _start(manager, build_id, f"{build_id}:{cap + 2}")
    _finish(manager, build_id, f"{build_id}:{cap + 2}", raw_response="{}")
    assert len(compactions) == 1, "appends within the watermark gap must not trigger compaction"


def test_running_calls_are_never_evicted_by_byte_cap(tmp_path: Path):
    """Unit: the byte watermark evicts oldest completed calls but never an in-flight start."""
    current = cbl.PROCESS_EPOCH

    def pair(index: int, payload_size: int) -> list[dict]:
        start = {"kind": "start", "epoch": current, "call_id": f"b:{index}", "prompt": "x" * payload_size}
        completion = {"kind": "complete", "epoch": current, "call_id": f"b:{index}", "raw_response": "y"}
        return [start, completion]

    def size(events: list[dict]) -> int:
        return sum(len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) for event in events)

    completed_events: list[dict] = []
    for index in range(1, 6):
        completed_events.extend(pair(index, 500))
    # One large in-flight start from the current epoch.
    running_start = {"kind": "start", "epoch": current, "call_id": "b:99", "prompt": "x" * 400}
    events = completed_events + [running_start]

    pair_size = size(pair(1, 500))
    # Watermark fits exactly two completed pairs plus a margin; the call watermark is
    # generous so the byte condition is what binds eviction.
    keep = cbl._select_trace_events_to_keep(
        events,
        current_epoch=current,
        keep_call_watermark=10,
        keep_byte_watermark=size([running_start]) + 2 * pair_size + 10,
    )
    kinds = [(event["kind"], event["call_id"]) for event in keep]
    assert ("start", "b:99") in kinds, "in-flight start must survive compaction"
    assert sum(1 for kind, _ in kinds if kind == "start") == 3, "two completed + one in-flight"
    kept_call_ids = {call_id for _, call_id in kinds}
    assert kept_call_ids == {"b:4", "b:5", "b:99"}, "oldest completed pairs evicted first"
    # Kept events stay in original append order.
    order = [event["call_id"] for event in keep]
    assert order == sorted(order, key=lambda call_id: int(call_id.split(":")[1]))


def test_dead_epoch_incomplete_starts_are_dropped_by_compaction(tmp_path: Path):
    """Unit: incomplete starts from dead processes are expendable; they read 'interrupted' only until compaction."""
    events = [
        {"kind": "start", "epoch": "dead", "call_id": "b:1", "prompt": "x"},
        {"kind": "start", "epoch": cbl.PROCESS_EPOCH, "call_id": "b:2", "prompt": "x"},
        {"kind": "start", "epoch": cbl.PROCESS_EPOCH, "call_id": "b:3", "prompt": "x"},
        {"kind": "complete", "epoch": cbl.PROCESS_EPOCH, "call_id": "b:3", "raw_response": "{}"},
    ]
    keep = cbl._select_trace_events_to_keep(
        events,
        current_epoch=cbl.PROCESS_EPOCH,
        keep_call_watermark=10,
        keep_byte_watermark=10**6,
    )
    kept = [(event["kind"], event["call_id"]) for event in keep]
    assert ("start", "b:1") not in kept
    assert ("start", "b:2") in kept
    assert kept == [("start", "b:2"), ("start", "b:3"), ("complete", "b:3")]


def test_byte_cap_eviction_respects_watermark(tmp_path: Path):
    """Unit: the byte watermark (not the byte cap) is the eviction target."""
    current = cbl.PROCESS_EPOCH

    def pair(index: int) -> list[dict]:
        return [
            {"kind": "start", "epoch": current, "call_id": f"b:{index}", "prompt": "x" * 900},
            {"kind": "complete", "epoch": current, "call_id": f"b:{index}", "raw_response": "y"},
        ]

    def size(events: list[dict]) -> int:
        return sum(len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) for event in events)

    events: list[dict] = []
    for index in range(1, 5):
        events.extend(pair(index))
    # Watermark fits exactly two pairs plus a margin; a generous call watermark makes
    # the byte condition the only binding one.
    keep = cbl._select_trace_events_to_keep(
        events,
        current_epoch=current,
        keep_call_watermark=10,
        keep_byte_watermark=2 * size(pair(1)) + 10,
    )
    kept_call_ids = {event["call_id"] for event in keep}
    assert kept_call_ids == {"b:3", "b:4"}, "eviction targets the watermark, not the cap"


def test_trace_for_missing_build_raises_without_creating_orphans(tmp_path: Path):
    """Legacy parity: tracing a build that no longer exists fails loudly; no orphan journal directory."""
    manager = _manager(tmp_path)
    repo = manager.repo
    missing = "build-ffffffff"
    with pytest.raises(KeyError):
        _start(manager, missing, f"{missing}:1")
    with pytest.raises(KeyError):
        _finish(manager, missing, f"{missing}:1")
    assert not (repo.root / "builds" / missing).exists()


def test_reset_in_memory_state_clears_trace_counters(tmp_path: Path):
    """After the corpus tree is deleted, per-build journal counters must not survive."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    assert manager._llm_trace_stats
    manager.reset_in_memory_state()
    assert manager._llm_trace_stats == {}


def test_invalidate_corpus_write_state_clears_trace_counters(tmp_path: Path):
    """The restore path must drop trace counters the way the nuke path does.

    An administrative restore replaces the corpus tree — journal files included —
    under the live manager, then calls invalidate_corpus_write_state. The per-build
    counters describe the pre-restore journal; if they survive, the caps bind
    against a file that no longer exists (the byte cap can silently under-fire).
    Clearing them only forces a reseed from disk on the next append.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    assert manager._llm_trace_stats[build_id]["events"] == 1

    # Simulate a restore: the journal file is replaced with different content.
    journal_path = repo.llm_trace_journal_path(build_id)
    journal_path.write_text("", encoding="utf-8")
    for index in range(1, 4):
        repo.append_llm_trace_event(build_id, {
            "epoch": "other-epoch", "call_id": f"{build_id}:{index}", "kind": "start",
        })

    manager.invalidate_corpus_write_state()
    assert manager._llm_trace_stats == {}

    # The next append reseeds from the restored file, not from stale counters.
    _start(manager, build_id, f"{build_id}:99")
    stats = manager._llm_trace_stats[build_id]
    # The seed read happens after the append, so it counts the restored events
    # plus the new start — not the stale pre-restore count plus one.
    assert stats["events"] == 4
    assert stats["starts"] == 4


def test_cancelled_attempt_paired_and_evictable(tmp_path: Path, monkeypatch):
    """A cancelled attempt leaves a paired failed completion, never an orphan start.

    Cancellation re-raises InterruptedError out of the shared completion loop. If
    that re-raise skipped the attempt's finish callback, the journal would hold a
    start with no completion: it reads "running" forever within the process
    lifetime, compaction can never evict it (in-flight starts of the current epoch
    are protected), and enough of them would pin the counters over the cap — the
    per-append read/rewrite amplification the journal exists to remove. This test
    drives the same start/finish wiring the corpus manager uses: one cancelled
    attempt followed by completed calls under a small cap. The cancelled call must
    read as failed, and compaction must evict it like any completed call.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    monkeypatch.setattr(cbl, "LLM_TRACE_CALL_CAP", 8)
    watermark = max(1, int(8 * cbl.LLM_TRACE_KEEP_WATERMARK_FRACTION))

    call_sequence = iter(range(1, 12))  # 11 call ids: 1 cancelled + 10 successful
    response_sequence = iter(range(2, 12))  # responses for the 10 successful attempts
    call_ids = {}

    def on_attempt_start(context) -> None:
        call_id = f"{build_id}:{next(call_sequence)}"
        call_ids[context] = call_id
        _start(manager, build_id, call_id)

    def on_attempt_finish(outcome) -> None:
        # Mirrors the corpus manager's attempt_finished wiring.
        call_id = call_ids.pop(outcome.context)
        if outcome.error is not None:
            _finish(
                manager,
                build_id,
                call_id,
                raw_response=outcome.raw_response,
                error=f"{type(outcome.error).__name__}: {outcome.error}",
            )
        else:
            _finish(
                manager,
                build_id,
                call_id,
                raw_response=outcome.raw_response,
                validated_response=outcome.value,
            )

    def cancelled_request(context):
        raise InterruptedError("cancelled by operator")

    with pytest.raises(InterruptedError):
        complete_structured_json(
            cancelled_request,
            prompt="Return JSON.",
            attempts=3,
            on_attempt_start=on_attempt_start,
            on_attempt_finish=on_attempt_finish,
            sleep_fn=lambda _: None,
        )

    # The cancelled call is paired immediately: two events, reads as failed, and
    # the error text survives the join. Nothing reads as running.
    cancelled_call_id = f"{build_id}:1"
    lines = repo.llm_trace_journal_path(build_id).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    entry = manager.llm_trace(build_id)["items"][0]
    assert entry["call_id"] == cancelled_call_id
    assert entry["status"] == "failed"
    assert entry["error"] == "InterruptedError: cancelled by operator"
    assert entry["raw_response"] == ""

    # Ten more completed calls (one per provider task) drive the journal over the
    # cap twice. Each call succeeds on its first attempt.
    for _ in range(10):
        complete_structured_json(
            lambda context: json.dumps({"answer": next(response_sequence)}),
            prompt="Return JSON.",
            attempts=1,
            on_attempt_start=on_attempt_start,
            on_attempt_finish=on_attempt_finish,
            sleep_fn=lambda _: None,
        )

    trace = manager.llm_trace(build_id)
    call_ids_in_trace = {item["call_id"] for item in trace["items"]}
    # The cancelled call was evicted like any completed call — orphan protection
    # no longer applies to it because it has a completion event.
    assert cancelled_call_id not in call_ids_in_trace
    # No entry reads as running: every started attempt has a completion.
    assert all(item["status"] != "running" for item in trace["items"])
    # The retained journal holds the newest `watermark` completed calls plus the
    # one that was in flight at the last compaction; the pre-fix orphan would
    # still be here forever.
    assert trace["total"] == watermark + 1
    assert sorted(call_ids_in_trace) == sorted(f"{build_id}:{index}" for index in range(5, 12))


def test_torn_tail_is_repaired_before_the_next_append(tmp_path: Path):
    """A crash can leave a partial final line; the next append must not merge into it.

    The writer appends one JSON line per event. If a process dies mid-append the
    file ends with a partial line and no terminating newline; the next append
    (serialized under the same manager lock) first terminates the damaged tail,
    so the first valid event written after recovery is never consumed by the
    malformed physical line. All previously intact events survive.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    _finish(manager, build_id, f"{build_id}:1", raw_response="{}")
    # Simulate a process death mid-append: partial JSON, no trailing newline.
    with repo.llm_trace_journal_path(build_id).open("a", encoding="utf-8") as handle:
        handle.write('{"epoch":"x","call_id":"')

    # The next append (as after a restart) must land as its own intact event.
    _start(manager, build_id, f"{build_id}:2")
    _finish(manager, build_id, f"{build_id}:2", raw_response="{}")

    trace = manager.llm_trace(build_id)
    statuses = {item["call_id"]: item["status"] for item in trace["items"]}
    # Call 1 (intact before the crash) and call 2 (written after recovery) both
    # survive; the torn tail is skipped without consuming call 2's events.
    assert statuses == {f"{build_id}:1": "complete", f"{build_id}:2": "complete"}


def test_valid_unterminated_final_event_survives_recovery(tmp_path: Path):
    """A complete event that merely lacks its newline is preserved by the repair.

    The damaged tail may be a fully serialized event whose terminating newline
    was lost; terminating it on the next append keeps the event (it was valid
    JSON). A genuinely truncated tail stays malformed and is skipped as before.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    _finish(manager, build_id, f"{build_id}:1", raw_response="{}")
    # Lose only the terminating newline of the last (valid) event.
    path = repo.llm_trace_journal_path(build_id)
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")

    _start(manager, build_id, f"{build_id}:2")

    trace = manager.llm_trace(build_id)
    statuses = {item["call_id"]: item["status"] for item in trace["items"]}
    # Call 1 survived its lost newline (repaired into a complete event), and
    # call 2 landed intact.
    assert statuses == {f"{build_id}:1": "complete", f"{build_id}:2": "running"}


def test_truncated_multibyte_tail_is_safe_to_repair(tmp_path: Path):
    """A tail truncated mid-UTF-8 sequence does not break the next append."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    path = repo.llm_trace_journal_path(build_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A crash mid-write of a three-byte UTF-8 character, with no trailing newline.
    path.write_bytes(b'{"epoch":"dead","call_id":"x","kind":"start","prompt":"\xe4\xb8')

    _start(manager, build_id, f"{build_id}:1")

    trace = manager.llm_trace(build_id)
    # The damaged tail is skipped (invalid UTF-8 becomes replacement characters
    # and the JSON is malformed); the new event is intact.
    assert [item["call_id"] for item in trace["items"]] == [f"{build_id}:1"]
    assert trace["items"][0]["status"] == "running"


def test_first_append_to_missing_or_empty_journal_needs_no_repair(tmp_path: Path):
    """A nonexistent or empty journal appends cleanly; the repair is tail-only."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    path = repo.llm_trace_journal_path(build_id)
    assert not path.exists()
    repo.append_llm_trace_event(build_id, {"kind": "start", "call_id": "c1", "epoch": "e1"})
    assert len(path.read_text(encoding="utf-8").split("\n")) == 2  # one event + trailing empty

    path.write_text("", encoding="utf-8")
    repo.append_llm_trace_event(build_id, {"kind": "start", "call_id": "c2", "epoch": "e1"})
    assert [event["call_id"] for event in repo.read_llm_trace_journal(build_id)] == ["c2"]


def test_repeated_recovery_and_compaction_keep_framing_and_counters(tmp_path: Path, monkeypatch):
    """Recovery stays idempotent, counters stay truthful, and compaction cleans up.

    A restart reseeds the counters from disk (the in-memory counters never saw
    the dead process's torn bytes); after the repair append they describe the
    file exactly, a second append needs no repair, and a compaction over the
    recovered journal leaves clean framing with the intact events preserved.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    _finish(manager, build_id, f"{build_id}:1", raw_response="{}")
    path = repo.llm_trace_journal_path(build_id)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"epoch":"x","call_id":"')  # torn tail, no newline

    # A restart: fresh process, counters reseed from disk on the next append.
    manager._llm_trace_stats.pop(build_id, None)
    _start(manager, build_id, f"{build_id}:2")
    # The repair byte is counted: the counters describe the file exactly.
    assert manager._llm_trace_stats[build_id]["bytes"] == path.stat().st_size
    assert manager._llm_trace_stats[build_id]["events"] == 3  # call 1 pair + call 2 start

    # The second post-recovery append needs no repair (the tail now ends with LF).
    _finish(manager, build_id, f"{build_id}:2", raw_response="{}")
    assert manager._llm_trace_stats[build_id]["bytes"] == path.stat().st_size

    # Compaction over the recovered journal (cap binds) rewrites the file. The
    # torn fragment was never a parseable event — the reader skips it under any
    # framing — so asserting its bytes are gone is what distinguishes "compaction
    # ran and serialized only the selected events" from "compaction never rewrote
    # anything" (which would leave the fragment on disk). Without this assertion
    # the test cannot tell a real cleanup from no cleanup at all.
    monkeypatch.setattr(cbl, "LLM_TRACE_CALL_CAP", 2)
    _start(manager, build_id, f"{build_id}:3")
    raw = path.read_bytes()
    assert b'{"epoch":"x","call_id":"' not in raw  # the rewrite dropped the torn tail
    assert raw.endswith(b"\n")  # clean framing
    call_ids = {event["call_id"] for event in repo.read_llm_trace_journal(build_id)}
    # Intact events survive: the in-flight call is never evicted, and the newest
    # completed call is kept down to the watermark (cap 2 → watermark 1).
    assert f"{build_id}:3" in call_ids
    assert f"{build_id}:2" in call_ids


@pytest.mark.parametrize("character", ["\u2028", "\u2029", "\u0085"])
def test_unicode_line_separators_survive_the_jsonl_round_trip(tmp_path: Path, character: str):
    """ensure_ascii=False emits U+2028/U+2029/U+0085 literally inside JSON strings.

    Python's str.splitlines() treats those characters as line boundaries, which
    would split one physical JSONL line into pieces and discard the event. The
    reader must split only on the actual framing delimiter (LF); DerridAI
    processes multilingual material, so these characters are realistic content.
    """
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    prompt = f"before{character}after"
    _start(manager, build_id, f"{build_id}:1", prompt=prompt)
    _finish(manager, build_id, f"{build_id}:1", raw_response=f'{{"text": "r{character}s"}}')

    events = repo.read_llm_trace_journal(build_id)
    assert len(events) == 2  # both events intact — not split by the embedded separator
    assert events[0]["prompt"] == prompt
    assert events[1]["raw_response"] == f'{{"text": "r{character}s"}}'
    entry = manager.llm_trace(build_id)["items"][0]
    assert entry["prompt"] == prompt  # the join preserves the content exactly


def test_escaped_controls_and_multilingual_content_round_trip(tmp_path: Path):
    """json.dumps escapes LF/CR/tab inside strings; multilingual text is verbatim."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    payload = 'line1\nline2\r\n\t"quoted" 中文 العربية Ὁμέρα 𝄞 𐍅'
    _start(manager, build_id, f"{build_id}:1", prompt=payload)
    _finish(manager, build_id, f"{build_id}:1", raw_response=payload)
    events = repo.read_llm_trace_journal(build_id)
    assert [event["prompt"] for event in events if event["kind"] == "start"] == [payload]
    assert [event["raw_response"] for event in events if event["kind"] != "start"] == [payload]


def test_error_and_validated_content_survive_the_round_trip(tmp_path: Path):
    """Raw, validated, and error fields keep separator characters exactly."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    _start(manager, build_id, f"{build_id}:1")
    _finish(
        manager,
        build_id,
        f"{build_id}:1",
        raw_response='{"a": "\u2028"}',
        validated_response={"note": "v\u2029alue"},
        error="failed\u0085badly",
    )
    entry = manager.llm_trace(build_id)["items"][0]
    assert entry["status"] == "failed"
    assert entry["raw_response"] == '{"a": "\u2028"}'
    assert entry["validated_response"] == {"note": "v\u2029alue"}
    assert entry["error"] == "failed\u0085badly"


def test_compaction_preserves_unicode_content(tmp_path: Path, monkeypatch):
    """A compaction rewrite keeps the Unicode content of retained events exactly."""
    manager = _manager(tmp_path)
    repo = manager.repo
    build = _build(repo)
    build_id = build["build_id"]
    monkeypatch.setattr(cbl, "LLM_TRACE_CALL_CAP", 2)
    for index in range(1, 4):
        _start(manager, build_id, f"{build_id}:{index}", prompt=f"prompt \u2028 {index}")
        _finish(manager, build_id, f"{build_id}:{index}", raw_response=f"res\u2029{index}")
    events = repo.read_llm_trace_journal(build_id)
    starts = [event for event in events if event["kind"] == "start"]
    assert starts, "compaction kept the newest calls"
    assert all("\u2028" in event["prompt"] for event in starts)
    assert all("\u2029" in event["raw_response"] for event in events if event["kind"] != "start")
