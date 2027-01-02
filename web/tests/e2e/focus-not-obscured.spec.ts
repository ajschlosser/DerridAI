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

// WCAG 2.4.11 Focus Not Obscured (Minimum): when a control receives keyboard
// focus it must not be entirely hidden by author-created content. This suite
// walks the real app with the Tab key and audits every focus stop: a focused
// control fails when another element covers all of it (a sticky bar, dock,
// drawer, or dialog painted on top) or when it sits entirely outside the
// viewport after the browser has scrolled it into view (an off-canvas panel
// whose controls stay tabbable). Partial covering is recorded as a finding,
// not a failure: the control is still visible and operable.
//
// The traversal covers the surfaces the WCAG tracker names — the operations
// dock, sticky bars in the review workspace, drawers, the Focus Review view,
// and dialogs — plus a route sweep of the non-research application routes.
// The research surfaces (/rag and the research components) belong to a
// separate ownership package and are deliberately not traversed here.

const APP = `http://127.0.0.1:${process.env.APP_PORT || "5199"}`;

// The same focusable-element selector the repository's focus-containment
// regressions use.
const FOCUSABLE =
  'button:not([disabled]),[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])';

type StopAudit = {
  label: string;
  fingerprint: string;
  obscuredPoints: number;
  clippedPoints: number;
  obscuredBy: string[];
  fullyObscured: boolean;
  fullyOffViewport: boolean;
  outsideDialog: boolean;
};

type TraversalResult = {
  stops: StopAudit[];
  trap: StopAudit | null;
  cycled: boolean;
};

// Audits whatever currently holds focus. Sample points are a 3x3 grid inset
// inside the element: a point counts as obscured when document.elementFromPoint
// resolves to a different element, and as clipped when it lands outside the
// viewport. Note that elementFromPoint cannot see overlays with
// pointer-events:none or pseudo-element covers; the geometric viewport check
// still catches the off-canvas case those would otherwise hide.
async function auditActiveElement(page: Page, dialogSelector?: string): Promise<StopAudit> {
  return page.evaluate(
    ([selector, dialog]) => {
      const el = document.activeElement as HTMLElement | null;
      if (!el || el === document.body || el === document.documentElement) {
        return {
          label: "(document)",
          fingerprint: "body",
          obscuredPoints: 0,
          clippedPoints: 0,
          obscuredBy: [],
          fullyObscured: false,
          fullyOffViewport: false,
          outsideDialog: false,
        } as StopAudit;
      }
      const describe = (node: Element | null) => {
        if (!node) return "(none)";
        const classes =
          typeof node.className === "string" && node.className.trim()
            ? "." + node.className.trim().split(/\s+/).slice(0, 2).join(".")
            : "";
        const id = node.id ? `#${node.id}` : "";
        return `${node.tagName.toLowerCase()}${id}${classes}`;
      };
      const focusables = Array.from(document.querySelectorAll(selector));
      const index = focusables.indexOf(el);
      const fingerprint = `${index}:${el.tagName.toLowerCase()}`;
      const label =
        el.getAttribute("aria-label") ||
        (el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 60) ||
        el.getAttribute("title") ||
        describe(el);
      const rect = el.getBoundingClientRect();
      const viewportWidth = window.innerWidth;
      const viewportHeight = window.innerHeight;
      let obscuredPoints = 0;
      let clippedPoints = 0;
      const obscures = new Set<string>();
      for (const fx of [0.2, 0.5, 0.8]) {
        for (const fy of [0.2, 0.5, 0.8]) {
          const x = rect.left + rect.width * fx;
          const y = rect.top + rect.height * fy;
          if (x < 0 || y < 0 || x >= viewportWidth || y >= viewportHeight) {
            clippedPoints += 1;
            continue;
          }
          const top = document.elementFromPoint(x, y);
          if (!top) {
            clippedPoints += 1;
            continue;
          }
          if (top === el || el.contains(top) || top.contains(el)) continue;
          obscuredPoints += 1;
          obscures.add(describe(top));
        }
      }
      const intersectsViewport =
        rect.bottom > 0 && rect.right > 0 && rect.top < viewportHeight && rect.left < viewportWidth;
      // An open modal carries the dialog role; some drawers are native <dialog>
      // elements without the attribute. Prefer the caller's explicit selector
      // and fall back to any role-bearing dialog.
      const dialogRoot = dialog
        ? (document.querySelector(dialog) ?? document.querySelector("[role='dialog']"))
        : null;
      return {
        label,
        fingerprint,
        obscuredPoints,
        clippedPoints,
        obscuredBy: [...obscures],
        // 2.4.11 fails when author-created content covers the focused control
        // entirely; a control that never enters the viewport fails the same
        // criterion from the other side.
        fullyObscured: obscuredPoints === 9,
        fullyOffViewport: !intersectsViewport,
        outsideDialog: Boolean(dialogRoot) && !dialogRoot!.contains(el),
      } as StopAudit;
    },
    [FOCUSABLE, dialogSelector ?? null] as const,
  );
}

// Tabs through the page until focus completes a cycle (returns to an earlier
// stop or leaves the document), a maximum number of stops, or two consecutive
// Tabs leave focus on the same element (a trap).
async function traverseKeyboard(
  page: Page,
  options: { maxStops?: number; dialogSelector?: string } = {},
): Promise<TraversalResult> {
  const maxStops = options.maxStops ?? 160;
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur?.());
  const stops: StopAudit[] = [];
  const seen = new Set<string>();
  let previous = "";
  for (let i = 0; i < maxStops; i++) {
    await page.keyboard.press("Tab");
    const audit = await auditActiveElement(page, options.dialogSelector);
    if (audit.fingerprint === "body") return { stops, trap: null, cycled: true };
    if (audit.fingerprint === previous) return { stops, trap: audit, cycled: false };
    if (seen.has(audit.fingerprint)) return { stops, trap: null, cycled: true };
    seen.add(audit.fingerprint);
    previous = audit.fingerprint;
    stops.push(audit);
  }
  return { stops, trap: null, cycled: false };
}

function failureDescription(stop: StopAudit): string {
  return `${stop.label} — obscuredPoints=${stop.obscuredPoints} clipped=${stop.clippedPoints} by=${stop.obscuredBy.join(", ")} offViewport=${stop.fullyOffViewport}`;
}

function expectCleanTraversal(result: TraversalResult, context: string) {
  const trapMessage = result.trap
    ? `${context}: focus is trapped on ${failureDescription(result.trap)}`
    : `${context}: focus traversal completed without a trap`;
  expect(result.trap, trapMessage).toBeNull();
  const failures = result.stops.filter((stop) => stop.fullyObscured || stop.fullyOffViewport);
  expect(
    failures.map(failureDescription),
    `${context}: focused controls fully hidden (WCAG 2.4.11)`,
  ).toEqual([]);
  const escaped = result.stops.filter((stop) => stop.outsideDialog);
  expect(escaped.map(failureDescription), `${context}: focus left the open dialog`).toEqual([]);
}

async function openRoute(page: Page, path: string, role?: "admin" | "researcher") {
  await mockBackend(page, { role });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + path);
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(400);
}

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

for (const route of ROUTES) {
  test(`tabbing through ${route.path} never leaves a focused control fully hidden`, async ({
    page,
  }) => {
    await openRoute(page, route.path, route.role);
    if (route.ready) {
      await expect(
        page.getByText(route.ready).first(),
        `${route.path} did not reach its state`,
      ).toBeVisible({
        timeout: 15_000,
      });
    }
    const result = await traverseKeyboard(page);
    expect(
      result.stops.length,
      `${route.path}: traversal found no focusable controls`,
    ).toBeGreaterThanOrEqual(3);
    expectCleanTraversal(result, route.path);
  });
}

// The record header wraps to a height set by its content and the installed fonts. Forcing a tall
// header keeps this independent of the fonts on the machine running the suite.
test("the record inspector stays clear of a tall sticky record header", async ({ page }) => {
  await openRoute(page, "/record", "researcher");
  await expect(page.getByText(/On Cosmopolitanism/).first()).toBeVisible({ timeout: 15_000 });
  await page.addStyleTag({ content: ".record-workspace-header { min-height: 220px !important; }" });
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await expect
    .poll(() =>
      page.evaluate(() => {
        const header = document.querySelector(".record-workspace-header")!;
        const tabs = document.querySelector(".record-inspector-tabs")!;
        return tabs.getBoundingClientRect().top - header.getBoundingClientRect().bottom;
      }),
    )
    .toBeGreaterThanOrEqual(0);
  // Backwards from the inspector: the browser scrolls each control to the top edge, which is
  // where the sticky header sits.
  await page.locator(".record-inspector-tabs [aria-selected='true']").focus();
  const stops: StopAudit[] = [await auditActiveElement(page)];
  for (let i = 0; i < 6; i++) {
    await page.keyboard.press("Shift+Tab");
    stops.push(await auditActiveElement(page));
  }
  expect(stops.some((stop) => stop.label === "Hide inspector")).toBe(true);
  expectCleanTraversal({ stops, trap: null, cycled: false }, "/record backwards");

  await page.evaluate(() => window.scrollTo(0, 0));
  expectCleanTraversal(await traverseKeyboard(page), "/record with a tall header");
});

// A running job makes the operations dock appear in the top bar on every
// route; its summary and dropdown are focusable chrome that floating panels
// elsewhere could cover.
const runningJob = {
  id: "job-lang-1",
  status: "running",
  mode: "language_dictionary",
  label: "Languages · de-DE",
  stage: "translating",
  stage_detail: "Batch 3 of 9",
  total: 902,
  completed: 310,
  failed: 0,
  request: { code: "de-DE", name: "Deutsch" },
};

test("the operations dock with a running job keeps every focused control visible", async ({
  page,
}) => {
  await mockBackend(page, {
    fixtures: { "/api/jobs": { jobs: [runningJob] }, "/api/jobs/job-lang-1": runningJob },
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + "/");
  const dock = page.locator(".operations-docked-summary");
  await expect(dock, "the dock summary never appeared for the running job").toBeVisible({
    timeout: 15_000,
  });
  expectCleanTraversal(await traverseKeyboard(page), "operations dock");
});

test("the expanded operations dropdown keeps its controls reachable and unobscured", async ({
  page,
}) => {
  await mockBackend(page, {
    fixtures: { "/api/jobs": { jobs: [runningJob] }, "/api/jobs/job-lang-1": runningJob },
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + "/");
  const dock = page.locator(".operations-docked-summary");
  await expect(dock).toBeVisible({ timeout: 15_000 });
  await dock.click();
  await expect(dock, "the dock dropdown never expanded").toHaveAttribute("aria-expanded", "true", {
    timeout: 10_000,
  });
  // Tabbing out of the dock collapses the dropdown: the floating panel must
  // not keep covering page controls once focus has left it (WCAG 2.4.11).
  await page.keyboard.press("Tab");
  await expect(dock, "focus leaving the dock did not collapse the dropdown").toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expectCleanTraversal(await traverseKeyboard(page), "operations dock dropdown");
});

// Below 1050px the search facet panel becomes an off-canvas drawer. While it
// is closed its controls must leave the tab order, or focusing them lands on
// content that is entirely off-screen (WCAG 2.4.11).
test("the closed search facet drawer at narrow width keeps its controls out of the tab order", async ({
  browser,
}) => {
  const context = await browser.newContext({ viewport: { width: 900, height: 800 } });
  const page = await context.newPage();
  await mockBackend(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + "/search");
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(400);
  // The closed drawer is off-canvas; hiding it keeps its controls out of the
  // tab order entirely.
  await expect(page.locator(".search-facet-shell")).toBeHidden();
  const result = await traverseKeyboard(page);
  expect(result.stops.length).toBeGreaterThanOrEqual(3);
  expectCleanTraversal(result, "narrow search with the facet drawer closed");
  await context.close();
});

test("the open search facet drawer at narrow width contains and reveals its focus", async ({
  browser,
}) => {
  const context = await browser.newContext({ viewport: { width: 900, height: 800 } });
  const page = await context.newPage();
  await mockBackend(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + "/search");
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(400);
  await page.getByRole("button", { name: /Filters/ }).click();
  await expect(page.locator(".search-facet-shell.open")).toBeVisible();
  expectCleanTraversal(
    await traverseKeyboard(page, { dialogSelector: ".search-facet-shell" }),
    "open search facet drawer",
  );
  await context.close();
});

// At phone width the primary navigation moves into a modal drawer dialog.
test("the mobile navigation drawer keeps focus inside and fully visible", async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  await mockBackend(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + "/");
  await page.waitForLoadState("networkidle");
  await page.getByRole("button", { name: "Open navigation" }).click();
  const drawer = page.getByRole("dialog", { name: "Primary navigation" });
  await expect(drawer).toBeVisible();
  expectCleanTraversal(
    await traverseKeyboard(page, { dialogSelector: ".mobile-navigation-drawer" }),
    "mobile navigation drawer",
  );
  await context.close();
});

// Focus Review is the review workspace's modal focus mode: the same record
// panes without the queue, teleported to the end of the body.
test("the Focus Review view keeps its focused controls visible and focus contained", async ({
  page,
}) => {
  await mockBackend(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + "/pdf");
  await expect(page.locator(".review-grid")).toBeVisible({ timeout: 15_000 });
  await page.locator("button.record-row").first().click();
  const focusButton = page.getByRole("button", { name: "Focus view" });
  await expect(focusButton).toBeEnabled({ timeout: 10_000 });
  await focusButton.click();
  const focusReview = page.locator(".focus-review[role='dialog']");
  await expect(focusReview, "the Focus Review view never opened").toBeVisible({ timeout: 10_000 });
  expectCleanTraversal(
    await traverseKeyboard(page, { dialogSelector: ".focus-review" }),
    "Focus Review",
  );
});

// Dialogs and menus that open over the app: focus must stay inside, and the
// dialog's own sticky chrome must not cover the controls around its edges.
const DIALOG_STATES: {
  id: string;
  path: string;
  open: (page: Page) => Promise<void>;
  ready: (page: Page) => ReturnType<Page["getByRole"]>;
  dialog: string;
}[] = [
  {
    id: "roles create dialog",
    path: "/roles",
    open: async (page) => {
      await page.getByRole("button", { name: /^Create role$/ }).click();
    },
    ready: (page) => page.getByRole("dialog"),
    dialog: "[role='dialog']",
  },
  {
    id: "top bar help dialog",
    path: "/settings",
    open: async (page) => {
      await page.locator(".topbar-chrome").getByRole("button", { name: "Help" }).click();
    },
    ready: (page) => page.getByRole("heading", { name: "Using DerridAI" }),
    dialog: ".ui-dialog",
  },
  {
    id: "account menu",
    path: "/settings",
    open: async (page) => {
      await page.getByRole("button", { name: /Account menu for / }).click();
    },
    ready: (page) => page.getByRole("dialog", { name: "Account menu" }),
    dialog: ".topbar-account-panel",
  },
  {
    id: "language install dialog",
    path: "/locale",
    open: async (page) => {
      await page.getByRole("button", { name: /Install language/ }).click();
    },
    ready: (page) => page.getByRole("dialog"),
    dialog: "[role='dialog']",
  },
];

for (const state of DIALOG_STATES) {
  test(`the open ${state.id} contains focus and keeps it fully visible`, async ({ page }) => {
    await openRoute(page, state.path);
    await state.open(page);
    await expect(state.ready(page).first()).toBeVisible({ timeout: 10_000 });
    expectCleanTraversal(await traverseKeyboard(page, { dialogSelector: state.dialog }), state.id);
  });
}
