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

// These tests drive the real realtime client (over a fake socket), the real data bridge and
// the real composable on the app's shared query client, so a notice that reaches a reader is
// proven to have come through the same path a server frame takes in the browser.
import { afterEach, describe, expect, it } from "vitest";
import { defineComponent, h, nextTick } from "vue";
import { mount, flushPromises } from "@vue/test-utils";
import { VueQueryPlugin } from "@tanstack/vue-query";
import { queryClient } from "../../src/realtime/dataQuery";
import { useNewerData } from "../../src/composables/useNewerData";
import { RealtimeClient, type SocketLike } from "../../src/realtime/client";
import { startDataBridge } from "../../src/realtime/dataBridge";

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

const cleanups: Array<() => void> = [];

/** Start a fake realtime client with the real bridge on the shared query client. */
function setupBridge() {
  const socket = new FakeSocket();
  const client = new RealtimeClient({ createSocket: () => socket });
  client.start();
  socket.push({
    type: "connection.ready",
    payload: {
      protocol_version: 1,
      connection_id: "c",
      last_event_id: 0,
      heartbeat_seconds: 20,
      idle_timeout_seconds: 60,
    },
  });
  const stop = startDataBridge(client, queryClient);
  cleanups.push(() => {
    stop();
    client.stop();
  });
  return socket;
}

function changed(resource: string, id: number) {
  return {
    type: "resource.changed",
    event_id: id,
    resource_type: "data",
    resource_id: resource,
    revision: id,
    timestamp: "2026-12-30T00:00:00Z",
    payload: { resource },
  };
}

function readyFrame() {
  return {
    type: "connection.ready",
    payload: {
      protocol_version: 1,
      connection_id: "c",
      last_event_id: 0,
      heartbeat_seconds: 20,
      idle_timeout_seconds: 60,
    },
  };
}

let exposed: ReturnType<typeof useNewerData>;
const Probe = defineComponent({
  setup() {
    exposed = useNewerData();
    return () => h("div");
  },
});
const mounted = () => mount(Probe, { global: { plugins: [[VueQueryPlugin, { queryClient }]] } });

afterEach(() => {
  for (const cleanup of cleanups.splice(0).reverse()) cleanup();
  queryClient.clear();
});

describe("useNewerData", () => {
  it("counts a genuine change notice for the followed resource", async () => {
    const socket = setupBridge();
    const wrapper = mounted();
    await flushPromises();
    expect(exposed.hasNewer.value).toBe(false);

    socket.push(changed("corpus_records", 1));
    await nextTick();
    expect(exposed.hasNewer.value).toBe(true);
    wrapper.unmount();
  });

  it("keeps other resources' notices out", async () => {
    const socket = setupBridge();
    const wrapper = mounted();
    await flushPromises();

    socket.push(changed("users", 1));
    await nextTick();
    expect(exposed.hasNewer.value).toBe(false);

    socket.push(changed("corpus_records", 2));
    await nextTick();
    expect(exposed.hasNewer.value).toBe(true);
    wrapper.unmount();
  });

  it("does not treat a refetch, focus or fallback poll as a change", async () => {
    setupBridge();
    const wrapper = mounted();
    await flushPromises();

    await queryClient.refetchQueries({ queryKey: ["data", "corpus_records"] });
    await nextTick();
    expect(exposed.hasNewer.value).toBe(false);
    wrapper.unmount();
  });

  it("never counts the bootstrap resync of a fresh session", async () => {
    // The bridge invalidates every resource when the stream (re)connects. On a fresh
    // session that invalidation fires on every page load whether or not anything
    // changed, so counting it showed a "newer data" banner on every fresh load of
    // an empty workspace. The signal must not reach the reader.
    const socket = setupBridge();
    const wrapper = mounted();
    await flushPromises();

    socket.push(readyFrame());
    await nextTick();
    expect(exposed.hasNewer.value).toBe(false);
    wrapper.unmount();
  });

  it("counts a resync after a genuine gap, which may hide missed changes", async () => {
    const socket = setupBridge();
    const wrapper = mounted();
    await flushPromises();

    socket.push({
      type: "connection.resync_required",
      payload: { reason: "backpressure", last_event_id: 0 },
    });
    await nextTick();
    expect(exposed.hasNewer.value).toBe(true);
    wrapper.unmount();
  });

  it("a read acknowledges only the notices that arrived before it started", async () => {
    const socket = setupBridge();
    const wrapper = mounted();
    await flushPromises();

    socket.push(changed("corpus_records", 1));
    await nextTick();
    expect(exposed.hasNewer.value).toBe(true);

    // The read starts: the notice predates the request, so the read covers it.
    const token = exposed.beginRead();
    // A second notice lands while the read is in flight: the snapshot the server
    // captured may predate this change, so the read must not acknowledge it.
    socket.push(changed("corpus_records", 2));
    await nextTick();

    exposed.acknowledgeRead(token);
    expect(exposed.hasNewer.value).toBe(true);

    // A second acknowledge with the same token is a no-op, not a second subtraction.
    exposed.acknowledgeRead(token);
    expect(exposed.hasNewer.value).toBe(true);

    // The next read covers what is still pending and lands cleanly.
    const token2 = exposed.beginRead();
    exposed.acknowledgeRead(token2);
    expect(exposed.hasNewer.value).toBe(false);
    wrapper.unmount();
  });

  it("a superseded read cannot acknowledge on behalf of the newest one", async () => {
    const socket = setupBridge();
    const wrapper = mounted();
    await flushPromises();

    socket.push(changed("corpus_records", 1));
    await nextTick();
    const superseded = exposed.beginRead();
    socket.push(changed("corpus_records", 2));
    await nextTick();
    const newest = exposed.beginRead();

    // The older read lands first: it must not clear notices, including the ones
    // the newest read started out covering.
    exposed.acknowledgeRead(superseded);
    expect(exposed.hasNewer.value).toBe(true);

    exposed.acknowledgeRead(newest);
    expect(exposed.hasNewer.value).toBe(false);
    wrapper.unmount();
  });

  it("stops counting once the observer unmounts", async () => {
    const socket = setupBridge();
    const first = mounted();
    await flushPromises();
    first.unmount();

    // No observer is mounted, so the bridge no longer follows the topic and the
    // frame reaches nothing.
    socket.push(changed("corpus_records", 1));
    await nextTick();

    const second = mounted();
    await flushPromises();
    expect(exposed.hasNewer.value).toBe(false);
    second.unmount();
  });
});
