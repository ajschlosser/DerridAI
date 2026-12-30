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

// The pdf.js worker bundle is large, and most sessions never open a PDF, so
// spawning it during app start-up charges every session for a feature most
// sessions never touch. Instead the worker is created on first PDF use: every
// pdfjs caller awaits ensurePdfWorker() before its first document operation.
//
// The promise is cached, so exactly one worker is created per page load no
// matter how many callers race to initialize. If initialization fails (for
// example the worker script cannot be fetched, or the worker constructor
// throws), the cached promise is dropped so the next PDF use retries instead
// of replaying the same failure forever.
//
// A worker can also die AFTER construction succeeded: its script fetch can
// fail asynchronously, initialization can crash, or the worker thread can hit
// a runtime error. pdf.js trusts an externally supplied workerPort and never
// listens for worker errors, so a dead worker would leave every later
// document load waiting forever for a reply that never arrives, and pdf.js
// reuses the dead port for the whole page. To keep that from poisoning
// subsequent PDF operations, each spawned worker is watched for the public
// DOM `error` event. On a confirmed death the worker is terminated, its dead
// port is detached, and the cached promise is dropped, so the next
// ensurePdfWorker() call spawns a replacement; nothing respawns in the
// background. Callers that are already waiting on a pdf.js promise from the
// dead worker can race it against whenPdfWorkerFails() (see
// guardWorkerFailure) and surface an error instead of hanging.
//
// Wiring decision: pdf.js accepts either `workerSrc` (a URL it fetches and
// bundles itself) or `workerPort` (a live Worker the app owns). DerridAI owns
// the worker through Vite's `?worker` build, so `workerPort` is the single
// wiring; nothing in the app sets `workerSrc`.

let workerSetup: Promise<void> | null = null;
let pdfjsLib: typeof import("pdfjs-dist/legacy/build/pdf.mjs") | null = null;
let installedWorker: Worker | null = null;
let detachWorkerErrorListener: (() => void) | null = null;
// Resolves (never rejects) when the installed worker dies; replaced by a fresh
// pending promise on every respawn.
let workerFailure: Promise<Error> | null = null;
let notifyWorkerFailure: ((error: Error) => void) | null = null;
// True when the current signal already resolved because its worker died. A
// respawn must install a fresh pending signal then; while the signal is still
// pending (e.g. captured before the first spawn), a spawn reuses it instead of
// orphaning the early capture.
let workerFailureDelivered = false;

async function spawnPdfWorker() {
  const [workerModule, lib] = await Promise.all([
    import("pdfjs-dist/legacy/build/pdf.worker.mjs?worker"),
    import("pdfjs-dist/legacy/build/pdf.mjs"),
  ]);
  pdfjsLib = lib;
  const worker = new workerModule.default();
  if (!workerFailure || workerFailureDelivered) {
    workerFailure = new Promise((resolve) => {
      notifyWorkerFailure = resolve;
    });
    workerFailureDelivered = false;
  }
  const onError = (event: ErrorEvent) => {
    handleWorkerFailure(worker, event);
  };
  worker.addEventListener("error", onError);
  detachWorkerErrorListener = () => worker.removeEventListener("error", onError);
  installedWorker = worker;
  lib.GlobalWorkerOptions.workerPort = worker;
}

function handleWorkerFailure(worker: Worker, event: ErrorEvent) {
  // A late or duplicate error from a worker that was already replaced must not
  // invalidate the healthy worker that replaced it.
  if (installedWorker !== worker) return;
  installedWorker = null;
  workerSetup = null; // The next ensurePdfWorker() call respawns.
  const detach = detachWorkerErrorListener;
  detachWorkerErrorListener = null;
  detach?.();
  const notify = notifyWorkerFailure;
  notifyWorkerFailure = null;
  workerFailureDelivered = true;
  notify?.(workerFailureError(event));
  try {
    worker.terminate();
  } catch {
    // The worker is already gone; terminating is best-effort cleanup.
  }
  // Detach the dead port so a straggler caller that already passed
  // ensurePdfWorker() fails fast with a visible error instead of queueing
  // requests onto a worker that will never answer. The next spawn reinstalls
  // a healthy port.
  if (pdfjsLib) pdfjsLib.GlobalWorkerOptions.workerPort = null;
}

function workerFailureError(event: ErrorEvent): Error {
  const message = typeof event?.message === "string" ? event.message.trim() : "";
  return new Error(message || "The PDF worker stopped unexpectedly.");
}

export function ensurePdfWorker(): Promise<void> {
  if (!workerSetup) {
    workerSetup = spawnPdfWorker().catch((error: unknown) => {
      workerSetup = null;
      throw error;
    });
  }
  return workerSetup;
}

/**
 * Resolves with the failure reason when the currently installed PDF worker dies,
 * or immediately when it has already died. Capture the signal in the same
 * synchronous block as the document operation it guards: pdf.js never settles a
 * loading task whose worker died mid-load, so callers race their pdf.js promises
 * against this signal (see guardWorkerFailure). Each respawn installs a fresh
 * signal, so an obsolete worker's death can never unblock work belonging to a
 * newer generation. A signal captured before the first spawn stays bound to
 * the generation that spawn installs (the spawn reuses the still-pending
 * signal instead of orphaning it).
 */
export function whenPdfWorkerFails(): Promise<Error> {
  if (!workerFailure) {
    workerFailure = new Promise((resolve) => {
      notifyWorkerFailure = resolve;
    });
  }
  return workerFailure;
}

/**
 * Settles like `operation`, but rejects with the worker's failure reason if the
 * PDF worker serving it dies first. Pass the signal captured alongside the
 * operation (whenPdfWorkerFails); `null` disables the guard. pdf.js promises
 * that hang on a dead worker (a loading task, or a task destroy waiting for its
 * "Terminate" reply) would otherwise leave callers waiting forever.
 */
export function guardWorkerFailure<T>(
  operation: Promise<T>,
  failure: Promise<Error> | null,
): Promise<T> {
  if (!failure) return operation;
  return Promise.race([
    operation,
    failure.then((error: Error): never => {
      throw error;
    }),
  ]);
}
