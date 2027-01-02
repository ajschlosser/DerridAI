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
 * SDK citation locators keep their coordinate systems distinct
 * (cELF remediation R24): printed page labels, physical pages and audio
 * seconds are separate axes. A locator is reported from the axis that
 * recorded it, an absent locator is reported as absent, and no author is
 * ever fabricated from a speaker identity.
 */

import { describe, expect, it } from "vitest";
import { formatCitation } from "../../sdk/src/citations";
import type { PublicationRecord } from "../../sdk/src/types";

function record(extra: Partial<PublicationRecord> & Record<string, unknown>): PublicationRecord {
  return {
    record_id: "r1",
    source_document_id: "source-1",
    source_spans: [],
    text: "passage text",
    ...extra,
  } as PublicationRecord;
}

describe("SDK citation locators", () => {
  it("reports a printed page label on the printed axis", () => {
    const result = formatCitation(
      record({ work: "Phaedrus", printed_page: "iv", source_spans: [] }),
    );
    expect(result.locator.kind).toBe("printed");
    expect(result.locator.printedPageStart).toBe("iv");
    expect(result.locator.physicalPageStart).toBeUndefined();
    expect(result.plain).toContain("p. iv");
  });

  it("reports a physical page on the physical axis, never as a printed label", () => {
    const result = formatCitation(record({ work: "Phaedrus", page_start: 6, page_end: 8 }));
    expect(result.locator.kind).toBe("physical");
    expect(result.locator.printedPageStart).toBeUndefined();
    expect(result.locator.physicalPageStart).toBe(6);
    expect(result.locator.physicalPageEnd).toBe(8);
    // The display citation still renders the source's pagination.
    expect(result.plain).toContain("pp. 6–8");
  });

  it("never pairs a printed start with a physical end", () => {
    const result = formatCitation(record({ work: "Phaedrus", printed_page: "iv", page_end: 20 }));
    expect(result.locator.kind).toBe("printed");
    expect(result.locator.printedPageStart).toBe("iv");
    expect(result.locator.printedPageEnd).toBeUndefined();
    expect(result.plain).toBe("Phaedrus, p. iv");
  });

  it("reports audio seconds on the time axis", () => {
    const result = formatCitation(
      record({
        work: "Séminaire",
        source_spans: [
          {
            source_document_id: "source-1",
            source_unit_id: "u1",
            time_start: 12.5,
            time_end: 19.25,
          },
        ],
      }),
    );
    expect(result.locator.kind).toBe("time");
    expect(result.locator.timeStart).toBe(12.5);
    expect(result.locator.timeEnd).toBe(19.25);
    expect(result.locator.physicalPageStart).toBeUndefined();
    // No pagination is invented for a time-located record.
    expect(result.plain).toBe("Séminaire");
  });

  it("reports an absent locator as absent rather than substituting another axis", () => {
    const result = formatCitation(record({ work: "Anonymous Tract" }));
    expect(result.locator.kind).toBeUndefined();
    expect(result.locator.printedPageStart).toBeUndefined();
    expect(result.locator.physicalPageStart).toBeUndefined();
    expect(result.locator.timeStart).toBeUndefined();
    expect(result.plain).toBe("Anonymous Tract");
  });

  it("prefers printed pagination over physical when both are recorded", () => {
    const result = formatCitation(
      record({ work: "Phaedrus", printed_page: "iv", page_start: 6, page_end: 8 }),
    );
    expect(result.locator.kind).toBe("printed");
    expect(result.locator.physicalPageStart).toBe(6);
    expect(result.plain).toContain("p. iv");
  });
});
