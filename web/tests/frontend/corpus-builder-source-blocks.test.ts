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

import { computed, ref } from "vue";
import { flushPromises } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

const corpusBuilderApi = vi.hoisted(() => ({
  blocks: vi.fn(),
}));

vi.mock("../../src/api/corpus", async () => {
  const actual =
    await vi.importActual<typeof import("../../src/api/corpus")>("../../src/api/corpus");
  return { ...actual, corpusBuilderApi };
});

import { useCorpusSourceBlocks } from "../../src/features/corpus-builder/composables/useCorpusSourceBlocks";
import type { CorpusWorkspace } from "../../src/features/corpus-builder/domain/workspace";

function block(blockId: string, text: string) {
  return {
    block_id: blockId,
    page: 1,
    bbox: [],
    type: "text",
    text,
    extraction_method: "pdf",
    confidence: 1,
  };
}

function record(overrides: Record<string, unknown> = {}) {
  return {
    record_id: "record-1",
    record_revision: 1,
    source_block_ids: ["block-1"],
    source_unit_ids: [],
    source_spans: [],
    metadata_evidence: {},
    ...overrides,
  };
}

function blocksResponse(items: ReturnType<typeof block>[]) {
  return { items, total: items.length, offset: 0, limit: items.length };
}

function setup(initialWorkspace: CorpusWorkspace = "review") {
  const workspace = ref<CorpusWorkspace>(initialWorkspace);
  const workspaceMode = computed<CorpusWorkspace>(() => workspace.value);
  const currentBuild = ref<any | null>({ build_id: "build-1" });
  const selectedRecord = ref<any | null>(record());
  const selectedBuildId = ref("build-1");
  const selectedAssetId = ref("asset-1");
  const selectedEvidenceField = ref("");
  const selectedSchema = ref<any | null>(null);
  const sourceBlocks = ref<any[]>([]);
  const focusView = ref(false);
  const reviewWorkspaceMode = ref<"record" | "metadata" | "source">("record");
  const reviewInspectorTab = ref<"metadata" | "evidence" | "source" | "semantic">("source");
  const resolveMetadataField = vi.fn(
    async (_field: string, _value: unknown, _evidenceBlockId?: string) => undefined,
  );
  const setMessage = vi.fn();
  const blocks = useCorpusSourceBlocks({
    currentBuild,
    selectedRecord,
    selectedBuildId,
    selectedAssetId,
    selectedEvidenceField,
    selectedSchema,
    sourceBlocks,
    focusView,
    workspaceMode,
    reviewWorkspaceMode,
    reviewInspectorTab,
    getUser: () => ({ id: "user-1" }),
    resolveMetadataField,
    setMessage,
    t: (key, fallback) => fallback || key,
  });
  return {
    blocks,
    workspace,
    currentBuild,
    selectedRecord,
    selectedEvidenceField,
    sourceBlocks,
    resolveMetadataField,
    setMessage,
  };
}

describe("Corpus Builder source blocks", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    corpusBuilderApi.blocks.mockImplementation(
      async (_assetId: string, _offset: number, _limit: number, ids: string[]) =>
        blocksResponse(ids.map((id) => block(id, `Text for ${id}.`))),
    );
  });

  it("stays idle until a review surface demands blocks, then loads the record's identities", async () => {
    const state = setup("setup");
    expect(corpusBuilderApi.blocks).not.toHaveBeenCalled();

    state.workspace.value = "review";
    await flushPromises();
    expect(corpusBuilderApi.blocks).toHaveBeenLastCalledWith("asset-1", 0, 1, ["block-1"]);

    // One demand across block ids, unit ids, and spans, deduplicated.
    state.selectedRecord.value = record({
      source_block_ids: ["block-1", "block-1"],
      source_unit_ids: ["unit-1"],
      source_spans: [{ block_id: "block-2" }],
    });
    await flushPromises();
    expect(corpusBuilderApi.blocks).toHaveBeenLastCalledWith("asset-1", 0, 3, [
      "block-1",
      "unit-1",
      "block-2",
    ]);
    expect(state.sourceBlocks.value.map((item: any) => item.block_id)).toEqual([
      "block-1",
      "unit-1",
      "block-2",
    ]);
  });

  it("derives visible blocks from every span identity the record cites", async () => {
    corpusBuilderApi.blocks.mockResolvedValue(
      blocksResponse([
        block("block-1", "First"),
        block("unit-9", "Unit"),
        block("block-2", "Span"),
        block("unit-3", "Unit span"),
        block("other-1", "Elsewhere"),
      ]),
    );
    const state = setup();
    await flushPromises();
    state.selectedRecord.value = record({
      source_block_ids: ["block-1"],
      source_unit_ids: ["unit-9"],
      source_spans: [
        { block_id: "block-2" },
        // A span cited by unit wins over its own block id.
        { source_unit_id: "unit-3", block_id: "ignored" },
      ],
    });
    await flushPromises();
    expect(state.blocks.visibleBlocks.value.map((item: any) => item.block_id)).toEqual([
      "block-1",
      "unit-9",
      "block-2",
      "unit-3",
    ]);
  });

  it("matches an exact selection substring to its block", async () => {
    corpusBuilderApi.blocks.mockResolvedValue(
      blocksResponse([block("block-1", "The Hospitality of Derrida is at stake here.")]),
    );
    const state = setup();
    await flushPromises();

    await state.blocks.resolveMetadataWithSelectionEvidence(
      "speaker",
      "Derrida",
      "the hospitality of derrida is at stake",
    );

    expect(state.resolveMetadataField).toHaveBeenCalledWith("speaker", "Derrida", "block-1");
    // The loaded cache served the match; no second block read.
    expect(corpusBuilderApi.blocks).toHaveBeenCalledTimes(1);
  });

  it("prefers the closest block by word overlap and refuses weak matches", async () => {
    corpusBuilderApi.blocks.mockResolvedValue(
      blocksResponse([
        block("block-1", "Derrida wrote about hospitality and ethics during lectures"),
        block("block-2", "Ethics and writing"),
      ]),
    );
    const state = setup();
    await flushPromises();

    // Not a contiguous substring, but every selected word appears in block-1.
    await state.blocks.resolveMetadataWithSelectionEvidence(
      "speaker",
      "Kant",
      "hospitality derrida ethics",
    );
    expect(state.resolveMetadataField).toHaveBeenLastCalledWith("speaker", "Kant", "block-1");

    // Eight selected words, only three shared: below the 0.45 overlap threshold.
    await state.blocks.resolveMetadataWithSelectionEvidence(
      "target",
      "hospitality",
      "hospitality derrida ethics gift death absence writing lecture",
    );
    expect(state.setMessage).toHaveBeenCalledWith(
      "pdf_corpus.selection_no_matching_block",
      "error",
    );
    // The value still saves, bound to no evidence.
    expect(state.resolveMetadataField).toHaveBeenLastCalledWith("target", "hospitality");
  });

  it("accepts word overlap exactly at the threshold", async () => {
    const wanted = Array.from(
      { length: 20 },
      (_, index) => `term${String(index).padStart(2, "0")}`,
    );
    corpusBuilderApi.blocks.mockResolvedValue(
      blocksResponse([block("block-1", `${wanted.slice(0, 9).join(" ")} fillerword`)]),
    );
    const state = setup();
    await flushPromises();

    // 9 of 20 selected words appear: exactly 0.45, which the threshold accepts.
    await state.blocks.resolveMetadataWithSelectionEvidence("speaker", "value", wanted.join(" "));
    expect(state.resolveMetadataField).toHaveBeenCalledWith("speaker", "value", "block-1");
  });

  it("only considers the record's allowed block ids", async () => {
    corpusBuilderApi.blocks.mockResolvedValue(
      blocksResponse([
        block("block-1", "Unrelated prose about Kant"),
        block("block-2", "The Hospitality of Derrida is at stake here."),
      ]),
    );
    const state = setup();
    await flushPromises();

    // block-2 holds the exact text but is not one of the record's blocks.
    await state.blocks.resolveMetadataWithSelectionEvidence(
      "speaker",
      "Derrida",
      "the hospitality of derrida is at stake",
    );
    expect(state.setMessage).toHaveBeenCalledWith(
      "pdf_corpus.selection_no_matching_block",
      "error",
    );
    expect(state.resolveMetadataField).toHaveBeenCalledWith("speaker", "Derrida");
  });

  it("reloads on demand when no cache matches the current context", async () => {
    corpusBuilderApi.blocks.mockResolvedValue(
      blocksResponse([block("block-1", "Derrida on hospitality and ethics")]),
    );
    const state = setup("setup");
    expect(corpusBuilderApi.blocks).not.toHaveBeenCalled();

    await state.blocks.resolveMetadataWithSelectionEvidence(
      "speaker",
      "Kant",
      "derrida hospitality",
    );

    // The selection needs blocks even though no review surface is open.
    expect(corpusBuilderApi.blocks).toHaveBeenCalledWith("asset-1", 0, 1, ["block-1"]);
    expect(state.resolveMetadataField).toHaveBeenCalledWith("speaker", "Kant", "block-1");
  });

  it("reports a failed block refresh and saves nothing", async () => {
    corpusBuilderApi.blocks.mockRejectedValue(new Error("offline"));
    const state = setup("setup");

    await state.blocks.resolveMetadataWithSelectionEvidence("speaker", "Kant", "derrida");

    expect(state.setMessage).toHaveBeenCalledWith("offline", "error");
    expect(state.resolveMetadataField).not.toHaveBeenCalled();
  });

  it("discards an in-flight load invalidated before it lands", async () => {
    let resolveLoad!: (value: unknown) => void;
    corpusBuilderApi.blocks.mockImplementation(
      () => new Promise((resolve) => (resolveLoad = resolve)),
    );
    const state = setup();

    state.blocks.invalidateSourceBlockLoads();
    resolveLoad(blocksResponse([block("block-1", "Late arrival")]));
    await flushPromises();

    expect(state.sourceBlocks.value).toEqual([]);

    // The cache was never marked loaded, so the next demand reads again.
    corpusBuilderApi.blocks.mockResolvedValue(blocksResponse([block("block-1", "Fresh arrival")]));
    await state.blocks.resolveMetadataWithSelectionEvidence("speaker", "Kant", "fresh arrival");
    expect(state.sourceBlocks.value.map((item: any) => item.block_id)).toEqual(["block-1"]);
    expect(state.resolveMetadataField).toHaveBeenCalledWith("speaker", "Kant", "block-1");
  });

  it("replaces the cache when the record context changes and drops the stale response", async () => {
    let resolveFirst!: (value: unknown) => void;
    corpusBuilderApi.blocks.mockImplementationOnce(
      () => new Promise((resolve) => (resolveFirst = resolve)),
    );
    const state = setup();

    // The first record's load is still in flight when the reviewer moves on.
    state.selectedRecord.value = record({ record_id: "record-2", source_block_ids: ["block-9"] });
    await flushPromises();
    expect(corpusBuilderApi.blocks).toHaveBeenLastCalledWith("asset-1", 0, 1, ["block-9"]);
    expect(state.sourceBlocks.value.map((item: any) => item.block_id)).toEqual(["block-9"]);

    resolveFirst(blocksResponse([block("block-1", "Stale record")]));
    await flushPromises();
    expect(state.sourceBlocks.value.map((item: any) => item.block_id)).toEqual(["block-9"]);
  });

  it("collects evidence block ids per field or across the whole record", () => {
    const state = setup();
    state.selectedRecord.value = record({
      metadata_evidence: {
        speaker: { block_ids: ["b1", "b2"], external_block_ids: ["b2", "b3"] },
        target: { block_ids: ["b4"] },
      },
    });
    expect(Array.from(state.blocks.evidenceBlockIds.value).sort()).toEqual([
      "b1",
      "b2",
      "b3",
      "b4",
    ]);

    state.selectedEvidenceField.value = "speaker";
    expect(Array.from(state.blocks.evidenceBlockIds.value).sort()).toEqual(["b1", "b2", "b3"]);

    state.selectedRecord.value = null;
    expect(state.blocks.evidenceBlockIds.value.size).toBe(0);
  });

  it("offers evidence candidates from schema policy and record values", () => {
    const state = setup();
    state.currentBuild.value = {
      build_id: "build-1",
      schema: {
        fields: [
          { name: "speaker", evidence: true },
          { name: "target", evidence: true },
        ],
      },
    };
    state.selectedRecord.value = record({
      speaker: "Derrida",
      metadata_evidence: { speaker: { block_ids: ["b1"] } },
    });
    expect(state.blocks.evidenceCandidateFields.value).toEqual(["speaker"]);

    state.selectedRecord.value = record({
      speaker: "Derrida",
      target: "Kant",
      metadata_evidence: { speaker: { block_ids: ["b1"] } },
    });
    expect(state.blocks.evidenceCandidateFields.value).toEqual(["speaker", "target"]);
  });
});
