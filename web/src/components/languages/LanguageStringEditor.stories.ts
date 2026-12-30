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
import type { LanguageEditorRow } from "../../composables/useLanguageDictionary";
import LanguageStringEditor from "./LanguageStringEditor.vue";

// The rows arrive pre-resolved from the dictionary composable: the source
// text, the key description, and whether the translation only echoes the
// English source. The stories below show the resolved shapes.
const translationRows: LanguageEditorRow[] = [
  { key: "nav.home", value: "Accueil", source: "Home", description: "Navigation", fallback: false },
  {
    key: "nav.search",
    value: "Search",
    source: "Search",
    description: "Navigation",
    fallback: true,
  },
  {
    key: "ui.save",
    value: "Enregistrer",
    source: "Save",
    description: "Interface",
    fallback: false,
  },
  { key: "ui.cancel", value: "", source: "Cancel", description: "Interface", fallback: false },
  {
    key: "research.empty_title",
    value: "Aucun résultat",
    source: "No results yet",
    description: "Research",
    fallback: false,
  },
  {
    key: "language.coverage",
    value: "Couverture",
    source: "Coverage",
    description: "Language",
    fallback: false,
  },
];

const canonicalRows: LanguageEditorRow[] = translationRows.map((row) => ({
  ...row,
  value: row.source,
  fallback: false,
}));

const meta = {
  title: "Internationalization/String Editor",
  component: LanguageStringEditor,
  args: {
    rows: translationRows,
    totalCount: 6,
    categories: [
      { id: "all", count: 6 },
      { id: "language", count: 1 },
      { id: "nav", count: 2 },
      { id: "research", count: 1 },
      { id: "ui", count: 2 },
    ],
    stats: { total: 6, missing: 1, matchesEnglish: 1, localized: 4, coverage: 83 },
    isCanonical: false,
    trackedFallbackCount: 1,
    trackedFallbackFailures: [
      { key: "nav.search", reason: "The model returned the English source for this key." },
    ],
    localeCode: "fr-CA",
    keyQuery: "",
    activeCategory: "all",
    statusFilter: "all",
    newKey: "",
    newValue: "",
  },
} satisfies Meta<typeof LanguageStringEditor>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Translation: Story = {};

export const Canonical: Story = {
  args: {
    rows: canonicalRows,
    stats: { total: 6, missing: 0, matchesEnglish: 0, localized: 6, coverage: 100 },
    isCanonical: true,
    trackedFallbackCount: 0,
    trackedFallbackFailures: [],
    localeCode: "en-US",
  },
};

export const NoMatches: Story = {
  args: {
    rows: [],
    totalCount: 0,
    categories: [{ id: "all", count: 0 }],
    stats: { total: 0, missing: 0, matchesEnglish: 0, localized: 0, coverage: 0 },
    trackedFallbackCount: 0,
    trackedFallbackFailures: [],
    keyQuery: "zzz",
  },
};
