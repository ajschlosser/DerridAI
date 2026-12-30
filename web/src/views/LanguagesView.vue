<!--
This file is part of DerridAI, a cELF-compliant research workspace
Copyright © 2026  Aaron John Schlosser, PhD

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
-->

<script setup lang="ts">
import { toast } from "../composables/notifications";
import { useLanguageContentPolicy } from "../composables/useLanguageContentPolicy";
import { useLanguageDictionary } from "../composables/useLanguageDictionary";
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { systemApi, type LanguageInfo, type ProviderProfile } from "../api/system";
import { jobsApi, type JobSummary } from "../api/jobs";
import { useI18nStore } from "../stores/i18n";
import { registerExternalJob } from "../domain/jobsActions";
import {
  flagFor,
  localeDisplayName,
  providerGeneration,
  regionFlagForLocale,
  translationRiskForModel,
} from "../domain/languageWorkspace";
import { navigateTo } from "../domain/sharedNavigation";
import {
  getProviderProfilesForUi,
  getDefaultProviderProfileId,
} from "../domain/sharedProviderProfiles";
import { followResource } from "../realtime/follow";
import LanguageFlag from "../components/LanguageFlag.vue";
import ProviderProfileSelect from "../components/ProviderProfileSelect.vue";
import CountryFlagPicker from "../components/languages/CountryFlagPicker.vue";
import LanguageWorkspaceHeader from "../components/languages/LanguageWorkspaceHeader.vue";
import LanguagePolicyCard from "../components/languages/LanguagePolicyCard.vue";
import LanguageStringEditor from "../components/languages/LanguageStringEditor.vue";
import LanguageLocaleRail from "../components/languages/LanguageLocaleRail.vue";
import LocalePreferencesCard from "../components/languages/LocalePreferencesCard.vue";
import AppIcon from "../components/AppIcon.vue";
import UiLoadingState from "../components/ui/UiLoadingState.vue";
import UiTooltip from "../components/ui/UiTooltip.vue";

const i18n = useI18nStore();
const route = useRoute();
const router = useRouter();
const languages = ref<LanguageInfo[]>([]);
const selectedCode = ref(String(route.query.locale || i18n.locale || "en-US"));
const providerProfiles = ref<ProviderProfile[]>([]);
const selectedProviderId = ref("");
const loading = ref(true);
const installing = ref(false);
const error = ref("");
const readError = ref("");
const workspaceReady = ref(false);
let dictionaryRequest = 0;
let disposed = false;
const installOpen = ref(false);
const installCloseConfirm = ref(false);
const manageProvidersConfirm = ref(false);
const headerRef = ref<InstanceType<typeof LanguageWorkspaceHeader> | null>(null);
const installCodeInput = ref<HTMLInputElement | null>(null);
const installDialog = ref<HTMLElement | null>(null);
const installCloseDialog = ref<HTMLElement | null>(null);
const manageProvidersDialog = ref<HTMLElement | null>(null);
const unsavedDialog = ref<HTMLElement | null>(null);
const deleteDialog = ref<HTMLElement | null>(null);
let confirmationReturnFocus: HTMLElement | null = null;
const pendingDelete = ref<LanguageInfo | null>(null);
const pendingLocaleCode = ref("");
const install = ref({ code: "", name: "", flag: "🌐" });
const installAutoName = ref("");
const installFlagTouched = ref(false);
const installJob = ref<JobSummary | null>(null);
const resumeJobId = ref("");
const translationRiskAcknowledged = ref(false);
let stopInstallFollow: (() => void) | undefined;

const selectedProvider = computed(
  () =>
    providerProfiles.value.find((item) => item.id === selectedProviderId.value) ||
    providerProfiles.value[0] ||
    null,
);
const installProgress = computed(() => {
  const total = Number(installJob.value?.total || 0);
  const completed = Number(installJob.value?.completed || 0);
  return total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0;
});
const installCodeExists = computed(() => {
  const candidate = install.value.code.trim().replaceAll("_", "-").toLowerCase();
  return (
    Boolean(candidate) &&
    languages.value.some((item) => item.code.replaceAll("_", "-").toLowerCase() === candidate)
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
  translationRiskForModel(String(selectedProvider.value?.model || "")),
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
const pendingPolicyCount = computed(
  () => languages.value.filter((item) => !item.content_policy_ready).length,
);

function setInstallFlag(value: string) {
  install.value.flag = value;
  installFlagTouched.value = true;
}
function refreshProviderProfiles() {
  providerProfiles.value = (getProviderProfilesForUi() || []) as ProviderProfile[];
  const preferred = getDefaultProviderProfileId() || "";
  if (!providerProfiles.value.some((item) => item.id === selectedProviderId.value)) {
    selectedProviderId.value = providerProfiles.value.some((item) => item.id === preferred)
      ? preferred
      : providerProfiles.value[0]?.id || "";
  }
}
async function refreshLanguages() {
  const data = await systemApi.languages();
  languages.value = data.languages.map((item) => ({
    ...item,
    flag: flagFor(item.code, item.flag),
  }));
  if (!languages.value.some((item) => item.code === selectedCode.value))
    selectedCode.value = languages.value[0]?.code || "en-US";
}

// The dictionary workspace owns the loaded dictionary, its edit baseline, the string
// filters, and the editing operations. The view drives locale loads into it and keeps
// the URL in sync with the filters.
const {
  current,
  referenceDictionary,
  baseline,
  saving,
  keyQuery,
  activeCategory,
  statusFilter,
  newKey,
  newValue,
  isCanonical,
  categories,
  rows,
  trackedFallbackCount,
  trackedFallbackFailures,
  stats,
  editorRows,
  dirty,
  snapshotCurrent,
  updateValue,
  addDictionaryEntry,
  removeDictionaryEntry,
  exportDictionary,
  importDictionary,
  save,
} = useLanguageDictionary({
  setError: (message) => {
    error.value = message;
  },
  refreshLanguages,
});

// The policy workspace keeps its own state; the view drives locale changes into it and
// shows its failures in the shared error banner.
const {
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
} = useLanguageContentPolicy({
  selectedCode,
  selectedProvider,
  currentCode: () => current.value?.code ?? null,
  setError: (message) => {
    error.value = message;
  },
  refreshLanguages,
});

function syncRouteState() {
  void router.replace({
    name: "languages",
    query: {
      ...route.query,
      locale: selectedCode.value || undefined,
      q: keyQuery.value || undefined,
      category: activeCategory.value !== "all" ? activeCategory.value : undefined,
      status: statusFilter.value !== "all" ? statusFilter.value : undefined,
    },
  });
}

async function load(code = selectedCode.value, resetFilters = true) {
  if (disposed) return;
  const request = ++dictionaryRequest;
  const sameDictionary = current.value?.code === code;
  selectedCode.value = code;
  if (!sameDictionary) {
    current.value = null;
    baseline.value = "";
    resetPolicy();
  }
  loading.value = true;
  readError.value = "";
  try {
    const value = await systemApi.language(code);
    if (request !== dictionaryRequest || disposed) return;
    // Same-resource refresh may complete after the user starts editing.
    if (!sameDictionary || !dirty.value) {
      current.value = { ...value, flag: flagFor(value.code, value.flag) };
      baseline.value = snapshotCurrent();
    }
    if (resetFilters && !sameDictionary) {
      keyQuery.value = "";
      activeCategory.value = categories.value[1]?.id || "all";
      statusFilter.value = "all";
    } else if (
      activeCategory.value !== "all" &&
      !categories.value.some((item) => item.id === activeCategory.value)
    ) {
      activeCategory.value = "all";
    }
    void loadContentPolicy(code);
    syncRouteState();
  } catch (exc) {
    if (request !== dictionaryRequest || disposed) return;
    if (
      exc &&
      typeof exc === "object" &&
      "status" in exc &&
      [401, 403].includes(Number(exc.status))
    ) {
      current.value = null;
      resetPolicy(false);
    }
    readError.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    if (request === dictionaryRequest && !disposed) loading.value = false;
  }
}
function rememberConfirmationFocus() {
  confirmationReturnFocus =
    document.activeElement instanceof HTMLElement ? document.activeElement : null;
}
function restoreConfirmationFocus() {
  const target = confirmationReturnFocus;
  confirmationReturnFocus = null;
  if (target?.isConnected) target.focus();
}
async function focusDialog(root: HTMLElement | null) {
  await nextTick();
  root
    ?.querySelector<HTMLElement>(
      'button:not([disabled]),input:not([disabled]),textarea:not([disabled]),select:not([disabled]),[href],[tabindex]:not([tabindex="-1"])',
    )
    ?.focus();
}
function requestLoad(code: string) {
  if (code === selectedCode.value) return;
  if (dirty.value) {
    rememberConfirmationFocus();
    pendingLocaleCode.value = code;
    return;
  }
  void load(code);
}
function discardAndSwitch() {
  const code = pendingLocaleCode.value;
  pendingLocaleCode.value = "";
  if (code) void load(code);
}
async function saveAndSwitch() {
  const code = pendingLocaleCode.value;
  if (await save()) {
    pendingLocaleCode.value = "";
    if (code) await load(code);
  }
}
/** Read the translation job once; true when it has settled. */
async function checkInstallJob(jobId: string): Promise<boolean> {
  try {
    const job = await jobsApi.get(jobId);
    installJob.value = job;
    if (["completed", "failed", "cancelled"].includes(job.status)) {
      if (job.status === "completed") {
        await refreshLanguages();
        window.dispatchEvent(
          new CustomEvent("derridai:languages-changed", {
            detail: { source: "language-install", jobId },
          }),
        );
        const code = String(job.result?.code || job.request?.code || "");
        if (code) await load(code);
        const fallbackCount = Number(job.result?.fallback_count || job.result?.failed_count || 0);
        if (fallbackCount > 0) {
          statusFilter.value = "review";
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
        error.value = i18n.tf("language.translation_failed_detail", {
          message: job.stage_detail || i18n.t("language.translation_failed"),
        });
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

function requestCloseInstall() {
  if (installing.value) return;
  if (installDraftDirty.value) {
    rememberConfirmationFocus();
    installCloseConfirm.value = true;
    return;
  }
  installOpen.value = false;
}

function discardInstallDraft() {
  installCloseConfirm.value = false;
  installOpen.value = false;
}

function openResumeDialog() {
  const job = resumableInstallJob.value;
  if (!job) return;
  const result = (job.result || {}) as Record<string, unknown>;
  const request = (job.request || {}) as Record<string, unknown>;
  const code = String(result.code || request.code || "");
  if (
    !code ||
    languages.value.some(
      (item) =>
        item.code.replaceAll("_", "-").toLowerCase() === code.replaceAll("_", "-").toLowerCase(),
    )
  ) {
    error.value = i18n.t("language.resume_no_longer_needed");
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
  if (priorProfileId && providerProfiles.value.some((item) => item.id === priorProfileId))
    selectedProviderId.value = priorProfileId;
  translationRiskAcknowledged.value = false;
  error.value = "";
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
      adoptJob(job);
    }
    if (!summary) return;
    const job = await jobsApi.get(summary.id);
    const code = String(job.result?.code || job.request?.code || "");
    if (
      code &&
      languages.value.some(
        (item) =>
          item.code.replaceAll("_", "-").toLowerCase() === code.replaceAll("_", "-").toLowerCase(),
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
  const profile = selectedProvider.value;
  if (!profile) {
    error.value = i18n.t("language.provider_profile_required");
    return;
  }
  if (installCodeExists.value) {
    error.value = i18n.t("language.locale_already_installed");
    return;
  }
  if (modelTranslationRisk.value && !translationRiskAcknowledged.value) {
    error.value = i18n.t("language.model_translation_risk_ack_required");
    return;
  }
  installing.value = true;
  error.value = "";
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
      name: install.value.name.trim() || localeDisplayName(install.value.code.trim(), i18n.locale),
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
    error.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    installing.value = false;
  }
}

function requestManageProviders() {
  rememberConfirmationFocus();
  manageProvidersConfirm.value = true;
}
function confirmManageProviders() {
  confirmationReturnFocus = null;
  manageProvidersConfirm.value = false;
  installOpen.value = false;
  window.dispatchEvent(
    new CustomEvent("derridai:navigate-native", {
      detail: { path: "/providers", runtimeView: "providers" },
    }),
  );
}
function removeLanguage(item: LanguageInfo) {
  if (["en-US", "fr-CA"].includes(item.code)) return;
  rememberConfirmationFocus();
  pendingDelete.value = item;
}
async function confirmRemoveLanguage() {
  const item = pendingDelete.value;
  if (!item) return;
  try {
    await systemApi.deleteLanguage(item.code);
    pendingDelete.value = null;
    await refreshLanguages();
    window.dispatchEvent(
      new CustomEvent("derridai:languages-changed", {
        detail: { source: "language-delete", code: item.code },
      }),
    );
    await load(languages.value[0]?.code || "en-US");
    toast(i18n.t("language.removed"), { tone: "success" });
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc);
  }
}
function trapFocus(event: KeyboardEvent, root: HTMLElement | null) {
  if (event.key !== "Tab" || !root) return;
  const focusable = [
    ...root.querySelectorAll<HTMLElement>(
      'button:not([disabled]),input:not([disabled]),textarea:not([disabled]),select:not([disabled]),[href],[tabindex]:not([tabindex="-1"])',
    ),
  ].filter((el) => !el.hasAttribute("hidden"));
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

watch([keyQuery, activeCategory, statusFilter], () => syncRouteState());
watch(
  () => route.query.locale,
  (value) => {
    const requested = String(value || "");
    if (!requested || requested === selectedCode.value) return;
    requestLoad(requested);
  },
);
watch(selectedProviderId, () => {
  translationRiskAcknowledged.value = false;
});
watch(
  () => selectedProvider.value?.model,
  () => {
    translationRiskAcknowledged.value = false;
  },
);

watch(installOpen, async (open) => {
  if (open) {
    refreshProviderProfiles();
    await nextTick();
    installCodeInput.value?.focus();
  } else if (!manageProvidersConfirm.value) headerRef.value?.focusInstall?.();
});

watch(manageProvidersConfirm, async (open) => {
  if (open) await focusDialog(manageProvidersDialog.value);
  else if (installOpen.value) restoreConfirmationFocus();
});
watch(installCloseConfirm, async (open) => {
  if (open) await focusDialog(installCloseDialog.value);
  else if (installOpen.value) restoreConfirmationFocus();
});
watch(pendingLocaleCode, async (code) => {
  if (code) await focusDialog(unsavedDialog.value);
  else restoreConfirmationFocus();
});
watch(pendingDelete, async (item) => {
  if (item) await focusDialog(deleteDialog.value);
  else restoreConfirmationFocus();
});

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

async function initialize() {
  if (disposed) return;
  loading.value = true;
  readError.value = "";
  try {
    refreshProviderProfiles();
    const base = await systemApi.language("en-US");
    if (disposed) return;
    referenceDictionary.value = base.dictionary || {};
    await refreshLanguages();
    if (disposed) return;
    workspaceReady.value = true;
    await load(selectedCode.value, false);
    if (!disposed) await restoreLanguageTranslationJob();

    const requestedInstall = String(route.query.install || "").trim();
    if (
      !disposed &&
      requestedInstall &&
      !languages.value.some(
        (item) =>
          item.code.replaceAll("_", "-").toLowerCase() ===
          requestedInstall.replaceAll("_", "-").toLowerCase(),
      )
    ) {
      openInstallDialog(requestedInstall);
      const query = { ...route.query };
      delete query.install;
      await router.replace({ query });
    }
  } catch (exc) {
    if (disposed) return;
    readError.value = exc instanceof Error ? exc.message : String(exc);
    loading.value = false;
  }
}
onMounted(() => void initialize());
onUnmounted(() => {
  disposed = true;
  dictionaryRequest += 1;
  stopInstallFollow?.();
});
</script>

<template>
  <main class="vue-native-page languages-page language-studio">
    <LanguageWorkspaceHeader
      ref="headerRef"
      :pending="!workspaceReady && loading"
      :ready="workspaceReady"
      :language-count="languages.length"
      :key-count="Object.keys(referenceDictionary).length"
      :policy-pending-count="pendingPolicyCount"
      @install="openInstallDialog"
    />

    <LocalePreferencesCard @install-browser-language="openInstallDialog" />

    <div v-if="readError" class="language-alert error language-read-error" role="alert">
      <span>{{ readError }}</span>
      <span v-if="current">{{ i18n.t("loading.stale") }}</span>
      <button
        type="button"
        class="btn"
        @click="workspaceReady ? load(selectedCode, false) : initialize()"
      >
        {{ i18n.t("ui.retry") }}
      </button>
    </div>
    <div v-if="error" class="language-alert error" role="alert">
      <AppIcon name="warning" /><span>{{ error }}</span
      ><button type="button" :aria-label="i18n.t('ui.close')" @click="error = ''">×</button>
    </div>
    <section v-if="pendingPolicyCount" class="language-policy-banner" role="status">
      <AppIcon name="warning" />
      <span>{{
        i18n.tf("language.content_policy_missing_banner", {
          count: pendingPolicyCount.toLocaleString(i18n.locale),
        })
      }}</span>
    </section>
    <section
      v-if="installJob && !['completed', 'failed', 'cancelled'].includes(installJob.status)"
      class="translation-progress-card"
      aria-live="polite"
    >
      <div class="translation-progress-icon"><span class="spinner"></span></div>
      <div>
        <b>{{ i18n.t("language.translating_install") }}</b
        ><span>{{ installJob.stage_detail || i18n.t("language.translation_in_progress") }}</span>
        <div class="translation-progress-track">
          <i :style="{ width: `${installProgress}%` }"></i>
        </div>
      </div>
      <div class="translation-progress-actions">
        <strong>{{ installProgress }}%</strong
        ><button type="button" class="btn tiny" @click="navigateTo('home')">
          {{ i18n.t("language.track_operations") }}
        </button>
      </div>
    </section>
    <section v-if="resumableInstallJob" class="translation-recovery-card" aria-live="polite">
      <div class="translation-recovery-icon" aria-hidden="true"><AppIcon name="history" /></div>
      <div class="translation-recovery-copy">
        <b>{{ i18n.t("language.translation_incomplete_title") }}</b>
        <span>{{
          i18n.tf("language.translation_incomplete_help", {
            done: installPartialCount.toLocaleString(i18n.locale),
            failed: installFailureCount.toLocaleString(i18n.locale),
          })
        }}</span>
      </div>
      <div class="translation-recovery-actions">
        <button type="button" class="btn primary" @click="openResumeDialog">
          {{ i18n.t("language.resume_translation") }}
        </button>
        <button type="button" class="btn tiny" @click="navigateTo('home')">
          {{ i18n.t("language.track_operations") }}
        </button>
      </div>
    </section>

    <section class="language-studio-grid">
      <LanguageLocaleRail
        :languages="languages"
        :workspace-ready="workspaceReady"
        :loading="loading"
        :selected-code="selectedCode"
        @select="requestLoad"
      />

      <section class="language-editor-workspace" aria-live="polite">
        <div v-if="loading && !current" class="language-loading">
          <UiLoadingState variant="skeleton" :label="i18n.t('ui.loading_dictionary')" />
        </div>
        <UiLoadingState
          v-if="loading && current"
          variant="inline"
          :label="i18n.t('loading.updating')"
        />
        <template v-if="current">
          <header class="language-editor-hero">
            <div class="language-editor-identity">
              <LanguageFlag
                :code="current.code"
                :symbol="flagFor(current.code, current.flag)"
                :label="current.name"
                size="large"
              />
              <div>
                <p>
                  {{
                    isCanonical
                      ? i18n.t("language.canonical_source")
                      : i18n.t("language.translation_target")
                  }}
                </p>
                <h2>{{ current.name }}</h2>
                <span
                  >{{ current.code }} · {{ stats.total.toLocaleString(i18n.locale) }}
                  {{ i18n.t("language.interface_strings") }}</span
                >
              </div>
            </div>
            <div class="language-editor-metrics">
              <span
                ><b>{{ stats.coverage }}%</b>{{ i18n.t("language.coverage") }}</span
              >
              <span v-if="!isCanonical"
                ><b>{{ stats.matchesEnglish.toLocaleString(i18n.locale) }}</b
                >{{ i18n.t("language.matches_english") }}</span
              >
              <span
                ><b>{{ stats.missing.toLocaleString(i18n.locale) }}</b
                >{{ i18n.t("language.missing") }}</span
              >
            </div>
            <div class="language-editor-save">
              <span v-if="dirty" class="unsaved-dot">{{ i18n.t("language.unsaved_changes") }}</span
              ><button class="btn primary" type="button" :disabled="saving || !dirty" @click="save">
                {{ saving ? i18n.t("ui.saving") : i18n.t("language.save_dictionary") }}
              </button>
            </div>
          </header>

          <section class="language-identity-card" :aria-label="i18n.t('language.locale_identity')">
            <label class="language-meta-field"
              ><span class="language-field-label"
                >{{ i18n.t("language.name") }}
                <UiTooltip :text="i18n.t('language.name_help')" placement="bottom" /></span
              ><input v-model="current.name" class="control"
            /></label>
            <CountryFlagPicker
              v-model="current.flag"
              :locale-code="current.code"
              :label="i18n.t('language.locale_icon')"
              :help="i18n.t('language.flag_library_help')"
            />
            <div class="language-source-card">
              <span class="language-field-label"
                >{{ i18n.t("language.source_language") }}
                <UiTooltip
                  :text="i18n.t('language.source_language_help')"
                  placement="bottom" /></span
              ><b>🇺🇸 {{ i18n.t("language.english_us") }}</b>
            </div>
            <button
              v-if="!['en-US', 'fr-CA'].includes(current.code)"
              type="button"
              class="language-remove-action"
              @click="removeLanguage(current)"
            >
              <AppIcon name="trash" />{{ i18n.t("language.remove_language") }}
            </button>
          </section>

          <LanguagePolicyCard
            v-model:new-policy-term="newPolicyTerm"
            v-model:selected-provider-id="selectedProviderId"
            :policy-loading="policyLoading"
            :policy-error="policyError"
            :content-policy="contentPolicy"
            :policy-ready="policyReady"
            :policy-busy="policyBusy"
            :saving-policy="savingPolicy"
            :provider-profiles="providerProfiles"
            :default-provider-profile-id="getDefaultProviderProfileId() || ''"
            :provider-selected="Boolean(selectedProvider)"
            @retry="loadContentPolicy()"
            @add-term="addPolicyTerm"
            @remove-term="removePolicyTerm"
            @save="saveContentPolicy"
            @generate="generateContentPolicy"
            @manage-providers="requestManageProviders"
          />

          <LanguageStringEditor
            :rows="editorRows"
            :total-count="rows.length"
            :categories="categories"
            :stats="stats"
            :is-canonical="isCanonical"
            :tracked-fallback-count="trackedFallbackCount"
            :tracked-fallback-failures="trackedFallbackFailures"
            :locale-code="current.code"
            v-model:key-query="keyQuery"
            v-model:active-category="activeCategory"
            v-model:status-filter="statusFilter"
            v-model:new-key="newKey"
            v-model:new-value="newValue"
            @review-fallbacks="
              keyQuery = '';
              statusFilter = 'review';
            "
            @clear-filters="
              keyQuery = '';
              statusFilter = 'all';
            "
            @update-value="updateValue"
            @remove-entry="removeDictionaryEntry"
            @add-entry="addDictionaryEntry"
            @export-dictionary="exportDictionary"
            @import-selected="importDictionary"
          />
        </template>
      </section>
    </section>

    <Teleport to="body">
      <div
        v-if="installOpen"
        class="workflow-overlay language-modal-overlay"
        role="presentation"
        @mousedown.self="requestCloseInstall"
        @keydown.esc.stop.prevent="requestCloseInstall"
        @keydown="trapFocus($event, installDialog)"
      >
        <section
          ref="installDialog"
          class="workflow-dialog language-install-dialog modern-language-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="language-install-title"
          aria-describedby="language-install-description"
        >
          <header class="workflow-dialog-header">
            <div class="workflow-heading">
              <span class="workflow-icon" aria-hidden="true">🌐</span>
              <div>
                <p>{{ i18n.t("language.install_kicker") }}</p>
                <h2 id="language-install-title">
                  {{ i18n.t("language.install_dictionary_modern") }}
                </h2>
                <span id="language-install-description">{{
                  i18n.t("language.install_help_modern")
                }}</span>
              </div>
            </div>
            <UiTooltip
              :text="i18n.t('ui.close')"
              trigger-mode="content"
              :content-focusable="false"
              placement="bottom"
            >
              <button
                class="icon-btn workflow-close"
                type="button"
                :aria-label="i18n.t('ui.close')"
                @click="requestCloseInstall"
              >
                ×
              </button>
            </UiTooltip>
          </header>
          <form class="workflow-form language-install-form" @submit.prevent="installLanguage">
            <section class="language-install-source">
              <span class="language-install-source-icon">🇺🇸</span>
              <div>
                <b>{{ i18n.t("language.english_source_set") }}</b
                ><small>{{
                  i18n.tf("language.source_key_count", {
                    count: Object.keys(referenceDictionary).length.toLocaleString(i18n.locale),
                  })
                }}</small>
              </div>
              <span class="source-lock"
                ><AppIcon name="lock" />{{ i18n.t("language.canonical") }}</span
              >
            </section>
            <section class="workflow-section">
              <div class="workflow-section-copy">
                <b>{{ i18n.t("language.identity_section") }}</b
                ><span>{{ i18n.t("language.identity_section_help_modern") }}</span>
              </div>
              <div class="workflow-fields workflow-identity-fields">
                <label class="workflow-field"
                  ><span class="language-field-label"
                    >{{ i18n.t("language.locale_code") }}
                    <UiTooltip
                      :text="i18n.t('language.locale_code_help_modern')"
                      placement="bottom" /></span
                  ><input
                    ref="installCodeInput"
                    v-model="install.code"
                    class="control"
                    required
                    autocomplete="off"
                    spellcheck="false"
                    placeholder="de-DE"
                    :disabled="Boolean(resumeJobId)" /></label
                ><label class="workflow-field"
                  ><span class="language-field-label"
                    >{{ i18n.t("language.name") }}
                    <UiTooltip :text="i18n.t('language.name_help')" placement="bottom" /></span
                  ><input
                    v-model="install.name"
                    class="control"
                    autocomplete="off"
                    placeholder="Deutsch (Deutschland)" /></label
                ><CountryFlagPicker
                  :model-value="install.flag"
                  :locale-code="install.code"
                  :label="i18n.t('language.locale_icon')"
                  :help="i18n.t('language.flag_library_help')"
                  @update:model-value="setInstallFlag"
                />
              </div>
            </section>
            <section v-if="resumeJobId" class="language-resume-notice" role="status">
              <AppIcon name="history" /><span
                ><b>{{ i18n.t("language.resuming_partial") }}</b
                ><small>{{
                  i18n.tf("language.resuming_partial_help", {
                    count: installPartialCount.toLocaleString(i18n.locale),
                  })
                }}</small></span
              >
            </section>
            <section class="workflow-section">
              <div class="workflow-section-copy">
                <b>{{ i18n.t("language.translation_section") }}</b
                ><span>{{ i18n.t("language.translation_section_help_modern") }}</span>
              </div>
              <div class="workflow-provider-area">
                <ProviderProfileSelect
                  v-model="selectedProviderId"
                  :profiles="providerProfiles"
                  :default-profile-id="getDefaultProviderProfileId() || ''"
                  :label="i18n.t('language.provider_profile')"
                  :help="i18n.t('language.provider_profile_help')"
                  :empty-title="i18n.t('language.no_provider_profiles')"
                  :empty-help="i18n.t('language.no_provider_profiles_help')"
                  :manage-label="i18n.t('language.manage_providers')"
                  :model-not-set-label="i18n.t('language.model_not_set')"
                  :default-label="i18n.t('ui.default')"
                  :concurrent-label="i18n.t('language.concurrent_requests')"
                  :context-label="i18n.t('providers.context_tokens')"
                  @manage="requestManageProviders"
                />
                <aside
                  v-if="modelTranslationRisk"
                  class="language-model-warning"
                  role="note"
                  aria-live="polite"
                >
                  <AppIcon name="warning" />
                  <div>
                    <b>{{ i18n.t("language.model_translation_risk_title") }}</b>
                    <p>{{ modelTranslationRiskMessage }}</p>
                    <label
                      ><input v-model="translationRiskAcknowledged" type="checkbox" /><span>{{
                        i18n.t("language.model_translation_risk_ack")
                      }}</span></label
                    >
                  </div>
                </aside>
              </div>
            </section>
            <section class="language-install-assurance">
              <div>
                <AppIcon name="check" /><span
                  ><b>{{ i18n.t("language.atomic_install") }}</b
                  ><small>{{ i18n.t("language.atomic_install_help") }}</small></span
                >
              </div>
              <div>
                <AppIcon name="history" /><span
                  ><b>{{ i18n.t("language.background_translation") }}</b
                  ><small>{{ i18n.t("language.background_translation_help_modern") }}</small></span
                >
              </div>
            </section>
            <footer class="workflow-actions">
              <button type="button" class="btn" @click="requestCloseInstall">
                {{ i18n.t("ui.cancel") }}</button
              ><button
                class="btn primary"
                :disabled="
                  installing ||
                  !install.code.trim() ||
                  !selectedProvider ||
                  installCodeExists ||
                  Boolean(modelTranslationRisk && !translationRiskAcknowledged)
                "
              >
                {{
                  installing
                    ? i18n.t("language.checking_provider")
                    : resumeJobId
                      ? i18n.t("language.resume_translation")
                      : i18n.t("language.translate_install")
                }}
              </button>
            </footer>
          </form>
        </section>
      </div>

      <div
        v-if="installCloseConfirm"
        class="native-confirm-backdrop"
        role="presentation"
        @click.self="installCloseConfirm = false"
        @keydown.esc.stop.prevent="installCloseConfirm = false"
        @keydown="trapFocus($event, installCloseDialog)"
      >
        <section
          ref="installCloseDialog"
          class="card native-confirm-card language-confirm-card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="discard-install-title"
        >
          <div class="cardhead">
            <div>
              <b id="discard-install-title">{{ i18n.t("language.discard_install_title") }}</b>
              <div class="note">
                {{ i18n.t("language.discard_install_help") }}
              </div>
            </div>
          </div>
          <div class="actions">
            <button class="btn" type="button" @click="installCloseConfirm = false">
              {{ i18n.t("language.keep_editing") }}</button
            ><button class="btn danger" type="button" @click="discardInstallDraft">
              {{ i18n.t("language.discard_install") }}
            </button>
          </div>
        </section>
      </div>

      <div
        v-if="manageProvidersConfirm"
        class="native-confirm-backdrop"
        role="presentation"
        @click.self="manageProvidersConfirm = false"
        @keydown.esc.stop.prevent="manageProvidersConfirm = false"
        @keydown="trapFocus($event, manageProvidersDialog)"
      >
        <section
          ref="manageProvidersDialog"
          class="card native-confirm-card language-confirm-card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="manage-provider-warning"
        >
          <div class="cardhead">
            <div>
              <b id="manage-provider-warning">{{ i18n.t("language.leave_install_title") }}</b>
              <div class="note">
                {{ i18n.t("language.leave_install_help") }}
              </div>
            </div>
          </div>
          <div class="actions">
            <button class="btn" type="button" @click="manageProvidersConfirm = false">
              {{ i18n.t("ui.stay") }}</button
            ><button class="btn primary" type="button" @click="confirmManageProviders">
              {{ i18n.t("language.leave_manage_providers") }}
            </button>
          </div>
        </section>
      </div>

      <div
        v-if="pendingLocaleCode"
        class="native-confirm-backdrop"
        role="presentation"
        @click.self="pendingLocaleCode = ''"
        @keydown.esc.stop.prevent="pendingLocaleCode = ''"
        @keydown="trapFocus($event, unsavedDialog)"
      >
        <section
          ref="unsavedDialog"
          class="card native-confirm-card language-confirm-card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="unsaved-language-title"
        >
          <div class="cardhead">
            <div>
              <b id="unsaved-language-title">{{ i18n.t("language.unsaved_title") }}</b>
              <div class="note">
                {{ i18n.t("language.unsaved_help") }}
              </div>
            </div>
          </div>
          <div class="actions">
            <button class="btn" type="button" @click="pendingLocaleCode = ''">
              {{ i18n.t("ui.cancel") }}</button
            ><button class="btn" type="button" @click="discardAndSwitch">
              {{ i18n.t("language.discard_switch") }}</button
            ><button class="btn primary" type="button" @click="saveAndSwitch">
              {{ i18n.t("language.save_switch") }}
            </button>
          </div>
        </section>
      </div>

      <div
        v-if="pendingDelete"
        class="native-confirm-backdrop"
        role="presentation"
        @click.self="pendingDelete = null"
        @keydown.esc.stop.prevent="pendingDelete = null"
        @keydown="trapFocus($event, deleteDialog)"
      >
        <section
          ref="deleteDialog"
          class="card native-confirm-card language-confirm-card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="remove-language-title"
        >
          <div class="cardhead">
            <div>
              <b id="remove-language-title">{{ i18n.t("language.remove_confirm") }}</b>
              <div class="note">{{ pendingDelete.name }} · {{ pendingDelete.code }}</div>
            </div>
          </div>
          <p>
            {{ i18n.t("language.remove_help") }}
          </p>
          <div class="actions">
            <button class="btn" type="button" @click="pendingDelete = null">
              {{ i18n.t("ui.cancel") }}</button
            ><button class="btn danger" type="button" @click="confirmRemoveLanguage">
              {{ i18n.t("language.remove_language") }}
            </button>
          </div>
        </section>
      </div>
    </Teleport>
  </main>
</template>

<style scoped>
.language-policy-banner {
  display: grid;
  grid-template-columns: 20px minmax(0, 1fr);
  gap: 10px;
  align-items: center;
  padding: 10px 12px;
  border: 1px solid var(--tone-warn-edge);
  border-radius: 11px;
  background: var(--tone-warn-bg);
  color: var(--tone-warn-fg);
  font-size: 0.8125rem;
  line-height: 1.45;
}
.language-policy-banner :deep(svg) {
  width: 18px;
  height: 18px;
  color: var(--tone-warn-fg);
}
.language-studio {
  display: grid;
  gap: var(--page-gap);
}
.language-alert {
  min-height: 46px;
  display: grid;
  grid-template-columns: 20px minmax(0, 1fr) 34px;
  gap: 10px;
  align-items: center;
  padding: 8px 10px;
  border: 1px solid var(--tone-danger-edge);
  border-radius: 11px;
  background: var(--tone-danger-bg);
  color: var(--tone-danger-fg);
  font-size: 0.78125rem;
}
.language-alert :deep(svg) {
  width: 18px;
  height: 18px;
}
.language-alert button {
  min-width: 34px;
  min-height: 34px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: inherit;
  font-size: 1.25rem;
  cursor: pointer;
}
.translation-progress-card {
  display: grid;
  grid-template-columns: 42px minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--card);
}
.translation-progress-icon {
  width: 38px;
  height: 38px;
  display: grid;
  place-items: center;
  border-radius: 10px;
  background: var(--card);
}
.translation-progress-card > div:nth-child(2) {
  display: grid;
  gap: 3px;
}
.translation-progress-card b {
  font-size: 0.78125rem;
  color: var(--text);
}
.translation-progress-card span {
  font-size: 0.8125rem;
  color: var(--muted);
}
.translation-progress-actions {
  display: grid;
  justify-items: end;
  gap: 5px;
}
.translation-progress-actions > strong {
  font-size: 0.8125rem;
  color: var(--accent-fg);
  font-variant-numeric: tabular-nums;
}
.translation-progress-track {
  height: 5px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--soft);
  margin-top: 3px;
}
.translation-progress-track i {
  display: block;
  height: 100%;
  background: var(--ui-accent, #3c8d62);
  transition: width 0.25s ease;
}
.translation-recovery-card {
  display: grid;
  grid-template-columns: 42px minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  padding: 12px 14px;
  border: 1px solid var(--tone-warn-edge);
  border-radius: 12px;
  background: var(--tone-warn-bg);
}
.translation-recovery-icon {
  width: 38px;
  height: 38px;
  display: grid;
  place-items: center;
  border-radius: 10px;
  background: var(--card);
  color: var(--tone-warn-fg);
}
.translation-recovery-icon :deep(svg) {
  width: 18px;
  height: 18px;
}
.translation-recovery-copy {
  display: grid;
  gap: 3px;
}
.translation-recovery-copy b {
  font-size: 0.78125rem;
  color: var(--tone-warn-fg);
}
.translation-recovery-copy span {
  font-size: 0.8125rem;
  line-height: 1.45;
  color: var(--tone-warn-fg);
}
.translation-recovery-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 7px;
  flex-wrap: wrap;
}
.language-resume-notice {
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 9px;
  align-items: start;
  margin: 14px 20px 0;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--soft);
  color: var(--text-2);
}
.language-resume-notice :deep(svg) {
  width: 17px;
  height: 17px;
  margin-top: 1px;
}
.language-resume-notice span {
  display: grid;
  gap: 2px;
}
.language-resume-notice b {
  font-size: 0.8125rem;
}
.language-resume-notice small {
  font-size: 0.8125rem;
  line-height: 1.4;
  color: var(--text-2);
}
.language-model-warning {
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 9px;
  align-items: start;
  margin-top: 10px;
  padding: 11px 12px;
  border: 1px solid var(--tone-warn-edge);
  border-radius: 10px;
  background: var(--tone-warn-bg);
  color: var(--tone-warn-fg);
}
.language-model-warning > :deep(svg) {
  width: 17px;
  height: 17px;
  margin-top: 2px;
}
.language-model-warning > div {
  display: grid;
  gap: 5px;
}
.language-model-warning b {
  font-size: 0.8125rem;
}
.language-model-warning p {
  margin: 0;
  font-size: 0.8125rem;
  line-height: 1.45;
  color: var(--tone-warn-fg);
}
.language-model-warning label {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 0.8125rem;
  font-weight: 700;
  line-height: 1.35;
  cursor: pointer;
}
.language-model-warning input {
  width: 16px;
  height: 16px;
  margin: 0;
  flex: 0 0 auto;
}
.language-studio-grid {
  display: grid;
  grid-template-columns: 270px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}
.language-editor-workspace {
  min-width: 0;
  display: grid;
  gap: 12px;
}
.language-loading {
  min-height: 260px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
  color: var(--muted);
  font-size: 0.8125rem;
}
.language-editor-hero {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  gap: 18px;
  align-items: center;
  padding: 15px 16px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
}
.language-editor-identity {
  display: flex;
  align-items: center;
  gap: 11px;
  min-width: 0;
}
.language-editor-identity > div {
  min-width: 0;
}
.language-editor-identity p {
  margin: 0;
  color: var(--accent-fg);
  font-size: 0.8125rem;
  font-weight: 850;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.language-editor-identity h2 {
  margin: 1px 0;
  font:
    600 22px/1.15 Georgia,
    "Times New Roman",
    serif;
  color: var(--text);
}
.language-editor-identity span {
  font-size: 0.8125rem;
  color: var(--muted);
}
.language-editor-metrics {
  display: flex;
  gap: 7px;
}
.language-editor-metrics span {
  min-width: 84px;
  display: grid;
  gap: 1px;
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--card);
  color: var(--muted);
  font-size: 0.8125rem;
  text-transform: uppercase;
  letter-spacing: 0.03em;
}
.language-editor-metrics b {
  font-size: 0.875rem;
  color: var(--text-2);
  letter-spacing: 0;
}
.language-editor-save {
  display: grid;
  justify-items: end;
  gap: 5px;
}
.unsaved-dot {
  font-size: 0.8125rem;
  color: var(--tone-warn-fg);
}
.language-identity-card {
  display: grid;
  grid-template-columns: minmax(180px, 0.9fr) minmax(250px, 1.1fr) minmax(220px, 0.85fr) auto;
  gap: 12px;
  align-items: start;
  padding: 13px 14px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
}
.language-field-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.language-meta-field {
  display: grid;
  gap: 7px;
}
.language-meta-field > span,
.language-source-card > span {
  font-size: 0.8125rem;
  font-weight: 750;
  color: var(--text-2);
}
.language-meta-field small,
.language-source-card small {
  font-size: 0.8125rem;
  line-height: 1.35;
  color: var(--muted);
}
.language-source-card {
  min-height: 73px;
  display: grid;
  align-content: start;
  gap: 5px;
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--card);
}
.language-source-card b {
  font-size: 0.8125rem;
  color: var(--text-2);
}
.language-remove-action {
  min-height: 40px;
  display: flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--card);
  padding: 0 10px;
  color: var(--tone-danger-fg);
  font-size: 0.8125rem;
  font-weight: 700;
  cursor: pointer;
}
.language-remove-action :deep(svg) {
  width: 14px;
  height: 14px;
}
.modern-language-dialog {
  width: min(980px, calc(100vw - 32px));
}
.language-install-form {
  display: grid;
}
.language-install-source {
  display: grid;
  grid-template-columns: 38px minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
  margin: 16px 20px 0;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--card);
}
.language-install-source-icon {
  font-size: 1.5625rem;
}
.language-install-source > div {
  display: grid;
  gap: 2px;
}
.language-install-source b {
  font-size: 0.8125rem;
  color: var(--text-2);
}
.language-install-source small {
  font-size: 0.8125rem;
  color: var(--muted);
}
.source-lock {
  display: flex;
  align-items: center;
  gap: 5px;
  color: var(--text-2);
  font-size: 0.8125rem;
  font-weight: 750;
}
.source-lock :deep(svg) {
  width: 13px;
  height: 13px;
}
.language-install-assurance {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  padding: 14px 20px;
}
.language-install-assurance > div {
  display: grid;
  grid-template-columns: 26px minmax(0, 1fr);
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--card);
}
.language-install-assurance :deep(svg) {
  width: 17px;
  height: 17px;
  color: var(--accent-fg);
}
.language-install-assurance span {
  display: grid;
  gap: 2px;
}
.language-install-assurance b {
  font-size: 0.8125rem;
  color: var(--text-2);
}
.language-install-assurance small {
  font-size: 0.8125rem;
  line-height: 1.4;
  color: var(--muted);
}
.language-confirm-card {
  max-width: 520px;
}
.language-confirm-card .actions {
  justify-content: flex-end;
  flex-wrap: wrap;
}
button:focus-visible,
input:focus-visible,
textarea:focus-visible,
select:focus-visible,
summary:focus-visible {
  outline: 3px solid color-mix(in srgb, var(--ui-accent, #3c8d62) 48%, var(--card));
  outline-offset: 2px;
}
@media (max-width: 1200px) {
  .language-studio-grid {
    grid-template-columns: 235px minmax(0, 1fr);
  }
  .language-identity-card {
    grid-template-columns: 1fr 1fr;
  }
  .language-source-card {
    grid-column: 1/-1;
  }
  .language-editor-hero {
    grid-template-columns: 1fr auto;
  }
  .language-editor-metrics {
    grid-row: 2;
    grid-column: 1/-1;
  }
  .language-editor-save {
    grid-column: 2;
    grid-row: 1;
  }
}
@media (max-width: 900px) {
  .translation-recovery-card {
    grid-template-columns: 38px minmax(0, 1fr);
  }
  .translation-recovery-actions {
    grid-column: 1/-1;
    justify-content: flex-start;
  }
  .language-studio-grid {
    grid-template-columns: 1fr;
  }
  .language-install-assurance {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 560px) {
  .language-editor-hero {
    grid-template-columns: 1fr;
  }
  .language-editor-save {
    grid-column: 1;
    grid-row: auto;
    justify-items: stretch;
  }
  .language-editor-metrics {
    grid-column: 1;
    grid-row: auto;
    overflow: auto;
  }
  .language-identity-card {
    grid-template-columns: 1fr;
  }
  .language-install-source {
    grid-template-columns: 34px 1fr;
  }
  .source-lock {
    grid-column: 1/-1;
  }
  .language-install-assurance {
    padding-inline: 14px;
  }
}
.native-confirm-backdrop {
  position: fixed;
  inset: 0;
  z-index: 10020;
  background: rgba(12, 18, 14, 0.42);
  display: grid;
  place-items: center;
  padding: 20px;
}
.workflow-overlay {
  position: fixed;
  inset: 0;
  z-index: 480;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.46);
  backdrop-filter: blur(4px);
}
@media (max-width: 780px) {
  .workflow-overlay {
    padding: 10px;
  }
}
</style>
