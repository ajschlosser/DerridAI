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

"""Record-centred semantic maps and node walks over the derived Semantic Content Graph."""

from __future__ import annotations

import hashlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

try:
    import chromadb  # type: ignore  # noqa: F401
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.SimpleNamespace()

from app.config import APP_VERSION
from app.corpus import corpus_build_manager as cbm
from app.corpus import corpus_builder as cb
from app.corpus import corpus_repository as corpus_repository_module
from app.nlp_annotations import ANNOTATION_VERSION, _engine_version, text_digest
from app.persistence import SQLiteSystemRepository
from app.record_semantic_map import (
    build_semantic_map_projections,
    record_semantic_map,
    semantic_index,
    semantic_node_neighborhood,
)
from app.reviewer_context import current_reviewer
from app.semantic_content_graph import (
    build_semantic_content_graph,
    document_entity_node_id,
)
from app.semantic_identity import SEMANTIC_IDENTITY_VERSION


def _terms(text: str, *spans: tuple[str, str, str]) -> dict:
    terms = []
    for surface, source, tag in spans:
        start = text.index(surface)
        terms.append({"start": start, "end": start + len(surface), "text": surface, "source": source, "tag": tag})
    # A stored annotation is only served when its version, text binding
    # (digest and full length), and computation identity are current,
    # exactly as annotate_record stores it.
    return {
        "status": "ok",
        "version": ANNOTATION_VERSION,
        "engine": "spacy",
        "engine_version": _engine_version(),
        "semantic_identity_version": SEMANTIC_IDENTITY_VERSION,
        "text_sha256": text_digest(text),
        "text_length": len(text),
        "fields": {},
        "terms": terms,
    }


def _records():
    rows = [
        {
            "record_id": "r1",
            "text": "Heidegger questions presence and the trace.",
            "persons": ["Heidegger"],
            "concepts": ["presence", "trace"],
            "position_holder": "Heidegger",
            "target": "presence",
            "stance": "questions",
        },
        {"record_id": "r2", "text": "Presence again, with Heidegger.", "persons": ["Heidegger"], "concepts": ["presence"]},
        {"record_id": "r3", "text": "The trace is not presence.", "concepts": ["presence", "trace"]},
        {"record_id": "r4", "text": "Unrelated remark on writing.", "concepts": ["writing"]},
        {"record_id": "r5", "text": "Heidegger, briefly.", "persons": ["Heidegger"]},
    ]
    for row in rows:
        row["record_revision"] = 1
    return rows


def _map(records, record_id, analysis=None):
    graph = build_semantic_content_graph(records, analysis or {"profile": "scholarly"})
    return graph, record_semantic_map(graph, records, record_id, analysis=analysis)


def test_record_map_separates_in_record_relations_from_outward_ones_and_ranks_links():
    records = _records()
    graph, result = _map(records, "r1")
    local = {node["label"] for node in result["nodes"] if node["local"]}
    assert local == {"Heidegger", "presence", "trace"}
    in_record = [edge for edge in result["edges"] if edge["in_record"]]
    assert {edge["predicate"] for edge in in_record} == {"questions", "co_occurs"}
    semantic = next(edge for edge in in_record if edge["predicate"] == "questions")
    assert semantic["relation_kind"] == "semantic" and semantic["supporting_fields"]
    # r4 shares nothing. r3 and r2 both share "presence", but r3's other shared node
    # ("trace") is rarer than r2's ("Heidegger"), so it ranks first.
    linked = [row["record_id"] for row in result["linked_records"]]
    assert linked == ["r3", "r2", "r5"]
    assert {node["label"] for node in result["linked_records"][0]["shared_nodes"]} == {"presence", "trace"}
    assert all(row["preview"] for row in result["linked_records"])
    with pytest.raises(KeyError):
        record_semantic_map(graph, records, "missing")


def test_walking_a_node_reaches_every_record_it_takes_part_in():
    records = _records()
    # In r1 Heidegger is only the position holder, not an indexed person; the walk
    # still reaches r1 through the relation he takes part in.
    records[0].pop("persons")
    graph = build_semantic_content_graph(records, {"profile": "scholarly"})
    heidegger = next(node for node in graph["nodes"] if node["label"] == "Heidegger")
    assert "r1" not in heidegger["record_ids"]
    walk = semantic_node_neighborhood(graph, records, heidegger["id"])
    assert [row["record_id"] for row in walk["records"]] == ["r1", "r2", "r5"]
    assert walk["edges"][0]["relation_kind"] == "semantic"  # semantic relations lead
    presence = next(node for node in walk["nodes"] if node["label"] == "presence")
    onward = semantic_node_neighborhood(graph, records, presence["id"])
    assert [row["record_id"] for row in onward["records"]] == ["r1", "r2", "r3"]
    with pytest.raises(KeyError):
        semantic_node_neighborhood(graph, records, "person:missing")


def test_pos_and_ner_terms_join_existing_nodes_or_link_records_by_surface_form():
    records = _records()
    records[0]["nlp_candidates"] = _terms(records[0]["text"], ("Heidegger", "ner", "PERSON"), ("trace", "pos", "NOUN"))
    records[3]["text"] = "Unrelated remark on the trace of writing."
    records[3]["nlp_candidates"] = _terms(records[3]["text"], ("remark", "pos", "NOUN"))
    graph, result = _map(records, "r1")
    mentions = {item["text"]: item for item in result["mentions"]}
    heidegger = next(node for node in result["nodes"] if node["label"] == "Heidegger")
    assert mentions["Heidegger"]["node_id"] == heidegger["id"] and mentions["Heidegger"]["layer"] == "ner"
    assert not any(node["id"].startswith("term:") for node in result["nodes"])  # merged, not duplicated
    assert result["layers"]["terms"]["status"] == "ok"
    for item in result["mentions"]:
        assert records[0]["text"][item["start"]:item["end"]] == item["text"]

    records[1]["nlp_candidates"] = _terms(records[1]["text"], ("again", "pos", "NOUN"))
    records[2]["nlp_candidates"] = _terms(records[2]["text"], ("The trace", "pos", "NOUN"))
    records[3]["nlp_candidates"] = _terms(records[3]["text"], ("remark", "pos", "NOUN"))
    records[0]["nlp_candidates"] = _terms(records[0]["text"], ("questions", "pos", "NOUN"))
    records[1]["text"] = "Heidegger questions presence, again."
    records[1]["nlp_candidates"] = _terms(records[1]["text"], ("questions", "pos", "NOUN"))
    _, result = _map(records, "r1")
    term = next(node for node in result["nodes"] if node["label"] == "questions")
    assert term["type"] == "term" and term["id"].startswith("term:term:") and term["tags"] == ["NOUN"]
    walk = semantic_node_neighborhood(build_semantic_content_graph(records, {}), records, term["id"])
    assert [row["record_id"] for row in walk["records"]] == ["r1", "r2"] and walk["edges"] == []


def test_numeric_record_ner_terms_do_not_become_map_entities():
    text = "Derrida published 3 essays in 1972."
    records = [
        {
            "record_id": "r1",
            "record_revision": 1,
            "text": text,
            "nlp_candidates": _terms(
                text,
                ("Derrida", "ner", "PERSON"),
                ("3", "ner", "CARDINAL"),
                ("1972", "ner", "DATE"),
            ),
        }
    ]

    _, result = _map(records, "r1")

    labels = {node["label"] for node in result["nodes"]}
    assert "Derrida" in labels
    assert "3" not in labels
    assert "1972" not in labels
    assert {mention["text"] for mention in result["mentions"]} == {"Derrida"}


def test_stale_term_and_document_layers_are_reported_not_projected():
    records = _records()
    records[0]["nlp_candidates"] = _terms(records[0]["text"], ("trace", "pos", "NOUN"))
    records[0]["document_intelligence"] = {
        "status": "ok",
        "record_text_sha256": hashlib.sha256(records[0]["text"].encode("utf-8")).hexdigest(),
        "entities": [{"entity_id": "c1", "label": "Martin Heidegger", "text": "Heidegger", "entity_type": "PERSON", "start": 0, "end": 9}],
    }
    records[0]["text"] = "Heidegger questions presence and the trace, edited."
    _, result = _map(records, "r1")
    assert result["layers"]["terms"]["status"] == "stale"
    assert result["layers"]["document_intelligence"]["status"] == "stale"
    assert result["mentions"] == []
    records[1]["nlp_candidates"] = {"status": "unavailable", "reason": "model_not_installed"}
    _, other = _map(records, "r2")
    assert other["layers"]["terms"]["status"] == "unavailable"


def test_document_intelligence_mentions_resolve_to_their_cluster_nodes():
    text = "Levinas speaks. Derrida answers."
    records = [{"record_id": "r1", "record_revision": 1, "text": text}]
    analysis = {
        "status": "ok",
        "profile": "scholarly",
        "provider": "booknlp",
        "record_spans": [{"record_id": "r1", "start": 0, "end": len(text)}],
        "entity_clusters": [{"cluster_id": "c1", "canonical": "Emmanuel Levinas", "aliases": ["Levinas"], "entity_type": "PERSON"}],
        "entities": [{"cluster_id": "c1", "start_char": 0, "end_char": 7, "text": "Levinas"}],
    }
    records[0]["document_intelligence"] = {
        "status": "ok",
        "provider": "booknlp",
        "record_text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "entities": [{"entity_id": "c1", "label": "Emmanuel Levinas", "text": "Levinas", "entity_type": "PERSON", "start": 0, "end": 7}],
        "quotations": [{"start": 0, "end": 15, "speaker_entity_id": "c1", "speaker": "Emmanuel Levinas", "text": "Levinas speaks."}],
    }
    _, result = _map(records, "r1", analysis)
    node_id = document_entity_node_id("c1", "Emmanuel Levinas")
    assert result["layers"]["document_intelligence"]["status"] == "ok"
    assert {(item["layer"], item["node_id"]) for item in result["mentions"]} == {("entity", node_id), ("quotation", node_id)}
    assert next(node for node in result["nodes"] if node["id"] == node_id)["local"] is True


def _manager(tmp_path: Path):
    repo = cb.PdfCorpusRepository(tmp_path / "repo")
    build = repo.create_build({
        "asset_id": "a", "source_sha256": "x", "source_filename": "x.pdf", "source_page_count": 1, "source_block_count": 1,
        "schema_version": cb.SCHEMA_VERSION, "profile_id": cb.PROFILE_VERSION, "profile_version": 11, "app_version": APP_VERSION,
        "provider": "ollama", "model": "m", "request": {},
    })
    return cb.PdfCorpusBuildManager(repo), repo, build["build_id"]


def test_materialization_reuses_one_index_for_record_node_and_work_views():
    records = _records()
    for row in records:
        row["work"] = "Margins of Philosophy"
    graph = build_semantic_content_graph(records, {"profile": "scholarly"})

    record_maps, node_maps, work_maps = build_semantic_map_projections(
        graph,
        records,
        analysis={"profile": "scholarly"},
    )

    assert set(record_maps) == {row["record_id"] for row in records}
    presence = next(node for node in graph["nodes"] if node["label"] == "presence")
    assert node_maps[presence["id"]]["total_records"] == 3
    work = work_maps["Margins of Philosophy"]
    assert work["record_count"] == len(records)
    r1 = next(source for source in work["sources"] if source["id"] == "r1")
    assert {"presence", "trace"} <= set(r1["concepts"])
    assert "Heidegger" in r1["persons"]


def test_hot_record_map_reads_do_not_reload_or_rewalk_the_build(
    tmp_path,
    monkeypatch,
):
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    rows = _records()
    for row in rows:
        row["work"] = "Speech and Phenomena"
    repo.save_records(build_id, rows)

    first = manager.record_semantic_map(build_id, "r1")
    assert first["record_id"] == "r1"
    assert store.semantic_map_state(build_id)["dirty"] is False

    def unexpected_full_load(_build_id):
        raise AssertionError("hot semantic-map read reloaded the complete build")

    monkeypatch.setattr(repo, "load_records", unexpected_full_load)
    second = manager.record_semantic_map(build_id, "r2")
    assert second["record_id"] == "r2"

    projection = store.get_semantic_map_projection(
        "record",
        "r2",
        build_id,
        audience="",
    )
    assert projection is not None
    assert projection["generation"] == store.semantic_map_state(build_id)["generation"]


def test_graph_overview_defers_record_node_and_work_projection_indexing(
    tmp_path,
    monkeypatch,
):
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())

    view = manager.semantic_content_graph_view(build_id)
    assert view["kind"] == "semantic_content_graph_view"
    graph_row = store.get_semantic_map_projection(
        "graph",
        build_id,
        build_id,
        audience="",
    )
    assert graph_row is not None
    # The overview must not pre-materialize secondary scopes.
    assert store.get_semantic_map_projection(
        "record",
        "r1",
        build_id,
        audience="",
    ) is None

    def unexpected_graph_rebuild(*_args, **_kwargs):
        raise AssertionError("secondary projection rebuilt the already-current graph")

    monkeypatch.setattr(cbm, "build_semantic_content_graph", unexpected_graph_rebuild)
    assert manager.record_semantic_map(build_id, "r1")["record_id"] == "r1"
    # One Record read expands exactly its own row: no other Record, node, or
    # Work projection may be bulk-written behind it.
    assert store.get_semantic_map_projection(
        "record",
        "r2",
        build_id,
        audience="",
    ) is None
    node_id = next(
        node["id"]
        for node in graph_row["payload"].get("nodes") or []
        if isinstance(node, dict) and node.get("id")
    )
    assert store.get_semantic_map_projection(
        "node",
        node_id,
        build_id,
        audience="",
    ) is None


def test_a_second_reviewer_cannot_read_a_sealed_value_through_the_record_map(tmp_path):
    manager, repo, build_id = _manager(tmp_path)
    rows = _records()
    rows[0]["second_opinion"] = {"position_holder": {"first_reviewer": "user-1"}}
    rows[0]["position_holder"] = "Sealed Holder"
    rows[1]["persons"] = ["Heidegger"]
    repo.save_records(build_id, rows)
    token = current_reviewer.set("user-2")
    try:
        theirs = manager.record_semantic_map(build_id, "r1")
        heidegger = next(node for node in theirs["nodes"] if node["label"] == "Heidegger")
        walked = manager.semantic_graph_node(build_id, heidegger["id"])
    finally:
        current_reviewer.reset(token)
    assert "Sealed Holder" not in json.dumps(theirs) and "Sealed Holder" not in json.dumps(walked)
    token = current_reviewer.set("user-1")
    try:
        mine = manager.record_semantic_map(build_id, "r1")
    finally:
        current_reviewer.reset(token)
    assert "Sealed Holder" in json.dumps(mine)
    with pytest.raises(KeyError):
        manager.record_semantic_map(build_id, "nope")


def test_a_warm_semantic_map_does_not_reload_or_rebuild_until_records_change(tmp_path, monkeypatch):
    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())
    before = manager.record_semantic_map(build_id, "r1")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("an unchanged build must be served from the cached graph")

    monkeypatch.setattr(repo, "load_records", forbidden)
    monkeypatch.setattr(cbm, "build_semantic_content_graph", forbidden)
    assert manager.record_semantic_map(build_id, "r1")["record_id"] == "r1"
    manager.semantic_content_graph_view(build_id)

    monkeypatch.undo()
    rows = _records()
    rows[1]["text"] = "Zebra crossing again, with Heidegger."
    repo.save_records(build_id, rows)
    after = manager.record_semantic_map(build_id, "r1")
    # The edited Record's new text must be visible: a stale cached index or
    # graph could not serve this linked preview.
    r2_entry = next(row for row in after["linked_records"] if row["record_id"] == "r2")
    assert r2_entry["preview"] == "Zebra crossing again, with Heidegger."
    assert before != after


def test_a_generation_race_surfaces_as_unavailable_never_as_missing(tmp_path, monkeypatch):
    """A writer that keeps advancing the generation is a retryable conflict, not a 404."""
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())
    manager.record_semantic_map(build_id, "r1")  # warm: a row exists and is clean

    real_materialize = manager._materialize_semantic_projections

    def racing_materialize(target, **kwargs):
        result = real_materialize(target, **kwargs)
        # A concurrent writer lands between materialization and validation.
        store.mark_semantic_map_dirty(target, reason="test-race")
        return result

    monkeypatch.setattr(manager, "_materialize_semantic_projections", racing_materialize)
    store.mark_semantic_map_dirty(build_id, reason="test-start")
    with pytest.raises(cb.SemanticProjectionUnavailable):
        manager.record_semantic_map(build_id, "r1")


def test_an_unknown_record_is_still_a_missing_scope_not_a_race(tmp_path, monkeypatch):
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())
    with pytest.raises(KeyError):
        manager.record_semantic_map(build_id, "no-such-record")


def test_an_unknown_scope_read_does_not_strand_the_build_dirty(tmp_path, monkeypatch):
    """A 404 for a deleted scope must not force every later read to rebuild the graph."""
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())
    with pytest.raises(KeyError):
        manager.record_semantic_map(build_id, "no-such-record")

    # The graph rebuilt for the unknown read is complete and current; leaving
    # the build dirty would make every later read pay another rebuild.
    state = store.semantic_map_state(build_id)
    assert state["dirty"] is False
    graph_row = store.get_semantic_map_projection("graph", build_id, build_id, audience="")
    assert graph_row is not None
    assert int(graph_row["generation"]) == int(state["generation"])

    def unexpected_rebuild(*_args, **_kwargs):
        raise AssertionError("a later read rebuilt an already-current graph")

    monkeypatch.setattr(cbm, "build_semantic_content_graph", unexpected_rebuild)
    assert manager.record_semantic_map(build_id, "r1")["record_id"] == "r1"


def test_a_cold_record_read_loads_the_build_only_once(tmp_path, monkeypatch):
    """The graph rebuild's Records/analysis feed the scope expansion; no second load."""
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())

    loads = []
    real_load = repo.load_records

    def counting_load(target):
        loads.append(target)
        return real_load(target)

    monkeypatch.setattr(repo, "load_records", counting_load)
    assert manager.record_semantic_map(build_id, "r1")["record_id"] == "r1"
    assert loads == [build_id]


def test_a_transient_race_recovers_on_the_second_attempt(tmp_path, monkeypatch):
    """A writer that lands once and settles must not fail the read."""
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())
    manager.record_semantic_map(build_id, "r1")  # warm: a row exists and is clean

    real_materialize = manager._materialize_semantic_projections
    state = {"landed": False}

    def settling_materialize(target, **kwargs):
        result = real_materialize(target, **kwargs)
        if not state["landed"]:
            state["landed"] = True
            # The writer lands once between materialization and validation...
            store.mark_semantic_map_dirty(target, reason="test-transient-race")
        return result

    monkeypatch.setattr(manager, "_materialize_semantic_projections", settling_materialize)
    store.mark_semantic_map_dirty(build_id, reason="test-start")
    # ...and the second attempt must serve the freshly written row.
    assert manager.record_semantic_map(build_id, "r1")["record_id"] == "r1"


def test_a_work_read_expands_only_that_works_row(tmp_path, monkeypatch):
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    rows = _records()
    for row in rows[:3]:
        row["work"] = "Margins of Philosophy"
    for row in rows[3:]:
        row["work"] = "Speech and Phenomena"
    repo.save_records(build_id, rows)

    payload = manager.work_semantic_map(build_id, "Margins of Philosophy")
    assert {source["id"] for source in payload["sources"]} == {"r1", "r2", "r3"}
    written = store.get_semantic_map_projection(
        "work", "Margins of Philosophy", build_id, audience=""
    )
    assert written is not None
    # The row's work column carries the normalized key the sources were
    # grouped under, not the raw request string.
    assert written["work"] == "Margins of Philosophy"
    # The sibling Work must not be bulk-materialized behind the requested one.
    assert (
        store.get_semantic_map_projection("work", "Speech and Phenomena", build_id, audience="")
        is None
    )

    with pytest.raises(KeyError):
        manager.work_semantic_map(build_id, "No Such Work")


def test_work_source_matches_the_bulk_projection_for_every_work():
    """The scoped Work read serves exactly the row the bulk projection builds."""
    records = _records()
    for row in records[:3]:
        row["work"] = "Margins of Philosophy"
    for row in records[3:]:
        row["work"] = "Speech and Phenomena"
    records.append({
        "record_id": "r6", "record_revision": 1,
        "text": "An unattributed remark.", "concepts": ["writing"],
    })
    graph = build_semantic_content_graph(records, {"profile": "scholarly"})
    index = semantic_index(graph, records)
    bulk = index.work_sources()
    assert set(bulk) == {"Margins of Philosophy", "Speech and Phenomena"}
    assert hasattr(index, "work_source"), (
        "a single Work read must project only that Work, not every Work"
    )
    for work in bulk:
        assert index.work_source(work) == bulk[work]
    # An unknown or unattributed-work request stays a miss, not an empty row.
    assert index.work_source("No Such Work") is None


def test_a_work_read_computes_only_that_works_projections(tmp_path, monkeypatch):
    """One Work read must not project every Work of the corpus behind it.

    A book-sized corpus carries thousands of Records across many Works;
    expanding the bulk projection for a single click serialized all of it.
    """
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    rows = _records()
    for row in rows[:3]:
        row["work"] = "Margins of Philosophy"
    for row in rows[3:]:
        row["work"] = "Speech and Phenomena"
    repo.save_records(build_id, rows)

    from app.record_semantic_map import _SemanticIndex

    assert hasattr(_SemanticIndex, "_work_source_entry"), (
        "a single Work read must project only that Work, not every Work"
    )
    projected: list[str] = []
    original = _SemanticIndex._work_source_entry

    def counting(self, record_id):
        projected.append(record_id)
        return original(self, record_id)

    monkeypatch.setattr(_SemanticIndex, "_work_source_entry", counting)
    payload = manager.work_semantic_map(build_id, "Margins of Philosophy")
    assert {source["id"] for source in payload["sources"]} == {"r1", "r2", "r3"}
    # Only the requested Work's Records were projected, in the same order
    # the bulk path uses.
    assert projected == ["r1", "r2", "r3"]


def test_a_reassigned_record_moves_between_work_projections(tmp_path, monkeypatch):
    """Moving a Record between Works moves its contribution with it."""
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    rows = _records()
    rows[0]["work"] = "Margins of Philosophy"
    for row in rows[1:]:
        row["work"] = "Speech and Phenomena"
    repo.save_records(build_id, rows)

    before = manager.work_semantic_map(build_id, "Margins of Philosophy")
    assert [source["id"] for source in before["sources"]] == ["r1"]

    # Every Record moves to the sibling Work. The save advances the
    # generation, so the first Work's stored row can no longer be served.
    rows = _records()
    for row in rows:
        row["work"] = "Speech and Phenomena"
    repo.save_records(build_id, rows)

    with pytest.raises(KeyError):
        manager.work_semantic_map(build_id, "Margins of Philosophy")
    after = manager.work_semantic_map(build_id, "Speech and Phenomena")
    assert [source["id"] for source in after["sources"]] == ["r1", "r2", "r3", "r4", "r5"]


def test_a_node_read_expands_only_that_nodes_row(tmp_path, monkeypatch):
    import app.system_store as system_store_module

    system_repository = SQLiteSystemRepository(tmp_path / "system.sqlite3")
    monkeypatch.setattr(system_store_module, "system_repository", system_repository)
    store = system_store_module.SystemStore()
    monkeypatch.setattr(cbm, "system_store", store)
    monkeypatch.setattr(corpus_repository_module, "system_store", store)

    manager, repo, build_id = _manager(tmp_path)
    repo.save_records(build_id, _records())
    graph = manager.semantic_content_graph(build_id)
    presence = next(node for node in graph["nodes"] if node["label"] == "presence")
    heidegger = next(node for node in graph["nodes"] if node["label"] == "Heidegger")

    walk = manager.semantic_graph_node(build_id, presence["id"])
    assert walk["node"]["id"] == presence["id"]
    assert walk["total_records"] == 3
    assert (
        store.get_semantic_map_projection("node", presence["id"], build_id, audience="")
        is not None
    )
    assert (
        store.get_semantic_map_projection("node", heidegger["id"], build_id, audience="")
        is None
    )


def test_the_rerun_endpoint_maps_projection_contention_to_unavailable(monkeypatch):
    """The rerun ends with a graph read: contention there is retryable, not missing."""
    from app.routers import corpus_semantics as corpus_routes
    from fastapi import HTTPException

    class ContendingBuilds:
        def rerun_document_intelligence(self, build_id):
            raise cb.SemanticProjectionUnavailable(build_id, "graph", build_id)

    monkeypatch.setattr(corpus_routes, "pdf_corpus_builds", ContendingBuilds())
    with pytest.raises(HTTPException) as excinfo:
        corpus_routes.rerun_pdf_corpus_document_intelligence("b1")
    assert excinfo.value.status_code == 503
    assert "retry" in str(excinfo.value.detail)
