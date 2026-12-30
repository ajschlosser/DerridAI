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
import { ref } from "vue";
import type { ProviderProfile } from "../../api/system";
import { useI18nStore } from "../../stores/i18n";
import AppIcon from "../AppIcon.vue";
import CountryFlagPicker from "./CountryFlagPicker.vue";
import ProviderProfileSelect from "../ProviderProfileSelect.vue";
import UiTooltip from "../ui/UiTooltip.vue";

const code = defineModel<string>("code", { required: true });
const name = defineModel<string>("name", { required: true });
const selectedProviderId = defineModel<string>("selectedProviderId", { required: true });
const translationRiskAcknowledged = defineModel<boolean>("translationRiskAcknowledged", {
  required: true,
});

defineProps<{
  /** The chosen flag emoji; changes arrive through `flagSelected` so the owner can mark the field touched. */
  flag: string;
  /** The job being resumed, or "" for a fresh install. */
  resumeJobId: string;
  installPartialCount: number;
  /** How many strings the canonical English set contributes. */
  sourceKeyCount: number;
  providerProfiles: ProviderProfile[];
  defaultProviderProfileId: string;
  /** Truthy when the selected model carries a translation risk. */
  modelTranslationRisk: boolean;
  modelTranslationRiskMessage: string;
  installing: boolean;
  installCodeExists: boolean;
  providerSelected: boolean;
}>();
const emit = defineEmits<{
  requestClose: [];
  submit: [];
  manageProviders: [];
  flagSelected: [value: string];
}>();
const i18n = useI18nStore();
const codeInput = ref<HTMLInputElement | null>(null);
const dialogRoot = ref<HTMLElement | null>(null);

/** The view focuses the code input when the dialog opens. */
function focusCodeInput() {
  codeInput.value?.focus();
}
defineExpose({ focusCodeInput });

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
</script>

<template>
  <div
    class="workflow-overlay language-modal-overlay"
    role="presentation"
    @mousedown.self="emit('requestClose')"
    @keydown.esc.stop.prevent="emit('requestClose')"
    @keydown="trapFocus($event, dialogRoot)"
  >
    <section
      ref="dialogRoot"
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
            @click="emit('requestClose')"
          >
            ×
          </button>
        </UiTooltip>
      </header>
      <form class="workflow-form language-install-form" @submit.prevent="emit('submit')">
        <section class="language-install-source">
          <span class="language-install-source-icon">🇺🇸</span>
          <div>
            <b>{{ i18n.t("language.english_source_set") }}</b
            ><small>{{
              i18n.tf("language.source_key_count", {
                count: sourceKeyCount.toLocaleString(i18n.locale),
              })
            }}</small>
          </div>
          <span class="source-lock"><AppIcon name="lock" />{{ i18n.t("language.canonical") }}</span>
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
                ref="codeInput"
                v-model="code"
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
                v-model="name"
                class="control"
                autocomplete="off"
                placeholder="Deutsch (Deutschland)" /></label
            ><CountryFlagPicker
              :model-value="flag"
              :locale-code="code"
              :label="i18n.t('language.locale_icon')"
              :help="i18n.t('language.flag_library_help')"
              @update:model-value="emit('flagSelected', $event)"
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
              :default-profile-id="defaultProviderProfileId"
              :label="i18n.t('language.provider_profile')"
              :help="i18n.t('language.provider_profile_help')"
              :empty-title="i18n.t('language.no_provider_profiles')"
              :empty-help="i18n.t('language.no_provider_profiles_help')"
              :manage-label="i18n.t('language.manage_providers')"
              :model-not-set-label="i18n.t('language.model_not_set')"
              :default-label="i18n.t('ui.default')"
              :concurrent-label="i18n.t('language.concurrent_requests')"
              :context-label="i18n.t('providers.context_tokens')"
              @manage="emit('manageProviders')"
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
          <button type="button" class="btn" @click="emit('requestClose')">
            {{ i18n.t("ui.cancel") }}</button
          ><button
            class="btn primary"
            :disabled="
              installing ||
              !code.trim() ||
              !providerSelected ||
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
</template>

<style scoped>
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
.language-field-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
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
button:focus-visible,
input:focus-visible,
textarea:focus-visible,
select:focus-visible,
summary:focus-visible {
  outline: 3px solid color-mix(in srgb, var(--ui-accent, #3c8d62) 48%, var(--card));
  outline-offset: 2px;
}
@media (max-width: 900px) {
  .language-install-assurance {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 560px) {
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
@media (max-width: 780px) {
  .workflow-overlay {
    padding: 10px;
  }
}
</style>
