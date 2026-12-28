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
import { createMemoryHistory, createRouter } from "vue-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ProvidersView from "../../src/views/ProvidersView.vue";

const saved = vi.fn();
const tested = vi.fn();
const warmed = vi.fn();
const profile = (overrides: Record<string, unknown> = {}) => ({
  id: "p1",
  name: "Local Ollama",
  type: "ollama",
  base_url: "http://ollama:11434",
  model: "qwen3.5:4b",
  max_concurrent_requests: 1,
  ...overrides,
});

// The service hands the view deep clones and mutates/persists the store
// immediately on add/remove, so the mock keeps a mutable store to mirror that.
const providerStore = vi.hoisted(() => ({ profiles: [] as Array<Record<string, unknown>> }));

vi.mock("../../src/domain/sharedProviderProfiles", () => ({
  getProviderProfilesForUi: () => JSON.parse(JSON.stringify(providerStore.profiles)),
  getProviderStatusesForUi: () => ({ p1: { available: true, models: [] } }),
  getProviderWarmupsForUi: () => ({}),
  getDefaultProviderProfileId: () => "p1",
  getWarmOnStartForUi: () => false,
  saveProviderProfilesForUi: (...args: unknown[]) => saved(...args),
  testProviderProfileForUi: (...args: unknown[]) => tested(...args),
  warmProviderProfileForUi: (...args: unknown[]) => warmed(...args),
  removeProviderProfileForUi: (id: string) => {
    providerStore.profiles = providerStore.profiles.filter((item) => item.id !== id);
    return JSON.parse(JSON.stringify(providerStore.profiles));
  },
  syncResearcherProviderProfiles: async () => undefined,
}));
vi.mock("../../src/domain/appBootstrap", () => ({ notifyToast: vi.fn() }));

async function mountView(query: Record<string, string> = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/providers", name: "providers", component: { template: "<div />" } }],
  });
  await router.push({ name: "providers", query });
  await router.isReady();
  return {
    router,
    wrapper: mount(ProvidersView, { global: { plugins: [pinia, router] } }),
  };
}

describe("ProvidersView", () => {
  beforeEach(() => {
    saved.mockClear();
    tested.mockClear();
    warmed.mockClear();
    providerStore.profiles = [
      profile(),
      profile({
        id: "p2",
        name: "Cloud OpenAI",
        type: "openai",
        base_url: "https://api.openai.com/v1",
        model: "gpt-5",
        max_concurrent_requests: 4,
      }),
    ];
  });

  it("renders local provider state on the first frame without a loading gate", async () => {
    const { wrapper } = await mountView();
    expect(wrapper.findComponent({ name: "UiLoadingState" }).exists()).toBe(false);
    expect(wrapper.get(".provider-title b").text()).toBe("Local Ollama");
  });

  it("starts collapsed with no save bar, then reveals fields and saves only after an edit", async () => {
    const { wrapper } = await mountView();
    await flushPromises();
    const summary = wrapper.get(".provider-summary");
    expect(summary.attributes("aria-expanded")).toBe("false");
    expect(wrapper.find(".providers-save").exists()).toBe(false);
    expect(wrapper.text()).toContain("qwen3.5:4b");

    await summary.trigger("click");
    expect(summary.attributes("aria-expanded")).toBe("true");

    await wrapper.get(".provider-body input.control").setValue("Renamed");
    expect(wrapper.find(".providers-save").exists()).toBe(true);
    await wrapper.get(".providers-save .btn.primary").trigger("click");
    await vi.waitFor(() => expect(saved).toHaveBeenCalledOnce());
    expect(saved.mock.calls[0][0][0].name).toBe("Renamed");
    await vi.waitFor(() => expect(wrapper.find(".providers-save").exists()).toBe(false));
  });

  it("restores expanded providers from the URL and keeps panel state shareable", async () => {
    const { wrapper, router } = await mountView({ open: "p1" });
    await flushPromises();

    const summary = wrapper.get(".provider-summary");
    expect(summary.attributes("aria-expanded")).toBe("true");

    await summary.trigger("click");
    await flushPromises();
    expect(summary.attributes("aria-expanded")).toBe("false");
    expect(router.currentRoute.value.query.open).toBeUndefined();
  });

  it("discards edits", async () => {
    const { wrapper } = await mountView();
    await flushPromises();
    await wrapper.get(".provider-summary").trigger("click");
    await wrapper.get(".provider-body input.control").setValue("Renamed");
    await wrapper.get(".providers-save .btn:not(.primary)").trigger("click");
    expect(wrapper.find(".providers-save").exists()).toBe(false);
    expect(wrapper.get(".provider-title b").text()).toBe("Local Ollama");
  });

  it("tests and warms the card's current field values, not the last saved profile", async () => {
    const { wrapper } = await mountView();
    await flushPromises();
    await wrapper.get(".provider-summary").trigger("click");
    const endpoint = wrapper
      .findAll("input.control")
      .find((input) => (input.element as HTMLInputElement).value === "http://ollama:11434")!;
    await endpoint.setValue("http://edited:9999");
    await wrapper.get(".provider-row .btn.small").trigger("click");
    await vi.waitFor(() => expect(tested).toHaveBeenCalledOnce());
    expect(tested.mock.calls[0][0]).toMatchObject({ id: "p1", base_url: "http://edited:9999" });
    await wrapper.get(".provider-card-footer .btn.small:not(.danger)").trigger("click");
    await vi.waitFor(() => expect(warmed).toHaveBeenCalledOnce());
    expect(warmed.mock.calls[0][0]).toMatchObject({ id: "p1", base_url: "http://edited:9999" });
  });

  it("keeps unsaved edits flagged when another profile is removed", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const { wrapper } = await mountView();
    await flushPromises();
    const cards = wrapper.findAll(".provider-card");
    expect(cards).toHaveLength(2);

    await cards[0].get(".provider-summary").trigger("click");
    await cards[0].get(".provider-body input.control").setValue("Renamed");
    expect(wrapper.find(".providers-save").exists()).toBe(true);

    // The removal persists immediately, but it must not absorb the unsaved
    // rename into the saved baseline the way a discard would.
    await cards[1].get(".provider-remove").trigger("click");
    await flushPromises();

    expect(providerStore.profiles.map((item) => item.id)).toEqual(["p1"]);
    expect(wrapper.findAll(".provider-card")).toHaveLength(1);
    expect(wrapper.find(".providers-save").exists()).toBe(true);
    expect(wrapper.get(".provider-title b").text()).toBe("Renamed");
  });
});
