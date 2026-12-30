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

import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { useI18nStore } from "../../stores/i18n";
import LocalePreferencesCard from "./LocalePreferencesCard.vue";

// The card reads the i18n store directly. Each decorator sets the small
// slice of store state the story reviews, so stories stay independent of
// whichever one rendered before them.
const preferencesDecorator = (browserLocale: string, missingBrowserLocale: string) => () => ({
  components: { LocalePreferencesCard },
  setup() {
    const i18n = useI18nStore();
    i18n.languages = [
      { code: "en-US", name: "English (United States)", flag: "🇺🇸" },
      { code: "fr-CA", name: "Français (canadien)", flag: "🇨🇦" },
    ];
    i18n.browserLocale = browserLocale;
    i18n.missingBrowserLocale = missingBrowserLocale;
    return {};
  },
  template: "<LocalePreferencesCard />",
});

const meta = {
  title: "Internationalization/Locale Preferences",
  component: LocalePreferencesCard,
} satisfies Meta<typeof LocalePreferencesCard>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  render: preferencesDecorator("", ""),
};

export const BrowserLanguageAvailable: Story = {
  render: preferencesDecorator("fr-CA", ""),
};

export const BrowserLanguageMissing: Story = {
  render: preferencesDecorator("", "de-DE"),
};
