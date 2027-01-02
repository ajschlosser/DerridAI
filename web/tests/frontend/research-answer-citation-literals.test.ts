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
 * Rendering can introduce an uncited source (cELF remediation R24).
 *
 * Registered citation strings are literal ranges: marker-like text inside a
 * rendered citation — a work titled "Study of [E1]" — is bibliographic text,
 * never a second citation. When the answer cites only E0, the display must
 * identify only E0, in both the bound form and the raw marker form.
 */

import { describe, expect, it } from "vitest";
import {
  citationNumbers,
  parseResearchAnswer,
  segmentResearchAnswer,
} from "../../src/components/research/researchAnswerFormatting";

const TWO_REAL_IDENTITIES = [
  { evidence_id: "E0", inline_citation: "Derrida, Study of [E1] 61" },
  { evidence_id: "E1", inline_citation: "Foucault, Discipline 12" },
];

describe("R24 citation literals in the answer display", () => {
  it("identifies only the cited source when the bound citation quotes a marker-like title", () => {
    const segments = segmentResearchAnswer(
      "The claim (Derrida, Study of [E1] 61) stands.",
      TWO_REAL_IDENTITIES,
    );
    const cited = segments.filter((segment) => segment.evidenceIndex != null);
    expect(cited).toEqual([{ text: "Derrida, Study of [E1] 61", evidenceIndex: 0 }]);
  });

  it("identifies only the cited source when the answer still carries the marker", () => {
    for (const marker of ["[[E0]]", "[E0]"]) {
      const segments = segmentResearchAnswer(`The claim ${marker} stands.`, TWO_REAL_IDENTITIES);
      const cited = segments.filter((segment) => segment.evidenceIndex != null);
      expect(cited).toEqual([{ text: "Derrida, Study of [E1] 61", evidenceIndex: 0 }]);
    }
  });

  it("never numbers an uncited source whose identity appears inside a cited title", () => {
    const blocks = parseResearchAnswer(
      "The claim (Derrida, Study of [E1] 61) stands.\n\n" +
        "**Works Cited**\n\n" +
        "Derrida, Jacques. Study of [E1]: A Record. 1967.\n" +
        "Foucault, Michel. Discipline 12.",
      "Works Cited",
    );
    // Only E0 was cited in prose: it is the only source that gets a number.
    expect(citationNumbers(blocks, TWO_REAL_IDENTITIES)).toEqual(new Map([[0, 1]]));
  });
});
