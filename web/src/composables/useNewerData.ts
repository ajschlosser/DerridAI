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

// Reader pages (Search, Record, Compare) must not have content replaced under a reader. This
// composable follows a data resource through the shared realtime bridge and only reports that
// something newer exists; the page decides when to reload (docs/REALTIME.md).
//
// The bridge distinguishes the reasons a resource can be stale: a committed `resource.changed`
// notice and a resync after a genuine gap both mean "newer data may exist" and count. The
// bootstrap resync of a fresh session does not — it fires on every page load whether or not
// anything changed, and counting it showed a "newer data" banner on every fresh load of an
// empty workspace, which reads as broken state rather than "wait for the build". The observer
// below fetches nothing over HTTP, and the fallback poll or a window refocus never invalidates
// the query, so neither can raise a false notice.
//
// Acknowledgment is request-scoped: a read acknowledges only the notices that arrived before
// it started. A notice landing while a read is in flight may describe a change the returned
// snapshot does not contain (the server captured it before the change committed), so it stays
// pending for the reader instead of being silently folded into the read.
import { computed, onBeforeUnmount, ref } from "vue";
import { onDataSignal } from "../realtime/dataBridge";
import { useDataQuery } from "../realtime/dataQuery";
import type { DataResource } from "../realtime/resourceKeys";

export function useNewerData(resource: DataResource = "corpus_records") {
  // A mounted observer is what makes the bridge subscribe to this resource's topic.
  useDataQuery(resource, async () => null);
  const changes = ref(0);
  const unsubscribe = onDataSignal((signal) => {
    if (signal.resource !== resource) return;
    changes.value += 1;
  });
  onBeforeUnmount(unsubscribe);

  // Identity of the newest authoritative read, and how many notices it covered when it began.
  let readSerial = 0;
  let coveredAtStart = 0;

  return {
    hasNewer: computed(() => changes.value > 0),
    /**
     * Begin an authoritative read of current server state. Call it before the request goes
     * out; the returned token identifies this read when it lands.
     */
    beginRead(): number {
      readSerial += 1;
      coveredAtStart = changes.value;
      return readSerial;
    },
    /**
     * A successful authoritative read landed: clear the notices that predate the read.
     * Notices that arrived while it was in flight may describe changes the snapshot does not
     * contain, so they stay. A failed or superseded read must not call this: only the newest
     * token acknowledges.
     */
    acknowledgeRead(token: number): void {
      if (token !== readSerial) return;
      const covered = Math.min(coveredAtStart, changes.value);
      changes.value -= covered;
      coveredAtStart = 0;
    },
  };
}
