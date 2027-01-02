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

import { describe, expect, it } from "vitest";
import router, { APP_ROUTES } from "../../src/router";

// PRD-COMP-011: canonical route migrations keep supported historical links
// working — old bookmarks must not fail when the destination has a clear
// current equivalent, and redirects must not preserve unsafe query-state
// semantics. The legacy parameters a destination would misread (mode,
// section) are converted or dropped rather than forwarded verbatim, while
// parameters that still mean something at the destination survive so a
// bookmark keeps its context.

type RedirectTarget = {
  name?: string;
  params?: Record<string, string>;
  query?: Record<string, unknown>;
};

function redirectFor(path: string) {
  const record = APP_ROUTES.find((route) => route.path === path);
  expect(record, `no route registered for legacy path ${path}`).toBeDefined();
  expect(typeof record!.redirect, `${path} has no redirect`).toBe("function");
  // Every redirect function in this table reads only to.query.
  return record!.redirect as unknown as (to: { query: Record<string, unknown> }) => RedirectTarget;
}

describe("legacy route redirects", () => {
  it("/pdf bookmarks land on the corpus builder by default", () => {
    expect(redirectFor("/pdf")({ query: {} }).name).toBe("corpus-builder");
  });

  it("/pdf bookmarks with mode=explorer land on Source Explorer", () => {
    expect(redirectFor("/pdf")({ query: { mode: "explorer" } }).name).toBe("source-explorer");
  });

  it("the pdf redirect drops the converted mode parameter instead of forwarding it", () => {
    const target = redirectFor("/pdf")({ query: { mode: "explorer", file: "f1" } });
    expect(target.query).not.toHaveProperty("mode");
    expect(target.query).toEqual({ file: "f1" });
  });

  it("safe query parameters survive the legacy redirects so bookmarks keep their context", () => {
    expect(redirectFor("/pdf")({ query: { file: "f1", record: "2" } }).query).toEqual({
      file: "f1",
      record: "2",
    });
    expect(redirectFor("/response-cache")({ query: { page: "3" } }).query).toEqual({ page: "3" });
  });

  it("/response-cache bookmarks land on the Responses workspace", () => {
    expect(redirectFor("/response-cache")({ query: {} }).name).toBe("system-data-responses");
  });

  it("/system-data section bookmarks land on their named workspace and drop the converted parameter", () => {
    const redirect = redirectFor("/system-data");
    const expected: Record<string, string> = {
      overview: "system-data-overview",
      responses: "system-data-responses",
      metadata: "system-data-metadata",
      pipelines: "pipelines",
      databases: "system-data-databases",
      advanced: "system-data-advanced",
    };
    for (const [section, name] of Object.entries(expected)) {
      const target = redirect({ query: { section } });
      expect(target.name, `section ${section} landed somewhere else`).toBe(name);
      expect(
        target.query,
        `section ${section} forwarded its converted parameter`,
      ).not.toHaveProperty("section");
    }
  });

  it("an unknown /system-data section falls back to the overview instead of failing", () => {
    const target = redirectFor("/system-data")({ query: { section: "not-a-section" } });
    expect(target.name).toBe("system-data-overview");
    expect(target.query).not.toHaveProperty("section");
  });

  it("/system-data/pipelines bookmarks land on Pipeline Studio", () => {
    expect(redirectFor("/system-data/pipelines")({ query: {} }).name).toBe("pipelines");
  });

  it("/settings section bookmarks open the section page without the duplicate parameter", () => {
    const target = redirectFor("/settings")({ query: { section: "services", tab: "advanced" } });
    expect(target.name).toBe("settings-section");
    expect(target.params).toEqual({ section: "services" });
    expect(target.query).toEqual({ tab: "advanced" });
  });

  it("/languages bookmarks land on the Locale page", () => {
    expect(redirectFor("/languages")({ query: {} }).name).toBe("languages");
    // The named target is the current canonical page, not the legacy path.
    expect(router.resolve({ name: "languages" }).path).toBe("/locale");
  });

  it("every named redirect target resolves to a route the router knows", () => {
    const targets: RedirectTarget[] = [
      redirectFor("/pdf")({ query: {} }),
      redirectFor("/pdf")({ query: { mode: "explorer" } }),
      redirectFor("/response-cache")({ query: {} }),
      redirectFor("/system-data")({ query: {} }),
      redirectFor("/system-data")({ query: { section: "pipelines" } }),
      redirectFor("/system-data/pipelines")({ query: {} }),
      redirectFor("/settings")({ query: { section: "services" } }),
      redirectFor("/languages")({ query: {} }),
    ];
    for (const target of targets) {
      expect(target.name, "a redirect target has no name").toBeTruthy();
      // settings-section requires its path parameter to resolve.
      const resolved = router.resolve({
        name: target.name,
        params: target.name === "settings-section" ? { section: "overview" } : undefined,
      });
      expect(
        resolved.matched.length,
        `redirect target ${target.name} does not resolve`,
      ).toBeGreaterThan(0);
      expect(resolved.path.startsWith("/"), `redirect target ${target.name} has no path`).toBe(
        true,
      );
    }
  });

  it("unknown paths redirect home instead of dead-ending", () => {
    const catchAll = APP_ROUTES.find((route) => route.path === "/:pathMatch(.*)*");
    expect(catchAll?.redirect).toBe("/");
  });
});
