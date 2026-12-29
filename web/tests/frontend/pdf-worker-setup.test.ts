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

import { beforeEach, describe, expect, it, vi } from "vitest";

const workerState = vi.hoisted(() => ({
  constructed: 0,
  failNext: false,
  instances: [] as object[],
}));
const pdfjsState = vi.hoisted(() => ({
  GlobalWorkerOptions: { workerSrc: "", workerPort: null as unknown },
}));

vi.mock("pdfjs-dist/legacy/build/pdf.worker.mjs?worker", () => ({
  default: class TestPdfWorker {
    constructor() {
      if (workerState.failNext) {
        workerState.failNext = false;
        throw new Error("worker script unavailable");
      }
      workerState.constructed += 1;
      workerState.instances.push(this);
    }
  },
}));
vi.mock("pdfjs-dist/legacy/build/pdf.mjs", () => pdfjsState);

// The setup module caches its promise at module scope, so each test reloads it
// to start from a clean slate.
async function loadEnsurePdfWorker() {
  vi.resetModules();
  const module = await import("../../src/domain/pdfWorkerSetup");
  return module.ensurePdfWorker;
}

describe("ensurePdfWorker", () => {
  beforeEach(() => {
    workerState.constructed = 0;
    workerState.failNext = false;
    workerState.instances = [];
    pdfjsState.GlobalWorkerOptions.workerPort = null;
  });

  it("does not spawn the worker when the module is imported", async () => {
    await loadEnsurePdfWorker();
    expect(workerState.constructed).toBe(0);
  });

  it("spawns one worker and caches the promise across concurrent callers", async () => {
    const ensurePdfWorker = await loadEnsurePdfWorker();
    const results = await Promise.all([ensurePdfWorker(), ensurePdfWorker()]);
    expect(results).toEqual([undefined, undefined]);
    expect(workerState.constructed).toBe(1);
    expect(pdfjsState.GlobalWorkerOptions.workerPort).toBe(workerState.instances[0]);
  });

  it("retries on the next call after a failed spawn", async () => {
    workerState.failNext = true;
    const ensurePdfWorker = await loadEnsurePdfWorker();
    await expect(ensurePdfWorker()).rejects.toThrow("worker script unavailable");
    await expect(ensurePdfWorker()).resolves.toBeUndefined();
    expect(workerState.constructed).toBe(1);
  });
});
