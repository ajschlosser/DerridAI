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
import type { LanguageContentPolicy, ProviderProfile } from "../../api/system";
import { useI18nStore } from "../../stores/i18n";
import ProviderProfileSelect from "../ProviderProfileSelect.vue";
import UiLoadingState from "../ui/UiLoadingState.vue";

defineProps<{
  policyLoading: boolean;
  policyError: string;
  contentPolicy: LanguageContentPolicy | null;
  policyReady: boolean;
  policyBusy: boolean;
  savingPolicy: boolean;
  providerProfiles: ProviderProfile[];
  defaultProviderProfileId: string;
  providerSelected: boolean;
}>();
const emit = defineEmits<{
  retry: [];
  addTerm: [];
  removeTerm: [term: string];
  save: [];
  generate: [];
  manageProviders: [];
}>();
const newPolicyTerm = defineModel<string>("newPolicyTerm", { required: true });
const selectedProviderId = defineModel<string>("selectedProviderId", { required: true });
const i18n = useI18nStore();
</script>

<template>
  <section class="language-policy-card" :aria-label="i18n.t('language.content_policy_title')">
    <div class="language-policy-copy">
      <p>{{ i18n.t("language.content_policy") }}</p>
      <UiLoadingState
        v-if="policyLoading"
        variant="inline"
        :label="i18n.t(contentPolicy ? 'loading.updating' : 'ui.loading')"
      />
      <div v-if="policyError" role="alert">
        <p>{{ policyError }}</p>
        <p v-if="contentPolicy">{{ i18n.t("loading.stale") }}</p>
        <button type="button" class="btn" @click="emit('retry')">
          {{ i18n.t("ui.retry") }}
        </button>
      </div>
      <b v-if="contentPolicy">{{
        policyReady
          ? i18n.t("language.content_policy_ready")
          : i18n.t("language.content_policy_missing")
      }}</b>
      <span v-if="contentPolicy">{{
        policyReady
          ? i18n.tf("language.content_policy_count", {
              count: (contentPolicy?.blocked_terms?.length || 0).toLocaleString(i18n.locale),
            })
          : i18n.t("language.content_policy_missing_help")
      }}</span>
      <span v-if="policyReady && contentPolicy?.generation_report" class="language-policy-report">{{
        i18n.tf("language.content_policy_report", {
          attempts: contentPolicy.generation_report.attempts,
          removed: contentPolicy.generation_report.removed_as_wrong_language,
        })
      }}</span>
      <span
        v-if="policyReady && contentPolicy?.generation_report?.short_categories?.length"
        class="language-policy-gap"
        role="status"
        >{{
          i18n.tf("language.content_policy_short", {
            categories: contentPolicy.generation_report.short_categories
              .map((id) => i18n.t(`language.policy_category.${id}`, id.replaceAll("_", " ")))
              .join(", "),
          })
        }}</span
      >
      <small>{{ i18n.t("language.content_policy_help") }}</small>
      <details v-if="policyReady" class="language-policy-terms">
        <summary>
          {{ i18n.t("language.content_policy_show_terms") }}
        </summary>
        <span>{{ i18n.t("language.content_policy_blocked") }}</span>
        <ul tabindex="0" :aria-label="i18n.t('language.content_policy_blocked')">
          <li v-for="term in contentPolicy?.blocked_terms || []" :key="term">
            <code>{{ term }}</code>
            <button
              type="button"
              class="language-row-remove"
              :aria-label="`${i18n.t('language.content_policy_remove')}: ${term}`"
              @click="emit('removeTerm', term)"
            >
              ×
            </button>
          </li>
        </ul>
        <form class="language-policy-add" @submit.prevent="emit('addTerm')">
          <label
            ><span class="sr-only">{{ i18n.t("language.content_policy_term") }}</span
            ><input
              v-model="newPolicyTerm"
              class="control"
              :placeholder="i18n.t('language.content_policy_add_placeholder')"
          /></label>
          <button class="btn small" type="submit" :disabled="!newPolicyTerm.trim()">
            {{ i18n.t("language.content_policy_add") }}
          </button>
          <button class="btn small" type="button" :disabled="savingPolicy" @click="emit('save')">
            {{ savingPolicy ? i18n.t("ui.saving") : i18n.t("language.content_policy_save") }}
          </button>
        </form>
        <small v-if="contentPolicy?.contextual_terms?.length" class="language-policy-contextual"
          >{{ i18n.t("language.content_policy_contextual") }} ·
          {{ i18n.t("language.content_policy_contextual_help") }}</small
        >
      </details>
    </div>
    <div class="language-policy-actions">
      <ProviderProfileSelect
        v-model="selectedProviderId"
        :profiles="providerProfiles"
        :default-profile-id="defaultProviderProfileId"
        :label="i18n.t('language.provider_profile')"
        :help="i18n.t('language.content_policy_generate_help')"
        :empty-title="i18n.t('language.no_provider_profiles')"
        :empty-help="i18n.t('language.no_provider_profiles_help')"
        :manage-label="i18n.t('language.manage_providers')"
        :model-not-set-label="i18n.t('language.model_not_set')"
        :default-label="i18n.t('ui.default')"
        :concurrent-label="i18n.t('language.concurrent_requests')"
        :context-label="i18n.t('providers.context_tokens')"
        @manage="emit('manageProviders')"
      />
      <button
        type="button"
        class="btn primary"
        :disabled="policyLoading || Boolean(policyError) || policyBusy || !providerSelected"
        @click="emit('generate')"
      >
        {{
          policyBusy
            ? i18n.t("language.content_policy_generating")
            : policyReady
              ? i18n.t("language.content_policy_regenerate")
              : i18n.t("language.content_policy_generate")
        }}
      </button>
    </div>
  </section>
</template>

<style scoped>
.language-policy-card {
  display: grid;
  grid-template-columns: minmax(0, 1.1fr) minmax(280px, 0.9fr);
  gap: 14px;
  align-items: start;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
}
.language-policy-copy {
  display: grid;
  gap: 4px;
}
.language-policy-copy p {
  margin: 0;
  color: var(--accent-fg);
  font-size: 0.8125rem;
  font-weight: 850;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.language-policy-copy b {
  font-size: 0.9375rem;
  color: var(--text);
}
.language-policy-copy span,
.language-policy-copy small {
  font-size: 0.8125rem;
  line-height: 1.45;
  color: var(--muted);
}
.language-policy-actions {
  display: grid;
  gap: 10px;
}
.language-policy-terms {
  display: grid;
  gap: 8px;
  margin-top: 6px;
}
.language-policy-terms > span {
  font-size: 0.8125rem;
  font-weight: 750;
  color: var(--text-2);
}
.language-policy-terms ul {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 11rem;
  overflow: auto;
}
.language-policy-terms li {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 4px 6px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--card);
}
.language-policy-terms code {
  font-size: 0.8125rem;
  color: var(--text-2);
}
.language-policy-terms > summary {
  cursor: pointer;
  color: var(--text-2);
  font-size: 0.8125rem;
  font-weight: 750;
}
.language-policy-add {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.language-policy-add label {
  flex: 1;
  min-width: 180px;
}
.language-policy-gap {
  color: var(--tone-warn-fg) !important;
  font-weight: 650;
}
.language-policy-contextual {
  margin: 0;
  font-size: 0.8125rem;
  color: var(--tone-warn-fg);
}
.language-row-remove {
  align-self: start;
  justify-self: center;
  min-width: 28px;
  min-height: 28px;
  margin-top: 9px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--card);
  color: var(--tone-danger-fg);
  font-size: 1.0625rem;
  cursor: pointer;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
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
  .language-policy-card {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 900px) {
  .language-row-remove {
    justify-self: end;
    margin: 0 10px 9px;
  }
}
</style>
