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

// The one bridge between the realtime socket and the server-state cache (TanStack Query).
// The socket says *that* data changed; the cache refetches it over REST/GraphQL. Pages never
// subscribe or poll themselves: they call useDataQuery, and this module follows exactly the
// resources that currently have a mounted observer.
import type { QueryClient } from "@tanstack/vue-query";
import type { RealtimeClient } from "./client";
import { dataTopic, isDataResource, type DataResource } from "./resourceKeys";

/** Why the bridge considers a resource stale. */
export type DataSignalCause =
  /** A committed change was announced for this resource. */
  | "changed"
  /** Continuity broke (overflow, restart): a change may have been missed. */
  | "gap";

export interface DataSignal {
  resource: DataResource;
  cause: DataSignalCause;
}

// Reader pages (useNewerData) need to know *why* the bridge invalidated, not just that it did:
// a committed change and a gap resync both mean "newer data may exist", while the bootstrap
// resync of a fresh session fires on every page load whether or not anything changed and must
// not raise a notice. The bus is in-process; it is not a second subscription system.
const signalHandlers = new Set<(signal: DataSignal) => void>();

export function onDataSignal(handler: (signal: DataSignal) => void): () => void {
  signalHandlers.add(handler);
  return () => signalHandlers.delete(handler);
}

function emitSignal(signal: DataSignal) {
  for (const handler of [...signalHandlers]) handler(signal);
}

export function startDataBridge(client: RealtimeClient, queryClient: QueryClient): () => void {
  const cache = queryClient.getQueryCache();
  const subscriptions = new Map<DataResource, () => void>();

  function observed(): Set<DataResource> {
    const resources = new Set<DataResource>();
    for (const query of cache.findAll({ queryKey: ["data"] })) {
      const resource = query.queryKey[1];
      if (isDataResource(resource) && query.getObserversCount() > 0) resources.add(resource);
    }
    return resources;
  }

  function reconcile() {
    const wanted = observed();
    for (const resource of wanted) {
      if (subscriptions.has(resource)) continue;
      subscriptions.set(
        resource,
        client.subscribe(dataTopic(resource), (event) => {
          if (event.type !== "resource.changed") return;
          void queryClient.invalidateQueries({ queryKey: ["data", resource] });
          emitSignal({ resource, cause: "changed" });
        }),
      );
    }
    for (const [resource, unsubscribe] of subscriptions) {
      if (wanted.has(resource)) continue;
      unsubscribe();
      subscriptions.delete(resource);
    }
  }

  const stopCache = cache.subscribe((event) => {
    if (event.type === "observerAdded" || event.type === "observerRemoved") reconcile();
  });
  // A gap in the stream (reconnect, overflow) means any cached resource may be stale.
  const stopResync = client.onResync((reason) => {
    void queryClient.invalidateQueries({ queryKey: ["data"] });
    // Only a resync that follows a genuine gap signals readers. "connected" is the
    // bootstrap resync of a fresh session — it fires on every page load whether or not
    // anything changed — and "recovered" ends fallback polling on the resume path,
    // where missed events were already replayed or answered by a resync_required
    // frame. Both still invalidate the cache above; neither may raise a newer-data
    // notice. A recovery that cannot replay (the client never saw an event, so the
    // fresh-session branch subscribes without a resume position) arrives as
    // "recovered_no_replay" and signals like any other gap.
    if (reason === "connected" || reason === "recovered") return;
    for (const resource of observed()) emitSignal({ resource, cause: "gap" });
  });
  // Logout, expiry and account switches stop the client; never carry one user's data to the next.
  const stopStatus = client.onStatus((status) => {
    if (status === "idle") queryClient.clear();
  });

  reconcile();
  return () => {
    stopCache();
    stopResync();
    stopStatus();
    for (const unsubscribe of subscriptions.values()) unsubscribe();
    subscriptions.clear();
  };
}
