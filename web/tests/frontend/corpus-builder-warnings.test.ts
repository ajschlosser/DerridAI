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
import { beforeEach, describe, expect, it, vi } from "vitest";

const corpusBuilderApi = vi.hoisted(() => ({
  acknowledgeWarnings: vi.fn(),
}));

vi.mock("../../src/api/corpus", async () => {
  const actual =
    await vi.importActual<typeof import("../../src/api/corpus")>("../../src/api/corpus");
  return { ...actual, corpusBuilderApi };
});

const corpusReviewReads = vi.hoisted(() => ({
  records: vi.fn(),
}));

vi.mock("../../src/features/corpus-builder/api/reviewReads", async () => {
  const actual = await vi.importActual<
    typeof import("../../src/features/corpus-builder/api/reviewReads")
  >("../../src/features/corpus-builder/api/reviewReads");
  return { ...actual, corpusReviewReads };
});

import { useCorpusBuildWarnings } from "../../src/features/corpus-builder/composables/useCorpusBuildWarnings";

/** The one warning format the presentation domain recognizes as a record identity. */
const warning = (id: string) =>
  `${id}: work_profile metadata failed (structured_output_invalid); review required.`;

function record(id: string) {
  return { record_id: id, record_revision: 1, text: `Text for ${id}` };
}

function setup() {
  const currentBuild = ref<any | null>({
    build_id: "build-1",
    warnings: [warning("record-2")],
    metadata_issue_summary: { issues: [{ record_id: "record-2", field: "stance" }] },
  });
  const busy = ref("");
  const editingText = ref(false);
  const metadataEditorDirty = ref(false);
  const advancedMetadataDirty = ref(false);
  const reviewRequested = ref(false);
  const reviewInspectorTab = ref<"metadata" | "evidence" | "source" | "semantic">("metadata");
  const selectionVersion = ref(0);
  const getSelectionVersion = vi.fn(() => selectionVersion.value);
  const waitForRecordSaves = vi.fn(async () => undefined);
  const selectRecord = vi.fn(async (_record: any) => undefined);
  const closeDetailsPanel = vi.fn();
  const switchWorkspace = vi.fn(async () => undefined);
  const setMessage = vi.fn();
  const warnings = useCorpusBuildWarnings({
    currentBuild,
    busy,
    editingText,
    metadataEditorDirty,
    advancedMetadataDirty,
    reviewRequested,
    reviewInspectorTab,
    getSelectionVersion,
    waitForRecordSaves,
    selectRecord,
    closeDetailsPanel,
    switchWorkspace,
    setMessage,
    t: (key, fallback) => fallback || key,
  });
  return {
    warnings,
    currentBuild,
    busy,
    editingText,
    metadataEditorDirty,
    advancedMetadataDirty,
    reviewRequested,
    reviewInspectorTab,
    selectionVersion,
    waitForRecordSaves,
    selectRecord,
    closeDetailsPanel,
    switchWorkspace,
    setMessage,
  };
}

describe("Corpus Builder build warnings", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    corpusReviewReads.records.mockResolvedValue([]);
    corpusBuilderApi.acknowledgeWarnings.mockResolvedValue({
      build_id: "build-1",
      warning_acknowledgements: {},
    });
  });

  it("shows only the warnings nobody has acknowledged yet", () => {
    const state = setup();
    state.currentBuild.value = {
      ...state.currentBuild.value,
      warnings: [warning("record-2"), warning("record-3"), warning("record-2")],
      warning_acknowledgements: { "ack-1": { warning: warning("record-3") } },
    };
    expect(state.warnings.currentWarnings.value).toEqual([warning("record-2")]);

    state.currentBuild.value = null;
    expect(state.warnings.currentWarnings.value).toEqual([]);
  });

  it("acknowledges optimistically, then adopts the saved acknowledgements", async () => {
    const state = setup();
    const text = warning("record-2");
    let save!: (value: unknown) => void;
    corpusBuilderApi.acknowledgeWarnings.mockImplementation(
      () => new Promise((resolve) => (save = resolve)),
    );

    const pending = state.warnings.acknowledgeBuildWarnings([text]);
    // Shown as done at once, keyed as pending until the server answers.
    expect(state.currentBuild.value.warning_acknowledgements[`pending-0-${text.length}`]).toEqual({
      warning: text,
    });

    save({
      build_id: "build-1",
      warning_acknowledgements: { "ack-9": { warning: text, acknowledged_by: "reviewer-1" } },
    });
    await pending;

    expect(corpusBuilderApi.acknowledgeWarnings).toHaveBeenCalledWith("build-1", [text]);
    expect(state.currentBuild.value.warning_acknowledgements).toEqual({
      "ack-9": { warning: text, acknowledged_by: "reviewer-1" },
    });
    expect(state.warnings.currentWarnings.value).toEqual([]);
    expect(state.setMessage).not.toHaveBeenCalled();
  });

  it("rolls the acknowledgement back and explains a failed save", async () => {
    const state = setup();
    const before = { "ack-1": { warning: warning("record-3"), acknowledged_by: "reviewer-1" } };
    state.currentBuild.value = {
      ...state.currentBuild.value,
      warnings: [warning("record-2"), warning("record-3")],
      warning_acknowledgements: before,
    };
    corpusBuilderApi.acknowledgeWarnings.mockRejectedValue(new Error("offline"));

    await state.warnings.acknowledgeBuildWarnings([warning("record-2")]);

    expect(state.currentBuild.value.warning_acknowledgements).toEqual(before);
    expect(state.warnings.currentWarnings.value).toEqual([warning("record-2")]);
    expect(state.setMessage).toHaveBeenCalledWith("offline", "error");
  });

  it("leaves a different build's acknowledgements alone when the build changed mid-save", async () => {
    const state = setup();
    let save!: (value: unknown) => void;
    corpusBuilderApi.acknowledgeWarnings.mockImplementation(
      () => new Promise((resolve) => (save = resolve)),
    );

    const pending = state.warnings.acknowledgeBuildWarnings([warning("record-2")]);
    const other = { build_id: "build-2", warnings: [], warning_acknowledgements: {} };
    state.currentBuild.value = other;
    save({
      build_id: "build-1",
      warning_acknowledgements: { "ack-9": { warning: warning("record-2") } },
    });
    await pending;

    // Deep equality, not identity: the ref wraps `other` in a reactive proxy.
    // A written-back acknowledgement map would differ from `other` here.
    expect(state.currentBuild.value).toEqual(other);
    expect(state.setMessage).not.toHaveBeenCalled();
  });

  it("does nothing without a build or without warnings to acknowledge", async () => {
    const state = setup();
    await state.warnings.acknowledgeBuildWarnings([]);
    expect(corpusBuilderApi.acknowledgeWarnings).not.toHaveBeenCalled();

    state.currentBuild.value = null;
    await state.warnings.acknowledgeBuildWarnings([warning("record-2")]);
    expect(corpusBuilderApi.acknowledgeWarnings).not.toHaveBeenCalled();
  });

  it("refuses the jump while the builder is busy or holding unsaved edits", async () => {
    const state = setup();
    state.busy.value = "build";
    await state.warnings.reviewWarning("record-2");
    state.busy.value = "";

    state.editingText.value = true;
    await state.warnings.reviewWarning("record-2");
    state.editingText.value = false;

    state.metadataEditorDirty.value = true;
    await state.warnings.reviewWarning("record-2");
    state.metadataEditorDirty.value = false;

    state.advancedMetadataDirty.value = true;
    await state.warnings.reviewWarning("record-2");
    state.advancedMetadataDirty.value = false;

    state.currentBuild.value = null;
    await state.warnings.reviewWarning("record-2");
    expect(corpusReviewReads.records).not.toHaveBeenCalled();
  });

  it("refuses a record the current warnings do not identify", async () => {
    const state = setup();
    await state.warnings.reviewWarning("record-20");
    expect(corpusReviewReads.records).not.toHaveBeenCalled();

    // A warning in an unrecognized format supplies no identity at all.
    state.currentBuild.value = {
      ...state.currentBuild.value,
      warnings: ["record-2: arbitrary failure"],
    };
    await state.warnings.reviewWarning("record-2");
    expect(corpusReviewReads.records).not.toHaveBeenCalled();
  });

  it("loads the offending record and carries the reviewer to it", async () => {
    const state = setup();
    const offending = record("record-2");
    corpusReviewReads.records.mockResolvedValue([offending]);

    await state.warnings.reviewWarning("record-2");

    expect(corpusReviewReads.records).toHaveBeenCalledWith("build-1", ["record-2"]);
    // Pending saves settle before the selection moves.
    expect(state.waitForRecordSaves.mock.invocationCallOrder[0]).toBeLessThan(
      state.selectRecord.mock.invocationCallOrder[0],
    );
    expect(state.selectRecord).toHaveBeenCalledWith(offending);
    expect(state.reviewRequested.value).toBe(true);
    expect(state.reviewInspectorTab.value).toBe("metadata");
    expect(state.closeDetailsPanel).toHaveBeenCalled();
    expect(state.switchWorkspace).toHaveBeenCalledWith("review");
    expect(state.setMessage).not.toHaveBeenCalled();
  });

  it("drops the jump when the selection version moved during the read", async () => {
    const state = setup();
    let load!: (value: unknown) => void;
    corpusReviewReads.records.mockImplementation(() => new Promise((resolve) => (load = resolve)));

    const pending = state.warnings.reviewWarning("record-2");
    state.selectionVersion.value = 1;
    load([record("record-2")]);
    await pending;

    expect(state.selectRecord).not.toHaveBeenCalled();
    expect(state.waitForRecordSaves).not.toHaveBeenCalled();
    expect(state.setMessage).not.toHaveBeenCalled();
  });

  it("keeps only the newest jump when two warnings race", async () => {
    const state = setup();
    state.currentBuild.value = {
      ...state.currentBuild.value,
      warnings: [warning("record-2"), warning("record-3")],
      metadata_issue_summary: {
        issues: [{ record_id: "record-2" }, { record_id: "record-3" }],
      },
    };
    const reads: Record<string, (value: unknown) => void> = {};
    corpusReviewReads.records.mockImplementation(
      async (_buildId: string, recordIds: string[]) =>
        new Promise((resolve) => {
          reads[recordIds[0]] = resolve;
        }),
    );

    const first = state.warnings.reviewWarning("record-2");
    const second = state.warnings.reviewWarning("record-3");
    reads["record-2"]([record("record-2")]);
    await first;
    expect(state.selectRecord).not.toHaveBeenCalled();

    reads["record-3"]([record("record-3")]);
    await second;
    expect(state.selectRecord).toHaveBeenCalledTimes(1);
    expect(state.selectRecord).toHaveBeenCalledWith(record("record-3"));
  });

  it("reports an unavailable record without selecting anything", async () => {
    const state = setup();
    corpusReviewReads.records.mockResolvedValue([]);
    await state.warnings.reviewWarning("record-2");
    expect(state.setMessage).toHaveBeenCalledWith("pdf_corpus.warning_record_unavailable", "error");
    expect(state.selectRecord).not.toHaveBeenCalled();

    // A failed read says the same thing: the reviewer needs the record,
    // not the transport error.
    state.setMessage.mockClear();
    corpusReviewReads.records.mockRejectedValue(new Error("offline"));
    await state.warnings.reviewWarning("record-2");
    expect(state.setMessage).toHaveBeenCalledWith("pdf_corpus.warning_record_unavailable", "error");
  });

  it("rechecks dirtiness after the read and stays quiet", async () => {
    const state = setup();
    let load!: (value: unknown) => void;
    corpusReviewReads.records.mockImplementation(() => new Promise((resolve) => (load = resolve)));

    const pending = state.warnings.reviewWarning("record-2");
    state.editingText.value = true;
    load([record("record-2")]);
    await pending;

    expect(state.selectRecord).not.toHaveBeenCalled();
    expect(state.waitForRecordSaves).not.toHaveBeenCalled();
    expect(state.setMessage).not.toHaveBeenCalled();
  });
});
