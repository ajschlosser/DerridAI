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
