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
import { computed, ref, watch } from "vue";
import { currentFieldAssertions } from "../../domain/fieldAssertions";
import { evidenceCitationCounts } from "../../features/research/researchCitationCounts";
import {
  TRANSLATION_STATUS_BADGE_KEYS,
  TRANSLATION_STATUS_TEXT_KEYS,
  translationDisclosure,
  translationDisclosureVisible,
  translationReferenceLines,
  type TranslationDisclosure,
} from "../../domain/translationDisclosure";
import { useI18nStore } from "../../stores/i18n";
import type {
  ResearchEvidenceSelection,
  ResearchFieldAssertionSummary,
  ResearchResultEvidence,
} from "../../types/research";

const props = withDefaults(
  defineProps<{
    selectedEvidence?: ResearchEvidenceSelection[];
    resultEvidence?: ResearchResultEvidence[];
    answer?: string;
    activeIndex?: number;
    canRemove?: boolean;
    researcher?: boolean;
    panelId?: string;
    contextLabel?: string;
  }>(),
  {
    selectedEvidence: () => [],
    resultEvidence: () => [],
    answer: "",
    activeIndex: 0,
    canRemove: false,
    researcher: false,
    panelId: "researchEvidencePanel",
    contextLabel: "",
  },
);
const emit = defineEmits<{
  select: [index: number];
  preview: [index: number | null];
  remove: [key: string];
  clear: [];
  openRecord: [index: number];
  openRelationships: [index: number, mode: "trace" | "model"];
}>();
const linkable = computed(() =>
  Boolean(active.value && String(record.value.record_id || "").trim()),
);
const i18n = useI18nStore();
const showingResult = computed(() => props.resultEvidence.length > 0);
const active = computed(() =>
  showingResult.value
    ? props.resultEvidence[
        Math.max(0, Math.min(props.activeIndex, props.resultEvidence.length - 1))
      ]
    : null,
);
const record = computed(() => active.value?.record || {});
// The documentary translation disclosure (Q27/D20) rides the evidence Record
// itself: the envelope carries the full Record, and the client-side mirror of
// the backend contract resolves the same states the evidence prompt carries.
// The disclosure sits beside the source-identity lines, never gateable by the
// evidence context rows below.
const activeDisclosure = computed(() => translationDisclosure(record.value));
const activeDisclosureVisible = computed(() =>
  translationDisclosureVisible(activeDisclosure.value),
);
const activeTranslationReferences = computed(() =>
  translationReferenceLines(activeDisclosure.value),
);

// A pinned selection carries the Record's current assertions and their
// projection; the projection is the Record view the mirror resolves. The pin
// never carries a declaration the Record did not make, so nothing is invented.
function selectedDisclosure(item: ResearchEvidenceSelection): TranslationDisclosure {
  return translationDisclosure({ ...(item.metadata || {}) });
}

// One view of a pinned selection's disclosure, pre-resolved so the template
// never indexes a vocabulary by a possibly-null status.
function selectedDisclosureView(item: ResearchEvidenceSelection) {
  const disclosure = selectedDisclosure(item);
  const visible = translationDisclosureVisible(disclosure);
  return {
    visible,
    badgeLabel: !visible
      ? ""
      : disclosure.status
        ? i18n.t(TRANSLATION_STATUS_BADGE_KEYS[disclosure.status])
        : i18n.t("record.translation_badge_review"),
    statusLabel: disclosure.status ? i18n.t(TRANSLATION_STATUS_TEXT_KEYS[disclosure.status]) : "",
    references: translationReferenceLines(disclosure),
    issues: disclosure.issues,
  };
}
const citationCounts = computed(() => evidenceCitationCounts(props.answer, props.resultEvidence));
const citedCount = computed(() => citationCounts.value[props.activeIndex] ?? 0);
const excerptExpanded = ref(false);
const EXCERPT_COLLAPSE_CHARS = 900;
const activeText = computed(() => display(record.value.text));
const excerptCanExpand = computed(() => activeText.value.length > EXCERPT_COLLAPSE_CHARS);
const excerptText = computed(() =>
  excerptExpanded.value || !excerptCanExpand.value
    ? activeText.value
    : activeText.value.slice(0, EXCERPT_COLLAPSE_CHARS).trimEnd() + "…",
);
watch(
  () => props.activeIndex,
  () => {
    excerptExpanded.value = false;
  },
);
function pageLabel(record: Record<string, unknown>) {
  const start = record.page_start ?? record.page ?? null,
    end = record.page_end ?? null;
  if (start == null) return "";
  return end != null && String(end) !== String(start) ? `${start}–${end}` : String(start);
}
function selectedPage(item: ResearchEvidenceSelection) {
  if (item.page_start == null) return "";
  return item.page_end != null && String(item.page_end) !== String(item.page_start)
    ? `${item.page_start}–${item.page_end}`
    : String(item.page_start);
}
function display(value: unknown) {
  if (Array.isArray(value)) return value.join(", ");
  if (value == null) return "";
  return String(value);
}
const HIDDEN_RESEARCH_METADATA = new Set(["region_type", "region_author", "primary_text"]);

function fieldLabel(field: string) {
  return i18n.t(
    `field.${field}`,
    field.replaceAll("_", " ").replace(/\b\w/g, (m) => m.toUpperCase()),
  );
}

function assertionDisplayValue(assertion: ResearchFieldAssertionSummary) {
  if (assertion.value_status === "confirmed_absent") return i18n.t("ui.none");
  return display(assertion.value);
}

function rowsFromAssertions(assertions: ResearchFieldAssertionSummary[]) {
  return assertions
    .filter(
      (assertion) =>
        assertion.field_name &&
        !HIDDEN_RESEARCH_METADATA.has(assertion.field_name) &&
        (assertion.value_status === "confirmed_absent" || display(assertion.value)),
    )
    .map((assertion) => ({
      field: assertion.field_name,
      label: fieldLabel(assertion.field_name),
      value: assertionDisplayValue(assertion),
      assertion,
    }));
}

function fallbackRows(source: Record<string, unknown>) {
  const fields = [
    "speaker",
    "position_holder",
    "stance",
    "discourse_role",
    "proposition_status",
    "target",
    "quoted_speaker",
    "topics",
    "concepts",
  ];
  return fields
    .filter((field) => display(source[field]))
    .map((field) => ({
      field,
      label: fieldLabel(field),
      value: display(source[field]),
      assertion: null,
    }));
}

const relationRows = computed(() => {
  const canonical = rowsFromAssertions(
    currentFieldAssertions(record.value) as ResearchFieldAssertionSummary[],
  );
  return canonical.length ? canonical : fallbackRows(record.value);
});

function selectedRows(item: ResearchEvidenceSelection) {
  const canonical = rowsFromAssertions(item.assertions || []);
  if (canonical.length) return canonical;
  const metadata = item.metadata || {};
  const dynamic = Object.entries(metadata)
    .filter(([field, value]) => !HIDDEN_RESEARCH_METADATA.has(field) && display(value))
    .map(([field, value]) => ({
      field,
      label: fieldLabel(field),
      value: display(value),
      assertion: null,
    }));
  return dynamic.length ? dynamic : fallbackRows(item as Record<string, unknown>);
}
</script>

<template>
  <aside
    :id="panelId"
    class="research-evidence-panel card"
    :aria-label="
      contextLabel
        ? `${i18n.t('research.evidence_panel')} ${contextLabel}`
        : i18n.t('research.evidence_panel')
    "
  >
    <header class="research-panel-heading">
      <div>
        <b>{{
          showingResult ? i18n.t("research.answer_evidence") : i18n.t("rag.selected_evidence")
        }}</b
        ><small
          >{{ showingResult ? resultEvidence.length : selectedEvidence.length }}
          {{ i18n.t("research.records") }}</small
        >
      </div>
      <button
        v-if="!showingResult && selectedEvidence.length && canRemove"
        class="research-text-action"
        type="button"
        @click="emit('clear')"
      >
        {{ i18n.t("ui.clear") }}
      </button>
    </header>

    <template v-if="showingResult">
      <ul class="research-evidence-index" :aria-label="i18n.t('research.evidence_list')">
        <li v-for="(item, index) in resultEvidence" :key="item.evidence_id || index">
          <button
            type="button"
            :class="{ active: index === activeIndex }"
            :aria-current="index === activeIndex ? 'true' : undefined"
            @click="emit('select', index)"
            @mouseenter="emit('preview', index)"
            @mouseleave="emit('preview', null)"
            @focus="emit('preview', index)"
            @blur="emit('preview', null)"
          >
            <span class="research-evidence-tag">{{ item.evidence_id || `E${index}` }}</span>
            <span
              ><b>{{
                display(item.record?.work) ||
                display(item.record?.record_id) ||
                i18n.t("research.evidence")
              }}</b
              ><small
                ><template v-if="pageLabel(item.record || {})"
                  >pp. {{ pageLabel(item.record || {}) }} · </template
                >{{ item.inline_citation || item.collection || "" }}</small
              ></span
            >
          </button>
        </li>
      </ul>
      <section v-if="active" class="research-evidence-inspector" aria-live="polite">
        <div class="research-evidence-inspector-head">
          <span class="research-evidence-tag large">{{
            active.evidence_id || `E${activeIndex}`
          }}</span>
          <div>
            <b>{{
              display(record.work) || display(record.record_id) || i18n.t("research.evidence")
            }}</b
            ><small>{{ active.inline_citation || "" }}</small>
          </div>
          <span class="research-evidence-cited" :class="{ uncited: !citedCount }">
            {{
              citedCount
                ? citedCount === 1
                  ? i18n.t("research.cited_in_answer_one")
                  : i18n.tf("research.cited_in_answer_other", { count: citedCount })
                : i18n.t("research.not_cited_in_answer")
            }}
          </span>
        </div>
        <div v-if="activeDisclosureVisible" class="research-evidence-translation" role="note">
          <p v-if="activeDisclosure.status">
            {{ i18n.t(TRANSLATION_STATUS_TEXT_KEYS[activeDisclosure.status]) }}
          </p>
          <p
            v-for="line in activeTranslationReferences"
            :key="line.key"
            class="research-evidence-translation-reference"
          >
            {{ line.values ? i18n.tf(line.key, line.values) : i18n.t(line.key) }}
          </p>
          <div v-if="activeDisclosure.issues.length" class="research-evidence-translation-issues">
            <b>{{ i18n.t("record.translation_disclosure_issues") }}</b>
            <ul>
              <li v-for="issue in activeDisclosure.issues" :key="issue">{{ issue }}</li>
            </ul>
          </div>
        </div>
        <div
          v-if="linkable"
          class="research-evidence-links"
          role="group"
          :aria-label="i18n.t('research.evidence_links')"
        >
          <button
            type="button"
            class="research-text-action"
            @click="emit('openRecord', activeIndex)"
          >
            {{ i18n.t("research.open_in_record_view") }}
          </button>
          <button
            type="button"
            class="research-text-action"
            @click="emit('openRelationships', activeIndex, 'trace')"
          >
            {{ i18n.t("research.open_relationship_map") }}
          </button>
          <button
            type="button"
            class="research-text-action"
            @click="emit('openRelationships', activeIndex, 'model')"
          >
            {{ i18n.t("research.open_celf_model") }}
          </button>
        </div>

        <section v-if="activeText" class="research-evidence-passage">
          <header>
            <b>{{ i18n.t("research.evidence_passage", "Evidence passage") }}</b>
            <button
              v-if="excerptCanExpand"
              type="button"
              class="research-text-action"
              :aria-expanded="excerptExpanded"
              @click="excerptExpanded = !excerptExpanded"
            >
              {{
                excerptExpanded
                  ? i18n.t("research.collapse_passage", "Show less")
                  : i18n.t("research.expand_passage", "Show full passage")
              }}
            </button>
          </header>
          <p class="research-evidence-text">{{ excerptText }}</p>
        </section>
        <p v-else class="note">
          {{
            researcher
              ? i18n.t("research.researcher_evidence_summary")
              : i18n.t("research.no_evidence_text")
          }}
        </p>

        <p v-if="active.full_citation" class="research-evidence-citation">
          <b>{{ i18n.t("research.full_citation") }}</b>
          {{ active.full_citation }}
        </p>
        <details v-if="relationRows.length" class="research-evidence-disclosure" open>
          <summary>
            <span>{{ i18n.t("research.evidence_context", "Evidence context") }}</span>
            <small>{{ relationRows.length }}</small>
          </summary>
          <dl class="research-relation-grid">
            <template v-for="row in relationRows" :key="row.field"
              ><dt>{{ row.label }}</dt>
              <dd>{{ row.value }}</dd></template
            >
          </dl>
        </details>

        <details
          v-if="
            active.collection ||
            active.rerank_score != null ||
            display(record.topics) ||
            display(record.concepts)
          "
          class="research-evidence-disclosure"
        >
          <summary>
            <span>{{ i18n.t("research.retrieval_details") }}</span>
          </summary>
          <div class="research-evidence-metadata">
            <span v-if="active.collection"
              ><b>{{ i18n.t("research.collection") }}</b
              >{{ active.collection }}</span
            >
            <span v-if="active.rerank_score != null"
              ><b>{{ i18n.t("research.rerank_score") }}</b
              >{{ Number(active.rerank_score).toFixed(3) }}</span
            >
            <span v-if="display(record.topics)"
              ><b>{{ i18n.t("research.topics") }}</b
              >{{ display(record.topics) }}</span
            >
            <span v-if="display(record.concepts)"
              ><b>{{ i18n.t("research.concepts") }}</b
              >{{ display(record.concepts) }}</span
            >
          </div>
        </details>
      </section>
    </template>

    <template v-else>
      <div v-if="selectedEvidence.length" class="research-selected-list" role="list">
        <article v-for="item in selectedEvidence" :key="item.key" role="listitem">
          <details class="research-selected-details">
            <summary>
              <span
                ><b>{{ item.work || item.record_id || i18n.t("research.evidence") }}</b
                ><small
                  >{{ item.record_id
                  }}<template v-if="selectedPage(item)"> · pp. {{ selectedPage(item) }}</template
                  ><template v-if="item.inline_citation"> · {{ item.inline_citation }}</template
                  ><template v-if="selectedDisclosureView(item).visible">
                    · {{ selectedDisclosureView(item).badgeLabel }}</template
                  ></small
                ></span
              >
              <span aria-hidden="true" class="research-selected-chevron">⌄</span>
            </summary>
            <div class="research-selected-preview">
              <div
                v-if="selectedDisclosureView(item).visible"
                class="research-evidence-translation"
                role="note"
              >
                <p v-if="selectedDisclosureView(item).statusLabel">
                  {{ selectedDisclosureView(item).statusLabel }}
                </p>
                <p
                  v-for="line in selectedDisclosureView(item).references"
                  :key="line.key"
                  class="research-evidence-translation-reference"
                >
                  {{ line.values ? i18n.tf(line.key, line.values) : i18n.t(line.key) }}
                </p>
                <div
                  v-if="selectedDisclosureView(item).issues.length"
                  class="research-evidence-translation-issues"
                >
                  <b>{{ i18n.t("record.translation_disclosure_issues") }}</b>
                  <ul>
                    <li v-for="issue in selectedDisclosureView(item).issues" :key="issue">
                      {{ issue }}
                    </li>
                  </ul>
                </div>
              </div>
              <dl v-if="selectedRows(item).length" class="research-relation-grid compact">
                <template v-for="row in selectedRows(item)" :key="row.field"
                  ><dt>{{ row.label }}</dt>
                  <dd>{{ row.value }}</dd></template
                >
              </dl>
              <p v-if="item.text_preview">
                {{ item.text_preview }}<template v-if="item.text_preview.length >= 280">…</template>
              </p>
              <p v-else class="note">
                {{ i18n.t("research.selected_preview_unavailable") }}
              </p>
            </div>
          </details>
          <button
            v-if="canRemove"
            type="button"
            :aria-label="`${i18n.t('ui.remove_evidence')}: ${item.record_id || item.work}`"
            @click="emit('remove', item.key)"
          >
            ×
          </button>
        </article>
      </div>
      <div v-else class="research-evidence-empty">
        <span aria-hidden="true">∴</span>
        <b>{{ i18n.t("research.no_selected_evidence") }}</b>
        <p>
          {{ i18n.t("research.no_selected_evidence_help") }}
        </p>
      </div>
    </template>
  </aside>
</template>

<style scoped>
.research-evidence-translation {
  display: grid;
  gap: 5px;
  margin-bottom: 12px;
  padding: 9px 11px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--surface-inset);
}
.research-selected-preview .research-evidence-translation {
  margin-bottom: 9px;
}
.research-evidence-translation p {
  margin: 0;
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.research-evidence-translation-reference {
  color: var(--muted);
}
.research-evidence-translation-issues {
  display: grid;
  gap: 4px;
  padding: 7px 9px;
  border: 1px solid var(--tone-warn-edge);
  border-radius: 8px;
  background: var(--tone-warn-bg);
  color: var(--tone-warn-fg);
  font-size: var(--fs-sm);
}
.research-evidence-translation-issues ul {
  margin: 0;
  padding-inline-start: 18px;
}
.research-evidence-translation-issues li {
  overflow-wrap: anywhere;
}
.research-evidence-passage {
  display: grid;
  gap: 7px;
  margin-bottom: 12px;
  padding: 11px 12px 12px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--surface-inset);
}
.research-evidence-passage > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.research-evidence-passage > header > b {
  color: var(--text-2);
  font-size: var(--fs-sm);
}
.research-evidence-passage .research-text-action {
  flex: 0 0 auto;
  min-height: 28px;
  padding-block: 3px;
}
.research-evidence-disclosure {
  border-top: 1px solid var(--line);
}
.research-evidence-disclosure > summary {
  min-height: 39px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  list-style: none;
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: var(--fw-semibold);
}
.research-evidence-disclosure > summary::-webkit-details-marker {
  display: none;
}
.research-evidence-disclosure > summary::after {
  content: "⌄";
  margin-left: auto;
  color: var(--muted);
  transition: transform var(--motion-fast) var(--ease-standard);
}
.research-evidence-disclosure[open] > summary::after {
  transform: rotate(180deg);
}
.research-evidence-disclosure > summary small {
  color: var(--muted);
  font-size: var(--fs-xs);
  font-weight: var(--fw-medium);
}
.research-evidence-disclosure > .research-relation-grid {
  margin-top: 0;
}
.research-evidence-inspector {
  min-height: 0;
  overflow: auto;
  padding: 13px 14px 16px;
  scrollbar-gutter: stable;
}
.research-evidence-links {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  margin: -2px 0 10px;
  padding-bottom: 9px;
  border-bottom: 1px solid var(--line);
}
.research-evidence-links .research-text-action {
  min-height: 30px;
  padding: 4px 6px;
}
.research-evidence-inspector-head {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 9px;
  align-items: center;
  margin-bottom: 12px;
}
.research-evidence-cited {
  grid-column: 1 / -1;
  justify-self: start;
  padding: 3px 7px;
  border-radius: 5px;
  background: var(--ui-accent-soft);
  color: var(--accent-fg);
  font-size: var(--fs-xs);
  font-weight: var(--fw-semibold);
}
.research-evidence-cited.uncited {
  color: var(--muted);
  background: var(--surface-raised);
}
.research-evidence-citation {
  margin: 0 0 12px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  overflow-wrap: anywhere;
}
.research-evidence-citation b {
  display: block;
  color: var(--muted);
  font-size: var(--fs-xs);
}
.research-evidence-inspector-head > div {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.research-evidence-inspector-head b {
  font-size: 0.8125rem;
}
.research-evidence-inspector-head small {
  font-size: 0.8125rem;
  color: var(--muted);
}
.research-evidence-text {
  margin: 0;
  color: var(--text-2);
  font-family: var(--font-reading);
  font-size: 0.9375rem;
  line-height: 1.7;
  white-space: pre-line;
}
.research-evidence-metadata {
  display: grid;
  gap: 8px;
  margin: 0 0 3px;
  padding: 2px 0 8px;
}
.research-evidence-metadata span {
  display: grid;
  gap: 2px;
  color: var(--muted);
  font-size: 0.8125rem;
}
.research-evidence-metadata b {
  font-size: 0.8125rem;
  text-transform: uppercase;
  letter-spacing: 0.045em;
  color: var(--muted);
}
.research-selected-list {
  overflow: auto;
  display: grid;
  gap: 1px;
  padding: 7px;
}
.research-selected-list article {
  min-height: 52px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 34px;
  gap: 8px;
  align-items: center;
  padding: 7px 7px 7px 9px;
  border-radius: 8px;
}
.research-selected-list article:hover {
  background: var(--surface-raised);
}
.research-selected-list article > div {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.research-selected-list b {
  font-size: 0.8125rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.research-selected-list small {
  font-size: 0.8125rem;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.research-selected-list article > button {
  width: 32px;
  height: 32px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  font-size: 1.125rem;
  cursor: pointer;
}
.research-selected-list article > button:hover {
  background: var(--tone-danger-bg);
  color: var(--tone-danger-fg);
}
.research-selected-list article > button:focus-visible {
  outline: 3px solid var(--ui-accent-focus);
}
.research-selected-list article {
  align-items: start;
}
.research-selected-details {
  min-width: 0;
}
.research-selected-details > summary {
  min-height: 38px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 18px;
  gap: 8px;
  align-items: center;
  cursor: pointer;
  list-style: none;
  border-radius: 7px;
  padding: 3px 4px;
}
.research-selected-details > summary::-webkit-details-marker {
  display: none;
}
.research-selected-details > summary:focus-visible {
  outline: 3px solid var(--ui-accent-focus);
  outline-offset: 1px;
}
.research-selected-details > summary > span:first-child {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.research-selected-chevron {
  justify-self: end;
  color: var(--muted);
  transition: transform 0.16s ease;
}
.research-selected-details[open] .research-selected-chevron {
  transform: rotate(180deg);
}
.research-selected-preview {
  display: grid;
  gap: 9px;
  padding: 8px 4px 5px;
}
.research-selected-preview > p {
  margin: 0;
  color: var(--text-2);
  font-family: var(--font-reading);
  font-size: var(--fs-xs);
  line-height: 1.55;
}
.research-selected-list article > button {
  margin-top: 3px;
}
@media (prefers-reduced-motion: reduce) {
  .research-selected-chevron,
  .research-evidence-disclosure > summary::after {
    transition: none;
  }
}
</style>
