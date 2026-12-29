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

// Background jobs on the client: loading the job list, following it live over the realtime socket (with fallback
// polling), cancelling, removing and clearing jobs, applying finished upserts, submitting LLM jobs and the progress
// toasts and desktop notifications they raise. The runtime's state object and helpers are passed in as dependencies.
import { isActiveJobStatus, isTerminalJobStatus, jobIdsToPruneFromDock } from "./operationsDock";
import { FALLBACK_POLL_MS, realtime as defaultRealtime } from "../realtime";
import type { RealtimeClient } from "../realtime/client";
import type { JobEvent } from "../realtime/protocol";
import { toast } from "../composables/notifications";
import { registerJobsActions } from "./jobsActions";
import { registerJobsPause } from "./jobsPause";

type Loose = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
/** Parameters of these legacy functions were never typed; they keep the shape their callers give them. */
type Any = any; // eslint-disable-line @typescript-eslint/no-explicit-any
/** A helper that still lives in the legacy runtime. */
type Fn = (...args: any[]) => any; // eslint-disable-line @typescript-eslint/no-explicit-any

/** The helpers that still live in the legacy runtime. */
type Helper =
  | "announceOperationDock"
  | "api"
  | "ensureJobProgressCard"
  | "jobLabel"
  | "jobProviderSummary"
  | "navigateTo"
  | "notifyOperationsChanged"
  | "persistJobPreferences"
  | "persistResearchPreferences"
  | "recordFingerprint"
  | "refreshCorpusBuildsHomeCardOnly"
  | "refreshOperationsPanelOnly"
  | "refreshRagProgressPanel"
  | "refreshStores"
  | "reviewItemFromKey"
  | "reviewKey"
  | "shell"
  | "touchupRecordPayload"
  | "tr"
  | "trf"
  | "updateOperationStackCount";
type Deps = { state: Loose; realtime?: RealtimeClient } & Record<Helper, Fn>;

/** Legacy interval, used only when realtime has not been started at all. */
const LEGACY_POLL_MS = 4000;

export function createJobsWorkspace(deps: Deps) {
  const realtime = deps.realtime ?? defaultRealtime;
  const {
    state,
    announceOperationDock,
    api,
    ensureJobProgressCard,
    jobLabel,
    jobProviderSummary,
    navigateTo,
    notifyOperationsChanged,
    persistJobPreferences,
    persistResearchPreferences,
    recordFingerprint,
    refreshCorpusBuildsHomeCardOnly,
    refreshOperationsPanelOnly,
    refreshRagProgressPanel,
    refreshStores,
    reviewItemFromKey,
    reviewKey,
    shell,
    touchupRecordPayload,
    tr,
    trf,
    updateOperationStackCount,
  } = deps;
  // Which finished jobs already raised a notification. Pruned with the job itself so a
  // reused job id can notify again.
  const jobCompletionNotified: Record<string, boolean> = {};
  /**
   * The single reconciliation path for job state. REST snapshots (bootstrap, resync, fallback polling,
   * explicit refresh) and realtime job events both end here, so toasts, desktop notifications,
   * upsert receipts and the Operations panel behave identically whichever transport delivered the change.
   */
  async function reconcileJobs(nextJobs: Any[], { rerender = false, fromSnapshot = false } = {}) {
    // The generation at reconciliation entry: REST snapshots are checked by their caller before
    // this runs, realtime events are current at delivery. The async receipt fetches below may
    // still span a pause, so continuations compare against this token.
    const generation = runtimeGeneration;
    const previousJobs = [...state.jobs];
    const previous = new Map(previousJobs.map((job) => [job.id, job.status]));
    state.jobs = nextJobs;
    if (fromSnapshot) state.jobsLastFetched = Date.now();
    const knownJobIds = new Set(state.jobs.map((job: Any) => job.id));
    const disappearedRagIds = previousJobs
      .filter((job) => job.type === "rag" && !knownJobIds.has(job.id))
      .map((job) => job.id);
    let jobBookkeepingChanged = false;
    let researchPreferencesChanged = false;
    if (disappearedRagIds.length && Array.isArray(state.ragConfig.run_history)) {
      const removed = new Set(disappearedRagIds);
      state.ragConfig.run_history = state.ragConfig.run_history.filter(
        (item: Any) => !removed.has(item.job_id),
      );
      researchPreferencesChanged = true;
      for (const id of disappearedRagIds) {
        const pruned = pruneClientJobState(id, {
          removeHistory: false,
          persist: false,
          publish: false,
        });
        jobBookkeepingChanged ||= pruned.jobPreferencesChanged;
      }
    }
    for (const id of Object.keys(state.jobApplied || {}))
      if (!knownJobIds.has(id)) {
        delete state.jobApplied[id];
        jobBookkeepingChanged = true;
      }
    for (const id of Object.keys(state.upsertJobApplied || {}))
      if (!knownJobIds.has(id)) {
        delete state.upsertJobApplied[id];
        jobBookkeepingChanged = true;
      }
    // Completion bookkeeping is in-memory only, but it must still die with the job:
    // a reused job id has to be able to notify again.
    for (const id of Object.keys(jobCompletionNotified))
      if (!knownJobIds.has(id)) delete jobCompletionNotified[id];
    if (jobBookkeepingChanged) persistJobPreferences();
    if (researchPreferencesChanged) persistResearchPreferences();
    for (const job of state.jobs) await syncUpsertJobReceipts(job, generation);
    // The receipt fetches above awaited; if the runtime paused meanwhile, the remaining
    // notifications and projections would describe the previous generation's snapshot.
    if (generation !== runtimeGeneration) return state.jobs;
    syncJobProgressToasts(previous);
    // Operations chrome renders from the jobs/operations projection. Reconciliation
    // publishes state changes but never reaches into shell DOM directly.
    notifyOperationsChanged();
    if (rerender && state.view === "home") refreshCorpusBuildsHomeCardOnly();
    if (state.view === "rag") refreshRagProgressPanel();
    return state.jobs;
  }
  async function refreshJobs({ rerender = false } = {}) {
    const generation = runtimeGeneration;
    try {
      const payload = await api("/api/jobs");
      // A pause that landed while the snapshot was in flight (logout, session expiry, account
      // switch) has already cleared or replaced the runtime state; reconciling the stale
      // response would resurrect the previous generation's jobs into it.
      if (generation !== runtimeGeneration) return state.jobs;
      return await reconcileJobs(payload.jobs || [], { rerender, fromSnapshot: true });
    } catch (error) {
      console.warn("Could not refresh background jobs", error);
      return state.jobs;
    }
  }
  /** How long until the next REST poll, or null when no server-state polling should run. */
  function pollDelay(): number | null {
    if (realtime.live) return null; // healthy socket: events replace polling
    if (realtime.fallbackActive) return FALLBACK_POLL_MS; // socket repeatedly unavailable
    if (realtime.status === "idle") return LEGACY_POLL_MS; // realtime never started
    return null; // briefly reconnecting: wait; a status change re-arms polling
  }
  function startJobPolling() {
    if (state.jobsPollTimer) return;
    // Never create an idle polling loop. A one-time bootstrap refresh discovers
    // restored server jobs; thereafter only known active jobs schedule polling.
    if (!state.jobs.some((job: Any) => ["queued", "running", "cancelling"].includes(job.status)))
      return;
    const delay = pollDelay();
    if (delay === null) return;
    const poll = async () => {
      state.jobsPollTimer = null;
      const generation = runtimeGeneration;
      if (!state.jobs.some((job: Any) => ["queued", "running", "cancelling"].includes(job.status)))
        return;
      if (pollDelay() === null) return;
      await refreshJobs({ rerender: state.view === "home" });
      if (generation !== runtimeGeneration) return; // paused while the snapshot was in flight
      const active = state.jobs.some((job: Any) =>
        ["queued", "running", "cancelling"].includes(job.status),
      );
      const next = pollDelay();
      if (active && next !== null) state.jobsPollTimer = setTimeout(poll, next);
    };
    state.jobsPollTimer = setTimeout(poll, delay);
  }
  function stopJobPolling() {
    if (state.jobsPollTimer) {
      clearTimeout(state.jobsPollTimer);
      state.jobsPollTimer = null;
    }
  }
  // ---- realtime ---------------------------------------------------------------------------------
  let realtimeBound = false;
  let resyncTimer: ReturnType<typeof setTimeout> | null = null;
  // Bumped by pauseRuntime (logout, session expiry, account switch). Continuations that
  // were already in flight when the runtime paused compare against it and must not
  // re-arm polling or restart anything on the paused runtime.
  let runtimeGeneration = 0;
  /** Coalesce bursts (terminal events, reconnects) into one authoritative REST snapshot. */
  function scheduleJobsResync(delay = 250) {
    if (resyncTimer) return;
    resyncTimer = setTimeout(async () => {
      resyncTimer = null;
      const generation = runtimeGeneration;
      await refreshJobs({ rerender: state.view === "home" });
      if (generation !== runtimeGeneration) return;
      startJobPolling();
    }, delay);
  }
  async function applyJobEvent(event: JobEvent) {
    const summary = event.payload.job;
    const known = state.jobs.some((job: Any) => job.id === summary.id);
    if (event.type === "job.removed" || !known) {
      // Removal or a job this page has not loaded yet: fetch the owner-scoped REST snapshot.
      scheduleJobsResync();
      return;
    }
    const next = state.jobs.map((job: Any) =>
      job.id === summary.id ? { ...job, ...summary } : job,
    );
    await reconcileJobs(next, { rerender: state.view === "home" });
    // Terminal events carry only a summary; results, errors and pending proposals come from REST.
    if (summary.status && isTerminalJobStatus(summary.status)) scheduleJobsResync();
  }
  /** Connect the realtime socket (after authentication) and follow the job feed. */
  function startRealtime() {
    if (!realtimeBound) {
      realtimeBound = true;
      realtime.subscribe("jobs", (event) => {
        if (event.resource_type === "job") void applyJobEvent(event as JobEvent);
      });
      realtime.onResync(() => scheduleJobsResync(0));
      realtime.onStatus((status) => {
        if (status === "idle") return; // paused (logout/expiry): nothing may re-arm polling
        if (realtime.live) stopJobPolling();
        else startJobPolling();
      });
    }
    realtime.start();
  }
  function pauseRuntime() {
    runtimeGeneration += 1;
    stopJobPolling();
    if (resyncTimer) {
      clearTimeout(resyncTimer);
      resyncTimer = null;
    }
    // Logout, session expiry and account switches all pause the runtime: close the socket too.
    realtime.stop();
  }
  registerJobsPause(pauseRuntime);
  function pruneClientJobState(
    jobId: Any,
    { removeHistory = true, persist = true, publish = true } = {},
  ) {
    const hadJobApplied = Object.prototype.hasOwnProperty.call(state.jobApplied || {}, jobId);
    const hadUpsertApplied = Object.prototype.hasOwnProperty.call(
      state.upsertJobApplied || {},
      jobId,
    );
    const beforeHistory = Array.isArray(state.ragConfig.run_history)
      ? state.ragConfig.run_history.length
      : 0;

    state.jobs = state.jobs.filter((job: Any) => job.id !== jobId);
    delete state.jobApplied?.[jobId];
    delete state.upsertJobApplied?.[jobId];
    delete jobCompletionNotified[jobId];
    if (removeHistory && Array.isArray(state.ragConfig.run_history)) {
      state.ragConfig.run_history = state.ragConfig.run_history.filter(
        (item: Any) => item.job_id !== jobId,
      );
    }

    const jobPreferencesChanged = hadJobApplied || hadUpsertApplied;
    const researchPreferencesChanged =
      removeHistory &&
      Array.isArray(state.ragConfig.run_history) &&
      state.ragConfig.run_history.length !== beforeHistory;
    if (persist) {
      if (jobPreferencesChanged) persistJobPreferences();
      if (researchPreferencesChanged) persistResearchPreferences();
    }

    // Operation chrome derives from job state. Publish that state transition;
    // do not reach into a rendered card from the job-data layer.
    if (publish) {
      notifyOperationsChanged();
      updateOperationStackCount();
    }
    return { jobPreferencesChanged, researchPreferencesChanged };
  }
  async function removeFinishedJob(jobId: Any, { refresh = true } = {}) {
    try {
      await api(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
      pruneClientJobState(jobId);
      if (refresh) await refreshJobs({ rerender: state.view === "home" });
      else updateOperationStackCount();
    } catch (error) {
      toast(
        trf("operations.remove_failed", {
          message: (error as Error).message,
        }),
        { tone: "danger" },
      );
    }
  }
  async function clearFinishedOperations() {
    try {
      await api("/api/jobs", { method: "DELETE" });
      document
        .querySelectorAll("#operationProgressStack [data-operation-id].operation-complete")
        .forEach((panel) => {
          delete state.operationProgress[(panel as HTMLElement).dataset.operationId!];
          panel.remove();
        });
      await refreshJobs({ rerender: true });
      updateOperationStackCount();
    } catch (error) {
      toast(
        trf("operations.clear_failed", {
          message: (error as Error).message,
        }),
        { tone: "danger" },
      );
    }
  }
  async function syncUpsertJobReceipts(job: Any, generation = runtimeGeneration) {
    if (job.type !== "upsert" || Number(job.completed || 0) <= 0) return;
    const applied = Number(state.upsertJobApplied?.[job.id] || 0);
    if (Number(job.completed || 0) <= applied) return;
    let detail;
    try {
      detail = await api(`/api/jobs/${encodeURIComponent(job.id)}`);
    } catch (error) {
      console.warn("Could not fetch upsert receipts", error);
      return;
    }
    // The fetch spanned an await: a pause that landed while it was in flight means these
    // receipts belong to the previous runtime generation and must not be written into the
    // cleared or replaced state.
    if (generation !== runtimeGeneration) return;
    const results = detail.results || [];
    if (!state.upsertJobApplied) state.upsertJobApplied = {};
    for (const result of results.slice(applied)) {
      const item = reviewItemFromKey(result.key);
      const stores = [result.store_name, ...(result.mirrored_stores || [])].filter(Boolean);
      for (const store of stores) {
        if (!state.upsertState[store]) state.upsertState[store] = {};
        if (!state.storePresence[store]) state.storePresence[store] = {};
        if (!state.storePresenceIds[store]) state.storePresenceIds[store] = {};
        state.upsertState[store][result.key] = {
          fingerprint: result.fingerprint,
          timestamp: result.completed_at || new Date().toISOString(),
          chroma_id: result.chroma_id,
          job_id: job.id,
          updates_count: result.updates_count,
        };
        state.storePresence[store][result.key] = true;
        state.storePresenceIds[store][result.key] = result.chroma_id || "";
        if (state.upsertIgnored?.[store]) delete state.upsertIgnored[store][result.key];
      }
      // If the local record changed while the background upsert was running, the
      // stored fingerprint intentionally remains the older one, so status becomes Pending.
      if (item && result.fingerprint !== recordFingerprint(item.file.records[item.index])) {
        // no-op: fingerprint mismatch is the pending-state signal
      }
    }
    state.upsertJobApplied[job.id] = results.length;
    persistJobPreferences();
    state.presenceVersion = Number(state.presenceVersion || 0) + 1;
    if (!["queued", "running", "cancelling"].includes(detail.status)) {
      try {
        await refreshStores();
      } catch {
        // Best effort: keep going with what we have.
      }
    }
  }
  async function cancelBackgroundJob(jobId: Any, { refresh = true } = {}) {
    const job = state.jobs.find((item: Any) => item.id === jobId);
    if (job?.cancel_requested) return;
    try {
      const updated = await api(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, {
        method: "POST",
        body: "{}",
      });
      state.jobs = state.jobs.map((item: Any) => (item.id === jobId ? updated : item));
      syncJobProgressToasts();
      if (refresh) {
        if (state.view === "home") refreshOperationsPanelOnly();
        if (state.view === "rag") refreshRagProgressPanel();
      }
      const cancellationDetail = tr(
        updated.type === "llm" || updated.type === "llm_tool"
          ? "runtime.toast.cancel_detail_llm"
          : updated.type === "rag"
            ? "runtime.toast.cancel_detail_rag"
            : updated.type === "upsert"
              ? "runtime.toast.cancel_detail_upsert"
              : "runtime.toast.cancel_detail_default",
      );
      toast(
        updated.status === "cancelled"
          ? trf("runtime.toast.job_cancelled", { label: jobLabel(updated) })
          : trf("runtime.toast.cancellation_requested", {
              label: jobLabel(updated),
              detail: cancellationDetail,
            }),
        { tone: "info" },
      );
      return updated;
    } catch (error) {
      toast(trf("runtime.toast.cancel_failed", { detail: (error as Error).message }), {
        tone: "danger",
      });
      return null;
    }
  }
  async function submitBackgroundLlmJob(
    items: Any,
    config: Any,
    fields: Any,
    instructions: Any,
    mode: Any,
  ) {
    const payload = {
      items: items.map((item: Any) => ({
        key: item.key || reviewKey(item.file, item.index),
        record: touchupRecordPayload(item.file.records[item.index], fields),
        fingerprint: recordFingerprint(item.file.records[item.index]),
      })),
      fields: [...fields],
      instructions: instructions || "",
      model: config.model,
      provider: config.provider,
      base_url: config.base_url,
      api_key: config.api_key,
      provider_profile_id: config.provider_profile_id,
      max_concurrent_requests: config.max_concurrent_requests,
      ollama: config.ollama,
      mode: mode === "auto" ? "auto" : "review",
    };
    const job = await api("/api/jobs/llm", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.jobs = [job, ...state.jobs.filter((existing: Any) => existing.id !== job.id)];
    syncJobProgressToasts();
    startJobPolling();
    toast(
      trf(
        mode === "auto" ? "runtime.toast.auto_improve_started" : "runtime.toast.llm_review_started",
        { count: items.length },
      ),
      { tone: "success" },
    );
    return job;
  }
  function registerExternalJob(job: Any) {
    if (!job?.id) return;
    state.jobs = [job, ...state.jobs.filter((existing: Any) => existing.id !== job.id)];
    syncJobProgressToasts();
    startJobPolling();
    shell();
  }
  function maybeDesktopNotify(job: Any) {
    if (!state.appConfig.desktop_notifications) return;
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    try {
      const notification = new Notification(`${jobLabel(job)} ${job.status}`, {
        body:
          job.type === "rag"
            ? `${job.prompt || "RAG pipeline"} · ${job.stage_detail || job.status}`
            : job.type === "llm"
              ? `${job.completed}/${job.total} records processed · ${job.pending_result_count || 0} pending results`
              : job.type === "llm_tool"
                ? `${job.label || "LLM operation"} · ${job.status}`
                : `${job.label || job.store_name || "Chroma sync"} · ${job.completed}/${job.total} records committed`,
        tag: `derridai-job-${job.id}`,
      });
      notification.onclick = () => {
        window.focus();
        navigateTo("home");
        notification.close();
      };
    } catch (error) {
      console.warn("Desktop notification failed", error);
    }
  }
  function syncJobProgressToasts(previous = new Map()) {
    for (const job of state.jobs) {
      if (isActiveJobStatus(job.status)) {
        if (previous.size && !previous.has(job.id)) {
          announceOperationDock(trf("operations.live_started", { label: jobLabel(job) }));
        }
        ensureJobProgressCard(job);
        continue;
      }
      const transitioned =
        previous.get(job.id) &&
        previous.get(job.id) !== job.status &&
        isTerminalJobStatus(job.status);
      const panel = document.querySelector(`[data-job-operation="${CSS.escape(job.id)}"]`);
      if (panel || transitioned) ensureJobProgressCard(job);
      if (transitioned && !jobCompletionNotified[job.id]) {
        jobCompletionNotified[job.id] = true;
        if (
          job.status === "completed" &&
          job.type === "llm_tool" &&
          (job.tool || job.mode) === "language_dictionary"
        ) {
          window.dispatchEvent(
            new CustomEvent("derridai:languages-changed", {
              detail: { source: "translation-job", jobId: job.id },
            }),
          );
        }
        {
          const providerSummary = jobProviderSummary(job);
          const unit = tr(
            job.type === "rag"
              ? "runtime.toast.unit_stages"
              : job.type === "llm_tool" && (job.tool || job.mode) === "work_metadata"
                ? "dynamic.works"
                : "dynamic.records",
          );
          toast(
            trf("runtime.toast.job_progress", {
              label: `${jobLabel(job)}${providerSummary ? ` · ${providerSummary}` : ""}`,
              status: tr(`operations.status.${job.status}`, job.status),
              completed: job.completed,
              total: job.total,
              unit,
            }),
            {
              tone:
                job.status === "failed"
                  ? "danger"
                  : job.status === "completed"
                    ? "success"
                    : job.status === "blocked"
                      ? "warning"
                      : "info",
            },
          );
        }
        const liveKey =
          job.status === "failed"
            ? "operations.live_failed"
            : job.status === "cancelled"
              ? "operations.live_cancelled"
              : job.status === "blocked"
                ? "operations.live_blocked"
                : "operations.live_completed";
        const liveFallback =
          job.status === "failed"
            ? "{label} failed"
            : job.status === "cancelled"
              ? "{label} cancelled"
              : job.status === "blocked"
                ? "{label} needs attention"
                : "{label} completed";
        announceOperationDock(trf(liveKey, liveFallback, { label: jobLabel(job) }));
        maybeDesktopNotify(job);
      }
    }
    const liveIds = state.jobs.map((job: Any) => job.id);
    const visibleIds = [...document.querySelectorAll("[data-job-operation]")].map(
      (panel) => (panel as HTMLElement).dataset.jobOperation as string,
    );
    for (const id of jobIdsToPruneFromDock(visibleIds, liveIds)) {
      document.querySelector(`[data-job-operation="${CSS.escape(id)}"]`)?.remove();
    }
    updateOperationStackCount();
  }
  const actions = {
    refreshJobs,
    reconcileJobs,
    applyJobEvent,
    startRealtime,
    startJobPolling,
    pauseRuntime,
    pruneClientJobState,
    removeFinishedJob,
    clearFinishedOperations,
    syncUpsertJobReceipts,
    cancelBackgroundJob,
    submitBackgroundLlmJob,
    registerExternalJob,
    maybeDesktopNotify,
    syncJobProgressToasts,
  };
  registerJobsActions(actions);
  return actions;
}
