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

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const pdf = vi.hoisted(() => ({
  GlobalWorkerOptions: { workerSrc: "" },
  getDocument: vi.fn(),
}));

vi.mock("pdfjs-dist/legacy/build/pdf.mjs", () => pdf);

// Worker double for the REAL spawn path (page identity and the worker-death
// tests). It tracks instances so a test can deliver an asynchronous `error`
// event — exactly like a worker whose script fails to load or whose thread
// crashes after construction — and assert cleanup.
const workerState = vi.hoisted(() => ({
  constructed: 0,
  instances: [] as WorkerLike[],
}));

vi.mock("pdfjs-dist/legacy/build/pdf.worker.mjs?worker", () => {
  class TestPdfWorker {
    #listeners = new Map<string, Set<(event: { message?: string }) => void>>();
    terminateCount = 0;
    constructor() {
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
    // Simulates an asynchronous worker failure (script fetch failure,
    // initialization crash, runtime error) after construction succeeded.
    dispatchError(message = "worker script failed to load") {
      for (const listener of [...(this.#listeners.get("error") ?? [])]) {
        listener({ message });
      }
    }
  }
  return { default: TestPdfWorker };
});

// The "interrupt during initialization" tests need ensurePdfWorker() to stay
// pending under the test's control. Gating the worker-module import instead would
// tie that to the module runner's load-sensitive timing (a lagging import can run
// its factory during a later test), so these tests override ensurePdfWorker with a
// per-test deferred. Everything else — including the real spawn path the other
// tests rely on — is delegated to the actual module.
const setupCtl = vi.hoisted(() => ({
  ensureOverride: null as null | (() => Promise<void>),
}));

vi.mock("../../src/domain/pdfWorkerSetup", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../src/domain/pdfWorkerSetup")>();
  return {
    ...actual,
    ensurePdfWorker: () =>
      setupCtl.ensureOverride ? setupCtl.ensureOverride() : actual.ensurePdfWorker(),
  };
});

import PdfEvidenceViewer from "../../src/components/PdfEvidenceViewer.vue";

type WorkerLike = {
  terminateCount: number;
  errorListenerCount: number;
  dispatchError(message?: string): void;
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function viewport(scale: number) {
  return { width: 600 * scale, height: 800 * scale };
}

describe("PdfEvidenceViewer page identity", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    pdf.getDocument.mockReset();
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      {} as CanvasRenderingContext2D,
    );
  });

  it("does not label retained canvas pixels or overlays as a newly requested page", async () => {
    const secondRender = deferred<void>();
    const firstTask = { promise: Promise.resolve(), cancel: vi.fn() };
    const secondTask = { promise: secondRender.promise, cancel: vi.fn() };
    const getPage = vi.fn(async (page: number) => ({
      getViewport: ({ scale }: { scale: number }) => viewport(scale),
      render: vi.fn(() => (page === 1 ? firstTask : secondTask)),
    }));
    const document = {
      numPages: 2,
      getPage,
      destroy: vi.fn(async () => undefined),
    };
    pdf.getDocument.mockReturnValue({
      promise: Promise.resolve(document),
      destroy: vi.fn(async () => undefined),
    });

    const wrapper = mount(PdfEvidenceViewer, {
      props: {
        pdfUrl: "/source.pdf",
        page: 1,
        pageWidth: 600,
        pageHeight: 800,
        blocks: [
          { block_id: "page-1", page: 1, bbox: [0, 0, 100, 100] },
          { block_id: "page-2", page: 2, bbox: [0, 0, 100, 100] },
        ] as never,
      },
    });
    await flushPromises();

    const canvas = wrapper.get("canvas");
    expect(canvas.attributes("aria-label")).toContain("1");
    expect(wrapper.findAll(".source-box")).toHaveLength(1);

    await wrapper.setProps({ page: 2 });
    await flushPromises();

    expect(canvas.attributes("aria-label")).not.toContain("2");
    expect(wrapper.findAll(".source-box")).toHaveLength(0);
    expect(wrapper.find(".viewer-caption").exists()).toBe(false);

    secondRender.resolve();
    await flushPromises();

    expect(canvas.attributes("aria-label")).toContain("2");
    expect(wrapper.findAll(".source-box")).toHaveLength(1);
    expect(wrapper.get(".viewer-caption").text()).toContain("2");

    wrapper.unmount();
  });
});

describe("PdfEvidenceViewer worker lifecycle races", () => {
  // Tracks the component under test so afterEach unmounts exactly once.
  let active: { unmount(): void } | null = null;

  beforeEach(() => {
    setActivePinia(createPinia());
    pdf.getDocument.mockReset();
    setupCtl.ensureOverride = null;
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      {} as CanvasRenderingContext2D,
    );
  });

  afterEach(() => {
    active?.unmount();
    active = null;
    // A test that failed midway must not leave an override armed for the next one.
    setupCtl.ensureOverride = null;
  });

  function mountViewer(props: { pdfUrl: string; page?: number }) {
    const wrapper = mount(PdfEvidenceViewer, {
      props: {
        pdfUrl: props.pdfUrl,
        page: props.page ?? 1,
        pageWidth: 600,
        pageHeight: 800,
      },
    });
    active = wrapper;
    return wrapper;
  }

  function latestWorker(): WorkerLike | undefined {
    const instances = workerState.instances;
    return instances[instances.length - 1];
  }

  function installedWorker(): unknown {
    return (pdf.GlobalWorkerOptions as { workerPort?: unknown }).workerPort;
  }

  // Parks ensurePdfWorker() on a deferred the test controls, so a document load
  // suspends at the initialization boundary deterministically (no module-import
  // timing). Resolving the returned handle lets every waiting load proceed.
  function holdWorkerInitialization() {
    const init = deferred<void>();
    setupCtl.ensureOverride = () => init.promise;
    return init;
  }

  function makeDoc(numPages = 2) {
    return {
      numPages,
      getPage: vi.fn(async () => ({
        getViewport: ({ scale }: { scale: number }) => viewport(scale),
        render: vi.fn(() => ({ promise: Promise.resolve(), cancel: vi.fn() })),
      })),
      destroy: vi.fn(async () => undefined),
    };
  }

  // Records every getDocument invocation and returns a settled loading task per
  // URL by default; tests override individual URLs for controlled hangs/rejects.
  function trackLoadingTasks() {
    const calls: Array<{ url?: string }> = [];
    pdf.getDocument.mockImplementation((params: { url?: string }) => {
      calls.push(params);
      return { promise: Promise.resolve(makeDoc()), destroy: vi.fn(async () => undefined) };
    });
    return calls;
  }

  it("does not start a document load for a superseded URL change during initialization", async () => {
    const init = holdWorkerInitialization();
    const calls = trackLoadingTasks();
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();
    // Operation #1 is parked on worker initialization; nothing requested yet.
    expect(calls).toHaveLength(0);

    await wrapper.setProps({ pdfUrl: "/b.pdf" });
    await flushPromises();
    // Operation #2 superseded #1 and is parked on the same initialization.
    expect(calls).toHaveLength(0);

    init.resolve();
    await flushPromises();

    // Only the latest operation may initiate a load, and only for its own URL.
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe("/b.pdf");
    expect(wrapper.find(".ui-loading-state").exists()).toBe(false);
    expect(wrapper.find(".viewer-state.error").exists()).toBe(false);
  });

  it("does not start a document load after unmount during initialization", async () => {
    const init = holdWorkerInitialization();
    const calls = trackLoadingTasks();
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();
    expect(calls).toHaveLength(0);

    wrapper.unmount();
    active = null;
    init.resolve();
    await flushPromises();

    expect(calls).toHaveLength(0);
  });

  it("does not request an empty URL when the PDF URL is cleared during initialization", async () => {
    const init = holdWorkerInitialization();
    const calls = trackLoadingTasks();
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();

    await wrapper.setProps({ pdfUrl: "" });
    await flushPromises();
    init.resolve();
    await flushPromises();

    expect(calls).toHaveLength(0);
    // The cleared view must not keep a stale loading indicator.
    expect(wrapper.find(".ui-loading-state").exists()).toBe(false);
  });

  it("loads only the latest URL when several changes arrive during initialization", async () => {
    const init = holdWorkerInitialization();
    const calls = trackLoadingTasks();
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();

    await wrapper.setProps({ pdfUrl: "/b.pdf" });
    await flushPromises();
    await wrapper.setProps({ pdfUrl: "/c.pdf" });
    await flushPromises();
    init.resolve();
    await flushPromises();

    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe("/c.pdf");
  });

  it("keeps the newer document when an older load resolves after it", async () => {
    const calls: Array<{ url?: string }> = [];
    const staleDoc = makeDoc(2);
    let resolveStale!: (doc: unknown) => void;
    const taskADestroy = vi.fn(async () => undefined);
    pdf.getDocument.mockImplementation((params: { url?: string }) => {
      calls.push(params);
      if (params.url === "/a.pdf") {
        return {
          promise: new Promise((resolve) => {
            resolveStale = resolve;
          }),
          destroy: taskADestroy,
        };
      }
      // The newer document has more pages, so page 3 proves which doc is visible.
      return { promise: Promise.resolve(makeDoc(5)), destroy: vi.fn(async () => undefined) };
    });
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();
    expect(calls.map((call) => call.url)).toEqual(["/a.pdf"]);

    await wrapper.setProps({ pdfUrl: "/b.pdf" });
    await flushPromises();
    expect(calls.map((call) => call.url)).toEqual(["/a.pdf", "/b.pdf"]);

    resolveStale(staleDoc);
    await flushPromises();

    // The superseded task was destroyed when the newer load started, and the late
    // document was destroyed instead of replacing the visible one.
    expect(taskADestroy).toHaveBeenCalledTimes(1);
    expect(staleDoc.destroy).toHaveBeenCalledTimes(1);
    expect(wrapper.find(".viewer-state.error").exists()).toBe(false);
    await wrapper.setProps({ page: 3 });
    await flushPromises();
    expect(wrapper.get("canvas").attributes("aria-label")).toContain("3");
  });

  it("keeps the newer document's state when an older load rejects after it", async () => {
    const calls: Array<{ url?: string }> = [];
    let rejectStale!: (error: Error) => void;
    pdf.getDocument.mockImplementation((params: { url?: string }) => {
      calls.push(params);
      if (params.url === "/a.pdf") {
        return {
          promise: new Promise((_resolve, reject) => {
            rejectStale = reject;
          }),
          destroy: vi.fn(async () => undefined),
        };
      }
      return { promise: Promise.resolve(makeDoc(5)), destroy: vi.fn(async () => undefined) };
    });
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();

    await wrapper.setProps({ pdfUrl: "/b.pdf" });
    await flushPromises();
    expect(wrapper.find(".viewer-state.error").exists()).toBe(false);

    rejectStale(new Error("stale failure"));
    await flushPromises();

    // The stale rejection must not overwrite the newer load's visible state.
    expect(wrapper.find(".viewer-state.error").exists()).toBe(false);
    await wrapper.setProps({ page: 3 });
    await flushPromises();
    expect(wrapper.get("canvas").attributes("aria-label")).toContain("3");
  });

  it("destroys the pending task exactly once when unmounted mid-load", async () => {
    const calls = trackLoadingTasks();
    const taskADestroy = vi.fn(async () => undefined);
    pdf.getDocument.mockImplementation(() => {
      calls.push({});
      return { promise: new Promise(() => {}), destroy: taskADestroy };
    });
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();
    expect(calls).toHaveLength(1);

    wrapper.unmount();
    active = null;
    await flushPromises();

    expect(taskADestroy).toHaveBeenCalledTimes(1);
  });

  it("owns each loading task across open, close and reopen", async () => {
    const calls: Array<{ url?: string }> = [];
    const taskADestroy = vi.fn(async () => undefined);
    const taskBDestroy = vi.fn(async () => undefined);
    pdf.getDocument.mockImplementation((params: { url?: string }) => {
      calls.push(params);
      if (params.url === "/a.pdf") {
        return { promise: Promise.resolve(makeDoc()), destroy: taskADestroy };
      }
      return { promise: Promise.resolve(makeDoc()), destroy: taskBDestroy };
    });
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();
    expect(wrapper.get("canvas").attributes("aria-label")).toContain("1");
    expect(taskADestroy).not.toHaveBeenCalled();

    // Close: the URL is cleared; the open task must be destroyed exactly once.
    await wrapper.setProps({ pdfUrl: "" });
    await flushPromises();
    expect(taskADestroy).toHaveBeenCalledTimes(1);
    expect(wrapper.find(".ui-loading-state").exists()).toBe(false);
    expect(wrapper.find(".viewer-caption").exists()).toBe(false);

    // Reopen: a fresh task is created for the new URL.
    await wrapper.setProps({ pdfUrl: "/b.pdf" });
    await flushPromises();
    expect(calls.map((call) => call.url)).toEqual(["/a.pdf", "/b.pdf"]);
    expect(taskBDestroy).not.toHaveBeenCalled();
    expect(wrapper.get("canvas").attributes("aria-label")).toContain("1");

    wrapper.unmount();
    active = null;
    await flushPromises();
    expect(taskADestroy).toHaveBeenCalledTimes(1);
    expect(taskBDestroy).toHaveBeenCalledTimes(1);
  });

  it("surfaces an error when the worker dies mid-load, and the next open respawns", async () => {
    const calls: Array<{ url?: string }> = [];
    // The loading task never settles on its own, and its destroy hangs like a real
    // "Terminate" round-trip to a dead worker would.
    const hangingDestroy = vi.fn(() => new Promise(() => {}));
    pdf.getDocument.mockImplementation((params: { url?: string }) => {
      calls.push(params);
      if (params.url === "/a.pdf") {
        return { promise: new Promise(() => {}), destroy: hangingDestroy };
      }
      return { promise: Promise.resolve(makeDoc()), destroy: vi.fn(async () => undefined) };
    });
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();
    expect(calls.map((call) => call.url)).toEqual(["/a.pdf"]);
    expect(wrapper.find(".ui-loading-state").exists()).toBe(true);

    // The worker dies asynchronously while the document load is in flight.
    const worker = latestWorker();
    expect(worker).toBeDefined();
    worker?.dispatchError("worker thread crashed");
    await flushPromises();

    // The load must surface the failure on the viewer's existing error surface
    // instead of spinning forever.
    expect(wrapper.find(".viewer-state.error").exists()).toBe(true);
    expect(wrapper.find(".ui-loading-state").exists()).toBe(false);
    expect(worker?.terminateCount).toBe(1);

    // The next open must not be blocked by the dead worker's hanging destroy and
    // must get a fresh worker.
    await wrapper.setProps({ pdfUrl: "/b.pdf" });
    await flushPromises();

    expect(calls.map((call) => call.url)).toEqual(["/a.pdf", "/b.pdf"]);
    expect(latestWorker()).not.toBe(worker);
    expect(latestWorker()?.terminateCount).toBe(0);
    expect(installedWorker()).toBe(latestWorker());
    expect(wrapper.find(".viewer-state.error").exists()).toBe(false);
    expect(wrapper.get("canvas").attributes("aria-label")).toContain("1");
  });

  it("does not replace a healthy worker when an ordinary document load fails", async () => {
    const calls: Array<{ url?: string }> = [];
    let rejectLoad!: (error: Error) => void;
    pdf.getDocument.mockImplementation((params: { url?: string }) => {
      calls.push(params);
      if (params.url === "/a.pdf") {
        return {
          promise: new Promise((_resolve, reject) => {
            rejectLoad = reject;
          }),
          destroy: vi.fn(async () => undefined),
        };
      }
      return { promise: Promise.resolve(makeDoc()), destroy: vi.fn(async () => undefined) };
    });
    const wrapper = mountViewer({ pdfUrl: "/a.pdf" });
    await flushPromises();
    const worker = latestWorker();
    const constructed = workerState.constructed;

    rejectLoad(new Error("Invalid PDF structure"));
    await flushPromises();

    // The document failure is surfaced, but the worker is healthy: no termination,
    // no port swap, no respawn.
    expect(wrapper.find(".viewer-state.error").exists()).toBe(true);
    expect(worker?.terminateCount).toBe(0);
    expect(installedWorker()).toBe(worker);
    expect(workerState.constructed).toBe(constructed);

    // The next open reuses the same worker.
    await wrapper.setProps({ pdfUrl: "/b.pdf" });
    await flushPromises();
    expect(calls.map((call) => call.url)).toEqual(["/a.pdf", "/b.pdf"]);
    expect(workerState.constructed).toBe(constructed);
    expect(wrapper.find(".viewer-state.error").exists()).toBe(false);
  });
});
