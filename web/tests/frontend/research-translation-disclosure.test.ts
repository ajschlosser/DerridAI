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

// The research evidence panel carries the documentary translation disclosure
// (Q27/D20) beside the source-identity lines: result evidence resolves the
// Record the envelope carries; pinned selections resolve their assertion
// projection. Nothing declared stays silent.
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../src/stores/i18n", () => ({
  useI18nStore: () => ({
    t: (key: string) => key,
    tf: (key: string, values?: Record<string, unknown>) =>
      values ? `${key} ${Object.values(values).join(" ")}` : key,
    locale: "en-US",
  }),
}));

import ResearchEvidencePanel from "../../src/components/research/ResearchEvidencePanel.vue";
import type { ResearchEvidenceSelection, ResearchResultEvidence } from "../../src/types/research";

const mountPanel = (props: Record<string, unknown>) => mount(ResearchEvidencePanel, { props });

describe("research evidence translation disclosure", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("presents a known machine translation beside the source identity", () => {
    const evidence: ResearchResultEvidence[] = [
      {
        evidence_id: "E1",
        inline_citation: "(Derrida 12)",
        record: {
          record_id: "r1",
          work: "De la grammatologie",
          translation_method: "machine_translation",
          original_language: "fr",
          text: "Il n'y a pas de hors-texte.",
        },
      },
    ];
    const wrapper = mountPanel({ resultEvidence: evidence });
    const block = wrapper.get(".research-evidence-translation");
    expect(block.text()).toContain("record.translation_disclosure_machine");
    expect(block.text()).toContain("record.translation_disclosure_original_language fr");
    expect(block.text()).not.toContain("record.translation_disclosure_translator");
    expect(block.find(".research-evidence-translation-issues").exists()).toBe(false);
    wrapper.unmount();
  });

  it("keeps a contradiction visible in the evidence inspector", () => {
    const evidence: ResearchResultEvidence[] = [
      {
        evidence_id: "E1",
        record: {
          record_id: "r1",
          translation_method: "machine_translation",
          document_is_translation: false,
        },
      },
    ];
    const wrapper = mountPanel({ resultEvidence: evidence });
    const block = wrapper.get(".research-evidence-translation");
    expect(block.text()).toContain("record.translation_disclosure_machine");
    expect(block.text()).toContain("record.translation_disclosure_issues");
    expect(block.text()).toContain("declares translation_method='machine_translation'");
    wrapper.unmount();
  });

  it("stays silent when the evidence record declares nothing", () => {
    const evidence: ResearchResultEvidence[] = [
      { evidence_id: "E1", record: { record_id: "r1", work: "De la grammatologie" } },
    ];
    const wrapper = mountPanel({ resultEvidence: evidence });
    expect(wrapper.find(".research-evidence-translation").exists()).toBe(false);
    wrapper.unmount();
  });

  it("carries the disclosure through a pinned selection", () => {
    const selected: ResearchEvidenceSelection[] = [
      {
        key: "db:corpus:r1",
        record_id: "r1",
        work: "De la grammatologie",
        metadata: {
          translation_method: "machine_translation",
        },
        assertions: [],
      },
    ];
    const wrapper = mountPanel({ selectedEvidence: selected });
    expect(wrapper.text()).toContain("record.translation_badge_machine");
    const block = wrapper.get(".research-evidence-translation");
    expect(block.text()).toContain("record.translation_disclosure_machine");
    wrapper.unmount();
  });

  it("stays silent for a pinned selection that declares nothing", () => {
    const selected: ResearchEvidenceSelection[] = [
      { key: "db:corpus:r1", record_id: "r1", work: "De la grammatologie", metadata: {} },
    ];
    const wrapper = mountPanel({ selectedEvidence: selected });
    expect(wrapper.find(".research-evidence-translation").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("record.translation_badge");
    wrapper.unmount();
  });
});
