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

import { describe, expect, it, vi } from "vitest";
import { createDbPresenceUpsert } from "../../src/domain/dbPresenceUpsert";

// The upsert queue over injected legacy-runtime helpers. The Chroma id rules
// matter: an identical id for two different records silently overwrites the
// first one (vector and audit entries alike), so ids must be distinct.
function makeDeps(overrides: Record<string, unknown> = {}) {
  return {
    state: {
      activeStore: "",
      upsertIgnored: {},
      files: [],
      upsertJobApplied: undefined,
      storePresence: undefined,
      upsertState: undefined,
    },
    corpusCache: { version: 1 },
    allRows: () => [],
    api: vi.fn(() => Promise.resolve({})),
    candidateChromaIds: () => [],
    corpusStoreExists: () => true,
    dbUnavailableReason: () => "",
    formatTimestamp: () => "",
    hasCorpusDb: () => true,
    localRecordKey: (file: { id: string }, index: number) => `${file.id}:${index}`,
    notifyVectorStoresChanged: () => undefined,
    persistPrefs: () => undefined,
    recordFingerprint: (record: { record_id?: string }) => `fp:${record?.record_id ?? ""}`,
    refreshOperationsPanelOnly: () => undefined,
    selectedReviewItems: () => [],
    startJobPolling: () => undefined,
    storeReceipt: () => null,
    syncJobProgressToasts: () => undefined,
    tr: (_key: string, fallback = "") => fallback,
    trf: (_key: string, fallback = "") => fallback,
    upsertAuditDelta: () => ({}),
    upsertRecordPayload: () => ({}),
    ...overrides,
  };
}

describe("db presence upsert Chroma ids", () => {
  it("gives every record without a record_id a distinct Chroma id", async () => {
    const file = {
      id: "f1",
      name: "f1.jsonl",
      records: [{ text: "a" }, { text: "b" }],
      dirty: new Set<number>(),
    };
    const rows = [
      { file, index: 0, record: file.records[0] },
      { file, index: 1, record: file.records[1] },
    ];
    const upsert = createDbPresenceUpsert(makeDeps() as never);
    const items = await upsert.buildUpsertItems(rows, "store");
    const ids = items.map((item: { chroma_id: string }) => item.chroma_id);
    expect(ids).toHaveLength(2);
    // Identical ids would make the second upsert overwrite the first record.
    expect(new Set(ids).size).toBe(2);
  });

  it("keeps record ids, and the file-prefixed collision form, for named records", async () => {
    const fileA = { id: "a", name: "a.jsonl", records: [{ record_id: "r1" }], dirty: new Set() };
    const fileB = { id: "b", name: "b.jsonl", records: [{ record_id: "r1" }], dirty: new Set() };
    const fileC = { id: "c", name: "c.jsonl", records: [{ record_id: "solo" }], dirty: new Set() };
    const rows = [
      { file: fileA, index: 0, record: fileA.records[0] },
      { file: fileB, index: 0, record: fileB.records[0] },
      { file: fileC, index: 0, record: fileC.records[0] },
    ];
    const upsert = createDbPresenceUpsert(makeDeps() as never);
    const items = await upsert.buildUpsertItems(rows, "store");
    expect(items.map((item: { chroma_id: string }) => item.chroma_id)).toEqual([
      "a::r1",
      "b::r1",
      "solo",
    ]);
  });

  it("gives distinct same-named files distinct fallback ids for records without a record_id", async () => {
    // Two uploads of different content may legitimately carry the same display
    // name (the import dedupes by content identity, not by name). A name-based
    // fallback would hand both records the same Chroma id, so the second sync
    // would overwrite the first one's vector and audit entries.
    const file1 = {
      id: "jsonl-aaaaaaaaaaaaaaaaaaaa",
      name: "records.jsonl",
      records: [{ text: "a" }],
      dirty: new Set<number>(),
    };
    const file2 = {
      id: "jsonl-bbbbbbbbbbbbbbbbbbbb",
      name: "records.jsonl",
      records: [{ text: "b" }],
      dirty: new Set<number>(),
    };
    const rows = [
      { file: file1, index: 0, record: file1.records[0] },
      { file: file2, index: 0, record: file2.records[0] },
    ];
    const upsert = createDbPresenceUpsert(makeDeps() as never);
    const items = await upsert.buildUpsertItems(rows, "store");
    const ids = items.map((item: { chroma_id: string }) => item.chroma_id);
    expect(new Set(ids).size).toBe(2);
    expect(ids).toEqual(["jsonl-aaaaaaaaaaaaaaaaaaaa::#0", "jsonl-bbbbbbbbbbbbbbbbbbbb::#0"]);
  });

  it("distinguishes a record_id shared by distinct same-named files by the file id", async () => {
    const file1 = {
      id: "jsonl-aaaaaaaaaaaaaaaaaaaa",
      name: "records.jsonl",
      records: [{ record_id: "r1" }],
      dirty: new Set<number>(),
    };
    const file2 = {
      id: "jsonl-bbbbbbbbbbbbbbbbbbbb",
      name: "records.jsonl",
      records: [{ record_id: "r1" }],
      dirty: new Set<number>(),
    };
    const rows = [
      { file: file1, index: 0, record: file1.records[0] },
      { file: file2, index: 0, record: file2.records[0] },
    ];
    const upsert = createDbPresenceUpsert(makeDeps() as never);
    const items = await upsert.buildUpsertItems(rows, "store");
    const ids = items.map((item: { chroma_id: string }) => item.chroma_id);
    expect(new Set(ids).size).toBe(2);
    expect(ids).toEqual(["jsonl-aaaaaaaaaaaaaaaaaaaa::r1", "jsonl-bbbbbbbbbbbbbbbbbbbb::r1"]);
  });

  it("keeps the receipt's Chroma id for a previously synced record", async () => {
    // The receipt owns the id after the first successful sync: even a legacy
    // name-based id must be reused verbatim so the resync updates the vector
    // that already exists instead of orphaning it.
    const file = {
      id: "f1",
      name: "records.jsonl",
      records: [{ text: "a" }],
      dirty: new Set<number>(),
    };
    const rows = [{ file, index: 0, record: file.records[0] }];
    const upsert = createDbPresenceUpsert(
      makeDeps({ storeReceipt: () => ({ chroma_id: "records.jsonl::#0" }) }) as never,
    );
    const items = await upsert.buildUpsertItems(rows, "store");
    expect(items.map((item: { chroma_id: string }) => item.chroma_id)).toEqual([
      "records.jsonl::#0",
    ]);
  });

  it("produces the same fallback ids when the same rows synchronize again", async () => {
    const file = {
      id: "f1",
      name: "records.jsonl",
      records: [{ text: "a" }, { record_id: "r1" }],
      dirty: new Set<number>(),
    };
    const rows = [
      { file, index: 0, record: file.records[0] },
      { file, index: 1, record: file.records[1] },
    ];
    const upsert = createDbPresenceUpsert(makeDeps() as never);
    const first = (await upsert.buildUpsertItems(rows, "store")).map(
      (item: { chroma_id: string }) => item.chroma_id,
    );
    const second = (await upsert.buildUpsertItems(rows, "store")).map(
      (item: { chroma_id: string }) => item.chroma_id,
    );
    expect(second).toEqual(first);
  });

  it("drops a removed row from the pending-upsert cache immediately", () => {
    const file = {
      id: "f2",
      name: "f2.jsonl",
      records: [{ record_id: "x" }, { record_id: "y" }],
      dirty: new Set([0, 1]),
    };
    const rows = [
      { file, index: 0, record: file.records[0] },
      { file, index: 1, record: file.records[1] },
    ];
    const state = {
      activeStore: "f2-cache-store",
      upsertIgnored: {} as Record<string, Record<string, string>>,
      files: [file],
      upsertJobApplied: undefined,
      storePresence: undefined,
      upsertState: undefined,
    };
    // The suppression GET rejects so the server-suppression refresh cannot
    // invalidate the cache for us; the POST (the removal itself) succeeds.
    const api = vi.fn((_path: string, options?: { method?: string }) =>
      options?.method === "POST" ? Promise.resolve({}) : Promise.reject(new Error("offline")),
    );
    const upsert = createDbPresenceUpsert(makeDeps({ state, allRows: () => rows, api }) as never);
    expect(upsert.pendingUpsertRows()).toHaveLength(2);
    upsert.removeFromUpsertQueue(rows[0]);
    // The queue listing must not keep serving the pre-removal snapshot from
    // its short-lived cache.
    expect(upsert.pendingUpsertRows()).toHaveLength(1);
    expect(state.upsertIgnored["f2-cache-store"]["f2:0"]).toBe("fp:x");
  });
});
