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
import type {
  AppearanceSettingsDraft,
  ColorScheme,
  ContrastPref,
  SaveStatus,
} from "../../domain/settings";
import { useI18nStore } from "../../stores/i18n";
import LanguageFlag from "../LanguageFlag.vue";
import UiButton from "../ui/UiButton.vue";
import UiField from "../ui/UiField.vue";
import SettingsSection from "./SettingsSection.vue";

const props = defineProps<{
  appearanceDraft: AppearanceSettingsDraft;
  notificationsOn: boolean;
  canAppearance: boolean;
  isAdmin: boolean;
  groupStatus: Record<string, SaveStatus>;
}>();
const emit = defineEmits<{
  "update-appearance-draft": [value: AppearanceSettingsDraft];
  "set-locale": [code: string];
  "set-notifications": [value: boolean];
  "request-notifications": [];
  "save-appearance": [];
  "reset-appearance": [];
  navigate: [path: string, view?: string];
}>();

const i18n = useI18nStore();
const localeInfo = computed(() => i18n.languages.find((item) => item.code === i18n.locale));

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
function updateAppearance(patch: Partial<AppearanceSettingsDraft>) {
  emit("update-appearance-draft", { ...props.appearanceDraft, ...patch });
}
</script>

<template>
  <div class="settings-preferences">
    <div id="settings-section-workspace">
      <SettingsSection
        section-id="workspace"
        :title="i18n.t('settings.appearance')"
        :description="i18n.t('settings.appearance_help')"
        :persistence="persistKind('browser')"
        :status="groupStatus.appearance"
        :status-label="statusLabel(groupStatus.appearance)"
      >
        <fieldset v-if="canAppearance" class="theme-choice-grid" :disabled="!canAppearance">
          <legend>{{ i18n.t("settings.color_theme") }}</legend>
          <label
            v-for="theme in ['green', 'blue', 'slate'] as const"
            :key="theme"
            class="theme-choice"
            :class="{ selected: appearanceDraft.ui_color_theme === theme }"
          >
            <input
              type="radio"
              name="settingsTheme"
              :value="theme"
              :checked="appearanceDraft.ui_color_theme === theme"
              @change="updateAppearance({ ui_color_theme: theme })"
            />
            <span class="theme-swatch" :class="`theme-swatch-${theme}`" aria-hidden="true"
              ><i></i><i></i><i></i
            ></span>
            <span
              ><b>{{ i18n.t(`settings.theme_${theme}`, theme) }}</b
              ><small>{{
                theme === "green"
                  ? i18n.t("settings.theme_green_help")
                  : theme === "blue"
                    ? i18n.t("settings.theme_blue_help")
                    : i18n.t("settings.theme_slate_help")
              }}</small></span
            >
          </label>
        </fieldset>
        <p v-else class="note">{{ i18n.t("settings.appearance_unavailable") }}</p>
        <div class="config-grid">
          <UiField
            :label="i18n.t('settings.color_scheme')"
            :hint="i18n.t('settings.color_scheme_help')"
            :persistence="persistKind('browser')"
          >
            <select
              id="settings-field-scheme"
              class="control"
              :value="appearanceDraft.ui_color_scheme"
              @change="
                updateAppearance({
                  ui_color_scheme: ($event.target as HTMLSelectElement).value as ColorScheme,
                })
              "
            >
              <option value="system">{{ i18n.t("settings.scheme_system") }}</option>
              <option value="light">{{ i18n.t("settings.scheme_light") }}</option>
              <option value="dark">{{ i18n.t("settings.scheme_dark") }}</option>
            </select>
          </UiField>
        </div>
        <template #actions>
          <UiButton
            variant="primary"
            icon="check"
            :label="i18n.t('settings.save_appearance')"
            :disabled="!canAppearance || groupStatus.appearance === 'saving'"
            @click="emit('save-appearance')"
          />
          <UiButton
            :label="i18n.t('settings.reset_appearance')"
            :disabled="!canAppearance"
            @click="emit('reset-appearance')"
          />
        </template>
      </SettingsSection>
    </div>

    <div id="settings-section-language">
      <SettingsSection
        section-id="language"
        :title="i18n.t('settings.language_title')"
        :description="i18n.t('settings.language_help')"
        :persistence="persistKind('browser')"
        :status="groupStatus.appearance"
        :status-label="statusLabel(groupStatus.appearance)"
      >
        <UiField
          :label="i18n.t('settings.interface_language')"
          :hint="i18n.t('settings.interface_language_help')"
        >
          <div class="settings-locale-row">
            <LanguageFlag
              :code="i18n.locale"
              :symbol="localeInfo?.flag"
              :label="localeInfo?.name"
              size="small"
            />
            <select
              id="settings-field-locale"
              class="control"
              :value="i18n.locale"
              :disabled="i18n.loading"
              :aria-busy="i18n.loading"
              @change="emit('set-locale', ($event.target as HTMLSelectElement).value)"
            >
              <option
                v-for="language in i18n.languages"
                :key="language.code"
                :value="language.code"
              >
                {{ language.name }}
              </option>
            </select>
          </div>
        </UiField>
        <UiField :label="i18n.t('settings.contrast')" :hint="i18n.t('settings.contrast_help')">
          <select
            id="settings-field-contrast"
            class="control"
            :value="appearanceDraft.ui_contrast"
            @change="
              updateAppearance({
                ui_contrast: ($event.target as HTMLSelectElement).value as ContrastPref,
              })
            "
          >
            <option value="system">{{ i18n.t("settings.contrast_system") }}</option>
            <option value="more">{{ i18n.t("settings.contrast_more") }}</option>
          </select>
        </UiField>
        <p class="note">{{ i18n.t("settings.a11y_note") }}</p>
        <template #actions>
          <UiButton
            v-if="canAppearance"
            variant="primary"
            icon="check"
            :label="i18n.t('settings.save_appearance')"
            :disabled="groupStatus.appearance === 'saving'"
            @click="emit('save-appearance')"
          />
          <UiButton
            v-if="isAdmin"
            icon="language"
            :label="i18n.t('language.manage')"
            @click="emit('navigate', '/locale')"
          />
        </template>
      </SettingsSection>
      <SettingsSection
        v-if="isAdmin"
        section-id="notifications"
        :title="i18n.t('settings.desktop_notifications')"
        :description="i18n.t('settings.notifications_help')"
        :persistence="persistKind('browser')"
      >
        <UiField
          :label="i18n.t('settings.desktop_notifications')"
          :hint="i18n.t('settings.notifications_help')"
        >
          <select
            id="settings-field-notifications"
            class="control"
            :value="notificationsOn ? 'on' : 'off'"
            @change="emit('set-notifications', ($event.target as HTMLSelectElement).value === 'on')"
          >
            <option value="off">{{ i18n.t("settings.notifications_off") }}</option>
            <option value="on">{{ i18n.t("settings.notifications_on") }}</option>
          </select>
        </UiField>
        <template #actions>
          <UiButton
            :label="i18n.t('settings.request_notifications')"
            @click="emit('request-notifications')"
          />
        </template>
      </SettingsSection>
    </div>
  </div>
</template>

<style scoped>
.settings-preferences {
  display: grid;
  gap: 18px;
}
.settings-locale-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.settings-locale-row .control {
  flex: 1;
}
.theme-choice-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin: 0;
  padding: 0;
  border: 0;
}
.theme-choice-grid legend {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
}
.theme-choice {
  display: grid;
  grid-template-columns: 54px minmax(0, 1fr);
  gap: 9px;
  align-items: center;
  min-height: 44px;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel);
  cursor: pointer;
}
.theme-choice.selected {
  background: var(--accent-soft);
  border-color: var(--accent);
}
.theme-choice input {
  position: absolute;
  opacity: 0;
}
.theme-choice b {
  display: block;
  font-size: 0.8125rem;
}
.theme-choice small {
  display: block;
  margin-top: 3px;
  color: var(--muted);
  font-size: 0.8125rem;
}
@media (max-width: 900px) {
  .theme-choice-grid {
    grid-template-columns: 1fr;
  }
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
