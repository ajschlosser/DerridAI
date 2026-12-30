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
import type { LanguageInfo } from "../../api/system";
import LanguageLocaleRail from "./LanguageLocaleRail.vue";

const languages: LanguageInfo[] = [
  { code: "en-US", name: "English (United States)", flag: "🇺🇸", content_policy_ready: true },
  { code: "fr-CA", name: "Français (canadien)", flag: "🇨🇦", content_policy_ready: true },
  { code: "de-DE", name: "Deutsch (Deutschland)", flag: "🇩🇪", content_policy_ready: false },
  { code: "ja-JP", name: "日本語", flag: "🇯🇵", content_policy_ready: true },
];

const meta = {
  title: "Internationalization/Locale Rail",
  component: LanguageLocaleRail,
  args: {
    languages,
    workspaceReady: true,
    loading: false,
    selectedCode: "en-US",
  },
} satisfies Meta<typeof LanguageLocaleRail>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Ready: Story = {};

export const Loading: Story = {
  args: { workspaceReady: false, loading: true },
};

export const PendingPolicySelected: Story = {
  args: { selectedCode: "de-DE" },
};
