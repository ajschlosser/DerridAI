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
import ResearchEvidenceWarnings from "./ResearchEvidenceWarnings.vue";

const meta: Meta<typeof ResearchEvidenceWarnings> = {
  title: "Research/Evidence Warnings",
  component: ResearchEvidenceWarnings,
  parameters: { layout: "padded" },
};
export default meta;
type Story = StoryObj<typeof ResearchEvidenceWarnings>;

// Flag-only payloads (contract derridai-evidence-warnings-v1). The last two
// stories render nothing on purpose: a clean payload carries no "checked"
// badge, and an answer saved before the contract exists has no payload at
// all — neither may claim the answer was checked.
export const NarrowConcentration: Story = {
  args: {
    warnings: {
      contract: "derridai-evidence-warnings-v1",
      narrow_evidence: {
        flagged: true,
        reason: "concentration",
        citation_count: 5,
        distinct_records: 2,
        dominant_record_id: "adieu-0018",
        dominant_citations: 4,
      },
      named_works: { flagged: false, unmatched: [] },
      named_authors: { flagged: false, unmatched: [] },
    },
  },
};

export const SingleSource: Story = {
  args: {
    warnings: {
      contract: "derridai-evidence-warnings-v1",
      narrow_evidence: {
        flagged: true,
        reason: "single_source",
        citation_count: 2,
        distinct_records: 1,
        dominant_record_id: "adieu-0018",
        dominant_citations: 2,
      },
      named_works: { flagged: false, unmatched: [] },
      named_authors: { flagged: false, unmatched: [] },
    },
  },
};

export const UnmatchedNames: Story = {
  args: {
    warnings: {
      contract: "derridai-evidence-warnings-v1",
      narrow_evidence: {
        flagged: false,
        reason: null,
        citation_count: 4,
        distinct_records: 3,
        dominant_record_id: null,
        dominant_citations: null,
      },
      named_works: { flagged: true, unmatched: ["Of Grammatology"] },
      named_authors: { flagged: true, unmatched: ["Emmanuel Levinas"] },
    },
  },
};

export const CleanPayload: Story = {
  args: {
    warnings: {
      contract: "derridai-evidence-warnings-v1",
      narrow_evidence: {
        flagged: false,
        reason: null,
        citation_count: 4,
        distinct_records: 3,
        dominant_record_id: null,
        dominant_citations: null,
      },
      named_works: { flagged: false, unmatched: [] },
      named_authors: { flagged: false, unmatched: [] },
    },
  },
};

export const NoPayload: Story = {
  args: { warnings: null },
};
