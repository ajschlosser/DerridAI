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

// The documentary translation disclosure (finding Q27, owner ruling D20) is a
// Record contract: the backend owns the rules in
// `api/app/corpus/corpus_models.py::translation_disclosure`. This module is
// the client-side mirror that lets the record inspector and the research
// evidence panel present the same states the contract resolves, without a
// backend round trip — workspace-mode records are browser-local and never
// reach the server, so a backend-only computation would leave half the
// inspector uncovered.
//
// The mirror is deliberately narrow: the closed method vocabulary, the status
// rules (declared method wins; flag false is originality; flag true without a
// method is unknown; nothing declared stays silent), and the visible issues
// for contradictions. It never invents a method or an attribution. The rules
// are pinned on both sides by the fixture cases in
// `tests/fixtures/q27_translation_disclosure_shared_cases.json`, which both
// the backend contract test and the frontend mirror test consume, so the two
// implementations cannot drift apart silently.
//
// Two documented simplifications relative to the backend, both outside the
// cases the shared fixtures pin:
// - assertion entries are accepted when they are objects with a non-empty
//   `field_name` (the frontend's established view shape), where the backend
//   additionally runs pydantic validation and drops malformed entries;
// - `reprValue` formats strings, booleans, numbers and null exactly as the
//   contract's Python repr would for those types; arrays and objects fall
//   back to JSON, where Python's repr may differ in quoting.

type Loose = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

export const TRANSLATION_METHODS = Object.freeze([
  "original",
  "human_translation",
  "machine_translation",
] as const);

export type TranslationMethod = (typeof TRANSLATION_METHODS)[number];

// "unknown" is the honest label for a declared translation with no declared
// method; null means nothing was declared at all — omitted, not a state.
export type TranslationStatus = TranslationMethod | "unknown" | null;

export interface TranslationDisclosure {
  /** The Record said something about translation (method and/or flag). */
  declared: boolean;
  /** The in-vocabulary method, when one was declared and identified. */
  method: TranslationMethod | null;
  /** The resolved state the UI must present; null renders nothing. */
  status: TranslationStatus;
  /** The declared translation flag, when it was a boolean. */
  translationFlag: boolean | null;
  /** Declared original reference, rendered as deterministic text; "" when none. */
  originalTitle: string;
  originalLanguage: string;
  translator: string;
  /** Contradictions and out-of-contract values; never silently resolved. */
  issues: string[];
}

const TRANSLATION_METHOD_FIELD = "translation_method";
const TRANSLATION_FLAG_FIELD = "document_is_translation";

function isPlainObject(value: unknown): value is Loose {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// The contract's Python repr for the value types a declaration can carry.
// Strings choose single quotes unless the string contains a single quote and
// no double quote; the common escape sequences follow Python.
function reprValue(value: unknown): string {
  if (typeof value === "string") {
    const quote = value.includes("'") && !value.includes('"') ? '"' : "'";
    const escaped = value
      .replaceAll("\\", "\\\\")
      .replaceAll(quote, `\\${quote}`)
      .replaceAll("\n", "\\n")
      .replaceAll("\r", "\\r")
      .replaceAll("\t", "\\t");
    return `${quote}${escaped}${quote}`;
  }
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  if (value === null || value === undefined) return "None";
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

// One declared reference value rendered as deterministic text; segmentation
// may inherit a list. Mirrors `_disclosure_text`.
function disclosureText(value: unknown): string {
  if (Array.isArray(value))
    return value
      .map((item) => String(item ?? "").trim())
      .filter(Boolean)
      .join(", ");
  if (!value) return "";
  return String(value).trim();
}

// Mirrors the backend's `current_assertions`: only field identities selected
// in `current_field_assertions` participate, and each resolves to its
// selected assertion or, failing that, the last valid entry of its bucket.
function selectedAssertions(record: Loose): Loose[] {
  const buckets = record?.field_assertions;
  const selected = record?.current_field_assertions;
  if (!isPlainObject(buckets) || !isPlainObject(selected)) return [];
  const out: Loose[] = [];
  for (const fieldId of Object.keys(selected)) {
    const entries = buckets[fieldId];
    if (!Array.isArray(entries)) continue;
    const valid = entries.filter(
      (item) => isPlainObject(item) && String(item.field_name ?? "").trim(),
    );
    if (!valid.length) continue;
    const selectedId = String(selected[fieldId] ?? "");
    out.push(
      (selectedId && valid.find((item) => String(item.assertion_id ?? "") === selectedId)) ||
        valid[valid.length - 1],
    );
  }
  return out;
}

// Mirrors `_declared_record_value`: the selected FieldAssertion is
// authoritative and a top-level projection is the fallback. `declared` is
// false when the Record says nothing about the field — which is not the same
// thing as a declared value.
function declaredRecordValue(
  record: Loose,
  fieldName: string,
): { value: unknown; declared: boolean } {
  if (isPlainObject(record?.field_assertions)) {
    for (const assertion of selectedAssertions(record)) {
      if (String(assertion.field_name ?? "") !== fieldName) continue;
      if (assertion.value_status === "confirmed_absent") return { value: null, declared: true };
      if (assertion.value_status === "present") return { value: assertion.value, declared: true };
      return { value: null, declared: true };
    }
  }
  if (Object.prototype.hasOwnProperty.call(record ?? {}, fieldName))
    return { value: record[fieldName], declared: true };
  return { value: null, declared: false };
}

/**
 * Resolve the documentary translation disclosure for one Record, mirroring
 * the backend contract exactly. Nothing is invented: a missing method stays
 * unknown, an undeclared translation status stays undeclared (status null —
 * omitted, not a state), and a contradiction between declarations is
 * surfaced as a visible issue instead of being silently resolved.
 */
export function translationDisclosure(record: Loose): TranslationDisclosure {
  const issues: string[] = [];
  const methodDeclared = declaredRecordValue(record, TRANSLATION_METHOD_FIELD);
  const flagDeclared = declaredRecordValue(record, TRANSLATION_FLAG_FIELD);

  let method: TranslationMethod | null = null;
  if (
    methodDeclared.declared &&
    methodDeclared.value !== null &&
    methodDeclared.value !== undefined
  ) {
    const candidate = typeof methodDeclared.value === "string" ? methodDeclared.value.trim() : "";
    if ((TRANSLATION_METHODS as readonly string[]).includes(candidate)) {
      method = candidate as TranslationMethod;
    } else {
      issues.push(
        `${TRANSLATION_METHOD_FIELD} value ${reprValue(methodDeclared.value)} is outside the ` +
          `disclosure vocabulary (${TRANSLATION_METHODS.join(", ")}); treated as unknown.`,
      );
    }
  }

  let flag: boolean | null = null;
  if (flagDeclared.declared && flagDeclared.value !== null && flagDeclared.value !== undefined) {
    if (typeof flagDeclared.value === "boolean") flag = flagDeclared.value;
    else
      issues.push(
        `${TRANSLATION_FLAG_FIELD} value ${reprValue(flagDeclared.value)} is not a boolean; ` +
          "treated as undeclared.",
      );
  }

  let status: TranslationStatus = null;
  if (method !== null) status = method;
  // "Not a translation" is a declaration of originality, not a guess.
  else if (flag === false) status = "original";
  else if (flag === true) status = "unknown";

  if (method === "original" && flag === true)
    issues.push(
      `declares ${TRANSLATION_METHOD_FIELD}='original' while also declaring ` +
        `${TRANSLATION_FLAG_FIELD}=true`,
    );
  if ((method === "human_translation" || method === "machine_translation") && flag === false)
    issues.push(
      `declares ${TRANSLATION_METHOD_FIELD}='${method}' while also declaring ` +
        `${TRANSLATION_FLAG_FIELD}=false`,
    );

  const references = {
    originalTitle: declaredRecordValue(record, "original_title").value,
    originalLanguage: declaredRecordValue(record, "original_language").value,
    translator: declaredRecordValue(record, "translator").value,
  };
  return {
    declared: methodDeclared.declared || flagDeclared.declared,
    method,
    status,
    translationFlag: flag,
    originalTitle: disclosureText(references.originalTitle),
    originalLanguage: disclosureText(references.originalLanguage),
    translator: disclosureText(references.translator),
    issues,
  };
}

/**
 * Whether a disclosure has anything human-visible: a resolvable state, or an
 * issue the contract could not silently drop. An undeclared Record renders
 * no disclosure instead of asserting originality or unknown.
 */
export function translationDisclosureVisible(disclosure: TranslationDisclosure): boolean {
  return disclosure.status !== null || disclosure.issues.length > 0;
}

/** Compact badge labels, one per resolvable contract state. */
export const TRANSLATION_STATUS_BADGE_KEYS: Record<Exclude<TranslationStatus, null>, string> = {
  original: "record.translation_badge_original",
  human_translation: "record.translation_badge_human",
  machine_translation: "record.translation_badge_machine",
  unknown: "record.translation_badge_unknown",
};

/** Full disclosure sentences, mirroring the contract's deterministic text. */
export const TRANSLATION_STATUS_TEXT_KEYS: Record<Exclude<TranslationStatus, null>, string> = {
  original: "record.translation_disclosure_original",
  human_translation: "record.translation_disclosure_human",
  machine_translation: "record.translation_disclosure_machine",
  unknown: "record.translation_disclosure_unknown",
};

export interface TranslationReferenceLine {
  key: string;
  values?: Record<string, string>;
}

/**
 * The declared original-reference lines, in the contract's order, rendered
 * only when the Record declares them — never invent attribution (D20's core
 * prohibition). A translator is named for a translation, never for a record
 * resolved as original, mirroring the contract's text renderer.
 */
export function translationReferenceLines(
  disclosure: TranslationDisclosure,
): TranslationReferenceLine[] {
  const lines: TranslationReferenceLine[] = [];
  if (disclosure.status && disclosure.status !== "original" && disclosure.translator)
    lines.push({
      key: "record.translation_disclosure_translator",
      values: { translator: disclosure.translator },
    });
  if (disclosure.originalTitle)
    lines.push({
      key: "record.translation_disclosure_original_title",
      values: { title: disclosure.originalTitle },
    });
  if (disclosure.originalLanguage)
    lines.push({
      key: "record.translation_disclosure_original_language",
      values: { language: disclosure.originalLanguage },
    });
  return lines;
}
