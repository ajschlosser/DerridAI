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

"""T31 coverage beyond the R31 reproduction: failure visibility in owned surfaces.

Why: the R31 wave (W9b) owns the enrichment ledger, the semantic identity store,
the Research retrieval pipeline and the NLP pack catalogues. ``test_r31_failure_
visibility_repro.py`` pins the reproduction scenarios; this suite covers the
acceptance criteria around them: the recovered-ledger read, the zero-denominator
and sealed-lookup denials, malformed alias payloads, quarantine carry-forward
and refusal paths, and the semantic-route fallback contract in both directions
(disclosed fallback versus a failure that must stay a failure).

How: real production calls on real temporary files. Only storage failures are
simulated (unreadable files, corrupt catalogues) plus the documented boundary of
a fake collection store for the retrieval dry runs. No chromadb or app.rag
stubs: the real dependency is imported.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))


def _unreadable(path: Path):
    """Make ``path`` unreadable for real; returns a restore callable.

    File mode bits are the documented filesystem boundary. Under a privileged
    user that ignores mode bits, the file is replaced by a directory so reads
    fail with the same OSError family the production code catches.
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


# --- The enrichment ledger: empty, healthy, denied and recovered -------------

def _seeded_ledger(path: Path):
    from app.enrichment_ledger import ACCEPTED, PROPOSED, EnrichmentLedger

    ledger = EnrichmentLedger(path)
    ledger.append(PROPOSED, model="m", field="f", build_id="b", record_id="r1",
                  value="model value", blind=True)
    ledger.append(ACCEPTED, model="m", field="f", build_id="b", record_id="r1",
                  value="kept value")
    return ledger


def test_unreadable_ledger_denies_counts_sealed_lookup_and_audit_export(
    tmp_path: Path,
) -> None:
    """T31: an unreadable ledger cannot yield a zero denominator or a valid empty audit.

    Every derived read — the review-count denominator, the sealed lookup and the
    audit CSV — raises the explicit failure instead of reporting zeros, a silent
    ``None`` or a header-only file that looks like a complete audit.
    """
    from app.enrichment_ledger import LedgerReadError

    denied = _seeded_ledger(tmp_path / "denied.jsonl")
    restore = _unreadable(denied.path)
    try:
        with pytest.raises(LedgerReadError):
            denied.review_counts("m", "f")
        with pytest.raises(LedgerReadError):
            denied.sealed_value("b", "r1", "f")
        with pytest.raises(LedgerReadError):
            denied.to_csv()
        with pytest.raises(LedgerReadError):
            denied.events()
        assert denied.read_diagnostics["read_failed"] is True
        assert denied.read_diagnostics["torn_rows"] == 0
    finally:
        restore()

    # The failure was never about the values: nothing sealed leaks through the
    # diagnostics, and the healthy reads still work after recovery.
    assert "model value" not in json.dumps(denied.read_diagnostics)
    assert denied.review_counts("m", "f") == (1, 1)
    assert denied.sealed_value("b", "r1", "f") == "model value"
    assert len(denied.events()) == 2


def test_recovered_ledger_reads_true_content_after_the_unreadable_window(
    tmp_path: Path,
) -> None:
    """T31: the recovered outcome is distinct from empty, healthy and denied.

    While the file is unreadable every read fails explicitly; once it is
    readable again the ledger reports its true contents and the diagnostics
    return to a clean state — the failed window was never rewritten into a
    healthy-looking read.
    """
    from app.enrichment_ledger import LedgerReadError

    ledger = _seeded_ledger(tmp_path / "recovered.jsonl")
    restore = _unreadable(ledger.path)
    try:
        with pytest.raises(LedgerReadError):
            ledger.events()
    finally:
        restore()

    rows = ledger.events()
    assert len(rows) == 2
    assert ledger.read_diagnostics == {
        "read_failed": False, "torn_rows": 0, "non_object_rows": 0,
    }
    # An empty ledger remains distinguishable from the recovered one.
    from app.enrichment_ledger import EnrichmentLedger

    empty = EnrichmentLedger(tmp_path / "never-written.jsonl")
    assert empty.events() == []
    assert empty.read_diagnostics["read_failed"] is False


def test_torn_rows_keep_the_ledger_usable_and_report_the_loss(tmp_path: Path) -> None:
    """T31: torn-row loss is counted, the surviving rows stay usable, sealed values stay sealed."""
    from app.enrichment_ledger import ACCEPTED, PROPOSED, EnrichmentLedger

    path = tmp_path / "torn.jsonl"
    path.write_text(
        json.dumps({"at": "t", "kind": PROPOSED, "model": "m", "field": "f",
                    "build_id": "b", "record_id": "r1", "value": "model value",
                    "blind": True}) + "\n"
        + '{"at": "t", "kind": "proposed", "mo'  # torn by a crash mid-write
        + "\n"
        + json.dumps({"at": "t", "kind": ACCEPTED, "model": "m", "field": "f",
                      "build_id": "b", "record_id": "r1", "value": "kept"}) + "\n",
        encoding="utf-8",
    )
    ledger = EnrichmentLedger(path)
    events = ledger.events()
    assert len(events) == 2
    assert ledger.read_diagnostics == {
        "read_failed": False, "torn_rows": 1, "non_object_rows": 0,
    }
    # The loss survives repeated reads; the diagnostics never carry row content.
    ledger.events()
    assert ledger.read_diagnostics["torn_rows"] == 1
    assert "model value" not in json.dumps(ledger.read_diagnostics)
    # The surviving rows still answer their queries, and the CSV export keeps
    # the sealed value redacted.
    assert ledger.review_counts("m", "f") == (1, 1)
    assert ledger.sealed_value("b", "r1", "f") == "model value"
    exported = ledger.to_csv()
    assert "[sealed]" in exported and "model value" not in exported


# --- Reviewed alias registration --------------------------------------------

class _FakeAliasRepo:
    def __init__(self, root: Path, build_id: str = "b1") -> None:
        self.root = root
        self.build_id = build_id

    def get_build(self, build_id: str) -> dict[str, Any]:
        if build_id != self.build_id:
            raise KeyError(build_id)
        return {"build_id": build_id}


def _alias_file(repo_root: Path) -> Path:
    from app import semantic_identity_store as sis

    alias_dir = repo_root / "builds" / "b1"
    alias_dir.mkdir(parents=True, exist_ok=True)
    return alias_dir / sis.ALIAS_FILE


def test_malformed_alias_payloads_raise_instead_of_reading_empty(
    tmp_path: Path,
) -> None:
    """T31: a malformed alias catalogue is a failure, not "no alias sets".

    Each malformed shape raises on read, and an administrative write refuses to
    silently replace the malformed content it cannot parse.
    """
    from app import semantic_identity_store as sis

    repo = _FakeAliasRepo(tmp_path / "repo")
    alias_file = _alias_file(repo.root)
    malformed = [
        json.dumps(["not", "an", "object"]),  # the payload itself is not an object
        json.dumps({"version": 1}),  # no alias_sets list at all
        json.dumps({"version": 1, "alias_sets": "Derrida"}),  # not a list
        json.dumps({"version": 1, "alias_sets": ["Derrida"]}),  # entry is not an object
    ]
    for payload in malformed:
        alias_file.write_text(payload, encoding="utf-8")
        sis._cache.clear()
        with pytest.raises(RuntimeError):
            sis.list_alias_sets(repo, "b1")
        with pytest.raises(RuntimeError):
            sis.create_alias_set(repo, "b1", kind="person",
                                 canonical_label="Synthetic Person",
                                 aliases=["Synthetic Alias"])
        assert alias_file.read_text(encoding="utf-8") == payload


def test_derived_registries_propagate_unknown_build_and_unreadable_file(
    tmp_path: Path,
) -> None:
    """T31: every derived registry consumer keeps the low-level reader's honesty.

    An unknown build raises KeyError and an unreadable alias file raises
    RuntimeError from all three derived consumers; a healthy build still
    produces its identities.
    """
    from app import semantic_identity_store as sis

    repo = _FakeAliasRepo(tmp_path / "repo")
    alias_file = _alias_file(repo.root)
    alias_file.write_text(json.dumps({"version": 1, "alias_sets": [{
        "alias_set_id": "alias-1", "kind": "person",
        "canonical_label": "Synthetic Person", "aliases": ["Synthetic Person Alias"],
    }]}), encoding="utf-8")
    sis._cache.clear()

    healthy = sis.registry_factory(repo, "b1", None)
    assert len(healthy({"record_id": "r1"}).identities()) == 1
    assert len(sis.build_registry(repo, "b1", schema=None).identities()) == 1

    for name, call in (
        ("registry_factory", lambda: sis.registry_factory(repo, "nope", None)),
        ("build_registry", lambda: sis.build_registry(repo, "nope", schema=None)),
        ("review_registry", lambda: sis.review_registry(repo, "nope", {"record_id": "r1"}, None)),
    ):
        try:
            call()
        except KeyError:
            pass
        else:
            pytest.fail(f"{name} returned silently for an unknown build")

    alias_file.write_text("{corrupt json", encoding="utf-8")
    sis._cache.clear()
    for name, call in (
        ("registry_factory", lambda: sis.registry_factory(repo, "b1", None)),
        ("build_registry", lambda: sis.build_registry(repo, "b1", schema=None)),
        ("review_registry", lambda: sis.review_registry(repo, "b1", {"record_id": "r1"}, None)),
    ):
        try:
            call()
        except RuntimeError:
            pass
        else:
            pytest.fail(f"{name} proceeded alias-less with an unreadable alias file")


# --- NLP pack catalogues ------------------------------------------------------

_ADMIN_ENTRY = {
    "pack_id": "admin-test-pack", "language": "en", "engine": "booknlp",
    "files": [
        {"role": role, "filename": f"{role}.model",
         "url": f"https://example.com/{role}.model", "size": 10, "sha256": char * 64}
        for role, char in (("entity", "a"), ("coref", "b"), ("quote", "c"))
    ],
}


@pytest.fixture
def _models_dir(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("DOCUMENT_NLP_MODELS_DIR", str(tmp_path / "nlp-models"))
    models = tmp_path / "nlp-models"
    models.mkdir(parents=True, exist_ok=True)
    return models


def test_missing_catalogue_is_genuinely_empty_not_an_error(_models_dir: Path) -> None:
    """T31: no custom catalogue file is the empty outcome, distinct from unreadable."""
    from app import document_nlp_packs as packs

    entries = packs.catalog()
    assert entries and all(entry["origin"] == "builtin" for entry in entries)
    assert packs.catalog_diagnostics() == {"unreadable_previous": []}


def test_quarantine_record_survives_later_admin_writes(_models_dir: Path) -> None:
    """T31: an administrative write never destroys unreadable content silently.

    The corrupt content is quarantined verbatim inside the versioned catalogue
    and the record carries forward across later writes; the packs added after
    the failure are live in the catalogue.
    """
    from app import document_nlp_packs as packs

    custom = _models_dir / packs.CUSTOM_CATALOG
    custom.write_text("[corrupt custom catalog", encoding="utf-8")
    with pytest.raises(packs.CatalogReadError):
        packs.catalog()

    packs.add_custom_pack({**_ADMIN_ENTRY, "pack_id": "admin-test-pack-a"})
    packs.add_custom_pack({**_ADMIN_ENTRY, "pack_id": "admin-test-pack-b"})

    after = custom.read_text(encoding="utf-8")
    assert "corrupt" in after
    payload = json.loads(after)
    assert payload["version"] == packs.CUSTOM_CATALOG_VERSION
    assert [item["pack_id"] for item in payload["packs"]] == [
        "admin-test-pack-a", "admin-test-pack-b",
    ]
    assert len(payload["unreadable_previous"]) == 1
    record = payload["unreadable_previous"][0]
    assert "corrupt" in record["raw_content"] and record["truncated"] is False

    custom_ids = {item["pack_id"] for item in packs.catalog()
                  if item["origin"] == "custom"}
    assert custom_ids == {"admin-test-pack-a", "admin-test-pack-b"}
    assert len(packs.catalog_diagnostics()["unreadable_previous"]) == 1


def test_remove_refuses_an_unreadable_catalogue(_models_dir: Path) -> None:
    """T31: removal from an unreadable catalogue fails instead of overwriting it."""
    from app import document_nlp_packs as packs

    custom = _models_dir / packs.CUSTOM_CATALOG
    corrupt = "[corrupt custom catalog"
    custom.write_text(corrupt, encoding="utf-8")
    with pytest.raises(packs.CatalogReadError):
        packs.remove_custom_pack("admin-test-pack")
    assert custom.read_text(encoding="utf-8") == corrupt


def test_add_refuses_when_unreadable_content_cannot_be_preserved(
    _models_dir: Path,
) -> None:
    """T31: when even the quarantine copy cannot be read, the write is refused.

    An unreadable file whose content cannot be copied out is never overwritten:
    the administrative decision waits until the file can be read.
    """
    from app import document_nlp_packs as packs

    custom = _models_dir / packs.CUSTOM_CATALOG
    custom.write_text(json.dumps([_ADMIN_ENTRY]), encoding="utf-8")
    restore = _unreadable(custom)
    try:
        with pytest.raises(packs.CatalogReadError, match="refusing to overwrite"):
            packs.add_custom_pack({**_ADMIN_ENTRY, "pack_id": "admin-test-pack-x"})
    finally:
        restore()
    assert [item["pack_id"] for item in packs.catalog()
            if item["origin"] == "custom"] == ["admin-test-pack"]


def test_corrupt_spacy_catalogue_raises_but_missing_is_empty(
    tmp_path: Path, monkeypatch,
) -> None:
    """T31: the bundled catalogue follows the same contract as the custom one."""
    from app import document_nlp_packs as packs

    spacy_file = tmp_path / "spacy.json"
    monkeypatch.setattr(packs, "SPACY_CATALOG_FILE", spacy_file)
    spacy_file.write_text("[corrupt spacy catalog", encoding="utf-8")
    with pytest.raises(packs.CatalogReadError):
        packs.catalog()
    spacy_file.unlink()
    entries = packs.catalog()
    assert entries and all(entry["origin"] == "builtin" for entry in entries)


# --- Research retrieval: semantic-route fallback in both directions ----------

_RECORD = {"record_id": "r1", "work": "Synthetic Work",
           "document_author": "Synthetic Author", "year": 2020,
           "page_start": 1, "text": "Synthetic passage."}


def _run_request(search_types: list[str]):
    from app.models import RAGRunRequest

    return RAGRunRequest(
        prompt="Synthetic probe?", pipeline_id="research.current", pipeline_version=1,
        source_collection="corpus", locales=["en"],
        search_types=search_types, k=1, fetch_k=1,
        reranker="none", query_decomposition=False, model=None,
    )


class _BrokenSemanticStore:
    """A precomputed-vector collection cannot embed a query; lexical still serves."""

    def list_stores(self) -> list[dict[str, Any]]:
        return [{"name": "corpus", "count": 1, "collection_role": "general",
                 "language_codes": ["en"]}]

    def semantic_candidates(self, name, query, limit, **kwargs):
        raise ValueError("collection has no query embeddings (precomputed vectors)")

    def lexical_search(self, name, query, limit, **kwargs):
        return [{"id": "row-1", "record": dict(_RECORD), "distance": None,
                 "relevance": 0.8}]


class _HealthySemanticStore(_BrokenSemanticStore):
    def semantic_candidates(self, name, query, limit, **kwargs):
        return [{"id": "row-1", "record": dict(_RECORD), "distance": 0.2,
                 "relevance": None}]


def test_semantic_failure_without_a_lexical_route_stays_a_failure() -> None:
    """T31: with no lexical route to absorb it, the semantic failure raises.

    A failed semantic route may never present a run as complete: when no
    fallback route was requested, the original failure surfaces.
    """
    from app.rag import run_rag_pipeline

    with pytest.raises(ValueError, match="precomputed vectors"):
        run_rag_pipeline(_run_request(["similarity"]), _BrokenSemanticStore(),
                         stop_after_context=True)


def test_healthy_semantic_run_records_no_fallback() -> None:
    """T31: the healthy outcome stays distinct — no fallback signal on a clean run."""
    from app.rag import run_rag_pipeline

    result = run_rag_pipeline(_run_request(["similarity"]), _HealthySemanticStore(),
                              stop_after_context=True)
    assert result["retrieval"]["semantic_route_fallbacks"] == []
    retrieval_stage = next(stage for stage in result["stages"]
                           if stage["name"] == "retrieval")
    assert retrieval_stage["detail"]["semantic_route_fallbacks"] == []
    assert not any("semantic" in warning.lower()
                   for warning in result["warnings"])


def test_fallback_records_requested_versus_effective_routes() -> None:
    """T31: the retained run record distinguishes requested from effective routes.

    The summary and the retrieval stage detail carry the structured fallback
    record: which collection failed, which routes were requested, which route
    actually served, and the bounded cause — never a claim that similarity ran.
    """
    from app.rag import run_rag_pipeline

    result = run_rag_pipeline(_run_request(["similarity", "lexical"]),
                              _BrokenSemanticStore(), stop_after_context=True)
    fallbacks = result["retrieval"]["semantic_route_fallbacks"]
    assert len(fallbacks) == 1
    record = fallbacks[0]
    assert record["collection"] == "corpus"
    assert record["status"] == "failed"
    assert record["requested_routes"] == ["similarity"]
    assert record["effective_routes"] == ["lexical"]
    assert record["error_type"] == "ValueError"
    assert "precomputed vectors" in record["reason"]
    retrieval_stage = next(stage for stage in result["stages"]
                           if stage["name"] == "retrieval")
    assert retrieval_stage["detail"]["semantic_route_fallbacks"] == fallbacks
    assert retrieval_stage["detail"]["requested_search_types"] == ["similarity", "lexical"]
    assert result["retrieval"]["requested_search_types"] == ["similarity", "lexical"]