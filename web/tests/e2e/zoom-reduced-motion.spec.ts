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

import { expect, test, type Page } from "@playwright/test";
import { mockBackend } from "./support/mock-backend";

// RESEARCH_WORKSPACE_UX_IMPLEMENTATION_PLAN.md §15 item 6 left the
// 200-400% zoom and reduced-motion reviews manual. This suite automates the
// two that automation can honestly cover; the screen-reader review stays
// manual (no NVDA/VoiceOver on this machine) and the keyboard-only review
// lives in the 2.4.11 traversal harness rather than being duplicated here.
//
// Zoom equivalence: browser zoom at z percent on a 1280px window gives the
// layout a 1280/z CSS px viewport, so setting the viewport to 1280/z is the
// faithful reflow test for that zoom level. The 320px level duplicates the
// reflow harness's narrow-viewport pass on these routes by design; the
// intermediate levels are the new coverage.
//
// Reduced motion: with prefers-reduced-motion: reduce set, no animation may
// still be running once the page has settled. A spinner or transition that
// ignores the user preference is the defect this pass looks for. The app
// layers per-component reduce gates on top of two universal `*` resets
// (legacy/lineage and home-and-operations-dock CSS); mutation sanity broke
// every layer for one animated element and confirmed this suite fires on
// `/` and `/operations`, so the check guards the whole chain, not one gate.

const APP = `http://127.0.0.1:${process.env.APP_PORT || "5199"}`;

const ROUTES: { path: string; role?: "admin" | "researcher"; ready?: RegExp }[] = [
  { path: "/" },
  { path: "/search" },
  { path: "/records" },
  { path: "/record", role: "researcher", ready: /On Cosmopolitanism/ },
  { path: "/faq" },
  { path: "/works" },
  { path: "/compare" },
  { path: "/settings", ready: /Settings/i },
  { path: "/locale", ready: /Locale/ },
  { path: "/operations" },
  { path: "/help" },
  { path: "/users", ready: /Users & roles/ },
  { path: "/roles", ready: /Roles & permissions/ },
  { path: "/sources" },
  { path: "/pipelines" },
  { path: "/schemas" },
  { path: "/providers" },
  { path: "/metadata-memory" },
  { path: "/response-cache" },
  { path: "/annotations" },
  { path: "/relationships" },
  { path: "/semantic-map" },
  { path: "/databases" },
  { path: "/source-explorer" },
  { path: "/corpus-builder" },
  { path: "/pdf", ready: /Review queue/ },
];

// Representative routes for the zoom-equivalence reflow pass: the research
// surface the plan item belongs to, plus the dense shell and record views.
const ZOOM_ROUTES: { path: string; role?: "admin" | "researcher"; ready?: RegExp }[] = [
  { path: "/" },
  { path: "/rag" },
  { path: "/compare" },
  { path: "/records" },
  { path: "/providers" },
];

const ZOOM_LEVELS = [2, 3, 4];

async function openRoute(page: Page, path: string, role?: "admin" | "researcher", ready?: RegExp) {
  await mockBackend(page, { role });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + path);
  await page.waitForLoadState("networkidle");
  if (ready) {
    await expect(page.getByText(ready).first(), `${path} did not reach its state`).toBeVisible({
      timeout: 15_000,
    });
  }
  await page.waitForTimeout(600);
}

for (const route of ROUTES) {
  test(`${route.path} honors prefers-reduced-motion`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await openRoute(page, route.path, route.role, route.ready);
    const running = await page.evaluate(() =>
      // Document.getAnimations() walks the whole document tree by default;
      // the options form is newer than the TS DOM lib, so the no-arg call is
      // both typed and equivalent. AnimationEffect.target exists in Chromium
      // but predates the lib's AnimationEffect typing.
      document
        .getAnimations()
        .filter((animation) => animation.playState === "running")
        .map((animation) => {
          const effect = animation.effect as
            | (AnimationEffect & { target: EventTarget | null })
            | null;
          const target = effect?.target;
          if (target instanceof Element) {
            const label = target.getAttribute("class") || target.tagName.toLowerCase();
            return label.slice(0, 60);
          }
          return "document";
        }),
    );
    expect(running, `${route.path} still animates with prefers-reduced-motion: reduce`).toEqual([]);
  });
}

for (const route of ZOOM_ROUTES) {
  for (const zoom of ZOOM_LEVELS) {
    test(`${route.path} reflows at ${zoom * 100}% zoom`, async ({ page }) => {
      await page.setViewportSize({ width: Math.round(1280 / zoom), height: 900 });
      await openRoute(page, route.path, route.role, route.ready);
      const overflow = await page.evaluate(() => ({
        scroll: document.documentElement.scrollWidth,
        client: document.documentElement.clientWidth,
      }));
      expect(
        overflow.scroll,
        `${route.path} scrolls horizontally at ${zoom * 100}% zoom ` +
          `(${overflow.scroll}px content in a ${overflow.client}px viewport)`,
      ).toBeLessThanOrEqual(overflow.client + 1);
    });
  }
}
