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
import type { LanguageContentPolicy, ProviderProfile } from "../../api/system";
import LanguagePolicyCard from "./LanguagePolicyCard.vue";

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

const policy: LanguageContentPolicy = {
  code: "en-US",
  status: "ready",
  blocked_terms: ["spam", "buy-now"],
  generation_report: {
    attempts: 2,
    removed_as_wrong_language: 1,
    short_categories: ["nav", "ui"],
  },
  contextual_terms: [{ term: "date", allow_title_case: true }],
};

const meta = {
  title: "Internationalization/Content Policy Card",
  component: LanguagePolicyCard,
  args: {
    policyLoading: false,
    policyError: "",
    contentPolicy: policy,
    policyReady: true,
    policyBusy: false,
    savingPolicy: false,
    providerProfiles: profiles,
    defaultProviderProfileId: "profile-local",
    providerSelected: true,
    newPolicyTerm: "",
    selectedProviderId: "profile-local",
  },
} satisfies Meta<typeof LanguagePolicyCard>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Ready: Story = {};

export const Missing: Story = {
  args: { contentPolicy: null, policyReady: false },
};

export const Loading: Story = {
  args: { policyLoading: true },
};

export const Failed: Story = {
  args: { policyError: "The policy service could not be reached." },
};

export const Generating: Story = {
  args: { policyBusy: true },
};
