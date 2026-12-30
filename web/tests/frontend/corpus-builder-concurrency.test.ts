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

import { flushPromises, shallowMount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

const pdfCorpusApi = vi.hoisted(() => ({
  listAssets: vi.fn(),
  profiles: vi.fn(),
  listBuilds: vi.fn(),
  build: vi.fn(),
  blocks: vi.fn(),
  markViewed: vi.fn(),
  patchText: vi.fn(),
  patchMetadata: vi.fn(),
  switchProviderProfile: vi.fn(),
  reviewDecision: vi.fn(),
  resume: vi.fn(),
  assetContentUrl: vi.fn((assetId: string) => `/api/pdf/assets/${assetId}/content`),
}));

vi.mock("../../src/api/corpus", async () => {
  const actual =
    await vi.importActual<typeof import("../../src/api/corpus")>("../../src/api/corpus");
  return { ...actual, corpusBuilderApi: pdfCorpusApi };
});

const corpusReviewReads = vi.hoisted(() => ({
  queuePage: vi.fn(),
  records: vi.fn(),
  rows: vi.fn(),
  texts: vi.fn(),
  metadataFacets: vi.fn(),
}));

vi.mock("../../src/features/corpus-builder/api/reviewReads", async () => {
  const actual = await vi.importActual<
    typeof import("../../src/features/corpus-builder/api/reviewReads")
  >("../../src/features/corpus-builder/api/reviewReads");
  return { ...actual, corpusReviewReads };
});

const systemApi = vi.hoisted(() => ({
  researcherProviders: vi.fn(),
  researcherProviderAvailability: vi.fn(),
  llmStatus: vi.fn(),
}));

vi.mock("../../src/api/system", async () => {
  const actual =
    await vi.importActual<typeof import("../../src/api/system")>("../../src/api/system");
  return { ...actual, systemApi };
});

const metadataSchemasApi = vi.hoisted(() => ({
  list: vi.fn(),
  get: vi.fn(),
}));

vi.mock("../../src/api/metadataSchemas", async () => {
  const actual = await vi.importActual<typeof import("../../src/api/metadataSchemas")>(
    "../../src/api/metadataSchemas",
  );
  return { ...actual, metadataSchemasApi };
});

const runtime = vi.hoisted(() => ({
  getProviderProfilesForUi: vi.fn<() => unknown[]>(() => []),
  getProviderRequestConfigForUi: vi.fn<(profileId: string) => unknown>(() => null),
  getDefaultProviderProfileId: vi.fn(() => "local"),
  state: { pdf: { file: null } },
}));

vi.mock("../../src/domain/sharedProviderProfiles", () => ({
  getProviderProfilesForUi: runtime.getProviderProfilesForUi,
  getProviderRequestConfigForUi: runtime.getProviderRequestConfigForUi,
  getDefaultProviderProfileId: runtime.getDefaultProviderProfileId,
}));

vi.mock("../../src/domain/appBootstrap", () => ({
  ...runtime,
  __v_isRef: false,
  __v_isReadonly: false,
  __v_isShallow: false,
  __v_skip: true,
  __v_raw: undefined,
}));

const jobsActions = vi.hoisted(() => ({
  registerExternalJob: vi.fn(),
}));

vi.mock("../../src/domain/jobsActions", async () => {
  const actual = await vi.importActual<typeof import("../../src/domain/jobsActions")>(
    "../../src/domain/jobsActions",
  );
  return { ...actual, ...jobsActions };
});

const follow = vi.hoisted(() => ({
  stop: vi.fn(),
}));

vi.mock("../../src/realtime/follow", async () => {
  const actual = await vi.importActual<typeof import("../../src/realtime/follow")>(
    "../../src/realtime/follow",
  );
  return { ...actual, followResource: () => follow.stop };
});

import PdfCorpusBuilder from "../../src/components/PdfCorpusBuilder.vue";
import { queueRowFromRecord } from "../../src/features/corpus-builder/domain/queueRows";
import { useI18nStore } from "../../src/stores/i18n";

const DRAFT_KEY = "derridai.pdf-corpus-builder.draft.v2";

const defaultSchema = {
  format_version: 1,
  id: "default",
  name: "Default",
  description: "Default metadata schema",
  groups: [],
  fields: [],
};

// The "local" profile plays the role of the fast qwen4-class endpoint: it
// declares 8 concurrent requests. "legacy" plays the role of the limit-1
// Ollama endpoint the researcher started from before switching.
const LOCAL_PROFILE = {
  id: "local",
  name: "Local",
  type: "openai",
  model: "qwen4",
  base_url: "http://remote:8000",
  api_key: "k",
  max_concurrent_requests: 8,
};
const LEGACY_PROFILE = {
  id: "legacy",
  name: "Legacy",
  type: "ollama",
  model: "old-model",
  base_url: "http://localhost:11434",
  max_concurrent_requests: 2,
};
const LOCAL_CONFIG = {
  provider: "openai",
  model: "qwen4",
  base_url: "http://remote:8000",
  api_key: "k",
  max_concurrent_requests: 8,
};
const LEGACY_CONFIG = {
  provider: "ollama",
  model: "old-model",
  base_url: "http://localhost:11434",
  api_key: "",
  max_concurrent_requests: 2,
  ollama: { num_ctx: 8192 },
};

const reviewRecord = {
  record_id: "record-1",
  record_revision: 1,
  text: "Original text",
  text_length: 13,
  source_block_ids: ["block-1"],
  source_spans: [{ block_id: "block-1", page: 1 }],
  metadata_field_status: {},
  metadata_evidence: {},
  review_disposition: "pending",
  needs_review: true,
  accepted: false,
  rejected: false,
};

const reviewQueueRow = queueRowFromRecord(reviewRecord as never);

function buildWithRequest(request: Record<string, unknown>) {
  return {
    build_id: "build-1",
    asset_id: "asset-1",
    status: "awaiting_review",
    stage: "review",
    record_count: 1,
    metadata_total: 1,
    schema: defaultSchema,
    request,
  };
}

interface MountOptions {
  /** Render the Setup workspace's source/enrichment/advanced slots. */
  setup?: boolean;
  /** Render the workspace header's actions slot (New build / Choose another source). */
  actions?: boolean;
  /** Render the Review workspace's run-status surface (provider switch / resume). */
  review?: boolean;
}

async function mountBuilder(query = "", options: MountOptions = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  useI18nStore().dictionary = {};
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/corpus-builder", name: "corpus-builder", component: { template: "<div />" } },
      { path: "/source-explorer", name: "source-explorer", component: { template: "<div />" } },
      { path: "/schemas", name: "schemas", component: { template: "<div />" } },
    ],
  });
  await router.push(`/corpus-builder${query}`);
  await router.isReady();
  const wrapper = shallowMount(PdfCorpusBuilder, {
    attachTo: document.body,
    global: {
      plugins: [pinia, router],
      stubs: {
        // Render the advanced-settings chain for real so the Concurrency field
        // is reachable; everything else stays shallow-stubbed.
        CorpusAdvancedConfiguration: false,
        CorpusExecutionSettings: false,
        ...(options.setup
          ? {
              CorpusSetupWorkspace: {
                template:
                  '<section><slot name="source" /><slot name="enrichment" /><slot name="advanced" /></section>',
              },
            }
          : {}),
        ...(options.actions
          ? {
              CorpusBuilderWorkspaceHeader: {
                template: '<header><slot name="actions" /></header>',
              },
            }
          : {}),
        ...(options.review
          ? {
              CorpusReviewWorkspace: {
                template: '<div><slot name="header" /><slot name="inspector" /></div>',
              },
              CorpusReviewHeader: { template: '<div><slot name="run-status" /></div>' },
              CorpusReviewInspector: { template: "<div><slot /></div>" },
            }
          : {}),
      },
    },
  });
  await flushPromises();
  return Object.assign(wrapper, { router });
}

function concurrencyValue(wrapper: Awaited<ReturnType<typeof mountBuilder>>) {
  return (wrapper.get("#corpus-concurrency").element as HTMLInputElement).value;
}

describe("Corpus Builder concurrency propagation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    runtime.getProviderProfilesForUi.mockImplementation(() => [LOCAL_PROFILE, LEGACY_PROFILE]);
    runtime.getProviderRequestConfigForUi.mockImplementation((profileId: string) =>
      profileId === "legacy" ? LEGACY_CONFIG : LOCAL_CONFIG,
    );
    pdfCorpusApi.listAssets.mockResolvedValue({ items: [] });
    pdfCorpusApi.profiles.mockResolvedValue({ items: [] });
    pdfCorpusApi.listBuilds.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 100 });
    pdfCorpusApi.build.mockResolvedValue(buildWithRequest({}));
    corpusReviewReads.queuePage.mockResolvedValue({
      rows: [reviewQueueRow],
      total: 1,
      offset: 0,
      limit: 50,
      hasNextPage: false,
      topologyCount: 1,
      counts: {},
    });
    corpusReviewReads.records.mockResolvedValue([reviewRecord]);
    corpusReviewReads.rows.mockResolvedValue([reviewQueueRow]);
    corpusReviewReads.texts.mockResolvedValue([reviewRecord.text]);
    corpusReviewReads.metadataFacets.mockResolvedValue({});
    pdfCorpusApi.blocks.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 500 });
    pdfCorpusApi.markViewed.mockResolvedValue({});
    systemApi.researcherProviders.mockResolvedValue({ profiles: [] });
    systemApi.researcherProviderAvailability.mockResolvedValue({
      available: false,
      model_available: false,
    });
    systemApi.llmStatus.mockResolvedValue({
      available: true,
      models: [{ name: "qwen4" }, { name: "old-model" }],
    });
    metadataSchemasApi.list.mockResolvedValue({
      items: [
        {
          id: "default",
          name: "Default",
          description: "Default metadata schema",
          builtin: true,
          field_count: 0,
          groups: [],
          hash: "default",
        },
      ],
    });
    metadataSchemasApi.get.mockResolvedValue(defaultSchema);
  });

  it("derives a new build's concurrency from the selected provider profile", async () => {
    const wrapper = await mountBuilder("", { setup: true });
    expect(concurrencyValue(wrapper)).toBe("8");
    wrapper.unmount();
  });

  it("remembers an explicit concurrency edit per profile and restores it after a reload", async () => {
    const wrapper = await mountBuilder("", { setup: true });
    await wrapper.get("#corpus-concurrency").setValue("5");
    expect(concurrencyValue(wrapper)).toBe("5");
    await flushPromises();

    const draft = JSON.parse(localStorage.getItem(DRAFT_KEY) || "{}");
    // The draft persists the explicit override, not the effective value: the
    // effective value is derived and would pin a stale number across sessions.
    expect(draft.concurrencyOverride).toEqual({ profileId: "local", value: 5 });
    wrapper.unmount();

    const reloaded = await mountBuilder("", { setup: true });
    expect(concurrencyValue(reloaded)).toBe("5");
    reloaded.unmount();
  });

  it("cannot restore a stale effective concurrency from a legacy draft", async () => {
    localStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({ selectedProviderId: "local", maxConcurrentRequests: 1 }),
    );
    const wrapper = await mountBuilder("", { setup: true });
    // The legacy draft's effective 1 is indistinguishable from a derived
    // default, so it is ignored; the profile's declared 8 governs instead.
    expect(concurrencyValue(wrapper)).toBe("8");
    wrapper.unmount();
  });

  it("reopens a running build after returning with a saved source draft", async () => {
    // A draft left by an earlier Setup visit restores selectedAssetId during
    // mount. That restore must not start a history refresh that supersedes the
    // route hydration read: the builder has to land on the running build's
    // workspace — where its stop controls live — instead of an empty Setup view.
    const runningBuild = {
      ...buildWithRequest({}),
      status: "running",
      // Still constructing: no records yet, so the build belongs in the Build
      // workspace where its stop controls live.
      stage: "constructing_records",
      record_count: 0,
    };
    const buildsPage = { items: [runningBuild], total: 1, offset: 0, limit: 100 };
    localStorage.setItem(DRAFT_KEY, JSON.stringify({ selectedAssetId: "asset-1" }));
    // Two history reads can be in flight at once: the route hydration read and
    // the stray read that the draft-restore source watcher used to start.
    // Resolve the hydration read first — the realistic order when two requests
    // are issued back to back — so a stray auto-select arriving afterwards
    // cannot rescue a hydration that already dead-ended on an empty selection.
    let resolveHydration: (page: typeof buildsPage) => void = () => {};
    let resolveStray: (page: typeof buildsPage) => void = () => {};
    pdfCorpusApi.listBuilds
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveHydration = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveStray = resolve;
          }),
      );
    pdfCorpusApi.build.mockResolvedValue(runningBuild);
    // No records yet: keep the review-queue read topology-free too, so the
    // workspace resolves to Build instead of Review.
    corpusReviewReads.queuePage.mockResolvedValue({
      rows: [],
      total: 0,
      offset: 0,
      limit: 50,
      hasNextPage: false,
      topologyCount: 0,
      counts: {},
    });

    const wrapper = await mountBuilder();

    resolveHydration(buildsPage);
    await flushPromises();
    resolveStray(buildsPage);
    await flushPromises();

    const header = wrapper.findComponent({ name: "CorpusBuilderWorkspaceHeader" });
    expect(header.props("workspace")).toBe("build");
    const workspace = wrapper.findComponent({ name: "CorpusBuildWorkspace" });
    expect(workspace.exists()).toBe(true);
    expect(workspace.props("running")).toBe(true);
    expect(wrapper.findComponent({ name: "CorpusSetupWorkspace" }).exists()).toBe(false);
    wrapper.unmount();
  });

  it("re-derives concurrency when returning to setup from a build with a stale stored limit", async () => {
    // The reported regression: a build created on a limit-1 setup, switched to
    // the 8-concurrency profile, then cancelled. The new build must not inherit
    // the stale stored 1 just because the profile selection never changed.
    const staleBuild = buildWithRequest({
      provider_profile_id: "local",
      max_concurrent_requests: 1,
    });
    pdfCorpusApi.listBuilds.mockResolvedValue({
      items: [staleBuild],
      total: 1,
      offset: 0,
      limit: 100,
    });
    pdfCorpusApi.build.mockResolvedValue(staleBuild);
    const wrapper = await mountBuilder("?build=build-1", { actions: true, setup: true });

    const newBuild = wrapper
      .findAllComponents({ name: "UiButton" })
      .find((button) => button.props("label") === "New build from this source");
    expect(newBuild).toBeTruthy();
    newBuild!.vm.$emit("click");
    await flushPromises();

    expect(wrapper.router.currentRoute.value.query.workspace).toBe("setup");
    expect(concurrencyValue(wrapper)).toBe("8");
    wrapper.unmount();
  });

  it("re-derives concurrency when the setup provider selection changes", async () => {
    const wrapper = await mountBuilder("", { setup: true });
    expect(concurrencyValue(wrapper)).toBe("8");

    const enrichment = wrapper.findComponent({ name: "CorpusEnrichmentConfiguration" });
    expect(enrichment.exists()).toBe(true);
    enrichment.vm.$emit("update:selected-provider-id", "legacy");
    await flushPromises();
    expect(concurrencyValue(wrapper)).toBe("2");

    // An explicit edit for one profile must not follow the user to another,
    // not even when they switch back.
    await wrapper.get("#corpus-concurrency").setValue("4");
    expect(concurrencyValue(wrapper)).toBe("4");
    enrichment.vm.$emit("update:selected-provider-id", "local");
    await flushPromises();
    expect(concurrencyValue(wrapper)).toBe("8");
    enrichment.vm.$emit("update:selected-provider-id", "legacy");
    await flushPromises();
    expect(concurrencyValue(wrapper)).toBe("2");
    wrapper.unmount();
  });

  it("switching a build's provider sends the target concurrency and reflects the server echo", async () => {
    const legacyBuild = buildWithRequest({
      provider_profile_id: "legacy",
      max_concurrent_requests: 2,
    });
    pdfCorpusApi.listBuilds.mockResolvedValue({
      items: [legacyBuild],
      total: 1,
      offset: 0,
      limit: 100,
    });
    pdfCorpusApi.build.mockResolvedValue(legacyBuild);
    // The server adopts a clamped 5 rather than the locally declared 8.
    pdfCorpusApi.switchProviderProfile.mockResolvedValue({
      ...legacyBuild,
      model: "qwen4",
      request: { provider_profile_id: "local", max_concurrent_requests: 5 },
    });
    pdfCorpusApi.resume.mockResolvedValue({ ...legacyBuild, status: "running" });
    const wrapper = await mountBuilder("?workspace=review&build=build-1", { review: true });

    const status = wrapper.findComponent({ name: "CorpusReviewRunStatus" });
    expect(status.exists()).toBe(true);
    status.vm.$emit("switch-profile", "local", "");
    await flushPromises();

    expect(pdfCorpusApi.switchProviderProfile).toHaveBeenCalledWith(
      "build-1",
      expect.objectContaining({
        provider_profile_id: "local",
        max_concurrent_requests: 8,
      }),
    );

    // A later resume re-sends the concurrency the build actually runs with:
    // the server echo (5) outranks the local profile value (8).
    status.vm.$emit("resume");
    await flushPromises();
    expect(pdfCorpusApi.resume).toHaveBeenCalledWith(
      "build-1",
      expect.objectContaining({ max_concurrent_requests: 5 }),
    );
    wrapper.unmount();
  });
});
