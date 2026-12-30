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

"""Corpus semantic-projection endpoints: the retained Document
Intelligence read and its rerun, the bounded semantic content graph
(overview, one entity's neighbourhood, and graph walking), and the
semantic maps of a build record, a published record, and a Work —
including the only /api/records/* and /api/works/* routes in the API.

Published-record and Work reads resolve provenance through system
store, so they stay reachable after publication strips the build id.

Part of the corpus-router decomposition; the corpus façade composes this
router with the other per-workspace routers. Every URL here is unchanged
from the single-module router it came from — see
tests/test_corpus_route_table.py for the pin.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ..celf_queries import document_intelligence_reads as intelligence_reads
from ..celf_queries.access import AccessContext, NotFound
from ..corpus.corpus_builder import SemanticProjectionUnavailable, pdf_corpus_builds
from ..http_auth import require_admin
from ..system_store import system_store

# No tags here on purpose: the corpus façade's APIRouter carries
# tags=["corpus-builder"], and FastAPI applies those to every route as it
# includes this router. Adding tags here would duplicate them in OpenAPI.
router = APIRouter()


@router.get("/api/pdf/corpus-builds/{build_id}/document-intelligence")
def get_pdf_corpus_document_intelligence(build_id: str, request: Request) -> dict[str, Any]:
    """Retained derived linguistic-analysis run for inspection and reproducibility."""
    access = AccessContext.for_user(require_admin(request))
    try:
        value = intelligence_reads.build_document_intelligence(
            access,
            build_id,
            builds_service=pdf_corpus_builds,
        )
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if value is None:
        raise HTTPException(
            status_code=404,
            detail="Document intelligence has not run for this build.",
        )
    return value


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-content-graph")
def get_pdf_corpus_semantic_content_graph(build_id: str) -> dict[str, Any]:
    """Current reviewer-safe semantic graph rebuilt from the latest Record revisions."""
    try:
        return pdf_corpus_builds.semantic_content_graph(build_id)
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-content-graph/view")
def get_pdf_corpus_semantic_content_graph_view(
    build_id: str,
    q: str = Query("", max_length=200),
    types: list[str] = Query(default_factory=list),
    relation_kind: str = Query("all", pattern="^(all|semantic|observational)$"),
    focus: str = Query("", max_length=200),
    node_limit: int = Query(80, ge=1, le=250),
    edge_limit: int = Query(400, ge=0, le=1200),
    min_mentions: int = Query(0, ge=0),
    index_offset: int = Query(0, ge=0),
    index_limit: int = Query(50, ge=1, le=200),
    index_sort: str = Query("mentions", pattern="^(mentions|label|degree|records)$"),
) -> dict[str, Any]:
    """Bounded, ranked view of the semantic graph (overview or one entity's neighbourhood).

    Large corpora can hold tens of thousands of entities; clients receive a capped
    slice, facet counts, and a paged index, with truncation reported explicitly.
    """
    try:
        return pdf_corpus_builds.semantic_content_graph_view(
            build_id,
            query=q,
            types=types,
            relation_kind=relation_kind,
            focus=focus,
            node_limit=node_limit,
            edge_limit=edge_limit,
            min_mentions=min_mentions,
            index_offset=index_offset,
            index_limit=index_limit,
            index_sort=index_sort,
        )
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc


@router.get("/api/pdf/corpus-builds/{build_id}/records/{record_id}/semantic-map")
def get_pdf_corpus_record_semantic_map(build_id: str, record_id: str) -> dict[str, Any]:
    """Reviewer-safe semantic map of one Record and the Records it shares nodes with."""
    try:
        return pdf_corpus_builds.record_semantic_map(build_id, record_id)
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build or record not found") from exc


@router.get("/api/records/{record_id}/semantic-map")
def get_record_semantic_map(record_id: str) -> dict[str, Any]:
    """Read or materialize the semantic map associated with a published Record.

    Missing historical provenance produces a valid empty map instead of a
    "map not available" failure. Records with provenance materialize and persist
    their current projection on first access.
    """
    build_id = system_store.get_record_build_id(record_id)
    if build_id:
        try:
            return pdf_corpus_builds.record_semantic_map(build_id, record_id)
        except SemanticProjectionUnavailable as exc:
            # Rebuild contention is retryable; it is not "no relationships derived".
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except KeyError:
            pass
    return {
        "version": 1,
        "kind": "record_semantic_map",
        "record_id": record_id,
        "record_revision": 0,
        "record_text_sha256": "",
        "layers": {
            "document_intelligence": {"status": "missing"},
            "terms": {"status": "missing"},
        },
        "mentions": [],
        "nodes": [],
        "edges": [],
        "linked_records": [],
        "summary": {
            "local_nodes": 0,
            "shown_local_nodes": 0,
            "neighbor_nodes": 0,
            "in_record_edges": 0,
            "outward_edges": 0,
            "linked_records": 0,
        },
        "epistemic_note": (
            "No semantic relationships have been derived for this Record yet. "
            "The map remains a valid empty derived projection."
        ),
    }


@router.get("/api/records/{record_id}/semantic-map-build")
def get_record_semantic_map_build(record_id: str) -> dict[str, Any]:
    """Resolve the build whose Document Intelligence covers a published Record.

    A published Record never carries `build_id` (it is stripped at publication);
    this looks up the provenance recorded when the build was published so the
    reviewer-safe semantic map endpoints above can still be reached by record_id.
    """
    return {"build_id": system_store.get_record_build_id(record_id)}


@router.get("/api/works/{work}/semantic-map-builds")
def get_work_semantic_map_builds(work: str) -> dict[str, Any]:
    """Resolve the build(s) whose Document Intelligence covers a Work's Records."""
    return {"build_ids": system_store.list_build_ids_for_work(work)}


@router.get("/api/works/{work}/semantic-map-records")
def get_work_semantic_map_records(work: str) -> dict[str, Any]:
    """Published Record IDs (with their builds) of a Work, so a Record's semantic map can be opened from the Work.

    IDs only: no text or metadata leaves here, so this is as safe for researchers as the build lookup above.
    """
    return {"records": system_store.list_records_for_work(work)}


@router.get("/api/works/{work}/semantic-map")
def get_work_semantic_map(work: str) -> dict[str, Any]:
    """Persisted visual Work map projected from the canonical semantic graph.

    The first request after an invalidation materializes System Data. Subsequent
    requests are indexed reads and do not rescan corpus Records or relationships.
    """
    rows = system_store.list_records_for_work(work, limit=500)
    records_by_build: dict[str, list[str]] = {}
    for row in rows:
        build_id = str(row.get("build_id") or "")
        record_id = str(row.get("record_id") or "")
        if build_id and record_id:
            records_by_build.setdefault(build_id, []).append(record_id)

    sources: list[dict[str, Any]] = []
    generations: dict[str, int] = {}
    for build_id, record_ids in records_by_build.items():
        payload: dict[str, Any] | None = None
        try:
            payload = pdf_corpus_builds.work_semantic_map(build_id, work)
        except SemanticProjectionUnavailable:
            # Rebuild contention: fall through to the per-Record derivation below.
            payload = None
        except KeyError:
            # Older records may have acquired their Work association at publication
            # even when the build-time Record lacked a work field. The Record
            # projections are still persisted; derive the same visual source
            # contract from their local canonical nodes.
            pass
        generations[build_id] = int(system_store.semantic_map_state(build_id).get("generation") or 0)
        if payload is not None:
            for source in payload.get("sources") or []:
                if isinstance(source, dict) and str(source.get("id") or "") in record_ids:
                    sources.append(source)
            continue

        for record_id in record_ids:
            try:
                record_map = pdf_corpus_builds.record_semantic_map(build_id, record_id)
            except SemanticProjectionUnavailable as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except KeyError:
                continue
            local_nodes = [
                node
                for node in record_map.get("nodes") or []
                if isinstance(node, dict) and node.get("local")
            ]
            sources.append({
                "id": record_id,
                "work": work,
                "concepts": sorted({
                    str(node.get("label") or "")
                    for node in local_nodes
                    if node.get("type") == "concept" and node.get("label")
                }, key=str.casefold),
                "topics": sorted({
                    str(node.get("label") or "")
                    for node in local_nodes
                    if node.get("type") == "topic" and node.get("label")
                }, key=str.casefold),
                "persons": sorted({
                    str(node.get("label") or "")
                    for node in local_nodes
                    if node.get("type") in {"person", "character"} and node.get("label")
                }, key=str.casefold),
            })

    deduped: dict[str, dict[str, Any]] = {}
    for source in sources:
        record_id = str(source.get("id") or "")
        key = record_id or json.dumps(source, sort_keys=True, ensure_ascii=False)
        deduped.setdefault(key, source)
    return {
        "state": "ready" if deduped else "empty",
        "kind": "work_semantic_map_sources",
        "work": work,
        "sources": list(deduped.values()),
        "record_count": len(deduped),
        "build_generations": generations,
    }


@router.get("/api/pdf/corpus-builds/{build_id}/semantic-content-graph/nodes/{node_id}")
def get_pdf_corpus_semantic_graph_node(build_id: str, node_id: str) -> dict[str, Any]:
    """One semantic-graph node with its relations and Records, for graph walking."""
    try:
        return pdf_corpus_builds.semantic_graph_node(build_id, node_id)
    except SemanticProjectionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build or graph node not found") from exc


@router.post("/api/pdf/corpus-builds/{build_id}/document-intelligence/rerun")
def rerun_pdf_corpus_document_intelligence(build_id: str) -> dict[str, Any]:
    """Refresh derived document NLP after text/topology review changes."""
    try:
        return pdf_corpus_builds.rerun_document_intelligence(build_id)
    except SemanticProjectionUnavailable as exc:
        # The rerun ends with a graph read; sustained write contention there is
        # a retryable conflict, and the saved analysis stays inspectable.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Corpus build not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
