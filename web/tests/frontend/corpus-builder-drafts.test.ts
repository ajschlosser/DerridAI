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

import { ref } from "vue";
import { describe, expect, it, vi } from "vitest";
import { useCorpusBuilderDrafts } from "../../src/features/corpus-builder/composables/useCorpusBuilderDrafts";
import type { BrowserStorageUser } from "../../src/domain/browserStorageScope";

const DRAFT_KEY = "derridai.pdf-corpus-builder.draft.v2";
const RESEARCHER: BrowserStorageUser = { id: "u1", role: "researcher" };

function setup(user: BrowserStorageUser = RESEARCHER) {
  const currentUser = ref<BrowserStorageUser>(user);
  const currentBuild = ref<any | null>(null);
  const schemaId = ref("schema-1");
  const selectedAssetId = ref("asset-1");
  const selectedProviderId = ref("local");
  const manualProvider = ref<"ollama" | "openai">("ollama");
  const manualModel = ref("qwen");
  const manualBaseUrl = ref("http://localhost:11434");
  const useProfileDefaults = ref(true);
  const generationOverrides = ref<Record<string, unknown>>({});
  const concurrencyOverride = ref<{ profileId: string; value: number } | null>(null);
  const setConcurrencyOverride = vi.fn((_profileId: string, _value: number) => undefined);
  const stageLimits = ref<Record<string, number>>({ segmentation: 100 });
  const stageTimeouts = ref<Record<string, number>>({});
  const recordSizing = ref({
    preferred_record_chars: 2000,
    record_length_tolerance: 500,
    long_record_chars: 4000,
    absolute_record_chars: 6000,
  });
  const enrichmentMode = ref<"fast" | "deep">("fast");
  const semanticIndexing = ref(true);
  const documentIntelligenceProfile = ref<"none" | "general" | "fiction" | "scholarly">("none");
  const documentNlpProvider = ref<"auto" | "spacy" | "booknlp">("auto");
  const documentNlpIncludeEvents = ref(false);
  const autoCleanText = ref(true);
  const llmTouchupDuringEnrichment = ref(false);
  const noiseUnusableThreshold = ref(50);
  const llmAssessTextNoise = ref(true);
  const stageCachePolicy = ref<"reuse" | "scratch">("reuse");
  const drafts = useCorpusBuilderDrafts({
    currentBuild,
    schemaId,
    selectedAssetId,
    selectedProviderId,
    manualProvider,
    manualModel,
    manualBaseUrl,
    useProfileDefaults,
    generationOverrides,
    concurrencyOverride,
    setConcurrencyOverride,
    stageLimits,
    stageTimeouts,
    recordSizing,
    enrichmentMode,
    semanticIndexing,
    documentIntelligenceProfile,
    documentNlpProvider,
    documentNlpIncludeEvents,
    autoCleanText,
    llmTouchupDuringEnrichment,
    noiseUnusableThreshold,
    llmAssessTextNoise,
    stageCachePolicy,
    getUser: () => currentUser.value,
  });
  return {
    drafts,
    currentUser,
    currentBuild,
    selectedProviderId,
    manualProvider,
    enrichmentMode,
    documentNlpProvider,
    generationOverrides,
    stageLimits,
    noiseUnusableThreshold,
    stageCachePolicy,
    setConcurrencyOverride,
  };
}

describe("Corpus Builder browser drafts", () => {
  it("round-trips setup choices through the account-scoped draft key", () => {
    const state = setup();
    state.selectedProviderId.value = "remote";
    state.enrichmentMode.value = "deep";
    state.stageCachePolicy.value = "scratch";
    state.drafts.persistBuilderDraft();

    const key = `${DRAFT_KEY}.researcher:u1`;
    const raw = localStorage.getItem(key);
    expect(raw).toBeTruthy();
    expect(JSON.parse(raw!)).toMatchObject({
      selectedProviderId: "remote",
      enrichmentMode: "deep",
      schemaId: "schema-1",
      stageCachePolicy: "scratch",
    });

    // A later edit persists over the same key.
    state.selectedProviderId.value = "openai";
    state.drafts.persistBuilderDraft();
    expect(JSON.parse(localStorage.getItem(key)!).selectedProviderId).toBe("openai");

    // A fresh visit resumes what the last session left behind.
    state.selectedProviderId.value = "local";
    state.enrichmentMode.value = "fast";
    state.stageCachePolicy.value = "reuse";
    state.drafts.restoreBuilderDraft();
    expect(state.selectedProviderId.value).toBe("openai");
    expect(state.enrichmentMode.value).toBe("deep");
    expect(state.stageCachePolicy.value).toBe("scratch");
  });

  it("keeps one account's drafts out of another account's reach", () => {
    const state = setup();
    state.selectedProviderId.value = "remote";
    state.drafts.persistBuilderDraft();

    state.currentUser.value = { id: "u2", role: "researcher" };
    state.selectedProviderId.value = "local";
    state.drafts.restoreBuilderDraft();
    expect(state.selectedProviderId.value).toBe("local");
  });

  it("derives per-record draft keys from build, record, and account", () => {
    const state = setup();
    const researcherMeta = state.drafts.metadataDraftKey("build-1", "record-1");
    expect(researcherMeta).toBe(
      "derridai.pdf-corpus.metadata-draft.build-1.record-1.researcher:u1",
    );
    expect(state.drafts.textDraftKey("build-1", "record-1")).toBe(
      "derridai.pdf-corpus.text-draft.build-1.record-1.researcher:u1",
    );
    expect(state.drafts.metadataDraftKey("build-2", "record-1")).not.toBe(researcherMeta);

    state.currentUser.value = { id: "u2", role: "researcher" };
    expect(state.drafts.metadataDraftKey("build-1", "record-1")).not.toBe(researcherMeta);

    // Without a signed-in account the key stays unscoped.
    state.currentUser.value = null;
    expect(state.drafts.textDraftKey("build-1", "record-1")).toBe(
      "derridai.pdf-corpus.text-draft.build-1.record-1",
    );
  });

  it("ignores a corrupt draft instead of breaking Setup", () => {
    const state = setup();
    localStorage.setItem(`${DRAFT_KEY}.researcher:u1`, "{not json");
    expect(() => state.drafts.restoreBuilderDraft()).not.toThrow();
    expect(state.selectedProviderId.value).toBe("local");
  });

  it("rejects draft values outside the known vocabularies", () => {
    const state = setup();
    localStorage.setItem(
      `${DRAFT_KEY}.researcher:u1`,
      JSON.stringify({
        selectedProviderId: "remote",
        manualProvider: "grok",
        enrichmentMode: "turbo",
        documentNlpProvider: "stanford",
        noiseUnusableThreshold: "abc",
        stageCachePolicy: "sometimes",
      }),
    );
    state.drafts.restoreBuilderDraft();
    expect(state.selectedProviderId.value).toBe("remote");
    expect(state.manualProvider.value).toBe("ollama");
    expect(state.enrichmentMode.value).toBe("fast");
    expect(state.documentNlpProvider.value).toBe("auto");
    expect(state.noiseUnusableThreshold.value).toBe(50);
    expect(state.stageCachePolicy.value).toBe("reuse");
  });

  it("clamps the restored noise threshold into its percentage range", () => {
    const state = setup();
    localStorage.setItem(
      `${DRAFT_KEY}.researcher:u1`,
      JSON.stringify({ noiseUnusableThreshold: 150 }),
    );
    state.drafts.restoreBuilderDraft();
    expect(state.noiseUnusableThreshold.value).toBe(100);
    localStorage.setItem(
      `${DRAFT_KEY}.researcher:u1`,
      JSON.stringify({ noiseUnusableThreshold: -5 }),
    );
    state.drafts.restoreBuilderDraft();
    expect(state.noiseUnusableThreshold.value).toBe(0);
  });

  it("merges map-shaped settings and replaces the generation overrides", () => {
    const state = setup();
    state.stageLimits.value = { segmentation: 100, manifest: 200 };
    state.generationOverrides.value = { temperature: 0.7 };
    localStorage.setItem(
      `${DRAFT_KEY}.researcher:u1`,
      JSON.stringify({ stageLimits: { segmentation: 5 }, generationOverrides: { num_ctx: 4096 } }),
    );
    state.drafts.restoreBuilderDraft();
    expect(state.stageLimits.value).toEqual({ segmentation: 5, manifest: 200 });
    // Overrides are one policy object: the draft replaces it wholesale.
    expect(state.generationOverrides.value).toEqual({ num_ctx: 4096 });
  });

  it("restores only a profile-scoped concurrency override", () => {
    const state = setup();
    const write = (override: unknown) => {
      localStorage.setItem(
        `${DRAFT_KEY}.researcher:u1`,
        JSON.stringify({ concurrencyOverride: override }),
      );
      state.drafts.restoreBuilderDraft();
    };
    write({ profileId: "profile-1", value: 7 });
    expect(state.setConcurrencyOverride).toHaveBeenCalledWith("profile-1", 7);

    // An override without a profile scope would pin a stale number across
    // profile changes, so it is dropped instead.
    state.setConcurrencyOverride.mockClear();
    write({ value: 7 });
    expect(state.setConcurrencyOverride).not.toHaveBeenCalled();
    write({ profileId: "profile-1", value: "abc" });
    expect(state.setConcurrencyOverride).not.toHaveBeenCalled();
  });

  it("does not persist while a build owns the builder", () => {
    const state = setup();
    state.currentBuild.value = { build_id: "build-1" };
    state.drafts.persistBuilderDraft();
    expect(localStorage.getItem(`${DRAFT_KEY}.researcher:u1`)).toBeNull();
  });

  it("degrades to no drafts when browser storage is unavailable", () => {
    const state = setup();
    state.selectedProviderId.value = "remote";
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("storage blocked");
    });
    expect(() => state.drafts.persistBuilderDraft()).not.toThrow();

    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("storage blocked");
    });
    expect(() => state.drafts.restoreBuilderDraft()).not.toThrow();
    expect(state.selectedProviderId.value).toBe("remote");
  });
});
