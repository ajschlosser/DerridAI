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
// example the worker script cannot be fetched), the cached promise is dropped
// so the next PDF use retries instead of replaying the same failure forever.
//
// Wiring decision: pdf.js accepts either `workerSrc` (a URL it fetches and
// bundles itself) or `workerPort` (a live Worker the app owns). DerridAI owns
// the worker through Vite's `?worker` build, so `workerPort` is the single
// wiring; nothing in the app sets `workerSrc`.

let workerSetup: Promise<void> | null = null;

async function spawnPdfWorker() {
  const [workerModule, pdfjsLib] = await Promise.all([
    import("pdfjs-dist/legacy/build/pdf.worker.mjs?worker"),
    import("pdfjs-dist/legacy/build/pdf.mjs"),
  ]);
  pdfjsLib.GlobalWorkerOptions.workerPort = new workerModule.default();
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
