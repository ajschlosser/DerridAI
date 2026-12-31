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

// The Compare reader follows the same notice contract as Search and Record: a cached or
// failed library read must not establish freshness, and only an explicit "load newer"
// that actually fetched current records may acknowledge. The realtime side runs through
// a real RealtimeClient + data bridge over a fake socket on the shared query client,
// with the real useNewerData composable.
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";
import { RealtimeClient, type SocketLike } from "../../src/realtime/client";
import { startDataBridge } from "../../src/realtime/dataBridge";

const records = {
  a: { record_id: "r-a", work: "Glas", document_author: "Derrida", text: "left" },
  b: { record_id: "r-b", work: "Glas", document_author: "Derrida", text: "right" },
};
const compareLibrary = vi.hoisted(() => ({
  getCompareLibrary: vi.fn(() => [
    { value: "f::0", label: "tab.jsonl · r-a · Glas", search: "derrida" },
    { value: "f::1", label: "tab.jsonl · r-b · Glas", search: "derrida" },
  ]),
  getCompareRecord: vi.fn((key: string) =>
    key === "f::0"
      ? { record: records.a, label: "r-a" }
      : key === "f::1"
        ? { record: records.b, label: "r-b" }
        : null,
  ),
  ensureCompareLibrary: vi.fn(async () => undefined),
  invalidateCompareLibrary: vi.fn(),
}));
const clipboard = vi.hoisted(() => ({ copyJsonToClipboard: vi.fn(), copyCitation: vi.fn() }));
const compareDraft = vi.hoisted(() => ({
  load: vi.fn(async () => null),
  save: vi.fn(async () => undefined),
}));
vi.mock("../../src/domain/clipboardCopy", () => ({ ...clipboard }));
vi.mock("../../src/domain/sharedCompareLibrary", () => ({ ...compareLibrary }));
vi.mock("../../src/features/compare/compareDraft", () => ({
  loadCompareDraft: compareDraft.load,
  saveCompareDraft: compareDraft.save,
}));

import CompareView from "../../src/views/CompareView.vue";
import { compareState, createCompareState, touchCorpus } from "../../src/state/workspaceState";
import { useAuthStore } from "../../src/stores/auth";
import { useI18nStore } from "../../src/stores/i18n";

class FakeSocket implements SocketLike {
  readyState = 1;
  sent: string[] = [];
  onopen: SocketLike["onopen"] = null;
  onmessage: SocketLike["onmessage"] = null;
  onclose: SocketLike["onclose"] = null;
  onerror: SocketLike["onerror"] = null;
  send(data: string) {
    this.sent.push(data);
  }
  close() {}
  push(frame: unknown) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
}

let socket: FakeSocket | null = null;
const cleanups: Array<() => void> = [];

function startRealtime() {
  const created = new FakeSocket();
  socket = created;
  const client = new RealtimeClient({ createSocket: () => created });
  client.start();
  const stop = startDataBridge(client, queryClient);
  cleanups.push(() => stop());
  cleanups.push(() => client.stop());
  return created;
}

function streamReady() {
  socket?.push({
    type: "connection.ready",
    payload: {
      protocol_version: 1,
      connection_id: "c",
      last_event_id: 0,
      heartbeat_seconds: 20,
      idle_timeout_seconds: 60,
    },
  });
}

let changeSerial = 0;
function corpusChanged() {
  changeSerial += 1;
  socket?.push({
    type: "resource.changed",
    event_id: changeSerial,
    resource_type: "data",
    resource_id: "corpus_records",
    revision: changeSerial,
    timestamp: "2026-12-30T00:00:00Z",
    payload: { resource: "corpus_records" },
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((yes) => {
    resolve = yes;
  });
  return { promise, resolve };
}

async function mountView() {
  const pinia = createPinia();
  setActivePinia(pinia);
  useAuthStore().user = { id: 1, username: "u", role: "admin", capabilities: [] } as never;
  useI18nStore().languages = [{ code: "en-US", name: "English", flag: "🇺🇸" }] as never;
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/compare", component: CompareView }],
  });
  await router.push("/compare");
  await router.isReady();
  const wrapper = mount(CompareView, {
    attachTo: document.body,
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  });
  await flushPromises();
  return wrapper;
}

const bannerVisible = (wrapper: Awaited<ReturnType<typeof mountView>>) =>
  wrapper.find(".newer-data-banner").exists();

beforeEach(() => {
  vi.clearAllMocks();
  changeSerial = 0;
  compareLibrary.ensureCompareLibrary.mockResolvedValue(undefined);
  compareDraft.load.mockResolvedValue(null);
  compareDraft.save.mockResolvedValue(undefined);
  compareLibrary.getCompareLibrary.mockReturnValue([
    { value: "f::0", label: "tab.jsonl · r-a · Glas", search: "derrida" },
    { value: "f::1", label: "tab.jsonl · r-b · Glas", search: "derrida" },
  ]);
  Object.assign(compareState, createCompareState(), { compareA: "f::0" });
});

afterEach(() => {
  for (const cleanup of cleanups.splice(0).reverse()) cleanup();
  socket = null;
  queryClient.clear();
});

describe("Compare page newer-data notices", () => {
  it("keeps a pending notice when the loaded corpus changes under the reader", async () => {
    startRealtime();
    const wrapper = await mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    // A local corpus change re-projects the library from loaded state; the
    // re-projection does not include what changed on the server, so the notice
    // must survive it.
    const before = compareLibrary.getCompareLibrary.mock.calls.length;
    touchCorpus();
    await flushPromises();

    expect(compareLibrary.getCompareLibrary.mock.calls.length).toBeGreaterThan(before);
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("clears the banner after an explicit Load newer read succeeds", async () => {
    startRealtime();
    const wrapper = await mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    // The explicit read clears the cached store page and fetches in strict mode:
    // a library it cannot establish as current must not clear the notice.
    expect(compareLibrary.invalidateCompareLibrary).toHaveBeenCalled();
    expect(compareLibrary.ensureCompareLibrary).toHaveBeenLastCalledWith({ strict: true });
    expect(bannerVisible(wrapper)).toBe(false);
    wrapper.unmount();
  });

  it("keeps the banner and its retry path when the fresh read fails", async () => {
    startRealtime();
    const wrapper = await mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    compareLibrary.ensureCompareLibrary.mockRejectedValueOnce(new Error("store offline"));
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("store offline");
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps the banner when a change lands during the fresh read", async () => {
    startRealtime();
    const wrapper = await mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    const read = deferred<undefined>();
    compareLibrary.ensureCompareLibrary.mockReturnValueOnce(read.promise);
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();
    corpusChanged();
    read.resolve(undefined);
    await flushPromises();

    // The read covered the notice that predated the click; the change that landed
    // while it was in flight may postdate the fetched library: the notice stays.
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });
});
