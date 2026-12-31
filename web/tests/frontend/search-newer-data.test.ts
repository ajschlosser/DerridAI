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
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";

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
  notifyToast: vi.fn(),
  getShellSnapshot: vi.fn(() => ({})),
}));
const newer = vi.hoisted(() => ({ acknowledge: vi.fn() }));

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
vi.mock("../../src/api/metadataSchemas", () => ({
  metadataSchemasApi: { list: vi.fn(async () => ({ items: [] })), get: vi.fn(async () => null) },
}));
vi.mock("../../src/composables/useNewerData", () => ({
  useNewerData: () => ({ hasNewer: { value: false }, acknowledge: newer.acknowledge }),
}));

import SearchView from "../../src/views/SearchView.vue";
import { useAuthStore } from "../../src/stores/auth";
import { corpusState, createCorpusState } from "../../src/state/workspaceState";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

function snapshot() {
  return {
    ready: true,
    is_researcher: false,
    scope: "loaded",
    query: "",
    method: "similarity",
    fetch_k: 100,
    lambda_mult: 0.7,
    advanced_open: false,
    stores: [{ name: "corpus", count: 0, filter_fields: [], schema_id: "" }],
    active_store: "corpus",
    has_database: true,
    has_loaded_records: false,
    total_loaded_records: 0,
    results: [],
    total: 0,
    page: 1,
    page_size: 50,
    pages: 1,
    layout: "compact",
    sort: { key: "__file", dir: 1 },
    columns: [],
    available_columns: [],
    facets: [],
    filters: [],
    filter_fields: [],
    filter_suggestions: {},
    selection_count: 0,
    selected_evidence_count: 0,
    loading: false,
    search_has_run: false,
    search_error: "",
    capabilities: {
      can_select: false,
      can_review: false,
      can_bulk_edit: false,
      can_manage_database: true,
      can_select_evidence: false,
    },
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
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(corpusState, createCorpusState());
  localStorage.clear();
  runtime.getSearchWorkspaceSnapshot.mockResolvedValue(snapshot());
  runtime.getSearchShareHref.mockReturnValue("http://localhost/search");
  runtime.getShellSnapshot.mockReturnValue({});
});

afterEach(() => queryClient.clear());

describe("Search page newer-data baseline", () => {
  // A build writes records while the page is still loading, so realtime
  // invalidations arrive mid-fetch. The fetch already contains those writes,
  // so a successful load must clear the notice instead of showing
  // "Newer data is available" over freshly loaded (possibly empty) data.
  it("acks invalidations that arrived while the initial load was in flight", async () => {
    const read = deferred<ReturnType<typeof snapshot>>();
    runtime.getSearchWorkspaceSnapshot.mockReturnValueOnce(read.promise);
    const wrapper = await mountSearch();
    await flushPromises();

    await queryClient.invalidateQueries({ queryKey: ["data", "corpus_records"] });
    expect(newer.acknowledge).not.toHaveBeenCalled();

    read.resolve(snapshot());
    await flushPromises();
    expect(newer.acknowledge).toHaveBeenCalled();
    wrapper.unmount();
  });

  it("keeps the notice when the load fails instead of acknowledging it", async () => {
    const read = deferred<ReturnType<typeof snapshot>>();
    runtime.getSearchWorkspaceSnapshot.mockReturnValueOnce(read.promise);
    const wrapper = await mountSearch();
    await flushPromises();

    read.reject(new Error("offline"));
    await flushPromises();
    expect(newer.acknowledge).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
