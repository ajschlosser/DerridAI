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
import SourceDerivedLabel from "./SourceDerivedLabel.vue";

const meta = {
  title: "Corpus Management/Sources/Source Derived Label",
  component: SourceDerivedLabel,
  args: { originId: "pdf-c3ed1f900c36c3f2641cfacf", policy: { mode: "sentence" } },
} satisfies Meta<typeof SourceDerivedLabel>;
export default meta;
type Story = StoryObj<typeof meta>;

export const SentenceRule: Story = {};
export const GroupedParagraphs: Story = {
  args: { policy: { mode: "paragraph", per: 3 } },
};
export const GroupedSentences: Story = {
  args: { policy: { mode: "sentence", per: 5 } },
};
export const CharacterWindows: Story = {
  args: { policy: { mode: "chars", chars: 500 } },
};
export const AutomaticSegmentation: Story = {
  args: { policy: { mode: "auto", max_chars: 800 } },
};
export const SentenceRuleWithLanguage: Story = {
  args: { policy: { mode: "sentence", language: "fr" } },
};
export const WithoutPolicy: Story = { args: { policy: null } };
