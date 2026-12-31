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

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import DashboardMetricCarousel from "../../src/components/dashboard/DashboardMetricCarousel.vue";

function barChart(id: string, title: string, values: { key: string; value: number }[]) {
  return {
    id,
    type: "bars",
    title,
    values,
    format: (value: number) => Number(value).toLocaleString(),
  };
}

const filled = [
  barChart("average", "Top 5 works by average record length", [
    { key: "Of Grammatology", value: 1240 },
    { key: "Glas", value: 610 },
  ]),
  barChart("words", "Top 5 works by total words", [{ key: "Of Grammatology", value: 98000 }]),
  barChart("records", "Top 5 works by record count", [{ key: "Glas", value: 12 }]),
];

function mountCarousel(overrides: Record<string, unknown> = {}) {
  return mount(DashboardMetricCarousel, {
    props: { metrics: filled, activeIndex: 0, loading: false, ...overrides },
  });
}

describe("DashboardMetricCarousel", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("pages through charts and reports steps when the charts hold data", async () => {
    const wrapper = mountCarousel();
    expect(wrapper.get(".dashboard-metric-controls span").text()).toBe("1 / 3");
    expect(wrapper.findAll(".dashboard-metric-dots button")).toHaveLength(3);
    expect(wrapper.get("#dashMetricNext").attributes("disabled")).toBeUndefined();

    await wrapper.get("#dashMetricNext").trigger("click");
    expect(wrapper.emitted("step")?.at(-1)).toEqual([1]);

    await wrapper.get("#dashMetricPrev").trigger("click");
    expect(wrapper.emitted("step")?.at(-1)).toEqual([-1]);
  });

  it("selects a chart from the dot strip, including via the keyboard", async () => {
    const wrapper = mountCarousel({ activeIndex: 1 });
    const dots = wrapper.findAll(".dashboard-metric-dots button");
    expect(dots[1].attributes("aria-selected")).toBe("true");

    await dots[2].trigger("click");
    expect(wrapper.emitted("select")?.at(-1)).toEqual([2]);

    await dots[0].trigger("keydown", { key: "ArrowLeft" });
    expect(wrapper.emitted("select")?.at(-1)).toEqual([0]);
    await dots[0].trigger("keydown", { key: "End" });
    expect(wrapper.emitted("select")?.at(-1)).toEqual([2]);
  });

  it("stands the pager and dots down on an empty corpus", () => {
    // The dashboard always defines the same chart set, so an empty corpus
    // renders five empty charts. A "1 / 5" pager over them reads like broken
    // pagination; the controls must step aside and say so with an em dash.
    const wrapper = mountCarousel({
      metrics: filled.map((chart) => ({ ...chart, values: [] })),
    });
    expect(wrapper.get(".dashboard-metric-controls span").text()).toBe("—");
    expect(wrapper.get("#dashMetricPrev").attributes("disabled")).toBeDefined();
    expect(wrapper.get("#dashMetricNext").attributes("disabled")).toBeDefined();
    expect(wrapper.find(".dashboard-metric-dots").exists()).toBe(false);
  });

  it("shows the loading state while the first read is in flight", () => {
    const wrapper = mountCarousel({ loading: true });
    expect(wrapper.find(".dashboard-metric-body").exists()).toBe(false);
    expect(wrapper.text()).toContain("Loading");
  });
});
