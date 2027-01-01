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

async function mountBuilder(query = "") {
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
        // Render the Setup workspace's footer slot so the build-readiness
        // surface — the reuse-policy radios' host — is reachable; everything
        // else stays shallow-stubbed.
        CorpusSetupWorkspace: {
          template: '<section><slot name="footer" /></section>',
        },
      },
    },
  });
  await flushPromises();
  return Object.assign(wrapper, { router });
}

function readiness(wrapper: Awaited<ReturnType<typeof mountBuilder>>) {
  const surface = wrapper.findComponent({ name: "CorpusBuildReadiness" });
  if (!surface.exists()) throw new Error("CorpusBuildReadiness did not render");
  return surface;
}

describe("Corpus Builder draft persistence wiring", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    runtime.getProviderProfilesForUi.mockImplementation(() => []);
    runtime.getProviderRequestConfigForUi.mockImplementation(() => null);
    pdfCorpusApi.listAssets.mockResolvedValue({ items: [] });
    pdfCorpusApi.profiles.mockResolvedValue({ items: [] });
    pdfCorpusApi.listBuilds.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 100 });
    corpusReviewReads.queuePage.mockResolvedValue({
      rows: [],
      total: 0,
      offset: 0,
      limit: 50,
      hasNextPage: false,
      counts: {},
    });
    corpusReviewReads.records.mockResolvedValue([]);
    corpusReviewReads.rows.mockResolvedValue([]);
    corpusReviewReads.texts.mockResolvedValue([]);
    corpusReviewReads.metadataFacets.mockResolvedValue({});
    pdfCorpusApi.blocks.mockResolvedValue({ items: [], total: 0, offset: 0, limit: 500 });
    pdfCorpusApi.markViewed.mockResolvedValue({});
    systemApi.researcherProviders.mockResolvedValue({ profiles: [] });
    systemApi.researcherProviderAvailability.mockResolvedValue({
      available: false,
      model_available: false,
    });
    systemApi.llmStatus.mockResolvedValue({ available: true, models: [] });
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

  // The reuse-policy radios themselves are pinned in corpus-builder-setup.test.ts
  // (selecting "Recompute everything" emits update:stageCachePolicy). What this
  // file pins is the parent-side wiring: the builder must treat the reuse-policy
  // choice like every other Setup choice, so a session that changes nothing
  // else still persists it. Emitting from the readiness surface reports the new
  // selection exactly as the radio group does.
  it("persists the reuse-policy choice when it is the only setup edit", async () => {
    const wrapper = await mountBuilder();
    readiness(wrapper).vm.$emit("update:stageCachePolicy", "scratch");
    await flushPromises();

    const draft = JSON.parse(localStorage.getItem(DRAFT_KEY) || "{}");
    expect(draft.stageCachePolicy).toBe("scratch");
    wrapper.unmount();
  });

  it("restores the persisted reuse-policy choice on the next visit", async () => {
    const wrapper = await mountBuilder();
    readiness(wrapper).vm.$emit("update:stageCachePolicy", "scratch");
    await flushPromises();
    wrapper.unmount();

    // A fresh visit resumes the choice: the restored draft reaches the
    // build-readiness surface, which renders it as the selected radio.
    const reloaded = await mountBuilder();
    expect(readiness(reloaded).props("stageCachePolicy")).toBe("scratch");
    reloaded.unmount();
  });
});
