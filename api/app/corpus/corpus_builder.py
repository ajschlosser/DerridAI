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

"""Compatibility facade for Corpus Builder orchestration.

The build manager and the corpus repository now live in dedicated
modules (corpus_build_manager and corpus_repository). This module keeps
the public names importable from where they have always been - the
manager, the repository, the module-level singletons and the historical
compatibility exports - so routers, scripts and tests do not churn.
New behavior belongs in the focused owner modules (corpus_text_cleanup,
corpus_extraction, corpus_segmentation, the mixin modules), not here.
"""

from __future__ import annotations

# Compatibility re-exports: these names lived in this module's import block and
# tests, routers and scripts still reach them through corpus_builder. Each is
# re-exported from its owning module; new code should import the owner directly.
import os  # noqa: F401 - compatibility export: tests reach cb.os.replace
import time  # noqa: F401 - compatibility export: tests patch cb.time.sleep
from concurrent.futures import ThreadPoolExecutor as ThreadPoolExecutor
from typing import Any

from ..config import APP_VERSION as APP_VERSION
from ..config import settings as settings
from ..document_intelligence import (
    DOCUMENT_INTELLIGENCE_VERSION as DOCUMENT_INTELLIGENCE_VERSION,
)
from ..page_markers import (
    DETECTOR_VERSION as PAGE_DETECTOR_VERSION,  # noqa: F401 - compatibility export: tests read cb.PAGE_DETECTOR_VERSION
)
from ..semantic_content_graph import (
    build_semantic_content_graph as build_semantic_content_graph,
)
from ..source.source_embeddings import (
    SourceEmbeddingProjection as SourceEmbeddingProjection,
)
from ..source.source_quality import (
    page_source_quality_report as page_source_quality_report,
)
from ..structured_json import (
    StructuredJsonTruncatedError as StructuredJsonTruncatedError,
)
from ..system_store import system_store as system_store
from ..text_noise import TextNoiseLlmResult as TextNoiseLlmResult
from . import (
    corpus_queue_projection,  # noqa: F401 - compatibility export: tests patch cb.corpus_queue_projection
)
from .corpus_build_manager import (
    PUBLICATION_SCHEMA_VERSION as PUBLICATION_SCHEMA_VERSION,
)
from .corpus_build_manager import PdfCorpusBuildManager
from .corpus_build_manager import (
    SemanticProjectionUnavailable as SemanticProjectionUnavailable,
)
from .corpus_build_manager import (
    annotate_boundary_suspects as annotate_boundary_suspects,
)
from .corpus_enrichment_helpers import (
    _enrichment_pass_indices as _enrichment_pass_indices,
)
from .corpus_enrichment_helpers import (
    _initial_enrichment_operation as _initial_enrichment_operation,
)
from .corpus_enrichment_helpers import (
    _merge_enrichment_snapshot as _merge_enrichment_snapshot,
)
from .corpus_enrichment_helpers import (
    _metadata_family_states as _metadata_family_states,
)
from .corpus_enrichment_helpers import _semantic_atoms as _semantic_atoms
from .corpus_extraction import (
    _apply_synthetic_record_pages as _apply_synthetic_record_pages,
)
from .corpus_extraction import (
    _can_use_synthetic_record_pages as _can_use_synthetic_record_pages,
)
from .corpus_extraction import (
    _image_bytes_to_pdf,  # noqa: F401 - compatibility export: tests import it from the facade
)
from .corpus_extraction import extract_source_document as _extract_source_document
from .corpus_llm_helpers import _parse_json_robust as _parse_json_robust
from .corpus_llm_helpers import _sanitize_touchup_output as _sanitize_touchup_output
from .corpus_llm_helpers import _stage_timeouts as _stage_timeouts
from .corpus_llm_helpers import _validate_execution_budget as _validate_execution_budget
from .corpus_metadata import DISCOURSE_ROLES as DISCOURSE_ROLES
from .corpus_metadata import (
    HUMAN_EDITABLE_METADATA_FIELDS as HUMAN_EDITABLE_METADATA_FIELDS,
)
from .corpus_metadata import REGION_TYPES as REGION_TYPES
from .corpus_metadata import REVIEW_METADATA_FIELDS as REVIEW_METADATA_FIELDS
from .corpus_metadata import apply_metadata_constraints as apply_metadata_constraints
from .corpus_models import CORPUS_PROFILES as CORPUS_PROFILES
from .corpus_models import DOCUMENT_PROMPT_VERSION as DOCUMENT_PROMPT_VERSION
from .corpus_models import METADATA_PROMPT_VERSION as METADATA_PROMPT_VERSION
from .corpus_models import PROFILE_VERSION as PROFILE_VERSION
from .corpus_models import SCHEMA_VERSION as SCHEMA_VERSION
from .corpus_models import SEGMENTATION_PROMPT_VERSION as SEGMENTATION_PROMPT_VERSION
from .corpus_models import DiscourseMetadataModel as DiscourseMetadataModel
from .corpus_models import (
    DiscourseMetadataResponseModel as DiscourseMetadataResponseModel,
)
from .corpus_models import DocumentManifestModel as DocumentManifestModel
from .corpus_models import IndexMetadataResponseModel as IndexMetadataResponseModel
from .corpus_models import PageMarkerChoiceModel as PageMarkerChoiceModel
from .corpus_models import (
    QuotationMetadataResponseModel as QuotationMetadataResponseModel,
)
from .corpus_models import SegmentationResponseModel as SegmentationResponseModel
from .corpus_models import TextTouchupResponseModel as TextTouchupResponseModel
from .corpus_publication import (
    validate_publication_record as validate_publication_record,
)
from .corpus_record_quality import (
    _record_extraction_quality_issues as _record_extraction_quality_issues,
)
from .corpus_record_quality import _trash_quality_report as _trash_quality_report
from .corpus_record_quality import iso_now as iso_now
from .corpus_repository import PdfCorpusRepository
from .corpus_repository import RecordStateConflict as RecordStateConflict
from .corpus_repository import _json_read as _json_read
from .corpus_repository import _json_write as _json_write
from .corpus_repository import _migrate_status_vocabulary as _migrate_status_vocabulary
from .corpus_repository import corpus_root as corpus_root
from .corpus_review_queue import (
    QueueFilter,  # noqa: F401 - compatibility export: tests construct cb.QueueFilter()
)
from .corpus_review_state import (
    _metadata_enrichment_finished as _metadata_enrichment_finished,
)
from .corpus_review_state import _review_issue_codes as _review_issue_codes
from .corpus_review_state import (
    _settle_enrichment_review_reason as _settle_enrichment_review_reason,
)
from .corpus_reviewer_helpers import _operation_from_build as _operation_from_build
from .corpus_segmentation import (
    _apply_boundary_adjudication_to_records as _apply_boundary_adjudication_to_records,
)
from .corpus_segmentation import _apply_manifest_metadata as _apply_manifest_metadata
from .corpus_segmentation import _candidate_route as _candidate_route
from .corpus_segmentation import _construct_records as _construct_records
from .corpus_segmentation import (
    _deterministic_boundary_candidates as _deterministic_boundary_candidates,
)
from .corpus_segmentation import _is_protected_transition as _is_protected_transition
from .corpus_segmentation import _mark_segmentation_review as _mark_segmentation_review
from .corpus_segmentation import _normalize_text as _normalize_text
from .corpus_segmentation import _normalize_topology as _normalize_topology
from .corpus_segmentation import _topology_quality_report as _topology_quality_report
from .corpus_segmentation import _topology_sanity as _topology_sanity
from .corpus_text_cleanup import TEXT_CLEANUP_RULES as TEXT_CLEANUP_RULES
from .corpus_text_cleanup import _clean_text_value as _clean_text_value
from .corpus_text_cleanup import (
    apply_automatic_text_cleanup as apply_automatic_text_cleanup,
)


def extract_source_document(data: bytes, *, filename: str, ocr_mode: str = 'auto', ocr_languages: str = 'eng+fra+deu', source_illegibility: float = 0) -> dict[str, Any]:
    """Compatibility facade for the dedicated PDF SourceDocument extractor."""
    return _extract_source_document(data, filename=filename, ocr_mode=ocr_mode, ocr_languages=ocr_languages, source_illegibility=source_illegibility)


pdf_corpus_repository = PdfCorpusRepository()
pdf_corpus_builds = PdfCorpusBuildManager(pdf_corpus_repository)
