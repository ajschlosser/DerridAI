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
import { describe, expect, it, vi } from "vitest";
import { useCorpusPublicationRemediation } from "../../src/features/corpus-builder/composables/useCorpusPublicationRemediation";
import type { CorpusWorkspace } from "../../src/features/corpus-builder/domain/workspace";

function issue(overrides: Record<string, unknown> = {}) {
  return {
    record_id: "record-2",
    field: "speaker",
    code: "metadata_invalid",
    reason: "missing value",
    ...overrides,
  };
}

function setup(buildOverrides: Record<string, unknown> = {}) {
  const currentBuild = ref<any | null>({
    build_id: "build-1",
    publication_readiness: { blockers: [] },
    validation: { validation_issues: [] },
    ...buildOverrides,
  });
  const workspace = ref<CorpusWorkspace>("review");
  const workspaceMode = computed<CorpusWorkspace>(() => workspace.value);
  const reviewQueue = ref<any>("all");
  const reviewRequested = ref(false);
  const selectedRecordId = ref("record-1");
  const selectedEvidenceField = ref("");
  const recordQuery = ref("");
  const reviewInspectorTab = ref<"metadata" | "evidence" | "source" | "semantic">("metadata");
  const source = ref(0);
  const pending = ref(0);
  const issues = ref(0);
  const topology = ref(0);
  const metadata = ref(0);
  const reviewQueueCounts = computed(() => ({ source: source.value }));
  const switchWorkspace = vi.fn(async () => undefined);
  const setReviewWorkspaceMode = vi.fn();
  const focusFirstMetadataBlocker = vi.fn();
  const openValidationIssueQueue = vi.fn(async () => undefined);
  const openSourceIssueQueue = vi.fn(async () => undefined);
  const focusQueueMove = vi.fn(async () => undefined);
  const advanceFrom = vi.fn(async () => undefined);
  const reconcileAndOpenPublish = vi.fn(async () => undefined);
  const adjudicateBoundary = vi.fn(async () => undefined);
  const remediation = useCorpusPublicationRemediation({
    currentBuild,
    workspaceMode,
    reviewQueue,
    reviewRequested,
    selectedRecordId,
    selectedEvidenceField,
    recordQuery,
    reviewInspectorTab,
    reviewQueueCounts,
    pendingCount: computed(() => pending.value),
    issueCount: computed(() => issues.value),
    topologyIssueCount: computed(() => topology.value),
    metadataIssueCount: computed(() => metadata.value),
    switchWorkspace,
    setReviewWorkspaceMode,
    focusFirstMetadataBlocker,
    openValidationIssueQueue,
    openSourceIssueQueue,
    focusQueueMove,
    advanceFrom,
    reconcileAndOpenPublish,
    adjudicateBoundary,
    t: (key, fallback) => fallback || key,
  });
  return {
    remediation,
    currentBuild,
    workspace,
    reviewQueue,
    reviewRequested,
    selectedRecordId,
    selectedEvidenceField,
    recordQuery,
    reviewInspectorTab,
    source,
    pending,
    issues,
    topology,
    metadata,
    switchWorkspace,
    setReviewWorkspaceMode,
    focusFirstMetadataBlocker,
    openValidationIssueQueue,
    openSourceIssueQueue,
    focusQueueMove,
    advanceFrom,
    reconcileAndOpenPublish,
    adjudicateBoundary,
  };
}

describe("Corpus Builder publication remediation", () => {
  it("opens a remediation session anchored to the blocker's initial total", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "review_pending", count: 3 }] },
    });
    state.reviewQueue.value = "issues";
    state.selectedRecordId.value = "record-5";

    state.remediation.beginQueueRemediation("review_pending");

    expect(state.remediation.fixContext.value).toMatchObject({
      code: "review_pending",
      label: "review pending",
      recordId: "record-5",
      queue: "issues",
      initialTotal: 3,
    });
    expect(state.remediation.fixRemaining.value).toBe(3);
    expect(state.remediation.fixProgress.value).toEqual({
      position: 1,
      total: 3,
      remaining: 3,
    });

    // Progress stays anchored to the session's starting total, not to today's
    // count: two of three fixed still reads as "3 of 3 done".
    state.currentBuild.value = {
      ...state.currentBuild.value,
      publication_readiness: { blockers: [{ code: "review_pending", count: 1 }] },
    };
    expect(state.remediation.fixRemaining.value).toBe(1);
    expect(state.remediation.fixProgress.value).toEqual({
      position: 3,
      total: 3,
      remaining: 1,
    });
    await flushPromises();
  });

  it("counts blockers from readiness first, then the live review counters", () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "review_pending", count: 2 }] },
    });
    state.pending.value = 9;
    state.issues.value = 4;
    state.topology.value = 5;
    state.metadata.value = 6;
    state.source.value = 7;
    state.currentBuild.value = {
      ...state.currentBuild.value,
      validation: { validation_issues: [issue(), { field: "schema-wide" }] },
    };

    // The readiness blocker outranks the live counter for its own code.
    expect(state.remediation.publicationBlockerCount("review_pending")).toBe(2);
    expect(state.remediation.publicationBlockerCount("record_attention")).toBe(4);
    expect(state.remediation.publicationBlockerCount("boundary_attention")).toBe(5);
    expect(state.remediation.publicationBlockerCount("required_metadata")).toBe(6);
    // Only record-bearing validation issues count.
    expect(state.remediation.publicationBlockerCount("metadata_validation")).toBe(1);
    expect(state.remediation.publicationBlockerCount("source_quality")).toBe(7);
    expect(state.remediation.publicationBlockerCount("mystery")).toBe(0);
  });

  it("refuses to open a session when the authoritative count is zero", () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "review_pending", count: 0 }] },
    });
    state.pending.value = 9;
    expect(state.remediation.publicationBlockerCount("review_pending")).toBe(0);
    state.remediation.beginQueueRemediation("review_pending");
    expect(state.remediation.fixContext.value).toBeNull();
  });

  it("lands the reviewer on the validation issue's record and field", async () => {
    const state = setup({
      validation: { validation_issues: [issue()] },
    });

    await state.remediation.fixValidationIssue(issue());

    expect(state.remediation.fixContext.value).toMatchObject({
      code: "metadata_validation",
      recordId: "record-2",
      field: "speaker",
      queue: "all",
    });
    expect(state.openValidationIssueQueue).toHaveBeenCalledWith("record-2");
    // The split view only renders metadata panels in Record mode.
    expect(state.setReviewWorkspaceMode).toHaveBeenCalledWith("record");
    expect(state.reviewInspectorTab.value).toBe("metadata");
  });

  it("routes an evidence issue to the evidence tab and field", async () => {
    const state = setup();
    await state.remediation.fixValidationIssue(
      issue({ record_id: "record-3", field: "target", code: "metadata_evidence" }),
    );
    expect(state.reviewInspectorTab.value).toBe("evidence");
    expect(state.selectedEvidenceField.value).toBe("target");
  });

  it("ignores a validation issue without a record", async () => {
    const state = setup();
    await state.remediation.fixValidationIssue({ field: "speaker" });
    expect(state.remediation.fixContext.value).toBeNull();
    expect(state.openValidationIssueQueue).not.toHaveBeenCalled();
  });

  it("walks the validation findings and stops at a single one", async () => {
    const state = setup({
      validation: {
        validation_issues: [issue(), issue({ record_id: "record-3", field: "target" })],
      },
    });
    await state.remediation.fixValidationIssue(issue());
    expect(state.openValidationIssueQueue).toHaveBeenLastCalledWith("record-2");

    await state.remediation.fixNextIssue();
    expect(state.remediation.fixContext.value).toMatchObject({
      recordId: "record-3",
      field: "target",
    });
    expect(state.openValidationIssueQueue).toHaveBeenLastCalledWith("record-3");

    // One finding left: there is nowhere further to walk.
    state.currentBuild.value = {
      ...state.currentBuild.value,
      validation: { validation_issues: [issue({ record_id: "record-3", field: "target" })] },
    };
    await flushPromises();
    await state.remediation.fixNextIssue();
    expect(state.openValidationIssueQueue).toHaveBeenLastCalledWith("record-3");
  });

  it("moves through the queue while a blocker remains and retires at zero", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "source_quality", count: 2 }] },
    });
    // Outside Review the count watcher stays out of the way; the session
    // retires only through its own commands.
    state.workspace.value = "publish";
    await flushPromises();
    state.remediation.beginQueueRemediation("source_quality");

    await state.remediation.fixNextIssue();
    expect(state.focusQueueMove).toHaveBeenCalledWith(1);

    state.currentBuild.value = {
      ...state.currentBuild.value,
      publication_readiness: { blockers: [] },
    };
    await flushPromises();
    await state.remediation.fixNextIssue();
    expect(state.reconcileAndOpenPublish).toHaveBeenCalledWith("replace");
    expect(state.remediation.fixContext.value).toBeNull();
  });

  it("returns to readiness and retires the session", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "review_pending", count: 3 }] },
    });
    state.reviewQueue.value = "issues";
    state.remediation.beginQueueRemediation("review_pending");
    state.reviewRequested.value = true;
    state.recordQuery.value = "stale query";
    await flushPromises();

    state.remediation.returnToReadiness();

    expect(state.remediation.fixContext.value).toBeNull();
    expect(state.reviewRequested.value).toBe(false);
    expect(state.reviewQueue.value).toBe("all");
    expect(state.recordQuery.value).toBe("");
    expect(state.reconcileAndOpenPublish).toHaveBeenCalledWith("replace");
  });

  it("retires the session when the blocker clears to zero", async () => {
    const state = setup();
    state.pending.value = 3;
    state.remediation.beginQueueRemediation("review_pending");
    state.reviewRequested.value = true;
    state.recordQuery.value = "stale query";
    await flushPromises();

    state.pending.value = 0;
    await flushPromises();

    expect(state.remediation.fixContext.value).toBeNull();
    expect(state.reviewRequested.value).toBe(false);
    expect(state.recordQuery.value).toBe("");
    expect(state.reconcileAndOpenPublish).toHaveBeenCalledWith("replace");
  });

  it("advances past a record while a source blocker count drops", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "source_quality", count: 2 }] },
    });
    state.remediation.beginQueueRemediation("source_quality");
    await flushPromises();

    state.currentBuild.value = {
      ...state.currentBuild.value,
      publication_readiness: { blockers: [{ code: "source_quality", count: 1 }] },
    };
    await flushPromises();

    expect(state.advanceFrom).toHaveBeenCalledWith("record-1");
    expect(state.remediation.fixContext.value).toMatchObject({ code: "source_quality" });
  });

  it("ignores a blocker count that drops without reaching zero", async () => {
    const state = setup();
    state.pending.value = 3;
    state.remediation.beginQueueRemediation("review_pending");
    await flushPromises();

    state.pending.value = 2;
    await flushPromises();

    expect(state.advanceFrom).not.toHaveBeenCalled();
    expect(state.reconcileAndOpenPublish).not.toHaveBeenCalled();
    expect(state.remediation.fixContext.value).toMatchObject({ code: "review_pending" });
  });

  it("follows the remaining validation findings when the current one is resolved", async () => {
    const state = setup({
      validation: {
        validation_issues: [issue(), issue({ record_id: "record-3", field: "target" })],
      },
    });
    await state.remediation.fixValidationIssue(issue());
    await flushPromises();

    state.currentBuild.value = {
      ...state.currentBuild.value,
      validation: { validation_issues: [issue({ record_id: "record-3", field: "target" })] },
    };
    await flushPromises();

    expect(state.remediation.fixContext.value).toMatchObject({
      recordId: "record-3",
      field: "target",
    });
    expect(state.openValidationIssueQueue).toHaveBeenLastCalledWith("record-3");
  });

  it("retires the validation session when no record-bearing findings remain", async () => {
    const state = setup({
      validation: { validation_issues: [issue()] },
    });
    await state.remediation.fixValidationIssue(issue());
    await flushPromises();

    state.currentBuild.value = {
      ...state.currentBuild.value,
      validation: { validation_issues: [] },
    };
    await flushPromises();

    expect(state.remediation.fixContext.value).toBeNull();
    expect(state.reconcileAndOpenPublish).toHaveBeenCalledWith("replace");
  });

  it("tracks the selected record for queue remediation but not for validation findings", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "review_pending", count: 3 }] },
      // A live finding keeps the validation context's remaining count above
      // zero; at zero the session retires instead of tracking the cursor.
      validation: { validation_issues: [issue()] },
    });
    state.remediation.beginQueueRemediation("review_pending");
    state.selectedRecordId.value = "record-5";
    await flushPromises();
    expect(state.remediation.fixContext.value).toMatchObject({
      recordId: "record-5",
      code: "review_pending",
    });

    await state.remediation.fixValidationIssue(issue());
    state.selectedRecordId.value = "record-7";
    await flushPromises();
    // A validation finding owns its record; the cursor does not move it.
    expect(state.remediation.fixContext.value).toMatchObject({
      recordId: "record-2",
      code: "metadata_validation",
    });
  });

  it("retires the session when the queue or the workspace changes underneath it", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "review_pending", count: 2 }] },
    });
    state.reviewQueue.value = "issues";
    state.remediation.beginQueueRemediation("review_pending");
    await flushPromises();

    state.reviewQueue.value = "metadata";
    await flushPromises();
    expect(state.remediation.fixContext.value).toBeNull();

    state.remediation.beginQueueRemediation("review_pending");
    await flushPromises();
    expect(state.remediation.fixContext.value).not.toBeNull();
    state.workspace.value = "publish";
    await flushPromises();
    expect(state.remediation.fixContext.value).toBeNull();
  });

  it("adjudicates a boundary and advances while boundary attention remains", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "boundary_attention", count: 2 }] },
    });
    state.remediation.beginQueueRemediation("boundary_attention");
    state.adjudicateBoundary.mockImplementation(async () => {
      state.currentBuild.value = {
        ...state.currentBuild.value,
        publication_readiness: { blockers: [{ code: "boundary_attention", count: 1 }] },
      };
    });
    await flushPromises();

    await state.remediation.adjudicateBoundaryWithRemediation("next", "profile-1", "model-x");

    expect(state.adjudicateBoundary).toHaveBeenCalledWith("next", "profile-1", "model-x");
    expect(state.advanceFrom).toHaveBeenCalledWith("record-1");
    expect(state.reconcileAndOpenPublish).not.toHaveBeenCalled();
  });

  it("returns to readiness when the last boundary finding clears", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "boundary_attention", count: 2 }] },
    });
    state.remediation.beginQueueRemediation("boundary_attention");
    state.adjudicateBoundary.mockImplementation(async () => {
      state.currentBuild.value = {
        ...state.currentBuild.value,
        publication_readiness: { blockers: [] },
      };
    });
    await flushPromises();

    await state.remediation.adjudicateBoundaryWithRemediation("previous");

    expect(state.remediation.fixContext.value).toBeNull();
    expect(state.reconcileAndOpenPublish).toHaveBeenCalledWith("replace");
    expect(state.advanceFrom).not.toHaveBeenCalled();
  });

  it("leaves queue advancement alone without boundary remediation", async () => {
    const state = setup();
    await state.remediation.adjudicateBoundaryWithRemediation("next");
    expect(state.adjudicateBoundary).toHaveBeenCalledWith("next", undefined, undefined);
    expect(state.advanceFrom).not.toHaveBeenCalled();
    expect(state.reconcileAndOpenPublish).not.toHaveBeenCalled();
  });

  it("carries the reviewer from Publish to the mode each blocker needs", async () => {
    // Source work opens the Source workspace.
    const sourceState = setup({
      publication_readiness: { blockers: [{ code: "source_quality", count: 2 }] },
    });
    await sourceState.remediation.reviewFromPublish(async () => undefined, "source_quality");
    expect(sourceState.switchWorkspace).toHaveBeenNthCalledWith(1, "review");
    expect(sourceState.setReviewWorkspaceMode).toHaveBeenNthCalledWith(1, "source");
    expect(sourceState.remediation.fixContext.value).toMatchObject({
      code: "source_quality",
      initialTotal: 2,
    });

    // Required metadata focuses the first blocker field in Record mode.
    const metadataState = setup({
      publication_readiness: { blockers: [{ code: "required_metadata", count: 1 }] },
    });
    await metadataState.remediation.reviewFromPublish(async () => undefined, "required_metadata");
    expect(metadataState.setReviewWorkspaceMode).toHaveBeenNthCalledWith(1, "record");
    expect(metadataState.focusFirstMetadataBlocker).toHaveBeenCalledOnce();

    // Boundary attention stays in Record mode on the Source tab.
    const boundaryState = setup({
      publication_readiness: { blockers: [{ code: "boundary_attention", count: 1 }] },
    });
    await boundaryState.remediation.reviewFromPublish(async () => undefined, "boundary_attention");
    expect(boundaryState.setReviewWorkspaceMode).toHaveBeenNthCalledWith(1, "record");
    expect(boundaryState.reviewInspectorTab.value).toBe("source");
  });

  it("opens review without starting a session when no code is given", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "review_pending", count: 3 }] },
    });
    const action = vi.fn(async () => undefined);
    await state.remediation.reviewFromPublish(action);
    expect(state.switchWorkspace).toHaveBeenCalledWith("review");
    expect(action).toHaveBeenCalled();
    expect(state.setReviewWorkspaceMode).not.toHaveBeenCalled();
    expect(state.remediation.fixContext.value).toBeNull();
  });

  it("routes Publish validation review to the first offending record", async () => {
    const state = setup({
      validation: { validation_issues: [issue()] },
    });
    await state.remediation.reviewValidationFromPublish();
    expect(state.switchWorkspace).toHaveBeenCalledWith("review");
    expect(state.openValidationIssueQueue).toHaveBeenCalledWith("record-2");
    expect(state.reviewInspectorTab.value).toBe("metadata");
    expect(state.remediation.fixContext.value).toMatchObject({
      code: "metadata_validation",
      recordId: "record-2",
    });
  });

  it("opens the source validation queue for a source-coded first finding", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "source_validation", count: 2 }] },
      validation: { validation_issues: [{ code: "source_coverage", record_id: "record-4" }] },
    });
    await state.remediation.reviewValidationFromPublish();
    expect(state.openValidationIssueQueue).toHaveBeenCalledWith("record-4");
    expect(state.setReviewWorkspaceMode).toHaveBeenCalledWith("source");
    expect(state.remediation.fixContext.value).toMatchObject({
      code: "source_validation",
      initialTotal: 2,
    });
  });

  it("opens the general validation queue when no finding carries a record", async () => {
    const state = setup({
      publication_readiness: { blockers: [{ code: "metadata_validation", count: 3 }] },
      validation: { validation_issues: [{ code: "metadata_schema", field: "schema" }] },
    });
    await state.remediation.reviewValidationFromPublish();
    expect(state.openValidationIssueQueue).toHaveBeenCalledWith();
    expect(state.remediation.fixContext.value).toMatchObject({
      code: "metadata_validation",
      initialTotal: 3,
    });
  });
});
