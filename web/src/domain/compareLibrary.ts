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

// The Compare library: an index for finding a workspace record from a search-record key, and the paste-side library
// records for record comparison. Moved verbatim from the legacy runtime; the runtime's state object and helpers are
// passed in as dependencies.
type Loose = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
/** Parameters of these legacy functions were never typed; they keep the shape their callers give them. */
type Any = any; // eslint-disable-line @typescript-eslint/no-explicit-any
/** A helper that still lives in the legacy runtime. */
type Fn = (...args: any[]) => any; // eslint-disable-line @typescript-eslint/no-explicit-any

/** The helpers that still live in the legacy runtime. */
type Helper =
  | "allRows"
  | "isResearcher"
  | "loadStorePage"
  | "memoCorpus"
  | "recordOptionLabel"
  | "refreshStores"
  | "researcherDbRecords";
type Deps = { state: Loose } & Record<Helper, Fn>;

export function createCompareLibrary(deps: Deps) {
  const {
    state,
    allRows,
    isResearcher,
    loadStorePage,
    memoCorpus,
    recordOptionLabel,
    refreshStores,
    researcherDbRecords,
  } = deps;
  function compareSearchIndex() {
    return memoCorpus("compare-search-index", () =>
      allRows().map(({ file, record, index }: Any) => {
        const labelText = recordOptionLabel(file, record, index);
        return {
          value: `${file.id}::${index}`,
          label: labelText,
          search: `${labelText} ${record.document_author || ""}`.toLocaleLowerCase(),
        };
      }),
    );
  }
  function lookupRecord(key: Any) {
    if (!key) return null;
    const [fid, i] = key.split("::");
    const f = state.files.find((x: Any) => x.id === fid);
    return f ? { file: f, index: +i, record: f.records[+i] } : null;
  }
  function getCompareLibrary() {
    if (isResearcher()) {
      return researcherDbRecords().map((record: Any) => {
        const id = String(record._chroma_id || record.record_id || "");
        const label = `${record.record_id || id} · ${record.work || ""}`;
        return {
          value: id,
          label,
          search: `${label} ${record.document_author || ""}`.toLocaleLowerCase(),
        };
      });
    }
    return compareSearchIndex();
  }
  function getCompareRecord(key: Any) {
    if (!key) return null;
    if (isResearcher()) {
      const record = researcherDbRecords().find(
        (item: Any) => String(item._chroma_id || item.record_id || "") === String(key),
      );
      if (!record) return null;
      const copy = { ...record };
      delete copy._chroma_id;
      delete copy._researcher_text_policy;
      return { record: copy, label: `${record.record_id || key} · ${record.work || ""}` };
    }
    const item = lookupRecord(key);
    if (!item?.record) return null;
    return { record: item.record, label: recordOptionLabel(item.file, item.record, item.index) };
  }
  async function ensureCompareLibrary(options: { strict?: boolean } = {}) {
    if (!isResearcher()) return getCompareLibrary();
    if (!state.activeStore) {
      try {
        await refreshStores();
      } catch (error) {
        // Best effort by default: the library can still be built from what is
        // loaded. A strict caller ("load newer") needs the failure: a library it
        // cannot establish as current must not clear the newer-data notice.
        if (options.strict) throw error;
      }
    }
    if (!state.storeRecords.length && state.activeStore) {
      state.storePageSize = Math.max(Number(state.storePageSize || 50), 100);
      try {
        await loadStorePage();
      } catch (error) {
        if (options.strict) throw error;
      }
    }
    return getCompareLibrary();
  }
  return {
    compareSearchIndex,
    lookupRecord,
    getCompareLibrary,
    getCompareRecord,
    ensureCompareLibrary,
  };
}
