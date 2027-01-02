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
import { ref, useId, watch } from "vue";
import { corpusBuilderApi, type RecordResearchClaim } from "../../api/corpus";
import { useI18nStore } from "../../stores/i18n";
import UiStatusBadge from "../ui/UiStatusBadge.vue";
import UiLoadingState from "../ui/UiLoadingState.vue";

// Research claims a reviewer validated that cite this record. A cross-reference for the
// metadata reviewer, not metadata memory: it never suggests or sets a field value, and
// support bound to an earlier revision is shown as stale.
const props = withDefaults(
  defineProps<{
    buildId: string;
    recordId: string;
    /** Injected for Storybook and tests; defaults to the corpus API. */
    load?: (buildId: string, recordId: string) => Promise<{ items: RecordResearchClaim[] }>;
  }>(),
  { load: undefined },
);

const i18n = useI18nStore();
const panelId = useId();
const open = ref(false);
const loading = ref(false);
const error = ref("");
const items = ref<RecordResearchClaim[] | null>(null);

watch(
  () => [props.buildId, props.recordId],
  () => {
    items.value = null;
    error.value = "";
    if (open.value) void fetchClaims();
  },
);

async function fetchClaims() {
  loading.value = true;
  error.value = "";
  try {
    const load = props.load ?? corpusBuilderApi.researchClaims;
    items.value = (await load(props.buildId, props.recordId)).items;
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    loading.value = false;
  }
}

function toggle() {
  open.value = !open.value;
  if (open.value && items.value === null && !loading.value) void fetchClaims();
}

function statusBadge(item: RecordResearchClaim) {
  if (item.binding_status === "current")
    return { label: i18n.t("pdf_corpus.research_claim_current"), tone: "success" as const };
  if (item.binding_status === "stale")
    return { label: i18n.t("pdf_corpus.research_claim_stale"), tone: "warning" as const };
  return { label: i18n.t("pdf_corpus.research_claim_unresolved"), tone: "neutral" as const };
}

// The quotation check is a separate question from locator resolution (cELF
// remediation R25): whether the quoted words match the bound source. A known
// failure is always stated; a match is the only eligible check shown as
// verified; an unchecked quotation stays silent rather than implying a match.
function quotationBadge(item: RecordResearchClaim) {
  if (item.quotation_status === "matched")
    return { label: i18n.t("pdf_corpus.research_claim_quote_matched"), tone: "success" as const };
  if (item.quotation_status === "failed")
    return { label: i18n.t("pdf_corpus.research_claim_quote_failed"), tone: "warning" as const };
  if (item.quotation_status === "indeterminate")
    return {
      label: i18n.t("pdf_corpus.research_claim_quote_indeterminate"),
      tone: "neutral" as const,
    };
  return null;
}

// A revision contradiction renders in the UI's locale from the structured
// facts (W8b deferral): the backend's English prose stays in the payload for
// API consumers, but a fr-CA reviewer must never be shown English. An
// unrecognised kind with a warning present still renders the generic
// statement rather than dropping it.
function revisionWarningText(item: RecordResearchClaim) {
  if (item.revision_warning_kind === "moved")
    return i18n.tf("pdf_corpus.research_claim_revision_moved", {
      pinned: item.record_revision ?? "—",
      current: item.current_record_revision ?? "—",
    });
  if (item.revision_warning_kind === "undeclared")
    return i18n.tf("pdf_corpus.research_claim_revision_undeclared", {
      pinned: item.record_revision ?? "—",
    });
  return i18n.t("pdf_corpus.research_claim_revision_unconfirmed");
}
</script>

<template>
  <section class="record-research-claims">
    <button
      type="button"
      class="btn small record-research-claims-toggle"
      :aria-expanded="open"
      :aria-controls="panelId"
      @click="toggle"
    >
      {{ i18n.t("pdf_corpus.research_claims_toggle") }}
    </button>
    <div v-if="open" :id="panelId" class="record-research-claims-panel">
      <p class="record-research-claims-note">{{ i18n.t("pdf_corpus.research_claims_advisory") }}</p>
      <UiLoadingState v-if="loading" :label="i18n.t('pdf_corpus.research_claims_loading')" />
      <p v-else-if="error" role="alert" class="record-research-claims-error">
        {{ i18n.tf("pdf_corpus.research_claims_error", { detail: error }) }}
      </p>
      <p v-else-if="items && !items.length" role="status">
        {{ i18n.t("pdf_corpus.research_claims_empty") }}
      </p>
      <ul v-else-if="items" class="record-research-claims-list">
        <li v-for="item in items" :key="`${item.claim_id}:${item.record_revision}`">
          <div class="record-research-claims-head">
            <UiStatusBadge :label="statusBadge(item).label" :tone="statusBadge(item).tone" />
            <UiStatusBadge
              v-if="quotationBadge(item)"
              :label="quotationBadge(item)!.label"
              :tone="quotationBadge(item)!.tone"
            />
            <span v-if="item.relation" class="record-research-claims-meta">{{
              item.relation
            }}</span>
          </div>
          <p class="record-research-claims-text">{{ item.claim_text }}</p>
          <p v-if="item.revision_warning" class="record-research-claims-warning">
            {{ revisionWarningText(item) }}
          </p>
          <p class="record-research-claims-meta">
            <span v-if="item.citation.inline">{{ item.citation.inline }} · </span>
            {{
              i18n.tf("pdf_corpus.research_claim_validated", {
                reviewer: item.validated_by || "—",
                revision: item.record_revision ?? "—",
              })
            }}
          </p>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.record-research-claims {
  display: grid;
  gap: 6px;
}
.record-research-claims-toggle {
  justify-self: start;
}
.record-research-claims-panel {
  display: grid;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--soft);
}
.record-research-claims-note,
.record-research-claims-meta {
  margin: 0;
  color: var(--muted);
  font-size: 0.75rem;
}
.record-research-claims-error {
  margin: 0;
  color: var(--tone-danger-fg);
  font-size: 0.8125rem;
}
.record-research-claims-list {
  display: grid;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.record-research-claims-head {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  align-items: center;
}
.record-research-claims-text {
  margin: 0;
  font-size: 0.8125rem;
  overflow-wrap: anywhere;
}
.record-research-claims-warning {
  margin: 0;
  padding: var(--space-1) var(--space-2);
  border: 1px solid var(--tone-warn-border);
  border-radius: var(--radius-card);
  background: var(--tone-warn-bg);
  color: var(--tone-warn-fg);
  font-size: 0.75rem;
  overflow-wrap: anywhere;
}
</style>
