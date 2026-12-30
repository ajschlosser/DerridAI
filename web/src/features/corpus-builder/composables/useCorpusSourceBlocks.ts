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

import { computed, watch, type ComputedRef, type Ref } from "vue";
import {
  corpusBuilderApi,
  type CorpusBuild,
  type CorpusRecord,
  type SourceBlock,
} from "../../../api/corpus";
import type { MetadataSchema } from "../../../api/metadataSchemas";
import type { BrowserStorageUser } from "../../../domain/browserStorageScope";
import { allEvidenceBlockIds } from "../../../domain/metadataEvidence";
import type { CorpusWorkspace } from "../domain/workspace";
import { evidenceCandidateFieldNames } from "../domain/recordMetadata";
import type { ReviewInspectorTab, ReviewWorkspaceMode } from "./useCorpusReviewWorkspace";

interface CorpusSourceBlocksOptions {
  currentBuild: Ref<CorpusBuild | null>;
  selectedRecord: Ref<CorpusRecord | null>;
  selectedBuildId: Ref<string>;
  selectedAssetId: Ref<string>;
  selectedEvidenceField: Ref<string>;
  selectedSchema: Ref<MetadataSchema | null>;
  sourceBlocks: Ref<SourceBlock[]>;
  focusView: Ref<boolean>;
  workspaceMode: ComputedRef<CorpusWorkspace>;
  reviewWorkspaceMode: Ref<ReviewWorkspaceMode>;
  reviewInspectorTab: Ref<ReviewInspectorTab>;
  getUser: () => BrowserStorageUser;
  resolveMetadataField: (
    field: string,
    value: unknown,
    evidenceBlockId?: string,
  ) => Promise<unknown>;
  setMessage: (message: string, tone?: "error" | "notice") => void;
  t: (key: string, fallback?: string) => string;
}

/**
 * Loads the source blocks behind the open Record and matches the reviewer's
 * text selection to them for evidence binding. Owns the demand-driven block
 * cache (which review surfaces need blocks, when the cache is stale, and
 * which in-flight request may still write), the evidence computeds the
 * inspector and focus review render, and the "save and use selected text as
 * evidence" resolution. The `sourceBlocks` ref itself stays with the caller:
 * build resets and selection clearing write it directly.
 */
export function useCorpusSourceBlocks(options: CorpusSourceBlocksOptions) {
  function normalizedEvidenceWords(value: string) {
    return new Set(
      value
        .toLocaleLowerCase()
        .split(/[^\p{L}\p{N}]+/u)
        .map((item) => item.trim())
        .filter((item) => item.length > 2),
    );
  }

  function evidenceBlockForSelection(selectedText: string) {
    const selected = selectedText.replace(/\s+/g, " ").trim().toLocaleLowerCase();
    if (!options.selectedRecord.value || !selected) return null;
    const allowedIds = new Set((options.selectedRecord.value.source_block_ids || []).map(String));
    const candidates = options.sourceBlocks.value.filter((block) =>
      allowedIds.has(String(block.block_id)),
    );
    const exact = candidates.find((item) =>
      String(item.text || "")
        .replace(/\s+/g, " ")
        .toLocaleLowerCase()
        .includes(selected),
    );
    if (exact) return exact;
    const wanted = normalizedEvidenceWords(selected);
    let best: (typeof candidates)[number] | null = null;
    let score = 0;
    for (const item of candidates) {
      const words = normalizedEvidenceWords(String(item.text || ""));
      const overlap = [...wanted].filter((word) => words.has(word)).length;
      const next = wanted.size ? overlap / wanted.size : 0;
      if (next > score) {
        score = next;
        best = item;
      }
    }
    return score >= 0.45 ? best : null;
  }

  /**
   * "Save and use selected text as evidence": one optimistic save of the value together with the
   * nearest source block as its evidence. The reviewer stays on the metadata tab and the field
   * list moves on to the next value awaiting review.
   */
  async function resolveMetadataWithSelectionEvidence(
    field: string,
    value: unknown,
    selectedText: string,
  ) {
    if (loadedSourceBlockContext !== sourceBlockContext.value) {
      const context = sourceBlockContext.value;
      try {
        await refreshBlocks(context, ++sourceBlockRequestVersion, true);
      } catch (exc: unknown) {
        options.setMessage(exc instanceof Error ? exc.message : String(exc), "error");
        return;
      }
      if (sourceBlockContext.value !== context || loadedSourceBlockContext !== context) return;
    }
    const block = evidenceBlockForSelection(selectedText);
    if (!block?.block_id) {
      // Nothing in this record matches the selection: keep the value, say why, and bind no evidence.
      options.setMessage(options.t("pdf_corpus.selection_no_matching_block"), "error");
      await options.resolveMetadataField(field, value);
      return;
    }
    await options.resolveMetadataField(field, value, String(block.block_id));
  }

  const evidenceBlockIds = computed(() => {
    if (!options.selectedRecord.value) return new Set<string>();
    if (options.selectedEvidenceField.value) {
      const info =
        options.selectedRecord.value.metadata_evidence?.[options.selectedEvidenceField.value];
      return new Set(allEvidenceBlockIds(info));
    }
    return new Set(
      Object.values(options.selectedRecord.value.metadata_evidence || {}).flatMap((info) =>
        allEvidenceBlockIds(info),
      ),
    );
  });
  const evidenceCandidateFields = computed(() => {
    const record = options.selectedRecord.value;
    if (!record) return [];
    return evidenceCandidateFieldNames(
      record as unknown as Record<string, unknown>,
      options.currentBuild.value?.schema || options.selectedSchema.value,
    );
  });
  const visibleBlocks = computed(() => {
    const record = options.selectedRecord.value;
    const ids = new Set(
      [
        ...(record?.source_block_ids || []),
        ...(record?.source_unit_ids || []),
        ...((record?.source_spans || [])
          .map((span) => span.source_unit_id || span.block_id)
          .filter(Boolean) as string[]),
      ].map(String),
    );
    return options.sourceBlocks.value.filter((block) => ids.has(block.block_id));
  });

  const sourceBlocksActive = computed(
    () =>
      ((options.focusView.value ||
        (options.workspaceMode.value === "review" &&
          options.reviewWorkspaceMode.value === "record")) &&
        (options.reviewInspectorTab.value === "evidence" ||
          options.reviewInspectorTab.value === "source")) ||
      (!options.focusView.value &&
        options.workspaceMode.value === "review" &&
        options.reviewWorkspaceMode.value === "source"),
  );
  let sourceBlockRequestVersion = 0;
  let loadedSourceBlockContext = "";
  function invalidateSourceBlockLoads() {
    ++sourceBlockRequestVersion;
  }
  const sourceBlockContext = computed(() =>
    JSON.stringify([
      options.getUser()?.id,
      options.selectedBuildId.value,
      options.selectedAssetId.value,
      options.selectedRecord.value?.record_id,
      options.selectedRecord.value?.record_revision,
      options.selectedRecord.value?.source_block_ids,
      options.selectedRecord.value?.source_unit_ids,
      options.selectedRecord.value?.source_spans,
    ]),
  );
  async function refreshBlocks(context: string, requestVersion: number, explicitDemand = false) {
    const buildId = options.selectedBuildId.value;
    const assetId = options.selectedAssetId.value;
    const record = options.selectedRecord.value;
    const recordId = record?.record_id;
    const ids = [
      ...(record?.source_block_ids || []),
      ...(record?.source_unit_ids || []),
      ...((record?.source_spans || [])
        .map((span) => span.source_unit_id || span.block_id)
        .filter(Boolean) as string[]),
    ]
      .map(String)
      .filter((id, index, all) => all.indexOf(id) === index);
    if (!options.selectedAssetId.value || !ids.length) {
      options.sourceBlocks.value = [];
      loadedSourceBlockContext = context;
      return;
    }
    const result = await corpusBuilderApi.blocks(assetId, 0, Math.min(1000, ids.length), ids);
    if (
      options.selectedBuildId.value === buildId &&
      options.selectedAssetId.value === assetId &&
      options.selectedRecord.value?.record_id === recordId &&
      sourceBlockContext.value === context &&
      (sourceBlocksActive.value || explicitDemand) &&
      sourceBlockRequestVersion === requestVersion
    ) {
      options.sourceBlocks.value = result.items;
      loadedSourceBlockContext = context;
    }
  }
  watch(
    [sourceBlocksActive, sourceBlockContext],
    ([active, context], previous) => {
      const requestVersion = ++sourceBlockRequestVersion;
      if (context !== previous?.[1]) {
        options.sourceBlocks.value = [];
        loadedSourceBlockContext = "";
      }
      if (!active || loadedSourceBlockContext === context) return;
      void refreshBlocks(context, requestVersion).catch((exc: unknown) => {
        if (sourceBlockRequestVersion === requestVersion && sourceBlocksActive.value)
          options.setMessage(exc instanceof Error ? exc.message : String(exc), "error");
      });
    },
    { immediate: true },
  );

  return {
    resolveMetadataWithSelectionEvidence,
    evidenceBlockIds,
    evidenceCandidateFields,
    visibleBlocks,
    invalidateSourceBlockLoads,
  };
}
