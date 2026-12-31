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

// The Record reader follows the same notice contract as Search: a genuine change that
// the displayed snapshot cannot be known to include must survive local re-derivation,
// and only an explicit "load newer" fresh read may acknowledge. The realtime side runs
// through a real RealtimeClient + data bridge over a fake socket on the shared query
// client, with the real useNewerData composable.
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { reactive } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";
import { RealtimeClient, type SocketLike } from "../../src/realtime/client";
import { startDataBridge } from "../../src/realtime/dataBridge";

const mocks = vi.hoisted(() => ({
  snapshot: vi.fn(),
  remember: vi.fn(),
  graph: vi.fn(),
  model: vi.fn(),
  semantic: vi.fn(),
  navigate: vi.fn(),
}));
vi.mock("../../src/domain/sharedRecordWorkspace", () => ({
  sharedRecordWorkspace: {
    getRecordWorkspaceSnapshot: mocks.snapshot,
    rememberRecordWorkspaceSnapshot: mocks.remember,
    getRecordObjectGraph: mocks.graph,
    getDerridaiNormativeModel: mocks.model,
    recordWorkspaceNavigate: mocks.navigate,
  },
}));
vi.mock("../../src/api/corpus", () => ({
  corpusBuildsApi: { recordSemanticMapBuild: mocks.semantic },
}));
const route = reactive({
  fullPath: "/record?record=0",
  path: "/record",
  query: { record: "0" } as Record<string, string>,
});
vi.mock("vue-router", () => ({ useRoute: () => route }));

import RecordView from "../../src/views/RecordView.vue";
import { useAuthStore } from "../../src/stores/auth";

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
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

function record(id: string, overrides: Record<string, unknown> = {}) {
  return {
    available: true,
    mode: "workspace",
    record_id: id,
    record: { record_id: id, text: id, work: id },
    capabilities: { edit: true },
    ...overrides,
  } as never;
}

function mountView() {
  const pinia = createPinia();
  setActivePinia(pinia);
  useAuthStore().user = { id: 1, username: "u", role: "admin", capabilities: [] } as never;
  return mount(RecordView, {
    global: {
      plugins: [pinia, [VueQueryPlugin, { queryClient }]],
      stubs: {
        RecordWorkspaceHeader: true,
        RecordReadingPane: true,
        RecordInspector: true,
        RecordEditSheet: true,
        CorpusRecordSemanticMap: true,
      },
    },
  });
}

const bannerVisible = (wrapper: ReturnType<typeof mountView>) =>
  wrapper.find(".newer-data-banner").exists();

beforeEach(() => {
  vi.resetAllMocks();
  changeSerial = 0;
  route.fullPath = "/record?record=0";
  route.query = { record: "0" };
  mocks.snapshot.mockResolvedValue(record("A"));
  mocks.graph.mockResolvedValue(null);
  mocks.model.mockResolvedValue(null);
  mocks.semantic.mockResolvedValue({ build_id: null });
  mocks.navigate.mockResolvedValue(undefined);
});

afterEach(() => {
  for (const cleanup of cleanups.splice(0).reverse()) cleanup();
  socket = null;
  queryClient.clear();
});

describe("Record page newer-data notices", () => {
  it("raises the banner when a genuine change lands during the outstanding initial read", async () => {
    const read = deferred<ReturnType<typeof record>>();
    mocks.snapshot.mockReturnValueOnce(read.promise);
    startRealtime();
    const wrapper = mountView();
    streamReady();
    corpusChanged();
    read.resolve(record("A"));
    await flushPromises();

    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps a pending notice when another surface updates the record under the reader", async () => {
    startRealtime();
    const wrapper = mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    // A record-updated notification re-derives the view from what is loaded; it
    // is not an authoritative read and must not acknowledge the notice.
    window.dispatchEvent(new CustomEvent("derridai:record-updated"));
    await flushPromises();

    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps a pending notice through workspace navigation", async () => {
    startRealtime();
    mocks.snapshot.mockResolvedValue(record("A", { has_previous: true }));
    const wrapper = mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    // Keyboard navigation reaches the view through a bubbling keydown; the event
    // target is a focused element, as in a browser.
    document.body.dispatchEvent(
      new KeyboardEvent("keydown", { key: "ArrowLeft", altKey: true, bubbles: true }),
    );
    await flushPromises();

    expect(mocks.navigate).toHaveBeenCalledWith(-1);
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("clears the banner after an explicit Load newer fresh read succeeds", async () => {
    startRealtime();
    const wrapper = mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    // The fresh read bypasses the cached store page: it asks for current server data.
    expect(mocks.snapshot).toHaveBeenLastCalledWith({ fresh: true });
    expect(bannerVisible(wrapper)).toBe(false);
    wrapper.unmount();
  });

  it("keeps the banner when the fresh read fell back to a cached record", async () => {
    startRealtime();
    const wrapper = mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();
    expect(bannerVisible(wrapper)).toBe(true);

    // The server no longer has the record: the snapshot carries a cached
    // stand-in (server_fetched false), which is not the current data the
    // reader asked for. The notice stands.
    mocks.snapshot.mockResolvedValueOnce(record("A", { mode: "database", server_fetched: false }));
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    expect(mocks.snapshot).toHaveBeenLastCalledWith({ fresh: true });
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps the banner when the fresh read reports no record at all", async () => {
    startRealtime();
    const wrapper = mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    mocks.snapshot.mockResolvedValueOnce({ available: false, mode: "workspace" } as never);
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();

    // An unavailable snapshot establishes nothing; acknowledging would clear
    // the notice with no current data on screen.
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps the banner and its retry path when the fresh read fails", async () => {
    startRealtime();
    const wrapper = mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    const failing = deferred<ReturnType<typeof record>>();
    mocks.snapshot.mockReturnValueOnce(failing.promise);
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();
    failing.reject(new Error("offline"));
    await flushPromises();

    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });

  it("keeps the banner when a change lands during the fresh read", async () => {
    startRealtime();
    const wrapper = mountView();
    streamReady();
    await flushPromises();
    corpusChanged();
    await flushPromises();

    const read = deferred<ReturnType<typeof record>>();
    mocks.snapshot.mockReturnValueOnce(read.promise);
    await wrapper.get(".newer-data-banner__action").trigger("click");
    await flushPromises();
    corpusChanged();
    read.resolve(record("A"));
    await flushPromises();

    // The fresh read covered the notice that predated the click; the change that
    // landed while it was in flight may postdate the snapshot: the notice stays.
    expect(bannerVisible(wrapper)).toBe(true);
    wrapper.unmount();
  });
});
