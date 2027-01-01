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

import type { Ref } from "vue";
import type { CorpusBuild } from "../../../api/corpus";
import {
  accountScopedBrowserStorageKey,
  type BrowserStorageUser,
} from "../../../domain/browserStorageScope";
import type { RecordSizingPolicy } from "../../../types/corpus";

interface CorpusBuilderDraftsOptions {
  currentBuild: Ref<CorpusBuild | null>;
  schemaId: Ref<string>;
  selectedAssetId: Ref<string>;
  selectedProviderId: Ref<string>;
  manualProvider: Ref<"ollama" | "openai">;
  manualModel: Ref<string>;
  manualBaseUrl: Ref<string>;
  useProfileDefaults: Ref<boolean>;
  generationOverrides: Ref<Record<string, unknown>>;
  concurrencyOverride: Ref<{ profileId: string; value: number } | null>;
  setConcurrencyOverride: (profileId: string, value: number) => void;
  stageLimits: Ref<Record<string, number>>;
  stageTimeouts: Ref<Record<string, number>>;
  recordSizing: Ref<RecordSizingPolicy>;
  enrichmentMode: Ref<"fast" | "deep">;
  semanticIndexing: Ref<boolean>;
  documentIntelligenceProfile: Ref<"none" | "general" | "fiction" | "scholarly">;
  documentNlpProvider: Ref<"auto" | "spacy" | "booknlp">;
  documentNlpIncludeEvents: Ref<boolean>;
  autoCleanText: Ref<boolean>;
  llmTouchupDuringEnrichment: Ref<boolean>;
  noiseUnusableThreshold: Ref<number>;
  llmAssessTextNoise: Ref<boolean>;
  stageCachePolicy: Ref<"reuse" | "scratch">;
  getUser: () => BrowserStorageUser;
}

/**
 * Persists and restores the builder's browser-local drafts.
 *
 * While no build is active, Setup remembers provider, enrichment, and sizing
 * choices under an account-scoped key so a reviewer's next visit resumes
 * where they left off. Per-record text and metadata drafts use their own
 * account-scoped keys, letting an interrupted review be recovered without
 * touching authoritative state. All storage access is best-effort: blocked
 * or full localStorage degrades to "no drafts," never an error.
 */
export function useCorpusBuilderDrafts(options: CorpusBuilderDraftsOptions) {
  const DRAFT_KEY = "derridai.pdf-corpus-builder.draft.v2";
  const builderDraftStorageKey = () => accountScopedBrowserStorageKey(DRAFT_KEY, options.getUser());
  function restoreBuilderDraft() {
    try {
      const raw = localStorage.getItem(builderDraftStorageKey());
      if (!raw) return;
      const draft = JSON.parse(raw) as Record<string, unknown>;
      if (typeof draft.selectedProviderId === "string")
        options.selectedProviderId.value = draft.selectedProviderId;
      if (typeof draft.schemaId === "string") options.schemaId.value = draft.schemaId;
      if (typeof draft.selectedAssetId === "string")
        options.selectedAssetId.value = draft.selectedAssetId;
      if (
        typeof draft.manualProvider === "string" &&
        (draft.manualProvider === "ollama" || draft.manualProvider === "openai")
      )
        options.manualProvider.value = draft.manualProvider;
      if (typeof draft.manualModel === "string") options.manualModel.value = draft.manualModel;
      if (typeof draft.manualBaseUrl === "string")
        options.manualBaseUrl.value = draft.manualBaseUrl;
      if (typeof draft.useProfileDefaults === "boolean")
        options.useProfileDefaults.value = draft.useProfileDefaults;
      if (draft.generationOverrides && typeof draft.generationOverrides === "object")
        options.generationOverrides.value = { ...draft.generationOverrides };
      if (draft.stageLimits && typeof draft.stageLimits === "object")
        options.stageLimits.value = { ...options.stageLimits.value, ...draft.stageLimits };
      if (draft.stageTimeouts && typeof draft.stageTimeouts === "object")
        options.stageTimeouts.value = { ...options.stageTimeouts.value, ...draft.stageTimeouts };
      if (draft.recordSizing && typeof draft.recordSizing === "object")
        options.recordSizing.value = { ...options.recordSizing.value, ...draft.recordSizing };
      // Only an explicit, profile-scoped override is restored. Older drafts saved
      // the effective value, which is indistinguishable from a profile-derived
      // default; restoring that as an override would pin a stale number against
      // a freshly selected profile. Deriving from the profile is the correct
      // default, and the next field edit recaptures explicit intent.
      const draftOverride = draft.concurrencyOverride;
      if (draftOverride && typeof draftOverride === "object") {
        const override = draftOverride as Record<string, unknown>;
        if (typeof override.profileId === "string" && Number.isFinite(Number(override.value)))
          options.setConcurrencyOverride(override.profileId, Number(override.value));
      }
      if (draft.enrichmentMode === "fast" || draft.enrichmentMode === "deep")
        options.enrichmentMode.value = draft.enrichmentMode;
      if (typeof draft.semanticIndexing === "boolean")
        options.semanticIndexing.value = draft.semanticIndexing;
      if (
        draft.documentIntelligenceProfile === "none" ||
        draft.documentIntelligenceProfile === "general" ||
        draft.documentIntelligenceProfile === "fiction" ||
        draft.documentIntelligenceProfile === "scholarly"
      )
        options.documentIntelligenceProfile.value = draft.documentIntelligenceProfile;
      if (
        draft.documentNlpProvider === "auto" ||
        draft.documentNlpProvider === "spacy" ||
        draft.documentNlpProvider === "booknlp"
      )
        options.documentNlpProvider.value = draft.documentNlpProvider;
      if (typeof draft.documentNlpIncludeEvents === "boolean")
        options.documentNlpIncludeEvents.value = draft.documentNlpIncludeEvents;
      if (typeof draft.autoCleanText === "boolean")
        options.autoCleanText.value = draft.autoCleanText;
      if (typeof draft.llmTouchupDuringEnrichment === "boolean")
        options.llmTouchupDuringEnrichment.value = draft.llmTouchupDuringEnrichment;
      if (Number.isFinite(Number(draft.noiseUnusableThreshold)))
        options.noiseUnusableThreshold.value = Math.max(
          0,
          Math.min(100, Number(draft.noiseUnusableThreshold)),
        );
      if (typeof draft.llmAssessTextNoise === "boolean")
        options.llmAssessTextNoise.value = draft.llmAssessTextNoise;
      if (draft.stageCachePolicy === "reuse" || draft.stageCachePolicy === "scratch")
        options.stageCachePolicy.value = draft.stageCachePolicy;
    } catch {
      /* ignore stale browser drafts */
    }
  }
  function persistBuilderDraft() {
    if (options.currentBuild.value) return;
    try {
      localStorage.setItem(
        builderDraftStorageKey(),
        JSON.stringify({
          selectedProviderId: options.selectedProviderId.value,
          schemaId: options.schemaId.value,
          selectedAssetId: options.selectedAssetId.value,
          manualProvider: options.manualProvider.value,
          manualModel: options.manualModel.value,
          manualBaseUrl: options.manualBaseUrl.value,
          useProfileDefaults: options.useProfileDefaults.value,
          generationOverrides: options.generationOverrides.value,
          stageLimits: options.stageLimits.value,
          stageTimeouts: options.stageTimeouts.value,
          recordSizing: options.recordSizing.value,
          // Persist the explicit override, not the effective value: the effective
          // value is derived from the selected profile and would pin a stale
          // number across sessions and profile changes.
          concurrencyOverride: options.concurrencyOverride.value,
          enrichmentMode: options.enrichmentMode.value,
          semanticIndexing: options.semanticIndexing.value,
          documentIntelligenceProfile: options.documentIntelligenceProfile.value,
          documentNlpProvider: options.documentNlpProvider.value,
          documentNlpIncludeEvents: options.documentNlpIncludeEvents.value,
          autoCleanText: options.autoCleanText.value,
          llmTouchupDuringEnrichment: options.llmTouchupDuringEnrichment.value,
          noiseUnusableThreshold: options.noiseUnusableThreshold.value,
          llmAssessTextNoise: options.llmAssessTextNoise.value,
          stageCachePolicy: options.stageCachePolicy.value,
        }),
      );
    } catch {
      /* storage may be unavailable */
    }
  }
  function metadataDraftKey(buildId: string, recordId: string) {
    return accountScopedBrowserStorageKey(
      `derridai.pdf-corpus.metadata-draft.${buildId}.${recordId}`,
      options.getUser(),
    );
  }
  function textDraftKey(buildId: string, recordId: string) {
    return accountScopedBrowserStorageKey(
      `derridai.pdf-corpus.text-draft.${buildId}.${recordId}`,
      options.getUser(),
    );
  }

  return {
    restoreBuilderDraft,
    persistBuilderDraft,
    metadataDraftKey,
    textDraftKey,
  };
}
