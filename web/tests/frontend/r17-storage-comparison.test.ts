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
import {
  cloneAuditValue,
  computeRecordFingerprint,
  sameValue,
  stableValue,
} from "../../src/domain/recordValues";

// cELF remediation R17 / T17: the browser side of the storage comparison
// contract. Internal server telemetry (the source-sync fingerprint an upsert
// job stamps on a stored row) must never participate in record comparisons,
// and the value distinctions storage must preserve — literal strings, real
// numbers, explicit nulls, absent properties — must survive here too.

describe("R17 storage comparison invariants", () => {
  it("drops internal server telemetry from stable values", () => {
    const withTelemetry = {
      record_id: "r1",
      work: "W",
      __derridai_source_fingerprint: "abc123",
      __derridai_other_telemetry: "x",
    };
    const withoutTelemetry = { record_id: "r1", work: "W" };
    expect(stableValue(withTelemetry)).toEqual(withoutTelemetry);
    expect(stableValue(withTelemetry)).toEqual(stableValue(withoutTelemetry));
  });

  it("fingerprints records identically regardless of sync telemetry", () => {
    const scholarly = { record_id: "r1", text: "x", topics: ["a"] };
    const stamped = { ...scholarly, __derridai_source_fingerprint: "abc123" };
    expect(computeRecordFingerprint(stamped)).toBe(computeRecordFingerprint(scholarly));
    const edited = { ...scholarly, text: "y" };
    expect(computeRecordFingerprint(edited)).not.toBe(computeRecordFingerprint(scholarly));
  });

  it("keeps telemetry out of nested comparisons too", () => {
    const nested = { outer: { inner: 1, __derridai_source_fingerprint: "z" } };
    expect(stableValue(nested)).toEqual({ outer: { inner: 1 } });
    const inList = { rows: [{ a: 1, __derridai_source_fingerprint: "z" }] };
    expect(stableValue(inList)).toEqual({ rows: [{ a: 1 }] });
  });

  it("preserves type and presence distinctions through comparison", () => {
    const distinct: Array<[string, unknown]> = [
      ["explicit null", { field: null }],
      ["missing", {}],
      ["false", { field: false }],
      ["empty string", { field: "" }],
      ["zero", { field: 0 }],
      ["empty list", { field: [] }],
      ["empty dict", { field: {} }],
    ];
    const fingerprints = distinct.map(([, record]) => computeRecordFingerprint(record));
    expect(new Set(fingerprints).size).toBe(distinct.length);
    expect(sameValue(null, false)).toBe(false);
    expect(sameValue(null, "")).toBe(false);
    expect(sameValue(0, false)).toBe(false);
    expect(sameValue({ a: null }, {})).toBe(false);
  });

  it("treats a literal __json__-prefixed value as a string, never a number", () => {
    const literal = { field: "__json__:42" };
    const numeric = { field: 42 };
    const stable = stableValue(literal) as { field: unknown };
    expect(typeof stable.field).toBe("string");
    expect(stable.field).toBe("__json__:42");
    expect(computeRecordFingerprint(literal)).not.toBe(computeRecordFingerprint(numeric));
  });

  it("keeps explicit null distinct from an absent property", () => {
    expect(stableValue({ a: null })).toEqual({ a: null });
    expect(stableValue({})).toEqual({});
    expect(computeRecordFingerprint({ a: null })).not.toBe(computeRecordFingerprint({}));
    expect(sameValue(cloneAuditValue(null), null)).toBe(true);
  });
});
