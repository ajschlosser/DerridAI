/*
 * This file is part of DerridAI, a cELF-compliant research workspace
 * Copyright © 2026  Aaron John Schlosser, PhD
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as
 * published by the Free Software Foundation, either version 3 of the
 * License, or (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */

import { apiRequest } from "../http";
import type { CorpusBuild, CorpusRecord, EnrichmentMetrics, HumanEvidenceSource } from "./types";
import { LEGACY_CORPUS_BASE, legacyCorpusUrl } from "./compatibility";

export interface EvidenceSuggestion {
  block_id: string;
  source_unit_id?: string;
  reason: string;
  method: string;
  score?: number;
  lexical_score?: number | null;
  lexical_method?: string;
  lexical_reason?: string;
  semantic_score?: number | null;
  semantic_method?: string;
  semantic_reason?: string;
  semantic_status?: "available" | "fallback" | "no_match";
  signals?: {
    lexical?: { score?: number | null; method?: string; reason?: string; status?: string };
    semantic?: { score?: number | null; method?: string; reason?: string; status?: string };
  };
  /** LLM choices only: whether a deterministic text match also supports the block. */
  lexical_support?: boolean;
}

export interface EvidenceSuggestionStatus {
  semantic?: "available" | "fallback";
  reason?: string;
}

export interface EvidenceSuggestionsResponse {
  items: EvidenceSuggestion[];
  status?: EvidenceSuggestionStatus;
}

/** Authoritative state returned after one or several reviewer metadata decisions. */
export interface MetadataDecisionResult {
  applied: boolean;
  record: CorpusRecord;
  build: CorpusBuild;
  changed_fields: string[];
  /** Fields owed a blind second opinion: the answer was logged and the record left unchanged. */
  deferred_fields: string[];
  /** Non-fatal problems in derived memory; the decisions themselves were saved. */
  warnings: string[];
}

/** One reviewed precedent, exactly as metadata enrichment would see it. */
export interface MetadataPrecedent {
  exemplar_id?: string;
  record_id: string;
  record_revision?: number | null;
  value: unknown;
  /** Absent for an ordinary positive precedent. */
  kind?: "correction" | "absence";
  /** For a correction: the model value the reviewer rejected. */
  rejected_value?: unknown;
  similarity?: number;
  /** False for older decisions without reviewed evidence (record excerpt only). */
  evidence_bound: boolean;
  evidence?: string;
  excerpt?: string;
  /** Present only when the field's declared analogy conditions were compared and agree. */
  match?: { tier: "matched"; fields: string[] };
  /**
   * Blocks of the record under review ranked against this precedent's evidence. Advisory: they
   * bind nothing, and they never come from the precedent's own record.
   */
  candidate_source_units?: PrecedentCandidateUnit[];
}

/** One of this record's own source blocks that resembles a precedent's reviewed evidence. */
export interface PrecedentCandidateUnit {
  block_id: string;
  score: number;
  method: string;
  source_unit_id?: string;
  page?: number;
  printed_page_label?: string;
  start?: number;
  end?: number;
}

export interface MetadataPrecedents {
  field: string;
  record_id: string;
  /** "enrichment": kept from the last metadata enrichment and re-verified; "live": searched now. */
  source?: "enrichment" | "live";
  computed_at?: string;
  mode: "semantic" | "lexical" | "none";
  fallback_reason: string;
  /** Kept precedents that changed or are hidden from this reviewer since enrichment; not shown. */
  stale_count?: number;
  /** Kept batch results defer advisory source-unit ranking until the field disclosure opens. */
  candidates_pending?: boolean;
  items: MetadataPrecedent[];
  /** Live searches only: the remap pipeline that ranked each item's candidate source units. */
  candidate_pipeline?: {
    feature: string;
    pipeline_id: string;
    pipeline_version: number;
    pipeline_hash: string;
    trace_id: string;
    trace_warning?: string;
  };
}

/** A reviewer-validated Research claim whose support cites a record. */
export interface RecordResearchClaim {
  claim_id: string;
  claim_text: string;
  run_id?: string | null;
  validated_by?: string | null;
  validated_at?: string | null;
  relation?: string | null;
  record_revision?: number | null;
  citation: { inline?: string; full?: string };
  /** "stale": bound to an earlier revision or source; never applied to the current text. */
  binding_status: "current" | "stale" | "unresolved";
  /**
   * Whether the claim's quoted words match the bound source (cELF remediation
   * R25) — a separate question from whether the locator resolves. Absent when
   * the check did not run: an unchecked quotation is never a match.
   */
  quotation_status?: "unchecked" | "matched" | "failed" | "indeterminate";
  /**
   * Backend English prose for a revision contradiction (W8b). The UI renders
   * its own locale text from ``revision_warning_kind`` and the revisions
   * instead of quoting this string.
   */
  revision_warning?: string | null;
  /**
   * Structured half of the revision warning: ``"moved"`` when the cited
   * Record was revised after validation, ``"undeclared"`` when it declares
   * no current revision (D26: a visible failure, never a silent pass).
   */
  revision_warning_kind?: "moved" | "undeclared" | null;
  /** The cited Record's parsed current revision, or null when undeclared. */
  current_record_revision?: number | null;
}

const recordUrl = (buildId: string, recordId: string) =>
  `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}`;

export const corpusMetadataApi = {
  suggestEvidence: (buildId: string, recordId: string, field: string) =>
    apiRequest<EvidenceSuggestionsResponse>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/evidence-suggestions?field=${encodeURIComponent(field)}`,
    ),
  suggestEvidenceLlm: (
    buildId: string,
    recordId: string,
    field: string,
    request: Record<string, unknown>,
  ) =>
    apiRequest<{ items: EvidenceSuggestion[] }>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/evidence-suggestions/llm`,
      { method: "POST", body: JSON.stringify({ ...request, field }) },
    ),
  precedents: (
    buildId: string,
    recordId: string,
    field: string,
    refresh = false,
    signal?: AbortSignal,
  ) =>
    apiRequest<MetadataPrecedents>(
      `${recordUrl(buildId, recordId)}/precedents?field=${encodeURIComponent(field)}${refresh ? "&refresh=true" : ""}`,
      { signal },
    ),
  /** Every field's precedents kept from the last enrichment; fields not kept are absent. */
  fieldPrecedents: (buildId: string, recordId: string) =>
    apiRequest<{ record_id: string; fields: Record<string, MetadataPrecedents> }>(
      `${recordUrl(buildId, recordId)}/field-precedents`,
    ),
  researchClaims: (buildId: string, recordId: string) =>
    apiRequest<{ items: RecordResearchClaim[] }>(`${recordUrl(buildId, recordId)}/research-claims`),
  metadataDecision: (
    buildId: string,
    recordId: string,
    field: string,
    value: unknown,
    expectedRevision?: number,
    confirmNoSupportedValue = false,
    evidenceBlockIds?: string[],
    humanSource?: HumanEvidenceSource,
  ) =>
    apiRequest<MetadataDecisionResult>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/metadata-decision`,
      {
        method: "POST",
        body: JSON.stringify({
          field,
          value,
          expected_revision: expectedRevision,
          confirm_no_supported_value: confirmNoSupportedValue,
          // Only sent when the reviewer saved with selected text as evidence.
          evidence_block_ids: evidenceBlockIds,
          // Only sent when the reviewer cites their own knowledge, or spans elsewhere in the same source.
          evidence_source: humanSource?.source,
          evidence_note: humanSource?.note,
          external_evidence_block_ids: humanSource?.externalBlockIds,
        }),
      },
    ),
  metadataDecisionBatch: (
    buildId: string,
    recordId: string,
    changes: Record<string, unknown>,
    expectedRevision?: number,
    confirmedAbsentFields: string[] = [],
  ) =>
    apiRequest<MetadataDecisionResult>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/metadata-decisions`,
      {
        method: "POST",
        body: JSON.stringify({
          changes,
          confirmed_absent_fields: confirmedAbsentFields,
          expected_revision: expectedRevision,
        }),
      },
    ),
  metadataCache: (buildId: string, recordId: string, field: string) =>
    apiRequest<{ suggestions: Record<string, unknown> }>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/metadata-cache?field=${encodeURIComponent(field)}`,
    ),
  clearMetadataCache: (buildId: string, recordId: string, field?: string) =>
    apiRequest<{ cleared: number }>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/metadata-cache`,
      {
        method: "DELETE",
        body: JSON.stringify(field ? { field } : {}),
      },
    ),
  clearAllMetadataCache: () =>
    apiRequest<{ cleared: number }>(legacyCorpusUrl("metadata-cache"), { method: "DELETE" }),
  bulkMetadata: (
    buildId: string,
    changes: Record<string, unknown>,
    options: {
      recordIds?: string[];
      applyToAll?: boolean;
      reviewQueue?: string | null;
      query?: string;
    } = {},
  ) =>
    apiRequest<{
      changed: number;
      record_ids: string[];
      queue_counts?: CorpusBuild["review_queue_counts"];
    }>(`${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/metadata`, {
      method: "PATCH",
      body: JSON.stringify({
        changes,
        record_ids: options.recordIds || [],
        apply_to_all: Boolean(options.applyToAll),
        review_queue:
          options.reviewQueue && !["all"].includes(options.reviewQueue)
            ? options.reviewQueue
            : null,
        query: options.query || "",
      }),
    }),
  requeueMetadata: (buildId: string, recordId: string, payload: Record<string, unknown>) =>
    apiRequest<CorpusBuild>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/rerun-metadata`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  patchMetadata: (
    buildId: string,
    recordId: string,
    changes: Record<string, unknown>,
    expectedRevision?: number,
    includeState = false,
  ) =>
    apiRequest<
      | CorpusRecord
      | {
          record: CorpusRecord;
          build: CorpusBuild;
          queue_counts?: CorpusBuild["review_queue_counts"];
        }
    >(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/metadata${includeState ? "?include_state=true" : ""}`,
      { method: "PATCH", body: JSON.stringify({ changes, expected_revision: expectedRevision }) },
    ),
  patchEvidence: (
    buildId: string,
    recordId: string,
    field: string,
    blockIds: string[],
    confidence = 1,
    reason = "",
    expectedRevision?: number,
    /** Spans cited from other records. The patch replaces the field's evidence, so send the ones to keep. */
    externalBlockIds: string[] = [],
  ) =>
    apiRequest<CorpusRecord>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/evidence`,
      {
        method: "PATCH",
        body: JSON.stringify({
          field,
          block_ids: blockIds,
          confidence,
          reason,
          expected_revision: expectedRevision,
          external_block_ids: externalBlockIds,
        }),
      },
    ),
  retryMetadata: (buildId: string, payload: Record<string, unknown>) =>
    apiRequest<CorpusBuild>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/metadata/retry`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  rerunMetadata: (buildId: string, recordId: string, payload: Record<string, unknown>) =>
    apiRequest<CorpusRecord>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/records/${encodeURIComponent(recordId)}/rerun-metadata`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  enrichmentMetrics: (buildId: string) =>
    apiRequest<EnrichmentMetrics>(
      `${LEGACY_CORPUS_BASE}/corpus-enrichment-metrics?build_id=${encodeURIComponent(buildId)}`,
    ),
  rerunMetadataEnrichment: (buildId: string, payload: Record<string, unknown>) =>
    apiRequest<CorpusBuild>(
      `${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/metadata/enrich`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  editorialMemory: (buildId: string) =>
    apiRequest<{
      conventions: Record<string, { value: unknown; confirmed_records: number }>;
      examples: Record<
        string,
        Array<{ record_id: string; value: unknown; similarity: number; excerpt: string }>
      >;
      reset_at?: string | null;
      convention_count: number;
      example_count: number;
    }>(`${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/editorial-memory`),
  resetEditorialMemory: (buildId: string) =>
    apiRequest<{
      conventions: Record<string, { value: unknown; confirmed_records: number }>;
      examples: Record<
        string,
        Array<{ record_id: string; value: unknown; similarity: number; excerpt: string }>
      >;
      reset_at?: string | null;
      convention_count: number;
      example_count: number;
    }>(`${LEGACY_CORPUS_BASE}/corpus-builds/${encodeURIComponent(buildId)}/editorial-memory`, {
      method: "DELETE",
    }),
};
