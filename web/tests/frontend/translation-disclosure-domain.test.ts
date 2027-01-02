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

// The client-side mirror of the Q27 documentary translation disclosure is
// pinned against the SAME fixture cases as the authoritative backend contract
// (tests/test_q27_disclosure_shared_cases.py). If the contract moves, the
// shared cases move, and this suite fails until the mirror follows.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  TRANSLATION_METHODS,
  translationDisclosure,
  translationDisclosureVisible,
  translationReferenceLines,
} from "../../src/domain/translationDisclosure";

type SharedCase = {
  name: string;
  record: Record<string, unknown>;
  expected: {
    declared: boolean;
    method: string | null;
    status: string | null;
    translation_flag: boolean | null;
    original_title: string;
    original_language: string;
    translator: string;
    issues: string[];
  };
};

const fixtures = JSON.parse(
  // Frontend tools run from web/ (the repo's standing rule); the shared
  // fixtures live at the repository root.
  readFileSync("../tests/fixtures/q27_translation_disclosure_shared_cases.json", "utf8"),
) as { cases: SharedCase[] };

describe("translation disclosure mirror (Q27/D20)", () => {
  it("shares the contract's closed method vocabulary", () => {
    expect([...TRANSLATION_METHODS]).toEqual([
      "original",
      "human_translation",
      "machine_translation",
    ]);
  });

  it.each(fixtures.cases)("resolves the shared case $name exactly", (case_) => {
    const disclosure = translationDisclosure(case_.record);
    expect(disclosure.declared).toBe(case_.expected.declared);
    expect(disclosure.method).toBe(case_.expected.method);
    expect(disclosure.status).toBe(case_.expected.status);
    expect(disclosure.translationFlag).toBe(case_.expected.translation_flag);
    expect(disclosure.originalTitle).toBe(case_.expected.original_title);
    expect(disclosure.originalLanguage).toBe(case_.expected.original_language);
    expect(disclosure.translator).toBe(case_.expected.translator);
    expect(disclosure.issues).toEqual(case_.expected.issues);
  });

  it("renders nothing for a record that declares nothing about translation", () => {
    const disclosure = translationDisclosure({ record_id: "r1", text: "x" });
    expect(disclosure.status).toBeNull();
    expect(translationDisclosureVisible(disclosure)).toBe(false);
    expect(translationReferenceLines(disclosure)).toEqual([]);
  });

  it("makes every resolvable state visible, and issues visible even without a state", () => {
    for (const record of [
      { translation_method: "original" },
      { translation_method: "human_translation" },
      { translation_method: "machine_translation" },
      { document_is_translation: true },
    ]) {
      const disclosure = translationDisclosure(record);
      expect(disclosure.status).not.toBeNull();
      expect(translationDisclosureVisible(disclosure)).toBe(true);
    }
    // An out-of-contract value has no state but must not be silent.
    const issueOnly = translationDisclosure({ translation_method: "gpt-4o-mini" });
    expect(issueOnly.status).toBeNull();
    expect(issueOnly.issues.length).toBeGreaterThan(0);
    expect(translationDisclosureVisible(issueOnly)).toBe(true);
  });

  it("names a translator only for a translation, never for originality", () => {
    const translated = translationDisclosure({
      translation_method: "human_translation",
      translator: "Marion Brault",
      original_title: "De la grammatologie",
      original_language: "fr",
    });
    expect(translationReferenceLines(translated).map((line) => line.key)).toEqual([
      "record.translation_disclosure_translator",
      "record.translation_disclosure_original_title",
      "record.translation_disclosure_original_language",
    ]);
    const original = translationDisclosure({
      translation_method: "original",
      translator: "Marion Brault",
    });
    expect(translationReferenceLines(original).map((line) => line.key)).toEqual([]);
  });
});
