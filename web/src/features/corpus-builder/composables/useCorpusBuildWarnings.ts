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

import { computed, type Ref } from "vue";
import { corpusBuilderApi, type CorpusBuild } from "../../../api/corpus";
import { corpusReviewReads } from "../api/reviewReads";
import { currentWarningRecordIds } from "../../../domain/corpusBuildPresentation";
import { openBuildWarnings } from "../domain/buildWarnings";
import type { CorpusWorkspace } from "../domain/workspace";
import type { ReviewInspectorTab } from "./useCorpusReviewWorkspace";
import type { ReviewTarget } from "./useCorpusReviewRecords";

interface CorpusBuildWarningsOptions {
  currentBuild: Ref<CorpusBuild | null>;
  busy: Ref<string>;
  editingText: Ref<boolean>;
  metadataEditorDirty: Ref<boolean>;
  advancedMetadataDirty: Ref<boolean>;
  reviewRequested: Ref<boolean>;
  reviewInspectorTab: Ref<ReviewInspectorTab>;
  getSelectionVersion: () => number;
  waitForRecordSaves: () => Promise<void>;
  selectRecord: (target: ReviewTarget) => Promise<unknown>;
  closeDetailsPanel: () => void;
  switchWorkspace: (workspace: CorpusWorkspace) => Promise<void>;
  setMessage: (message: string, tone?: "error" | "notice") => void;
  t: (key: string, fallback?: string) => string;
}

/**
 * The build's warning surface: which warnings the current build shows,
 * acknowledging them (shown as done at once, rolled back when the save
 * fails), and the "review this warning" jump that loads the offending
 * Record and carries the reviewer to it. The details dock's own UI state
 * (open flags, docked host element, resize observer) stays with the
 * caller; after a jump this composable only asks the caller to close the
 * dock.
 */
export function useCorpusBuildWarnings(options: CorpusBuildWarningsOptions) {
  const currentWarnings = computed(() =>
    options.currentBuild.value ? openBuildWarnings(options.currentBuild.value) : [],
  );

  /**
   * Acknowledge build warnings: shown as done at once, recorded on the build (who and when), and published with the
   * corpus. If the save fails the warnings come back, with the reason.
   */
  async function acknowledgeBuildWarnings(warnings: string[]) {
    const build = options.currentBuild.value;
    if (!build || !warnings.length) return;
    const before = build.warning_acknowledgements;
    const pending = Object.fromEntries(
      warnings.map((text, index) => [`pending-${index}-${text.length}`, { warning: text }]),
    );
    options.currentBuild.value = {
      ...build,
      warning_acknowledgements: { ...(before || {}), ...pending },
    };
    try {
      const saved = await corpusBuilderApi.acknowledgeWarnings(build.build_id, warnings);
      if (options.currentBuild.value?.build_id === build.build_id)
        options.currentBuild.value = {
          ...options.currentBuild.value,
          warning_acknowledgements: saved.warning_acknowledgements,
        };
    } catch (exc) {
      if (options.currentBuild.value?.build_id === build.build_id)
        options.currentBuild.value = {
          ...options.currentBuild.value,
          warning_acknowledgements: before,
        };
      options.setMessage(exc instanceof Error ? exc.message : String(exc), "error");
    }
  }

  let warningRequest = 0;
  async function reviewWarning(recordId: string) {
    const buildId = options.currentBuild.value?.build_id;
    if (
      !buildId ||
      options.busy.value ||
      options.editingText.value ||
      options.metadataEditorDirty.value ||
      options.advancedMetadataDirty.value
    )
      return;
    if (
      !currentWarningRecordIds(
        currentWarnings.value,
        options.currentBuild.value?.metadata_issue_summary,
      ).includes(recordId)
    )
      return;
    const request = ++warningRequest;
    const selectionVersion = options.getSelectionVersion();
    try {
      const records = await corpusReviewReads.records(buildId, [recordId]);
      if (
        request !== warningRequest ||
        options.currentBuild.value?.build_id !== buildId ||
        options.getSelectionVersion() !== selectionVersion
      )
        return;
      const record = records.find((item) => item.record_id === recordId);
      if (!record) throw new Error(options.t("pdf_corpus.warning_record_unavailable"));
      if (
        options.editingText.value ||
        options.metadataEditorDirty.value ||
        options.advancedMetadataDirty.value
      )
        return;
      await options.waitForRecordSaves();
      if (
        request !== warningRequest ||
        options.currentBuild.value?.build_id !== buildId ||
        options.getSelectionVersion() !== selectionVersion
      )
        return;
      options.reviewRequested.value = true;
      await options.selectRecord(record);
      options.reviewInspectorTab.value = "metadata";
      options.closeDetailsPanel();
      options.switchWorkspace("review");
    } catch {
      if (
        request === warningRequest &&
        options.currentBuild.value?.build_id === buildId &&
        options.getSelectionVersion() === selectionVersion
      )
        options.setMessage(options.t("pdf_corpus.warning_record_unavailable"), "error");
    }
  }

  return {
    currentWarnings,
    acknowledgeBuildWarnings,
    reviewWarning,
  };
}
