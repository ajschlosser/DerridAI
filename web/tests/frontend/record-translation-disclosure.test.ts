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

// The record inspector's human-visible surface for the documentary
// translation disclosure (Q27/D20): the context-strip badge states the
// contract's resolved state, the overview panel carries the full disclosure,
// and a Record that declares nothing stays silent.
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { ref } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  snapshot: vi.fn(),
  graph: vi.fn(),
  model: vi.fn(),
  remember: vi.fn(),
  semantic: vi.fn(),
}));
vi.mock("../../src/domain/sharedRecordWorkspace", () => ({
  sharedRecordWorkspace: {
    getRecordWorkspaceSnapshot: mocks.snapshot,
    rememberRecordWorkspaceSnapshot: mocks.remember,
    getRecordObjectGraph: mocks.graph,
    getDerridaiNormativeModel: mocks.model,
  },
}));
vi.mock("../../src/composables/useNewerData", () => ({
  useNewerData: () => ({
    hasNewer: ref(false),
    beginRead: () => 0,
    acknowledgeRead: () => {},
  }),
}));
vi.mock("../../src/api/corpus", () => ({
  corpusBuildsApi: { recordSemanticMapBuild: mocks.semantic },
}));
vi.mock("vue-router", () => ({
  useRoute: () => ({
    fullPath: "/record?record=0",
    path: "/record",
    query: { record: "0" } as Record<string, string>,
  }),
}));
// i18n resolves to the raw key so assertions pin WHICH state is presented
// without depending on dictionary loading.
vi.mock("../../src/stores/i18n", () => ({
  useI18nStore: () => ({
    t: (key: string) => key,
    tf: (key: string, values?: Record<string, unknown>) =>
      values ? `${key} ${Object.values(values).join(" ")}` : key,
    locale: "en-US",
  }),
}));

import RecordView from "../../src/views/RecordView.vue";
import RecordInspector from "../../src/components/record/RecordInspector.vue";
import type { RecordWorkspaceSnapshot } from "../../src/types/record";

function snapshotFor(record: Record<string, unknown>): RecordWorkspaceSnapshot {
  return {
    available: true,
    mode: "workspace",
    record_id: String(record.record_id || "r1"),
    record,
    capabilities: {
      edit: true,
      annotate: true,
      evidence: true,
      review: true,
      upsert: true,
      llm_review: false,
      pdf: true,
      history: false,
      copy: true,
    },
  };
}

const mountView = () =>
  mount(RecordView, {
    global: {
      stubs: {
        RecordWorkspaceHeader: true,
        RecordReadingPane: true,
        RecordInspector: true,
        RecordEditSheet: true,
        CorpusRecordSemanticMap: true,
        NewerDataBanner: true,
      },
    },
  });

const badgesOf = (wrapper: ReturnType<typeof mountView>) =>
  wrapper.findAll(".record-context-badge").map((badge) => ({
    text: badge.text(),
    warn: badge.classes().includes("warn"),
  }));

async function mountedView(record: Record<string, unknown>) {
  mocks.snapshot.mockResolvedValue(snapshotFor(record));
  const wrapper = mountView();
  await flushPromises();
  return wrapper;
}

describe("record context-strip translation badges", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    setActivePinia(createPinia());
    mocks.graph.mockResolvedValue(null);
    mocks.model.mockResolvedValue(null);
    mocks.semantic.mockResolvedValue({ build_id: null });
  });

  it("states a known machine translation without warning tone", async () => {
    const wrapper = await mountedView({
      record_id: "r1",
      translation_method: "machine_translation",
    });
    const badges = badgesOf(wrapper);
    expect(badges).toContainEqual({
      text: "record.translation_badge_machine",
      warn: false,
    });
    wrapper.unmount();
  });

  it("states a human translation and a declared original", async () => {
    const human = await mountedView({ record_id: "r1", translation_method: "human_translation" });
    expect(badgesOf(human)).toContainEqual({
      text: "record.translation_badge_human",
      warn: false,
    });
    human.unmount();
    const original = await mountedView({ record_id: "r2", document_is_translation: false });
    expect(badgesOf(original)).toContainEqual({
      text: "record.translation_badge_original",
      warn: false,
    });
    original.unmount();
  });

  it("marks a declared translation with no declared method as unknown", async () => {
    const wrapper = await mountedView({ record_id: "r1", document_is_translation: true });
    expect(badgesOf(wrapper)).toContainEqual({
      text: "record.translation_badge_unknown",
      warn: false,
    });
    wrapper.unmount();
  });

  it("stays silent when the record declares nothing about translation", async () => {
    const wrapper = await mountedView({ record_id: "r1", work: "De la grammatologie" });
    const texts = badgesOf(wrapper).map((badge) => badge.text);
    expect(texts.join(" ")).not.toContain("translation");
    wrapper.unmount();
  });

  it("keeps a contradiction visible as a warning next to the declared state", async () => {
    const wrapper = await mountedView({
      record_id: "r1",
      translation_method: "machine_translation",
      document_is_translation: false,
    });
    const badges = badgesOf(wrapper);
    expect(badges).toContainEqual({
      text: "record.translation_badge_machine",
      warn: false,
    });
    expect(badges).toContainEqual({
      text: "record.translation_badge_review",
      warn: true,
    });
    wrapper.unmount();
  });
});

describe("record inspector translation disclosure", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    setActivePinia(createPinia());
  });

  const mountInspector = (record: Record<string, unknown>) =>
    mount(RecordInspector, {
      props: { snapshot: snapshotFor(record) },
      global: {
        stubs: {
          RecordProvenance: true,
          RecordTraceabilityExplorer: true,
          RecordIndexTerms: true,
          RecordAnnotations: true,
          RecordPdfLinks: true,
          RecordHistoryTimeline: true,
          InspectorLayoutEditor: true,
          CorpusSemanticGraphPanel: true,
          CorpusRecordSemanticMap: true,
          UiLoadingState: true,
        },
      },
    });

  it("shows the machine-translation state and invents no attribution", () => {
    const wrapper = mountInspector({
      record_id: "r1",
      translation_method: "machine_translation",
      original_language: "fr",
    });
    const block = wrapper.get(".record-translation-disclosure");
    expect(block.text()).toContain("record.translation_disclosure");
    expect(block.text()).toContain("record.translation_disclosure_machine");
    expect(block.text()).toContain("record.translation_disclosure_original_language fr");
    expect(block.text()).not.toContain("record.translation_disclosure_translator");
    expect(block.find(".translation-disclosure-issues").exists()).toBe(false);
    wrapper.unmount();
  });

  it("names only the declared translator, title, and language", () => {
    const wrapper = mountInspector({
      record_id: "r1",
      translation_method: "human_translation",
      translator: "Marion Brault",
      original_title: "De la grammatologie",
      original_language: ["fr"],
    });
    const block = wrapper.get(".record-translation-disclosure");
    expect(block.text()).toContain("record.translation_disclosure_human");
    expect(block.text()).toContain("record.translation_disclosure_translator Marion Brault");
    expect(block.text()).toContain(
      "record.translation_disclosure_original_title De la grammatologie",
    );
    expect(block.text()).toContain("record.translation_disclosure_original_language fr");
    wrapper.unmount();
  });

  it("surfaces contradictions instead of swallowing them", () => {
    const wrapper = mountInspector({
      record_id: "r1",
      translation_method: "original",
      document_is_translation: true,
    });
    const block = wrapper.get(".record-translation-disclosure");
    expect(block.text()).toContain("record.translation_disclosure_issues");
    expect(block.text()).toContain("declares translation_method='original'");
    wrapper.unmount();
  });

  it("renders nothing for a record that declares nothing about translation", () => {
    const wrapper = mountInspector({ record_id: "r1", work: "De la grammatologie" });
    expect(wrapper.find(".record-translation-disclosure").exists()).toBe(false);
    wrapper.unmount();
  });
});
