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
import type { CaptureCandidate, CaptureOptions } from "../../src/api/corpus";
import {
  acquirableCount,
  acquisitionOutcome,
  groupCandidates,
  includesFromOptions,
  optionsFromIncludes,
  stepForCapture,
  type CaptureIncludes,
} from "../../src/domain/captureReview";

function candidate(id: string, overrides: Partial<CaptureCandidate> = {}): CaptureCandidate {
  return {
    candidate_id: id,
    provider: "wikisource",
    provider_item_id: id,
    title: "De la grammatologie",
    document_author: "Jacques Derrida",
    contribution_role: "author",
    document_languages: ["fr"],
    original_language: "fr",
    source_project_language: "fr",
    translators: [],
    editors: [],
    publication_year: 1967,
    edition: null,
    source_uri: `https://fr.wikisource.org/wiki/${id}`,
    catalog_uri: null,
    wikidata_work_id: "Q-work",
    wikidata_edition_id: null,
    canonical_work_id: "work-1",
    relationship_to_work: "original_language_edition",
    reconciliation_status: "exact_identity",
    possible_duplicates: null,
    identity_confidence: "exact",
    selection_status: "selected",
    selection_reason: "default",
    acquisition_status: "pending",
    source_document_id: null,
    digital_duplicate_of: null,
    error: null,
    upstream_status: "present",
    metadata_changed_fields: null,
    discovery_method: "wikidata_sitelink",
    discovery_evidence: {},
    discovered_at: "2026-09-27T00:00:00Z",
    acquired_at: null,
    rights_status: null,
    rights_source: null,
    ...overrides,
  };
}

describe("Corpus Capture review domain", () => {
  it("resumes durable captures at the step implied by their status and active job", () => {
    expect(
      stepForCapture({
        status: "interrupted",
        discovery_completed_at: "2026-09-27T00:00:00Z",
        active_job: null,
      }),
    ).toBe("review");
    expect(
      stepForCapture({
        status: "complete",
        discovery_completed_at: "2026-09-27T00:00:00Z",
        active_job: null,
      }),
    ).toBe("done");
    expect(
      stepForCapture({
        status: "acquiring",
        discovery_completed_at: "2026-09-27T00:00:00Z",
        active_job: {
          id: "capture-job",
          type: "corpus_capture",
          mode: "acquire",
          status: "running",
          stage: "acquiring",
          stage_detail: "",
          completed: 1,
          total: 2,
        },
      }),
    ).toBe("acquiring");
  });

  it("maps reviewer include choices to the persisted capture contract", () => {
    expect(
      optionsFromIncludes(
        ["gutenberg", "wikisource"],
        {
          authored: true,
          translations: true,
          translator: true,
          editor: false,
          other: false,
        },
        ["fr"],
      ),
    ).toEqual({
      providers: ["gutenberg", "wikisource"],
      roles: ["author", "coauthor", "translator"],
      include_translations: true,
      include_originals: true,
      languages: ["fr"],
    });
  });

  it("can request translations without original-language editions", () => {
    expect(
      optionsFromIncludes(
        ["gutenberg"],
        {
          authored: false,
          translations: true,
          translator: false,
          editor: false,
          other: false,
        },
        ["fr"],
      ),
    ).toEqual({
      providers: ["gutenberg"],
      roles: ["author", "coauthor"],
      include_translations: true,
      include_originals: false,
      languages: ["fr"],
    });
  });

  it("restores a translations-only capture without flipping the originals contract", () => {
    // The roles list is a many-to-one discovery hint (author roles serve both
    // contracts), so the inverse must read the contract fields, not the roles.
    const options = optionsFromIncludes(
      ["gutenberg"],
      {
        authored: false,
        translations: true,
        translator: false,
        editor: false,
        other: false,
      },
      ["fr"],
    );
    expect(includesFromOptions(options)).toEqual({
      authored: false,
      translations: true,
      translator: false,
      editor: false,
      other: false,
    });
  });

  it("keeps the legacy role hint for options without include_originals", () => {
    expect(
      includesFromOptions({
        providers: ["gutenberg"],
        roles: ["author"],
        include_translations: false,
        languages: null,
      }),
    ).toMatchObject({ authored: true, translations: false });
  });

  it("restores the authored selection across legacy shapes and explicit preferences", () => {
    // include_originals is the explicit acquisition preference and always wins;
    // the role hint only backs legacy options that predate the field. Author-type
    // roles (author, coauthor — the backend treats them alike) all serve the
    // originals contract, so either one implies the authored selection.
    const base = { providers: ["gutenberg"] as CaptureOptions["providers"], languages: null };
    const cases: Array<[string, CaptureOptions, Partial<CaptureIncludes>]> = [
      [
        "author and coauthor roles without the explicit field",
        { ...base, roles: ["author", "coauthor"], include_translations: false },
        { authored: true, translations: false },
      ],
      [
        "coauthor role alone without the explicit field",
        { ...base, roles: ["coauthor"], include_translations: false },
        { authored: true, translations: false },
      ],
      [
        "author role alone without the explicit field",
        { ...base, roles: ["author"], include_translations: false },
        { authored: true, translations: false },
      ],
      [
        "explicit include_originals false overrides the paired role hint",
        {
          ...base,
          roles: ["author", "coauthor"],
          include_translations: true,
          include_originals: false,
        },
        { authored: false, translations: true },
      ],
      [
        "explicit include_originals true with the matching roles",
        {
          ...base,
          roles: ["author", "coauthor", "translator"],
          include_translations: false,
          include_originals: true,
        },
        { authored: true, translations: false, translator: true },
      ],
      [
        "mixed legacy selection: originals, translations and a translator",
        { ...base, roles: ["author", "coauthor", "translator"], include_translations: true },
        { authored: true, translations: true, translator: true },
      ],
    ];
    for (const [label, options, expected] of cases) {
      const restored = includesFromOptions(options);
      for (const [field, value] of Object.entries(expected))
        expect(restored[field as keyof CaptureIncludes], label).toBe(value);
    }
  });

  it("always serializes the author-type roles as a pair", () => {
    // Production options never carry a lone coauthor role: every serializer
    // version (and the backend default) emits author and coauthor together.
    // This pins the invariant the legacy restore fallback relies on.
    const combinations = [
      { authored: true, translations: false, translator: false, editor: false, other: false },
      { authored: false, translations: true, translator: false, editor: false, other: false },
      { authored: true, translations: true, translator: true, editor: true, other: true },
      { authored: false, translations: false, translator: true, editor: false, other: false },
      { authored: false, translations: false, translator: false, editor: true, other: true },
      { authored: false, translations: false, translator: false, editor: false, other: false },
    ];
    for (const includes of combinations) {
      const { roles } = optionsFromIncludes(["gutenberg"], includes, null);
      expect(roles.includes("author"), JSON.stringify(includes)).toBe(roles.includes("coauthor"));
    }
  });

  it("groups canonical work candidates without merging editions", () => {
    const translation = candidate("translation", {
      title: "Of Grammatology",
      document_languages: ["en"],
      relationship_to_work: "translation",
      translators: ["Gayatri Chakravorty Spivak"],
    });
    const original = candidate("original");
    const groups = groupCandidates([translation, original], "en");

    expect(groups).toHaveLength(1);
    expect(groups[0].items.map((item) => item.candidate_id)).toEqual(["translation", "original"]);
    expect(groups[0].languages).toHaveLength(2);
    expect(groups[0].languages[0].codes).toEqual(["fr"]);
    expect(groups[0].languages[0].items[0].candidate_id).toBe("original");
    expect(groups[0].languages[1].codes).toEqual(["en"]);
  });

  it("summarizes acquisition outcomes and retries only selected unfinished candidates", () => {
    const rows = [
      candidate("registered-a", {
        acquisition_status: "registered",
        source_document_id: "source-1",
      }),
      candidate("registered-b", {
        acquisition_status: "registered",
        source_document_id: "source-1",
      }),
      candidate("failed", {
        acquisition_status: "failed",
        error: { code: "network_timeout", message: "Timed out" },
      }),
      candidate("cancelled", { acquisition_status: "cancelled" }),
      candidate("pending", { acquisition_status: "pending" }),
      candidate("excluded", {
        selection_status: "excluded",
        acquisition_status: "pending",
      }),
    ];

    expect(acquisitionOutcome(rows)).toMatchObject({
      registered: 2,
      failed: 1,
      cancelled: 1,
      pending: 1,
      selected: 5,
      registeredSourceIds: ["source-1"],
    });
    expect(acquirableCount(rows)).toBe(3);
  });
});
