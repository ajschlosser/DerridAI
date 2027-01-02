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

"""R31 reproduction: fallbacks and read failures must not look routine.

Why: T31 requires distinct empty, failed, degraded and completed outcomes to
survive counting, sealed lookup, CSV, UI, API and retained run records. At the
remediation baseline several production paths collapsed failures into success:
an unreadable enrichment ledger read exactly like an empty one (counts, sealed
lookup, audit CSV), torn rows vanished without a loss signal, alias-registration
failures were swallowed by every derived registry consumer, a review target that
disappeared during promotion was skipped without a report, a corrupt NLP pack
catalogue silently fell back to defaults (and was silently overwritten), the
lexical fallback after a semantic-route failure left no persistent disclosure
while the saved result still claimed the requested route, and a trace-write
failure was a bare log line with no structured record.

How: real production calls on real temporary files. Only storage failures are
simulated (chmod, corrupt files, a raising trace store) plus the documented
boundaries: a fake job store for the retrieval dry run and a spy around the
decision writer for the review-promotion case.

W9b-R31 remediated the scenarios inside its owned files (enrichment ledger,
semantic identity store, RAG retrieval, NLP pack catalogues); those tests now
assert the contract directly. The two remaining ``xfail(strict=True)`` markers
cover scenarios whose fixes live in files outside that wave's ownership
(``api/app/corpus/corpus_review_actions.py`` and
``api/app/pipelines/structured_llm_stage.py``); they flip when the owning wave
lands. Do not weaken any assertion here.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

# Scenarios whose production fix lives outside the W9b-R31 ownership set. They
# keep failing (strictly) until the owning wave changes the file named in each
# reason; the remediation for those scenarios is tracked in the wave report.
_OUTSIDE_OWNERSHIP = "fix pending in a file outside the W9b-R31 ownership set"

_FAILURE_TOKENS = (
    "unreadable", "torn", "corrupt", "skipped", "lost", "degraded", "failed",
    "failure", "error", "diagnostic",
)


def _failure_surfaced(*candidates: Any) -> bool:
    """True when any candidate output carries an explicit failure/degradation signal.

    A remedy may raise (captured as an exception candidate), return a diagnostic
    dict, expose one on an attribute, or report skipped/lost items. At baseline
    none of these channels exist, so every scenario below observes silence.
    """
    for candidate in candidates:
        if candidate is None or isinstance(candidate, bool):
            continue
        if isinstance(candidate, BaseException):
            return True
        if isinstance(candidate, str):
            lowered = candidate.lower()
            if any(token in lowered for token in _FAILURE_TOKENS):
                return True
            continue
        if isinstance(candidate, dict):
            for key, value in candidate.items():
                if any(token in str(key).lower() for token in _FAILURE_TOKENS) and value:
                    return True
            if any(_failure_surfaced(value) for value in candidate.values()):
                return True
            continue
        if isinstance(candidate, (list, tuple, set)):
            if any(_failure_surfaced(item) for item in candidate):
                return True
            continue
        if hasattr(candidate, "__dict__"):
            attrs = {name: value for name, value in vars(candidate).items()
                     if not name.startswith("_")}
            if attrs and _failure_surfaced(attrs):
                return True
    return False


def _unreadable(path: Path):
    """Make ``path`` unreadable for real; returns a restore callable.

    File mode bits are the documented filesystem boundary. Under a privileged
    user that ignores mode bits, the file is replaced by a directory so reads
    fail with the same OSError family the ledger catches.
    """
    original = path.read_text(encoding="utf-8")
    if os.geteuid() == 0:
        path.unlink()
        path.mkdir()

        def restore() -> None:
            path.rmdir()
            path.write_text(original, encoding="utf-8")

        return restore
    path.chmod(0o000)
    try:
        path.read_text(encoding="utf-8")
    except OSError:
        pass
    else:  # mode bits did not block the read; fall back to the directory trick
        path.chmod(0o644)
        path.unlink()
        path.mkdir()

        def restore() -> None:
            path.rmdir()
            path.write_text(original, encoding="utf-8")

        return restore

    def restore() -> None:
        path.chmod(0o644)

    return restore


# --- S1/S2: the enrichment ledger -----------------------------------------

def _seeded_ledger(path: Path):
    from app.enrichment_ledger import ACCEPTED, PROPOSED, EnrichmentLedger

    ledger = EnrichmentLedger(path)
    ledger.append(PROPOSED, model="m", field="f", build_id="b", record_id="r1",
                  value="model value", blind=True)
    ledger.append(ACCEPTED, model="m", field="f", build_id="b", record_id="r1",
                  value="kept value")
    return ledger


def test_unreadable_ledger_is_not_indistinguishable_from_empty(tmp_path: Path) -> None:
    """T31/Q05: empty, healthy, permission-denied and recovered ledgers differ.

    Contract: an unreadable ledger cannot yield an apparently valid empty audit
    (header-only CSV), a zero review-count denominator, or a silent ``None`` from
    sealed lookup. Healthy and empty ledgers keep their distinct, valid reads,
    and the sealed blind value stays redacted in the CSV export.
    """
    from app.enrichment_ledger import EnrichmentLedger

    healthy_path = tmp_path / "healthy.jsonl"
    healthy = _seeded_ledger(healthy_path)
    empty = EnrichmentLedger(tmp_path / "empty.jsonl")  # never written
    denied_path = tmp_path / "denied.jsonl"
    denied = _seeded_ledger(denied_path)

    def view(ledger) -> dict[str, Any]:
        csv = ledger.to_csv()
        return {
            "events": len(ledger.events()),
            "counts": ledger.review_counts("m", "f"),
            "csv_header_only": len(csv.splitlines()) == 1,
            "sealed": ledger.sealed_value("b", "r1", "f"),
        }

    assert view(healthy) == {"events": 2, "counts": (1, 1), "csv_header_only": False,
                             "sealed": "model value"}
    assert "[sealed]" in healthy.to_csv() and "model value" not in healthy.to_csv()
    assert view(empty) == {"events": 0, "counts": (0, 0), "csv_header_only": True,
                           "sealed": None}

    restore = _unreadable(denied_path)
    try:
        denied_view = view(denied)
        denied_raised: BaseException | None = None
    except Exception as exc:  # an explicit failure signal also satisfies the contract
        denied_view, denied_raised = None, exc
    finally:
        restore()

    assert denied_raised is not None or denied_view != view(empty), (
        "an unreadable ledger reads exactly like an empty one "
        f"(view={denied_view!r}): no explicit failed outcome, a (0, 0) review-count "
        "denominator and a valid empty audit CSV are indistinguishable from truth"
    )
    # Recovery: the ledger reads again — and nothing was ever reported about the
    # unreadable window.
    from app.enrichment_ledger import PROPOSED

    denied.append(PROPOSED, model="m", field="f", build_id="b", record_id="r2",
                  value="v")
    assert len(denied.events()) == 3


def test_torn_ledger_rows_are_reported_not_silently_skipped(tmp_path: Path) -> None:
    """T31/Q05: a torn row is a loss event, not a silent skip.

    Contract: consumers of ``events()``/counts must be able to tell that rows
    were lost. Baseline: the torn line is dropped and 2 parsed rows look like a
    complete ledger of 2.
    """
    from app.enrichment_ledger import ACCEPTED, PROPOSED, EnrichmentLedger

    path = tmp_path / "torn.jsonl"
    path.write_text(
        json.dumps({"at": "t", "kind": PROPOSED, "model": "m", "field": "f",
                    "build_id": "b", "record_id": "r1", "value": "a"}) + "\n"
        + '{"at": "t", "kind": "proposed", "mo'  # torn by a crash mid-write
        + "\n"
        + json.dumps({"at": "t", "kind": ACCEPTED, "model": "m", "field": "f",
                      "build_id": "b", "record_id": "r1", "value": "b"}) + "\n",
        encoding="utf-8",
    )
    ledger = EnrichmentLedger(path)
    events = ledger.events()
    diagnostics = getattr(ledger, "read_diagnostics", None)
    assert _failure_surfaced(events, diagnostics) or len(events) == 3, (
        f"{len(events)} of 3 written rows survive with no loss signal; torn-row "
        "loss must be counted or reported"
    )


# --- S3: reviewed alias registration ---------------------------------------

def test_unreadable_alias_file_is_not_silently_swallowed_by_derived_consumers(
    tmp_path: Path,
) -> None:
    """T31/Q06: failed alias registration must be recorded, not dropped.

    Contract: when the reviewed alias file cannot be read, derived consumers
    (``registry_factory``, ``build_registry``, ``review_registry``) must surface
    the failure instead of silently proceeding alias-less — which quietly
    reduces merges. The low-level reader already refuses to fake an empty list;
    every derived consumer must keep that honesty.
    """
    from app import semantic_identity_store as sis

    repo_root = tmp_path / "repo"
    alias_dir = repo_root / "builds" / "b1"
    alias_dir.mkdir(parents=True)
    alias_file = alias_dir / sis.ALIAS_FILE

    class FakeRepo:
        root = repo_root

        def get_build(self, build_id):
            if build_id != "b1":
                raise KeyError(build_id)
            return {"build_id": build_id}

    repo = FakeRepo()
    alias_file.write_text(json.dumps({"version": 1, "alias_sets": [{
        "alias_set_id": "alias-1", "kind": "person",
        "canonical_label": "Synthetic Person", "aliases": ["Synthetic Person Alias"],
    }]}), encoding="utf-8")
    sis._cache.clear()
    make_healthy = sis.registry_factory(repo, "b1", None)
    assert len(make_healthy({"record_id": "r1"}).identities()) == 1

    alias_file.write_text("{corrupt json", encoding="utf-8")
    sis._cache.clear()
    try:
        sis.list_alias_sets(repo, "b1")
        list_sets_error = None
    except RuntimeError:
        list_sets_error = "RuntimeError"
    assert list_sets_error == "RuntimeError"

    outcomes: dict[str, Any] = {}
    for name, call in (
        ("registry_factory", lambda: len(
            sis.registry_factory(repo, "b1", None)({"record_id": "r1"}).identities())),
        ("build_registry_unknown_build", lambda: len(
            sis.build_registry(repo, "nope", schema=None).identities())),
        ("review_registry_unknown_build", lambda: len(
            sis.review_registry(repo, "nope", {"record_id": "r1"}, None).identities())),
    ):
        try:
            outcomes[name] = call()
        except Exception as exc:
            outcomes[name] = exc
    silent = all(isinstance(value, int) and value == 0 for value in outcomes.values())
    assert not silent, (
        f"alias-registration failures were silently dropped ({outcomes!r}); "
        "each failed projection must be recorded"
    )


# --- S4: disappearing review target ----------------------------------------

@pytest.mark.xfail(
    reason=(
        f"{_OUTSIDE_OWNERSHIP}: the skip lives in "
        "_persist_review_audit_bindings in api/app/corpus/corpus_review_actions.py"
    ),
    strict=True,
)
def test_disappearing_review_target_is_reported_not_skipped(
    tmp_path: Path, monkeypatch, isolated_metadata_projection
) -> None:
    """T31/Q07: a record deleted during review promotion must be reported.

    Contract: ``_persist_review_audit_bindings`` returns or reports the affected
    ID so the caller can state that the decision did not apply. Baseline: the
    existing record's decision is persisted while the missing one is skipped
    silently (``except KeyError: continue``) and the method returns ``None``.
    """
    from app.corpus import corpus_builder as cb
    from app.corpus import corpus_review_actions as cra

    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    cb._json_write(repo.asset_meta_path("a"), {
        "asset_id": "a", "sha256": "x", "filename": "x.pdf", "page_count": 1,
        "block_count": 1, "ocr_pages": 0, "warnings": [], "metadata": {}, "pages": [],
    })
    with repo.asset_blocks_path("a").open("w", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "block_id": "b1", "page": 1, "bbox": [0, 0, 1, 1], "type": "paragraph",
            "text": "text", "extraction_method": "native", "confidence": 1.0}) + "\n")
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf",
        "source_page_count": 1, "source_block_count": 1,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION,
        "profile_version": int(cb.CORPUS_PROFILES[cb.PROFILE_VERSION]["version"]),
        "provider": "ollama", "model": "test", "request": {}, "manifest": {},
        "validation": {"valid": True, "source_valid": True, "metadata_valid": True,
                       "coverage": 1.0},
    })
    repo.save_records(build["build_id"], [{
        "record_id": "r1", "record_revision": 1, "text": "text", "text_length": 4,
        "source_block_ids": ["b1"], "source_spans": [{"block_id": "b1", "page": 1}],
        "metadata_incomplete_fields": [], "metadata_review_fields": [],
        "metadata_field_status": {}, "metadata_complete": True, "primary_text": True,
        "region_type": "main_text", "discourse_role": "analysis",
        "review_disposition": "pending", "accepted": False, "rejected": False,
        "needs_review": False, "source_quality_issues": [],
    }])
    manager = cb.PdfCorpusBuildManager(repo, max_workers=1)

    real_persist = cra.persist_record_decision
    persisted: list[str] = []

    def spy(**kwargs):
        persisted.append(str(kwargs["record"].get("record_id")))
        return real_persist(**kwargs)

    monkeypatch.setattr(cra, "persist_record_decision", spy)
    returned = manager._persist_review_audit_bindings(
        build["build_id"], {"r1": ["primary_text"], "r-gone": ["primary_text"]})

    assert persisted == ["r1"], "the surviving record's decision must still apply"
    reported = _failure_surfaced(returned) and "r-gone" in json.dumps(
        returned, default=str)
    assert reported, (
        f"the disappeared review target was skipped silently (returned={returned!r}); "
        "the affected ID and the unapplied decision must be reported"
    )


# --- S5: unreadable NLP catalogue ------------------------------------------

def test_corrupt_nlp_catalogue_keeps_its_cause(tmp_path: Path, monkeypatch) -> None:
    """T31/Q08: a corrupt catalogue may fall back, but the cause must be kept.

    Contract: an unreadable custom catalogue is reported (error or diagnostic),
    not silently replaced by the built-in defaults; and the next administrative
    write must not silently destroy the unreadable content. Baseline: both are
    silent.
    """
    from app import document_nlp_packs as packs

    monkeypatch.setenv("DOCUMENT_NLP_MODELS_DIR", str(tmp_path / "nlp-models"))
    custom = tmp_path / "nlp-models" / packs.CUSTOM_CATALOG
    custom.parent.mkdir(parents=True)
    admin_entry = {
        "pack_id": "admin-test-pack", "language": "en", "engine": "booknlp",
        "files": [
            {"role": role, "filename": f"{role}.model",
             "url": f"https://example.com/{role}.model", "size": 10, "sha256": char * 64}
            for role, char in (("entity", "a"), ("coref", "b"), ("quote", "c"))
        ],
    }
    custom.write_text(json.dumps([admin_entry]), encoding="utf-8")
    assert any(entry["pack_id"] == "admin-test-pack"
               for entry in packs.catalog()), "healthy catalogue control"

    custom.write_text("[corrupt custom catalog", encoding="utf-8")
    try:
        entries = packs.catalog()
        catalogue_raised: BaseException | None = None
    except Exception as exc:
        entries, catalogue_raised = None, exc
    kept = [entry["pack_id"] for entry in entries or []
            if entry.get("origin") == "custom"]
    cause_kept = (catalogue_raised is not None or bool(kept)
                  or _failure_surfaced(entries))
    assert cause_kept, (
        f"the corrupt catalogue fell back to {len(entries or [])} built-in entries "
        "with no cause kept"
    )

    packs.add_custom_pack({**admin_entry, "pack_id": "admin-test-pack-2"})
    after = custom.read_text(encoding="utf-8")
    assert "corrupt" in after, (
        "the next administrative write silently destroyed the unreadable content"
    )


# --- S6: lexical fallback after a semantic-route failure --------------------

def test_semantic_route_fallback_is_disclosed_in_the_saved_result() -> None:
    """T31/C13: a true semantic failure cannot appear as successful inference.

    Contract: when the semantic route fails and the lexical route serves the
    answer, the saved result persistently discloses the fallback — requested vs
    effective route and the reason — not only a transient job-progress event.
    Baseline: ``retrieval_summary`` still lists similarity among the search
    types, ``warnings`` is empty, and the retrieval stage detail has no
    fallback field.
    """
    from app.models import RAGRunRequest
    from app.rag import run_rag_pipeline

    class Store:
        """Storage boundary: a precomputed-vector collection cannot embed a query."""

        def list_stores(self):
            return [{"name": "corpus", "count": 1, "collection_role": "general",
                     "language_codes": ["en"]}]

        def semantic_candidates(self, name, query, limit, **kwargs):
            raise ValueError("collection has no query embeddings (precomputed vectors)")

        def lexical_search(self, name, query, limit, **kwargs):
            return [{
                "id": "row-1",
                "record": {"record_id": "r1", "work": "Synthetic Work",
                           "document_author": "Synthetic Author", "year": 2020,
                           "page_start": 1, "text": "Synthetic passage."},
                "distance": None, "relevance": 0.8,
            }]

    request = RAGRunRequest(
        prompt="Synthetic probe?", pipeline_id="research.current", pipeline_version=1,
        source_collection="corpus", locales=["en"],
        search_types=["similarity", "lexical"], k=1, fetch_k=1,
        reranker="none", query_decomposition=False, model=None,
    )
    result = run_rag_pipeline(request, Store(), stop_after_context=True)

    def strings(value) -> list[str]:
        if isinstance(value, str):
            return [value]
        if isinstance(value, dict):
            return [item for child in value.values() for item in strings(child)]
        if isinstance(value, list):
            return [item for child in value for item in strings(child)]
        return []

    retrieval_stage = next(stage for stage in result["stages"]
                           if stage["name"] == "retrieval")
    persistent = (strings(result["warnings"]) + strings(result["retrieval"])
                  + strings(retrieval_stage["detail"]))
    pattern = re.compile(
        r"semantic[^\"']*(unavailable|failed|fallback)|(unavailable|failed|fallback)"
        r"[^\"']*semantic",
        re.IGNORECASE,
    )
    disclosed = any(pattern.search(text) for text in persistent)
    assert disclosed, (
        "the semantic-route failure was not persistently disclosed: "
        f"search_types={result['retrieval']['search_types']!r}, "
        f"warnings={result['warnings']!r}; the saved output still claims the "
        "requested route as if it ran"
    )


# --- S7: trace-write failure ------------------------------------------------

@pytest.mark.xfail(
    reason=(
        f"{_OUTSIDE_OWNERSHIP}: the bare log line lives in StructuredStageSession.finish "
        "in api/app/pipelines/structured_llm_stage.py"
    ),
    strict=True,
)
def test_trace_write_failure_leaves_a_structured_signal(monkeypatch) -> None:
    """T31/I7: a trace-write failure must be countable and distinct.

    Contract: when the pipeline trace cannot be persisted, the failure leaves a
    structured, bounded signal (a returned diagnostic or a recorded session
    state) so operators can distinguish lost audit records from inference
    failure and from a run that never traced. Baseline: ``finish()`` returns
    ``None``, the session keeps no state, and only a bare log line is emitted.
    """
    from app.pipelines import structured_llm_stage as sls
    from app.pipelines.corpus_metadata_enrichment import ENRICHMENT
    from app.pipelines.defaults import built_in_pipeline
    from app.pipelines.store import pipeline_store

    pipeline = built_in_pipeline("corpus.metadata_enrichment.current", 2)
    plan = sls.compile_structured_stage_pipeline(pipeline, ENRICHMENT)
    session = sls.StructuredStageSession(spec=ENRICHMENT, plan=plan,
                                         resolved_hash="repro-test")
    session._observe(plan.entry, contract="repro", seconds=0.01,
                     status="completed", provider=("ollama", "test-model"))

    def failing(trace):  # storage boundary: the trace store is unavailable
        raise OSError("trace store unavailable")

    monkeypatch.setattr(pipeline_store, "put_run", failing)
    returned = session.finish()

    session_state = {name: value for name, value in vars(session).items()
                     if not name.startswith("_")
                     and any(token in name.lower()
                             for token in ("fail", "error", "warning"))}
    assert _failure_surfaced(returned, session_state), (
        f"the trace-write failure left no structured signal (returned={returned!r}, "
        f"session state={session_state!r}); a lost audit record is indistinguishable "
        "from a healthy run and from an inference failure"
    )
