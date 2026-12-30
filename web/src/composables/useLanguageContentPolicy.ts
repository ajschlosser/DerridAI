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

import { computed, onUnmounted, ref, type ComputedRef, type Ref } from "vue";
import { systemApi, type LanguageContentPolicy, type ProviderProfile } from "../api/system";
import { jobsApi, type JobSummary } from "../api/jobs";
import { useI18nStore } from "../stores/i18n";
import { registerExternalJob } from "../domain/jobsActions";
import { providerGeneration } from "../domain/languageWorkspace";
import { followResource } from "../realtime/follow";
import { toast } from "./notifications";

/** State and callbacks the policy workspace borrows from the view that owns it. */
export interface LanguageContentPolicyDeps {
  /** The locale currently shown; reads for any other locale are dropped. */
  selectedCode: Ref<string>;
  /** Provider profile used for generation; null until one is available. */
  selectedProvider: ComputedRef<ProviderProfile | null>;
  /** Code of the loaded dictionary, or null while no dictionary is loaded. */
  currentCode: () => string | null;
  /** Show a failure message in the view's error banner. */
  setError: (message: string) => void;
  /** Re-read the installed-locale list after the policy or its generation job changes it. */
  refreshLanguages: () => Promise<void>;
}

/**
 * Own the researcher content-policy workspace for one Languages view: reading and editing
 * blocked/contextual terms, generating a policy through the selected provider profile, and
 * following the generation job to completion.
 *
 * The view drives locale changes: it resets the policy state when the dictionary switches and
 * loads the policy once a new locale's dictionary has been read. Everything else — reads,
 * term edits, saving, generation, and job monitoring — stays inside the composable.
 */
export function useLanguageContentPolicy(deps: LanguageContentPolicyDeps) {
  const i18n = useI18nStore();
  const policyLoading = ref(false);
  const policyError = ref("");
  let policyRequest = 0;
  let disposed = false;
  const policyJob = ref<JobSummary | null>(null);
  const contentPolicy = ref<LanguageContentPolicy | null>(null);
  const newPolicyTerm = ref("");
  const savingPolicy = ref(false);
  let stopPolicyFollow: (() => void) | undefined;

  const policyReady = computed(
    () =>
      contentPolicy.value?.status === "ready" &&
      Boolean(
        contentPolicy.value.blocked_terms?.length || contentPolicy.value.contextual_terms?.length,
      ),
  );
  const policyBusy = computed(() =>
    Boolean(
      policyJob.value && !["completed", "failed", "cancelled"].includes(policyJob.value.status),
    ),
  );

  async function loadContentPolicy(code = deps.selectedCode.value) {
    if (disposed || code !== deps.selectedCode.value) return;
    const request = ++policyRequest;
    const before = JSON.stringify(contentPolicy.value);
    policyLoading.value = true;
    policyError.value = "";
    try {
      const value = await systemApi.languageContentPolicy(code);
      if (request !== policyRequest || code !== deps.selectedCode.value || disposed) return;
      if (JSON.stringify(contentPolicy.value) === before) contentPolicy.value = { ...value, code };
    } catch (exc) {
      if (request !== policyRequest || code !== deps.selectedCode.value || disposed) return;
      if (
        exc &&
        typeof exc === "object" &&
        "status" in exc &&
        [401, 403].includes(Number(exc.status))
      )
        contentPolicy.value = null;
      policyError.value = exc instanceof Error ? exc.message : String(exc);
    } finally {
      if (request === policyRequest && !disposed) policyLoading.value = false;
    }
  }

  /**
   * Clear the policy state for a locale switch. The dictionary-read failure path keeps a
   * previous read error visible, so it passes `clearError = false`.
   */
  function resetPolicy(clearError = true) {
    contentPolicy.value = null;
    policyLoading.value = false;
    policyRequest += 1;
    if (clearError) policyError.value = "";
  }

  /** Read the content-policy job once; true when it has settled. */
  async function checkPolicyJob(jobId: string): Promise<boolean> {
    try {
      const job = await jobsApi.get(jobId);
      policyJob.value = job;
      if (["completed", "failed", "cancelled"].includes(job.status)) {
        if (job.status === "completed") {
          await deps.refreshLanguages();
          await loadContentPolicy(String(job.result?.code || deps.selectedCode.value));
          toast(i18n.t("language.content_policy_generated"), { tone: "success" });
        } else if (job.status === "failed") {
          deps.setError(job.stage_detail || i18n.t("language.content_policy_missing_help"));
        }
        return true;
      }
    } catch {
      // Transient read failure: the next event or fallback poll retries.
    }
    return false;
  }

  function monitorPolicy(jobId: string) {
    stopPolicyFollow?.();
    let done = false;
    // Realtime job events drive refreshes; REST polling only while the socket is unavailable.
    stopPolicyFollow = followResource({
      topic: `job:${jobId}`,
      immediate: true,
      isDone: () => done,
      refresh: async () => {
        done = await checkPolicyJob(jobId);
      },
    });
  }

  /** Adopt a generation job recovered from the Operations job list on page load. */
  function adoptJob(job: JobSummary) {
    policyJob.value = job;
    if (!["failed", "cancelled", "completed"].includes(job.status)) monitorPolicy(job.id);
  }

  async function generateContentPolicy() {
    const profile = deps.selectedProvider.value;
    const code = deps.currentCode();
    if (!profile || !code) {
      deps.setError(i18n.t("language.provider_profile_required"));
      return;
    }
    const model = String(profile.model || "").trim();
    if (!model) {
      deps.setError(i18n.t("language.provider_model_required"));
      return;
    }
    deps.setError("");
    try {
      const created = await systemApi.generateLanguageContentPolicy({
        code,
        provider: profile.type,
        model,
        base_url: profile.base_url || undefined,
        // The OpenAI key lives on the browser profile. Record review sends it with
        // the request; leaving it off makes this call go out with no credential.
        api_key: profile.api_key || undefined,
        generation: providerGeneration(profile),
        provider_profile_id: profile.id,
        max_concurrent_requests: profile.max_concurrent_requests || 1,
      });
      policyJob.value = created;
      registerExternalJob(created);
      toast(i18n.t("language.content_policy_generating"), { tone: "info" });
      monitorPolicy(created.id);
    } catch (exc) {
      deps.setError(exc instanceof Error ? exc.message : String(exc));
    }
  }

  function addPolicyTerm() {
    const term = newPolicyTerm.value.trim();
    if (!term || !contentPolicy.value) return;
    const blocked = [...(contentPolicy.value.blocked_terms || [])];
    if (!blocked.includes(term)) blocked.push(term);
    contentPolicy.value = { ...contentPolicy.value, blocked_terms: blocked };
    newPolicyTerm.value = "";
  }

  function removePolicyTerm(term: string) {
    if (!contentPolicy.value) return;
    contentPolicy.value = {
      ...contentPolicy.value,
      blocked_terms: (contentPolicy.value.blocked_terms || []).filter((item) => item !== term),
    };
  }

  async function saveContentPolicy() {
    const code = deps.currentCode();
    if (!code || !contentPolicy.value) return;
    savingPolicy.value = true;
    deps.setError("");
    try {
      contentPolicy.value = await systemApi.updateLanguageContentPolicy(code, {
        blocked_terms: contentPolicy.value.blocked_terms || [],
        contextual_terms: contentPolicy.value.contextual_terms || [],
      });
      await deps.refreshLanguages();
      toast(i18n.t("language.content_policy_saved"), { tone: "success" });
    } catch (exc) {
      deps.setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      savingPolicy.value = false;
    }
  }

  onUnmounted(() => {
    disposed = true;
    policyRequest += 1;
    stopPolicyFollow?.();
  });

  return {
    policyLoading,
    policyError,
    contentPolicy,
    newPolicyTerm,
    savingPolicy,
    policyReady,
    policyBusy,
    loadContentPolicy,
    resetPolicy,
    adoptJob,
    generateContentPolicy,
    addPolicyTerm,
    removePolicyTerm,
    saveContentPolicy,
  };
}
