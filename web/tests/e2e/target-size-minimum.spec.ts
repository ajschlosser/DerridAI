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

// WCAG 2.5.8 Target Size (Minimum): pointer targets are at least 24 by 24
// CSS pixels, or a 24-pixel-diameter circle around the target does not
// intersect the circles of other targets (the spacing exception). This suite
// measures the rendered hitbox of every interactive target on the surfaces
// the WCAG tracker names — the relation map, the semantic map, and the
// bespoke compact controls in the review workspaces — and fails on targets
// below 24x24 that do not satisfy the spacing exception.
//
// The spacing check follows the common implementation: for an undersized
// target, a 24x24 box centered on the target intersects any other target's
// rect when the spacing is too tight to reach it safely; when no other
// target comes close, the undersized target still passes because its
// surroundings give it the full 24 pixels.

const APP = `http://127.0.0.1:${process.env.APP_PORT || "5199"}`;

// The repository's focusable selector plus the ARIA-role variants the map
// surfaces use (graph nodes and switches are not native controls).
const TARGETS =
  'button:not([disabled]),[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"]),[role="button"],[role="checkbox"],[role="switch"]';

const MIN_TARGET_PX = 24;

type TargetReport = {
  label: string;
  context: string;
  width: number;
  height: number;
  undersized: boolean;
  spacingFails: boolean;
  neighbors: string[];
};

async function auditTargets(page: Page): Promise<TargetReport[]> {
  return page.evaluate(
    ([selector, min]) => {
      const describe = (node: Element) => {
        // SVG elements carry an SVGAnimatedString className; plain elements
        // carry a string.
        const rawClass = (node as { className?: string | { baseVal?: string } }).className;
        const firstTwo = (value: string) => value.trim().split(/\s+/).slice(0, 2).join(".");
        const classes =
          typeof rawClass === "string" && rawClass.trim()
            ? "." + firstTwo(rawClass)
            : rawClass && typeof rawClass === "object" && rawClass.baseVal
              ? "." + firstTwo(rawClass.baseVal)
              : "";
        const id = node.id ? `#${node.id}` : "";
        return `${node.tagName.toLowerCase()}${id}${classes}`;
      };
      // The pointer target of an element is its box plus any absolutely
      // positioned pseudo-element that actually receives pointer events
      // (hit-area extensions like the review splitters'). Insets resolve
      // against the padding box, so negative values grow outward.
      const effectiveBox = (el: Element, rect: DOMRect) => {
        const styles = getComputedStyle(el);
        const px = (value: string) => parseFloat(value) || 0;
        const paddingBox = {
          left: rect.left + px(styles.borderLeftWidth),
          right: rect.right - px(styles.borderRightWidth),
          top: rect.top + px(styles.borderTopWidth),
          bottom: rect.bottom - px(styles.borderBottomWidth),
        };
        let left = rect.left;
        let right = rect.right;
        let top = rect.top;
        let bottom = rect.bottom;
        for (const pseudo of ["::before", "::after"]) {
          const style = getComputedStyle(el, pseudo);
          if (style.content === "none" || style.position !== "absolute") continue;
          if (style.pointerEvents === "none") continue;
          if (
            style.top === "auto" ||
            style.bottom === "auto" ||
            style.left === "auto" ||
            style.right === "auto"
          )
            continue;
          left = Math.min(left, paddingBox.left + px(style.left));
          right = Math.max(right, paddingBox.right - px(style.right));
          top = Math.min(top, paddingBox.top + px(style.top));
          bottom = Math.max(bottom, paddingBox.bottom - px(style.bottom));
        }
        return { left, right, top, bottom };
      };
      const rects: {
        el: Element;
        box: { left: number; right: number; top: number; bottom: number };
      }[] = [];
      for (const el of Array.from(document.querySelectorAll(selector))) {
        const style = getComputedStyle(el);
        if (style.display === "none" || style.visibility === "hidden") continue;
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) continue;
        if (rect.bottom <= 0 || rect.top >= window.innerHeight) continue;
        if (rect.right <= 0 || rect.left >= window.innerWidth) continue;
        rects.push({ el, box: effectiveBox(el, rect) });
      }
      const reports: TargetReport[] = [];
      for (const { el, box } of rects) {
        const width = box.right - box.left;
        const height = box.bottom - box.top;
        const undersized = width < min || height < min;
        // The spacing exception: a min-by-min box centered on this target must
        // not intersect any other target's rect.
        const centerX = box.left + width / 2;
        const centerY = box.top + height / 2;
        const half = min / 2;
        const neighbors: string[] = [];
        for (const other of rects) {
          if (other.el === el) continue;
          if (el.contains(other.el) || other.el.contains(el)) continue;
          const o = other.box;
          const intersects =
            centerX - half < o.right &&
            centerX + half > o.left &&
            centerY - half < o.bottom &&
            centerY + half > o.top;
          if (intersects) neighbors.push(describe(other.el));
        }
        const label = el.closest("label");
        reports.push({
          label: describe(el),
          context:
            (label ? `in ${describe(label)}` : "") +
            (el.getAttribute("aria-label") || el.getAttribute("title") || "") +
            ((el.textContent || "").trim()
              ? ` "${(el.textContent || "").trim().slice(0, 24)}"`
              : ""),
          width: Math.round(width * 10) / 10,
          height: Math.round(height * 10) / 10,
          undersized,
          spacingFails: undersized && neighbors.length > 0,
          neighbors,
        });
      }
      return reports;
    },
    [TARGETS, MIN_TARGET_PX] as const,
  );
}

function failureLines(reports: TargetReport[]): string[] {
  return reports
    .filter((report) => report.spacingFails)
    .map(
      (report) =>
        `${report.label} ${report.width}x${report.height}${report.context ? ` [${report.context}]` : ""} near ${report.neighbors.slice(0, 3).join(", ")}`,
    );
}

async function openRoute(page: Page, path: string, role?: "admin" | "researcher") {
  await mockBackend(page, { role });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(APP + path);
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(500);
}

// The surfaces the WCAG tracker names for 2.5.8: the two maps plus the
// review workspaces whose bespoke compact controls (tiny buttons, queue
// checkboxes, row actions) are the bespoke targets.
const ROUTES: { path: string; role?: "admin" | "researcher"; ready?: RegExp }[] = [
  { path: "/relationships" },
  { path: "/semantic-map" },
  { path: "/corpus-builder" },
  { path: "/pdf", ready: /Review queue/ },
  { path: "/records" },
  { path: "/locale", ready: /Locale/ },
];

for (const route of ROUTES) {
  test(`${route.path} keeps pointer targets at least 24x24 CSS px`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await openRoute(page, route.path, route.role);
    if (route.ready) {
      await expect(
        page.getByText(route.ready).first(),
        `${route.path} did not reach its state`,
      ).toBeVisible({ timeout: 15_000 });
    }
    const reports = await auditTargets(page);
    expect(reports.length, `${route.path}: the audit found no interactive targets`).toBeGreaterThan(
      0,
    );
    const undersized = reports.filter((report) => report.undersized);
    const failures = failureLines(reports);
    expect(
      failures,
      `${route.path}: targets below 24x24 CSS px whose 24px spacing circle reaches another target (WCAG 2.5.8): ${
        failures.join("; ") || "none"
      } — undersized but spacing-passing: ${
        undersized
          .filter((report) => !report.spacingFails)
          .map(
            (report) =>
              `${report.label} ${report.width}x${report.height}${report.context ? ` [${report.context}]` : ""}`,
          )
          .join(", ") || "none"
      }`,
    ).toEqual([]);
  });
}
