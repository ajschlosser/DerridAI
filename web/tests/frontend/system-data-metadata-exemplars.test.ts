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
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { routerPush, routerReplace, routeQuery } = vi.hoisted(() => ({
  routerPush: vi.fn(),
  routerReplace: vi.fn(),
  routeQuery: {} as Record<string, string>,
}));

vi.mock("vue-router", () => ({
  useRoute: () => ({ query: routeQuery }),
  useRouter: () => ({ push: routerPush, replace: routerReplace }),
}));

import { systemApi } from "../../src/api/system";
import SystemDataMetadataExamples from "../../src/components/system-data/SystemDataMetadataExamples.vue";
import { useI18nStore } from "../../src/stores/i18n";

describe("System Data metadata examples", () => {
  beforeEach(() => {
    queryClient.clear();
    queryClient.setDefaultOptions({ queries: { retry: false } });
    setActivePinia(createPinia());
    vi.restoreAllMocks();
    routerPush.mockReset();
    routerReplace.mockReset();
    for (const key of Object.keys(routeQuery)) delete routeQuery[key];
    useI18nStore().dictionary = {};
    vi.spyOn(systemApi, "systemMetadataExemplars").mockResolvedValue({
      exists: true,
      count: 1,
      limit: 25,
      offset: 0,
      facets: {
        fields: ["position_holder"],
        kinds: ["positive"],
        languages: ["en"],
        scopes: ["build-1"],
        schemas: ["derrida"],
      },
      rows: [
        {
          exemplar_id: "mex-1",
          scope_id: "build-1",
          record_id: "record-1",
          record_revision: 4,
          source_document_id: "asset-1",
          field_name: "position_holder",
          field_value: "Levinas",
          kind: "positive",
          assertion_status: "human_confirmed",
          schema_id: "derrida",
          schema_version: "v7",
          language: "en",
          region_type: "main_text",
          evidence_hash: "abc123",
          evidence_block_ids: ["b2"],
          context_text: "For Levinas, responsibility precedes freedom.",
        },
      ],
    });
  });

  it("renders field/value first and reveals exact provenance details", async () => {
    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
      attachTo: document.body,
    });
    await flushPromises();

    expect(wrapper.text()).toContain("position_holder");
    expect(wrapper.text()).toContain("Levinas");
    expect(wrapper.text()).toContain("record-1");

    await wrapper.get(".example-row").trigger("click");
    expect(wrapper.text()).toContain("human_confirmed");
    expect(wrapper.text()).toContain("build-1");
    expect(wrapper.text()).toContain("b2");
    expect(wrapper.text()).toContain("abc123");
    expect(wrapper.text()).toContain("For Levinas, responsibility precedes freedom.");

    wrapper.unmount();
  });

  it("retains reviewed exemplars during a same-filter refresh failure", async () => {
    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();
    expect(wrapper.text()).toContain("Levinas");

    let rejectRefresh!: (reason?: unknown) => void;
    vi.mocked(systemApi.systemMetadataExemplars).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          rejectRefresh = reject;
        }),
    );
    await wrapper.get("form.filters").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).toContain("Levinas");
    expect(wrapper.text()).toContain("Updating");

    rejectRefresh(new Error("exemplar projection offline"));
    await flushPromises();

    expect(wrapper.text()).toContain("Levinas");
    expect(wrapper.text()).toContain("exemplar projection offline");
    expect(wrapper.text()).not.toContain("no examples match");
    wrapper.unmount();
  });

  it("withholds previous exemplars and counts when a new filter identity is pending", async () => {
    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();

    let resolveFilter!: (
      value: Awaited<ReturnType<typeof systemApi.systemMetadataExemplars>>,
    ) => void;
    vi.mocked(systemApi.systemMetadataExemplars).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFilter = resolve;
        }),
    );
    const selects = wrapper.findAll(".filters select");
    await selects[1].setValue("positive");
    await wrapper.get("form.filters").trigger("submit");
    await flushPromises();

    expect(wrapper.text()).not.toContain("Levinas");
    expect(wrapper.get(".workspace-heading > strong").text()).toBe("—");
    expect(wrapper.text()).toContain("Loading metadata examples");

    resolveFilter({
      exists: true,
      count: 0,
      limit: 25,
      offset: 0,
      facets: {
        fields: ["position_holder"],
        kinds: ["positive"],
        languages: ["en"],
        scopes: ["build-1"],
        schemas: ["derrida"],
      },
      rows: [],
    });
    await flushPromises();

    expect(wrapper.get(".workspace-heading > strong").text()).toBe("0");
    expect(wrapper.text()).toContain("no examples match");
    wrapper.unmount();
  });

  it("passes field and language filters through the System Data API", async () => {
    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();

    const selects = wrapper.findAll(".filters select");
    await selects[0].setValue("position_holder");
    await selects[2].setValue("en");
    await flushPromises();
    await wrapper.get("form.filters").trigger("submit");
    await flushPromises();

    expect(systemApi.systemMetadataExemplars).toHaveBeenLastCalledWith(
      expect.objectContaining({
        offset: 0,
        field: "position_holder",
        language: "en",
      }),
    );
    expect(routerReplace).toHaveBeenLastCalledWith({
      name: "system-data-metadata",
      query: {
        field: "position_holder",
        kind: undefined,
        language: "en",
        build: undefined,
        schema: undefined,
        record: undefined,
        offset: undefined,
      },
    });
  });

  it("restores metadata filters and pagination from the URL", async () => {
    routeQuery.field = "position_holder";
    routeQuery.language = "en";
    routeQuery.build = "build-1";
    routeQuery.schema = "derrida";
    routeQuery.record = "record-1";
    routeQuery.offset = "25";

    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();

    expect(systemApi.systemMetadataExemplars).toHaveBeenCalledWith(
      expect.objectContaining({
        field: "position_holder",
        language: "en",
        scope_id: "build-1",
        schema_id: "derrida",
        record_id: "record-1",
        offset: 25,
      }),
    );
    wrapper.unmount();
  });

  it("points storage-shaped refresh failures at storage, not the embedding provider", async () => {
    vi.mocked(systemApi.systemMetadataExemplars).mockResolvedValueOnce({
      exists: true,
      count: 1,
      limit: 25,
      offset: 0,
      facets: {
        fields: ["position_holder"],
        kinds: ["positive"],
        languages: ["en"],
        scopes: ["build-1"],
        schemas: ["derrida"],
      },
      rows: [],
      projection_backlog: {
        dirty: 22,
        scopes: ["build-cc1a"],
        errors: {
          "build-cc1a":
            "InternalError: Database error: error returned from database: (code: 1032) attempt to write a readonly database",
        },
      },
    });
    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("22 reviewed metadata changes");
    expect(wrapper.text()).toContain("storage failures");
    expect(wrapper.text()).toContain("attempt to write a readonly database");
    wrapper.unmount();
  });

  it("does not blame storage when the refresh errors carry no storage signature", async () => {
    vi.mocked(systemApi.systemMetadataExemplars).mockResolvedValueOnce({
      exists: true,
      count: 1,
      limit: 25,
      offset: 0,
      facets: {
        fields: ["position_holder"],
        kinds: ["positive"],
        languages: ["en"],
        scopes: ["build-1"],
        schemas: ["derrida"],
      },
      rows: [],
      projection_backlog: {
        dirty: 3,
        scopes: ["build-1"],
        errors: { "build-1": "embedding provider ollama refused the connection" },
      },
    });
    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("3 reviewed metadata changes");
    expect(wrapper.text()).not.toContain("storage failures");
    wrapper.unmount();
  });

  // The storage hint is a claim about the failures, so it must be as
  // selective as the evidence. The old pattern matched ordinary words in
  // unrelated failures — "no such file" for a missing model, "locked"
  // inside "blocked", "permission denied" from a provider, "database" for
  // an unavailable remote database — and sent reviewers to check storage
  // for failures that had nothing to do with it.
  async function mountBacklog(errors: Record<string, string>, dirty?: number) {
    vi.mocked(systemApi.systemMetadataExemplars).mockResolvedValueOnce({
      exists: true,
      count: 0,
      limit: 25,
      offset: 0,
      facets: { fields: [], kinds: [], languages: [], scopes: [], schemas: [] },
      rows: [],
      projection_backlog: {
        dirty: dirty ?? Object.keys(errors).length,
        scopes: Object.keys(errors),
        errors,
      },
    });
    const wrapper = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();
    return wrapper;
  }

  it.each([
    ["a missing model file", "Ollama model 'derrida-8b' not found: no such file or directory"],
    ["a denied provider", "the embedding provider refused the request: permission denied"],
    ["a blocked request", "the request was blocked by the upstream proxy"],
    ["a locked account", "the embedding account is locked"],
    ["an unavailable remote database", "the remote database is unavailable"],
    ["a failure with only a class name", "OperationalError"],
  ])("does not blame storage for %s", async (_label, message) => {
    const wrapper = await mountBacklog({ "build-1": message });
    expect(wrapper.text()).toContain("reviewed metadata changes");
    expect(wrapper.text()).not.toContain("storage failures");
    wrapper.unmount();
  });

  it.each([
    ["a stale database handle", "sqlite3.OperationalError: unable to open database file"],
    ["a read-only database", "sqlite3.OperationalError: attempt to write a readonly database"],
    ["a locked database", "sqlite3.OperationalError: database is locked"],
    ["a locked table", "sqlite3.OperationalError: database table is locked"],
    ["a disk I/O error", "sqlite3.OperationalError: disk I/O error"],
    ["a malformed database", "sqlite3.DatabaseError: database disk image is malformed"],
    ["a full disk", "OSError: [Errno 28] No space left on device"],
    ["SQLite's own full-disk message", "sqlite3.OperationalError: database or disk is full"],
    ["a full disk, other phrasing", "the write failed: disk full"],
    [
      "a read-only persistence volume",
      "OSError: [Errno 30] Read-only file system: '/data/chroma/vectors.hnsw'",
    ],
    [
      "an unreadable persistence file",
      "OSError: [Errno 13] Permission denied: '/data/chroma/vectors.hnsw'",
    ],
  ])("points %s at storage, with the verbatim error", async (_label, message) => {
    const wrapper = await mountBacklog({ "build-1": message });
    expect(wrapper.text()).toContain("storage failures");
    expect(wrapper.text()).toContain(message);
    wrapper.unmount();
  });

  it("names only some errors as storage-shaped in a mixed backlog", async () => {
    // A mixed collection must not read as one root cause: the hint says
    // "some of these errors", and every verbatim error stays visible.
    const wrapper = await mountBacklog({
      "build-a": "sqlite3.OperationalError: unable to open database file",
      "build-b": "the embedding provider ollama refused the connection",
    });
    const text = wrapper.text();
    expect(text).toContain("Some of these errors look like storage failures");
    expect(text).toContain("unable to open database file");
    expect(text).toContain("ollama refused the connection");
    wrapper.unmount();
  });

  it("shows no backlog banner when nothing is waiting to be indexed", async () => {
    const wrapper = await mountBacklog({}, 0);
    expect(wrapper.text()).not.toContain("reviewed metadata changes");
    expect(wrapper.text()).not.toContain("storage failures");
    wrapper.unmount();
  });

  it("distinguishes a missing index from a built index with no matches", async () => {
    vi.mocked(systemApi.systemMetadataExemplars).mockResolvedValueOnce({
      exists: false,
      count: 0,
      limit: 25,
      offset: 0,
      rows: [],
      facets: { fields: [], kinds: [], languages: [], scopes: [], schemas: [] },
    });
    const missing = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();
    expect(missing.text()).toContain("has not been built");
    missing.unmount();

    vi.mocked(systemApi.systemMetadataExemplars).mockResolvedValueOnce({
      exists: true,
      count: 0,
      limit: 25,
      offset: 0,
      rows: [],
      facets: { fields: [], kinds: [], languages: [], scopes: [], schemas: [] },
    });
    const empty = mount(SystemDataMetadataExamples, {
      global: { plugins: [[VueQueryPlugin, { queryClient }]] },
    });
    await flushPromises();
    expect(empty.text()).toContain("no examples match");
  });
});
