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

import { computed, nextTick, ref, watch, type ComputedRef, type Ref } from "vue";
import type { CorpusBuild } from "../../../api/corpus";
import type { ReviewQueue } from "../../../types/corpus";
import type { CorpusWorkspace } from "../domain/workspace";
import type { ReviewInspectorTab, ReviewWorkspaceMode } from "./useCorpusReviewWorkspace";

interface CorpusPublicationRemediationOptions {
  currentBuild: Ref<CorpusBuild | null>;
  workspaceMode: ComputedRef<CorpusWorkspace>;
  reviewQueue: Ref<ReviewQueue>;
  reviewRequested: Ref<boolean>;
  selectedRecordId: Ref<string>;
  selectedEvidenceField: Ref<string>;
  recordQuery: Ref<string>;
  reviewInspectorTab: Ref<ReviewInspectorTab>;
  reviewQueueCounts: ComputedRef<
    NonNullable<CorpusBuild["review_queue_counts"]> | Record<string, unknown>
  >;
  pendingCount: ComputedRef<number>;
  issueCount: ComputedRef<number>;
  topologyIssueCount: ComputedRef<number>;
  metadataIssueCount: ComputedRef<number>;
  switchWorkspace: (workspace: CorpusWorkspace, navigation?: "push" | "replace") => Promise<void>;
  setReviewWorkspaceMode: (mode: ReviewWorkspaceMode) => void;
  focusFirstMetadataBlocker: () => void;
  openValidationIssueQueue: (targetRecordId?: string) => Promise<void>;
  openSourceIssueQueue: () => Promise<void>;
  focusQueueMove: (delta: number) => Promise<void>;
  advanceFrom: (recordId: string, removedIndex?: number) => Promise<void>;
  reconcileAndOpenPublish: (navigation?: "push" | "replace") => Promise<void>;
  adjudicateBoundary: (
    direction: "previous" | "next",
    profileId?: string,
    model?: string,
  ) => Promise<void>;
  t: (key: string, fallback?: string) => string;
}

/**
 * Runs a publication-remediation session. The reviewer leaves Publish readiness
 * carrying a blocker, works through the records that hold it, and the session
 * retires itself once the blocker clears or the reviewer returns to readiness.
 */
export function useCorpusPublicationRemediation(options: CorpusPublicationRemediationOptions) {
  /** What the reviewer came from Publication readiness to fix, so they can stay in one task. */
  interface FixContext {
    recordId: string;
    field: string;
    code: string;
    label: string;
    reason: string;
    queue: ReviewQueue | "";
    initialTotal: number;
  }
  const fixContext = ref<FixContext | null>(null);
  const fixIssues = computed(() =>
    (options.currentBuild.value?.validation?.validation_issues || []).filter(
      (item) => item?.record_id,
    ),
  );
  function publicationBlockerCount(code: string) {
    const blocker = (options.currentBuild.value?.publication_readiness?.blockers || []).find(
      (item) => String(item?.code || "") === code,
    );
    if (blocker) return Math.max(0, Number(blocker.count || 0));
    if (code === "review_pending") return Math.max(0, Number(options.pendingCount.value || 0));
    if (code === "record_attention") return Math.max(0, Number(options.issueCount.value || 0));
    if (code === "boundary_attention")
      return Math.max(0, Number(options.topologyIssueCount.value || 0));
    if (code === "required_metadata")
      return Math.max(0, Number(options.metadataIssueCount.value || 0));
    if (code === "metadata_validation") return fixIssues.value.length;
    if (code === "source_quality")
      return Math.max(
        0,
        Number(
          options.reviewQueueCounts.value.source ??
            options.currentBuild.value?.source_problem_count ??
            0,
        ),
      );
    return 0;
  }
  function remediationLabel(code: string) {
    return options.t(
      `pdf_corpus.readiness_blocker.${code || "unknown"}`,
      String(code || "unknown").replace(/_/g, " "),
    );
  }
  const fixRemaining = computed(() =>
    fixContext.value ? publicationBlockerCount(fixContext.value.code) : 0,
  );
  /** Progress is anchored to the blocker count seen when the remediation session started. */
  const fixProgress = computed(() => {
    const current = fixContext.value;
    if (!current || current.initialTotal <= 0) return null;
    const total = current.initialTotal;
    const remaining = Math.min(total, Math.max(0, fixRemaining.value));
    return {
      position: Math.min(total, Math.max(1, total - remaining + 1)),
      total,
      remaining,
    };
  });
  function beginQueueRemediation(code: string) {
    const total = publicationBlockerCount(code);
    if (total <= 0) {
      fixContext.value = null;
      return;
    }
    fixContext.value = {
      code,
      label: remediationLabel(code),
      recordId: options.selectedRecordId.value,
      field: "",
      reason: "",
      queue: options.reviewQueue.value,
      initialTotal: total,
    };
  }
  /** Land on the record, on the tab that holds the problem, with the field's editor open. */
  async function fixValidationIssue(issue: {
    code?: string;
    record_id?: string;
    field?: string;
    reason?: string;
  }) {
    const recordId = String(issue.record_id || "");
    if (!recordId) return;
    const field = String(issue.field || "");
    const initialTotal =
      fixContext.value?.code === "metadata_validation"
        ? fixContext.value.initialTotal
        : Math.max(1, publicationBlockerCount("metadata_validation"), fixIssues.value.length);
    fixContext.value = {
      recordId,
      field,
      code: "metadata_validation",
      label: remediationLabel("metadata_validation"),
      reason: String(issue.reason || ""),
      queue: "all",
      initialTotal,
    };
    await options.openValidationIssueQueue(recordId);
    // The reviewer may have left the split "record" view in a full-screen Source or
    // Metadata workspace mode on whatever record they last touched. The metadata and
    // evidence panels below only render in "record" mode, so without this the fix
    // navigation silently lands on the record with no visible way to see the problem.
    options.setReviewWorkspaceMode("record");
    await nextTick();
    if (!field) return;
    if (issue.code === "metadata_evidence") {
      options.reviewInspectorTab.value = "evidence";
      options.selectedEvidenceField.value = field;
      return;
    }
    options.reviewInspectorTab.value = "metadata";
    await nextTick();
    const target = document.querySelector<HTMLElement>(`[data-field="${CSS.escape(field)}"]`);
    target?.scrollIntoView({ block: "center" });
    target?.querySelector<HTMLElement>("select, textarea, input")?.focus({ preventScroll: true });
  }
  /** Go on to the next finding in this remediation session. */
  async function fixNextIssue() {
    const current = fixContext.value;
    if (!current) return;
    if (current.code === "metadata_validation") {
      const index = fixIssues.value.findIndex(
        (item) => item.record_id === current.recordId && item.field === current.field,
      );
      const next = fixIssues.value[index + 1] || fixIssues.value[0];
      if (!next || fixIssues.value.length <= 1) return;
      await fixValidationIssue(next);
      return;
    }
    if (fixRemaining.value <= 0) return returnToReadiness();
    await options.focusQueueMove(1);
  }
  /** Leave a fix context and return to Publication readiness, which is the Publish workspace. */
  function returnToReadiness() {
    fixContext.value = null;
    options.reviewRequested.value = false;
    options.reviewQueue.value = "all";
    options.recordQuery.value = "";
    void options.reconcileAndOpenPublish("replace");
  }
  let remediationAdvancing = false;
  watch(fixRemaining, async (remaining, previous) => {
    const current = fixContext.value;
    if (!current || options.workspaceMode.value !== "review" || previous <= remaining) return;
    // Record decisions and metadata review already own their queue-aware advancement.
    // When the blocker itself disappears, return to the authoritative Publish readiness state.
    if (remaining === 0) {
      returnToReadiness();
      return;
    }
    if (remediationAdvancing || !["source_quality", "source_validation"].includes(current.code)) {
      return;
    }
    remediationAdvancing = true;
    await nextTick();
    await options.advanceFrom(current.recordId);
    remediationAdvancing = false;
  });
  watch(
    fixIssues,
    async (issues) => {
      const current = fixContext.value;
      if (
        !current ||
        current.code !== "metadata_validation" ||
        options.workspaceMode.value !== "review" ||
        remediationAdvancing
      ) {
        return;
      }
      const currentStillExists = issues.some(
        (item) => item.record_id === current.recordId && item.field === current.field,
      );
      if (currentStillExists) return;
      if (!issues.length || publicationBlockerCount("metadata_validation") === 0) {
        returnToReadiness();
        return;
      }
      remediationAdvancing = true;
      await fixValidationIssue(issues[0]);
      remediationAdvancing = false;
    },
    { deep: true },
  );
  watch(options.selectedRecordId, (recordId) => {
    const current = fixContext.value;
    if (!current || current.code === "metadata_validation" || !recordId) return;
    fixContext.value = { ...current, recordId };
  });
  watch(options.reviewQueue, (queue) => {
    const current = fixContext.value;
    if (current?.queue && current.queue !== queue) fixContext.value = null;
  });
  watch(options.workspaceMode, (mode) => {
    if (mode !== "review" && fixContext.value) fixContext.value = null;
  });
  async function adjudicateBoundaryWithRemediation(
    direction: "previous" | "next",
    profileId?: string,
    model?: string,
  ) {
    const current = fixContext.value;
    const before = current?.code === "boundary_attention" ? fixRemaining.value : 0;
    const recordId = options.selectedRecordId.value;
    await options.adjudicateBoundary(direction, profileId, model);
    if (
      !current ||
      current.code !== "boundary_attention" ||
      options.workspaceMode.value !== "review" ||
      fixContext.value?.code !== "boundary_attention"
    ) {
      return;
    }
    const remaining = fixRemaining.value;
    if (remaining >= before) return;
    if (remaining === 0) {
      returnToReadiness();
      return;
    }
    await options.advanceFrom(recordId);
  }

  /** Publication blockers open review work as one remediation session. */
  async function reviewFromPublish(action: () => unknown, code = "") {
    await options.switchWorkspace("review");
    await action();
    if (!code) return;
    beginQueueRemediation(code);
    if (code === "required_metadata") {
      options.setReviewWorkspaceMode("record");
      await nextTick();
      options.focusFirstMetadataBlocker();
    } else if (code === "source_quality" || code === "source_validation") {
      options.setReviewWorkspaceMode("source");
    } else if (code === "boundary_attention") {
      options.setReviewWorkspaceMode("record");
      options.reviewInspectorTab.value = "source";
    } else {
      options.setReviewWorkspaceMode("record");
    }
  }
  async function reviewValidationFromPublish() {
    const first = fixIssues.value.find((item) => item?.record_id);
    if (first) {
      const code = String(first.code || "");
      if (code.startsWith("source_")) {
        await reviewFromPublish(
          () => options.openValidationIssueQueue(String(first.record_id)),
          "source_validation",
        );
        return;
      }
      await reviewFromPublish(() => fixValidationIssue(first));
      return;
    }
    if (fixIssues.value.some((item) => String(item?.code || "").startsWith("source_"))) {
      await reviewFromPublish(() => options.openSourceIssueQueue(), "source_validation");
      return;
    }
    await reviewFromPublish(() => options.openValidationIssueQueue(), "metadata_validation");
  }

  return {
    fixContext,
    fixIssues,
    publicationBlockerCount,
    remediationLabel,
    fixRemaining,
    fixProgress,
    beginQueueRemediation,
    fixValidationIssue,
    fixNextIssue,
    returnToReadiness,
    adjudicateBoundaryWithRemediation,
    reviewFromPublish,
    reviewValidationFromPublish,
  };
}
