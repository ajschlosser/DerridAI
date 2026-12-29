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

import { ref } from "vue";

// The bundled English fallback table (~765 KB, exported from api/app/locales/en_us.py)
// used to be a static import, which made it roughly half of the app's entry chunk. It
// is a last-resort fallback — the backend dictionary served by the i18n store is the
// source of truth — so it now loads as its own chunk, fetched in the background and
// applied as soon as it arrives.
const loadedDefaults = ref<Record<string, string>>({});
let loaded = false;
let loadPromise: Promise<void> | null = null;
const readyCallbacks: Array<() => void> = [];

/**
 * Load the bundled English defaults exactly once; later calls share the same promise.
 * The first fallback lookup or ready subscriber starts the load, so the table is
 * fetched in the background instead of blocking app startup.
 */
export function ensureEnglishDefaults(): Promise<void> {
  if (!loadPromise) {
    loadPromise = import("./enUsDefaults.json")
      .then((module) => {
        loadedDefaults.value = (module.default || module) as Record<string, string>;
        loaded = true;
        const callbacks = readyCallbacks.splice(0);
        for (const callback of callbacks) callback();
      })
      .catch((exc: unknown) => {
        // The backend dictionary is authoritative and usually covers every key, so a
        // failed fallback load degrades to callers' own fallbacks (and finally the raw
        // key) instead of breaking the app.
        console.warn("Could not load the bundled English defaults", exc);
      });
  }
  return loadPromise;
}

/**
 * Run `callback` when the bundled defaults become available — immediately if they
 * already have. Subscribing also starts the load, so a subscription alone is enough
 * to kick the fetch off.
 */
export function onEnglishDefaultsReady(callback: () => void): void {
  if (loaded) {
    callback();
    return;
  }
  readyCallbacks.push(callback);
  ensureEnglishDefaults();
}

export const COMMON_KEY_ALIASES: Record<string, string> = {
  "runtime.apply": "common.apply",
  "runtime.cancel": "common.cancel",
  "pdf_corpus.cancel": "common.cancel",
  "runtime.clear": "common.clear",
  "runtime.close": "common.close",
  "runtime.delete": "common.delete",
  "users.delete": "common.delete",
  "runtime.next": "common.next",
  "runtime.no": "common.no",
  "runtime.previous": "common.previous",
  "runtime.yes": "common.yes",
  "ui.apply": "common.apply",
  "ui.cancel": "common.cancel",
  "ui.clear": "common.clear",
  "ui.close": "common.close",
  "ui.delete": "common.delete",
  "ui.next": "common.next",
  "ui.no": "common.no",
  "ui.previous": "common.previous",
  "ui.yes": "common.yes",
};

/** Canonical English for a UI key. Source of truth is api/app/locales/en_us.py. */
export function englishDefault(key: string): string {
  // Reading the ref subscribes any reactive effect (computed, component render) that
  // reaches this fallback: when the bundled defaults arrive, those effects re-run and
  // pick up the real copy. Keys the backend dictionary covers never reach here, so
  // they never subscribe.
  const defaults = loadedDefaults.value;
  if (!loaded) ensureEnglishDefaults();
  return defaults[key] || defaults[COMMON_KEY_ALIASES[key]] || "";
}
