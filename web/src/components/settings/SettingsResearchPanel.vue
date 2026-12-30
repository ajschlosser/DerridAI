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
import type { ProviderProfile } from "../../api/system";
import type {
  LlmRunMode,
  RagDraftPatch,
  RagSettingsDraft,
  ResponseLanguage,
  ReviewPreset,
  ReviewSettingsDraft,
  SaveStatus,
} from "../../domain/settings";
import { useAuthStore } from "../../stores/auth";
import { useI18nStore } from "../../stores/i18n";
import UiButton from "../ui/UiButton.vue";
import UiField from "../ui/UiField.vue";
import SettingsSection from "./SettingsSection.vue";

const props = defineProps<{
  reviewDraft: ReviewSettingsDraft;
  ragDraft: RagSettingsDraft;
  profiles: ProviderProfile[];
  isAdmin: boolean;
  groupStatus: Record<string, SaveStatus>;
}>();
const emit = defineEmits<{
  "update-review-draft": [value: ReviewSettingsDraft];
  "update-rag-draft": [patch: RagDraftPatch];
  "save-rag": [];
  "save-review": [];
  navigate: [path: string, view?: string];
}>();

const auth = useAuthStore();
const i18n = useI18nStore();

function persistKind(kind: "browser" | "readonly" | "link" | "backend") {
  if (kind === "readonly") return i18n.t("settings.persist.readonly");
  if (kind === "link") return i18n.t("settings.persist.link");
  if (kind === "backend") return i18n.t("settings.persist.backend");
  return i18n.t("settings.persist.browser");
}
function statusLabel(status: SaveStatus) {
  if (status === "dirty") return i18n.t("settings.status.unsaved");
  if (status === "saving") return i18n.t("settings.status.saving");
  if (status === "success") return i18n.t("settings.status.saved_ok");
  if (status === "failed") return i18n.t("settings.status.save_failed");
  if (status === "readonly") return i18n.t("settings.status.readonly");
  return i18n.t("settings.status.saved");
}
function updateReview(patch: Partial<ReviewSettingsDraft>) {
  emit("update-review-draft", { ...props.reviewDraft, ...patch });
}
/** Retrieval-shaped edits (response language, auto-grade) travel as patches:
 * the route view merges them into the shared rag draft, whose numeric `k`
 * field keeps v-model.number semantics there. */
function updateRag(patch: RagDraftPatch) {
  emit("update-rag-draft", patch);
}
</script>

<template>
  <div class="settings-research">
    <div id="settings-section-research">
      <SettingsSection
        v-if="isAdmin"
        section-id="research"
        :title="i18n.t('settings.research_title')"
        :description="i18n.t('settings.research_help')"
        :persistence="persistKind('browser')"
        :status="groupStatus.rag"
        :status-label="statusLabel(groupStatus.rag)"
      >
        <UiField
          :label="i18n.t('settings.rag_response_language')"
          :hint="i18n.t('settings.rag_response_language_help')"
        >
          <select
            id="settings-field-rag-response-language"
            class="control"
            :value="ragDraft.response_language"
            @change="
              updateRag({
                response_language: ($event.target as HTMLSelectElement).value as ResponseLanguage,
              })
            "
          >
            <option value="auto">{{ i18n.t("settings.lang_auto") }}</option>
            <option value="en">{{ i18n.t("settings.lang_en") }}</option>
            <option value="fr">{{ i18n.t("settings.lang_fr") }}</option>
          </select>
        </UiField>
        <template #actions>
          <UiButton
            variant="primary"
            :label="i18n.t('settings.save_research')"
            @click="emit('save-rag')"
          />
          <UiButton
            icon="spark"
            :label="i18n.t('nav.rag')"
            @click="emit('navigate', '/rag', 'rag')"
          />
        </template>
      </SettingsSection>
      <SettingsSection
        v-else
        section-id="research"
        :title="i18n.t('settings.researcher_workspace')"
        :description="i18n.t('settings.researcher_workspace_help')"
        :persistence="persistKind('readonly')"
        status="readonly"
        :status-label="statusLabel('readonly')"
      >
        <div class="config-actions">
          <UiButton
            v-if="auth.can('page.dashboard')"
            icon="dashboard"
            :label="i18n.t('nav.home')"
            @click="emit('navigate', '/', 'home')"
          />
          <UiButton
            v-if="auth.can('page.annotations')"
            icon="record"
            :label="i18n.t('nav.annotations')"
            @click="emit('navigate', '/annotations', 'annotations')"
          />
          <UiButton
            v-if="auth.can('page.semantic_map')"
            icon="map"
            :label="i18n.t('nav.semantic_map')"
            @click="emit('navigate', '/semantic-map', 'semanticmap')"
          />
          <UiButton
            v-if="auth.can('page.research')"
            icon="spark"
            :label="i18n.t('nav.rag')"
            @click="emit('navigate', '/rag', 'rag')"
          />
        </div>
        <p
          v-if="
            !auth.can('page.dashboard') &&
            !auth.can('page.annotations') &&
            !auth.can('page.research')
          "
          class="note"
        >
          {{ i18n.t("permissions.no_workspace_shortcuts") }}
        </p>
      </SettingsSection>
    </div>

    <div v-if="isAdmin" id="settings-section-review">
      <SettingsSection
        section-id="review"
        :title="i18n.t('settings.review_title')"
        :description="i18n.t('settings.review_help')"
        :persistence="persistKind('browser')"
        :status="groupStatus.review"
        :status-label="statusLabel(groupStatus.review)"
      >
        <div class="config-grid">
          <div class="settings-group-label field-full">
            <h3>{{ i18n.t("settings.review_execution_title") }}</h3>
            <p>{{ i18n.t("settings.review_execution_help") }}</p>
          </div>
          <UiField
            :label="i18n.t('settings.default_provider')"
            :hint="i18n.t('settings.default_provider_help')"
          >
            <select
              id="settings-field-review-provider"
              class="control"
              :value="reviewDraft.default_provider_profile"
              @change="
                updateReview({
                  default_provider_profile: ($event.target as HTMLSelectElement).value,
                })
              "
            >
              <option v-if="!profiles.length" value="">
                {{ i18n.t("settings.not_configured") }}
              </option>
              <option v-for="profile in profiles" :key="profile.id" :value="profile.id">
                {{ profile.name || profile.id }} ·
                {{ profile.type === "ollama" ? "Ollama" : i18n.t("settings.openai_compatible") }}
              </option>
            </select>
          </UiField>
          <UiField :label="i18n.t('settings.review_preset')">
            <select
              id="settings-field-review-preset"
              class="control"
              :value="reviewDraft.default_review_preset"
              @change="
                updateReview({
                  default_review_preset: ($event.target as HTMLSelectElement).value as ReviewPreset,
                })
              "
            >
              <option value="text">{{ i18n.t("settings.preset_text") }}</option>
              <option value="attribution">{{ i18n.t("settings.preset_attribution") }}</option>
              <option value="semantic">{{ i18n.t("settings.preset_semantic") }}</option>
            </select>
          </UiField>
          <UiField :label="i18n.t('settings.run_mode')" :hint="i18n.t('settings.run_mode_help')">
            <select
              id="settings-field-review-mode"
              class="control"
              :value="reviewDraft.default_llm_run_mode"
              @change="
                updateReview({
                  default_llm_run_mode: ($event.target as HTMLSelectElement).value as LlmRunMode,
                })
              "
            >
              <option value="foreground">{{ i18n.t("settings.run_foreground") }}</option>
              <option value="background">{{ i18n.t("settings.run_background") }}</option>
            </select>
          </UiField>
          <div class="settings-group-label field-full">
            <h3>{{ i18n.t("settings.evaluation_defaults_title") }}</h3>
            <p>{{ i18n.t("settings.evaluation_defaults_help") }}</p>
          </div>
          <label class="check-item field-full"
            ><input
              id="settings-field-rag-auto-grade"
              type="checkbox"
              :checked="ragDraft.auto_grade"
              @change="updateRag({ auto_grade: ($event.target as HTMLInputElement).checked })"
            /><span
              >{{ i18n.t("settings.rag_auto_grade")
              }}<small>{{ i18n.t("settings.rag_auto_grade_help") }}</small></span
            ></label
          >
        </div>
        <template #actions>
          <UiButton
            variant="primary"
            icon="check"
            :label="i18n.t('settings.save_review')"
            @click="emit('save-review')"
          />
        </template>
      </SettingsSection>
    </div>
  </div>
</template>

<style scoped>
.settings-research {
  display: grid;
  gap: 18px;
}
.field-full {
  grid-column: 1/-1;
}
.settings-group-label {
  display: grid;
  gap: 4px;
  padding-top: 8px;
}
.settings-group-label:not(:first-child) {
  margin-top: 8px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
}
.settings-group-label h3,
.settings-group-label p {
  margin: 0;
}
.settings-group-label h3 {
  font-size: 0.9375rem;
}
.settings-group-label p {
  max-width: 68ch;
  color: var(--muted);
  font-size: 0.8125rem;
  line-height: 1.5;
}
@media (max-width: 640px) {
  .config-grid {
    grid-template-columns: 1fr;
  }
}
@media (prefers-reduced-motion: reduce) {
  * {
    transition: none !important;
  }
}
</style>
