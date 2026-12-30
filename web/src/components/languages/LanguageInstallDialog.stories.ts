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
import type { ProviderProfile } from "../../api/system";
import LanguageInstallDialog from "./LanguageInstallDialog.vue";

const profiles: ProviderProfile[] = [
  {
    id: "profile-local",
    name: "Local Ollama",
    type: "ollama",
    model: "llama3.1:8b",
    max_concurrent_requests: 2,
  },
  {
    id: "profile-production",
    name: "Production endpoint",
    type: "openai",
    model: "gpt-4.1-mini",
    max_concurrent_requests: 8,
  },
];

const meta = {
  title: "Internationalization/Install Dialog",
  component: LanguageInstallDialog,
  args: {
    code: "de-DE",
    name: "Deutsch (Deutschland)",
    flag: "🇩🇪",
    resumeJobId: "",
    installPartialCount: 0,
    sourceKeyCount: 1842,
    providerProfiles: profiles,
    defaultProviderProfileId: "profile-local",
    modelTranslationRisk: false,
    modelTranslationRiskMessage: "",
    installing: false,
    installCodeExists: false,
    providerSelected: true,
    selectedProviderId: "profile-local",
    translationRiskAcknowledged: false,
  },
} satisfies Meta<typeof LanguageInstallDialog>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Draft: Story = {};

export const RiskWarning: Story = {
  args: {
    modelTranslationRisk: true,
    modelTranslationRiskMessage:
      "gpt-4.1-mini looks like a coding-focused model; translation quality may suffer.",
  },
};

export const Resuming: Story = {
  args: {
    resumeJobId: "job-42",
    installPartialCount: 412,
  },
};

export const DuplicateCode: Story = {
  args: {
    code: "en-US",
    name: "English (United States)",
    flag: "🇺🇸",
    installCodeExists: true,
  },
};

export const Submitting: Story = {
  args: {
    installing: true,
  },
};
