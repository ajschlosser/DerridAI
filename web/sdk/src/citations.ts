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

import type { CitationResult, EvidenceRef, PublicationRecord, SourceSpan } from "./types";

type PageBound = string | number;

function recorded(value: unknown): value is PageBound {
  return value != null && value !== "";
}

function firstRecorded(values: unknown[]): PageBound | undefined {
  for (const value of values) {
    if (recorded(value)) return value;
  }
  return undefined;
}

function spanValue(span: SourceSpan, key: string): unknown {
  return (span as Record<string, unknown>)[key];
}

function firstSpanValue(spans: SourceSpan[] | undefined, key: string): unknown {
  for (const span of spans ?? []) {
    const value = spanValue(span, key);
    if (recorded(value)) return value;
  }
  return undefined;
}

/**
 * The recorded locator axes of one publication record (cELF remediation R24).
 *
 * Printed page labels, physical/PDF pages and audio seconds are distinct
 * coordinate systems; each axis is reported from the axes that recorded it
 * and never substituted by another. A record that declares nothing declares
 * no locator: the axes stay absent rather than being filled from a
 * differently-named key.
 */
function locatorAxes(record: PublicationRecord) {
  const spans = record.source_spans;
  const printedStart = firstRecorded([
    record.printed_page,
    firstSpanValue(spans, "printed_page"),
    firstSpanValue(spans, "printed_page_start"),
    firstSpanValue(spans, "printed_page_label"),
  ]);
  const printedEnd = firstRecorded([
    firstSpanValue(spans, "printed_page_end"),
    firstSpanValue(spans, "printed_page_label"),
  ]);
  const physicalStart = firstRecorded([
    record.page_start,
    record.page,
    firstSpanValue(spans, "physical_page"),
    firstSpanValue(spans, "physical_page_start"),
  ]);
  const physicalEnd = firstRecorded([record.page_end, firstSpanValue(spans, "physical_page_end")]);
  let timeStart: number | undefined;
  let timeEnd: number | undefined;
  for (const span of spans ?? []) {
    const start = spanValue(span, "time_start");
    const end = spanValue(span, "time_end");
    if (typeof start === "number" && Number.isFinite(start)) {
      timeStart = start;
      timeEnd = typeof end === "number" && Number.isFinite(end) ? end : undefined;
      break;
    }
  }
  return { printedStart, printedEnd, physicalStart, physicalEnd, timeStart, timeEnd };
}

export function formatCitation(record: PublicationRecord): CitationResult {
  const base = String(
    record.full_citation || record.citation || record.work || record.record_id || "",
  ).trim();
  const axes = locatorAxes(record);
  // The display citation renders the source's own pagination: printed page
  // labels when the record declares them, otherwise physical pages. Bounds
  // never cross axes — a printed label is never paired with a physical end.
  const start = axes.printedStart ?? axes.physicalStart;
  const end = axes.printedStart != null ? axes.printedEnd : axes.physicalEnd;
  let plain = base;
  if (start != null && !/\bp{1,2}\.\s*\d/i.test(base)) {
    plain =
      end != null && String(end) !== String(start)
        ? `${base}, pp. ${start}–${end}`
        : `${base}, p. ${start}`;
  }
  const kind =
    axes.printedStart != null
      ? "printed"
      : axes.physicalStart != null
        ? "physical"
        : axes.timeStart != null
          ? "time"
          : undefined;
  return {
    plain,
    locator: {
      recordId: String(record.record_id),
      ...(kind ? { kind } : {}),
      ...(axes.printedStart != null ? { printedPageStart: axes.printedStart } : {}),
      ...(axes.printedEnd != null ? { printedPageEnd: axes.printedEnd } : {}),
      ...(axes.physicalStart != null ? { physicalPageStart: axes.physicalStart } : {}),
      ...(axes.physicalEnd != null ? { physicalPageEnd: axes.physicalEnd } : {}),
      ...(axes.timeStart != null ? { timeStart: axes.timeStart } : {}),
      ...(axes.timeEnd != null ? { timeEnd: axes.timeEnd } : {}),
    },
  };
}

export function citationForEvidence(evidence: EvidenceRef): CitationResult {
  return {
    plain: evidence.citation,
    locator: {
      recordId: evidence.recordId,
    },
  };
}
