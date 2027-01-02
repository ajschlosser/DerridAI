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
import { computed, ref } from "vue";
import type { LanguageInfo } from "../../api/system";
import { useI18nStore } from "../../stores/i18n";
import { flagFor } from "../../domain/languageWorkspace";
import LanguageFlag from "../LanguageFlag.vue";
import AppIcon from "../AppIcon.vue";
import UiLoadingState from "../ui/UiLoadingState.vue";

const props = defineProps<{
  languages: LanguageInfo[];
  workspaceReady: boolean;
  loading: boolean;
  selectedCode: string;
}>();
const emit = defineEmits<{ select: [code: string] }>();
const i18n = useI18nStore();
const localeQuery = ref("");

const filteredLanguages = computed(() => {
  const needle = localeQuery.value.trim().toLocaleLowerCase(i18n.locale);
  if (!needle) return props.languages;
  return props.languages.filter(
    (item) =>
      item.code.toLowerCase().includes(needle) ||
      item.name.toLocaleLowerCase(i18n.locale).includes(needle),
  );
});
</script>

<template>
  <aside class="language-locale-rail" :aria-label="i18n.t('language.installed')">
    <div class="language-rail-head">
      <div>
        <p>{{ i18n.t("language.locale_library") }}</p>
        <h2>{{ i18n.t("language.installed") }}</h2>
      </div>
      <span v-if="workspaceReady">{{ languages.length }}</span>
    </div>
    <label class="language-search-field"
      ><span class="sr-only">{{ i18n.t("language.search_locales") }}</span
      ><AppIcon name="search" /><input
        v-model="localeQuery"
        type="search"
        :placeholder="i18n.t('language.search_locales')"
    /></label>
    <UiLoadingState
      v-if="!workspaceReady && loading"
      variant="skeleton"
      :label="i18n.t('ui.loading')"
    />
    <div v-if="workspaceReady" class="language-locale-list">
      <button
        v-for="item in filteredLanguages"
        :key="item.code"
        type="button"
        class="language-locale-card"
        :class="{ active: item.code === selectedCode }"
        :aria-current="item.code === selectedCode ? 'page' : undefined"
        @click="emit('select', item.code)"
      >
        <LanguageFlag
          :code="item.code"
          :symbol="flagFor(item.code, item.flag)"
          :label="item.name"
          size="large"
        />
        <span class="language-locale-copy"
          ><b>{{ item.name }}</b
          ><small>{{ item.code }}</small></span
        >
        <span v-if="!item.content_policy_ready" class="locale-kind policy-needed">{{
          i18n.t("language.content_policy_needed")
        }}</span>
        <span v-else-if="['en-US', 'fr-CA'].includes(item.code)" class="locale-kind">{{
          i18n.t("language.built_in")
        }}</span>
        <span v-else class="locale-kind custom">{{ i18n.t("language.custom") }}</span>
      </button>
      <p v-if="!filteredLanguages.length" class="language-empty-list">
        {{ i18n.t("language.no_locale_matches") }}
      </p>
    </div>
  </aside>
</template>

<style scoped>
.language-locale-rail {
  position: sticky;
  top: 116px;
  max-height: calc(100vh - 140px);
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr);
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
  box-shadow: 0 6px 22px rgba(15, 23, 42, 0.04);
}
.language-rail-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 10px;
}
.language-rail-head p {
  margin: 0;
  color: var(--accent-fg);
  font-size: 0.8125rem;
  font-weight: 850;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.language-rail-head h2 {
  margin: 2px 0 0;
  font-size: 1rem;
  color: var(--text);
}
.language-rail-head > span {
  min-width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border-radius: 9px;
  background: var(--soft);
  color: var(--text-2);
  font-size: 0.8125rem;
  font-weight: 800;
}
.language-search-field {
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
.language-search-field :deep(svg) {
  width: 15px;
  height: 15px;
  color: var(--muted);
}
.language-search-field input {
  width: 100%;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: 0.8125rem;
}
.language-locale-list {
  min-height: 0;
  overflow: auto;
  display: grid;
  align-content: start;
  gap: 5px;
  padding-inline-end: 2px;
}
.language-locale-card {
  width: 100%;
  min-height: 59px;
  display: grid;
  grid-template-columns: 38px minmax(0, 1fr) auto;
  gap: 8px;
  align-items: center;
  border: 1px solid transparent;
  border-radius: 11px;
  background: transparent;
  padding: 7px;
  text-align: start;
  color: var(--text-2);
  cursor: pointer;
}
.language-locale-card:hover {
  background: var(--card);
}
.language-locale-card.active {
  border-color: var(--line);
  background: var(--ui-accent-soft, #eef7f1);
  box-shadow: inset 3px 0 0 var(--ui-accent, #3c8d62);
}
.language-locale-copy {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.language-locale-copy b {
  font-size: 0.8125rem;
  /* The name wraps inside its column instead of clipping: a nowrap +
     ellipsis line loses the end of long locale names under narrow viewports
     and WCAG text spacing (1.4.10/1.4.12). */
}
.language-locale-copy small {
  font-size: 0.8125rem;
  color: var(--muted);
}
.locale-kind {
  padding: 4px 6px;
  border-radius: 999px;
  background: var(--soft);
  color: var(--muted);
  font-size: 0.8125rem;
  font-weight: 750;
  text-transform: uppercase;
  letter-spacing: 0.03em;
}
.locale-kind.custom {
  background: var(--tone-warn-bg);
  color: var(--tone-warn-fg);
}
.locale-kind.policy-needed {
  background: var(--tone-warn-bg);
  color: var(--tone-warn-fg);
}
.language-empty-list {
  padding: 24px 10px;
  text-align: center;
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
@media (max-width: 900px) {
  .language-locale-rail {
    position: static;
    max-height: none;
  }
  .language-locale-list {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    max-height: 260px;
  }
}
@media (max-width: 560px) {
  .language-locale-list {
    grid-template-columns: 1fr;
  }
}
</style>
