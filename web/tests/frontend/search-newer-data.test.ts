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

// The reader-page contract is observed, not mocked: these tests mount the real
// SearchView with the real useNewerData composable on the app's shared query client, and
// drive the realtime side through a real RealtimeClient + data bridge over a fake socket.
// A banner that appears (or stays) here traveled the same path a server frame takes in
// the browser.
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";
import { RealtimeClient, type SocketLike } from "../../src/realtime/client";
import { startDataBridge } from "../../src/realtime/dataBridge";

const runtime = vi.hoisted(() => ({
  getSearchWorkspaceSnapshot: vi.fn(),
  runSearchWorkspace: vi.fn(),
  setSearchScope: vi.fn(),
  restoreSearchViewFromHref: vi.fn(),
  updateSearchQuery: vi.fn(),
  setSearchQueryDraft: vi.fn(),
  setSearchMmrOptions: vi.fn(),
  setSearchStore: vi.fn(),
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

import SearchView from "../../src/views/SearchView.vue";
import { useAuthStore } from "../../src/stores/auth";
import { corpusState, createCorpusState } from "../../src/state/workspaceState";

class FakeSocket implements SocketLike {
  readyState = 1;
  sent: string[] = [];
  onopen: SocketLike["onopen"] = null;
  onmessage: SocketLike["onmessage"] = null;
  onclose: SocketLike["onclose"] = null;
  onerror: SocketLike["onerror"] = null;
  send(data: string) {
    this.sent.push(data);
  }
  close() {}
  push(frame: unknown) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
}

let socket: FakeSocket | null = null;
const cleanups: Array<() => void> = [];

/**
 * Start the realtime side of the harness. The connection.ready frame is deliberately
 * not pushed here: each test decides when the stream becomes ready relative to the
 * page's first read, because that ordering is exactly what the notice rules turn on.
 */
function startRealtime() {
  const created = new FakeSocket();
  socket = created;
  const client = new RealtimeClient({ createSocket: () => created });
  client.start();
  const stop = startDataBridge(client, queryClient);
  cleanups.push(() => stop());
  cleanups.push(() => client.stop());
  return created;
}

function streamReady() {
  socket?.push({
    type: "connection.ready",
    payload: {
      protocol_version: 1,
      connection_id: "c",
      last_event_id: 0,
      heartbeat_seconds: 20,
      idle_timeout_seconds: 60,
    },
  });
}

let changeSerial = 0;
function corpusChanged() {
  changeSerial += 1;
  socket?.push({
    type: "resource.changed",
    event_id: changeSerial,
    resource_type: "data",
    resource_id: "corpus_records",
    revision: changeSerial,
    timestamp: "2026-12-30T00:00:00Z",
    payload: { resource: "corpus_records" },
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

function snapshot(overrides: Record<string, unknown> = {}) {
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
  });
}

const bannerVisible = (wrapper: Awaited<ReturnType<typeof mountSearch>>) =>
  wrapper.find(".newer-data-banner").exists();

beforeEach(() => {
  vi.clearAllMocks();
  changeSerial = 0;
  Object.assign(corpusState, createCorpusState());
  localStorage.clear();
  runtime.getSearchWorkspaceSnapshot.mockResolvedValue(snapshot());
  runtime.getSearchShareHref.mockReturnValue("http://localhost/search");
  runtime.getShellSnapshot.mockReturnValue({});
  // jsdom does not implement smooth scrolling; the pagination handler calls it.
  vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(() => {});
});

afterEach(() => {
  for (const cleanup of cleanups.splice(0).reverse()) cleanup();
  socket = null;
  queryClient.clear();
  vi.restoreAllMocks();
});

describe("Search page newer-data notices", () => {
  it("shows no banner on an ordinary initial load, even when the bootstrap resync races the first read", async () => {
    // The first connection of a session invalidates every resource whether or not
    // anything changed. On a genuinely current, empty workspace that must not read
    // as "newer data is available".
    const read = deferred<ReturnType<typeof snapshot>>();
    runtime.getSearchWorkspaceSnapshot.mockReturnValueOnce(read.promise);
    startRealtime();
    const wrapper = await mountSearch();
    streamReady();
    read.resolve(snapshot());
    await flushPromises();

    expect(bannerVisible(wrapper)).toBe(false);
    wrapper.unmount();
  });

  it("raises the banner when a genuine change lands during the outstanding initial read", async () => {
    // The server captures the snapshot when it processes the read; a write that
    // commits afterwards is not in what the reader got, so its notice must survive
    // the completing read instead of being folded into it.
    const read = deferred<ReturnType<typeof snapshot>>();
    runtime.getSearchWorkspaceSnapshot.mockReturnValueOnce(read.promise);
    startRealtime();
    const wrapper = await mountSearch();
    streamReady();
    corpusChanged();
    read.resolve(snapshot());
    await flushPromises();

    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("clears the banner when an explicit Load newer read succeeds", async () => {
    startRealtime();
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    expect(runtime.getSearchWorkspaceSnapshot).toHaveBeenLastCalledWith({
      refresh: true,
      autoRun: true,
    });
    // Loaded scope re-derives the rows locally; there is no search to re-run.
    expect(runtime.runSearchWorkspace).not.toHaveBeenCalled();
    expect(bannerVisible(wrapper)).toBe(false);
    wrapper.unmount();
  });

  it("keeps the banner when a change lands during the Load newer refresh", async () => {
    startRealtime();
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    const refresh = deferred<ReturnType<typeof snapshot>>();
    runtime.getSearchWorkspaceSnapshot.mockReturnValueOnce(refresh.promise);
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();
    corpusChanged();
    refresh.resolve(snapshot());
    await flushPromises();

    // The refresh covered the notice that predated the click, but the change that
    // landed while it was in flight may postdate the snapshot: the notice stays.
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps the banner and its retry path when the Load newer refresh fails", async () => {
    startRealtime();
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    const failing = deferred<ReturnType<typeof snapshot>>();
    runtime.getSearchWorkspaceSnapshot.mockReturnValueOnce(failing.promise);
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();
    failing.reject(new Error("offline"));
    await flushPromises();

    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps a pending notice through local pagination", async () => {
    startRealtime();
    // A second page makes the pager render from the first read on.
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(snapshot({ pages: 2 }));
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    // Pagination re-projects what is already loaded; it is not an authoritative
    // read and must not acknowledge a notice it did not fetch.
    await wrapper.findAll(".search-pagination button")[1].trigger("click");
    await flushPromises();

    expect(runtime.getSearchWorkspaceSnapshot).toHaveBeenLastCalledWith({
      refresh: false,
      autoRun: false,
    });
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps a pending notice through a local query change", async () => {
    startRealtime();
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    // Typing re-projects the loaded rows through a debounced local read.
    vi.useFakeTimers();
    await wrapper.get("input[type='search']").setValue("hospitality");
    await vi.advanceTimersByTimeAsync(150);
    vi.useRealTimers();
    await flushPromises();

    expect(runtime.getSearchWorkspaceSnapshot).toHaveBeenLastCalledWith({
      refresh: false,
      autoRun: false,
    });
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  // In database scope the displayed results come from the reader's last search
  // run; the snapshot's store-list refresh does not repeat it. A "load newer"
  // that acknowledged without re-running the search dismissed the notice
  // without ever fetching the newer data it promised.
  function databaseSnapshot(overrides: Record<string, unknown> = {}) {
    return snapshot({
      scope: "database",
      search_has_run: true,
      query: "hospitality",
      method: "similarity",
      ...overrides,
    });
  }

  it("re-runs the reader's search before acknowledging a database-scope load newer", async () => {
    startRealtime();
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(databaseSnapshot());
    runtime.runSearchWorkspace.mockResolvedValue(databaseSnapshot());
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    // The re-run happens inside the acknowledging read's window, and the
    // snapshot read follows it.
    expect(runtime.runSearchWorkspace).toHaveBeenCalledWith({ silent: true });
    expect(runtime.getSearchWorkspaceSnapshot).toHaveBeenLastCalledWith({
      refresh: true,
      autoRun: true,
    });
    expect(bannerVisible(wrapper)).toBe(false);
    wrapper.unmount();
  });

  it("keeps the banner when the database-scope search re-run fails", async () => {
    startRealtime();
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(databaseSnapshot());
    runtime.runSearchWorkspace.mockResolvedValue(
      databaseSnapshot({ search_error: "the store is offline" }),
    );
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    // A failed re-run fetched nothing current: the notice stands.
    expect(runtime.runSearchWorkspace).toHaveBeenCalledTimes(1);
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps the banner when a database-scope load newer cannot re-run an emptied query", async () => {
    startRealtime();
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(
      databaseSnapshot({ query: "", search_has_run: true }),
    );
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    // The rows on screen still belong to the old query and were not re-fetched;
    // the read may not acknowledge them.
    expect(runtime.runSearchWorkspace).not.toHaveBeenCalled();
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("clears a database-scope banner when no search has run yet", async () => {
    startRealtime();
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(
      databaseSnapshot({ search_has_run: false, query: "" }),
    );
    const wrapper = await mountSearch();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    // Nothing on screen came from a search; the store-list refresh brought
    // the page's current state and any later search will be current.
    expect(runtime.runSearchWorkspace).not.toHaveBeenCalled();
    expect(bannerVisible(wrapper)).toBe(false);
    wrapper.unmount();
  });
});
