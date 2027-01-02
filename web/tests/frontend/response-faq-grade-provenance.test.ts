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

// R26 secondary surface: the saved-grade list must show the self-grading
// warning when a grade shares the generation identity, and must state that a
// grading packet is retained (citing its contract) whenever the backend stored
// one. Grades without either fact render exactly as before.

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

const bridge = vi.hoisted(() => ({
  getResponseFaqPage: vi.fn(),
  notifyToast: vi.fn(),
  gradeResponseFaqRecord: vi.fn(),
  rerunResponseFaqRecord: vi.fn(),
}));
vi.mock("../../src/domain/sharedResponseFaq", () => bridge);

import ResponseFaqView from "../../src/views/ResponseFaqView.vue";
import { queryClient } from "../../src/realtime/dataQuery";
import { useAuthStore } from "../../src/stores/auth";

const mounted: Array<ReturnType<typeof mount>> = [];

async function mountView(grades: Array<Record<string, unknown>>) {
  const records = [
    {
      record_id: "rag-response::job-1",
      question: "What follows from the passage?",
      text: "Because the passage says X.",
      provider: "openai",
      model: "gen-model",
      grades,
    },
  ];
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/faq", component: ResponseFaqView }],
  });
  await router.push("/faq");
  await router.isReady();
  const pinia = createPinia();
  useAuthStore(pinia).user = { id: "reader", role: "admin", capabilities: [] } as never;
  bridge.getResponseFaqPage.mockResolvedValue({
    records,
    count: records.length,
    total: records.length,
  });
  const wrapper = mount(ResponseFaqView, {
    attachTo: document.body,
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  });
  mounted.push(wrapper);
  await flushPromises();
  return wrapper;
}

describe("ResponseFaqView saved-grade provenance", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    queryClient.clear();
    queryClient.setDefaultOptions({ queries: { retry: false, staleTime: 30_000 } });
    bridge.getResponseFaqPage.mockReset();
  });
  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount());
    queryClient.clear();
  });

  it("warns about self-grading and cites the retained packet on a same-identity grade", async () => {
    const wrapper = await mountView([
      {
        provider: "ollama",
        model: "gen-model",
        graded_at: "2026-01-01T00:00:00+00:00",
        identity_relation: "same",
        same_model_as_generation: true,
        result: { overall: { score: 8 } },
        packet: { contract: "derridai-grading-packet-v1" },
      },
    ]);

    const warning = wrapper.find(".response-faq-grade-selfgrade");
    expect(warning.exists()).toBe(true);
    expect(warning.text()).toContain("Same-model grading warning.");
    expect(warning.text()).toContain("Self-grading can be systematically biased");

    const packet = wrapper.find(".response-faq-grade-packet");
    expect(packet.exists()).toBe(true);
    // The provenance line states retention and cites the contract version.
    expect(packet.text()).toContain("grading packet retained");
    expect(packet.find("code").text()).toBe("derridai-grading-packet-v1");
  });

  it("shows neither banner on a different-identity grade without a packet", async () => {
    const wrapper = await mountView([
      {
        provider: "openai",
        model: "grader-model",
        graded_at: "2026-01-01T00:00:00+00:00",
        identity_relation: "different",
        same_model_as_generation: false,
        result: { overall: { score: 7 } },
      },
    ]);

    expect(wrapper.find(".response-faq-grade-selfgrade").exists()).toBe(false);
    expect(wrapper.find(".response-faq-grade-packet").exists()).toBe(false);
    // The grade itself still renders.
    expect(wrapper.find(".response-faq-grades article").text()).toContain("7");
  });

  it("keeps unknown identity distinct: no self-grading warning, packet line when retained", async () => {
    const wrapper = await mountView([
      {
        provider: "ollama",
        model: "grader-model",
        identity_relation: "unknown",
        same_model_as_generation: false,
        result: { overall: { score: 6 } },
        packet: { contract: "derridai-grading-packet-v1" },
      },
      {
        provider: "ollama",
        model: "grader-model",
        identity_relation: "same",
        same_model_as_generation: true,
        result: { overall: { score: 9 } },
      },
    ]);

    // Each fact is per grade: unknown identity gets no warning, and only the
    // grade that retained a packet gets the provenance line.
    expect(wrapper.findAll(".response-faq-grade-selfgrade")).toHaveLength(1);
    expect(wrapper.findAll(".response-faq-grade-packet")).toHaveLength(1);
    // Both grades render (the view reverses the stored history, newest first).
    // Scoped to the grades grid: nested report components render their own
    // <article> elements.
    const articles = wrapper.findAll(".response-faq-grades > div > article");
    expect(articles).toHaveLength(2);
    expect(articles[0].find(".response-faq-grade-selfgrade").exists()).toBe(true);
    expect(articles[1].find(".response-faq-grade-packet").exists()).toBe(true);
  });
});
