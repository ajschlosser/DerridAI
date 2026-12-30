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

// Structural view of the fake worker the mocked `?worker` module constructs, so tests
// can assert cleanup (terminate, listener removal) and simulate asynchronous failures.
type FakeWorkerLike = {
  terminateCount: number;
  errorListenerCount: number;
  dispatchError(message?: string): void;
};

const workerState = vi.hoisted(() => ({
  constructed: 0,
  failNext: false,
  importFails: false,
  instances: [] as FakeWorkerLike[],
}));
const pdfjsState = vi.hoisted(() => ({
  GlobalWorkerOptions: { workerSrc: "", workerPort: null as unknown },
}));

vi.mock("pdfjs-dist/legacy/build/pdf.worker.mjs?worker", async () => {
  if (workerState.importFails) {
    // A factory that throws makes the dynamic import reject, like a failed chunk
    // fetch. One-shot: the retry attempt in the same test must reach a good factory.
    workerState.importFails = false;
    throw new Error("worker chunk unavailable");
  }
  class TestPdfWorker {
    #listeners = new Map<string, Set<(event: { message?: string }) => void>>();
    terminateCount = 0;
    constructor() {
      if (workerState.failNext) {
        workerState.failNext = false;
        throw new Error("worker script unavailable");
      }
      workerState.constructed += 1;
      workerState.instances.push(this);
    }
    addEventListener(type: string, listener: (event: { message?: string }) => void) {
      if (!this.#listeners.has(type)) this.#listeners.set(type, new Set());
      this.#listeners.get(type)!.add(listener);
    }
    removeEventListener(type: string, listener: (event: { message?: string }) => void) {
      this.#listeners.get(type)?.delete(listener);
    }
    terminate() {
      this.terminateCount += 1;
    }
    postMessage() {}
    get errorListenerCount() {
      return this.#listeners.get("error")?.size ?? 0;
    }
    // Simulates an asynchronous worker failure (script fetch failure, initialization
    // crash, or a runtime error) after construction has already succeeded.
    dispatchError(message = "worker script failed to load") {
      for (const listener of [...(this.#listeners.get("error") ?? [])]) {
        listener({ message });
      }
    }
  }
  return { default: TestPdfWorker };
});
vi.mock("pdfjs-dist/legacy/build/pdf.mjs", () => pdfjsState);

// The setup module caches its promise at module scope, so each test reloads it
// to start from a clean slate.
async function loadPdfWorkerSetup() {
  vi.resetModules();
  return import("../../src/domain/pdfWorkerSetup");
}

describe("ensurePdfWorker", () => {
  beforeEach(() => {
    workerState.constructed = 0;
    workerState.failNext = false;
    workerState.importFails = false;
    workerState.instances = [];
    pdfjsState.GlobalWorkerOptions.workerPort = null;
  });

  it("does not spawn the worker when the module is imported", async () => {
    await loadPdfWorkerSetup();
    expect(workerState.constructed).toBe(0);
  });

  // Runs before any successful spawn: vitest caches a factory's successful result for
  // the whole file, so the simulated chunk failure must be the first factory run.
  it("rejects when the worker module import fails, and retries on the next call", async () => {
    workerState.importFails = true;
    const { ensurePdfWorker } = await loadPdfWorkerSetup();
    const rejection = await ensurePdfWorker().catch((error: unknown) => error);
    expect(rejection).toBeInstanceOf(Error);
    // Vitest surfaces a throwing mock factory as the import rejection's `cause`;
    // the setup module itself just propagates whatever the import rejected with.
    expect((rejection as { cause?: { message?: string } }).cause?.message).toBe(
      "worker chunk unavailable",
    );
    expect(workerState.constructed).toBe(0);
    await expect(ensurePdfWorker()).resolves.toBeUndefined();
    expect(workerState.constructed).toBe(1);
  });

  it("spawns one worker and caches the promise across concurrent callers", async () => {
    const { ensurePdfWorker } = await loadPdfWorkerSetup();
    const results = await Promise.all([ensurePdfWorker(), ensurePdfWorker()]);
    expect(results).toEqual([undefined, undefined]);
    expect(workerState.constructed).toBe(1);
    expect(pdfjsState.GlobalWorkerOptions.workerPort).toBe(workerState.instances[0]);
  });

  it("retries on the next call after a failed spawn", async () => {
    workerState.failNext = true;
    const { ensurePdfWorker } = await loadPdfWorkerSetup();
    await expect(ensurePdfWorker()).rejects.toThrow("worker script unavailable");
    await expect(ensurePdfWorker()).resolves.toBeUndefined();
    expect(workerState.constructed).toBe(1);
  });

  it("keeps a single worker across repeated sequential calls", async () => {
    const { ensurePdfWorker } = await loadPdfWorkerSetup();
    await ensurePdfWorker();
    await ensurePdfWorker();
    await ensurePdfWorker();
    expect(workerState.constructed).toBe(1);
    expect(pdfjsState.GlobalWorkerOptions.workerPort).toBe(workerState.instances[0]);
  });

  it("recovers from an asynchronous worker failure and cleans up the dead worker", async () => {
    const { ensurePdfWorker } = await loadPdfWorkerSetup();
    await ensurePdfWorker();
    const first = workerState.instances[0];
    expect(workerState.constructed).toBe(1);
    expect(first.errorListenerCount).toBe(1);

    // The worker dies AFTER construction succeeded (e.g. its script never finished
    // loading, or the worker thread crashed). pdf.js itself never listens for worker
    // errors on an externally supplied port, so the setup module must notice.
    first.dispatchError("worker thread crashed");

    // Cleanup: the dead worker is terminated, its error listener is removed, and the
    // dead port is detached so a straggler caller fails fast instead of hanging.
    expect(first.terminateCount).toBe(1);
    expect(first.errorListenerCount).toBe(0);
    expect(pdfjsState.GlobalWorkerOptions.workerPort).toBeNull();

    // Recovery: the next call spawns a fresh worker instead of reusing the dead one.
    await expect(ensurePdfWorker()).resolves.toBeUndefined();
    expect(workerState.constructed).toBe(2);
    expect(pdfjsState.GlobalWorkerOptions.workerPort).toBe(workerState.instances[1]);
  });

  it("does not respawn the worker by itself after an asynchronous failure", async () => {
    const { ensurePdfWorker } = await loadPdfWorkerSetup();
    await ensurePdfWorker();
    workerState.instances[0].dispatchError("worker thread crashed");
    // Drain microtasks: recovery must wait for the next caller, never run in the
    // background (no uncontrolled retries or worker spawning).
    await Promise.resolve();
    await Promise.resolve();
    expect(workerState.constructed).toBe(1);
    await ensurePdfWorker();
    expect(workerState.constructed).toBe(2);
  });

  it("ignores a late error from a worker that was already replaced", async () => {
    const { ensurePdfWorker } = await loadPdfWorkerSetup();
    await ensurePdfWorker();
    const first = workerState.instances[0];
    first.dispatchError("first worker crashed");
    await ensurePdfWorker();
    const second = workerState.instances[1];
    expect(pdfjsState.GlobalWorkerOptions.workerPort).toBe(second);

    // A duplicate or late error event from the obsolete worker must not invalidate
    // the newer healthy worker.
    first.dispatchError("late error");
    expect(pdfjsState.GlobalWorkerOptions.workerPort).toBe(second);
    expect(second.terminateCount).toBe(0);
    expect(second.errorListenerCount).toBe(1);
    expect(workerState.constructed).toBe(2);
    // The healthy worker keeps serving: the cached promise is still valid.
    await expect(ensurePdfWorker()).resolves.toBeUndefined();
    expect(workerState.constructed).toBe(2);
  });
});

describe("pdf worker failure signal", () => {
  beforeEach(() => {
    workerState.constructed = 0;
    workerState.failNext = false;
    workerState.importFails = false;
    workerState.instances = [];
    pdfjsState.GlobalWorkerOptions.workerPort = null;
  });

  it("resolves with the failure reason when the installed worker dies", async () => {
    const { ensurePdfWorker, whenPdfWorkerFails } = await loadPdfWorkerSetup();
    await ensurePdfWorker();
    const failure = whenPdfWorkerFails();
    let reason: unknown = null;
    void failure.then((error) => {
      reason = error;
    });
    workerState.instances[0].dispatchError("worker thread crashed");
    await Promise.resolve();
    expect(reason).toBeInstanceOf(Error);
    expect((reason as Error).message).toContain("worker thread crashed");
    // Once the worker is dead the signal stays resolved: callers that capture it
    // later (or already captured it) are unblocked immediately.
    expect(await whenPdfWorkerFails()).toBe(reason);
    // A respawn installs a fresh, pending signal for the new generation.
    await ensurePdfWorker();
    expect(whenPdfWorkerFails()).not.toBe(reason);
  });

  it("keeps a failure signal captured before the first spawn bound to the spawned worker", async () => {
    const { ensurePdfWorker, whenPdfWorkerFails } = await loadPdfWorkerSetup();
    // Captured before any worker exists: the signal must stay bound to the
    // first generation instead of being orphaned by the spawn that follows.
    const early = whenPdfWorkerFails();
    let settled: unknown = null;
    void early.then((error) => {
      settled = error;
    });
    await ensurePdfWorker();
    // A healthy spawn must not resolve it.
    expect(settled).toBeNull();
    workerState.instances[0].dispatchError("worker thread crashed");
    await Promise.resolve();
    expect(settled).toBeInstanceOf(Error);
    expect((settled as Error).message).toContain("worker thread crashed");
  });

  it("guardWorkerFailure unblocks a pending operation when the worker dies", async () => {
    const { ensurePdfWorker, whenPdfWorkerFails, guardWorkerFailure } = await loadPdfWorkerSetup();
    await ensurePdfWorker();
    // A pdf.js promise that never settles, like a loading task on a dead worker.
    const neverSettles = new Promise<string>(() => {});
    const guarded = guardWorkerFailure(neverSettles, whenPdfWorkerFails());
    workerState.instances[0].dispatchError("worker thread crashed");
    await expect(guarded).rejects.toThrow("worker thread crashed");
  });

  it("guardWorkerFailure lets healthy operations settle normally", async () => {
    const { ensurePdfWorker, whenPdfWorkerFails, guardWorkerFailure } = await loadPdfWorkerSetup();
    await ensurePdfWorker();
    const signal = whenPdfWorkerFails();
    await expect(guardWorkerFailure(Promise.resolve("document"), signal)).resolves.toBe("document");
    // Without a signal the operation passes through untouched.
    await expect(guardWorkerFailure(Promise.resolve("document"), null)).resolves.toBe("document");
    // A death after the operation settled must not turn it into a rejection.
    workerState.instances[0].dispatchError("worker thread crashed");
    await expect(guardWorkerFailure(Promise.resolve("document"), signal)).resolves.toBe("document");
  });
});
