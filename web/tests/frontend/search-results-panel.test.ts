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

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";

// Pins the results panel's emit contract: every interactive intent the panel
// raises (sort, layout, page size, paging, selection, per-result actions,
// retry) must reach the same workspace command — with the same payload
// order — and trigger the same re-read it triggered before the panel became
// a component. The adversarial review of the extraction found no DOM test
// covered these paths, so a future refactor could break a payload order
// without a red test; these are the red tests.

const runtime = vi.hoisted(() => ({
  getSearchWorkspaceSnapshot: vi.fn(),
  runSearchWorkspace: vi.fn(),
  setSearchScope: vi.fn(),
  restoreSearchViewFromHref: vi.fn(),
  updateSearchQuery: vi.fn(),
  setSearchQueryDraft: vi.fn(),
  setSearchMmrOptions: vi.fn(),
  setSearchStore: vi.fn(),
  setSearchMethod: vi.fn(),
  setSearchLayout: vi.fn(),
  setSearchPageSize: vi.fn(),
  setSearchPage: vi.fn(),
  setSearchSort: vi.fn(),
  setSearchColumns: vi.fn(),
  setSearchAdvancedOpen: vi.fn(),
  toggleSearchFacet: vi.fn(),
  clearSearchFacetFilters: vi.fn(),
  clearSearchAllFilters: vi.fn(),
  addSearchAdvancedFilter: vi.fn(),
  removeSearchAdvancedFilter: vi.fn(),
  searchResultAction: vi.fn(),
  setSearchResultSelected: vi.fn(),
  setSearchPageSelected: vi.fn(),
  clearSearchSelection: vi.fn(),
  runSearchSelectionAction: vi.fn(),
  getSearchShareHref: vi.fn(() => "http://localhost/search"),
  invalidateSearchRequest: vi.fn(),
  getShellSnapshot: vi.fn(() => ({})),
}));

const notifications = vi.hoisted(() => ({ toast: vi.fn() }));

vi.mock("../../src/domain/sharedSearchWorkspace", () => ({ searchWorkspace: runtime }));
vi.mock("../../src/domain/sharedSearchQuery", () => ({
  setSearchQueryDraft: runtime.setSearchQueryDraft,
  updateSearchQuery: runtime.updateSearchQuery,
}));
vi.mock("../../src/domain/shellSnapshot", () => ({
  getShellSnapshot: (...args: unknown[]) =>
    (runtime.getShellSnapshot as (...a: unknown[]) => unknown)(...args),
}));
vi.mock("../../src/domain/appBootstrap", () => ({
  ...runtime,
  __v_isRef: false,
  __v_isReadonly: false,
  __v_isShallow: false,
  __v_skip: true,
  __v_raw: undefined,
}));
vi.mock("../../src/composables/notifications", () => ({ toast: notifications.toast }));
vi.mock("../../src/api/metadataSchemas", () => ({
  metadataSchemasApi: { list: vi.fn(async () => ({ items: [] })), get: vi.fn(async () => null) },
}));
vi.mock("../../src/composables/useNewerData", () => ({
  useNewerData: () => ({
    hasNewer: { value: false },
    beginRead: () => 0,
    acknowledgeRead: () => {},
  }),
}));

import SearchView from "../../src/views/SearchView.vue";
import { useAuthStore } from "../../src/stores/auth";
import { corpusState, createCorpusState } from "../../src/state/workspaceState";

function result(id: string, overrides: Record<string, unknown> = {}) {
  return {
    key: `workspace:${id}`,
    kind: "workspace",
    record_id: id,
    work: "Of Grammatology",
    page_span: "12",
    text: `passage ${id}`,
    record: { record_id: id, work: "Of Grammatology" },
    selected: false,
    evidence_selected: false,
    evidence_available: false,
    distance: null,
    similarity: null,
    mmr_score: null,
    match_reasons: [],
    ...overrides,
  };
}

// One fixture serves every test: a loaded-records table on page 2 of 3 with
// selectable rows, two sortable columns, and a second result that offers
// evidence. Overrides tune individual cases.
function panelSnapshot(overrides: Record<string, unknown> = {}) {
  return {
    ready: true,
    is_researcher: false,
    scope: "loaded",
    query: "",
    method: "similarity",
    fetch_k: 100,
    lambda_mult: 0.7,
    advanced_open: false,
    stores: [{ name: "corpus", count: 2, filter_fields: [], schema_id: "" }],
    active_store: "corpus",
    has_database: true,
    has_loaded_records: true,
    total_loaded_records: 2,
    results: [result("R-1"), result("R-2", { evidence_available: true })],
    total: 2,
    page: 2,
    page_size: 50,
    pages: 3,
    layout: "compact",
    sort: { key: "work", dir: 1 },
    columns: [
      { key: "work", label: "Work" },
      { key: "page_start", label: "Page" },
    ],
    available_columns: [
      { key: "work", label: "Work" },
      { key: "page_start", label: "Page" },
    ],
    facets: [],
    filters: [],
    filter_fields: [{ key: "work", label: "Work" }],
    filter_suggestions: {},
    selection_count: 0,
    selected_evidence_count: 0,
    loading: false,
    search_has_run: true,
    search_error: "",
    capabilities: {
      can_select: true,
      can_review: false,
      can_bulk_edit: false,
      can_manage_database: true,
      can_select_evidence: false,
    },
    ...overrides,
  };
}

const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: "/search", name: "search", component: SearchView },
    { path: "/", component: { template: "<div/>" } },
  ],
});

async function mountSearch() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.user = { id: 1, username: "u", role: "admin", capabilities: [] } as never;
  await router.push("/search");
  await router.isReady();
  return mount(SearchView, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  });
}

// The debounced loaded-mode read commits the draft query and the next
// snapshot echoes it back; the mock has to echo the last committed query the
// same way the workspace does.
let committedQuery = "";

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(corpusState, createCorpusState());
  localStorage.clear();
  committedQuery = "";
  runtime.updateSearchQuery.mockImplementation((value: string) => {
    committedQuery = value;
  });
  runtime.getSearchWorkspaceSnapshot.mockImplementation(async () =>
    panelSnapshot({ query: committedQuery }),
  );
  runtime.getSearchShareHref.mockReturnValue("http://localhost/search");
  runtime.getShellSnapshot.mockReturnValue({});
});

describe("results panel intents", () => {
  it("sorts by a column header and re-reads without refreshing or auto-running", async () => {
    const wrapper = await mountSearch();
    await flushPromises();
    const before = runtime.getSearchWorkspaceSnapshot.mock.calls.length;

    // "Page" is not the active sort column, so its header button carries no arrow.
    const header = wrapper
      .findAll("button.search-sort-header")
      .find((item) => item.text().trim() === "Page");
    expect(header).toBeDefined();
    await header!.trigger("click");
    await flushPromises();

    expect(runtime.setSearchSort).toHaveBeenCalledWith("page_start");
    expect(runtime.getSearchWorkspaceSnapshot.mock.calls.length).toBe(before + 1);
    expect(runtime.getSearchWorkspaceSnapshot.mock.calls.at(-1)?.[0]).toEqual({
      refresh: false,
      autoRun: false,
    });
    wrapper.unmount();
  });

  it("switches the result layout from the layout switcher", async () => {
    const wrapper = await mountSearch();
    await flushPromises();

    const cards = wrapper
      .findAll(".search-layout-switcher button")
      .find((item) => item.text().trim() === "Cards");
    expect(cards).toBeDefined();
    await cards!.trigger("click");
    await flushPromises();

    expect(runtime.setSearchLayout).toHaveBeenCalledWith("cards");
    wrapper.unmount();
  });

  it("changes the page size from the results-per-page select", async () => {
    const wrapper = await mountSearch();
    await flushPromises();

    await wrapper.get("label.search-page-size select").setValue("100");
    await flushPromises();

    expect(runtime.setSearchPageSize).toHaveBeenCalledWith(100);
    wrapper.unmount();
  });

  it("pages forward, scrolls the results panel into view, and re-reads", async () => {
    // A holder object keeps the spy's capture visible to the assertions;
    // a plain `let` would be type-narrowed to its initial value.
    const scrollState: { target: Element | null } = { target: null };
    const scrollSpy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function (
      this: Element,
    ) {
      scrollState.target = this;
    });
    const wrapper = await mountSearch();
    await flushPromises();

    // Page 2 of 3: both pagination buttons are enabled; the last is "next".
    const buttons = wrapper.findAll(".search-pagination button");
    expect(buttons.length).toBe(2);
    await buttons[1]!.trigger("click");
    await flushPromises();

    expect(runtime.setSearchPage).toHaveBeenCalledWith(3);
    expect(scrollState.target?.classList.contains("search-results-panel")).toBe(true);
    scrollSpy.mockRestore();
    wrapper.unmount();
  });

  it("toggles a result's selection by its key", async () => {
    const wrapper = await mountSearch();
    await flushPromises();

    await wrapper.get("td.search-select-column input").setValue(true);
    await flushPromises();

    expect(runtime.setSearchResultSelected).toHaveBeenCalledWith("workspace:R-1", true);
    wrapper.unmount();
  });

  it("selects the whole page by the workspace result keys, in order", async () => {
    const wrapper = await mountSearch();
    await flushPromises();

    await wrapper.get("th.search-select-column input").setValue(true);
    await flushPromises();

    expect(runtime.setSearchPageSelected).toHaveBeenCalledWith(
      ["workspace:R-1", "workspace:R-2"],
      true,
    );
    wrapper.unmount();
  });

  it("runs the evidence action and re-reads for it", async () => {
    const wrapper = await mountSearch();
    await flushPromises();
    const before = runtime.getSearchWorkspaceSnapshot.mock.calls.length;

    // The second result offers evidence; its button reads "Add to evidence".
    const evidence = wrapper
      .findAll("tbody tr")
      .at(1)!
      .findAll(".search-record-actions button")
      .find((item) => item.text().trim() === "Add to evidence");
    expect(evidence).toBeDefined();
    await evidence!.trigger("click");
    await flushPromises();

    expect(runtime.searchResultAction).toHaveBeenCalledWith("workspace:R-2", "evidence");
    expect(runtime.getSearchWorkspaceSnapshot.mock.calls.length).toBe(before + 1);
    wrapper.unmount();
  });

  it("opens a result without re-reading the workspace", async () => {
    const wrapper = await mountSearch();
    await flushPromises();
    const before = runtime.getSearchWorkspaceSnapshot.mock.calls.length;

    const open = wrapper
      .findAll("tbody tr")
      .at(0)!
      .findAll(".search-record-actions button")
      .find((item) => item.text().trim() === "Open");
    expect(open).toBeDefined();
    await open!.trigger("click");
    await flushPromises();

    expect(runtime.searchResultAction).toHaveBeenCalledWith("workspace:R-1", "open");
    // "open" is not evidence or select, so the workspace must not be re-read.
    expect(runtime.getSearchWorkspaceSnapshot.mock.calls.length).toBe(before);
    wrapper.unmount();
  });

  it("retries a failed database search from the error banner", async () => {
    runtime.getSearchWorkspaceSnapshot.mockImplementation(async () =>
      panelSnapshot({
        scope: "database",
        query: "différance",
        search_has_run: true,
        search_error: "the corpus database is unreachable",
        results: [],
        total: 0,
      }),
    );
    runtime.runSearchWorkspace.mockImplementation(async () => panelSnapshot({ scope: "database" }));
    const wrapper = await mountSearch();
    await flushPromises();

    // The failure replaces the count, and the banner names the failure and offers a retry.
    const banner = wrapper.get(".search-results-status");
    expect(banner.text()).toContain("The search could not be completed");
    expect(banner.text()).toContain("the corpus database is unreachable");
    const retry = banner.get("button");
    expect(retry.text().trim()).toBe("Retry");
    await retry.trigger("click");
    await flushPromises();

    expect(runtime.runSearchWorkspace).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });
});
