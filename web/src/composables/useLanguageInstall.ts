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

import { computed, onUnmounted, ref, watch, type ComputedRef, type Ref } from "vue";
import { systemApi, type LanguageInfo, type ProviderProfile } from "../api/system";
import { jobsApi, type JobSummary } from "../api/jobs";
import { useI18nStore } from "../stores/i18n";
import { registerExternalJob } from "../domain/jobsActions";
import {
  localeDisplayName,
  providerGeneration,
  regionFlagForLocale,
  translationRiskForModel,
} from "../domain/languageWorkspace";
import { toast } from "./notifications";
import { followResource } from "../realtime/follow";
import type { DictionaryStatusFilter } from "./useLanguageDictionary";

/** Callbacks the install workspace borrows from the view that owns it. */
export interface LanguageInstallDeps {
  /** Show a failure message in the view's error banner. */
  setError: (message: string) => void;
  /** Re-read the installed-locale list after a save or a completed install. */
  refreshLanguages: () => Promise<void>;
  /** Open a locale in the editor after its install job completes. */
  loadLocale: (code: string) => Promise<void>;
  /** The installed locales; drives the duplicate-code check and resume eligibility. */
  languages: Ref<LanguageInfo[]>;
  /** The provider profile a translation would use. */
  selectedProvider: ComputedRef<ProviderProfile | null>;
  /** The selected provider-profile id; resume restores the job's prior profile. */
  selectedProviderId: Ref<string>;
  /** The selectable provider profiles; resume only restores profiles that still exist. */
  providerProfiles: Ref<ProviderProfile[]>;
  /** The dictionary status filter; a completed install with fallbacks switches it to review. */
  statusFilter: Ref<DictionaryStatusFilter>;
  /** Hand a recovered content-policy job to the policy workspace. */
  adoptPolicyJob: (job: JobSummary) => void;
}

/**
 * Own the dictionary-install workspace for one Languages view: the
 * install draft and its name/flag suggestions, the model-translation
 * risk gate, the install job and its progress/resume state, and the
 * submit/poll/restore operations.
 *
 * The view drives the surrounding shell: opening the dialog from the
 * header or the `?install=` route parameter, the close and manage-
 * provider confirmation dialogs, and focus management. The
 * composable owns everything the dialog reads and everything the
 * background translation job needs.
 */
export function useLanguageInstall(deps: LanguageInstallDeps) {
  const i18n = useI18nStore();
  const installOpen = ref(false);
  const installing = ref(false);
  const install = ref({ code: "", name: "", flag: "🌐" });
  const installAutoName = ref("");
  const installFlagTouched = ref(false);
  const installJob = ref<JobSummary | null>(null);
  const resumeJobId = ref("");
  const translationRiskAcknowledged = ref(false);
  let stopInstallFollow: (() => void) | undefined;

  const installProgress = computed(() => {
    const total = Number(installJob.value?.total || 0);
    const completed = Number(installJob.value?.completed || 0);
    return total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0;
  });
  const installCodeExists = computed(() => {
    const candidate = install.value.code.trim().replaceAll("_", "-").toLowerCase();
    return (
      Boolean(candidate) &&
      deps.languages.value.some(
        (item) => item.code.replaceAll("_", "-").toLowerCase() === candidate,
      )
    );
  });
  const installDraftDirty = computed(() =>
    Boolean(
      install.value.code.trim() ||
        install.value.name.trim() ||
        (install.value.flag && install.value.flag !== "🌐"),
    ),
  );
  const modelTranslationRisk = computed(() =>
    translationRiskForModel(String(deps.selectedProvider.value?.model || "")),
  );
  const modelTranslationRiskMessage = computed(() => {
    const risk = modelTranslationRisk.value;
    if (!risk) return "";
    if (risk.kind === "embedding")
      return i18n.tf("language.model_translation_risk_embedding", { model: risk.label });
    if (risk.kind === "code")
      return i18n.tf("language.model_translation_risk_code", { model: risk.label });
    if (risk.kind === "language")
      return i18n.tf("language.model_translation_risk_language", { model: risk.label });
    return i18n.tf("language.model_translation_risk_small", { model: risk.label });
  });
  const resumableInstallJob = computed(() => {
    const job = installJob.value;
    if (!job || !["failed", "cancelled"].includes(job.status)) return null;
    return job.result?.resumable ? job : null;
  });
  const installFailureCount = computed(() =>
    Number(installJob.value?.result?.failed_count || installJob.value?.result?.fallback_count || 0),
  );
  const installPartialCount = computed(() =>
    Number(
      installJob.value?.result?.partial_key_count ||
        installJob.value?.result?.translated_count ||
        installJob.value?.completed ||
        0,
    ),
  );

  function setInstallFlag(value: string) {
    install.value.flag = value;
    installFlagTouched.value = true;
  }

  /** Read the translation job once; true when it has settled. */
  async function checkInstallJob(jobId: string): Promise<boolean> {
    try {
      const job = await jobsApi.get(jobId);
      installJob.value = job;
      if (["completed", "failed", "cancelled"].includes(job.status)) {
        if (job.status === "completed") {
          await deps.refreshLanguages();
          window.dispatchEvent(
            new CustomEvent("derridai:languages-changed", {
              detail: { source: "language-install", jobId },
            }),
          );
          const code = String(job.result?.code || job.request?.code || "");
          if (code) await deps.loadLocale(code);
          const fallbackCount = Number(job.result?.fallback_count || job.result?.failed_count || 0);
          if (fallbackCount > 0) {
            deps.statusFilter.value = "review";
            toast(
              i18n.tf("language.installed_with_fallbacks", {
                count: fallbackCount.toLocaleString(i18n.locale),
              }),
              { tone: "warning" },
            );
          } else {
            toast(i18n.t("language.translation_complete"), { tone: "success" });
          }
          resumeJobId.value = "";
        } else if (job.status === "failed") {
          deps.setError(
            i18n.tf("language.translation_failed_detail", {
              message: job.stage_detail || i18n.t("language.translation_failed"),
            }),
          );
        } else if (job.result?.resumable) {
          toast(i18n.t("language.partial_translation_restored"), { tone: "info" });
        }
        return true;
      }
    } catch {
      // Transient read failure: the next event or fallback poll retries.
    }
    return false;
  }
  function monitorInstall(jobId: string) {
    stopInstallFollow?.();
    let done = false;
    // Realtime job events drive refreshes; REST polling only while the socket is unavailable.
    stopInstallFollow = followResource({
      topic: `job:${jobId}`,
      immediate: true,
      isDone: () => done,
      refresh: async () => {
        done = await checkInstallJob(jobId);
      },
    });
  }

  function openInstallDialog(code = "") {
    resumeJobId.value = "";
    const normalized = code.trim().replaceAll("_", "-");
    const name = normalized ? localeDisplayName(normalized, i18n.locale) : "";
    install.value = {
      code: normalized,
      name,
      flag: normalized ? regionFlagForLocale(normalized) || "🌐" : "🌐",
    };
    installAutoName.value = name;
    installFlagTouched.value = Boolean(normalized);
    translationRiskAcknowledged.value = false;
    installOpen.value = true;
  }

  function openResumeDialog() {
    const job = resumableInstallJob.value;
    if (!job) return;
    const result = (job.result || {}) as Record<string, unknown>;
    const request = (job.request || {}) as Record<string, unknown>;
    const code = String(result.code || request.code || "");
    if (
      !code ||
      deps.languages.value.some(
        (item) =>
          item.code.replaceAll("_", "-").toLowerCase() === code.replaceAll("_", "-").toLowerCase(),
      )
    ) {
      deps.setError(i18n.t("language.resume_no_longer_needed"));
      return;
    }
    install.value = {
      code,
      name: String(result.name || request.name || localeDisplayName(code, i18n.locale)),
      flag: String(result.flag || request.flag || regionFlagForLocale(code) || "🌐"),
    };
    installAutoName.value = install.value.name;
    installFlagTouched.value = true;
    resumeJobId.value = job.id;
    const priorProfileId = String(job.provider_profile_id || "");
    if (priorProfileId && deps.providerProfiles.value.some((item) => item.id === priorProfileId))
      deps.selectedProviderId.value = priorProfileId;
    translationRiskAcknowledged.value = false;
    deps.setError("");
    installOpen.value = true;
  }

  async function restoreLanguageTranslationJob() {
    try {
      const data = await jobsApi.list();
      const summary = data.jobs.find(
        (job) =>
          job.mode === "language_dictionary" &&
          ["queued", "running", "cancelling", "failed", "cancelled"].includes(job.status),
      );
      const policySummary = data.jobs.find(
        (job) =>
          job.mode === "language_content_policy" &&
          ["queued", "running", "cancelling"].includes(job.status),
      );
      if (policySummary) {
        const job = await jobsApi.get(policySummary.id);
        deps.adoptPolicyJob(job);
      }
      if (!summary) return;
      const job = await jobsApi.get(summary.id);
      const code = String(job.result?.code || job.request?.code || "");
      if (
        code &&
        deps.languages.value.some(
          (item) =>
            item.code.replaceAll("_", "-").toLowerCase() ===
            code.replaceAll("_", "-").toLowerCase(),
        ) &&
        ["failed", "cancelled"].includes(job.status)
      )
        return;
      installJob.value = job;
      if (!["failed", "cancelled", "completed"].includes(job.status)) monitorInstall(job.id);
    } catch {
      // Job recovery is a convenience; a transient Operations failure must not block the page.
    }
  }

  async function installLanguage() {
    const profile = deps.selectedProvider.value;
    if (!profile) {
      deps.setError(i18n.t("language.provider_profile_required"));
      return;
    }
    if (installCodeExists.value) {
      deps.setError(i18n.t("language.locale_already_installed"));
      return;
    }
    if (modelTranslationRisk.value && !translationRiskAcknowledged.value) {
      deps.setError(i18n.t("language.model_translation_risk_ack_required"));
      return;
    }
    installing.value = true;
    deps.setError("");
    try {
      const model = String(profile.model || "").trim();
      if (!model) throw new Error(i18n.t("language.provider_model_required"));
      const status = await systemApi.researcherProviderStatus({
        id: profile.id,
        type: profile.type,
        base_url: profile.base_url || undefined,
        api_key: profile.api_key || undefined,
      });
      if (!status.available)
        throw new Error(
          i18n.tf("language.provider_unavailable", {
            message: status.error || i18n.t("language.provider_unavailable_short"),
          }),
        );
      const created = await systemApi.installLanguage({
        code: install.value.code.trim(),
        name:
          install.value.name.trim() || localeDisplayName(install.value.code.trim(), i18n.locale),
        flag: install.value.flag.trim() || regionFlagForLocale(install.value.code) || "🌐",
        resume_job_id: resumeJobId.value || undefined,
        provider: profile.type,
        model,
        base_url: profile.base_url || undefined,
        api_key: profile.api_key || undefined,
        generation: providerGeneration(profile),
        provider_profile_id: profile.id,
        max_concurrent_requests: profile.max_concurrent_requests || 1,
      });
      const wasResume = Boolean(resumeJobId.value);
      installOpen.value = false;
      installJob.value = created;
      registerExternalJob(created);
      toast(
        i18n.t(
          wasResume ? "language.translation_resumed" : "language.translation_started_modern",
          wasResume
            ? "Translation resumed from the retained partial dictionary."
            : "Translation started. DerridAI is translating the English interface set before installing the locale.",
        ),
        { tone: "success" },
      );
      resumeJobId.value = "";
      monitorInstall(created.id);
      install.value = { code: "", name: "", flag: "🌐" };
      installAutoName.value = "";
      installFlagTouched.value = false;
    } catch (exc) {
      deps.setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      installing.value = false;
    }
  }

  // Switching provider (or its model) resets the risk acknowledgment: the
  // new model may carry a different translation risk.
  watch(deps.selectedProviderId, () => {
    translationRiskAcknowledged.value = false;
  });
  watch(
    () => deps.selectedProvider.value?.model,
    () => {
      translationRiskAcknowledged.value = false;
    },
  );

  // The draft code drives the name suggestion and the flag suggestion until
  // the reviewer touches either field.
  watch(
    () => install.value.code,
    (code) => {
      const value = code.trim();
      if (!value) {
        if (install.value.name === installAutoName.value) install.value.name = "";
        installAutoName.value = "";
        if (!installFlagTouched.value) install.value.flag = "🌐";
        return;
      }
      const suggestedName = localeDisplayName(value, i18n.locale);
      if (!install.value.name.trim() || install.value.name === installAutoName.value) {
        install.value.name = suggestedName;
        installAutoName.value = suggestedName;
      }
      if (!installFlagTouched.value) install.value.flag = regionFlagForLocale(value);
    },
  );

  onUnmounted(() => {
    stopInstallFollow?.();
  });

  return {
    installOpen,
    installing,
    install,
    installJob,
    resumeJobId,
    translationRiskAcknowledged,
    installProgress,
    installCodeExists,
    installDraftDirty,
    modelTranslationRisk,
    modelTranslationRiskMessage,
    resumableInstallJob,
    installFailureCount,
    installPartialCount,
    setInstallFlag,
    openInstallDialog,
    openResumeDialog,
    restoreLanguageTranslationJob,
    installLanguage,
  };
}
