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
import { nextTick } from "vue";
import { describe, expect, it, vi } from "vitest";
import DocumentLayoutRegionLayer from "../../src/components/DocumentLayoutRegionLayer.vue";
import DocumentStructureConfigurator from "../../src/components/DocumentStructureConfigurator.vue";
import { MAX_LAYOUT_REGIONS, type LayoutRegion } from "../../src/domain/documentLayoutRegions";

vi.mock("../../src/api/corpus", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../src/api/corpus")>();
  return {
    ...actual,
    corpusBuilderApi: {
      ...actual.corpusBuilderApi,
      blocks: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    },
  };
});

type Rect = { x0: number; y0: number; x1: number; y1: number };

// The region layer measures pointer gestures against its own bounding box.
// Tests give it a deterministic 600x800 box, so a client coordinate is a
// simple fraction of the page: (300, 400) is the exact centre.
const LAYER_BOX = {
  left: 0,
  top: 0,
  width: 600,
  height: 800,
  right: 600,
  bottom: 800,
  x: 0,
  y: 0,
  toJSON: () => ({}),
};

function withLayerBox(wrapper: any) {
  const layer = wrapper.get(".region-layer").element as HTMLElement;
  layer.getBoundingClientRect = () => LAYER_BOX as DOMRect;
}

function pointer(wrapper: any, type: string, clientX: number, clientY: number) {
  wrapper.get(".region-layer").element.dispatchEvent(
    new PointerEvent(type, {
      button: 0,
      pointerId: 1,
      clientX,
      clientY,
      bubbles: true,
      cancelable: true,
    }),
  );
}

function buttonByText(wrapper: any, text: string) {
  const button = wrapper.findAll("button").find((node: any) => node.text().includes(text));
  if (!button) throw new Error(`Button not found: ${text}`);
  return button;
}

function assetFixture(overrides: Record<string, unknown> = {}): any {
  return {
    asset_id: "asset-regions",
    sha256: "sha",
    filename: "book.pdf",
    created_at: "",
    page_count: 3,
    block_count: 0,
    ocr_pages: 0,
    warnings: [],
    metadata: {},
    document_layout: {
      page_layout: "single",
      reading_order: "left_to_right",
      thread_mode: "continuous",
      unit_policy: { mode: "default" },
      layout_regions: [],
    },
    pages: [{ pdf_page: 1, width: 612, height: 792 }],
    ...overrides,
  };
}

function mountConfigurator(
  asset: any = assetFixture(),
  options: { disabled?: boolean; renderOverlay?: boolean; attachTo?: boolean } = {},
) {
  return mount(DocumentStructureConfigurator, {
    props: {
      asset,
      pdfUrl: "/book.pdf",
      blocks: [],
      disabled: options.disabled ?? false,
    },
    // The keyboard test focuses the control, which requires the component to
    // live in the document. The shared setup clears document.body between
    // tests, so attached nodes never leak into other tests.
    attachTo: options.attachTo ? document.body : undefined,
    global: {
      stubs: {
        PdfEvidenceViewer: options.renderOverlay
          ? { template: '<div><slot name="overlay" /></div>' }
          : true,
        PdfPageLabelEditor: true,
      },
    },
  });
}

function regionFixture(count: number) {
  return Array.from({ length: count }, (_, index) => ({
    id: index === 0 ? "main" : `r${index}`,
    role: index === 0 ? "main" : "infobox",
    thread: "thread_a",
    language: "",
    flow: index === 0 ? "with_main" : "separate",
    x0: 0,
    y0: 0,
    x1: 0.5,
    y1: 0.5,
    applies_to: "all",
    page_start: null,
    page_end: null,
    page: null,
    label: "",
  }));
}

describe("DocumentStructureConfigurator add-region control", () => {
  it("creates a layout region from the Add region button without any pointer drag", async () => {
    const wrapper = mountConfigurator();
    const add = buttonByText(wrapper, "Add region");
    expect(add.attributes("disabled")).toBeUndefined();
    await add.trigger("click");
    // The main region plus the new one, and no drawing mode was involved.
    expect(wrapper.findAll(".region-list li")).toHaveLength(2);
    expect(wrapper.get(".region-list").text()).toContain("Infobox");
    expect(wrapper.find(".draw-hint").exists()).toBe(false);
    // The draft changed, so the save control becomes available.
    expect(wrapper.get(".structure-save button").attributes("disabled")).toBeUndefined();
  });

  it("is a focusable native button whose activation announces the new region through a live status region", async () => {
    const wrapper = mountConfigurator(assetFixture(), { attachTo: true });
    const add = buttonByText(wrapper, "Add region");
    const element = add.element as HTMLButtonElement;
    expect(element.tagName).toBe("BUTTON");
    expect(element.tabIndex).toBeGreaterThanOrEqual(0);
    element.focus();
    expect(document.activeElement).toBe(element);
    // A native button fires click when activated with Enter or Space.
    await add.trigger("click");
    expect(wrapper.findAll(".region-list li")).toHaveLength(2);
    const status = wrapper.get(".region-announcement");
    expect(status.attributes("role")).toBe("status");
    expect(status.text()).toContain("Region added.");
    expect(status.text()).toContain("2 regions");
  });

  it("disables the Add region button at the region limit and while the configurator is disabled", () => {
    const layout = {
      page_layout: "single",
      reading_order: "left_to_right",
      thread_mode: "continuous",
      unit_policy: { mode: "default" },
      layout_regions: regionFixture(MAX_LAYOUT_REGIONS),
    };
    const atLimit = mountConfigurator(assetFixture({ document_layout: layout }));
    expect(buttonByText(atLimit, "Add region").attributes("disabled")).toBeDefined();
    const disabledConfig = mountConfigurator(assetFixture(), { disabled: true });
    expect(buttonByText(disabledConfig, "Add region").attributes("disabled")).toBeDefined();
  });

  it("still creates a region by dragging on the page while drawing mode is on", async () => {
    const wrapper = mountConfigurator(assetFixture(), { renderOverlay: true });
    await buttonByText(wrapper, "Draw on this page").trigger("click");
    expect(wrapper.find(".draw-hint").exists()).toBe(true);
    withLayerBox(wrapper);
    // Drag from (0.2, 0.2) to (0.6, 0.7) of the page.
    pointer(wrapper, "pointerdown", 120, 160);
    pointer(wrapper, "pointermove", 360, 560);
    pointer(wrapper, "pointerup", 360, 560);
    await nextTick();
    expect(wrapper.findAll(".region-list li")).toHaveLength(2);
    expect(wrapper.find(".band[data-role='infobox']").exists()).toBe(true);
    // The completed drag leaves drawing mode, as before.
    expect(wrapper.find(".draw-hint").exists()).toBe(false);
  });
});

describe("DocumentLayoutRegionLayer click-to-place", () => {
  function mountLayer(drawing = true) {
    const wrapper = mount(DocumentLayoutRegionLayer, {
      props: { regions: [], page: 1, labels: {}, drawing },
    });
    withLayerBox(wrapper);
    return wrapper;
  }

  it("places a default-sized region on a single click without dragging", () => {
    const wrapper = mountLayer();
    pointer(wrapper, "pointerdown", 300, 400);
    pointer(wrapper, "pointerup", 300, 400);
    const draws = wrapper.emitted("draw");
    expect(draws).toHaveLength(1);
    const rect = draws?.[0]?.[0] as Rect;
    // Centre (0.5, 0.5) with the 0.42 x 0.28 default footprint.
    expect(rect.x0).toBeCloseTo(0.29);
    expect(rect.y0).toBeCloseTo(0.36);
    expect(rect.x1).toBeCloseTo(0.71);
    expect(rect.y1).toBeCloseTo(0.64);
  });

  it("still emits the drawn rectangle when the pointer travels beyond the click threshold", () => {
    const wrapper = mountLayer();
    pointer(wrapper, "pointerdown", 120, 160);
    pointer(wrapper, "pointermove", 360, 560);
    pointer(wrapper, "pointerup", 360, 560);
    const rect = wrapper.emitted("draw")?.[0]?.[0] as Rect;
    expect(rect.x0).toBeCloseTo(0.2);
    expect(rect.y0).toBeCloseTo(0.2);
    expect(rect.x1).toBeCloseTo(0.6);
    expect(rect.y1).toBeCloseTo(0.7);
  });

  it("treats movement below the drag threshold as a click and places the default region", () => {
    const wrapper = mountLayer();
    // Press near the top-left corner and wiggle by less than the threshold.
    pointer(wrapper, "pointerdown", 100, 100);
    pointer(wrapper, "pointermove", 105, 105);
    pointer(wrapper, "pointerup", 105, 105);
    const rect = wrapper.emitted("draw")?.[0]?.[0] as Rect;
    // The default footprint centres on the press point and clamps into the page.
    expect(rect.x0).toBeCloseTo(0);
    expect(rect.y0).toBeCloseTo(0);
    expect(rect.x1).toBeCloseTo(0.42);
    expect(rect.y1).toBeCloseTo(0.28);
  });

  it("does not place a region when drawing mode is off", () => {
    const wrapper = mountLayer(false);
    pointer(wrapper, "pointerdown", 300, 400);
    pointer(wrapper, "pointerup", 300, 400);
    expect(wrapper.emitted("draw")).toBeUndefined();
  });

  it("keeps keyboard move, resize, and delete working on a focused region band", async () => {
    const box: LayoutRegion = {
      id: "box",
      role: "infobox",
      thread: "thread_b",
      language: "",
      flow: "separate",
      x0: 0.52,
      y0: 0.08,
      x1: 0.94,
      y1: 0.36,
      applies_to: "all",
      page_start: null,
      page_end: null,
      page: null,
      label: "",
    };
    const wrapper = mount(DocumentLayoutRegionLayer, {
      props: { regions: [box], page: 1, labels: { box: "Infobox" } },
    });
    const band = wrapper.get(".band[role='button']");
    await band.trigger("keydown", { key: "ArrowRight" });
    let updates = wrapper.emitted("update");
    expect(updates).toHaveLength(1);
    const moved = updates?.[0]?.[0] as Rect;
    expect(moved.x0).toBeCloseTo(0.53);
    expect(moved.x1).toBeCloseTo(0.95);
    await band.trigger("keydown", { key: "ArrowDown", shiftKey: true });
    updates = wrapper.emitted("update");
    expect(updates).toHaveLength(2);
    const grown = updates?.[1]?.[0] as Rect;
    expect(grown.y1).toBeCloseTo(0.37);
    // A resize changes the edited edge only; the region did not move.
    expect(grown.x0).toBeCloseTo(0.52);
    await band.trigger("keydown", { key: "Delete" });
    expect(wrapper.emitted("remove")?.[0]?.[0]).toBe("box");
  });
});
