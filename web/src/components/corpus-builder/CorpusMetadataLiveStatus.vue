<!--
This file is part of DerridAI, a cELF-compliant research workspace
Copyright © 2026  Aaron John Schlosser, PhD

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
-->

<script setup lang="ts">
import { computed } from "vue";
import { useI18nStore } from "../../stores/i18n";
import type { CorpusBuild } from "../../api/pdfCorpus";

const props = defineProps<{ build: CorpusBuild; disabled?: boolean }>();
const emit = defineEmits<{ settle: []; cancel: [] }>();
const i18n = useI18nStore();
import { metadataTaskProgress } from "../../domain/corpusBuildPresentation";
const progress = computed(() => metadataTaskProgress(props.build));
const total = computed(() => progress.value.total);
const complete = computed(() => progress.value.complete ?? "—");
const failed = computed(() => progress.value.failed ?? "—");
const skipped = computed(() => progress.value.skipped ?? "—");
const running = computed(() => progress.value.running ?? "—");
const queued = computed(() => progress.value.queued ?? "—");
const active = computed(() =>
  Array.isArray(props.build.metadata_active_tasks) ? props.build.metadata_active_tasks : [],
);
const providerCapacity = computed(() => props.build.provider_capacity || null);
const concurrencyLabel = computed(() => {
  const capacity = providerCapacity.value;
  if (capacity && Number(capacity.limit || 0) > 0) {
    return `${Number(capacity.active || 0)}/${Number(capacity.limit || 0)}`;
  }
  return String(props.build.metadata_concurrency || 1);
});
const activeRecords = computed(() => {
  const grouped = new Map<
    string,
    { record_id: string; tasks: string[]; started_at?: string | null }
  >();
  for (const item of active.value) {
    const recordId = String(item.record_id || "").trim();
    if (!recordId) continue;
    const task = String(item.task || "").trim();
    const current = grouped.get(recordId);
    if (current) {
      if (task && !current.tasks.includes(task)) current.tasks.push(task);
      if (!current.started_at && item.started_at) current.started_at = item.started_at;
    } else {
      grouped.set(recordId, {
        record_id: recordId,
        tasks: task ? [task] : [],
        started_at: item.started_at,
      });
    }
  }
  return [...grouped.values()];
});
const hiddenActiveRecordCount = computed(() => Math.max(0, activeRecords.value.length - 8));
const settled = computed(() => progress.value.settled ?? 0);
const lastProgress = computed(() =>
  props.build.metadata_last_progress_at
    ? new Date(props.build.metadata_last_progress_at).toLocaleTimeString(i18n.locale, {
        timeZone: i18n.timeZone,
      })
    : i18n.t("pdf_corpus.not_yet"),
);
function elapsedSince(value?: string | null): number {
  if (!value) return 0;
  const ms = Date.now() - new Date(value).getTime();
  return Number.isFinite(ms) && ms > 0 ? ms : 0;
}
function formatDuration(ms: number): string {
  const totalSeconds = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return minutes ? `${minutes}m ${String(seconds).padStart(2, "0")}s` : `${seconds}s`;
}
const elapsed = computed(() => formatDuration(elapsedSince(props.build.metadata_started_at)));
const eta = computed(() => {
  const elapsedMs = elapsedSince(props.build.metadata_started_at);
  if (
    !progress.value.determinate ||
    total.value === null ||
    !elapsedMs ||
    settled.value <= 0 ||
    settled.value >= total.value
  )
    return "";
  const remaining = Math.max(0, total.value - settled.value);
  return formatDuration((elapsedMs / settled.value) * remaining);
});
function activeElapsed(startedAt?: string | null) {
  return startedAt ? formatDuration(elapsedSince(startedAt)) : "";
}
const stalled = computed(() => {
  if (!props.build.metadata_last_progress_at || String(props.build.stage) !== "enriching")
    return false;
  const configured = (props.build.request?.stage_timeouts || {}) as Record<string, unknown>;
  const metadataDeadlines = ["discourse", "quotation", "indexing"]
    .map((key) => Number(configured[key] || 240))
    .filter(Number.isFinite);
  const thresholdSeconds = Math.max(90, Math.min(600, Math.max(...metadataDeadlines, 240) + 30));
  const ms = Date.now() - new Date(props.build.metadata_last_progress_at).getTime();
  return Number.isFinite(ms) && ms > thresholdSeconds * 1000 && (progress.value.running ?? 0) > 0;
});
function taskLabel(task: string) {
  return i18n.t(`pdf_corpus.metadata_task.${task}`, task);
}
</script>

<template>
  <section
    class="metadata-live-status"
    :data-stalled="stalled ? 'true' : 'false'"
    role="status"
    aria-live="polite"
    aria-atomic="false"
  >
    <div class="status-main">
      <div class="status-title-row">
        <div>
          <span class="eyebrow">{{ i18n.t("pdf_corpus.metadata_enrichment") }}</span>
          <h2>
            {{
              stalled
                ? i18n.t("pdf_corpus.metadata_stalled_title")
                : i18n.t("pdf_corpus.metadata_live_title")
            }}
          </h2>
        </div>
        <strong class="status-count"
          >{{
            progress.determinate
              ? i18n.tf("pdf_corpus.metadata_settled_count", { settled, total: total ?? 0 })
              : i18n.t(
                  progress.inconsistent
                    ? "pdf_corpus.metadata_counts_updating"
                    : "pdf_corpus.metadata_counts_unavailable",
                )
          }}
          <small>{{ i18n.t("pdf_corpus.metadata_tasks_unit") }}</small></strong
        >
      </div>
      <p>
        {{
          i18n.tf("pdf_corpus.metadata_task_outcomes", {
            complete,
            running,
            queued,
            failed,
            skipped,
          })
        }}
      </p>
      <details>
        <summary>{{ i18n.t("pdf_corpus.metadata_activity_details") }}</summary>
        <p class="status-secondary">
          {{ i18n.t("pdf_corpus.elapsed") }}: {{ elapsed
          }}<template v-if="eta"> · {{ i18n.t("pdf_corpus.eta") }}: ~{{ eta }}</template> ·
          {{ i18n.t("pdf_corpus.last_progress") }}: {{ lastProgress }} ·
          {{ i18n.t("pdf_corpus.concurrency") }}: {{ concurrencyLabel }}
        </p>
      </details>
      <div
        class="progress-track"
        :aria-label="i18n.t('pdf_corpus.metadata_task_progress')"
        :aria-valuenow="progress.determinate ? settled : undefined"
        :aria-valuemin="progress.determinate ? 0 : undefined"
        :aria-valuemax="progress.determinate ? (total ?? undefined) : undefined"
        role="progressbar"
      >
        <span
          :style="{ width: `${progress.fraction === null ? 0 : progress.fraction * 100}%` }"
        ></span>
      </div>
    </div>

    <div
      v-if="active.length"
      class="active-tasks"
      :aria-label="i18n.t('pdf_corpus.active_metadata_tasks')"
    >
      <b>{{ i18n.t("pdf_corpus.active_now") }}</b>
      <ul>
        <li v-for="item in activeRecords.slice(0, 8)" :key="item.record_id">
          <span>{{ item.record_id }}</span>
          <strong>
            {{
              item.tasks.length
                ? item.tasks.map((task) => taskLabel(task)).join(" · ")
                : i18n.t("pdf_corpus.metadata_enrichment")
            }}
            <small v-if="activeElapsed(item.started_at)">
              · {{ activeElapsed(item.started_at) }}
            </small>
          </strong>
        </li>
      </ul>
      <small v-if="hiddenActiveRecordCount" class="active-overflow">
        +{{ hiddenActiveRecordCount }}
        {{ i18n.t("pdf_corpus.active_records_more", "more active Records") }}
      </small>
    </div>

    <div class="status-actions">
      <button
        type="button"
        class="btn"
        :disabled="disabled || Boolean(build.metadata_settle_requested)"
        @click="emit('settle')"
      >
        {{
          build.metadata_settle_requested
            ? i18n.t("pdf_corpus.settle_requested")
            : i18n.t("pdf_corpus.continue_unresolved")
        }}
      </button>
      <button type="button" class="btn" :disabled="disabled" @click="emit('cancel')">
        {{ i18n.t("pdf_corpus.cancel_build") }}
      </button>
    </div>
  </section>
</template>

<style scoped>
.metadata-live-status {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(240px, 0.55fr) auto;
  gap: 18px;
  align-items: center;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--card);
}
.metadata-live-status[data-stalled="true"] {
  border-color: var(--tone-warn-border);
  background: var(--tone-warn-bg);
}
.status-main {
  display: grid;
  gap: 7px;
  min-width: 0;
}
.status-title-row {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: flex-start;
}
.eyebrow {
  font-size: 0.8125rem;
  line-height: 1.35;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
  font-weight: 800;
}
.status-title-row h2 {
  margin: 2px 0 0;
  font-size: 1.0625rem;
  line-height: 1.3;
}
.status-count {
  font-size: 1.125rem;
  white-space: nowrap;
}
.status-main p {
  margin: 0;
  font-size: 0.8125rem;
  line-height: 1.45;
}
.status-secondary {
  color: var(--muted);
}

.progress-track {
  height: 8px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--soft);
}
.progress-track span {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.2s ease;
}
.active-tasks {
  display: grid;
  gap: 7px;
  min-width: 0;
}
.active-tasks > b {
  font-size: 0.8125rem;
}
.active-tasks ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
}
.active-tasks li {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 0.8125rem;
  line-height: 1.4;
}
.active-tasks li span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
}
.active-tasks li strong {
  white-space: nowrap;
}
.active-tasks li small,
.active-overflow {
  font-size: 0.8125rem;
  color: var(--muted);
  font-weight: 600;
}
.active-overflow {
  display: block;
}
.status-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.btn {
  min-height: 40px;
  font-size: 0.8125rem;
}
.btn:focus-visible {
  outline: 3px solid var(--accent);
  outline-offset: 2px;
}
@media (max-width: 1050px) {
  .metadata-live-status {
    grid-template-columns: 1fr 1fr;
  }
  .status-actions {
    grid-column: 1/-1;
    justify-content: flex-start;
  }
}
@media (max-width: 700px) {
  .metadata-live-status {
    grid-template-columns: 1fr;
  }
  .status-actions {
    grid-column: auto;
  }
}
@media (prefers-reduced-motion: reduce) {
  .progress-track span {
    transition: none;
  }
}
</style>
