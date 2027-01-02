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

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .enrichment_cycles import MAX_PASSES
from .metadata.metadata_schema import MetadataSchema
from .pipelines.models import PipelineConfigOverrideSet
from .research.research_filters import (
    normalize_document_filter,
    normalize_metadata_filter,
)

LanguageCode = Literal["en", "fr"]
CollectionRole = Literal["primary", "language", "general"]
RetrievalMode = Literal["semantic", "hybrid", "lexical"]
DistanceMetric = Literal["cosine", "l2", "ip"]
SearchType = Literal["mmr", "similarity", "lexical"]
TextCleanupRule = Literal[
    "page_numbers",
    "repeated_short_lines",
    "line_hyphenation",
    "paragraph_lines",
    "empty_lines",
    "ocr_artifacts",
    "whitespace",
]


def _default_locales() -> list[LanguageCode]:
    return ["en", "fr"]


def _default_search_types() -> list[SearchType]:
    return ["similarity", "lexical", "mmr"]


def _default_text_cleanup_rules() -> list[TextCleanupRule]:
    return [
        "page_numbers",
        "repeated_short_lines",
        "line_hyphenation",
        "paragraph_lines",
        "empty_lines",
        "ocr_artifacts",
        "whitespace",
    ]


def _clamp_concurrency(value: Any) -> Any:
    """A provider profile may allow more parallel requests (a FreeLLM profile defaults to 32) than one corpus operation
    uses. Clamp to the operation's ceiling instead of rejecting the whole request with a 422."""
    try:
        return max(1, min(64, int(value)))
    except (TypeError, ValueError):
        return value


ClampedConcurrency = Annotated[int, BeforeValidator(_clamp_concurrency)]


class ChromaPathUpdate(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class ChromaConnectionUpdate(BaseModel):
    """Switch or probe the Chroma backend. Token omitted keeps the current secret."""

    mode: Literal["embedded", "http"]
    path: str | None = Field(default=None, max_length=4096)
    url: str | None = Field(default=None, max_length=2048)
    token: str | None = Field(default=None, max_length=4096)
    tenant: str | None = Field(default=None, max_length=128)
    database: str | None = Field(default=None, max_length=128)


class SystemEmbeddingDefaultsUpdate(BaseModel):
    embedding_provider: str = Field(min_length=1, max_length=256)
    embedding_model: str | None = Field(default=None, max_length=512)


class SystemAudioTranscriptionUpdate(BaseModel):
    base_url: str = Field(min_length=8, max_length=512)
    model: str = Field(min_length=1, max_length=200)
    # Omitted keeps the stored key; an empty string is treated as omitted. Use clear_key to remove it.
    api_key: str | None = Field(default=None, max_length=512)
    clear_key: bool = False


class SystemEmbeddingDefaultsProbe(BaseModel):
    """A draft embedding default to test before saving it."""
    embedding_provider: str = Field(min_length=1, max_length=256)
    embedding_model: str | None = Field(default=None, max_length=512)


class StoreCreate(BaseModel):
    name: str = Field(min_length=3, max_length=128)
    metadata: dict[str, Any] | None = None
    description: str | None = Field(default=None, max_length=2000)
    embedding_provider: str | None = Field(default=None, max_length=256)
    embedding_model: str | None = None
    embedding_dimension: int | None = Field(default=None, ge=1, le=65536)
    distance_metric: DistanceMetric = "cosine"
    retrieval_mode: RetrievalMode = "hybrid"
    text_field: str = Field(default="text", min_length=1, max_length=128)
    filter_fields: list[str] = Field(default_factory=list, max_length=128)
    language_codes: list[LanguageCode] | None = None
    collection_role: CollectionRole | None = None
    protected: bool = False

    @field_validator("name")
    @classmethod
    def _validate_collection_name(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*[A-Za-z0-9]", value):
            raise ValueError(
                "Collection names must start and end with a letter or number and "
                "contain only letters, numbers, periods, underscores, or hyphens."
            )
        if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", value):
            raise ValueError("Collection names cannot be IPv4 addresses.")
        return value

    @field_validator("filter_fields")
    @classmethod
    def _validate_filter_fields(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in values:
            value = str(raw or "").strip()
            if not value or len(value) > 128:
                raise ValueError("Filter field names must contain 1 to 128 characters.")
            if value.startswith("__derridai_") or value.startswith("_chroma_"):
                raise ValueError("Reserved internal fields cannot be declared filter fields.")
            if value not in cleaned:
                cleaned.append(value)
        return cleaned


class EmbeddingPreflightRequest(BaseModel):
    embedding_provider: str = Field(default="ollama", min_length=1, max_length=256)
    embedding_model: str | None = None
    embedding_dimension: int | None = Field(default=None, ge=1, le=65536)
    distance_metric: DistanceMetric = "cosine"


class StoreProtectionUpdate(BaseModel):
    protected: bool


class StoreEmbeddingUpdate(BaseModel):
    embedding_provider: str = Field(min_length=1, max_length=256)
    embedding_model: str | None = None


class StoreLanguageUpdate(BaseModel):
    language_codes: list[LanguageCode] = Field(default_factory=list)
    collection_role: CollectionRole | None = None


class DeriveLanguageStoresRequest(BaseModel):
    en_name: str | None = None
    fr_name: str | None = None
    overwrite: bool = True


def _record_field_name(value: str) -> str:
    """Validate a Record-payload field-name slot (document, id, or embedding).

    These names select storage roles; underscore-prefixed names belong to
    internal bookkeeping and must not be reachable through the public envelope.
    """
    name = str(value or "").strip()
    if not name:
        raise ValueError("Field names must contain at least one character.")
    if name.startswith("_"):
        raise ValueError(
            "Underscore-prefixed field names are reserved for internal storage bookkeeping."
        )
    return name


class RecordAuditEntry(BaseModel):
    """One reviewer delta carried by a store record write.

    Why: the server, not the client, owns who performed an edit. This shape
    matches the audit history the browser already writes, so ordinary client
    flows keep working, while malformed or forged entries are refused at the
    boundary instead of reaching durable history.
    """

    model_config = ConfigDict(extra="forbid")

    field_name: str = Field(min_length=1, max_length=200)
    old_value: Any = None
    new_value: Any = None
    timestamp: str | None = Field(default=None, max_length=64)
    source: str = Field(default="manual", min_length=1, max_length=100)
    batch_id: str | None = Field(default=None, max_length=200)
    # Optional from the client. The write path refuses a value that disagrees
    # with the authenticated administrator and stamps the entry when absent.
    initiated_by: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)


class RecordUpsert(BaseModel):
    """Create or replace one Record through the store API.

    The Record payload is schema-driven and stays a dynamic mapping; the write
    contract is enforced server-side before any storage change (see
    ``chroma_writes.store_record_write_errors``). Audit history is
    server-managed: an ``updates`` list in the payload is discarded, and the
    write path preserves or appends history on its own.
    """

    record: dict[str, Any]
    document_field: str = Field(default="text", min_length=1, max_length=128)
    id_field: str = Field(default="record_id", min_length=1, max_length=128)
    embedding_field: str = Field(default="embedding", min_length=1, max_length=128)
    id_prefix: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("document_field", "id_field", "embedding_field")
    @classmethod
    def _validate_field_names(cls, value: str) -> str:
        return _record_field_name(value)


class StoredRecordPatch(BaseModel):
    """Edit selected fields of one stored Record.

    ``changes`` may not touch identity, source-provenance, audit-history, or
    assertion keys; the merged Record is validated as a whole before the
    write. ``expected_record_revision`` optionally pins the revision the
    editor saw; a mismatch is a conflict rather than a silent overwrite.
    """

    changes: dict[str, Any] = Field(default_factory=dict)
    audit_entries: list[RecordAuditEntry] = Field(default_factory=list, max_length=500)
    document_field: str = Field(default="text", min_length=1, max_length=128)
    embedding_field: str = Field(default="embedding", min_length=1, max_length=128)
    expected_record_revision: int | None = Field(default=None, ge=1)

    @field_validator("document_field", "embedding_field")
    @classmethod
    def _validate_field_names(cls, value: str) -> str:
        return _record_field_name(value)


class BulkUpsertItem(BaseModel):
    """One Record in a bulk store write, with its own audit deltas."""

    record: dict[str, Any]
    chroma_id: str | None = None
    audit_entries: list[RecordAuditEntry] = Field(default_factory=list, max_length=5000)
    replace_updates: list[RecordAuditEntry] | None = None
    updates_count: int | None = Field(default=None, ge=0)


class BulkUpsert(BaseModel):
    """A batch of Record writes; the batch is validated and committed together."""

    items: list[BulkUpsertItem] = Field(min_length=1)
    document_field: str = Field(default="text", min_length=1, max_length=128)
    id_field: str = Field(default="record_id", min_length=1, max_length=128)
    embedding_field: str = Field(default="embedding", min_length=1, max_length=128)
    id_prefix: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("document_field", "id_field", "embedding_field")
    @classmethod
    def _validate_field_names(cls, value: str) -> str:
        return _record_field_name(value)


class UpsertJobItem(BaseModel):
    key: str
    record: dict[str, Any]
    fingerprint: str | None = None
    chroma_id: str | None = None
    file_name: str | None = None
    audit_entries: list[dict[str, Any]] = Field(default_factory=list, max_length=5000)
    replace_updates: list[dict[str, Any]] | None = None
    updates_count: int | None = Field(default=None, ge=0)


class UpsertJobCreate(BaseModel):
    store_name: str = Field(min_length=1)
    label: str | None = None
    items: list[UpsertJobItem] = Field(min_length=1, max_length=50000)
    document_field: str = "text"
    embedding_field: str = "embedding"
    # Keep individual embedding/upsert calls bounded so a slow local model or
    # Chroma server reports progress instead of appearing to hang for one huge batch.
    batch_size: int = Field(default=128, ge=1, le=1000)
    mirror_languages: bool = True
    include_updates: bool = False
    source_kind: Literal["browser_workspace", "database", "subset", "manual"] = "browser_workspace"
    source_label: str | None = Field(default=None, max_length=500)
    source_works: list[str] = Field(default_factory=list, max_length=10000)


class RecordStatusRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)


class SourceFingerprintProbe(BaseModel):
    id: str = Field(min_length=1, max_length=1024)
    fingerprint: str = Field(min_length=1, max_length=256)


class StoreDriftRequest(BaseModel):
    items: list[SourceFingerprintProbe] = Field(min_length=1, max_length=50000)


class SearchRequest(BaseModel):
    query: str = ""
    n_results: int = Field(default=10, ge=1, le=100)
    where: dict[str, Any] | None = None
    # Each mode runs its built-in store_search.<mode> pipeline; "assigned" runs
    # the vector_store_search assignment. Administrators may instead name an
    # exact saved pipeline version.
    mode: Literal["similarity", "mmr", "filter", "keyword", "lexical", "hybrid", "assigned"] = "similarity"
    fetch_k: int = Field(default=100, ge=1, le=1000)
    lambda_mult: float = Field(default=0.7, ge=0.0, le=1.0)
    pipeline_id: str | None = Field(default=None, min_length=1, max_length=160)
    pipeline_version: int | None = Field(default=None, ge=1)


class OllamaTouchupOptions(BaseModel):
    @field_validator(
        "num_ctx", "num_predict", "temperature", "top_k", "top_p", "min_p",
        "repeat_penalty", "seed", "mirostat", "mirostat_eta", "mirostat_tau",
        mode="before",
    )
    @classmethod
    def _blank_optional_numbers(cls, value: Any) -> Any:
        # Saved provider profiles from older releases can contain empty strings.
        # Treat those as omitted optional values rather than rejecting the entire
        # Research request with a numeric-validation 422.
        return None if value == "" else value

    num_ctx: int | None = Field(default=None, ge=512, le=262144)
    num_predict: int | None = Field(default=None, ge=16, le=32768)
    temperature: float | None = Field(default=0.0, ge=0.0, le=2.0)
    top_k: int | None = Field(default=None, ge=0, le=1000)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    min_p: float | None = Field(default=None, ge=0.0, le=1.0)
    repeat_penalty: float | None = Field(default=None, ge=0.0, le=5.0)
    seed: int | None = None
    mirostat: int | None = Field(default=None, ge=0, le=2)
    mirostat_eta: float | None = Field(default=None, ge=0.0)
    mirostat_tau: float | None = Field(default=None, ge=0.0)
    stop: list[str] | None = None
    think: bool | Literal["low", "medium", "high"] | None = False
    keep_alive: str | None = None
    extra_options: dict[str, Any] = Field(default_factory=dict)


class LLMStatusRequest(BaseModel):
    provider: Literal["ollama", "openai"] = "ollama"
    base_url: str | None = None
    api_key: str | None = None


class LLMWarmupRequest(BaseModel):
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    num_ctx: int | None = Field(default=None, ge=256, le=1048576)


class TouchupRequest(BaseModel):
    record: dict[str, Any]
    fields: list[str] = Field(min_length=1)
    instructions: str | None = None
    model: str | None = None
    provider: Literal["ollama", "openai"] = "ollama"
    base_url: str | None = None
    api_key: str | None = None
    ollama: OllamaTouchupOptions | None = None


class TouchupResponse(BaseModel):
    changes: dict[str, Any]
    rationale: dict[str, str]
    warnings: list[str]
    model: str
    provider: str = "ollama"
    record_id: Any | None = None
    context_truncated: bool = False
    effective_options: dict[str, Any] = Field(default_factory=dict)


class LLMJobItem(BaseModel):
    key: str
    record: dict[str, Any]
    fingerprint: str | None = None


class LLMJobCreate(BaseModel):
    items: list[LLMJobItem] = Field(min_length=1, max_length=5000)
    fields: list[str] = Field(min_length=1)
    instructions: str | None = None
    model: str | None = None
    provider: Literal["ollama", "openai"] = "ollama"
    base_url: str | None = None
    api_key: str | None = None
    provider_profile_id: str | None = None
    max_concurrent_requests: int = Field(default=1, ge=1, le=64)
    ollama: OllamaTouchupOptions | None = None
    mode: Literal["review", "auto"] = "review"


class LLMResultResolutionItem(BaseModel):
    key: str
    fields: list[str] | None = None
    resolve_record: bool = False


class LLMResultResolutionRequest(BaseModel):
    action: Literal["accept", "reject"]
    items: list[LLMResultResolutionItem] = Field(default_factory=list)
    dismiss_job: bool = False


class LLMJobRejectRequest(BaseModel):
    dismiss: bool = True

LEGACY_RAG_PROMPT_METADATA_FIELDS = [
    "speaker",
    "quoted_speaker",
    "quoted_author",
    "quoted_work",
    "quoted_position_holder",
    "position_holder",
    "stance",
    "proposition_status",
    "target",
    "discourse_role",
]


def _default_rag_prompt_metadata_fields() -> list[str]:
    return list(LEGACY_RAG_PROMPT_METADATA_FIELDS)


class RAGPromptMetadataPolicy(BaseModel):
    """Metadata explicitly allowed into each Research generation-prompt channel.

    Source identity, citation data, evidence text, and record IDs remain part of
    the deterministic evidence envelope. These selectors control scholarly
    metadata only and may use either a field name or stable FieldAssertion
    field_id.
    """

    model_config = ConfigDict(extra="forbid")
    evidence: list[str] = Field(default_factory=_default_rag_prompt_metadata_fields, max_length=120)
    context: list[str] = Field(default_factory=list, max_length=120)
    record: list[str] = Field(default_factory=list, max_length=120)

    @field_validator("evidence", "context", "record", mode="before")
    @classmethod
    def clean_prompt_metadata_fields(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("Research prompt metadata fields must be a list.")
        cleaned: list[str] = []
        seen: set[str] = set()
        reserved = {
            "text", "updates", "activity", "field_assertions", "current_field_assertions",
            "metadata_field_status", "metadata_evidence", "metadata_decisions",
            "metadata_execution_ledger", "source_spans", "source_units",
            "source_block_ids", "source_unit_ids",
        }
        for raw in value:
            field = str(raw or "").strip()
            if not field:
                continue
            if len(field) > 120:
                raise ValueError("Research prompt metadata field identifiers must be 120 characters or fewer.")
            if field in reserved or field.startswith("_"):
                raise ValueError(f"Internal field '{field}' cannot be included in a Research prompt.")
            if field not in seen:
                cleaned.append(field)
                seen.add(field)
        return cleaned

class ResearchFilterPlan(BaseModel):
    """Executable retrieval scope compiled from explicit or interpreted instructions."""

    model_config = ConfigDict(extra="forbid")

    metadata_filter: dict[str, Any] | None = None
    document_filter: dict[str, Any] | None = None
    source: Literal[
        "explicit",
        "deterministic_natural_language",
        "model_assisted",
    ] = "explicit"
    original_text: str | None = Field(default=None, max_length=8000)
    remaining_instructions: str | None = Field(default=None, max_length=8000)

    @field_validator("metadata_filter")
    @classmethod
    def validate_metadata_filter(cls, value: Any) -> dict[str, Any] | None:
        return normalize_metadata_filter(value)

    @field_validator("document_filter")
    @classmethod
    def validate_document_filter(cls, value: Any) -> dict[str, Any] | None:
        return normalize_document_filter(value)


class RAGEvidenceSelection(BaseModel):
    """A user-selected evidence item supplied to a RAG run.

    DB-backed selections should provide ``collection`` + ``chroma_id`` so the
    server can rehydrate the authoritative full record without exposing it to a
    researcher browser. Admin-only local workspace selections may provide a
    record directly.
    """
    collection: str | None = None
    chroma_id: str | None = None
    record: dict[str, Any] | None = None


class RAGRunRequest(BaseModel):
    prompt: str = Field(min_length=1)
    instructions: str | None = None
    # Research thread linkage. Only identifiers travel from the client; the
    # server loads any thread content itself and never accepts prior answers.
    thread_id: str | None = Field(default=None, min_length=1, max_length=80)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)
    # Explicit follow-up context scope: prior turn IDs of the same thread whose
    # exact text the server loads as advisory context. ``None`` keeps automatic
    # selection; an empty list means no prior-turn context.
    context_turn_ids: list[Annotated[str, Field(min_length=1, max_length=80)]] | None = Field(
        default=None, max_length=16
    )
    # Pipeline identity is resolved server-side from the active Research
    # assignment unless an authorized caller explicitly selects another
    # executable version. Persisting it on the request makes each run auditable.
    pipeline_id: str | None = Field(default=None, min_length=1, max_length=160)
    pipeline_version: int | None = Field(default=None, ge=1)
    # Pipeline Studio is the baseline. Settings may override registered stage
    # configuration for this exact immutable version, and one Research run may
    # override Settings again. Neither layer can rewrite pipeline topology.
    settings_pipeline_overrides: PipelineConfigOverrideSet | None = None
    run_pipeline_overrides: PipelineConfigOverrideSet | None = None
    # Empty is valid only for selected-evidence-only runs. The pipeline enforces
    # a collection when vector retrieval is enabled.
    source_collection: str = ""
    filter_plan: ResearchFilterPlan | None = None
    locales: list[LanguageCode] = Field(default_factory=_default_locales)
    search_types: list[SearchType] = Field(default_factory=_default_search_types)
    k: int = Field(default=64, ge=1, le=500)
    fetch_k: int = Field(default=500, ge=1, le=5000)
    # Off by default preserves exact historical count-based retrieval. When
    # enabled, these values become bounded floors for Record-size-aware sizing.
    automatic_sizing: bool = False
    lambda_mult: float = Field(default=0.7, ge=0.0, le=1.0)
    rrf_k: int = Field(default=60, ge=1, le=10000)
    rerank_top_n: int = Field(default=24, ge=1, le=500)
    reranker: Literal["cross_encoder", "lexical", "none"] = "cross_encoder"
    cross_encoder_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    query_decomposition: bool = True
    query_decomposition_num_predict: int = Field(default=768, ge=64, le=8192)
    response_language: Literal["auto", "en", "fr"] = "auto"
    evidence_record_char_limit: int = Field(default=12000, ge=500, le=100000)
    evidence_total_char_limit: int = Field(default=120000, ge=5000, le=1000000)
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    provider_profile_id: str | None = None
    max_concurrent_requests: int = Field(default=32, ge=1, le=64)
    generation: OllamaTouchupOptions | None = None
    ollama_concurrency_limit: int | None = Field(default=None, ge=1, le=32)
    bind_citations: bool = True
    include_works_cited: bool = True
    prompt_metadata: RAGPromptMetadataPolicy = Field(default_factory=RAGPromptMetadataPolicy)
    selected_evidence: list[RAGEvidenceSelection] = Field(default_factory=list, max_length=500)
    skip_retrieval: bool = False
    # These are independent steering channels.  Neither may silently become
    # current source evidence; canonical re-resolution happens before binding.
    use_prior_response_memory: bool = False
    use_prior_claim_memory: bool = False
    memory_profile_id: str | None = None
    auto_grade: bool = False
    # Auto-grading can use an independent provider/model from answer generation.
    # These execution fields are resolved server-side from the selected profile.
    auto_grade_provider: Literal["ollama", "openai"] | None = None
    auto_grade_model: str | None = None
    auto_grade_base_url: str | None = None
    auto_grade_api_key: str | None = None
    auto_grade_provider_profile_id: str | None = None
    auto_grade_generation: OllamaTouchupOptions | None = None


class PdfLlmRequest(BaseModel):
    mode: Literal["clean_text", "draft_record", "link_record", "detect_language"]
    raw_text: str = ""
    pdf_file: str | None = None
    pdf_title: str | None = None
    pdf_author: str | None = None
    pdf_page: int | None = Field(default=None, ge=1)
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    generation: OllamaTouchupOptions | None = None


class PdfPageLabelsPatch(BaseModel):
    labels: dict[int, str | None] = Field(default_factory=dict)


class PageEstimatePatch(BaseModel):
    words_per_page: int = Field(default=300, ge=50, le=2000)
    one_record_per_page: bool = True


class PdfAssetLanguagePatch(BaseModel):
    """One explicit reviewer decision for an unresolved source language."""

    language: str | None = Field(default=None, max_length=35)
    skip_language: bool = False

    @model_validator(mode="after")
    def require_one_decision(self) -> PdfAssetLanguagePatch:
        if self.skip_language == (self.language is not None):
            raise ValueError("Provide one language or set skip_language=true.")
        if self.language is not None:
            value = self.language.strip().replace("_", "-").lower()
            if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?", value):
                raise ValueError("language must be a BCP-47-style language code.")
            self.language = value
        return self


class PdfAssetMetadataPatch(BaseModel):
    """Explicit source-level metadata decisions made before corpus enrichment."""

    metadata: dict[str, Any] = Field(default_factory=dict, max_length=30)
    skip_fields: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def validate_decisions(self) -> PdfAssetMetadataPatch:
        from .source.source_text import MANIFEST_FIELDS

        allowed = set(MANIFEST_FIELDS) | {"original_language", "document_is_translation"}
        unknown = (set(self.metadata) | set(self.skip_fields)) - allowed
        if unknown:
            raise ValueError("Unsupported source metadata field(s): " + ", ".join(sorted(unknown)))
        overlap = set(self.metadata) & set(self.skip_fields)
        if overlap:
            raise ValueError("A source metadata field cannot be entered and skipped together.")
        cleaned: dict[str, Any] = {}
        for field, value in self.metadata.items():
            if value in (None, "", []):
                raise ValueError(f"Metadata field '{field}' needs a value or must be skipped.")
            if isinstance(value, str):
                value = value.strip()
                if not value:
                    raise ValueError(f"Metadata field '{field}' needs a value or must be skipped.")
            cleaned[field] = value
        self.metadata = cleaned
        self.skip_fields = sorted(set(self.skip_fields))
        if not self.metadata and not self.skip_fields:
            raise ValueError("Provide at least one metadata value or skipped field.")
        return self


class PdfSourceUnitPolicy(BaseModel):
    """How finely a source is divided into evidence units."""

    mode: Literal["default", "paragraph", "line", "sentence", "chars"] = "default"
    chars: int | None = Field(default=None, ge=60, le=20000)
    # Optional documentary-language hint for orthographic segmentation. The
    # repository also falls back to source metadata and Unicode script.
    language: str | None = Field(default=None, max_length=64)
    # "Every N paragraphs / sentences"; only meaningful for the paragraph and sentence modes.
    per: int | None = Field(default=None, ge=1, le=50)


class BuildWarningAcknowledgement(BaseModel):
    warnings: list[str] = Field(min_length=1, max_length=500)


class PdfSourceUrlImport(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    source_illegibility: float = Field(default=0, ge=0, le=100)
    page_number_detection: Literal["auto", "auto_llm", "off"] = "auto"
    provider_profile_id: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    # A browser-held (administrator) profile sends its connection with the request, as a build does.
    provider: str | None = Field(default=None, max_length=80)
    base_url: str | None = Field(default=None, max_length=2000)
    api_key: str | None = Field(default=None, max_length=4000)


class GutenbergImport(BaseModel):
    etext_id: int = Field(ge=1)
    source_illegibility: float = Field(default=0, ge=0, le=100)
    page_number_detection: Literal["auto", "auto_llm", "off"] = "auto"
    provider_profile_id: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    # A browser-held (administrator) profile sends its connection with the request, as a build does.
    provider: str | None = Field(default=None, max_length=80)
    base_url: str | None = Field(default=None, max_length=2000)
    api_key: str | None = Field(default=None, max_length=4000)


class PdfDocumentLayoutPatch(BaseModel):
    page_layout: Literal["single", "two_up"] = "single"
    reading_order: Literal["left_to_right", "right_to_left"] = "left_to_right"
    main_text_pdf_start: int | None = Field(default=None, ge=1)
    main_text_printed_start: int | None = Field(default=None, ge=1)
    main_text_slot: Literal["left", "right"] | None = None
    bibliography_pdf_start: int | None = Field(default=None, ge=1)
    thread_mode: Literal["continuous", "odd_even", "even_odd", "left_right", "right_left"] = "continuous"
    thread_a_language: str | None = None
    thread_b_language: str | None = None
    unit_policy: dict[str, Any] | None = None
    # Repeating rectangles (margin, infobox, quotation, running matter). Empty keeps the page-level thread pattern.
    layout_regions: list[dict[str, Any]] | None = Field(default=None, max_length=24)


class PdfCorpusProviderConfig(BaseModel):
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    generation: OllamaTouchupOptions | None = None


class PdfCorpusStageLimits(BaseModel):
    """Per-build structured-output budgets for corpus construction stages.

    These limits deliberately sit beside, rather than inside, the reusable
    provider profile. A corpus build can need larger/smaller output envelopes
    than ordinary metadata review without mutating the saved profile.
    """
    manifest_num_predict: int = Field(default=1800, ge=256, le=8192)
    segmentation_num_predict: int = Field(default=1200, ge=256, le=8192)
    reconciliation_num_predict: int = Field(default=1000, ge=256, le=8192)
    discourse_num_predict: int = Field(default=1600, ge=256, le=8192)
    quotation_num_predict: int = Field(default=1500, ge=256, le=8192)
    indexing_num_predict: int = Field(default=1200, ge=256, le=8192)
    segmentation_window_tokens: int = Field(default=5000, ge=1024, le=24000)


class PdfCorpusStageTimeouts(BaseModel):
    """Per-build wall-clock/read deadlines for corpus LLM stages, in seconds."""
    manifest: int = Field(default=300, ge=30, le=1800)
    segmentation: int = Field(default=300, ge=30, le=1800)
    reconciliation: int = Field(default=240, ge=30, le=1800)
    discourse: int = Field(default=240, ge=30, le=1800)
    quotation: int = Field(default=240, ge=30, le=1800)
    indexing: int = Field(default=180, ge=30, le=1800)


class PdfCorpusRecordSizing(BaseModel):
    """Soft record-length policy for retrieval-oriented corpus topology.

    Length is never semantic evidence. These values guide deterministic
    post-segmentation normalization toward readable/retrievable records while
    protected attribution and discourse structure remain higher priority.
    """
    preferred_record_chars: int = Field(default=1750, ge=100, le=12000)
    record_length_tolerance: int = Field(default=200, ge=10, le=2000)
    long_record_chars: int = Field(default=3500, ge=100, le=24000)
    absolute_record_chars: int = Field(default=6000, ge=100, le=48000)

    def model_post_init(self, __context: Any) -> None:
        preferred = self.preferred_record_chars
        tolerance = self.record_length_tolerance
        if self.long_record_chars < preferred + tolerance:
            raise ValueError("long_record_chars must be at least preferred_record_chars + record_length_tolerance")
        if self.absolute_record_chars < self.long_record_chars:
            raise ValueError("absolute_record_chars must be at least long_record_chars")


class PdfCorpusTopologyPolicy(BaseModel):
    """Explicit relationship between SourceUnits, Records, and synthetic pages."""

    mode: Literal["semantic", "source_units"] = "semantic"
    source_units_per_record: int = Field(default=1, ge=1, le=100)
    records_per_page: int | None = Field(default=None, ge=1, le=100)


class PdfCorpusExperimentArm(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    ablations: list[Literal["autofill", "blended_confidence", "rejection_memory", "reviewer_conventions", "cross_build_learning"]] = Field(default_factory=list)


class PdfCorpusExperiment(BaseModel):
    """Optional experiment conditions. Absent, a run behaves normally and records the default arm."""

    ablations: list[Literal["autofill", "blended_confidence", "rejection_memory", "reviewer_conventions", "cross_build_learning"]] = Field(default_factory=list)
    arms: list[PdfCorpusExperimentArm] = Field(default_factory=list, max_length=8)
    arm_salt: str = Field(default="", max_length=60)
    blind_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    recheck_rate: float = Field(default=0.0, ge=0.0, le=0.5)
    iaa_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    model_version: str | None = Field(default=None, max_length=120)


class PdfCorpusAutonomy(BaseModel):
    """Autonomous decision policy; it never grants human authority."""

    enabled: bool = False
    passes: int = Field(default=1, ge=0, le=3)
    min_confidence: float = Field(default=0.8, ge=0.5, le=0.99)
    unresolved: Literal["best_guess", "leave"] = "best_guess"
    accept_records: bool = True
    publish: bool = False


class PdfCorpusFieldRunGuidance(BaseModel):
    """A temporary, build-specific instruction for one metadata field."""

    model_config = ConfigDict(extra="forbid")
    instructions: str = Field(default="", max_length=1200)
    look_for: list[str] = Field(default_factory=list, max_length=40)
    required: bool = False
    # Legacy compatibility only. Missing values are represented by cELF evaluation/value state, never text placeholders.
    default_placeholder: str = Field(default="", max_length=200)

    @field_validator("instructions", mode="before")
    @classmethod
    def trim_instructions(cls, value: Any) -> str:
        return str(value or "").strip()

    @field_validator("look_for", mode="before")
    @classmethod
    def clean_terms(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("look_for must be a list of phrases")
        if len(value) > 40:
            raise ValueError("A field can have at most 40 look-for phrases")
        terms: list[str] = []
        seen: set[str] = set()
        for item in value:
            term = str(item or "").strip()
            if not term:
                continue
            if len(term) > 160:
                raise ValueError("Each look-for phrase must be 160 characters or fewer")
            if term.casefold() not in seen:
                terms.append(term)
                seen.add(term.casefold())
        return terms

    @field_validator("default_placeholder", mode="before")
    @classmethod
    def trim_placeholder(cls, value: Any) -> str:
        return str(value or "").strip()


class PdfCorpusSourceScope(BaseModel):
    """Build-specific subset of source pages; an empty list means the complete source."""

    model_config = ConfigDict(extra="forbid")
    pages: list[int] = Field(default_factory=list, max_length=10000)

    @field_validator("pages")
    @classmethod
    def normalize_pages(cls, value: list[int]) -> list[int]:
        pages = sorted(set(value))
        if any(page < 1 for page in pages):
            raise ValueError("Source pages must be positive integers")
        return pages


class PdfCorpusBuildCreate(BaseModel):
    asset_id: str = Field(min_length=1, max_length=200)
    source_scope: PdfCorpusSourceScope | None = None
    profile_id: str = Field(default="derrida-scholarly-v12", min_length=1, max_length=200)
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    provider_profile_id: str | None = None
    review_provider_profile_id: str | None = None
    review_provider: PdfCorpusProviderConfig | None = None
    generation: OllamaTouchupOptions | None = None
    use_profile_defaults: bool = True
    # Omitted means "the provider profile's concurrency": the router adopts a
    # server-stored profile's cap instead of silently starting at one slot, and
    # clamps an explicit value down to that cap. With no server profile to
    # resolve, the build keeps the historical single-slot default.
    max_concurrent_requests: ClampedConcurrency | None = None
    stage_limits: PdfCorpusStageLimits = Field(default_factory=PdfCorpusStageLimits)
    stage_timeouts: PdfCorpusStageTimeouts = Field(default_factory=PdfCorpusStageTimeouts)
    record_sizing: PdfCorpusRecordSizing = Field(default_factory=PdfCorpusRecordSizing)
    topology_policy: PdfCorpusTopologyPolicy = Field(default_factory=PdfCorpusTopologyPolicy)
    auto_enrich_work_metadata: bool = True
    experiment: PdfCorpusExperiment | None = None
    schema_id: str = Field(default="default", min_length=1, max_length=64)
    run_guidance: dict[str, PdfCorpusFieldRunGuidance] = Field(default_factory=dict, max_length=60)
    autonomous: PdfCorpusAutonomy | None = None
    auto_clean_text: bool = False
    llm_touchup_during_enrichment: bool = False
    noise_unusable_threshold: float = Field(default=45, ge=0, le=100)
    llm_assess_text_noise: bool = False
    text_cleanup_rules: list[TextCleanupRule] = Field(default_factory=_default_text_cleanup_rules)
    enrichment_mode: Literal["fast", "deep"] = "fast"
    semantic_indexing: bool = False
    # Whole-document linguistic analysis is a derived enrichment layer. "auto"
    # prefers BookNLP for English when an isolated provider is configured and
    # otherwise falls back to the installed local spaCy pipeline.
    document_intelligence_profile: Literal["none", "general", "fiction", "scholarly"] = "scholarly"
    document_nlp_provider: Literal["auto", "spacy", "booknlp"] = "auto"
    document_nlp_include_events: bool = False
    # Stage-cache policy (write-amplification plan §5): "reuse" consults the
    # shared layer store automatically (cache-first default, decision 1);
    # "scratch" recomputes every stage while still publishing its validated
    # results (decision 2 — a read bypass, never a store replacement). The
    # field persists verbatim into build.json; the bypass lives in the cache
    # client, and the build monitor's reuse visibility reflects the policy.
    stage_cache_policy: Literal["reuse", "scratch"] = "reuse"
    # Values for corpus-scoped schema fields, supplied before segmentation.
    work_metadata: dict[str, Any] = Field(default_factory=dict, max_length=60)
    # Reviewer-supplied document fields (title, document_author, ...) that detection on source load could not fill.
    document_metadata: dict[str, Any] = Field(default_factory=dict, max_length=20)

    @field_validator("run_guidance")
    @classmethod
    def bound_run_guidance(cls, value: dict[str, PdfCorpusFieldRunGuidance]) -> dict[str, PdfCorpusFieldRunGuidance]:
        total = sum(len(item.instructions) + sum(map(len, item.look_for)) for item in value.values())
        if total > 24000:
            raise ValueError("Run guidance must contain 24,000 characters or fewer in total")
        return value


class PdfCorpusManifestPatch(BaseModel):
    changes: dict[str, Any] = Field(default_factory=dict)
    expected_revision: int | None = Field(default=None, ge=1)


class PdfCorpusRecordPatch(BaseModel):
    changes: dict[str, Any] = Field(default_factory=dict)
    expected_revision: int | None = Field(default=None, ge=1)


class PdfCorpusRecordTextPatch(BaseModel):
    text: str = Field(min_length=1, max_length=500000)
    expected_revision: int | None = Field(default=None, ge=1)
    resolve_source_issues: bool = False


class PdfCorpusMetadataDecision(BaseModel):
    field: str = Field(min_length=1, max_length=120)
    value: Any = None
    confirm_no_supported_value: bool = False
    expected_revision: int | None = Field(default=None, ge=1)
    # Save the value and bind these source blocks as its evidence in one request.
    evidence_block_ids: list[str] | None = Field(default=None, max_length=500)
    # Cite the reviewer's own knowledge instead of a source span, or spans elsewhere in the same source.
    evidence_source: Literal["reviewer_knowledge"] | None = None
    evidence_note: str = Field(default="", max_length=2000)
    external_evidence_block_ids: list[str] | None = Field(default=None, max_length=100)


class PdfCorpusMetadataCacheClear(BaseModel):
    field: str | None = Field(default=None, min_length=1, max_length=120)


class PdfCorpusMetadataDecisionBatch(BaseModel):
    changes: dict[str, Any] = Field(min_length=1, max_length=60)
    confirmed_absent_fields: list[str] = Field(default_factory=list, max_length=60)
    expected_revision: int | None = Field(default=None, ge=1)


class PdfCorpusSemanticAliasSet(BaseModel):
    """A reviewer's statement that these surfaces name one identity of ``kind``."""

    kind: str = Field(min_length=1, max_length=120, pattern=r"^[a-z][a-z0-9_.-]{0,119}$")
    canonical_label: str = Field(min_length=1, max_length=200)
    aliases: list[str] = Field(default_factory=list, max_length=50)
    reason: str = Field(default="", max_length=1000)
    # Retire this active set and record the new one in its place.
    replaces: str | None = Field(default=None, max_length=64)


class PdfCorpusSemanticAliasImport(BaseModel):
    """Copy another build's reviewed identities into this one (all of them when none are named)."""

    source_build_id: str = Field(min_length=1, max_length=64)
    alias_set_ids: list[str] | None = Field(default=None, max_length=2000)


class PdfAudioVoiceAssignments(BaseModel):
    """Human names assigned to immutable diarized voice identifiers."""

    assignments: dict[str, str] = Field(default_factory=dict, max_length=100)

    @field_validator("assignments")
    @classmethod
    def valid_assignments(cls, value: dict[str, str]) -> dict[str, str]:
        normalized: dict[str, str] = {}
        for voice_id, display_name in value.items():
            if not re.fullmatch(r"SPEAKER_[1-9]\d*", voice_id):
                raise ValueError("Voice identifiers must use SPEAKER_1, SPEAKER_2, and so on.")
            name = str(display_name).strip()
            if len(name) > 200:
                raise ValueError("Speaker names must contain 200 characters or fewer.")
            normalized[voice_id] = name
        return normalized


class PdfCorpusEvidencePatch(BaseModel):
    field: str = Field(min_length=1, max_length=120)
    block_ids: list[str] = Field(default_factory=list, max_length=500)
    # D06: confidence is never fabricated. Omitted confidence stays unscored
    # (None), distinct from a genuine 0.0/1.0 endpoint.
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=2000)
    expected_revision: int | None = Field(default=None, ge=1)
    source_kind: Literal["source_span", "reviewer_knowledge"] = "source_span"
    external_block_ids: list[str] = Field(default_factory=list, max_length=100)


class PdfCorpusEvidenceSuggestLlm(BaseModel):
    """Provider selection for an LLM evidence suggestion; nothing here is persisted."""
    field: str = Field(min_length=1, max_length=120)
    provider_profile_id: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    provider: str | None = Field(default=None, max_length=40)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=5, ge=1, le=20)


class PdfCorpusRecordAccept(BaseModel):
    accepted: bool = True
    expected_revision: int | None = Field(default=None, ge=1)


class PdfCorpusRecordDisposition(BaseModel):
    disposition: Literal["pending", "accepted", "rejected"]
    reason: str = Field(default="", max_length=2000)
    expected_revision: int | None = Field(default=None, ge=1)


class PdfCorpusBulkDisposition(BaseModel):
    disposition: Literal["pending", "accepted", "rejected"]
    reason: str = Field(default="", max_length=2000)
    needs_review: bool | None = None
    filter_disposition: Literal["pending", "accepted", "rejected"] | None = None
    review_queue: Literal["ready", "issues", "metadata", "source", "topology"] | None = None
    query: str = Field(default="", max_length=500)
    record_ids: list[str] = Field(default_factory=list, max_length=500)


class PdfCorpusBulkMetadataPatch(BaseModel):
    changes: dict[str, Any] = Field(default_factory=dict)
    record_ids: list[str] = Field(default_factory=list, max_length=5000)
    apply_to_all: bool = False
    review_queue: Literal["ready", "issues", "metadata", "source", "topology", "accepted", "rejected"] | None = None
    query: str = Field(default="", max_length=500)


class PdfCorpusReviewDecision(BaseModel):
    disposition: Literal["accepted", "rejected"]
    reason: str = Field(default="", max_length=2000)
    expected_revision: int | None = Field(default=None, ge=1)
    review_queue: Literal["all", "ready", "issues", "metadata", "topology", "source", "accepted", "rejected"] | None = None


class PdfCorpusRecordMerge(BaseModel):
    direction: Literal["previous", "next"]
    expected_revision: int | None = Field(default=None, ge=1)


class PdfCorpusRecordSplit(BaseModel):
    """Split at a source block boundary or at a character offset in the record text."""
    after_block_id: str | None = Field(default=None, min_length=1, max_length=200)
    offset: int | None = Field(default=None, ge=1, le=500000)
    expected_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _one_split_point(self) -> PdfCorpusRecordSplit:
        if (self.after_block_id is None) == (self.offset is None):
            raise ValueError("Provide exactly one of after_block_id or offset.")
        return self


class PdfCorpusRecordFromSelection(BaseModel):
    """Create a new record from ``text[start:end]``; left/right text joins a neighbour or stands alone."""
    start: int = Field(ge=0, le=500000)
    end: int = Field(ge=1, le=500000)
    left: Literal["distinct", "merge_prior"] = "distinct"
    right: Literal["distinct", "merge_next"] = "distinct"
    expected_revision: int | None = Field(default=None, ge=1)


class PdfCorpusBoundaryAdjudication(BaseModel):
    direction: Literal["previous", "next"]
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    provider_profile_id: str | None = None
    generation: OllamaTouchupOptions | None = None
    use_profile_defaults: bool = True


class PdfCorpusProviderSwitch(BaseModel):
    provider_profile_id: str = Field(min_length=1, max_length=200)
    provider: Literal["ollama", "openai"] | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    generation: OllamaTouchupOptions | None = None
    # Omitted means "adopt the switched-to profile's concurrency"; an explicit
    # value is honored up to that profile's cap. The effective value is recorded
    # in the public build request like the other switched settings.
    max_concurrent_requests: ClampedConcurrency | None = None
    review_provider_profile_id: str | None = None
    review_provider: PdfCorpusProviderConfig | None = None


class PdfCorpusResumeRecordSizing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preferred_record_chars: int | None = Field(default=None, ge=100, le=12000)
    record_length_tolerance: int | None = Field(default=None, ge=10, le=2000)
    long_record_chars: int | None = Field(default=None, ge=100, le=24000)
    absolute_record_chars: int | None = Field(default=None, ge=100, le=48000)


class PdfCorpusResumeStageLimits(PdfCorpusStageLimits):
    model_config = ConfigDict(extra="forbid")


class PdfCorpusResumeStageTimeouts(PdfCorpusStageTimeouts):
    model_config = ConfigDict(extra="forbid")


class PdfCorpusBuildResume(BaseModel):
    """Sparse execution overrides; omitted/null settings preserve the saved values."""
    model_config = ConfigDict(extra="forbid")
    provider: Literal["ollama", "openai"] | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    provider_profile_id: str | None = None
    review_provider_profile_id: str | None = None
    review_provider: PdfCorpusProviderConfig | None = None
    generation: OllamaTouchupOptions | None = None
    use_profile_defaults: bool | None = None
    max_concurrent_requests: ClampedConcurrency | None = None
    stage_limits: PdfCorpusResumeStageLimits | None = None
    stage_timeouts: PdfCorpusResumeStageTimeouts | None = None
    record_sizing: PdfCorpusResumeRecordSizing | None = None
    enrichment_mode: Literal["fast", "deep"] | None = None
    semantic_indexing: bool | None = None
    document_intelligence_profile: Literal["none", "general", "fiction", "scholarly"] | None = None
    document_nlp_provider: Literal["auto", "spacy", "booknlp"] | None = None
    document_nlp_include_events: bool | None = None
    auto_clean_text: bool | None = None
    llm_touchup_during_enrichment: bool | None = None
    noise_unusable_threshold: float | None = Field(default=None, ge=0, le=100)
    llm_assess_text_noise: bool | None = None
    text_cleanup_rules: list[TextCleanupRule] | None = None


class PdfCorpusRecordRerun(BaseModel):
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    provider_profile_id: str | None = None
    review_provider_profile_id: str | None = None
    review_provider: PdfCorpusProviderConfig | None = None
    generation: OllamaTouchupOptions | None = None
    use_profile_defaults: bool = True
    # Standalone operations (single-record rerun, enrichment rerun, autonomous
    # run, schema preview) treat an omitted value as their own conservative
    # single-slot default. The build-continuation endpoints (confirm-manifest,
    # manifest regenerate, metadata retry) instead treat omission as "keep the
    # build's stored concurrency": routers/corpus_common.py
    # _resolved_build_operation_payload carries the stored value into the
    # resolved payload instead of this default. An explicit value, including 1,
    # is honored up to the resolved server profile's cap everywhere. Explicit
    # null is not part of this model's contract; omit the field to ask for
    # "keep". See tests/test_corpus_rerun_concurrency_semantics.py.
    max_concurrent_requests: ClampedConcurrency = Field(default=1)
    stage_limits: PdfCorpusStageLimits = Field(default_factory=PdfCorpusStageLimits)
    stage_timeouts: PdfCorpusStageTimeouts = Field(default_factory=PdfCorpusStageTimeouts)
    record_sizing: PdfCorpusRecordSizing = Field(default_factory=PdfCorpusRecordSizing)
    enrichment_mode: Literal["fast", "deep"] = "fast"
    experiment: PdfCorpusExperiment | None = None
    autonomous: PdfCorpusAutonomy | None = None
    semantic_indexing: bool = False
    families: list[Literal["discourse", "quotation", "indexing"]] | None = None
    scope: Literal["all", "accepted", "pending", "selected"] = "all"
    record_ids: list[str] = Field(default_factory=list, max_length=5000)
    # 1 runs a single pass; more chains passes, each learning from the last.
    passes: int = Field(default=1, ge=1, le=MAX_PASSES)


class PdfCorpusTextTouchupRequest(BaseModel):
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    provider_profile_id: str | None = None
    review_provider_profile_id: str | None = None
    review_provider: PdfCorpusProviderConfig | None = None
    generation: OllamaTouchupOptions | None = None
    use_profile_defaults: bool = True
    max_concurrent_requests: ClampedConcurrency = Field(default=1)
    stage_limits: PdfCorpusStageLimits = Field(default_factory=PdfCorpusStageLimits)
    stage_timeouts: PdfCorpusStageTimeouts = Field(default_factory=PdfCorpusStageTimeouts)
    instructions: str = Field(default="", max_length=2000)
    text: str | None = Field(default=None, min_length=1, max_length=500000)


class PdfCorpusTextTouchupProposalStatus(BaseModel):
    status: Literal["pending_review", "dismissed"]


class PdfCorpusPublishRequest(BaseModel):
    require_acceptance: bool = True
    # Compatibility path for older clients. This changes decision provenance,
    # but does not determine cELF conformance.
    accept_unreviewed: bool = False

class RAGGradeRequest(BaseModel):
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    generation: OllamaTouchupOptions | None = None
    response_record_id: str | None = None
    generation_provider: str | None = None
    generation_model: str | None = None


class RAGGradeBatchRequest(BaseModel):
    """Grade or re-grade every cached RAG response in one background job."""
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    generation: OllamaTouchupOptions | None = None
    provider_profile_id: str | None = None
    max_concurrent_requests: int = Field(default=1, ge=1, le=64)


class WorkMetadataSeed(BaseModel):
    work: str = Field(min_length=1, max_length=500)
    current_metadata: dict[str, Any] = Field(default_factory=dict)
    source_type_scope: str = Field(default="unknown", min_length=1, max_length=64)


class WorkMetadataRequest(BaseModel):
    """Fetch and propose bibliographic metadata for one or more works.

    The browser applies accepted proposals to its local corpus records; the
    background task only resolves catalogue metadata and returns proposals.
    """
    works: list[WorkMetadataSeed] = Field(min_length=1, max_length=500)
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    generation: OllamaTouchupOptions | None = None
    provider_profile_id: str | None = None


class LLMToolJobCreate(BaseModel):
    task: Literal[
        "pdf_clean_text",
        "pdf_draft_record",
        "pdf_link_record",
        "rag_grade",
        "rag_grade_batch",
        "work_metadata",
        "language_dictionary",
        "language_content_policy",
    ]
    pdf: PdfLlmRequest | None = None
    grade: RAGGradeRequest | None = None
    grade_batch: RAGGradeBatchRequest | None = None
    work_metadata: WorkMetadataRequest | None = None
    language: LanguageInstallRequest | None = None
    label: str | None = None
    provider_profile_id: str | None = None
    max_concurrent_requests: int = Field(default=1, ge=1, le=64)


class RAGConcurrencyUpdate(BaseModel):
    ollama_max_concurrent: int = Field(ge=1, le=32)

class ResearcherProviderProfilesUpdate(BaseModel):
    profiles: list[dict[str, Any]] = Field(default_factory=list, max_length=200)


class ResearcherProviderStatusRequest(BaseModel):
    id: str | None = Field(default=None, max_length=200)
    type: Literal["ollama", "openai"] = "ollama"
    base_url: str | None = None
    api_key: str | None = None


class AnnotationCreateRequest(BaseModel):
    store: str | None = Field(default=None, max_length=300)
    scope: Literal["text", "record", "work"] | None = None
    record_id: str | None = Field(default=None, max_length=500)
    work: str | None = Field(default=None, max_length=500)
    linked_record_ids: list[str] = Field(default_factory=list, max_length=100)
    parent_id: str | None = Field(default=None, max_length=200)
    page_start: int | str | None = None
    page_end: int | str | None = None
    field: str = Field(default="text", max_length=200)
    quote: str = Field(default="", max_length=10000)
    note: str = Field(default="", max_length=20000)
    tags: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_scope_targets(self) -> AnnotationCreateRequest:
        if self.scope is None:
            self.scope = "text" if self.quote.strip() else "record"
        if self.scope in {"text", "record"} and not self.record_id:
            raise ValueError("Text and record annotations require a record_id.")
        if self.scope == "work" and not self.work:
            raise ValueError("Work annotations require a work.")
        if self.scope == "text" and not self.quote.strip():
            raise ValueError("Text annotations require selected text.")
        if self.record_id and self.record_id in self.linked_record_ids:
            raise ValueError("The primary record must not be repeated in linked_record_ids.")
        return self


class AnnotationReplyRequest(BaseModel):
    note: str = Field(default="", max_length=20000)
    quote: str = Field(default="", max_length=10000)
    tags: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_content(self) -> AnnotationReplyRequest:
        if not self.note.strip() and not self.quote.strip() and not self.tags:
            raise ValueError("Replies require text or tags.")
        return self


class LanguageDictionaryUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    flag: str = Field(default="🌐", max_length=32)
    dictionary: dict[str, str] = Field(default_factory=dict)


class LanguageContentPolicyUpdate(BaseModel):
    blocked_terms: list[str] = Field(default_factory=list, max_length=150)
    contextual_terms: list[dict[str, Any]] = Field(default_factory=list, max_length=24)


class LanguageInstallRequest(BaseModel):
    code: str = Field(min_length=2, max_length=35)
    name: str | None = Field(default=None, max_length=160)
    flag: str | None = Field(default=None, max_length=32)
    resume_job_id: str | None = Field(default=None, max_length=100)
    provider: Literal["ollama", "openai"] = "ollama"
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    generation: OllamaTouchupOptions | None = None


class AuthBootstrapRequest(BaseModel):
    username: str = Field(min_length=2, max_length=80)
    password: str = Field(min_length=6, max_length=512)


class AuthLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=512)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=2, max_length=80)
    password: str = Field(min_length=6, max_length=512)
    role: str = Field(min_length=1, max_length=64)


class UserUpdateRequest(BaseModel):
    role: str | None = Field(default=None, min_length=1, max_length=64)
    active: bool | None = None
    password: str | None = Field(default=None, min_length=6, max_length=512)


class RoleCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    clone_from: str = Field(default="researcher", min_length=1, max_length=64)


class RolePermissionsUpdate(BaseModel):
    permissions: list[str] = Field(default_factory=list, max_length=200)


class PdfCorpusSecondOpinion(BaseModel):
    field: str = Field(min_length=1, max_length=80)
    value: Any = None


class MetadataSchemaPreview(PdfCorpusRecordRerun):
    """Try one group of a schema on a passage of text, without a build."""

    schema_: MetadataSchema = Field(alias="schema")
    group: str = Field(min_length=1, max_length=24)
    text: str = Field(min_length=1, max_length=20000)
    run: bool = False  # false: show the prompt only, without calling a model
