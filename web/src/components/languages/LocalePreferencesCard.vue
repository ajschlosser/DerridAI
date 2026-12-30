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
import { computed } from "vue";
import { useI18nStore } from "../../stores/i18n";

const emit = defineEmits<{ installBrowserLanguage: [code: string] }>();
const i18n = useI18nStore();

const timeZoneOptions = computed(() => i18n.timeZones);
const currentTimePreview = computed(() => {
  try {
    return new Intl.DateTimeFormat(i18n.locale || undefined, {
      dateStyle: "full",
      timeStyle: "long",
      timeZone: i18n.timeZone,
    }).format(new Date());
  } catch {
    return i18n.timeZone;
  }
});
const browserLocaleInstalled = computed(() =>
  Boolean(i18n.browserLocale && !i18n.missingBrowserLocale),
);
</script>

<template>
  <section class="locale-preferences-card" aria-labelledby="locale-preferences-title">
    <div class="locale-preferences-heading">
      <div>
        <p class="section-label">{{ i18n.t("language.workspace_kicker") }}</p>
        <h2 id="locale-preferences-title">{{ i18n.t("locale.preferences_title") }}</h2>
        <p>{{ i18n.t("locale.preferences_help") }}</p>
      </div>
      <div class="locale-time-preview">
        <span>{{ i18n.t("locale.current_time") }}</span>
        <strong>{{ currentTimePreview }}</strong>
      </div>
    </div>

    <div class="locale-preferences-grid">
      <label class="locale-preference-field">
        <span>{{ i18n.t("settings.interface_language") }}</span>
        <select
          class="control"
          :value="i18n.locale"
          @change="i18n.setLocale(($event.target as HTMLSelectElement).value)"
        >
          <option v-for="item in i18n.languages" :key="item.code" :value="item.code">
            {{ item.name }} · {{ item.code }}
          </option>
        </select>
        <small v-if="i18n.browserLocale && browserLocaleInstalled">
          {{ i18n.tf("locale.browser_language_available", { locale: i18n.browserLocale }) }}
        </small>
        <small v-else-if="i18n.missingBrowserLocale" class="locale-browser-missing">
          {{ i18n.tf("locale.browser_language_missing", { locale: i18n.missingBrowserLocale }) }}
          <button
            type="button"
            class="btn tiny"
            @click="emit('installBrowserLanguage', i18n.missingBrowserLocale)"
          >
            {{ i18n.t("locale.install_browser_language") }}
          </button>
        </small>
      </label>

      <label class="locale-preference-field">
        <span>{{ i18n.t("locale.time_zone") }}</span>
        <select
          class="control"
          :value="i18n.timeZonePreference"
          @change="i18n.setTimeZone(($event.target as HTMLSelectElement).value)"
        >
          <option value="auto">
            {{ i18n.tf("locale.time_zone_auto", { zone: i18n.browserTimeZone }) }}
          </option>
          <option v-for="zone in timeZoneOptions" :key="zone" :value="zone">{{ zone }}</option>
        </select>
        <small>{{ i18n.t("locale.time_zone_help") }}</small>
      </label>
    </div>
  </section>
</template>

<style scoped>
.locale-preferences-card {
  display: grid;
  gap: 16px;
  margin-bottom: 16px;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--card);
}
.locale-preferences-heading {
  display: flex;
  align-items: start;
  justify-content: space-between;
  gap: 16px;
}
.locale-preferences-heading :is(h2, p) {
  margin: 0;
}
.locale-preferences-heading > div:first-child {
  display: grid;
  gap: 4px;
}
.locale-time-preview {
  display: grid;
  gap: 2px;
  text-align: end;
  font-variant-numeric: tabular-nums;
}
.locale-time-preview span,
.locale-preference-field small {
  color: var(--muted);
  font-size: 0.8125rem;
}
.locale-preferences-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.locale-preference-field {
  display: grid;
  align-content: start;
  gap: 5px;
}
.locale-browser-missing {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  color: var(--tone-warn-fg);
}
button:focus-visible,
input:focus-visible,
textarea:focus-visible,
select:focus-visible,
summary:focus-visible {
  outline: 3px solid color-mix(in srgb, var(--ui-accent, #3c8d62) 48%, var(--card));
  outline-offset: 2px;
}
@media (max-width: 720px) {
  .locale-preferences-heading {
    display: grid;
  }
  .locale-time-preview {
    text-align: start;
  }
  .locale-preferences-grid {
    grid-template-columns: 1fr;
  }
}
</style>
