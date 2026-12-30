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
import UiButton from "../ui/UiButton.vue";
import { computed } from "vue";
import { useI18nStore } from "../../stores/i18n";
import type { CorpusBuild } from "../../api/pdfCorpus";

const props = defineProps<{ build: CorpusBuild; busy?: boolean }>();
const emit = defineEmits<{ retry: []; review: [recordId: string] }>();
const i18n = useI18nStore();
const summary = computed(() => props.build.metadata_issue_summary || {});
const issues = computed(() => summary.value.issues || []);
const retryable = computed(() => issues.value.filter((issue) => issue.retryable));
const human = computed(() => issues.value.filter((issue) => !issue.retryable));
const model = computed(() => String(props.build.model || "—"));
const provider = computed(() =>
  String(
    (props.build.request as Record<string, unknown> | undefined)?.provider_profile_id ||
      props.build.provider ||
      "—",
  ),
);
const operation = computed(() => props.build.metadata_operation || {});
const operationRunning = computed(() =>
  ["queued", "running"].includes(String(operation.value.state || "")),
);
const progress = computed(() => {
  const total = Math.max(1, Number(operation.value.fields_total || 0));
  return Math.max(
    0,
    Math.min(100, Math.round((Number(operation.value.fields_resolved || 0) / total) * 100)),
  );
});
const firstHumanRecord = computed(() =>
  String(human.value.find((issue) => issue.record_id)?.record_id || ""),
);
const totalIssues = computed(() => Number(summary.value.fields_unresolved ?? issues.value.length));
function reasonLabel(code?: string) {
  return i18n.t(
    `pdf_corpus.metadata_reason.${code || "unresolved"}`,
    String(code || "unresolved").replace(/_/g, " "),
  );
}
</script>

<template>
  <section
    v-if="totalIssues > 0"
    class="metadata-issues"
    aria-labelledby="metadata-resolution-title"
  >
    <header class="resolution-head">
      <div>
        <span class="eyebrow">{{ i18n.t("pdf_corpus.metadata_resolution") }}</span>
        <h3 id="metadata-resolution-title">{{ i18n.t("pdf_corpus.metadata_needs_attention") }}</h3>
        <p>
          {{
            i18n.tf("pdf_corpus.metadata_resolution_intro", {
              records: Number(summary.records_incomplete || 0),
              fields: Number(summary.fields_unresolved || 0),
            })
          }}
        </p>
      </div>
      <div class="resolution-count" aria-label="Metadata issue count">
        <strong>{{ summary.fields_unresolved || 0 }}</strong
        ><span>{{ i18n.t("pdf_corpus.fields_to_resolve") }}</span>
      </div>
    </header>

    <section
      v-if="operationRunning || operation.state === 'completed' || operation.state === 'failed'"
      class="operation"
      :data-state="operation.state"
      role="status"
      aria-live="polite"
    >
      <div class="operation-copy">
        <b>{{
          operationRunning
            ? i18n.t("pdf_corpus.metadata_retry_running")
            : operation.state === "completed"
              ? i18n.t("pdf_corpus.metadata_retry_complete")
              : i18n.t("pdf_corpus.metadata_retry_failed")
        }}</b>
        <span v-if="operationRunning">{{
          i18n.tf("pdf_corpus.metadata_retry_progress", {
            processed: Number(operation.records_processed || 0),
            total: Number(operation.records_total || 0),
            resolved: Number(operation.fields_resolved || 0),
          })
        }}</span>
        <span v-else-if="operation.state === 'completed'">{{
          i18n.tf("pdf_corpus.metadata_retry_result", {
            resolved: Number(operation.fields_resolved || 0),
            remaining: Number(operation.fields_remaining || 0),
          })
        }}</span>
        <span v-else>{{ operation.error || i18n.t("pdf_corpus.metadata_retry_failed_help") }}</span>
      </div>
      <progress v-if="operationRunning" :value="progress" max="100">{{ progress }}%</progress>
    </section>

    <div class="resolution-paths">
      <article class="resolution-path" :data-empty="retryable.length === 0">
        <span class="path-kicker">{{ i18n.t("pdf_corpus.automatic_resolution") }}</span>
        <h4>
          {{
            i18n.tf("pdf_corpus.retryable_metadata_fields", {
              count: Number(summary.auto_retry_fields ?? retryable.length),
            })
          }}
        </h4>
        <p>{{ i18n.t("pdf_corpus.retryable_metadata_help") }}</p>
        <div class="execution">
          <span
            >{{ i18n.t("pdf_corpus.provider_profile") }} <code>{{ provider }}</code></span
          ><span
            >{{ i18n.t("pdf_corpus.model") }} <code>{{ model }}</code></span
          >
        </div>
        <UiButton
          variant="primary"
          v-if="Number(summary.auto_retry_fields ?? retryable.length) > 0"
          :disabled="busy || operationRunning"
          @click="emit('retry')"
        >
          {{
            operationRunning
              ? i18n.t("pdf_corpus.retrying_metadata")
              : i18n.tf("pdf_corpus.retry_fields_with_model", {
                  count: Number(summary.auto_retry_fields ?? retryable.length),
                  model,
                })
          }}
        </UiButton>
        <span v-else class="path-done">{{ i18n.t("pdf_corpus.no_automatic_metadata_work") }}</span>
      </article>

      <article class="resolution-path" :data-empty="human.length === 0">
        <span class="path-kicker">{{ i18n.t("pdf_corpus.human_resolution") }}</span>
        <h4>
          {{
            i18n.tf("pdf_corpus.human_metadata_fields", {
              count: Number(summary.human_review_fields ?? human.length),
            })
          }}
        </h4>
        <p>{{ i18n.t("pdf_corpus.human_metadata_help") }}</p>
        <UiButton
          v-if="firstHumanRecord"
          :disabled="busy"
          @click="emit('review', firstHumanRecord)"
        >
          {{ i18n.t("pdf_corpus.review_ambiguous_metadata") }}
        </UiButton>
        <span v-else class="path-done">{{ i18n.t("pdf_corpus.no_human_metadata_work") }}</span>
      </article>
    </div>

    <details v-if="issues.length" class="issue-details">
      <summary>
        {{ i18n.tf("pdf_corpus.view_metadata_issue_details", { count: issues.length }) }}
      </summary>
      <div class="issue-table" role="table" :aria-label="i18n.t('pdf_corpus.metadata_issue_table')">
        <div class="issue-row issue-header" role="row">
          <span role="columnheader">{{ i18n.t("pdf_corpus.record") }}</span
          ><span role="columnheader">{{ i18n.t("pdf_corpus.field") }}</span
          ><span role="columnheader">{{ i18n.t("pdf_corpus.reason") }}</span
          ><span role="columnheader">{{ i18n.t("pdf_corpus.next_step") }}</span>
        </div>
        <button
          v-for="issue in issues"
          :key="`${issue.record_id}-${issue.field}`"
          type="button"
          class="issue-row"
          role="row"
          @click="issue.record_id && emit('review', String(issue.record_id))"
        >
          <span role="cell"
            ><b>{{ issue.record_id }}</b
            ><small
              >{{ i18n.t("pdf_corpus.pages") }} {{ issue.page_start ?? "—" }}–{{
                issue.page_end ?? "—"
              }}</small
            ></span
          >
          <span role="cell">{{
            i18n.t(`record.${issue.field}`, String(issue.field || "").replace(/_/g, " "))
          }}</span>
          <span role="cell"
            >{{ reasonLabel(issue.issue_type)
            }}<small v-if="issue.reason">{{ issue.reason }}</small></span
          >
          <span role="cell">{{
            issue.retryable
              ? i18n.t("pdf_corpus.retry_automatically")
              : i18n.t("pdf_corpus.review_manually")
          }}</span>
        </button>
      </div>
    </details>
  </section>
</template>

<style scoped>
.metadata-issues {
  display: grid;
  gap: 14px;
  padding: 16px;
  border: 1px solid var(--tone-warn-edge);
  border-radius: 12px;
  background: var(--tone-warn-bg);
}
.resolution-head {
  display: flex;
  justify-content: space-between;
  gap: 20px;
  align-items: flex-start;
}
.resolution-head h3 {
  margin: 2px 0 5px;
  font-size: 1rem;
}
.resolution-head p {
  margin: 0;
  max-width: 76ch;
  font-size: 0.8125rem;
  line-height: 1.5;
  color: var(--tone-warn-fg);
}
.eyebrow,
.path-kicker {
  font-size: 0.8125rem;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--tone-warn-fg);
  font-weight: 800;
}
.resolution-count {
  display: grid;
  text-align: end;
  min-width: 90px;
}
.resolution-count strong {
  font-size: 1.5rem;
  line-height: 1;
}
.resolution-count span {
  font-size: 0.8125rem;
  color: var(--text-secondary);
}
.operation {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(160px, 0.45fr);
  gap: 14px;
  align-items: center;
  padding: 11px 12px;
  border-radius: 9px;
  background: var(--surface-card);
  border: 1px solid var(--border-subtle);
}
.operation[data-state="failed"] {
  border-color: var(--tone-danger-border);
  background: var(--tone-danger-bg);
}
.operation-copy {
  display: grid;
  gap: 3px;
}
.operation-copy b {
  font-size: 0.8125rem;
}
.operation-copy span {
  font-size: 0.8125rem;
  color: var(--text-secondary);
  line-height: 1.45;
}
.operation progress {
  width: 100%;
  height: 8px;
}
.resolution-paths {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.resolution-path {
  display: grid;
  align-content: start;
  gap: 8px;
  padding: 13px;
  border: 1px solid color-mix(in srgb, var(--tone-warn-fg) 24%, transparent);
  border-radius: 10px;
  background: color-mix(in srgb, var(--surface-card) 58%, transparent);
}
.resolution-path[data-empty="true"] {
  opacity: 0.78;
}
.resolution-path h4 {
  margin: 0;
  font-size: 0.8125rem;
}
.resolution-path p {
  margin: 0;
  font-size: 0.8125rem;
  line-height: 1.5;
  color: var(--text-secondary);
}
.execution {
  display: flex;
  gap: 13px;
  flex-wrap: wrap;
  font-size: 0.8125rem;
  color: var(--text-secondary);
}
.execution code {
  color: var(--text-primary);
}
.resolution-path :deep(.btn),
.resolution-path :deep(.ui-button) {
  justify-self: start;
}
.path-done {
  font-size: 0.8125rem;
  color: var(--text-secondary);
}
.issue-details {
  font-size: 0.8125rem;
}
.issue-details summary {
  cursor: pointer;
  font-weight: 800;
}
.issue-table {
  display: grid;
  margin-top: 8px;
  border: 1px solid var(--border-subtle);
  border-radius: 9px;
  overflow: hidden;
}
.issue-row {
  display: grid;
  grid-template-columns: minmax(130px, 0.8fr) minmax(120px, 0.7fr) minmax(220px, 1.5fr) minmax(
      130px,
      0.7fr
    );
  gap: 10px;
  align-items: start;
  padding: 8px 10px;
  border: 0;
  border-bottom: 1px solid var(--border-subtle);
  background: var(--surface-card);
  color: inherit;
  text-align: start;
  font: inherit;
}
.issue-row:not(.issue-header) {
  cursor: pointer;
}
.issue-row:not(.issue-header):hover {
  background: var(--surface-subtle);
}
.issue-row:last-child {
  border-bottom: 0;
}
.issue-header {
  font-weight: 800;
  background: var(--surface-subtle);
}
.issue-row span {
  display: grid;
  gap: 2px;
}
.issue-row small {
  font-size: 0.8125rem;
  color: var(--text-secondary);
  line-height: 1.35;
}
@media (max-width: 800px) {
  .resolution-head {
    display: grid;
  }
  .resolution-count {
    text-align: start;
  }
  .resolution-paths {
    grid-template-columns: 1fr;
  }
  .operation {
    grid-template-columns: 1fr;
  }
  .issue-row {
    grid-template-columns: 1fr 1fr;
  }
  .issue-header {
    display: none;
  }
}
</style>
