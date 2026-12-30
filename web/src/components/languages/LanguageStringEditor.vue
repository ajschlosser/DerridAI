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
import type {
  DictionaryStatusFilter,
  LanguageEditorRow,
} from "../../composables/useLanguageDictionary";
import { useI18nStore } from "../../stores/i18n";
import AppIcon from "../AppIcon.vue";
import UiTooltip from "../ui/UiTooltip.vue";

defineProps<{
  rows: LanguageEditorRow[];
  totalCount: number;
  categories: Array<{ id: string; count: number }>;
  stats: {
    total: number;
    missing: number;
    matchesEnglish: number;
    localized: number;
    coverage: number;
  };
  isCanonical: boolean;
  trackedFallbackCount: number;
  trackedFallbackFailures: Array<{ key?: string; reason?: string }>;
  localeCode: string;
}>();
const emit = defineEmits<{
  reviewFallbacks: [];
  clearFilters: [];
  updateValue: [key: string, value: string];
  removeEntry: [key: string];
  addEntry: [];
  exportDictionary: [];
  importSelected: [file: File];
}>();
const keyQuery = defineModel<string>("keyQuery", { required: true });
const activeCategory = defineModel<string>("activeCategory", { required: true });
const statusFilter = defineModel<DictionaryStatusFilter>("statusFilter", { required: true });
const newKey = defineModel<string>("newKey", { required: true });
const newValue = defineModel<string>("newValue", { required: true });
const i18n = useI18nStore();
const importInput = ref<HTMLInputElement | null>(null);

function openImport() {
  importInput.value?.click();
}
function onImportChange(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (file) emit("importSelected", file);
}
</script>

<template>
  <section
    v-if="!isCanonical && trackedFallbackCount"
    class="language-fallback-report"
    role="status"
  >
    <div class="language-fallback-report-main">
      <AppIcon name="warning" />
      <div>
        <b>{{
          i18n.tf("language.tracked_fallbacks_title", {
            count: trackedFallbackCount.toLocaleString(i18n.locale),
          })
        }}</b
        ><span>{{ i18n.t("language.tracked_fallbacks_help") }}</span>
      </div>
    </div>
    <div class="language-fallback-report-actions">
      <button type="button" class="btn small" @click="emit('reviewFallbacks')">
        {{ i18n.t("language.review_fallbacks") }}
      </button>
      <details v-if="trackedFallbackFailures.length">
        <summary>{{ i18n.t("language.failure_details") }}</summary>
        <ul>
          <li v-for="item in trackedFallbackFailures" :key="String(item.key)">
            <code>{{ item.key }}</code
            ><span>{{ item.reason }}</span>
          </li>
        </ul>
      </details>
    </div>
  </section>

  <section class="language-translation-toolbar">
    <label class="language-key-search"
      ><span class="sr-only">{{ i18n.t("language.search_strings") }}</span
      ><AppIcon name="search" /><input
        v-model="keyQuery"
        type="search"
        :placeholder="i18n.t('language.search_strings')"
    /></label>
    <label class="language-category-select"
      ><span class="sr-only">{{ i18n.t("language.category") }}</span
      ><select v-model="activeCategory" class="control">
        <option v-for="category in categories" :key="category.id" :value="category.id">
          {{ category.id === "all" ? i18n.t("language.all_categories") : category.id }}
          · {{ category.count }}
        </option>
      </select></label
    >
    <div class="language-transfer-actions">
      <button type="button" class="btn small" @click="emit('exportDictionary')">
        {{ i18n.t("language.export_dictionary") }}
      </button>
      <button type="button" class="btn small" @click="openImport">
        {{ i18n.t("language.import_dictionary") }}
      </button>
      <label class="sr-only" for="language-dictionary-import">
        {{ i18n.t("language.import_dictionary") }}
      </label>
      <input
        id="language-dictionary-import"
        ref="importInput"
        class="sr-only"
        type="file"
        accept="application/json,.json"
        @change="onImportChange"
      />
    </div>
    <div class="language-filter-tabs" :aria-label="i18n.t('language.translation_filters')">
      <button type="button" :aria-pressed="statusFilter === 'all'" @click="statusFilter = 'all'">
        {{ i18n.t("ui.all") }} <span>{{ totalCount }}</span>
      </button>
      <button
        type="button"
        :aria-pressed="statusFilter === 'localized'"
        @click="statusFilter = 'localized'"
      >
        {{ isCanonical ? i18n.t("language.filled") : i18n.t("language.localized") }}
        <span>{{ stats.localized }}</span>
      </button>
      <button
        v-if="!isCanonical && trackedFallbackCount"
        type="button"
        :aria-pressed="statusFilter === 'review'"
        @click="statusFilter = 'review'"
      >
        {{ i18n.t("language.needs_review") }}
        <span>{{ trackedFallbackCount }}</span>
      </button>
      <button
        v-if="!isCanonical"
        type="button"
        :aria-pressed="statusFilter === 'english'"
        @click="statusFilter = 'english'"
      >
        {{ i18n.t("language.matches_english") }}
        <span>{{ stats.matchesEnglish }}</span>
      </button>
      <button
        type="button"
        :aria-pressed="statusFilter === 'missing'"
        @click="statusFilter = 'missing'"
      >
        {{ i18n.t("language.missing") }} <span>{{ stats.missing }}</span>
      </button>
    </div>
  </section>

  <section class="language-string-editor" :aria-label="i18n.t('language.translation_editor')">
    <div class="language-string-head" :class="{ canonical: isCanonical }">
      <span>{{ i18n.t("language.key_context") }}</span
      ><span v-if="!isCanonical">{{ i18n.t("language.english_source") }}</span
      ><span>{{
        isCanonical ? i18n.t("language.english_value") : i18n.t("language.translation")
      }}</span>
    </div>
    <article
      v-for="row in rows"
      :key="row.key"
      class="language-string-row"
      :class="{
        canonical: isCanonical,
        fallback: row.fallback,
        missing: !row.value.trim(),
      }"
    >
      <div class="language-key-cell">
        <code>{{ row.key }}</code
        ><small>{{ row.description }}</small>
      </div>
      <div v-if="!isCanonical" class="language-source-cell" :lang="'en-US'">
        <span class="mobile-column-label">{{ i18n.t("language.english_source") }}</span
        >{{ row.source }}
      </div>
      <label class="language-target-cell"
        ><span class="sr-only">{{ `${i18n.t("language.translation")}: ${row.key}` }}</span
        ><textarea
          class="control"
          rows="2"
          :lang="localeCode"
          :dir="i18n.directionForLocale(localeCode)"
          :value="row.value"
          @input="emit('updateValue', row.key, ($event.target as HTMLTextAreaElement).value)"
        ></textarea
        ><small v-if="row.fallback">{{ i18n.t("language.english_fallback_note") }}</small></label
      >
      <UiTooltip
        v-if="isCanonical"
        :text="i18n.t('language.remove_key')"
        trigger-mode="content"
        :content-focusable="false"
        placement="bottom"
      >
        <button
          class="language-row-remove"
          type="button"
          :aria-label="`${i18n.t('language.remove_key')}: ${row.key}`"
          @click="emit('removeEntry', row.key)"
        >
          ×
        </button>
      </UiTooltip>
    </article>
    <div v-if="!rows.length" class="language-no-results">
      <AppIcon name="search" /><b>{{ i18n.t("language.no_string_matches") }}</b
      ><button type="button" class="btn small" @click="emit('clearFilters')">
        {{ i18n.t("research.clear_filters") }}
      </button>
    </div>
  </section>

  <details v-if="isCanonical" class="language-advanced-key">
    <summary>{{ i18n.t("language.add_source_key") }}</summary>
    <form @submit.prevent="emit('addEntry')">
      <label
        ><span>{{ i18n.t("language.dictionary_key") }}</span
        ><input v-model="newKey" class="control" placeholder="ui.new_key" /></label
      ><label
        ><span>{{ i18n.t("language.english_value") }}</span
        ><input v-model="newValue" class="control" /></label
      ><button class="btn" :disabled="!newKey.trim()">
        {{ i18n.t("language.add_key") }}
      </button>
    </form>
    <p>
      {{ i18n.t("language.add_source_key_help") }}
    </p>
  </details>
</template>

<style scoped>
.language-fallback-report {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
  align-items: start;
  padding: 12px 14px;
  border: 1px solid var(--tone-warn-edge);
  border-radius: 12px;
  background: var(--tone-warn-bg);
}
.language-fallback-report-main {
  display: grid;
  grid-template-columns: 22px minmax(0, 1fr);
  gap: 8px;
  align-items: start;
}
.language-fallback-report-main :deep(svg) {
  width: 17px;
  height: 17px;
  margin-top: 1px;
  color: var(--tone-warn-fg);
}
.language-fallback-report-main > div {
  display: grid;
  gap: 3px;
}
.language-fallback-report-main b {
  font-size: 0.8125rem;
  color: var(--tone-warn-fg);
}
.language-fallback-report-main span {
  font-size: 0.8125rem;
  line-height: 1.45;
  color: var(--tone-warn-fg);
}
.language-fallback-report-actions {
  display: flex;
  align-items: flex-start;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}
.language-fallback-report details {
  min-width: 180px;
}
.language-fallback-report summary {
  min-height: 34px;
  display: flex;
  align-items: center;
  color: var(--tone-warn-fg);
  font-size: 0.8125rem;
  font-weight: 750;
  cursor: pointer;
}
.language-fallback-report ul {
  max-height: 220px;
  margin: 4px 0 0;
  padding: 7px 9px;
  overflow: auto;
  border: 1px solid var(--tone-warn-edge);
  border-radius: 8px;
  background: var(--card);
  list-style: none;
}
.language-fallback-report li {
  display: grid;
  gap: 2px;
  padding: 5px 0;
  border-top: 1px solid var(--line);
}
.language-fallback-report li:first-child {
  border-top: 0;
}
.language-fallback-report code {
  font-size: 0.8125rem;
  color: var(--text-2);
  overflow-wrap: anywhere;
}
.language-fallback-report li span {
  font-size: 0.8125rem;
  color: var(--tone-warn-fg);
}
.language-translation-toolbar {
  position: sticky;
  top: 115px;
  z-index: 12;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 11px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: color-mix(in srgb, var(--card) 96%, transparent);
  backdrop-filter: blur(12px);
  box-shadow: 0 5px 18px rgba(15, 23, 42, 0.05);
}
.language-key-search {
  flex: 1;
  max-width: 520px;
  min-height: 40px;
  display: grid;
  grid-template-columns: 18px minmax(0, 1fr);
  align-items: center;
  gap: 7px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--card);
  padding: 0 10px;
}
.language-key-search :deep(svg) {
  width: 15px;
  height: 15px;
  color: var(--muted);
}
.language-key-search input {
  width: 100%;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: 0.8125rem;
}
.language-category-select {
  min-width: 170px;
}
.language-category-select select {
  width: 100%;
  min-height: 40px;
}
.language-transfer-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.language-filter-tabs {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
}
.language-filter-tabs button {
  min-height: 34px;
  display: flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--card);
  padding: 0 9px;
  color: var(--text-2);
  font-size: 0.8125rem;
  cursor: pointer;
}
.language-filter-tabs button[aria-pressed="true"] {
  border-color: var(--line);
  background: var(--ui-accent-soft, #eef7f1);
  color: var(--tone-ok-fg);
}
.language-filter-tabs button span {
  padding: 2px 5px;
  border-radius: 999px;
  background: var(--soft);
  font-size: 0.8125rem;
}
.language-string-editor {
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
}
.language-string-head,
.language-string-row {
  display: grid;
  grid-template-columns: minmax(160px, 0.72fr) minmax(220px, 1fr) minmax(280px, 1.3fr);
  gap: 0;
}
.language-string-head.canonical,
.language-string-row.canonical {
  grid-template-columns: minmax(190px, 0.7fr) minmax(320px, 1.5fr) 40px;
}
.language-string-head {
  position: static;
  z-index: auto;
  border-bottom: 1px solid var(--line);
  background: var(--card);
}
.language-string-head span {
  padding: 9px 11px;
  color: var(--muted);
  font-size: 0.8125rem;
  font-weight: 800;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}
.language-string-row {
  border-bottom: 1px solid var(--line);
}
.language-string-row:last-of-type {
  border-bottom: 0;
}
.language-string-row.fallback {
  background: var(--card);
}
.language-string-row.missing {
  background: var(--card);
}
.language-key-cell,
.language-source-cell,
.language-target-cell {
  min-width: 0;
  padding: 10px 11px;
  border-inline-end: 1px solid var(--line);
}
.language-key-cell {
  display: grid;
  align-content: start;
  gap: 5px;
}
.language-key-cell code {
  font-size: 0.8125rem;
  color: var(--text-2);
  overflow-wrap: anywhere;
}
.language-key-cell small {
  font-size: 0.8125rem;
  line-height: 1.35;
  color: var(--muted);
}
.language-source-cell {
  font-size: 0.8125rem;
  line-height: 1.5;
  color: var(--text-2);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.mobile-column-label {
  display: none;
}
.language-target-cell {
  display: grid;
  gap: 4px;
}
.language-target-cell textarea {
  width: 100%;
  min-height: 48px;
  resize: vertical;
  font-size: 0.8125rem;
  line-height: 1.45;
}
.language-target-cell small {
  color: var(--tone-warn-fg);
  font-size: 0.8125rem;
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
.language-no-results {
  display: grid;
  justify-items: center;
  gap: 7px;
  padding: 38px;
  color: var(--muted);
  font-size: 0.8125rem;
}
.language-no-results :deep(svg) {
  width: 22px;
  height: 22px;
}
.language-advanced-key {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--card);
}
.language-advanced-key summary {
  cursor: pointer;
  font-size: 0.8125rem;
  font-weight: 750;
  color: var(--text-2);
}
.language-advanced-key form {
  display: grid;
  grid-template-columns: minmax(170px, 0.7fr) minmax(240px, 1.3fr) auto;
  gap: 9px;
  align-items: end;
  margin-top: 11px;
}
.language-advanced-key label {
  display: grid;
  gap: 5px;
  font-size: 0.8125rem;
  font-weight: 700;
  color: var(--text-2);
}
.language-advanced-key p {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 0.8125rem;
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
  .language-string-head,
  .language-string-row {
    grid-template-columns: minmax(145px, 0.6fr) minmax(190px, 0.9fr) minmax(250px, 1.2fr);
  }
}
@media (max-width: 900px) {
  .language-fallback-report {
    grid-template-columns: 1fr;
  }
  .language-fallback-report-actions {
    justify-content: flex-start;
  }
  .language-translation-toolbar {
    top: 112px;
    align-items: stretch;
    flex-direction: column;
  }
  .language-key-search {
    max-width: none;
  }
  .language-string-head {
    display: none;
  }
  .language-string-row,
  .language-string-row.canonical {
    grid-template-columns: 1fr;
  }
  .language-key-cell,
  .language-source-cell,
  .language-target-cell {
    border-inline-end: 0;
    border-bottom: 1px solid var(--line);
  }
  .mobile-column-label {
    display: block !important;
    margin-bottom: 5px;
    color: var(--muted);
    font-size: 0.8125rem;
    font-weight: 800;
    text-transform: uppercase;
  }
  .language-row-remove {
    justify-self: end;
    margin: 0 10px 9px;
  }
  .language-advanced-key form {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 560px) {
  .language-filter-tabs {
    display: grid;
    grid-template-columns: 1fr 1fr;
  }
  .language-filter-tabs button {
    justify-content: center;
  }
}
</style>
