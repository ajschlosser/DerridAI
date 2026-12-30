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
//
// Loading contract (pinned by tests/frontend/english-defaults.test.ts):
//
// - The fetch starts on the first fallback lookup or the first ready subscription.
//   In practice the i18n store subscribes while it initializes during app start, so
//   the chunk is normally already in flight — or already loaded — before the first
//   view needs it. That subscription is the startup trigger: a session whose backend
//   dictionary covers every key still downloads the table. The fetch never blocks
//   rendering: lookups return "" until the table lands, and reactive effects that
//   reached the fallback re-run when it does.
// - A failed fetch degrades gracefully — lookups keep returning "" so callers fall
//   back to their own strings and finally the raw key — and does not poison the
//   module. The first lookup or subscription after ENGLISH_DEFAULTS_RETRY_COOLDOWN_MS
//   re-attempts; retries are bounded to one per cooldown window however many renders
//   reach the fallback, so a render loop cannot turn a transient failure into a
//   request storm. Concurrent triggers share one in-flight attempt.
// - Recovery is best-effort within a page lifetime, and the platform bounds it:
//   Chromium remembers a failed module load in the document's module map, so
//   re-importing the same URL after a failure rejects without another network
//   request (verified empirically against the production build). A page reload
//   starts a fresh document and is the guaranteed reset; the cooldown retry still
//   matters because it keeps the module state honest, bounds the retry rate to one
//   per window, and recovers on engines whose module map does not cache the
//   failure. Unlike route chunks, a failed fallback-table load never triggers a
//   reload: losing a last-resort table must not restart the app.

const loadedDefaults = ref<Record<string, string>>({});
let loaded = false;
// The latest load attempt. While it is in flight it is shared by every caller; once
// it settles it is kept only as the cooldown gate's "do not re-fetch yet" record.
let attempt: Promise<void> | null = null;
let attemptFailed = false;
let lastFailureAt = 0;
const readyCallbacks: Array<() => void> = [];

/**
 * How long a failed fetch suppresses further attempts. Renders reach the fallback
 * constantly, so automatic retries are time-gated rather than lookup-gated: at most
 * one retry per window, shared by every trigger inside it. The gate is a Date.now()
 * comparison — no polling timers, and no background traffic while the app is idle.
 */
export const ENGLISH_DEFAULTS_RETRY_COOLDOWN_MS = 30_000;

/**
 * Safety bound on queued subscribers: a load that never lands must not accumulate
 * callbacks without limit. The oldest subscriber is dropped first. Production has a
 * single subscriber (the i18n store), so this only matters in pathological cases;
 * consumers that know they are disposed should call the disposer that
 * onEnglishDefaultsReady returns instead of waiting for the bound.
 */
const MAX_READY_CALLBACKS = 64;

function drainReadyCallbacks() {
  const callbacks = readyCallbacks.splice(0);
  for (const callback of callbacks) {
    try {
      callback();
    } catch (exc) {
      // A subscriber's failure must not prevent the others from being notified,
      // and must not be mistaken for a load failure.
      console.warn("An English-defaults subscriber failed", exc);
    }
  }
}

function startAttempt(): Promise<void> {
  attemptFailed = false;
  attempt = import("./enUsDefaults.json")
    .then((module) => {
      loadedDefaults.value = (module.default || module) as Record<string, string>;
      loaded = true;
      lastFailureAt = 0;
      drainReadyCallbacks();
    })
    .catch((exc: unknown) => {
      // The backend dictionary is authoritative and usually covers every key, so a
      // failed fallback load degrades to callers' own fallbacks (and finally the raw
      // key) instead of breaking the app. lastFailureAt arms the cooldown gate:
      // triggers inside the window share this settled promise without re-fetching,
      // and the first trigger after it re-attempts.
      attemptFailed = true;
      lastFailureAt = Date.now();
      console.warn("Could not load the bundled English defaults", exc);
    });
  return attempt;
}

/**
 * Load the bundled English defaults; concurrent callers share the same attempt.
 *
 * The returned promise settles when the latest attempt settles — success or failure
 * — and never rejects: an unavailable fallback table degrades to callers' own
 * strings instead of breaking the app. Settling does not imply the table is
 * available; check a lookup result, or subscribe via onEnglishDefaultsReady.
 *
 * After a failure, calls inside the cooldown window share the failed attempt
 * without starting a new fetch; the first call after the window re-attempts. This
 * bounds automatic retries — lookups and subscriptions call this constantly — to
 * one fetch per window. See the loading contract above for when the fetch starts
 * in a running app.
 */
export function ensureEnglishDefaults(): Promise<void> {
  if (loaded) return Promise.resolve();
  if (
    attempt &&
    (!attemptFailed || Date.now() - lastFailureAt < ENGLISH_DEFAULTS_RETRY_COOLDOWN_MS)
  ) {
    return attempt;
  }
  return startAttempt();
}

/**
 * Run `callback` when the bundled defaults become available — immediately if they
 * already have. A queued subscription starts the load if none is in flight, so a
 * subscription alone is enough to kick the fetch off (the i18n store's startup
 * subscription is what normally does this during app start). Returns a disposer:
 * call it to stop receiving notifications, e.g. when a subscribing component or
 * store is disposed.
 */
export function onEnglishDefaultsReady(callback: () => void): () => void {
  if (loaded) {
    callback();
    return () => {};
  }
  // Bound the queue so a load that never lands cannot accumulate subscribers
  // without limit; the oldest subscriber is dropped first.
  if (readyCallbacks.length >= MAX_READY_CALLBACKS) readyCallbacks.shift();
  readyCallbacks.push(callback);
  ensureEnglishDefaults();
  return () => {
    const index = readyCallbacks.indexOf(callback);
    if (index >= 0) readyCallbacks.splice(index, 1);
  };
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
  // they never subscribe. While the table is unavailable — still loading, failed, or
  // inside a retry cooldown — this returns "" so callers degrade to their own
  // fallbacks and finally the raw key. The ensure call is cooldown-gated, so
  // render-driven lookups cannot turn a failed fetch into a request storm.
  const defaults = loadedDefaults.value;
  if (!loaded) ensureEnglishDefaults();
  return defaults[key] || defaults[COMMON_KEY_ALIASES[key]] || "";
}
