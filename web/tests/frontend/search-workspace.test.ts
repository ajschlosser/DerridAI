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

import { beforeEach, describe, expect, it, vi } from "vitest";
import { createSearchWorkspace } from "../../src/domain/searchWorkspace";
import { createRuntimeState } from "../../src/state/runtimeState";

// The Search workspace commands set fields on the runtime state, save preferences and sync the URL. The view-level
// behavior is covered by the legacy baseline's search scenarios; these pin the commands themselves.
function setup() {
  const state = createRuntimeState() as unknown as Record<string, any>;
  const calls: string[] = [];
  // Every helper the workspace destructures is a spy; the three that matter here also record their order.
  const deps = new Proxy(
    { state },
    {
      get: (target, name: string) => {
        if (name in target) return (target as Record<string, unknown>)[name];
        return vi.fn(() => {
          if (name.startsWith("persist") || name === "syncUrl" || name === "refreshShell")
            calls.push(name);
        });
      },
    },
  );
  const workspace = createSearchWorkspace(deps as never) as Record<
    string,
    (...args: unknown[]) => unknown
  >;
  return { state, calls, workspace };
}

describe("search workspace commands", () => {
  let ctx: ReturnType<typeof setup>;
  beforeEach(() => {
    ctx = setup();
  });

  it("sets the query, returns to page one, saves and syncs the URL", () => {
    ctx.state.globalPage = 4;
    expect(ctx.workspace.updateSearchQuery("  hospitality")).toBe("  hospitality");
    expect(ctx.state.globalSearch).toBe("  hospitality");
    expect(ctx.state.globalPage).toBe(1);
    expect(ctx.calls).toEqual(["persistSearchPreferences", "syncUrl"]);
  });

  it("persists page size in list and search domains without a workspace snapshot", () => {
    ctx.workspace.setSearchPageSize(250);

    expect(ctx.state.pageSize).toBe(250);
    expect(ctx.state.globalPage).toBe(1);
    expect(ctx.calls).toEqual(["persistListPreferences", "persistSearchPreferences", "syncUrl"]);
    expect(ctx.calls).not.toContain("persistPrefs");
  });

  it("never sets a page below one", () => {
    ctx.workspace.setSearchPage(-3);
    expect(ctx.state.globalPage).toBe(1);
    ctx.workspace.setSearchPage("7");
    expect(ctx.state.globalPage).toBe(7);
  });

  it("toggles a facet value on and off", () => {
    ctx.workspace.toggleSearchFacet("topics", "text");
    expect(ctx.state.searchFacetFilters).toEqual({ topics: ["text"] });
    ctx.workspace.toggleSearchFacet("topics", "sign");
    expect(ctx.state.searchFacetFilters).toEqual({ topics: ["text", "sign"] });
    ctx.workspace.toggleSearchFacet("topics", "text");
    ctx.workspace.toggleSearchFacet("topics", "sign");
    expect(ctx.state.searchFacetFilters).toEqual({});
  });

  it("validates custom advanced filters by schema field kind rather than field name", () => {
    ctx.state.globalSearchMode = "traditional";

    ctx.workspace.addSearchAdvancedFilter({
      field: "conceptual_score",
      op: "gte",
      value: "0.7",
      kind: "number",
    });
    ctx.workspace.addSearchAdvancedFilter({
      field: "motifs",
      op: "has",
      value: "trace",
      kind: "list",
    });
    ctx.workspace.addSearchAdvancedFilter({
      field: "conceptual_score",
      op: "has",
      value: "invalid-for-number",
      kind: "number",
    });

    expect(
      ctx.state.globalFilters.map((filter: Record<string, unknown>) => ({
        field: filter.field,
        op: filter.op,
        value: filter.value,
      })),
    ).toEqual([
      { field: "conceptual_score", op: "gte", value: "0.7" },
      { field: "motifs", op: "has", value: "trace" },
      { field: "conceptual_score", op: "eq", value: "invalid-for-number" },
    ]);
  });

  it("clears every filter and any database results", () => {
    ctx.state.searchFacetFilters = { topics: ["a"] };
    ctx.state.globalFilters = [{ id: "1" }];
    ctx.state.dbSearchWhere = { speaker: "x" };
    ctx.state.storeSearchResults = [{ id: "r" }];
    ctx.workspace.clearSearchAllFilters();
    expect(ctx.state.searchFacetFilters).toEqual({});
    expect(ctx.state.globalFilters).toEqual([]);
    expect(ctx.state.dbSearchWhere).toEqual({});
    expect(ctx.state.storeSearchResults).toEqual([]);
    expect(ctx.state.globalPage).toBe(1);
  });

  it("ignores a stale database search response when a newer run is in flight", async () => {
    const state = createRuntimeState() as unknown as Record<string, any>;
    state.globalSearchMode = "database";
    state.activeStore = "store1";
    state.globalSearch = "hospitality";
    state.reviewSelection = new Set();
    const gates: Array<(value: unknown) => void> = [];
    const api = vi.fn(
      (_path: string, options: RequestInit) =>
        new Promise((resolve) => {
          gates.push(resolve as (value: unknown) => void);
          void options;
        }),
    );
    const deps = new Proxy(
      {
        state,
        api,
        refreshStores: vi.fn(async () => undefined),
        recordStores: vi.fn(() => [{ name: "store1" }]),
        dbSearchWhere: vi.fn(() => ({})),
        canAccessPage: vi.fn(() => true),
        isResearcher: vi.fn(() => false),
        label: vi.fn((key: string) => key),
        tr: vi.fn((_key: string, fallback = "") => fallback),
        searchRecordMatchesFacets: vi.fn(() => true),
        buildSearchFacets: vi.fn(() => []),
        searchSuggestions: vi.fn(() => []),
        dbSearchFilterDescriptors: vi.fn(() => []),
        getTableColumns: vi.fn(() => []),
        searchColumnOptions: vi.fn((value: unknown) => value),
        tableAvailableFields: vi.fn(() => []),
        selectedEvidenceEntries: vi.fn(() => []),
        persistSearchPreferences: vi.fn(),
        syncUrl: vi.fn(),
      },
      {
        get: (target: Record<string, unknown>, name: string) =>
          name in target ? target[name] : vi.fn(() => undefined),
      },
    );
    const workspace = createSearchWorkspace(deps as never) as unknown as Record<
      string,
      (...args: unknown[]) => Promise<unknown>
    >;

    const first = workspace.runSearchWorkspace({ silent: true });
    const second = workspace.runSearchWorkspace({ silent: true });
    for (let i = 0; i < 8; i += 1) await Promise.resolve(); // both requests reach the API
    expect(api).toHaveBeenCalledTimes(2);
    expect(state.storeSearchLoading).toBe(true);

    // The newer query's response arrives first, then the stale one resolves.
    gates[1]?.({ results: [{ record: { record_id: "new", text: "n" } }] });
    await second;
    expect(state.storeSearchResults).toEqual([{ record: { record_id: "new", text: "n" } }]);

    gates[0]?.({ results: [{ record: { record_id: "old", text: "o" } }] });
    await first;
    // The stale response must not overwrite the newer results or the loading flag.
    expect(state.storeSearchResults).toEqual([{ record: { record_id: "new", text: "n" } }]);
    expect(state.storeSearchLoading).toBe(false);
  });
});

// A context change (collection, method, scope, filters, restored view) that clears the results
// without submitting a new search must still invalidate an in-flight request: its response
// describes a search the user has moved past.
function setupSearchRun(overrides: Record<string, unknown> = {}) {
  const state = createRuntimeState() as unknown as Record<string, any>;
  state.globalSearchMode = "database";
  state.activeStore = "store1";
  state.globalSearch = "hospitality";
  state.reviewSelection = new Set();
  const gates: Array<[(value: unknown) => void, (error: unknown) => void]> = [];
  const api = vi.fn(
    (_path: string, _options: RequestInit) =>
      new Promise((resolve, reject) => {
        gates.push([resolve, reject]);
      }),
  );
  const deps = new Proxy(
    {
      state,
      api,
      refreshStores: vi.fn(async () => undefined),
      recordStores: vi.fn(() => [{ name: "store1" }, { name: "store2" }]),
      dbSearchWhere: vi.fn(() => ({})),
      canAccessPage: vi.fn(() => true),
      isResearcher: vi.fn(() => false),
      label: vi.fn((key: string) => key),
      tr: vi.fn((_key: string, fallback = "") => fallback),
      searchRecordMatchesFacets: vi.fn(() => true),
      buildSearchFacets: vi.fn(() => []),
      searchSuggestions: vi.fn(() => []),
      dbSearchFilterDescriptors: vi.fn(() => []),
      getTableColumns: vi.fn(() => []),
      searchColumnOptions: vi.fn((value: unknown) => value),
      tableAvailableFields: vi.fn(() => []),
      selectedEvidenceEntries: vi.fn(() => []),
      persistSearchPreferences: vi.fn(),
      syncUrl: vi.fn(),
      ...overrides,
    },
    {
      get: (target: Record<string, unknown>, name: string) =>
        name in target ? target[name] : vi.fn(() => undefined),
    },
  );
  const workspace = createSearchWorkspace(deps as never) as unknown as Record<
    string,
    (...args: unknown[]) => Promise<unknown>
  >;
  return { state, workspace, api, gates };
}

async function flushMicrotasks() {
  for (let i = 0; i < 8; i += 1) await Promise.resolve();
}

describe("search context changes invalidate in-flight searches", () => {
  it("drops the response of a search whose collection was switched mid-flight", async () => {
    const { state, workspace, api, gates } = setupSearchRun();
    const run = workspace.runSearchWorkspace({ silent: true });
    await flushMicrotasks();
    expect(api).toHaveBeenCalledTimes(1);
    expect(state.storeSearchLoading).toBe(true);

    // Switch collections without submitting another search.
    workspace.setSearchStore("store2");
    // No request is in flight anymore, so the busy indicator must stop at the switch.
    expect(state.storeSearchLoading).toBe(false);

    gates[0][0]({ results: [{ record: { record_id: "from-store1", text: "o" } }] });
    await run;
    expect(state.storeSearchResults).toEqual([]);
    expect(state.searchDatabaseRan).toBe(false);
    expect(state.storeSearchError).toBe("");
    expect(state.storeSearchLoading).toBe(false);
  });

  it("does not surface the error of a search whose context changed mid-flight", async () => {
    const { state, workspace, gates } = setupSearchRun();
    const run = workspace.runSearchWorkspace({ silent: true });
    await flushMicrotasks();
    workspace.setSearchStore("store2");
    gates[0][1](new Error("collection A exploded"));
    await run;
    // The failure belongs to the collection the user left; the new context stays clean.
    expect(state.storeSearchError).toBe("");
    expect(state.storeSearchResults).toEqual([]);
  });

  it("drops the response of a search cleared by removing all filters", async () => {
    const { state, workspace, gates } = setupSearchRun();
    const run = workspace.runSearchWorkspace({ silent: true });
    await flushMicrotasks();
    workspace.clearSearchAllFilters();
    expect(state.storeSearchLoading).toBe(false);
    gates[0][0]({ results: [{ record: { record_id: "stale", text: "o" } }] });
    await run;
    expect(state.storeSearchResults).toEqual([]);
  });

  it("drops the response of a search whose method changed mid-flight", async () => {
    const { state, workspace, gates } = setupSearchRun();
    const run = workspace.runSearchWorkspace({ silent: true });
    await flushMicrotasks();
    workspace.setSearchMethod("mmr");
    expect(state.dbSearchMethod).toBe("mmr");
    expect(state.storeSearchLoading).toBe(false);
    gates[0][0]({ results: [{ record: { record_id: "stale", text: "o" } }] });
    await run;
    expect(state.storeSearchResults).toEqual([]);
  });

  it("drops the response of a search whose scope changed mid-flight", async () => {
    const { state, workspace, gates } = setupSearchRun({
      allRows: vi.fn(() => []),
      refreshPresenceForRows: vi.fn(async () => undefined),
    });
    const run = workspace.runSearchWorkspace({ silent: true });
    await flushMicrotasks();
    await workspace.setSearchScope("traditional");
    expect(state.globalSearchMode).toBe("traditional");
    expect(state.storeSearchLoading).toBe(false);
    gates[0][0]({ results: [{ record: { record_id: "stale", text: "o" } }] });
    await run;
    // The database results must not reappear in state after the scope move.
    expect(state.storeSearchResults).toEqual([]);
  });

  it("drops the response of a search orphaned by a restored view", async () => {
    const { state, workspace, gates } = setupSearchRun();
    const run = workspace.runSearchWorkspace({ silent: true });
    await flushMicrotasks();
    state.globalSearch = "";
    await workspace.restoreSearchViewFromHref("http://localhost/search?store=store2");
    expect(state.activeStore).toBe("store2");
    expect(state.storeSearchLoading).toBe(false);
    gates[0][0]({ results: [{ record: { record_id: "stale", text: "o" } }] });
    await run;
    expect(state.storeSearchResults).toEqual([]);
  });

  it("still writes the results of a search that completes without a context change", async () => {
    const { state, workspace, gates } = setupSearchRun();
    const run = workspace.runSearchWorkspace({ silent: true });
    await flushMicrotasks();
    gates[0][0]({ results: [{ record: { record_id: "fresh", text: "n" } }] });
    await run;
    expect(state.storeSearchResults).toEqual([{ record: { record_id: "fresh", text: "n" } }]);
    expect(state.searchDatabaseRan).toBe(true);
    expect(state.storeSearchLoading).toBe(false);
  });
});
