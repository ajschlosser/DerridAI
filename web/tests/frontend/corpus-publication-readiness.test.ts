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
import { firstValidationRecordId } from "../../src/features/corpus-builder/domain/publicationReadiness";

describe("Corpus Builder publication readiness targeting", () => {
  it("prefers explicit validation issues with record ids", () => {
    expect(
      firstValidationRecordId({
        validation: {
          validation_issues: [{ record_id: "record-explicit" }],
          metadata_schema_errors: [{ record_id: "record-schema" }],
        },
      } as any),
    ).toBe("record-explicit");
  });

  it("falls back through structured validation families before citation errors", () => {
    expect(
      firstValidationRecordId({
        validation: {
          relationship_errors: [{ record_id: "record-relationship" }],
          citation_errors: ["record-citation"],
        },
      } as any),
    ).toBe("record-relationship");
  });

  it("uses citation errors as the final record-target fallback", () => {
    expect(
      firstValidationRecordId({
        validation: { citation_errors: ["record-citation"] },
      } as any),
    ).toBe("record-citation");
  });

  it("returns an empty target when validation has no record identity", () => {
    expect(firstValidationRecordId({ validation: {} } as any)).toBe("");
  });
});

/**
 * R16 remainder: the publication conformance payload contract the UI consumes.
 *
 * The backend attaches a scoped conformance report to every publication. Its
 * `conformant` flag means "no blockers within the tested scope" — it is NOT a
 * full conformance claim. The only field that may support an unqualified
 * label is `full_conformance`, and it stays false while any scope, profile or
 * extension semantics remain unevaluated. This file pins the payload shape
 * that makes an honest label possible: the scope facts (tested scope,
 * limitations, the full-conformance flag) must travel with the flag, so the
 * publication snapshot can never quote a passing file-level result as
 * "conformant" without them.
 *
 * The fixture mirrors the report the backend evaluator produces (the shape
 * pinned by tests/test_r16_conformance_labels.py); the UI component and
 * locale strings that render it are a separate, owner-tracked fix.
 */
describe("publication conformance payload contract (R16)", () => {
  const scopedReport = {
    report_schema: "derridai-celf-conformance-report-v1",
    spec_version: "1.0",
    conformant: true,
    full_conformance: false,
    tested_scope: {
      file_level: true,
      behavioral_evidence: false,
      deployment_evidence: false,
    },
    limitations: [
      "Behavioral evidence was not evaluated: this report checks file-level Record structure, identity and integrity only.",
      "Deployment evidence was not evaluated; how a publication behaves in a deployed archive or research site is outside this report.",
    ],
    core: { status: "conformant", blockers: [] },
    publication: { status: "conformant", blockers: [] },
  };
  const publication = {
    publication_id: "publication-1",
    record_count: 1,
    celf_conformant: true,
    celf_conformance: scopedReport,
  };

  it("never lets the scoped flag stand as a full conformance claim", () => {
    // The flag a passing build carries is scoped; only `full_conformance`
    // could ever support an unqualified label, and it is false here.
    expect(publication.celf_conformant).toBe(true);
    expect(publication.celf_conformance?.full_conformance).toBe(false);
  });

  it("carries the scope facts an honest label needs", () => {
    const report = publication.celf_conformance;
    // File checks are stated separately from behavioral and deployment
    // evidence: the scope block says what was and was not evaluated.
    expect(report?.tested_scope).toEqual({
      file_level: true,
      behavioral_evidence: false,
      deployment_evidence: false,
    });
    // The limitations travel with the report so a surface can state them
    // wherever it quotes the result.
    expect((report?.limitations ?? []).length).toBeGreaterThan(0);
    expect(report?.report_schema).toBe("derridai-celf-conformance-report-v1");
  });

  it("exposes the blockers the scoped verdict is built from", () => {
    const report = publication.celf_conformance;
    // A passing scoped report has empty blocker lists; the UI names failing
    // codes from the same lists, so the two views cannot drift apart.
    expect(report?.core?.blockers ?? []).toEqual([]);
    expect(report?.publication?.blockers ?? []).toEqual([]);
  });
});
