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

import { afterEach, describe, expect, it, vi } from "vitest";
import { createNavigation } from "../../src/domain/navigation";
import { compressUrlState, decompressUrlState } from "../../src/domain/urlState";
import { createRuntimeState } from "../../src/state/runtimeState";

// PRD-NAV-006 / PRD-NFR-003: sensitive and transient state must not be persisted
// into shareable URLs. The runtime state legitimately carries credentials
// (appConfig.openai_api_key) and session-scoped values, while the shareable URL
// contract is an explicit allow-list: urlFromState writes only named keys and
// applyUrlState reads only named keys. These tests pin both directions so that
// state growing a sensitive field — or the codec widening from selection to
// spreading — fails here instead of leaking through a copied link.

// The query keys the shareable URL contract may carry (urlStateCodec.ts). The
// view rides in the path, never as a query parameter.
const ALLOWED_QUERY_KEYS = new Set([
  "file",
  "record",
  "store",
  "work",
  "dbpage",
  "browse",
  "pdfpage",
  "ts",
]);

// The per-view keys the compressed `ts` payload may carry, mirrored from
// currentTableUrlState. A payload key outside this set is a leak, not an
// extension point.
const ALLOWED_TABLE_KEYS: Record<string, Set<string>> = {
  list: new Set(["c", "s", "f", "p", "z", "q"]),
  global: new Set(["c", "s", "f", "sf", "p", "z", "q", "m", "dm", "dw", "dk", "dl", "ao", "l"]),
  vector: new Set(["c", "s", "f", "p", "z", "w", "b", "ss", "q"]),
  works: new Set(["q", "w", "s", "r", "d", "a", "v"]),
  annotations: new Set(["q", "m"]),
  home: new Set(["m", "sm", "q"]),
  record: new Set(["q", "rr"]),
  faq: new Set(["q", "p"]),
};

const SECRETS = {
  token: "sess-token-DO-NOT-SHARE-1",
  password: "hunter2-DO-NOT-SHARE-2",
  apiKey: "sk-proj-DO-NOT-SHARE-3",
  openaiApiKey: "sk-live-DO-NOT-SHARE-4",
};

// createRuntimeState() proxies nested groups (appConfig and friends) onto
// module-level shared objects, so planting a value there would outlive the test
// that planted it. Every setup captures the original and afterEach restores it.
let restoreSharedState: (() => void) | null = null;

function setup(options: { plantSecrets?: boolean } = {}) {
  const state = createRuntimeState() as unknown as Record<string, any>;
  state.files = [{ id: "f1" }];
  state.activeFileId = null;
  const originalApiKey = state.appConfig.openai_api_key;
  restoreSharedState = () => {
    state.appConfig.openai_api_key = originalApiKey;
  };
  const activeFile = () =>
    state.files.find((file: { id: string }) => file.id === state.activeFileId) || null;
  const navigation = createNavigation({
    state,
    activeFile,
    canAccessPage: () => true,
    dbSearchWhere: () => ({}),
    persistPrefs: vi.fn(),
    renderView: vi.fn(),
    selectedIndex: (file: { id: string }) => state.selected[file.id] ?? 0,
    shell: vi.fn(),
  });
  if (options.plantSecrets) {
    // Plant sensitive values where a real credential lives plus session-scoped
    // fields a future feature might add. The URL writer must never read them.
    state.appConfig.openai_api_key = SECRETS.openaiApiKey;
    state.token = SECRETS.token;
    state.password = SECRETS.password;
    state.apiKey = SECRETS.apiKey;
    state.sessionToken = SECRETS.token;
    state.credentials = { user: "reviewer", password: SECRETS.password };
  }
  return { state, navigation };
}

function visit(url: string) {
  history.replaceState(null, "", url);
}

afterEach(() => {
  restoreSharedState?.();
  restoreSharedState = null;
  visit("/");
});

describe("forbidden sensitive route state", () => {
  it("no view writes sensitive state fields into the shareable URL", () => {
    const { state, navigation } = setup({ plantSecrets: true });
    const views = [
      "list",
      "global",
      "vector",
      "works",
      "annotations",
      "home",
      "record",
      "faq",
      "pdf",
    ];
    for (const view of views) {
      visit(view === "list" ? "/records" : "/");
      state.activeFileId = view === "list" ? "f1" : null;
      const href = navigation.urlFromState(view);
      const url = new URL(href, "http://x");
      // 1. Only contract keys may appear as query parameters.
      for (const key of url.searchParams.keys()) {
        expect(ALLOWED_QUERY_KEYS.has(key), `view ${view} wrote unexpected query key ${key}`).toBe(
          true,
        );
      }
      // 2. The compressed table state may only carry that view's contract keys.
      const ts = url.searchParams.get("ts");
      if (ts) {
        const allowed = ALLOWED_TABLE_KEYS[view];
        expect(allowed, `view ${view} has no table-state contract`).toBeDefined();
        const payload = (decompressUrlState(ts) || {}) as Record<string, unknown>;
        for (const key of Object.keys(payload)) {
          expect(allowed.has(key), `view ${view} table state wrote unexpected key ${key}`).toBe(
            true,
          );
        }
      }
      // 3. No secret value appears anywhere in the URL, raw or decoded.
      for (const secret of Object.values(SECRETS)) {
        expect(href).not.toContain(secret);
        if (ts) expect(JSON.stringify(decompressUrlState(ts))).not.toContain(secret);
      }
    }
  });

  it("sensitive-looking query parameters never reach workspace state", () => {
    const { state, navigation } = setup();
    visit(
      "/records?file=f1&record=2" +
        `&token=${encodeURIComponent(SECRETS.token)}` +
        `&password=${encodeURIComponent(SECRETS.password)}` +
        `&api_key=${encodeURIComponent(SECRETS.apiKey)}` +
        `&openai_api_key=${encodeURIComponent(SECRETS.openaiApiKey)}`,
    );
    navigation.applyUrlState();
    // The contract keys still apply...
    expect(state.activeFileId).toBe("f1");
    expect(state.selected.f1).toBe(2);
    // ...and nothing from the sensitive parameters is created or modified.
    expect(state.token).toBeUndefined();
    expect(state.password).toBeUndefined();
    expect(state.apiKey).toBeUndefined();
    expect(state.openai_api_key).toBeUndefined();
    expect(state.appConfig.openai_api_key).toBe("");
    const serialized = JSON.stringify(state);
    for (const secret of Object.values(SECRETS)) {
      expect(serialized).not.toContain(secret);
    }
  });

  it("table-state blobs never carry keys outside the per-view contract into state", () => {
    const { state, navigation } = setup();
    const token = compressUrlState({
      q: "trace",
      token: SECRETS.token,
      openai_api_key: SECRETS.apiKey,
      credentials: { password: SECRETS.password },
    });
    visit(`/search?ts=${token}`);
    navigation.applyUrlState();
    // The contract key applies; the foreign keys do not exist in the state.
    expect(state.globalSearch).toBe("trace");
    expect(state.token).toBeUndefined();
    expect(state.openai_api_key).toBeUndefined();
    expect(state.credentials).toBeUndefined();
    const serialized = JSON.stringify(state);
    for (const secret of Object.values(SECRETS)) {
      expect(serialized).not.toContain(secret);
    }
  });
});
