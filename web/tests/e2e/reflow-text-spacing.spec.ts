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

// WCAG 1.4.10 Reflow: at a 320 CSS px viewport width the content must not
// require scrolling in two dimensions. WCAG 1.4.12 Text Spacing: with the
// standard override set applied (line height 1.5, paragraph bottom spacing 2x
// the font size, letter spacing 0.12em, word spacing 0.16em) no content may be
// clipped, shaped, or lost.
//
// Clipping is detected the way overflow:hidden reports it: an element whose
// scroll size exceeds its client size under hidden/clip overflow is cutting
// content off. The check is a baseline diff — the same audit runs before and
// after injecting the overrides, and only clip findings that are NEW under
// the overrides fail. Text that is already ellipsized or tight at normal
// spacing is a pre-existing design state (or a separate criterion's problem),
// not a text-spacing regression.
//
// Overlay occlusion is deliberately out of scope: the 2.4.11 traversal
// harness (focus-not-obscured.spec.ts) covers author-created covering
// content, and a generic pairwise-overlap heuristic would false-positive on
// sticky bars, which overlay scrollable content by design. Page-level reflow
// also does not judge component-level horizontal scrolling (wide tables
// inside their own scroll container), which the success criterion permits
// for content that genuinely needs two dimensions.

const APP = `http://127.0.0.1:${process.env.APP_PORT || "5199"}`;

// The same substantive non-research routes the 2.4.11 traversal covers.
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

// The WCAG 1.4.12 override set, applied to every element. Paragraph bottom
// spacing is 2x the paragraph's own font size (em on the p element).
const TEXT_SPACING_STYLE = `
  * {
    line-height: 1.5 !important;
    letter-spacing: 0.12em !important;
    word-spacing: 0.16em !important;
  }
  p { margin-bottom: 2em !important; }
`;

const TOLERANCE_PX = 2;

async function openRoute(page: Page, path: string, role?: "admin" | "researcher") {
  await mockBackend(page, { role });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + path);
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(400);
}

type ReflowAudit = { pageOverflows: boolean; detail: string };

async function auditReflow(page: Page): Promise<ReflowAudit> {
  return page.evaluate((tol) => {
    const doc = document.documentElement;
    const body = document.body;
    const viewportWidth = window.innerWidth;
    const describe = (node: Element) => {
      const classes =
        typeof node.className === "string" && node.className.trim()
          ? "." + node.className.trim().split(/\s+/)[0]
          : "";
      const id = node.id ? `#${node.id}` : "";
      return `${node.tagName.toLowerCase()}${id}${classes}`;
    };
    const docOverflow = doc.scrollWidth > viewportWidth + tol;
    const bodyOverflow = body.scrollWidth > viewportWidth + tol;
    // Diagnostics for the failure message only: visible in-flow elements
    // reaching past the right viewport edge.
    const offenders: string[] = [];
    if (docOverflow || bodyOverflow) {
      for (const el of Array.from(document.querySelectorAll("body *"))) {
        if (offenders.length >= 8) break;
        const style = getComputedStyle(el);
        if (style.position === "fixed" || style.visibility === "hidden" || style.display === "none")
          continue;
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) continue;
        if (rect.right > viewportWidth + tol) {
          offenders.push(`${describe(el)} right=${Math.round(rect.right)}`);
        }
      }
    }
    return {
      pageOverflows: docOverflow || bodyOverflow,
      detail: `documentElement.scrollWidth=${doc.scrollWidth} body.scrollWidth=${body.scrollWidth} viewport=${viewportWidth}${
        offenders.length ? `; elements past the right edge: ${offenders.join(", ")}` : ""
      }`,
    };
  }, TOLERANCE_PX);
}

// Clip findings are identity keys (element descriptor + occurrence index +
// axis) so the baseline diff compares what is clipped, not by how much; the
// measured amounts ride along for the failure message only.
type ClipFinding = { key: string; detail: string };

async function auditClippedText(page: Page): Promise<ClipFinding[]> {
  return page.evaluate((tol) => {
    const findings: ClipFinding[] = [];
    const describe = (node: Element) => {
      const classes =
        typeof node.className === "string" && node.className.trim()
          ? "." + node.className.trim().split(/\s+/)[0]
          : "";
      const id = node.id ? `#${node.id}` : "";
      return `${node.tagName.toLowerCase()}${id}${classes}`;
    };
    const occurrences = new Map<string, number>();
    for (const el of Array.from(document.querySelectorAll("body *"))) {
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") continue;
      if (el === document.documentElement || el === document.body) continue;
      const rect = el.getBoundingClientRect();
      // Sub-2px boxes are the screen-reader-only clip pattern (1px width and
      // height with hidden overflow) or collapsed placeholders; their
      // "clipping" is the technique, not lost content.
      if (rect.width < 2 || rect.height < 2) continue;
      const clipsX =
        (style.overflowX === "hidden" || style.overflowX === "clip") &&
        el.scrollWidth > el.clientWidth + tol;
      const clipsY =
        (style.overflowY === "hidden" || style.overflowY === "clip") &&
        el.scrollHeight > el.clientHeight + tol;
      if (!clipsX && !clipsY) continue;
      const label = describe(el);
      const seen = occurrences.get(label) ?? 0;
      occurrences.set(label, seen + 1);
      if (clipsX) {
        findings.push({
          key: `${label}#${seen}:x`,
          detail: `${label}#${seen}:x scrollWidth=${el.scrollWidth} clientWidth=${el.clientWidth}`,
        });
      }
      if (clipsY) {
        findings.push({
          key: `${label}#${seen}:y`,
          detail: `${label}#${seen}:y scrollHeight=${el.scrollHeight} clientHeight=${el.clientHeight}`,
        });
      }
    }
    return findings;
  }, TOLERANCE_PX);
}

function formatFindings(findings: string[], limit = 12): string {
  const head = findings.slice(0, limit).join("; ");
  return findings.length > limit ? `${head}; …and ${findings.length - limit} more` : head;
}

for (const route of ROUTES) {
  test(`${route.path} reflows at 320 CSS px and survives the WCAG text-spacing overrides`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 800 });
    await openRoute(page, route.path, route.role);
    if (route.ready) {
      await expect(
        page.getByText(route.ready).first(),
        `${route.path} did not reach its state`,
      ).toBeVisible({ timeout: 15_000 });
    }

    // 1.4.10: no two-dimensional scrolling at 320 CSS px.
    const reflow = await auditReflow(page);
    expect(
      reflow.pageOverflows,
      `${route.path}: the page scrolls horizontally at 320 CSS px (WCAG 1.4.10) — ${reflow.detail}`,
    ).toBe(false);

    // 1.4.12: only clip findings that are NEW under the overrides fail.
    const baseline = await auditClippedText(page);
    await page.addStyleTag({ content: TEXT_SPACING_STYLE });
    await page.waitForTimeout(250);
    const overridden = await auditClippedText(page);
    const baselineKeys = new Set(baseline.map((finding) => finding.key));
    const newlyClipped = overridden.filter((finding) => !baselineKeys.has(finding.key));
    expect(
      newlyClipped,
      `${route.path}: the text-spacing overrides clip content (WCAG 1.4.12) — ${formatFindings(
        newlyClipped.map((finding) => finding.detail),
      )}`,
    ).toEqual([]);
  });
}

// Long names force the condition directly, so this does not depend on installed font metrics.
test("long provider and model names wrap in the provider summary at 320 CSS px", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await openRoute(page, "/locale");
  const copy = page.locator(".provider-summary-copy").first();
  await expect(copy).toBeVisible({ timeout: 15_000 });
  const clipped = await copy.evaluate((element) => {
    const lines = Array.from(element.querySelectorAll<HTMLElement>("b, small"));
    for (const line of lines) line.textContent = "organization/a-very-long-model-name:latest-q8";
    return lines.filter((line) => line.scrollWidth > line.clientWidth).map((line) => line.tagName);
  });
  expect(clipped).toEqual([]);
});
