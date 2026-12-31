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
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";

// Safety net for the SearchView areas that had no coverage before the
// decomposition: saved views and recent searches (account-scoped browser
// storage), and the database column-width cluster (persisted widths, clamp
// bounds, pointer and keyboard resize). These tests pin behavior through the
// rendered view so the extraction commits can move the owning code without
// changing what the reviewer experiences.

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

// The admin user ids the account-scoped storage keys for user 1 ("admin:1").
const SAVED_KEY = "derridai.search.savedViews.v1.admin:1";
const RECENT_KEY = "derridai.search.recent.v1.admin:1";
// Column widths are a convenience shared across accounts, not scoped.
const WIDTHS_KEY = "derridai.search.columnWidths.v1";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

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
    stores: [{ name: "corpus", count: 2, filter_fields: [], schema_id: "" }],
    active_store: "corpus",
    has_database: true,
    has_loaded_records: true,
    total_loaded_records: 2,
    results: [result("R-1")],
    total: 1,
    page: 1,
    page_size: 50,
    pages: 1,
    layout: "compact",
    sort: { key: "__file", dir: 1 },
    columns: [{ key: "work", label: "Work" }],
    available_columns: [{ key: "work", label: "Work" }],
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
      can_select: false,
      can_review: false,
      can_bulk_edit: false,
      can_manage_database: true,
      can_select_evidence: false,
    },
    ...overrides,
  };
}

function databaseSnapshot(overrides: Record<string, unknown> = {}) {
  return snapshot({ scope: "database", query: "ancient", search_has_run: true, ...overrides });
}

function savedView(name: string, href: string, hoursAgo = 2) {
  const when = new Date(Date.now() - hoursAgo * 3_600_000).toISOString();
  return { id: `view-${name}`, name, href, created_at: when, updated_at: when };
}

function recentEntry(query: string, href: string, scope: "loaded" | "database" = "loaded") {
  return { id: `recent-${query}`, query, scope, href, created_at: new Date().toISOString() };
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

function headerButton(wrapper: Awaited<ReturnType<typeof mountSearch>>, label: string) {
  const button = wrapper.findAll("header button").find((item) => item.text().trim() === label);
  if (!button) throw new Error(`Header button "${label}" not found`);
  return button;
}

beforeAll(() => {
  // happy-dom does not implement the modal dialog behavior these dialogs use.
  HTMLDialogElement.prototype.showModal = function showModal() {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close() {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  };
});

// The debounced loaded-mode read commits the draft query to the workspace and
// the next snapshot echoes it back (applySnapshot copies next.query into the
// draft). The mock has to echo the last committed query the same way, or the
// draft would be reset before the delayed recent-search recording runs.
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
    snapshot({ query: committedQuery }),
  );
  runtime.getSearchShareHref.mockReturnValue("http://localhost/search");
  runtime.getShellSnapshot.mockReturnValue({});
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: vi.fn(async () => undefined) },
    configurable: true,
  });
});

describe("Saved views", () => {
  it("opens with the persisted views and focuses a control inside the dialog", async () => {
    localStorage.setItem(
      SAVED_KEY,
      JSON.stringify([savedView("Grammar", "/search?v=1"), savedView("Ethics", "/search?v=2")]),
    );
    const wrapper = await mountSearch();
    await flushPromises();

    await headerButton(wrapper, "Saved views").trigger("click");
    await flushPromises();

    const dialog = wrapper.get("dialog.search-views-dialog");
    expect(dialog.attributes("open")).toBeDefined();
    expect(dialog.text()).toContain("Grammar");
    expect(dialog.text()).toContain("Ethics");
    expect(dialog.element.contains(document.activeElement)).toBe(true);
    wrapper.unmount();
  });

  it("saves the current view under a trimmed name, closes, and reports success", async () => {
    const wrapper = await mountSearch();
    await flushPromises();

    await headerButton(wrapper, "Save view").trigger("click");
    await flushPromises();
    const dialog = wrapper.get("dialog.search-save-dialog");
    expect(dialog.attributes("open")).toBeDefined();
    expect(document.activeElement?.tagName).toBe("INPUT");

    await dialog.get("input").setValue("  Grammar  ");
    await dialog.get("form").trigger("submit");
    await flushPromises();

    const stored = JSON.parse(localStorage.getItem(SAVED_KEY) || "null");
    expect(stored).toHaveLength(1);
    expect(stored[0].name).toBe("Grammar");
    expect(stored[0].href).toBe("http://localhost/search");
    expect(Number.isNaN(new Date(stored[0].created_at).getTime())).toBe(false);
    expect(stored[0].created_at).toBe(stored[0].updated_at);
    expect(dialog.attributes("open")).toBeUndefined();
    expect(notifications.toast).toHaveBeenCalledWith("Search view saved", { tone: "success" });
    wrapper.unmount();
  });

  it("updates a same-named view case-insensitively and caps the list at 40", async () => {
    localStorage.setItem(
      SAVED_KEY,
      JSON.stringify(
        Array.from({ length: 40 }, (_, index) => savedView(`View ${index}`, `/search?v=${index}`)),
      ),
    );
    runtime.getSearchShareHref.mockReturnValue("http://localhost/search?v=new");
    const wrapper = await mountSearch();
    await flushPromises();

    // A case-variant of an existing name updates that entry instead of adding one.
    await headerButton(wrapper, "Save view").trigger("click");
    await flushPromises();
    const dialog = wrapper.get("dialog.search-save-dialog");
    await dialog.get("input").setValue("VIEW 0");
    await dialog.get("form").trigger("submit");
    await flushPromises();

    let stored = JSON.parse(localStorage.getItem(SAVED_KEY) || "[]");
    expect(stored).toHaveLength(40);
    expect(stored.filter((item: { name: string }) => item.name === "View 0")).toHaveLength(1);
    expect(stored[0].href).toBe("http://localhost/search?v=new");
    expect(stored[0].updated_at).not.toBe(savedView("View 0", "/search?v=0").updated_at);

    // One more save unshifts and the oldest entry falls off the 40-item cap.
    await headerButton(wrapper, "Save view").trigger("click");
    await flushPromises();
    await wrapper.get("dialog.search-save-dialog input").setValue("Brand New");
    await wrapper.get("dialog.search-save-dialog form").trigger("submit");
    await flushPromises();

    stored = JSON.parse(localStorage.getItem(SAVED_KEY) || "[]");
    expect(stored).toHaveLength(40);
    expect(stored[0].name).toBe("Brand New");
    expect(stored.some((item: { name: string }) => item.name === "View 39")).toBe(false);
    wrapper.unmount();
  });

  it("ignores an empty view name and keeps the dialog open", async () => {
    const wrapper = await mountSearch();
    await flushPromises();

    await headerButton(wrapper, "Save view").trigger("click");
    await flushPromises();
    const dialog = wrapper.get("dialog.search-save-dialog");
    await dialog.get("form").trigger("submit");
    await flushPromises();

    expect(localStorage.getItem(SAVED_KEY)).toBeNull();
    expect(dialog.attributes("open")).toBeDefined();
    expect(notifications.toast).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("deletes a saved view, persists the removal, and keeps the dialog open", async () => {
    localStorage.setItem(
      SAVED_KEY,
      JSON.stringify([savedView("Grammar", "/search?v=1"), savedView("Ethics", "/search?v=2")]),
    );
    const wrapper = await mountSearch();
    await flushPromises();

    await headerButton(wrapper, "Saved views").trigger("click");
    await flushPromises();
    const dialog = wrapper.get("dialog.search-views-dialog");
    await dialog.findAll(".btn.tiny.danger")[0].trigger("click");
    await flushPromises();

    expect(dialog.attributes("open")).toBeDefined();
    expect(dialog.text()).not.toContain("Grammar");
    expect(dialog.text()).toContain("Ethics");
    const stored = JSON.parse(localStorage.getItem(SAVED_KEY) || "[]");
    expect(stored).toHaveLength(1);
    expect(stored[0].name).toBe("Ethics");
    wrapper.unmount();
  });

  it("closes the views dialog on cancel", async () => {
    const wrapper = await mountSearch();
    await flushPromises();

    await headerButton(wrapper, "Saved views").trigger("click");
    await flushPromises();
    const dialog = wrapper.get("dialog.search-views-dialog");
    expect(dialog.attributes("open")).toBeDefined();

    await dialog.trigger("cancel");
    expect(dialog.attributes("open")).toBeUndefined();
    wrapper.unmount();
  });

  it("restores a saved view and drops the in-flight database search", async () => {
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(databaseSnapshot());
    localStorage.setItem(SAVED_KEY, JSON.stringify([savedView("Ancient", "/search?restore=1")]));
    const wrapper = await mountSearch();
    await flushPromises();

    const search = deferred<ReturnType<typeof snapshot>>();
    runtime.runSearchWorkspace.mockReturnValueOnce(search.promise);
    await wrapper.get("input[type='search']").setValue("ancient");
    await wrapper.get("form.search-command-row").trigger("submit");
    await flushPromises();
    expect(wrapper.get(".search-run-button").text()).toContain("Searching");

    await headerButton(wrapper, "Saved views").trigger("click");
    await flushPromises();
    runtime.restoreSearchViewFromHref.mockResolvedValueOnce(
      databaseSnapshot({
        query: "restored",
        results: [result("FRESH", { record: { record_id: "FRESH", work: "FRESH WORK" } })],
        columns: [{ key: "record_id", label: "Record" }],
      }),
    );
    await wrapper.get("dialog.search-views-dialog .search-view-open").trigger("click");
    await flushPromises();

    expect(runtime.restoreSearchViewFromHref).toHaveBeenCalledWith("/search?restore=1");
    expect(wrapper.find("dialog.search-views-dialog").attributes("open")).toBeUndefined();

    // The superseded search resolves late; its rows must not land and the
    // searching state must not stick.
    search.resolve(
      databaseSnapshot({
        query: "ancient",
        results: [result("STALE", { record: { record_id: "STALE", work: "STALE WORK" } })],
        columns: [{ key: "record_id", label: "Record" }],
      }),
    );
    await flushPromises();

    expect(wrapper.text()).toContain("FRESH");
    expect(wrapper.text()).not.toContain("STALE");
    expect(wrapper.get(".search-run-button").text()).not.toContain("Searching");
    expect(wrapper.find(".search-results-identity").exists()).toBe(false);
    wrapper.unmount();
  });

  it("copies the share link and reports a clipboard failure", async () => {
    const writeText = navigator.clipboard.writeText as ReturnType<typeof vi.fn>;
    const wrapper = await mountSearch();
    await flushPromises();

    await headerButton(wrapper, "Copy link").trigger("click");
    await flushPromises();
    expect(writeText).toHaveBeenCalledWith("http://localhost/search");
    expect(notifications.toast).toHaveBeenCalledWith("Shareable search link copied", {
      tone: "success",
    });

    notifications.toast.mockClear();
    writeText.mockRejectedValueOnce(new Error("clipboard denied"));
    await headerButton(wrapper, "Copy link").trigger("click");
    await flushPromises();
    expect(notifications.toast).toHaveBeenCalledWith("clipboard denied", { tone: "danger" });
    wrapper.unmount();
  });

  it("lists recent searches with their scope and the empty saved-views note", async () => {
    localStorage.setItem(
      RECENT_KEY,
      JSON.stringify([
        recentEntry("ancient", "http://localhost/search?q=1", "database"),
        recentEntry("hospitality", "http://localhost/search?q=2"),
      ]),
    );
    const wrapper = await mountSearch();
    await flushPromises();

    await headerButton(wrapper, "Saved views").trigger("click");
    await flushPromises();
    const dialog = wrapper.get("dialog.search-views-dialog");
    expect(dialog.text()).toContain("ancient");
    expect(dialog.text()).toContain("Corpus database");
    expect(dialog.text()).toContain("hospitality");
    expect(dialog.text()).toContain("Loaded records");
    expect(dialog.text()).toContain("No saved views yet.");
    wrapper.unmount();
  });
});

describe("Recent searches", () => {
  it("records after the debounce, newest first, deduplicated by link", async () => {
    vi.useFakeTimers();
    try {
      let hrefCount = 0;
      runtime.getSearchShareHref.mockImplementation(
        () => `http://localhost/search?q=${++hrefCount}`,
      );
      const wrapper = await mountSearch();
      await flushPromises();

      await wrapper.get("input[type='search']").setValue("hospitality");
      await vi.advanceTimersByTimeAsync(150);
      await flushPromises();
      await vi.advanceTimersByTimeAsync(650);
      await flushPromises();

      let stored = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
      expect(stored).toHaveLength(1);
      expect(stored[0].query).toBe("hospitality");
      expect(stored[0].scope).toBe("loaded");
      expect(stored[0].href).toBe("http://localhost/search?q=1");

      await wrapper.get("input[type='search']").setValue("différance");
      await vi.advanceTimersByTimeAsync(150);
      await flushPromises();
      await vi.advanceTimersByTimeAsync(650);
      await flushPromises();

      stored = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
      expect(stored).toHaveLength(2);
      expect(stored[0].query).toBe("différance");

      // A repeat of an earlier link replaces that entry instead of adding one.
      runtime.getSearchShareHref.mockReturnValue("http://localhost/search?q=1");
      await wrapper.get("input[type='search']").setValue("hospitality");
      await vi.advanceTimersByTimeAsync(150);
      await flushPromises();
      await vi.advanceTimersByTimeAsync(650);
      await flushPromises();

      stored = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
      expect(stored).toHaveLength(2);
      expect(stored[0].query).toBe("hospitality");
      expect(stored[1].query).toBe("différance");
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("skips empty queries without filters and caps the history at 12", async () => {
    localStorage.setItem(
      RECENT_KEY,
      JSON.stringify(
        Array.from({ length: 12 }, (_, index) =>
          recentEntry(`q${index}`, `http://localhost/search?q=${index}`),
        ),
      ),
    );
    vi.useFakeTimers();
    try {
      const wrapper = await mountSearch();
      await flushPromises();

      // A blank query with no filters records nothing.
      await wrapper.get("input[type='search']").setValue("   ");
      await vi.advanceTimersByTimeAsync(150);
      await flushPromises();
      await vi.advanceTimersByTimeAsync(650);
      await flushPromises();
      let stored = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
      expect(stored).toHaveLength(12);
      expect(stored[0].query).toBe("q0");

      // A real query lands on top and the oldest entry falls off the cap.
      await wrapper.get("input[type='search']").setValue("grammar");
      await vi.advanceTimersByTimeAsync(150);
      await flushPromises();
      await vi.advanceTimersByTimeAsync(650);
      await flushPromises();
      stored = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
      expect(stored).toHaveLength(12);
      expect(stored[0].query).toBe("grammar");
      expect(stored[1].query).toBe("q0");
      expect(stored.some((item: { query: string }) => item.query === "q11")).toBe(false);
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("Database column widths", () => {
  const columnSnapshot = () =>
    databaseSnapshot({
      columns: [
        { key: "work", label: "Work" },
        { key: "text", label: "Text" },
      ],
      available_columns: [
        { key: "work", label: "Work" },
        { key: "text", label: "Text" },
      ],
    });

  // findAll().find() loses the DOMWrapper narrowing, so the element access
  // goes through this cast helper.
  function thStyle(wrapper: Awaited<ReturnType<typeof mountSearch>>, label: string) {
    const th = wrapper
      .findAll(".search-results-table thead th")
      .find((item) => item.text().includes(label))!;
    return (th.element as HTMLElement).style;
  }

  it("restores stored widths and keeps the text column readable", async () => {
    localStorage.setItem(WIDTHS_KEY, JSON.stringify({ work: 300, text: 100 }));
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(columnSnapshot());
    const wrapper = await mountSearch();
    await flushPromises();

    const workStyle = thStyle(wrapper, "Work");
    const textStyle = thStyle(wrapper, "Text");
    expect(workStyle.width).toBe("300px");
    expect(workStyle.minWidth).toBe("300px");
    expect(workStyle.maxWidth).toBe("");
    expect(textStyle.width).toBe("100px");
    // The text column never shrinks below its readable floor.
    expect(textStyle.maxWidth).toBe("260px");
    wrapper.unmount();
  });

  it("ignores stored widths outside database mode", async () => {
    localStorage.setItem(WIDTHS_KEY, JSON.stringify({ work: 300 }));
    const wrapper = await mountSearch();
    await flushPromises();

    expect(thStyle(wrapper, "Work").width).toBe("");
    wrapper.unmount();
  });

  it("resizes with the keyboard in steps, clamps, and persists", async () => {
    localStorage.setItem(WIDTHS_KEY, JSON.stringify({ text: 5, work: 50 }));
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(columnSnapshot());
    const wrapper = await mountSearch();
    await flushPromises();

    const resizers = wrapper.findAll(".search-column-resizer");
    expect(resizers).toHaveLength(2);

    // Ordinary step: 12px, clamped to the 96px floor for ordinary columns.
    await resizers[0].trigger("keydown", { key: "ArrowLeft" });
    expect(JSON.parse(localStorage.getItem(WIDTHS_KEY) || "{}").work).toBe(96);
    expect(thStyle(wrapper, "Work").minWidth).toBe("96px");

    // Shift steps 40px; the text column clamps at its 260px floor.
    await resizers[1].trigger("keydown", { key: "ArrowRight", shiftKey: true });
    expect(JSON.parse(localStorage.getItem(WIDTHS_KEY) || "{}").text).toBe(260);
    expect(thStyle(wrapper, "Text").width).toBe("260px");

    // Keys other than the arrows do nothing.
    await resizers[1].trigger("keydown", { key: "ArrowUp" });
    expect(JSON.parse(localStorage.getItem(WIDTHS_KEY) || "{}").text).toBe(260);
    wrapper.unmount();
  });

  it("resizes with the pointer live and persists on release", async () => {
    const originalRect = Element.prototype.getBoundingClientRect;
    Element.prototype.getBoundingClientRect = () =>
      ({
        width: 300,
        height: 28,
        top: 0,
        left: 0,
        right: 300,
        bottom: 28,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      }) as DOMRect;
    try {
      runtime.getSearchWorkspaceSnapshot.mockResolvedValue(columnSnapshot());
      const wrapper = await mountSearch();
      await flushPromises();

      const resizer = wrapper.get(".search-column-resizer");
      const down = new Event("pointerdown", { bubbles: true, cancelable: true });
      Object.assign(down, { clientX: 300 });
      resizer.element.dispatchEvent(down);

      const move = new Event("pointermove");
      Object.assign(move, { clientX: 350 });
      window.dispatchEvent(move);
      await flushPromises();

      expect(thStyle(wrapper, "Work").width).toBe("350px");
      // Nothing is persisted while the pointer is still down.
      expect(localStorage.getItem(WIDTHS_KEY)).toBeNull();

      window.dispatchEvent(new Event("pointerup"));
      expect(JSON.parse(localStorage.getItem(WIDTHS_KEY) || "{}").work).toBe(350);
      wrapper.unmount();
    } finally {
      Element.prototype.getBoundingClientRect = originalRect;
    }
  });

  it("swallows browser-storage failures without breaking the workspace", async () => {
    localStorage.setItem(WIDTHS_KEY, JSON.stringify({ work: 50 }));
    runtime.getSearchWorkspaceSnapshot.mockResolvedValue(columnSnapshot());
    const setItem = vi.spyOn(localStorage, "setItem").mockImplementation(() => {
      throw new Error("quota exceeded");
    });
    try {
      const wrapper = await mountSearch();
      await flushPromises();

      // Column resize still works in memory; only the write-back fails.
      await wrapper.get(".search-column-resizer").trigger("keydown", { key: "ArrowLeft" });
      expect(thStyle(wrapper, "Work").minWidth).toBe("96px");

      // Saving a view still closes the dialog and reports success.
      await headerButton(wrapper, "Save view").trigger("click");
      await flushPromises();
      const dialog = wrapper.get("dialog.search-save-dialog");
      await dialog.get("input").setValue("Grammar");
      await dialog.get("form").trigger("submit");
      await flushPromises();
      expect(dialog.attributes("open")).toBeUndefined();
      expect(notifications.toast).toHaveBeenCalledWith("Search view saved", { tone: "success" });
      wrapper.unmount();
    } finally {
      setItem.mockRestore();
    }
  });
});
