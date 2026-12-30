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

import { afterEach, beforeEach } from "vitest";
import { setActivePinia, createPinia } from "pinia";
import { ensureEnglishDefaults } from "../../src/i18n/englishDefault";

// Component tests commonly assert the bundled English copy for keys they do not
// translate themselves, and the backend dictionary is not loaded in tests. That
// table used to ride along in the entry chunk; it now loads as its own chunk, so
// make it available before any test runs. The lazy-load mechanism itself (arrival,
// reactive refresh, subscriber notification) is covered by english-defaults.test.ts.
await ensureEnglishDefaults();

function ensureWebStorage() {
  if (typeof globalThis.localStorage?.clear === "function") return;
  const memory = new Map<string, string>();
  const storage = {
    getItem(key: string) {
      return memory.has(key) ? memory.get(key)! : null;
    },
    setItem(key: string, value: string) {
      memory.set(String(key), String(value));
    },
    removeItem(key: string) {
      memory.delete(String(key));
    },
    clear() {
      memory.clear();
    },
    key(index: number) {
      return [...memory.keys()][index] ?? null;
    },
    get length() {
      return memory.size;
    },
  } as Storage;
  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true });
}
ensureWebStorage();

class TestWorker {
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: ErrorEvent) => void) | null = null;
  constructor(..._args: unknown[]) {}
  postMessage(..._args: unknown[]) {}
  terminate() {}
  addEventListener(..._args: unknown[]) {}
  removeEventListener(..._args: unknown[]) {}
  dispatchEvent(_event: Event) {
    return true;
  }
}

// The PDF worker now spawns lazily (domain/pdfWorkerSetup), so importing the
// runtime no longer touches the Worker global. Keep the stub as a safety net for
// any test that evaluates a worker module without mocking it.
if (!("Worker" in globalThis)) {
  Object.defineProperty(globalThis, "Worker", { value: TestWorker, configurable: true });
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  document.documentElement.lang = "en-US";
  document.documentElement.dir = "ltr";
});

afterEach(() => {
  document.body.innerHTML = "";
});
