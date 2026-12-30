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

"""Pin the corpus API's URL contract.

The corpus API is decomposed into per-workspace modules — setup,
segmentation, build, metadata, review, semantics, publication, and
diagnostics — composed behind a thin façade (``routers/corpus.py``).
The split must preserve every URL, handler name, and deprecation flag
byte-for-byte: the frontend corpus clients, the path-keyed second-opinion
middleware, and the admin-only route policy all depend on the exact route
table.

This test pins the full ``(method, path, handler name, deprecated)`` table —
with multiplicity, so a route accidentally registered twice cannot cancel
itself out the way a set comparison would — and the single-tag invariant.
Registration order is deliberately not pinned: the composed workspace
routers may be arranged freely as long as every URL survives. An endpoint
may be added, removed, or renamed only deliberately; update this pin in the
same change that does so.
"""

from collections import Counter

from app.routers import corpus as corpus_routes


def _walk_endpoints(routes):
    """Yield every endpoint route the corpus router exposes.

    The façade composes the per-workspace routers with ``include_router``,
    and current FastAPI keeps those as lazy ``_IncludedRouter`` wrappers
    instead of copying routes into the parent. Recursing through
    ``original_router`` reads the table the same way whether routes are
    defined directly on the router or composed into it.
    """
    for route in routes:
        composed = getattr(route, "original_router", None)
        if composed is not None:
            yield from _walk_endpoints(composed.routes)
        else:
            yield route


def _route_table(router):
    entries = []
    for route in _walk_endpoints(router.routes):
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            entries.append((method, route.path, route.name, bool(route.deprecated)))
    return sorted(entries)


EXPECTED_CORPUS_ROUTES = (
    ('DELETE', '/api/pdf/assets/{asset_id}', 'delete_pdf_asset', False),
    ('DELETE', '/api/pdf/corpus-builds/{build_id}', 'delete_pdf_corpus_build', False),
    ('DELETE', '/api/pdf/corpus-builds/{build_id}/editorial-memory', 'reset_pdf_corpus_editorial_memory', False),
    ('DELETE', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-cache', 'clear_pdf_corpus_metadata_cache', False),
    ('DELETE', '/api/pdf/corpus-builds/{build_id}/semantic-aliases/{alias_set_id}', 'retire_pdf_corpus_semantic_alias', False),
    ('DELETE', '/api/pdf/metadata-cache', 'clear_all_pdf_corpus_metadata_cache', False),
    ('DELETE', '/api/pdf/metadata-schemas/{schema_id}', 'delete_metadata_schema', False),
    ('GET', '/api/pdf/assets', 'list_pdf_assets', False),
    ('GET', '/api/pdf/assets/{asset_id}', 'get_pdf_asset', False),
    ('GET', '/api/pdf/assets/{asset_id}/blocks', 'get_pdf_asset_blocks', False),
    ('GET', '/api/pdf/assets/{asset_id}/content', 'get_pdf_asset_content', False),
    ('GET', '/api/pdf/assets/{asset_id}/scans/{index}', 'get_pdf_asset_scan', False),
    ('GET', '/api/pdf/corpus-builds', 'list_pdf_corpus_builds', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}', 'get_pdf_corpus_build', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/document-intelligence', 'get_pdf_corpus_document_intelligence', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/download-unfinished', 'download_unfinished_pdf_corpus_build', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/editorial-memory', 'get_pdf_corpus_editorial_memory', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/llm-live-output', 'get_pdf_corpus_llm_live_output', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/llm-trace', 'get_pdf_corpus_llm_trace', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/metadata-exemplars/diagnosis', 'diagnose_pdf_corpus_metadata_exemplars', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records', 'list_pdf_corpus_records', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/context', 'get_pdf_corpus_record_context', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence-suggestions', 'suggest_pdf_corpus_record_evidence', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/field-precedents', 'get_pdf_corpus_record_field_precedents', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-cache', 'get_pdf_corpus_metadata_cache', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/precedents', 'get_pdf_corpus_record_precedents', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/preview', 'preview_pdf_corpus_record', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/research-claims', 'get_pdf_corpus_record_research_claims', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/review-status', 'get_pdf_corpus_record_review_status', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/semantic-map', 'get_pdf_corpus_record_semantic_map', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/retired-records', 'list_retired_pdf_corpus_records', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/second-opinions', 'list_pdf_corpus_second_opinions', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/semantic-aliases', 'get_pdf_corpus_semantic_aliases', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/semantic-aliases/sources', 'get_pdf_corpus_semantic_alias_sources', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/semantic-content-graph', 'get_pdf_corpus_semantic_content_graph', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/semantic-content-graph/nodes/{node_id}', 'get_pdf_corpus_semantic_graph_node', False),
    ('GET', '/api/pdf/corpus-builds/{build_id}/semantic-content-graph/view', 'get_pdf_corpus_semantic_content_graph_view', False),
    ('GET', '/api/pdf/corpus-enrichment-ledger.csv', 'export_pdf_corpus_enrichment_ledger', False),
    ('GET', '/api/pdf/corpus-enrichment-metrics', 'get_pdf_corpus_enrichment_metrics', False),
    ('GET', '/api/pdf/corpus-profiles', 'list_pdf_corpus_profiles', False),
    ('GET', '/api/pdf/gutenberg/search', 'search_gutenberg_texts', False),
    ('GET', '/api/pdf/metadata-schemas', 'list_metadata_schemas', False),
    ('GET', '/api/pdf/metadata-schemas/{schema_id}', 'get_metadata_schema', False),
    ('GET', '/api/pdf/metadata-schemas/{schema_id}/export', 'export_metadata_schema', False),
    ('GET', '/api/pdf/publications/{publication_id}/download', 'download_pdf_corpus_publication', False),
    ('GET', '/api/pdf/publications/{publication_id}/integrity', 'download_pdf_corpus_publication_integrity', False),
    ('GET', '/api/pdf/wikisource/search', 'search_wikisource_texts', False),
    ('GET', '/api/records/{record_id}/semantic-map', 'get_record_semantic_map', False),
    ('GET', '/api/records/{record_id}/semantic-map-build', 'get_record_semantic_map_build', False),
    ('GET', '/api/works/{work}/semantic-map', 'get_work_semantic_map', False),
    ('GET', '/api/works/{work}/semantic-map-builds', 'get_work_semantic_map_builds', False),
    ('GET', '/api/works/{work}/semantic-map-records', 'get_work_semantic_map_records', False),
    ('PATCH', '/api/pdf/assets/{asset_id}/document-layout', 'patch_pdf_asset_document_layout', False),
    ('PATCH', '/api/pdf/assets/{asset_id}/language', 'patch_pdf_asset_language', False),
    ('PATCH', '/api/pdf/assets/{asset_id}/metadata', 'patch_pdf_asset_metadata', False),
    ('PATCH', '/api/pdf/assets/{asset_id}/page-estimate', 'patch_pdf_asset_page_estimate', False),
    ('PATCH', '/api/pdf/assets/{asset_id}/page-labels', 'patch_pdf_asset_page_labels', False),
    ('PATCH', '/api/pdf/assets/{asset_id}/voice-assignments', 'patch_audio_voice_assignments', False),
    ('PATCH', '/api/pdf/corpus-builds/{build_id}/manifest', 'patch_pdf_corpus_manifest', False),
    ('PATCH', '/api/pdf/corpus-builds/{build_id}/provider-profile', 'patch_pdf_corpus_provider_profile', False),
    ('PATCH', '/api/pdf/corpus-builds/{build_id}/records/metadata', 'bulk_patch_pdf_corpus_record_metadata', False),
    ('PATCH', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence', 'patch_pdf_corpus_record_evidence', False),
    ('PATCH', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata', 'patch_pdf_corpus_record_metadata', False),
    ('PATCH', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/text', 'patch_pdf_corpus_record_text', False),
    ('PATCH', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/text-touchup-proposal', 'set_pdf_corpus_text_touchup_proposal_status', False),
    ('POST', '/api/corpus/ledger/decode', 'decode_corpus_ledger', False),
    ('POST', '/api/pdf/assets', 'create_pdf_asset', False),
    ('POST', '/api/pdf/assets/url', 'import_pdf_asset_url', False),
    ('POST', '/api/pdf/assets/{asset_id}/language-suggestion', 'suggest_pdf_asset_language', False),
    ('POST', '/api/pdf/assets/{asset_id}/units', 'derive_pdf_asset_units', False),
    ('POST', '/api/pdf/assets/{asset_id}/units/preview', 'preview_pdf_asset_units', False),
    ('POST', '/api/pdf/corpus-builds', 'create_pdf_corpus_build', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/autonomous/run', 'run_pdf_corpus_autonomous', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/cancel', 'cancel_pdf_corpus_build', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/confirm-manifest', 'confirm_pdf_corpus_manifest', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/document-intelligence/rerun', 'rerun_pdf_corpus_document_intelligence', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/manifest/regenerate', 'regenerate_pdf_corpus_manifest', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/metadata-exemplars/project', 'project_pdf_corpus_metadata_exemplars', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/metadata/enrich', 'rerun_pdf_corpus_metadata_enrichment', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/metadata/retry', 'retry_pdf_corpus_metadata', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/pause', 'pause_pdf_corpus_build', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/publish', 'publish_pdf_corpus_build', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/reconcile', 'reconcile_pdf_corpus_build', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/disposition', 'bulk_pdf_corpus_record_disposition', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/accept', 'accept_pdf_corpus_record', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/boundary-adjudication', 'adjudicate_pdf_corpus_boundary', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/disposition', 'set_pdf_corpus_record_disposition', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/evidence-suggestions/llm', 'suggest_pdf_corpus_record_evidence_llm', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/from-selection', 'create_pdf_corpus_record_from_selection', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/merge', 'merge_pdf_corpus_record', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-decision', 'decide_pdf_corpus_record_metadata', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/metadata-decisions', 'decide_pdf_corpus_record_metadata_batch', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/rerun-metadata', 'rerun_pdf_corpus_record_metadata', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/review-decision', 'decide_pdf_corpus_record', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/second-opinion', 'submit_pdf_corpus_second_opinion', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/split', 'split_pdf_corpus_record', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/text-touchup', 'touchup_pdf_corpus_record_text', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/records/{record_id}/viewed', 'mark_pdf_corpus_record_viewed', True),
    ('POST', '/api/pdf/corpus-builds/{build_id}/resume', 'resume_pdf_corpus_build', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/review-queue/rebuild', 'rebuild_pdf_corpus_review_queue', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/review/redo', 'redo_pdf_corpus_review_edit', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/review/undo', 'undo_pdf_corpus_review_edit', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/semantic-aliases', 'create_pdf_corpus_semantic_alias', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/semantic-aliases/import', 'import_pdf_corpus_semantic_aliases', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/settle-metadata', 'settle_pdf_corpus_metadata', False),
    ('POST', '/api/pdf/corpus-builds/{build_id}/warnings/acknowledge', 'acknowledge_pdf_corpus_warnings', False),
    ('POST', '/api/pdf/extract', 'pdf_extract', False),
    ('POST', '/api/pdf/gutenberg/import', 'import_gutenberg_text', False),
    ('POST', '/api/pdf/metadata-schemas', 'create_metadata_schema', False),
    ('POST', '/api/pdf/metadata-schemas/import', 'import_metadata_schema', False),
    ('POST', '/api/pdf/metadata-schemas/preview', 'preview_metadata_schema_group', False),
    ('PUT', '/api/pdf/metadata-schemas/{schema_id}', 'update_metadata_schema', False),
)


def test_corpus_route_table_is_pinned():
    actual = _route_table(corpus_routes.router)
    expected = sorted(EXPECTED_CORPUS_ROUTES)
    missing = sorted((Counter(expected) - Counter(actual)).elements())
    unexpected = sorted((Counter(actual) - Counter(expected)).elements())
    assert not missing and not unexpected, (
        "The corpus route table drifted from its pin. Missing (removed, renamed, "
        f"or moved without keeping the URL): {missing}. Unexpected (new or "
        f"changed): {unexpected}. Update this pin only for a deliberate API change."
    )


def test_every_corpus_route_keeps_the_corpus_builder_tag():
    # OpenAPI groups the whole corpus surface under one tag; the split modules
    # must not regroup it. The tag lands in the generated document rather than
    # on the stored route objects — composition applies the façade's tags when
    # the document is built — so read it from the document itself.
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(corpus_routes.router)
    spec = app.openapi()
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            assert operation.get("tags") == ["corpus-builder"], f"{method.upper()} {path}"
