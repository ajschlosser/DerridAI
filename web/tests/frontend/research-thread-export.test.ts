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

import { describe, expect, it } from "vitest";
import { researchThreadMarkdown } from "../../src/domain/researchThreadExport";
import type { ResearchThreadExport } from "../../src/types/researchThreads";

const tf = (key: string, values?: Record<string, string | number>) =>
  values ? `${key}(${Object.values(values).join(",")})` : key;

const data: ResearchThreadExport = {
  format: "derridai-research-thread-export-v2",
  thread: {
    thread_id: "rt_1",
    title: "Différance",
    created_at: "",
    updated_at: "",
    archived_at: null,
  },
  turns: [
    {
      turn_id: "u1",
      ordinal: 1,
      attempt: 2,
      status: "completed",
      question: "What is différance?",
      instructions: null,
      research_run_id: "run-1",
      job_id: "job-1",
      answer: "It is not a word (Derrida, Margins 3).",
      answer_available: true,
      provider: "ollama",
      model: "qwen",
      references: [
        {
          evidence_id: "E1",
          collection: "c",
          record_id: "r1",
          record_revision: 2,
          inline_citation: "(Derrida, Margins 3)",
          full_citation: "Derrida, Jacques. Margins.",
          locator: {},
        },
      ],
    },
    {
      turn_id: "u2",
      ordinal: 2,
      attempt: 1,
      status: "failed",
      question: "Second?",
      instructions: null,
      research_run_id: null,
      job_id: null,
      answer: null,
      answer_available: false,
      provider: null,
      model: null,
      references: [],
    },
  ],
  works_cited: ["Derrida, Jacques. Margins."],
};

describe("researchThreadMarkdown", () => {
  it("lists each reference by its MLA entry when the server provides one", () => {
    const turn = {
      ...data.turns[0],
      references: [
        { ...data.turns[0].references[0], mla_citation: "Derrida, Jacques. *Margins*." },
      ],
    };
    const md = researchThreadMarkdown({ ...data, turns: [turn] }, tf);
    expect(md).toContain("- E1: Derrida, Jacques. *Margins*. — `c/r1` r2");
  });

  it("keeps run, attempt and Record identity and the run's own citations verbatim", () => {
    const md = researchThreadMarkdown(data, tf);
    expect(md).toContain("`run-1`");
    expect(md).toContain("research.export_attempt: 2");
    expect(md).toContain("- E1: Derrida, Jacques. Margins. — `c/r1` r2");
    expect(md).toContain("It is not a word (Derrida, Margins 3).");
    // MLA Works Cited entries are unnumbered paragraphs in the server's alphabetical order.
    expect(md).toContain("## research.export_works_cited\n\nDerrida, Jacques. Margins.\n");
    expect(md).not.toContain("1. Derrida, Jacques. Margins.");
  });

  it("marks a turn without an answer instead of inventing one", () => {
    const md = researchThreadMarkdown(data, tf);
    expect(md).toContain("_research.export_no_answer(failed)_");
    expect(md.split("## 2. Second?")[1]).not.toContain("research.export_references");
  });

  it("identifies only the cited source when a cited title looks like another marker (R24)", () => {
    // Two real source identities shipped in the run; only E0 is cited, and
    // E0's title is "Study of [E1]". The downloaded thread — answer,
    // references and Works Cited — must still identify only E0: the title's
    // marker-like text is bibliographic text, never a second source.
    const turn = {
      ...data.turns[0],
      answer: "The claim (Derrida, Study of [E1] 61) stands.",
      references: [
        {
          evidence_id: "E0",
          collection: "c",
          record_id: "r9",
          record_revision: 1,
          inline_citation: "Derrida, Study of [E1] 61",
          full_citation: "Derrida, Jacques. Study of [E1]: A Record.",
          mla_citation: "Derrida, Jacques. *Study of [E1]*: A Record. 1967.",
          locator: {},
        },
      ],
    };
    const md = researchThreadMarkdown(
      {
        ...data,
        turns: [turn],
        works_cited: ["Derrida, Jacques. *Study of [E1]*: A Record. 1967."],
      },
      tf,
    );
    expect(md).toContain("The claim (Derrida, Study of [E1] 61) stands.");
    expect(md).toContain("- E0: Derrida, Jacques. *Study of [E1]*: A Record. 1967. — `c/r9` r1");
    // The uncited identity never appears as a reference of its own.
    expect(md).not.toContain("- E1:");
    // Works Cited is one entry: the title rides it as literal text.
    const cited = md.split("## research.export_works_cited")[1];
    expect(cited).toContain("*Study of [E1]*");
    expect(cited.split("\n\n").filter(Boolean)).toHaveLength(1);
  });
});
