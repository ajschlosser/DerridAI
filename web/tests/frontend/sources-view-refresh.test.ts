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
import CorpusCaptureDialog from "../../src/components/capture/CorpusCaptureDialog.vue";
import SourceTable from "../../src/components/sources/SourceTable.vue";
import UiLoadingState from "../../src/components/ui/UiLoadingState.vue";
import SourcesView from "../../src/views/SourcesView.vue";

// Mutable reactive route query: `replace` applies the target query through the
// proxy so the view's route-derived computeds invalidate like they do in the
// real router.
const routerMock = vi.hoisted(() => ({ query: {} as Record<string, string> }));

vi.mock("vue-router", async () => {
  const { reactive } = await import("vue");
  const query = reactive(routerMock.query);
  return {
    useRoute: () => ({ query }),
    useRouter: () => ({
      push: vi.fn(),
      replace: vi.fn(async (target: { query: Record<string, string | undefined> }) => {
        for (const [key, value] of Object.entries(target.query)) {
          if (value === undefined) delete query[key];
          else query[key] = String(value);
        }
      }),
    }),
  };
});
const corpusApi = vi.hoisted(() => ({
  listCaptures: vi.fn(async () => ({ items: [] })),
}));

vi.mock("../../src/api/corpus", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../src/api/corpus")>()),
  corpusCaptureApi: { listCaptures: corpusApi.listCaptures },
}));

async function openDialog() {
  const wrapper = shallowMount(SourcesView);
  await flushPromises();
  (wrapper.vm as unknown as { openCapture: () => void }).openCapture();
  await flushPromises();
  return wrapper;
}
const key = (wrapper: Awaited<ReturnType<typeof openDialog>>) =>
  wrapper.getComponent(SourceTable).props("refreshKey");
const settled = (status: string) => ({
  capture_id: "c1",
  author: { canonical_name: "A" },
  status,
  active_job: null,
});

describe("Sources view table refresh", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    // Nothing is mounted yet, so mutating the raw target (what the proxy
    // wraps) is enough to reset the query between tests.
    for (const key of Object.keys(routerMock.query)) delete routerMock.query[key];
    corpusApi.listCaptures.mockReset();
    corpusApi.listCaptures.mockResolvedValue({ items: [] });
  });

  it("keeps the source table usable while the capture list is still loading", async () => {
    let resolveCaptures!: (value: { items: [] }) => void;
    corpusApi.listCaptures.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveCaptures = resolve;
      }),
    );

    const wrapper = shallowMount(SourcesView);
    await flushPromises();

    expect(wrapper.findComponent(SourceTable).exists()).toBe(true);
    expect(wrapper.getComponent(UiLoadingState).props("variant")).toBe("skeleton");
    expect(wrapper.find("[data-captures-empty]").exists()).toBe(false);

    resolveCaptures({ items: [] });
    await flushPromises();

    expect(wrapper.findComponent(UiLoadingState).exists()).toBe(false);
    expect(wrapper.find("[data-captures-empty]").exists()).toBe(true);
  });

  it("keeps capture failure local and retries without replacing the source table", async () => {
    corpusApi.listCaptures.mockRejectedValueOnce(new Error("Capture service unavailable"));

    const wrapper = shallowMount(SourcesView);
    await flushPromises();

    expect(wrapper.findComponent(SourceTable).exists()).toBe(true);
    expect(wrapper.find("[data-captures-empty]").exists()).toBe(false);
    expect(wrapper.get(".captures [role='alert']").text()).toContain("Capture service unavailable");

    corpusApi.listCaptures.mockResolvedValueOnce({ items: [] });
    await wrapper.get("[data-action='retry-captures']").trigger("click");
    await flushPromises();

    expect(corpusApi.listCaptures).toHaveBeenCalledTimes(2);
    expect(wrapper.find(".captures [role='alert']").exists()).toBe(false);
    expect(wrapper.find("[data-captures-empty]").exists()).toBe(true);
  });

  it("drops hidden selection and inspector state when the table changes result identity", async () => {
    const wrapper = await openDialog();
    const table = wrapper.getComponent(SourceTable);

    table.vm.$emit("loaded", {
      items: [
        {
          source_document_id: "source-a",
          title: "Source A",
          capture_ids: [],
        },
      ],
    });
    table.vm.$emit("update:selected", ["source-a"]);
    table.vm.$emit("inspect", "source-a");
    await flushPromises();

    expect(wrapper.find("[data-bulk='builder']").exists()).toBe(true);
    expect(wrapper.getComponent({ name: "SourceInspector" }).props("sourceId")).toBe("source-a");

    table.vm.$emit("displayed", []);
    table.vm.$emit("update:selected", []);
    await flushPromises();

    expect(wrapper.find("[data-bulk='builder']").exists()).toBe(false);
    expect(wrapper.findComponent({ name: "SourceInspector" }).exists()).toBe(false);
  });

  it.each(["complete", "partial", "failed", "cancelled", "interrupted"])(
    "reloads the table in place when a capture settles as %s",
    async (status) => {
      const wrapper = await openDialog();
      const before = key(wrapper);
      wrapper.getComponent(CorpusCaptureDialog).vm.$emit("changed", settled(status));
      await flushPromises();
      expect(key(wrapper)).not.toBe(before);
    },
  );

  it("does not reload while a capture is still running", async () => {
    const wrapper = await openDialog();
    const before = key(wrapper);
    wrapper
      .getComponent(CorpusCaptureDialog)
      .vm.$emit("changed", { ...settled("acquiring"), active_job: { job_id: "j" } });
    await flushPromises();
    expect(key(wrapper)).toBe(before);
  });

  it("reloads when the dialog is closed", async () => {
    const wrapper = await openDialog();
    const before = key(wrapper);
    wrapper.getComponent(CorpusCaptureDialog).vm.$emit("close");
    await flushPromises();
    expect(key(wrapper)).not.toBe(before);
  });

  it("filters the remounted table by the capture the dialog asks to view", async () => {
    const wrapper = await openDialog();
    expect(wrapper.getComponent(SourceTable).props("initialFilters")).toEqual({});

    wrapper.getComponent(CorpusCaptureDialog).vm.$emit("viewSources", "c9");
    await flushPromises();

    expect(routerMock.query.capture).toBe("c9");
    // The remount reads the capture filter at render time, not the one
    // captured when the view first mounted.
    expect(wrapper.getComponent(SourceTable).props("initialFilters")).toEqual({
      capture_id: "c9",
    });
  });
});
