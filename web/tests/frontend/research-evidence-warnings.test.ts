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

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import ResearchEvidenceWarnings from "../../src/components/research/ResearchEvidenceWarnings.vue";
import type { ResearchEvidenceWarnings as EvidenceWarningsPayload } from "../../src/types/research";

// Flag-only evidence warnings (§15 item 4). The tests own the display
// contract: a flagged payload shows its facts, a clean payload and a
// missing payload show nothing, and nothing ever claims an answer was
// checked when it carries no payload.

const contract = "derridai-evidence-warnings-v1";

const concentration: EvidenceWarningsPayload = {
  contract,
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
};

const singleSource: EvidenceWarningsPayload = {
  ...concentration,
  narrow_evidence: {
    flagged: true,
    reason: "single_source",
    citation_count: 2,
    distinct_records: 1,
    dominant_record_id: "adieu-0018",
    dominant_citations: 2,
  },
};

const unmatchedNames: EvidenceWarningsPayload = {
  contract,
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
};

const clean: EvidenceWarningsPayload = {
  contract,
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
};

function render(warnings?: EvidenceWarningsPayload | null) {
  return mount(ResearchEvidenceWarnings, { props: { warnings } });
}

describe("ResearchEvidenceWarnings", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("shows the concentration facts with the note that flags change nothing", () => {
    const wrapper = render(concentration);
    expect(wrapper.find(".research-evidence-warnings").exists()).toBe(true);
    expect(wrapper.text()).toContain("4 of 5 citations come from a single source.");
    expect(wrapper.text()).toContain("These flags do not change the answer.");
  });

  it("shows the single-source wording when one Record holds every citation", () => {
    const wrapper = render(singleSource);
    expect(wrapper.text()).toContain("All 2 citations come from a single source.");
    expect(wrapper.text()).not.toContain("4 of");
  });

  it("names the unmatched works and authors together", () => {
    const wrapper = render(unmatchedNames);
    expect(wrapper.text()).toContain(
      "The question names Of Grammatology, but none of the cited sources belongs to them.",
    );
    expect(wrapper.text()).toContain(
      "The question names Emmanuel Levinas, but none of the cited sources is attributed to them.",
    );
  });

  it("renders nothing for a clean payload — the flags are the signal", () => {
    const wrapper = render(clean);
    expect(wrapper.find(".research-evidence-warnings").exists()).toBe(false);
    expect(wrapper.text()).toBe("");
  });

  it("renders nothing and claims no check for an answer saved before the contract", () => {
    for (const warnings of [null, undefined]) {
      const wrapper = render(warnings);
      expect(wrapper.find(".research-evidence-warnings").exists()).toBe(false);
      expect(wrapper.text()).toBe("");
      // No "checked" wording of any kind may appear for an unchecked answer.
      expect(wrapper.text().toLowerCase()).not.toContain("check");
    }
  });

  it("ignores a flagged section whose unmatched list is empty", () => {
    const wrapper = render({
      ...clean,
      named_works: { flagged: true, unmatched: [] },
    });
    expect(wrapper.find(".research-evidence-warnings").exists()).toBe(false);
  });
});
