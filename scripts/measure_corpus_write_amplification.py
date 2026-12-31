#!/usr/bin/env python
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

"""Baseline the Corpus Builder's write-amplification paths with an instrumented stub provider.

Why: the stage-cache and write-amplification plan (docs/CORPUS_BUILDER_CACHE_AND_WRITE_AMPLIFICATION_PLAN.md,
increment I0) requires reproducible persistence baselines before any improvement is claimed: how
often build.json, the boundary checkpoint, the LLM trace, and the record store are rewritten per
phase, how many bytes each path serializes against what it finally contributes, and how much
provider work a repeated build repeats today. No speedup or amplification claim is legitimate
without these numbers (plan §14).

How: runs real manager/repository code against synthetic blocks in a temporary corpus root, with
`chat_complete` replaced by an instrumented stub that answers every structured schema the build
uses, counts calls, and measures prompt/response volume. Persistence is measured by wrapping the
repository's JSON writer (every build.json / checkpoint / records.jsonl write is captured with its
serialized size), the record-store methods, and the manager's stage transitions. No real inference,
no network, no production stores. DI analysis is stubbed with a structurally representative
payload; the DI size figures are a synthetic structural estimate, not a real-model measurement.

Usage (from the repository root, with the project virtualenv active):

    .venv/bin/python scripts/measure_corpus_write_amplification.py \
        --blocks 300 --output .local/i0-baseline-300.json

Scenarios: fresh (one full build), repeat (a second build on the same asset in the same root —
today nothing is reused across builds, so the second build's numbers are the work a cross-build
cache would avoid), autonomous (settlement path), faulty (the first K boundary batches fail —
measures the failure path and today's reuse of failed decisions).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# The corpus modules must not touch the production configuration defaults (which point at
# /data). Set isolated roots before any app import, the same discipline the metadata benchmark
# script uses.
_ENV_ROOT = Path(tempfile.mkdtemp(prefix="derridai-write-amplification-"))
os.environ.update(
    {
        "AUTH_DB_PATH": str(_ENV_ROOT / "auth.sqlite3"),
        "SYSTEM_DB_PATH": str(_ENV_ROOT / "system.sqlite3"),
        "CHROMA_DATA_ROOT": str(_ENV_ROOT),
        "CHROMA_PATH": str(_ENV_ROOT / "chroma"),
        # The default Chroma and Ollama URLs are Docker hostnames (`chroma`,
        # `host.docker.internal`), which do not resolve outside a container network. Port 9
        # (discard) on loopback fails fast with no DNS lookup and no external traffic;
        # Chroma- and embedding-dependent steps degrade to "unavailable" exactly as they
        # would if the services were down, and the measurement makes no network calls.
        "CHROMA_BASE_URL": "http://127.0.0.1:9",
        "OLLAMA_BASE_URL": "http://127.0.0.1:9",
        "RAG_MODEL_CACHE": str(_ENV_ROOT / "models"),
    }
)


def _install_rag_stub() -> None:
    """Keep optional vector-store imports out of a persistence measurement.

    Mirrors tests/test_corpus_build_resilience.py: attributes the stub omits fall through to the
    real module, so nothing else in the process loses access to it.
    """
    import types

    rag_stub = types.ModuleType("app.rag")
    rag_stub._extract_json = lambda value: json.loads(value)
    rag_stub._citation_strings = lambda record: (
        f"({record.get('document_author') or 'Unknown'}, {record.get('year') or 'n.d.'}: {record.get('page_start') or '?'})",
        f"{record.get('document_author') or 'Unknown'}. {record.get('work') or 'Untitled'}."
    )
    rag_stub.chat_complete = lambda **kwargs: "{}"
    rag_stub.run_rag_pipeline = lambda *args, **kwargs: {}
    sys.modules.setdefault("app.rag", rag_stub)


_install_rag_stub()
sys.path.insert(0, str(ROOT / "api"))

from app.corpus import corpus_build_manager as cbm  # noqa: E402
from app.corpus import corpus_builder as cb  # noqa: E402
from app.corpus import corpus_repository as cr  # noqa: E402

ASSET_ID = "synthetic-book"
ASSET_FILENAME = "synthetic-book.pdf"


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except Exception:
        return "unknown"


def _working_tree_state() -> dict[str, Any]:
    """Record whether the measured code differs from HEAD.

    A commit hash alone does not identify the measured code when the tree is dirty
    (increments under measurement land uncommitted). The porcelain digest makes it
    possible to tell a reproducible clean-tree measurement from a dirty-tree one.
    """
    try:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except Exception:
        return {"state": "unknown", "entries": None, "porcelain_sha256_12": None}
    lines = [line for line in status.splitlines() if line.strip()]
    return {
        "state": "dirty" if lines else "clean",
        "entries": len(lines),
        "porcelain_sha256_12": hashlib.sha256(status.encode("utf-8")).hexdigest()[:12] if lines else None,
    }


def _blocks(count: int, chars_per_block: int = 220) -> list[dict[str, Any]]:
    """Deterministic synthetic paragraph blocks, ten per page.

    The filler varies clause identity across the book so size-based record construction produces
    a realistic distribution rather than one record per block or one giant record.
    """
    blocks: list[dict[str, Any]] = []
    for i in range(count):
        repeat = max(1, chars_per_block // 75)
        text = " ".join(
            f"Paragraph {i} develops the argument with clause {(j % 7) + 1} of the continuous analysis."
            for j in range(repeat)
        )[:chars_per_block]
        blocks.append(
            {
                "block_id": f"p{i // 10:03d}-b{i % 10:03d}",
                "page": 1 + i // 10,
                "printed_page_label": str(1 + i // 10),
                "type": "paragraph",
                "text": text,
                "bbox": [10.0, 10.0 + i, 500.0, 20.0 + i],
                "extraction_method": "native",
                "confidence": 1.0,
            }
        )
    return blocks


def _install_asset(repo: cb.PdfCorpusRepository, blocks: list[dict[str, Any]]) -> None:
    asset = {
        "asset_id": ASSET_ID,
        "sha256": f"synthetic-{ASSET_ID}",
        "filename": ASSET_FILENAME,
        "page_count": max(int(b["page"]) for b in blocks),
        "block_count": len(blocks),
        "ocr_pages": 0,
        "warnings": [],
        "metadata": {},
        "pages": [],
    }
    cr._json_write(repo.asset_meta_path(ASSET_ID), asset)
    with repo.asset_blocks_path(ASSET_ID).open("w", encoding="utf-8") as handle:
        for block in blocks:
            handle.write(json.dumps(block, ensure_ascii=False) + "\n")


_NEUTRAL_ENUM_MEMBERS = {
    "no_supported_value",
    "not_evaluated",
    "unsupported",
    "none",
    "uncertain",
    "keep",
    "unresolved",
    "evaluation_failed",
    "not_applicable",
    "no",
    "absent",
    "confirmed_absent",
}


def _sample_from_schema(schema: Any, root: Any = None, depth: int = 0) -> Any:
    """Produce a minimal valid JSON instance for a provider-side JSON schema.

    The metadata-family response models are dynamic (built per family from the profile schema),
    so a hand-written family reply cannot match them. `chat_complete` receives the response
    model's JSON schema on every structured call; sampling it yields a payload that satisfies
    structural validity (required fields, enums, constants, string/number bounds, local
    `$ref`s into `$defs`) without asserting any scholarly content. Cross-field validation
    (for example evidence required for a supported value) is never triggered because enum
    sampling prefers neutral members and the sample asserts no values.
    """
    if not isinstance(schema, dict) or depth > 16:
        return None
    if root is None:
        root = schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        target: Any = root
        for part in ref[2:].split("/"):
            if not isinstance(target, dict) or part not in target:
                return None
            target = target[part]
        return _sample_from_schema(target, root, depth + 1)
    for combinator in ("anyOf", "oneOf"):
        branches = schema.get(combinator)
        if isinstance(branches, list) and branches:
            non_null = [b for b in branches if isinstance(b, dict) and b.get("type") != "null"]
            return _sample_from_schema(non_null[0] if non_null else branches[0], root, depth + 1)
    if "const" in schema:
        return schema["const"]
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        # Prefer a neutral member when the vocabulary offers one: asserting a positive
        # assessment (for example "supported_value") can trigger cross-field validators that
        # demand evidence, while a neutral member keeps the sample minimal and valid.
        neutral = next(
            (member for member in enum if isinstance(member, str) and member.lower() in _NEUTRAL_ENUM_MEMBERS),
            None,
        )
        return neutral if neutral is not None else enum[0]
    declared = schema.get("type")
    types = declared if isinstance(declared, list) else ([declared] if isinstance(declared, str) else [])
    if "properties" in schema or "object" in types:
        obj: dict[str, Any] = {}
        properties = schema.get("properties") or {}
        required = schema.get("required")
        for name, sub in properties.items():
            if isinstance(required, list):
                if name in required:
                    obj[name] = _sample_from_schema(sub, root, depth + 1)
            else:
                obj[name] = _sample_from_schema(sub, root, depth + 1)
        return obj
    if "array" in types:
        items = schema.get("items")
        minimum = schema.get("minItems")
        if isinstance(minimum, int) and minimum > 0 and isinstance(items, dict):
            return [_sample_from_schema(items, root, depth + 1) for _ in range(minimum)]
        return []
    if "string" in types:
        fmt = schema.get("format")
        if fmt == "date-time":
            return "2026-01-01T00:00:00Z"
        if fmt == "uri":
            return "http://example.invalid"
        text = ""
        minimum_length = schema.get("minLength")
        if isinstance(minimum_length, int) and minimum_length > 0:
            text = "x" * minimum_length
        maximum_length = schema.get("maxLength")
        if isinstance(maximum_length, int) and len(text) > maximum_length:
            text = text[:maximum_length]
        return text
    if "integer" in types or "number" in types:
        minimum = schema.get("minimum")
        return minimum if isinstance(minimum, (int, float)) else 0
    if "boolean" in types:
        return False
    if "null" in types:
        return None
    return None


class InstrumentedProvider:
    """A scripted `chat_complete` replacement that measures, not infers.

    Answers every structured call with a minimal valid instance sampled from the response
    model's JSON schema; counts calls per schema; accumulates prompt/response byte volume; and
    can inject failures into the first K calls of a schema. A call without a schema is answered
    with `{}` and counted as unrecognized so the stage degrades visibly instead of hanging.
    """

    def __init__(self, fail_first: dict[str, int] | None = None) -> None:
        self.fail_first = fail_first or {}
        self.calls_by_schema: dict[str, int] = defaultdict(int)
        self.failed_by_schema: dict[str, int] = defaultdict(int)
        self.unrecognized: dict[str, int] = defaultdict(int)
        self.prompt_bytes = 0
        self.response_bytes = 0
        self.prompt_sizes: list[int] = []

    def __call__(self, **kwargs: Any) -> str:
        schema = str(kwargs.get("schema_name") or "derridai_response")
        prompt = str(kwargs.get("prompt") or "")
        self.calls_by_schema[schema] += 1
        prompt_bytes = len(prompt.encode("utf-8"))
        self.prompt_bytes += prompt_bytes
        self.prompt_sizes.append(prompt_bytes)
        limit = self.fail_first.get(schema, 0)
        if limit and self.failed_by_schema[schema] < limit:
            self.failed_by_schema[schema] += 1
            raise RuntimeError(f"injected provider failure for {schema}")
        json_schema = kwargs.get("json_schema")
        debug_dir = os.environ.get("WA_DEBUG_SCHEMA_DIR")
        if debug_dir and json_schema:
            Path(debug_dir).mkdir(parents=True, exist_ok=True)
            (Path(debug_dir) / f"{schema}.json").write_text(
                json.dumps(json_schema, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if isinstance(json_schema, dict) and json_schema:
            reply = json.dumps(_sample_from_schema(json_schema), ensure_ascii=False)
        else:
            self.unrecognized[schema] += 1
            reply = "{}"
        self.response_bytes += len(reply.encode("utf-8"))
        return reply

    def summary(self) -> dict[str, Any]:
        sizes = sorted(self.prompt_sizes)
        return {
            "calls_by_schema": dict(self.calls_by_schema),
            "failed_by_schema": dict(self.failed_by_schema),
            "unrecognized_by_schema": dict(self.unrecognized),
            "total_calls": sum(self.calls_by_schema.values()),
            "prompt_bytes": self.prompt_bytes,
            "response_bytes": self.response_bytes,
            "prompt_size_min": sizes[0] if sizes else 0,
            "prompt_size_median": int(statistics.median(sizes)) if sizes else 0,
            "prompt_size_max": sizes[-1] if sizes else 0,
        }


class PersistenceCounter:
    """Wraps the repository's writers to count every durable rewrite and its serialized size.

    `_json_write` is the single funnel for build.json, every checkpoint, records.jsonl, and
    asset metadata, so wrapping it captures every whole-file JSON rewrite. Append-only
    writers bypass it by design — the LLM trace journal appends single lines without
    rewriting — so those volumes are measured separately (see `_trace_summary` and the
    report's persisted sizes) rather than counted as rewrites. Record-store methods are
    counted separately because their SQLite side does not flow through JSON writes.
    """

    def __init__(self) -> None:
        self.json_writes: list[tuple[str, int]] = []  # (label, bytes)
        self.json_writes_by_label: dict[str, list[int]] = defaultdict(list)
        self.method_calls: dict[str, int] = defaultdict(int)
        self._original_json_write = cr._json_write

    def _label(self, path: Path) -> str:
        name = path.name
        if name == "build.json":
            return "build.json"
        if name == "records.jsonl":
            return "records.jsonl"
        if path.parent.name == "checkpoints":
            return f"checkpoint:{name}"
        if "assets" in path.parts:
            return "asset-files"
        return f"other:{name}"

    def install(self) -> None:
        counter = self

        def wrapper(path: Path, payload: Any) -> None:
            data = json.dumps(payload, ensure_ascii=False, indent=2)
            label = counter._label(Path(path))
            size = len(data.encode("utf-8"))
            counter.json_writes.append((label, size))
            counter.json_writes_by_label[label].append(size)
            return counter._original_json_write(path, payload)

        cr._json_write = wrapper  # type: ignore[assignment]

    def uninstall(self) -> None:
        cr._json_write = self._original_json_write  # type: ignore[assignment]

    def wrap_repo(self, repo: cb.PdfCorpusRepository) -> None:
        counter = self
        for method_name in (
            "save_build",
            "save_checkpoint",
            "save_records",
            "update_record",
            "reconcile_records",
            "refresh_records_projection",
            "get_build",
            "load_checkpoint",
        ):
            original = getattr(repo, method_name)

            def make_wrapped(name: str, fn: Any):
                def wrapper(*args: Any, **kwargs: Any):
                    counter.method_calls[name] += 1
                    return fn(*args, **kwargs)

                wrapper.__name__ = f"counted_{name}"
                return wrapper

            setattr(repo, method_name, make_wrapped(method_name, original))

    def wrap_stage_tracking(self, manager: cbm.PdfCorpusBuildManager) -> list[dict[str, Any]]:
        """Record stage transitions against the running write counters."""
        counter = self
        transitions: list[dict[str, Any]] = []
        original_update = manager._update
        state = {"current": None}

        def wrapper(build_id: str, **fields: Any) -> Any:
            stage = fields.get("stage")
            if stage is not None and stage != state["current"]:
                state["current"] = stage
                transitions.append(
                    {
                        "stage": str(stage),
                        "json_writes_so_far": len(counter.json_writes),
                        "json_bytes_so_far": sum(size for _, size in counter.json_writes),
                    }
                )
            return original_update(build_id, **fields)

        manager._update = wrapper  # type: ignore[assignment]
        return transitions

    def summary(self) -> dict[str, Any]:
        by_label = {
            label: {"writes": len(sizes), "bytes": sum(sizes), "max_write_bytes": max(sizes)}
            for label, sizes in self.json_writes_by_label.items()
        }
        return {
            "json_writes_total": len(self.json_writes),
            "json_bytes_total": sum(size for _, size in self.json_writes),
            "json_writes_by_label": by_label,
            "method_calls": dict(self.method_calls),
        }


def _build_dir_for(repo: cb.PdfCorpusRepository, build_id: str) -> Path:
    return Path(repo.build_path(build_id)).parent


def _persisted_sizes(build_dir: Path) -> dict[str, int]:
    """Final durable bytes on disk for the build's own state (retained-size evidence only)."""
    sizes: dict[str, int] = {}
    for path in sorted(build_dir.rglob("*")):
        if path.is_file():
            sizes[str(path.relative_to(build_dir))] = path.stat().st_size
    return sizes


def _trace_summary(repo: cb.PdfCorpusRepository, build_id: str) -> dict[str, Any]:
    """Trace volume from the append-only journal, plus any legacy checkpoint entries.

    The journal (llm_trace.jsonl) is append-only: single-line appends do not flow
    through the _json_write rewrite funnel, so PersistenceCounter does not see them;
    this summary is the plan I0 "trace byte volumes" measurement. A build that
    straddles the I1 change also has a legacy llm_trace checkpoint; its entries are
    counted separately.
    """
    events = repo.read_llm_trace_journal(build_id)
    journal_path = repo.llm_trace_journal_path(build_id)
    event_sizes = [len(json.dumps(event, ensure_ascii=False).encode("utf-8")) + 1 for event in events]
    calls = len({(str(event.get("epoch") or ""), str(event.get("call_id") or "")) for event in events})
    summary: dict[str, Any] = {
        "journal_events": len(events),
        "journal_calls": calls,
        "journal_bytes": journal_path.stat().st_size if journal_path.exists() else 0,
        "event_size_min": min(event_sizes) if event_sizes else 0,
        "event_size_median": int(statistics.median(event_sizes)) if event_sizes else 0,
        "event_size_max": max(event_sizes) if event_sizes else 0,
    }
    legacy = repo.load_checkpoint(build_id, "llm_trace", [])
    if isinstance(legacy, list) and legacy:
        summary["legacy_entries"] = len(legacy)
    return summary


def _di_checkpoint_size(repo: cb.PdfCorpusRepository, build_id: str) -> dict[str, Any]:
    analysis = repo.load_checkpoint(build_id, "document_intelligence", {})
    if not isinstance(analysis, dict) or not analysis:
        return {"present": False}
    payload = json.dumps(analysis, ensure_ascii=False)
    record_spans = analysis.get("record_spans") or []
    span_count = len(record_spans) if isinstance(record_spans, list) else None
    return {
        "present": True,
        "status": analysis.get("status"),
        "checkpoint_bytes": len(payload.encode("utf-8")),
        "record_spans": span_count,
        "bytes_per_record": round(len(payload.encode("utf-8")) / span_count, 1) if span_count else None,
    }


def _synthetic_di_analysis(records: list[dict[str, Any]], source_document_id: str) -> dict[str, Any]:
    """A structurally representative DI analysis for size measurement (synthetic, not real NLP).

    Each record contributes three entities and one quotation with realistic text volume, so the
    checkpoint size scales with the book the way a real whole-document analysis would.
    """
    text_parts: list[str] = []
    record_spans: list[dict[str, Any]] = []
    offset = 0
    for record in records:
        text = str(record.get("text") or "")
        text_parts.append(text)
        record_spans.append(
            {
                "record_id": record.get("record_id"),
                "start_char": offset,
                "end_char": offset + len(text),
            }
        )
        offset += len(text)
    joined = "\n".join(text_parts)
    entities: list[dict[str, Any]] = []
    quotations: list[dict[str, Any]] = []
    for index in range(len(records)):
        for entity_index in range(3):
            entities.append(
                {
                    "text": f"Entity {entity_index} of record {index}: a named scholar or work referenced in the analysis",
                    "type": ("person", "work", "location")[entity_index % 3],
                    "start_char": 100 + index * 500 + entity_index * 40,
                    "end_char": 180 + index * 500 + entity_index * 40,
                }
            )
        quotations.append(
            {
                "text": "A representative quotation spanning roughly one sentence of source prose used for size estimation.",
                "start_char": 200 + index * 500,
                "end_char": 320 + index * 500,
            }
        )
    return {
        "version": 1,
        "status": "ok",
        "profile": "scholarly",
        "selected_provider": "synthetic-measurement",
        "configuration": {"include_events": False, "language": "en"},
        "source_document_id": source_document_id,
        "text_sha256": hashlib.sha256(joined.encode("utf-8")).hexdigest(),
        "text_length": len(joined),
        "record_spans": record_spans,
        "entities": entities,
        "entity_clusters": [],
        "quotations": quotations,
        "characters": [],
    }


def _prepare_root(name: str, blocks: list[dict[str, Any]]) -> tuple[Path, cb.PdfCorpusRepository]:
    root = Path(tempfile.mkdtemp(prefix=f"derridai-wa-{name}-", dir=str(_ENV_ROOT)))
    repo = cb.PdfCorpusRepository(root / "repo")
    _install_asset(repo, blocks)
    return root, repo


def _create_build(repo: cb.PdfCorpusRepository, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return repo.create_build(
        {
            "asset_id": ASSET_ID,
            "source_sha256": f"synthetic-{ASSET_ID}",
            "source_filename": ASSET_FILENAME,
            "source_page_count": max(int(b["page"]) for b in blocks),
            "source_block_count": len(blocks),
            "schema_version": cb.SCHEMA_VERSION,
            "profile_id": cb.PROFILE_VERSION,
            "profile_version": 2,
            "provider": "ollama",
            "model": "measurement-stub",
            "request": {},
            "warnings": [],
        }
    )


def run_build(
    name: str,
    repo: cb.PdfCorpusRepository,
    build: dict[str, Any],
    *,
    max_workers: int,
    provider: InstrumentedProvider,
    request: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one build through the real manager and measure its persistence picture."""
    build_id = build["build_id"]
    counter = PersistenceCounter()
    manager = cbm.PdfCorpusBuildManager(repo, max_workers=max_workers)
    transitions = counter.wrap_stage_tracking(manager)
    counter.install()
    counter.wrap_repo(repo)
    original_chat = cbm.chat_complete
    cbm.chat_complete = provider  # type: ignore[assignment]

    started = time.monotonic()
    error: str | None = None
    try:
        manager._run(build_id, request or {"provider": "ollama", "model": "measurement-stub"})
    except Exception as exc:  # measurement must not die with the subject
        error = f"{type(exc).__name__}: {exc}"
    finally:
        manager._executor.shutdown(wait=True)
        counter.uninstall()
        cbm.chat_complete = original_chat  # type: ignore[assignment]
    elapsed = time.monotonic() - started

    final_build = repo.get_build(build_id)
    records = repo.load_records(build_id)
    build_path = Path(repo.build_path(build_id))
    return {
        "scenario": name,
        "build_id": build_id,
        "error": error,
        "elapsed_seconds": round(elapsed, 2),
        "final_status": final_build.get("status"),
        "final_stage": final_build.get("stage"),
        "record_count": final_build.get("record_count"),
        "loaded_records": len(records),
        "build_json_bytes_final": build_path.stat().st_size if build_path.exists() else None,
        "stage_transitions": transitions,
        "persistence": counter.summary(),
        "provider": provider.summary(),
        "trace": _trace_summary(repo, build_id),
        "di_checkpoint": _di_checkpoint_size(repo, build_id),
        "persisted_sizes": _persisted_sizes(build_path.parent),
        "warnings_count": len(final_build.get("warnings") or []),
        "warnings_sample": [str(w) for w in (final_build.get("warnings") or [])[:5]],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Corpus Builder write-amplification baseline (plan increment I0)")
    parser.add_argument("--blocks", type=int, default=300, help="synthetic block count (records derive from it)")
    parser.add_argument("--chars-per-block", type=int, default=220, help="average block text length")
    parser.add_argument("--max-workers", type=int, default=1, help="build concurrency (1 keeps ordering deterministic)")
    parser.add_argument("--output", type=Path, default=None, help="write the JSON report here (default: stdout)")
    parser.add_argument(
        "--scenarios",
        default="fresh,repeat,autonomous,faulty",
        help="comma-separated subset of fresh,repeat,autonomous,faulty",
    )
    parser.add_argument("--fault-boundary-calls", type=int, default=3, help="K for the faulty scenario")
    args = parser.parse_args()

    blocks = _blocks(args.blocks, args.chars_per_block)
    selected = [item.strip() for item in args.scenarios.split(",") if item.strip()]

    report: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "git_commit": _git_commit(),
        "working_tree": _working_tree_state(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "blocks": args.blocks,
        "chars_per_block": args.chars_per_block,
        "max_workers": args.max_workers,
        "scenarios": {},
        "limitations": [
            "Instrumented stub provider: no real inference and no real model prompts. Call counts, prompt volume, and write patterns are real; semantic content is synthetic.",
            "DI checkpoint sizes are a structural synthetic estimate (representative entity/quotation volume per record), not a real-model measurement.",
            "Directory sizes are retained-size evidence only, never the sole evidence of reduced write amplification (plan §14).",
            "max_workers=1 keeps write ordering deterministic; production concurrency changes interleaving but not per-event write counts.",
        ],
    }

    # One DI stub for every scenario: no NLP pack exists in a measurement environment, and the
    # plan defers real-model DI sizing to a future gate.
    original_analyze = cbm.analyze_document

    def analyze_synthetically(records: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        return _synthetic_di_analysis(records, str(kwargs.get("source_document_id") or ASSET_ID))

    cbm.analyze_document = analyze_synthetically  # type: ignore[assignment]
    try:
        for name in selected:
            if name in ("fresh", "autonomous"):
                root, repo = _prepare_root(name, blocks)
                build = _create_build(repo, blocks)
                request = {"provider": "ollama", "model": "measurement-stub"}
                if name == "autonomous":
                    request["autonomous"] = {"enabled": True}
                report["scenarios"][name] = run_build(
                    name, repo, build, max_workers=args.max_workers,
                    provider=InstrumentedProvider(), request=request,
                )
            elif name == "repeat":
                root, repo = _prepare_root(name, blocks)
                first_build = _create_build(repo, blocks)
                first_provider = InstrumentedProvider()
                first = run_build(
                    "repeat-first", repo, first_build,
                    max_workers=args.max_workers, provider=first_provider,
                )
                second_build = _create_build(repo, blocks)
                second_provider = InstrumentedProvider()
                second = run_build(
                    "repeat-second", repo, second_build,
                    max_workers=args.max_workers, provider=second_provider,
                )
                report["scenarios"]["repeat"] = {
                    "note": (
                        "Two sequential builds on the same asset in one root. Today nothing is "
                        "shared across builds, so the second build's calls and writes are the "
                        "work a cross-build cache would avoid (break-even numerator, plan §14)."
                    ),
                    "first_build": {
                        "record_count": first["record_count"],
                        "total_calls": first["provider"]["total_calls"],
                        "calls_by_schema": first["provider"]["calls_by_schema"],
                        "json_writes_total": first["persistence"]["json_writes_total"],
                        "json_bytes_total": first["persistence"]["json_bytes_total"],
                        "elapsed_seconds": first["elapsed_seconds"],
                    },
                    "second_build": second,
                }
            elif name == "faulty":
                root, repo = _prepare_root(name, blocks)
                build = _create_build(repo, blocks)
                report["scenarios"]["faulty"] = run_build(
                    "faulty", repo, build, max_workers=args.max_workers,
                    provider=InstrumentedProvider(
                        fail_first={"derridai_boundary_batch_v6": args.fault_boundary_calls}
                    ),
                )
            else:
                raise SystemExit(f"unknown scenario: {name}")
    finally:
        cbm.analyze_document = original_analyze  # type: ignore[assignment]

    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        print(f"wrote {args.output} ({args.output.stat().st_size} bytes)")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()