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

/**
 * The Record Review cross-reference keeps the four questions distinct
 * (cELF remediation R22/R25): whether the locator resolves (binding status),
 * whether the quoted words match (quotation status), and what the reviewer
 * decided (validated by). A known quotation failure is always stated; only a
 * matched check is shown as verified; an unchecked quotation never implies a
 * match.
 */

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RecordResearchClaim } from "../../src/api/corpus";
import CorpusRecordResearchClaims from "../../src/components/corpus-builder/CorpusRecordResearchClaims.vue";

function claim(extra: Partial<RecordResearchClaim>): RecordResearchClaim {
  return {
    claim_id: "c1",
    claim_text: "Hospitality exceeds regulation.",
    citation: { inline: "(Derrida, 25)" },
    validated_by: "ann",
    record_revision: 3,
    binding_status: "current",
    ...extra,
  };
}

async function mountWith(items: RecordResearchClaim[]) {
  const load = vi.fn().mockResolvedValue({ items });
  const wrapper = mount(CorpusRecordResearchClaims, {
    props: { buildId: "b1", recordId: "r1", load },
  });
  await wrapper.get("button").trigger("click");
  await flushPromises();
  return wrapper;
}

describe("Record Review research-claim quotation status", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
  });

  it("keeps the locator and the quotation as separate visible questions", async () => {
    const wrapper = await mountWith([
      claim({
        claim_id: "c-stale-but-quoted",
        binding_status: "stale",
        quotation_status: "failed",
      }),
    ]);
    const badges = wrapper.findAll(".ui-status-badge");
    expect(badges.map((badge) => badge.text())).toEqual([
      "Cites an earlier revision",
      "Quoted wording did not match the source",
    ]);
    // The reviewer decision stays visible beside both.
    expect(wrapper.text()).toContain("validated by ann");
  });

  it("shows a matched quotation as the only eligible verified check", async () => {
    const wrapper = await mountWith([claim({ quotation_status: "matched" })]);
    expect(wrapper.findAll(".ui-status-badge").map((badge) => badge.text())).toEqual([
      "Cites this revision",
      "Quoted wording matches the source",
    ]);
  });

  it("states an indeterminate check instead of implying a match", async () => {
    const wrapper = await mountWith([claim({ quotation_status: "indeterminate" })]);
    expect(wrapper.text()).toContain("Quotation could not be checked against the source");
  });

  it("never presents an unchecked quotation as verified", async () => {
    const wrapper = await mountWith([claim({ quotation_status: "unchecked" })]);
    const texts = wrapper.findAll(".ui-status-badge").map((badge) => badge.text());
    expect(texts).toEqual(["Cites this revision"]);
    expect(wrapper.text()).not.toContain("matches the source");
  });

  it("renders one badge when the payload predates the quotation field", async () => {
    const wrapper = await mountWith([claim({})]);
    expect(wrapper.findAll(".ui-status-badge")).toHaveLength(1);
  });
});

describe("Record Review research-claim revision warning", () => {
  // A revision contradiction is rendered from the structured facts in the
  // UI's locale (W8b deferral); the backend's English prose stays in the
  // payload for API consumers and never reaches the screen.
  it("renders a moved revision with both revisions in the UI locale", async () => {
    const wrapper = await mountWith([
      claim({
        binding_status: "stale",
        revision_warning: "backend prose must not render",
        revision_warning_kind: "moved",
        current_record_revision: 7,
      }),
    ]);
    expect(wrapper.text()).toContain("revised after this claim was validated");
    expect(wrapper.text()).toContain("pinned revision 3, current revision 7");
    expect(wrapper.text()).not.toContain("backend prose must not render");
  });

  it("states an undeclared current revision as a visible failure", async () => {
    const wrapper = await mountWith([
      claim({
        binding_status: "stale",
        revision_warning: "backend prose must not render",
        revision_warning_kind: "undeclared",
      }),
    ]);
    expect(wrapper.text()).toContain("declares no current revision");
    expect(wrapper.text()).toContain("pinned revision 3");
    expect(wrapper.text()).not.toContain("backend prose must not render");
  });

  it("renders no warning when no revision contradiction travels", async () => {
    const wrapper = await mountWith([claim({})]);
    expect(wrapper.find(".record-research-claims-warning").exists()).toBe(false);
  });
});
