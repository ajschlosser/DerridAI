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

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "../../src/composables/notifications";
import { createJobsWorkspace } from "../../src/domain/jobsWorkspace";
import { createRuntimeState } from "../../src/state/runtimeState";
import { jobsState } from "../../src/state/jobsState";
import { RealtimeClient } from "../../src/realtime/client";
import { MockSocket, jobEvent } from "./realtime-support";

vi.mock("../../src/composables/notifications", () => ({ toast: vi.fn() }));

type Anything = any;

// The dashboard's job scenarios (polling, refresh, cancel, remove, clear) are covered by the legacy baseline, recorded
// before this logic moved; these pin the state handling that does not need a rendered page.
function setup(overrides: Record<string, unknown> = {}) {
  const state = createRuntimeState() as unknown as Record<string, Anything>;
  state.view = "home";
  state.ragConfig = { run_history: [{ job_id: "a" }, { job_id: "b" }] };
  const spies: Record<string, ReturnType<typeof vi.fn>> = {};
  const deps = new Proxy(
    {
      state,
      tr: (_key: string, fallback = "") => fallback,
      trf: (key: string, values: Record<string, unknown> = {}) =>
        `${key} ${Object.values(values).join(" ")}`,
      isActiveJobStatus: (status: string) => ["queued", "running", "cancelling"].includes(status),
      // Never started: behaves like the pre-realtime client.
      realtime: new RealtimeClient({ createSocket: (url) => new MockSocket(url) }),
      ...overrides,
    } as Record<string, unknown>,
    {
      get: (target, name: string) => {
        if (name in target) return target[name];
        spies[name] ??= vi.fn();
        return spies[name];
      },
    },
  );
  const workspace = createJobsWorkspace(deps as never) as Record<
    string,
    (...args: unknown[]) => Anything
  >;
  return { state, spies, workspace };
}

describe("jobs workspace", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    jobsState.jobs = [];
  });
  afterEach(() => {
    vi.useRealTimers();
    jobsState.jobs = [];
  });

  it("publishes job changes without rewriting application chrome DOM", async () => {
    document.body.innerHTML = '<button id="operationsBtn">Shell owns this</button>';
    const api = vi.fn(async () => ({ jobs: [{ id: "a", status: "running" }] }));
    const { spies, workspace } = setup({ api });

    await workspace.refreshJobs();

    expect(document.querySelector("#operationsBtn")?.textContent).toBe("Shell owns this");
    expect(spies.notifyOperationsChanged).toHaveBeenCalledTimes(1);
  });

  it("persists pruned job bookkeeping without serializing the whole workspace", async () => {
    const api = vi.fn(async () => ({ jobs: [] }));
    const { state, spies, workspace } = setup({ api });
    state.jobApplied = { stale: true };
    state.upsertJobApplied = { stale: 3 };

    await workspace.refreshJobs();

    expect(state.jobApplied).toEqual({});
    expect(state.upsertJobApplied).toEqual({});
    expect(spies.persistJobPreferences).toHaveBeenCalledTimes(1);
    expect(spies.persistResearchPreferences).not.toHaveBeenCalled();
    expect(spies.persistPrefs).toBeUndefined();
  });

  it("never starts an idle polling loop", () => {
    const { state, workspace } = setup();
    state.jobs = [{ id: "a", status: "completed" }];
    workspace.startJobPolling();
    expect(state.jobsPollTimer ?? null).toBeNull();
  });

  it("schedules a poll while a job is active, and stops when paused", async () => {
    const jobs = [{ id: "a", status: "running" }];
    const { state, spies, workspace } = setup({
      api: vi.fn(async () => ({ jobs: jobs.map((job) => ({ ...job })) })),
    });
    state.jobs = jobs;
    workspace.startJobPolling();
    expect(state.jobsPollTimer).not.toBeNull();
    workspace.pauseRuntime();
    expect(state.jobsPollTimer).toBeNull();
    expect(spies.api).toBeUndefined();
  });

  it("does not re-arm polling when a pause lands while a snapshot is in flight", async () => {
    const jobs = [{ id: "a", status: "running" }];
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const api = vi.fn(async () => {
      await gate;
      return { jobs: jobs.map((job) => ({ ...job })) };
    });
    const { state, workspace } = setup({ api });
    state.jobs = jobs;
    workspace.startJobPolling();
    await vi.advanceTimersByTimeAsync(4000); // the legacy interval; poll() reaches the gated snapshot
    expect(api).toHaveBeenCalledTimes(1);
    // Logout, session expiry, and account switches pause the runtime mid-request.
    workspace.pauseRuntime();
    release?.();
    await vi.advanceTimersByTimeAsync(0);
    // The paused runtime must not resume polling, even though the in-flight
    // snapshot resolved afterwards and still lists an active job.
    expect(state.jobsPollTimer).toBeNull();
    await vi.advanceTimersByTimeAsync(8000);
    expect(api).toHaveBeenCalledTimes(1);
  });

  it("does not reconcile a snapshot that resolves after the runtime paused", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const stale = { id: "old", type: "llm", status: "running", completed: 0, total: 3 };
    const api = vi.fn(async () => {
      await gate;
      return { jobs: [{ ...stale }] };
    });
    const { state, spies, workspace } = setup({ api });
    state.jobs = [{ ...stale }];
    workspace.startJobPolling();
    await vi.advanceTimersByTimeAsync(4000); // the poll fires; its snapshot request is in flight
    expect(api).toHaveBeenCalledTimes(1);
    // Logout, session expiry, and account switches pause the runtime and then clear the
    // shared job state (setUserContext(null) empties jobsState). The stale response must
    // not reconcile into that cleared state when it finally resolves.
    workspace.pauseRuntime();
    jobsState.jobs = [];
    state.jobApplied = {};
    state.upsertJobApplied = {};
    spies.notifyOperationsChanged.mockClear();
    spies.ensureJobProgressCard.mockClear();
    release?.();
    await vi.advanceTimersByTimeAsync(0);
    expect(state.jobs).toEqual([]);
    expect(spies.notifyOperationsChanged).not.toHaveBeenCalled();
    expect(spies.ensureJobProgressCard).not.toHaveBeenCalled();
    expect(state.jobsPollTimer).toBeNull();
  });

  it("discards upsert receipts whose fetch spans a pause", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const api = vi.fn(async (path: string) => {
      if (path === "/api/jobs")
        return {
          jobs: [{ id: "u1", type: "upsert", status: "completed", completed: 2, total: 2 }],
        };
      await gate; // the receipt fetch for /api/jobs/u1 stays in flight
      return {
        status: "completed",
        results: [
          {
            key: "db1::r1",
            store_name: "db1",
            fingerprint: "f1",
            chroma_id: "c1",
            completed_at: "2026-12-28T00:00:00Z",
            updates_count: 1,
          },
          {
            key: "db1::r2",
            store_name: "db1",
            fingerprint: "f2",
            chroma_id: "c2",
            completed_at: "2026-12-28T00:00:00Z",
            updates_count: 1,
          },
        ],
      };
    });
    const { state, spies, workspace } = setup({ api });
    const refresh = workspace.refreshJobs();
    await vi.advanceTimersByTimeAsync(0); // the snapshot reconciles; the receipt fetch is gated
    expect(api).toHaveBeenCalledTimes(2);
    workspace.pauseRuntime();
    jobsState.jobs = [];
    state.jobApplied = {};
    state.upsertJobApplied = {};
    spies.persistJobPreferences.mockClear();
    spies.refreshStores.mockClear();
    release?.();
    await refresh;
    await vi.advanceTimersByTimeAsync(0);
    // Receipts fetched across the pause belong to the previous generation: they must not
    // repopulate presence/upsert state, persist bookkeeping, or refresh the store list.
    expect(state.upsertState).toEqual({});
    expect(state.storePresence).toEqual({});
    expect(state.upsertJobApplied).toEqual({});
    expect(state.presenceVersion).toBe(0);
    expect(spies.persistJobPreferences).not.toHaveBeenCalled();
    expect(spies.refreshStores).not.toHaveBeenCalled();
  });

  it("reconciles normally once the runtime resumes under a new identity", async () => {
    const api = vi.fn(async () => ({
      jobs: [{ id: "new", type: "llm", status: "running", completed: 0, total: 1 }],
    }));
    const { state, spies, workspace } = setup({ api });
    workspace.pauseRuntime(); // the previous identity pauses; a later bootstrap refreshes
    jobsState.jobs = [];
    await workspace.refreshJobs();
    expect(state.jobs.map((job: { id: string }) => job.id)).toEqual(["new"]);
    expect(spies.notifyOperationsChanged).toHaveBeenCalled();
    // Polling may arm again on the resumed runtime while a job is active.
    workspace.startJobPolling();
    expect(state.jobsPollTimer).not.toBeNull();
    workspace.pauseRuntime();
  });

  it("prunes completion bookkeeping with the job so a reused id can notify again", async () => {
    const api = vi.fn(async () => ({ jobs: [] }));
    const { workspace } = setup({ api });
    vi.mocked(toast).mockClear();
    const running = {
      id: "a",
      type: "llm",
      status: "running",
      completed: 1,
      total: 3,
      label: "LLM",
    };
    const completed = {
      id: "a",
      type: "llm",
      status: "completed",
      completed: 3,
      total: 3,
      label: "LLM",
    };
    await workspace.reconcileJobs([running]);
    await workspace.reconcileJobs([completed]);
    // The job leaves the snapshot (cleared server-side), then the same id is reused.
    await workspace.refreshJobs();
    await workspace.reconcileJobs([running]);
    await workspace.reconcileJobs([completed]);
    const progressToasts = vi
      .mocked(toast)
      .mock.calls.filter(([message]) => String(message).includes("runtime.toast.job_progress"));
    expect(progressToasts).toHaveLength(2);
  });

  it("registers a job started elsewhere at the front of the list and starts polling", () => {
    const { state, spies, workspace } = setup();
    state.jobs = [{ id: "old", status: "completed" }];
    workspace.registerExternalJob({ id: "new", status: "running" });
    expect(state.jobs.map((job: { id: string }) => job.id)).toEqual(["new", "old"]);
    expect(state.jobsPollTimer).not.toBeNull();
    expect(spies.shell).toHaveBeenCalled();
    workspace.registerExternalJob({ status: "running" });
    expect(state.jobs).toHaveLength(2);
    workspace.pauseRuntime();
  });

  it("forgets everything about a removed job", () => {
    const { state, spies, workspace } = setup();
    state.jobs = [{ id: "a" }, { id: "b" }];
    state.jobApplied = { a: true, b: true };
    state.upsertJobApplied = { a: true };
    workspace.pruneClientJobState("a");
    expect(state.jobs.map((job: { id: string }) => job.id)).toEqual(["b"]);
    expect(state.jobApplied).toEqual({ b: true });
    expect(state.upsertJobApplied).toEqual({});
    expect(state.ragConfig.run_history).toEqual([{ job_id: "b" }]);
    expect(spies.persistJobPreferences).toHaveBeenCalledTimes(1);
    expect(spies.persistResearchPreferences).toHaveBeenCalledTimes(1);
    expect(spies.notifyOperationsChanged).toHaveBeenCalled();
    expect(spies.updateOperationStackCount).toHaveBeenCalled();
    workspace.pruneClientJobState("b", { removeHistory: false });
    expect(state.ragConfig.run_history).toEqual([{ job_id: "b" }]);
    expect(spies.persistResearchPreferences).toHaveBeenCalledTimes(1);
  });

  it("removes a finished job on the server, then in the client, then refreshes", async () => {
    const api = vi.fn(async (path: string) => (path === "/api/jobs" ? { jobs: [] } : { ok: true }));
    const { state, spies, workspace } = setup({ api });
    state.jobs = [{ id: "a" }];
    await workspace.removeFinishedJob("a");
    expect(api).toHaveBeenNthCalledWith(1, "/api/jobs/a", { method: "DELETE" });
    expect(state.jobs).toEqual([]);
    expect(spies.persistResearchPreferences).toHaveBeenCalled();
    expect(spies.persistPrefs).toBeUndefined();
    expect(api).toHaveBeenCalledWith("/api/jobs");
  });

  describe("with the realtime socket", () => {
    function liveSetup(overrides: Record<string, unknown> = {}) {
      MockSocket.instances = [];
      const realtime = new RealtimeClient({
        createSocket: (url) => new MockSocket(url),
        url: () => "ws://t",
        random: () => 1,
      });
      const context = setup({ realtime, ...overrides });
      context.workspace.startRealtime();
      const socket = MockSocket.instances[0];
      socket.ready();
      return { ...context, realtime, socket };
    }

    it("replaces polling with events while the socket is healthy", () => {
      const api = vi.fn(async () => ({ jobs: [] }));
      const { state, workspace, socket } = liveSetup({ api });
      state.jobs = [{ id: "a", status: "running" }];
      workspace.startJobPolling();
      expect(state.jobsPollTimer ?? null).toBeNull();
      expect(socket.sent[0]).toEqual({ type: "subscribe", topics: ["jobs"] });
    });

    it("merges a job event through the shared reconciliation and notifies once", async () => {
      const api = vi.fn(async () => ({
        jobs: [{ id: "a", type: "llm", status: "completed", completed: 3, total: 3 }],
      }));
      const { state, spies, socket } = liveSetup({ api });
      await vi.advanceTimersByTimeAsync(0); // initial "connected" resync
      api.mockClear();
      state.jobs = [
        { id: "a", type: "llm", status: "running", completed: 1, total: 3, label: "LLM" },
      ];

      socket.frame(
        jobEvent(1, 1, { id: "a", type: "llm", status: "running", completed: 2, total: 3 }),
      );
      await vi.advanceTimersByTimeAsync(0);
      expect(state.jobs[0]).toMatchObject({ completed: 2, label: "LLM" });
      expect(spies.notifyOperationsChanged).toHaveBeenCalled();
      expect(api).not.toHaveBeenCalled();

      socket.frame(
        jobEvent(
          2,
          2,
          { id: "a", type: "llm", status: "completed", completed: 3 },
          "job.completed",
        ),
      );
      await vi.advanceTimersByTimeAsync(300);
      // The terminal summary is followed by one authoritative REST snapshot.
      expect(api).toHaveBeenCalledWith("/api/jobs");
      expect(state.jobs[0].status).toBe("completed");
      const completions = vi
        .mocked(toast)
        .mock.calls.filter(([message]) => String(message).includes("completed"));
      expect(completions).toHaveLength(1);
    });

    it("fetches the REST snapshot for jobs it has not loaded yet", async () => {
      const api = vi.fn(async () => ({ jobs: [{ id: "new", status: "queued" }] }));
      api.mockResolvedValueOnce({ jobs: [] });
      const { state, socket } = liveSetup({ api });
      await vi.advanceTimersByTimeAsync(300);
      api.mockClear();
      socket.frame(jobEvent(1, 1, { id: "new", status: "queued" }, "job.created"));
      await vi.advanceTimersByTimeAsync(300);
      expect(api).toHaveBeenCalledWith("/api/jobs");
      expect(state.jobs.map((job: { id: string }) => job.id)).toEqual(["new"]);
    });

    it("does not restart polling from a resync that completes after a pause", async () => {
      MockSocket.instances = [];
      const realtime = new RealtimeClient({
        createSocket: (url) => new MockSocket(url),
        url: () => "ws://t",
        random: () => 1,
      });
      let release: (() => void) | undefined;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      let calls = 0;
      const api = vi.fn(async () => {
        calls += 1;
        // The connect resync settles; the event-driven resync stays in flight.
        if (calls > 1) await gate;
        return { jobs: [{ id: "a", status: "running" }] };
      });
      const { state, workspace } = setup({ realtime, api });
      workspace.startRealtime();
      const socket = MockSocket.instances[0];
      socket.ready();
      await vi.advanceTimersByTimeAsync(0);
      expect(state.jobs).toHaveLength(1);
      socket.frame(jobEvent(1, 1, { id: "gone", status: "running" }, "job.removed"));
      await vi.advanceTimersByTimeAsync(250); // resync fires and reaches the gated snapshot
      expect(api).toHaveBeenCalledTimes(2);
      workspace.pauseRuntime();
      release?.();
      await vi.advanceTimersByTimeAsync(0);
      // The resync continuation must not restart polling on the paused runtime.
      expect(state.jobsPollTimer).toBeNull();
      await vi.advanceTimersByTimeAsync(8000);
      expect(api).toHaveBeenCalledTimes(2);
    });

    it("treats a blocked job as terminal: resyncs, announces, and toasts once", async () => {
      const api = vi.fn(async () => ({
        jobs: [{ id: "a", type: "pdf_corpus", status: "blocked", label: "PDF corpus" }],
      }));
      const { state, spies, socket } = liveSetup({ api });
      await vi.advanceTimersByTimeAsync(0); // initial connected resync
      api.mockClear();
      vi.mocked(toast).mockClear();
      state.jobs = [{ id: "a", type: "pdf_corpus", status: "running", label: "PDF corpus" }];

      socket.frame(
        jobEvent(
          1,
          1,
          { id: "a", type: "pdf_corpus", status: "blocked", label: "PDF corpus" },
          "job.needs_attention",
        ),
      );
      await vi.advanceTimersByTimeAsync(300);

      // The blocked summary is not authoritative: one REST resync must follow.
      expect(api).toHaveBeenCalledWith("/api/jobs");
      const progressToasts = vi
        .mocked(toast)
        .mock.calls.filter(([message]) => String(message).includes("runtime.toast.job_progress"));
      expect(progressToasts).toHaveLength(1);
      const blockedAnnouncements = spies.announceOperationDock.mock.calls
        .map(([message]) => String(message))
        .filter((message) => message.startsWith("operations.live_blocked"));
      expect(blockedAnnouncements).toHaveLength(1);
    });

    it("falls back to slow polling when the socket keeps failing, and closes on pause", async () => {
      const api = vi.fn(async () => ({ jobs: [{ id: "a", status: "running" }] }));
      const { state, workspace, realtime, socket } = liveSetup({ api });
      state.jobs = [{ id: "a", status: "running" }];
      socket.serverClose(1006);
      for (let i = 0; i < 3; i += 1) {
        await vi.runOnlyPendingTimersAsync();
        MockSocket.instances[MockSocket.instances.length - 1].serverClose(1006);
      }
      expect(realtime.fallbackActive).toBe(true);
      expect(state.jobsPollTimer).not.toBeNull();
      workspace.pauseRuntime();
      expect(state.jobsPollTimer).toBeNull();
      expect(realtime.status).toBe("idle");
    });
  });
});
