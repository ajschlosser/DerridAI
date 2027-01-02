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

"""Build walkable instance graphs over cELF research objects."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from ..derridai_model import relationship_for
from ..locator_contract import AMBIGUOUS_OFFSETS, TIME, classify_span, locator_fields


def _stable_digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:12]


def _node_id(object_type: str, object_id: str) -> str:
    return f"{object_type}:{object_id}"


def _present(value: Any, *, limit: int = 120) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class ObjectGraphBuilder:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, dict[str, Any]] = {}

    def add_node(
        self,
        object_type: str,
        object_id: str,
        *,
        label: str,
        summary: str = "",
        materialization: str = "materialized",
        status: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        graph_id = _node_id(object_type, object_id)
        existing = self.nodes.get(graph_id)
        if existing is not None:
            existing_details = existing.get("details") if isinstance(existing.get("details"), dict) else {}
            existing["details"] = {
                **existing_details,
                **{key: value for key, value in (details or {}).items() if value not in (None, "", [])},
            }
            if not existing.get("summary") and summary:
                existing["summary"] = summary
            if existing.get("materialization") in {"reference", "derived_view"} and materialization not in {
                "reference",
                "derived_view",
            }:
                existing["materialization"] = materialization
            if not existing.get("status") and status:
                existing["status"] = status
            return graph_id
        self.nodes[graph_id] = {
            "id": graph_id,
            "object_type": object_type,
            "object_id": object_id,
            "label": label,
            "summary": summary,
            "materialization": materialization,
            "status": status,
            "details": details or {},
        }
        return graph_id

    def add_edge(
        self,
        source: str,
        target: str,
        *,
        relation: str | None = None,
        inverse_relation: str | None = None,
        normative: bool | None = None,
        source_cardinality: str | None = None,
        target_cardinality: str | None = None,
        profile: str | None = None,
        status: str | None = None,
    ) -> None:
        source_type = self.nodes[source]["object_type"]
        target_type = self.nodes[target]["object_type"]
        registry = relationship_for(source_type, target_type)
        resolved_relation = relation or (registry or {}).get("relation") or "related to"
        resolved_inverse = inverse_relation or (registry or {}).get("inverse_relation") or "related from"
        edge_id = f"{source}|{resolved_relation}|{target}"
        self.edges[edge_id] = {
            "id": edge_id,
            "source": source,
            "target": target,
            "relation": resolved_relation,
            "inverse_relation": resolved_inverse,
            "normative": bool((registry or {}).get("normative")) if normative is None else normative,
            "source_cardinality": source_cardinality or (registry or {}).get("source_cardinality"),
            "target_cardinality": target_cardinality or (registry or {}).get("target_cardinality"),
            "profile": profile or (registry or {}).get("profile"),
            "status": status,
        }

    def payload(self, root_id: str) -> dict[str, Any]:
        return {
            "specification_version": "1.0",
            "root_id": root_id,
            "nodes": list(self.nodes.values()),
            "edges": list(self.edges.values()),
        }


def _span_locator(span: dict[str, Any], source_document_id: str) -> dict[str, Any]:
    """Project one source span onto the shared locator contract.

    The coordinate system is decided by the contract, not by which keys
    happen to be present: a time-marked span is located by seconds and
    speaker — its legacy navigation page index and generic ``start``/``end``
    values are never presented as PDF pages or character offsets. Explicit
    character keys stay character offsets, physical pages and printed
    labels stay separate axes, and a historical generic pair no marker
    resolves carries a review marker instead of being consumed as either
    axis (R08).
    """
    unit_ids = list(span.get("source_unit_ids") or [])
    for key in ("source_unit_id", "block_id"):
        value = str(span.get(key) or "").strip()
        if value:
            unit_ids.append(value)
    normalized_unit_ids = sorted(dict.fromkeys(str(value).strip() for value in unit_ids if str(value).strip()))
    locator = {
        "source_document_id": str(span.get("source_document_id") or source_document_id),
        "source_span_id": span.get("source_span_id"),
        "source_unit_ids": normalized_unit_ids,
        **locator_fields(span),
    }
    if classify_span(span) == TIME:
        locator["speaker"] = span.get("speaker")
    return locator


def _span_identity(locator: dict[str, Any]) -> str:
    explicit = str(locator.get("source_span_id") or "").strip()
    if explicit:
        return explicit
    unit_ids = locator.get("source_unit_ids") or []
    if unit_ids:
        return _stable_digest({
            "source_document_id": locator.get("source_document_id"),
            "source_unit_ids": unit_ids,
        })
    return _stable_digest(locator)


def _add_span(
    graph: ObjectGraphBuilder,
    span: dict[str, Any],
    *,
    source_document_id: str,
    materialization: str,
) -> str:
    locator = _span_locator(span, source_document_id)
    span_id = _span_identity(locator)
    if locator.get("locator_review") == AMBIGUOUS_OFFSETS:
        # The span carries historical offsets no marker resolves. Surface the
        # review need instead of presenting a guessed coordinate system.
        summary = "Source offsets need review"
    elif locator.get("locator_kind") == TIME and locator.get("time_start") not in (None, ""):
        summary = f"Time {locator.get('time_start')}–{locator.get('time_end')} s"
    else:
        pages = locator.get("printed_page_start") or locator.get("physical_page_start")
        summary = f"Page {pages}" if pages not in (None, "") else "Documentary source region"
    return graph.add_node(
        "SourceSpan",
        span_id,
        label=f"Source span {span_id}",
        summary=summary,
        materialization=materialization,
        details={k: v for k, v in locator.items() if v not in (None, "", [])},
    )


def build_record_graph(
    record: dict[str, Any],
    *,
    claims: list[dict[str, Any]] | None = None,
    support_bindings: list[dict[str, Any]] | None = None,
    include_assertion_history: bool = False,
) -> dict[str, Any]:
    """Build a finite graph that can be re-centered client-side without losing branches."""
    record_id = str(record.get("record_id") or "").strip()
    if not record_id:
        raise ValueError("A traceability graph requires record_id.")

    graph = ObjectGraphBuilder()
    # The Record's revision is carried exactly as recorded: an absent revision
    # stays absent and is never presented as revision 1 (cELF remediation R02:
    # an absent pin is distinct from an explicit first revision).
    raw_revision = record.get("record_revision")
    try:
        revision = int(raw_revision) if raw_revision is not None else None
    except (TypeError, ValueError):
        revision = None
    work = str(record.get("work") or record.get("document_title") or "").strip()
    page_start = record.get("page_start")
    page_end = record.get("page_end")
    page = ""
    if page_start not in (None, ""):
        page = str(page_start) if page_end in (None, "", page_start) else f"{page_start}–{page_end}"
    root = graph.add_node(
        "Record",
        record_id,
        label=f"Record {record_id}",
        summary=" · ".join(value for value in (work, f"pp. {page}" if page else "") if value),
        details={"record_revision": revision, "work": work or None, "page_span": page or None},
    )

    source_document_id = str(
        record.get("source_document_id") or record.get("source_asset_id") or ""
    ).strip()
    source_document_node: str | None = None
    if source_document_id:
        source_document_node = graph.add_node(
            "SourceDocument",
            source_document_id,
            label=str(record.get("document_title") or record.get("work") or source_document_id),
            summary=_present(record.get("document_author")),
            details={
                "source_document_id": source_document_id,
                "document_author": record.get("document_author"),
                "edition": record.get("edition"),
                "publication_year": record.get("publication_year"),
            },
        )
        graph.add_edge(source_document_node, root)

    revision_node: str | None = None
    if revision is not None:
        revision_node = graph.add_node(
            "RecordRevision",
            f"{record_id}@{revision}",
            label=f"Revision {revision}",
            summary=f"State of {record_id}",
            details={"record_id": record_id, "record_revision": revision},
        )
        graph.add_edge(root, revision_node)

    for span in record.get("source_spans") or []:
        if not isinstance(span, dict):
            continue
        node = _add_span(
            graph,
            span,
            source_document_id=source_document_id,
            materialization="embedded",
        )
        if source_document_node:
            graph.add_edge(source_document_node, node)
        graph.add_edge(root, node)

    assertion_by_id: dict[str, str] = {}
    buckets = record.get("field_assertions")
    hidden_assertions = 0
    if isinstance(buckets, dict):
        # The map shows what each field currently says. Superseded, rejected and
        # earlier-pass assertions stay in the record (the specification keeps that
        # provenance) but would bury it here; they are opt-in.
        selected = record.get("current_field_assertions")
        selected = selected if isinstance(selected, dict) else {}
        for field_id, values in buckets.items():
            if not isinstance(values, list):
                continue
            dicts = [item for item in values if isinstance(item, dict)]
            current_id = str(selected.get(field_id) or "")
            current_ids = {current_id} if current_id else {str(dicts[-1].get("assertion_id") or "")} if dicts else set()
            for assertion in values:
                if not isinstance(assertion, dict):
                    continue
                assertion_id = str(assertion.get("assertion_id") or "").strip()
                if not assertion_id:
                    continue
                if not include_assertion_history and assertion_id not in current_ids:
                    hidden_assertions += 1
                    continue
                field_name = str(assertion.get("field_name") or assertion.get("field_id") or "field")
                member_name = str(assertion.get("member_name") or "")
                instance_id = str(assertion.get("instance_id") or "")
                assertion_label = (
                    f"{field_name}.{member_name} [{instance_id}]"
                    if member_name and instance_id
                    else field_name
                )
                value = assertion.get("value")
                node = graph.add_node(
                    "FieldAssertion",
                    assertion_id,
                    label=assertion_label,
                    summary=_present(value),
                    status=str(assertion.get("authority_status") or assertion.get("evaluation_status") or "") or None,
                    details={
                        **{
                            key: assertion.get(key)
                            for key in (
                                "field_id",
                                "field_name",
                                "container_field_id",
                                "instance_id",
                                "member_field_id",
                                "member_name",
                                "value",
                                "derivation_method",
                                "evaluation_status",
                                "authority_status",
                                "value_status",
                                "confidence",
                                "reason",
                                "method",
                                "actor",
                                "model",
                                "run_id",
                                "record_revision",
                                "evidence",
                                "created_at",
                                "supersedes_assertion_id",
                            )
                            if key in assertion
                        },
                        "is_current": assertion_id in current_ids,
                    },
                )
                assertion_by_id[assertion_id] = node
                graph.add_edge(root, node)
                # An assertion locates the current revision only when it
                # records that revision; an unversioned Record has no revision
                # node to locate (R02: never substitute).
                assertion_revision = assertion.get("record_revision")
                try:
                    assertion_revision_value = (
                        int(assertion_revision) if assertion_revision is not None else None
                    )
                except (TypeError, ValueError):
                    assertion_revision_value = None
                if (
                    revision_node is not None
                    and assertion_revision_value is not None
                    and assertion_revision_value == revision
                ):
                    graph.add_edge(revision_node, node)

        for values in buckets.values():
            if not isinstance(values, list):
                continue
            for assertion in values:
                if not isinstance(assertion, dict):
                    continue
                current = assertion_by_id.get(str(assertion.get("assertion_id") or ""))
                previous = assertion_by_id.get(str(assertion.get("supersedes_assertion_id") or ""))
                if current and previous:
                    graph.add_edge(
                        current,
                        previous,
                        relation="supersedes",
                        inverse_relation="superseded by",
                        normative=False,
                        profile="DerridAI",
                    )

    claim_map = {
        str(item.get("claim_id") or ""): item
        for item in claims or []
        if isinstance(item, dict) and item.get("claim_id")
    }
    claim_nodes: dict[str, str] = {}
    research_run_nodes: dict[str, str] = {}

    def ensure_claim(claim_id: str) -> str:
        if claim_id in claim_nodes:
            return claim_nodes[claim_id]
        claim = claim_map.get(claim_id) or {}
        node = graph.add_node(
            "GeneratedClaim",
            claim_id,
            label="Generated claim",
            summary=_present(claim.get("claim_text") or claim_id, limit=180),
            materialization="materialized" if claim else "reference",
            status=str(claim.get("validation_status") or "") or None,
            details={
                key: claim.get(key)
                for key in ("run_id", "response_record_id", "answer_start", "answer_end", "validation_status")
                if claim.get(key) is not None
            },
        )
        claim_nodes[claim_id] = node
        run_id = str(claim.get("run_id") or "").strip()
        if run_id:
            run_node = research_run_nodes.get(run_id)
            if not run_node:
                run_node = graph.add_node(
                    "ResearchRun",
                    run_id,
                    label=f"Research run {run_id}",
                    summary="Retained run reference from generated-claim provenance",
                    materialization="reference",
                )
                research_run_nodes[run_id] = run_node
            graph.add_edge(
                run_node,
                node,
                relation="contains generated claim",
                inverse_relation="generated in research run",
                normative=False,
                profile="DerridAI",
            )
        return node

    for binding in support_bindings or []:
        if not isinstance(binding, dict):
            continue
        binding_id = str(binding.get("support_binding_id") or "").strip()
        claim_id = str(binding.get("claim_id") or "").strip()
        if not binding_id or not claim_id:
            continue
        claim_node = ensure_claim(claim_id)
        binding_node = graph.add_node(
            "SupportBinding",
            binding_id,
            label=f"Support binding {binding_id}",
            summary=str(binding.get("relation") or "support"),
            status=str(binding.get("validation_status") or "") or None,
            details={
                "relation": binding.get("relation"),
                "record_id": binding.get("record_id"),
                "record_revision": binding.get("record_revision"),
                "citation": binding.get("citation"),
            },
        )
        graph.add_edge(claim_node, binding_node)

        evidence_id = str(binding.get("evidence_ref_id") or "").strip() or f"binding:{binding_id}"
        evidence_node = graph.add_node(
            "EvidenceRef",
            evidence_id,
            label=f"Evidence reference {evidence_id}",
            summary=f"Record-backed evidence for {record_id}",
            materialization="materialized" if binding.get("evidence_ref_id") else "embedded",
            status=str(binding.get("validation_status") or "") or None,
            details={
                "locator_kind": "record",
                "record_id": binding.get("record_id") or record_id,
                # The binding's own pin and source, exactly as bound: an
                # absent pin is never presented as the Record's revision and
                # an absent source pin is never copied from the parent
                # (cELF remediation R02/R21). An immutable publication-row
                # reference, when the evidence carries one, travels along.
                "record_revision": binding.get("record_revision"),
                "source_document_id": binding.get("source_document_id"),
                "publication_reference": (
                    binding.get("publication_reference")
                    if isinstance(binding.get("publication_reference"), dict)
                    else None
                ),
            },
        )
        graph.add_edge(binding_node, evidence_node)

        raw_binding_revision = binding.get("record_revision")
        try:
            binding_revision = int(raw_binding_revision) if raw_binding_revision is not None else None
        except (TypeError, ValueError):
            binding_revision = None
        if binding_revision is None:
            # The binding names no revision, so it locates none. A missing pin
            # is not the Record's current revision (R02: never substitute).
            pass
        elif revision_node is not None and binding_revision == revision:
            graph.add_edge(
                evidence_node,
                revision_node,
                relation="locates revision",
                inverse_relation="referenced by evidence",
                normative=True,
                source_cardinality="1",
                target_cardinality="0..*",
                profile="Evidence",
            )
        else:
            historical = graph.add_node(
                "RecordRevision",
                f"{record_id}@{binding_revision}",
                label=f"Revision {binding_revision}",
                summary=f"Historical state of {record_id}",
                materialization="reference",
                status="stale" if binding.get("validation_status") == "stale" else None,
                details={"record_id": record_id, "record_revision": binding_revision},
            )
            graph.add_edge(root, historical)
            graph.add_edge(
                evidence_node,
                historical,
                relation="locates revision",
                inverse_relation="referenced by evidence",
                normative=True,
                source_cardinality="1",
                target_cardinality="0..*",
                profile="Evidence",
            )

        for span in binding.get("source_spans") or []:
            if not isinstance(span, dict):
                continue
            node = _add_span(
                graph,
                span,
                source_document_id=str(binding.get("source_document_id") or source_document_id),
                materialization="embedded",
            )
            if source_document_node:
                graph.add_edge(source_document_node, node)
            graph.add_edge(
                evidence_node,
                node,
                relation="locates source span",
                inverse_relation="referenced by evidence",
                normative=True,
                source_cardinality="0..*",
                target_cardinality="0..*",
                profile="Evidence",
            )

    payload = graph.payload(root)
    payload["hidden_assertion_count"] = hidden_assertions
    return payload
