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
// Copyright 2026 Aaron John Schlosser, PhD.
import { hasPages } from "../domain/sourceMedia";
import { computed, reactive, ref, watch } from "vue";
import { useI18nStore } from "../stores/i18n";
import { TRANSLATION_METHODS } from "../domain/translationDisclosure";
import UiButton from "./ui/UiButton.vue";
import UiField from "./ui/UiField.vue";
import UiStatusBadge from "./ui/UiStatusBadge.vue";
import MetadataFormSection from "./MetadataFormSection.vue";
import MetadataFormFooter from "./MetadataFormFooter.vue";

const props = withDefaults(
  defineProps<{
    mediaKind?: string;
    manifest?: Record<string, unknown>;
    disabled?: boolean;
    affectedRecords?: number;
    showReanalyze?: boolean;
    showImpactHeader?: boolean;
    showStructureFields?: boolean;
  }>(),
  {
    manifest: () => ({}),
    disabled: false,
    affectedRecords: 0,
    showReanalyze: true,
    showImpactHeader: true,
    showStructureFields: true,
  },
);
const emit = defineEmits<{ save: [changes: Record<string, unknown>]; reanalyze: [] }>();
const i18n = useI18nStore();

// Clues behind an automatically suggested start page; shown only while that page is still the one in use.
type StartInference = {
  page: number;
  confidence: number;
  clues: { kind: string; detail: string }[];
};
const startInference = computed<StartInference | null>(() => {
  const value = props.manifest?.main_text_start_inference as StartInference | undefined;
  return value &&
    Array.isArray(value.clues) &&
    value.clues.length &&
    value.page === props.manifest?.main_text_start_page
    ? value
    : null;
});

type FieldDef = {
  key: string;
  label: string;
  type?: "text" | "number" | "textarea";
  wide?: boolean;
  hint?: string;
};
type GroupDef = { key: string; title: string; description: string; fields: FieldDef[] };
const groups = computed<GroupDef[]>(() => [
  {
    key: "identity",
    title: i18n.t("pdf_corpus.manifest_identity_group"),
    description: i18n.t("pdf_corpus.manifest_identity_help"),
    fields: [
      { key: "title", label: i18n.t("pdf_corpus.manifest_title") },
      { key: "short_title", label: i18n.t("pdf_corpus.manifest_short_title") },
      {
        key: "original_title",
        label: i18n.t("pdf_corpus.manifest_original_title"),
      },
      { key: "document_author", label: i18n.t("pdf_corpus.manifest_author") },
      { key: "translator", label: i18n.t("pdf_corpus.manifest_translator") },
      { key: "document_type", label: i18n.t("pdf_corpus.manifest_type") },
    ],
  },
  {
    key: "publication",
    title: i18n.t("pdf_corpus.manifest_publication_group"),
    description: i18n.t("pdf_corpus.manifest_publication_help"),
    fields: [
      { key: "publisher", label: i18n.t("pdf_corpus.manifest_publisher") },
      { key: "publication_place", label: i18n.t("pdf_corpus.manifest_place") },
      {
        key: "publication_year",
        label: i18n.t("pdf_corpus.manifest_year"),
        type: "number",
      },
      { key: "edition", label: i18n.t("pdf_corpus.manifest_edition") },
      { key: "isbn", label: i18n.t("pdf_corpus.manifest_isbn") },
    ],
  },
  {
    key: "language",
    title: i18n.t("pdf_corpus.manifest_language_group"),
    description: i18n.t("pdf_corpus.manifest_language_help"),
    fields: [
      { key: "language", label: i18n.t("pdf_corpus.manifest_language") },
      {
        key: "original_language",
        label: i18n.t("pdf_corpus.manifest_original_language"),
      },
    ],
  },
  {
    key: "structure",
    title: i18n.t("pdf_corpus.manifest_structure_group"),
    description: i18n.t("pdf_corpus.manifest_structure_help"),
    fields: [
      {
        key: "main_text_start_page",
        label: i18n.t("pdf_corpus.manifest_main_start"),
        type: "number",
      },
      {
        key: "main_text_end_page",
        label: i18n.t("pdf_corpus.manifest_main_end"),
        type: "number",
      },
      {
        key: "notes",
        label: i18n.t("pdf_corpus.manifest_notes"),
        type: "textarea",
        wide: true,
      },
    ],
  },
]);
const visibleGroups = computed(() =>
  groups.value.flatMap((group) => {
    // Setup already has a dedicated Document structure step. The pre-Build
    // document-metadata workspace can therefore omit these fields instead of
    // presenting two competing places to configure the same source structure.
    if (group.key === "structure" && !props.showStructureFields) return [];
    if (group.key !== "structure" || hasPages(props.mediaKind)) return [group];
    return [
      {
        ...group,
        description: "",
        fields: group.fields.filter((field) => field.key === "notes"),
      },
    ];
  }),
);
const fieldKeys = computed(() =>
  visibleGroups.value.flatMap((group) => group.fields.map((field) => field.key)),
);
// Where a pre-filled value came from, and what else the ingest thought it might be. Shown only while the
// field still holds the value the ingest proposed; a value the reviewer changed is theirs.
type IngestOrigin = {
  value?: unknown;
  method?: string;
  confidence?: number;
  derivation?: string;
  reason?: string;
  alternatives?: { value: unknown; method?: string; confidence?: number; derivation?: string }[];
};
function ingestOrigin(key: string): IngestOrigin | null {
  const applied = (
    props.manifest?.deterministic_ingest as { applied?: Record<string, IngestOrigin> } | undefined
  )?.applied;
  const info = applied?.[key];
  if (!info || !["nlp_derived", "computed"].includes(String(info.derivation))) return null;
  return String(info.value) === text(key) || (info.alternatives?.length ?? 0) > 0 ? info : null;
}
const draft = reactive<Record<string, string>>({});
// A number input hands v-model a number, not a string. Everything below compares and saves text, or editing a page
// number would throw when saved (a number has no trim) and never look unchanged when typed back to its old value.
const text = (field: string) => String(draft[field] ?? "");
const baseline = reactive<Record<string, string>>({});
const translationDraft = ref("");
const translationBaseline = ref("");
// The documentary translation method (Q27/D20): the closed contract vocabulary
// beside the translation flag. Like the flag, it follows the server until the
// reviewer edits it, and an undeclared method stays unknown — never invented.
const methodDraft = ref("");
const methodBaseline = ref("");
// A field the reader has not touched follows the server. A field they are editing keeps their draft even when the
// build is refreshed (it is polled while it runs); if the server value moved under an edit, the field says so.
const serverChanged = reactive<Record<string, string>>({});
watch(
  () => props.manifest,
  (manifest) => {
    for (const field of fieldKeys.value) {
      const server = String(manifest?.[field] ?? "");
      if (!(field in baseline)) {
        draft[field] = server;
        baseline[field] = server;
        continue;
      }
      if (server === baseline[field]) {
        delete serverChanged[field];
        continue;
      }
      if (text(field) === baseline[field]) {
        draft[field] = server;
        baseline[field] = server;
        delete serverChanged[field];
      } else if (server === text(field)) {
        baseline[field] = server;
        delete serverChanged[field];
      } else serverChanged[field] = server;
    }
    const value = manifest?.document_is_translation;
    const server = typeof value === "boolean" ? (value ? "yes" : "no") : "";
    if (server !== translationBaseline.value) {
      if (translationDraft.value === translationBaseline.value) {
        translationDraft.value = server;
        translationBaseline.value = server;
      } else if (server === translationDraft.value) translationBaseline.value = server;
    }
    const methodValue = manifest?.translation_method;
    const methodServer =
      typeof methodValue === "string" &&
      (TRANSLATION_METHODS as readonly string[]).includes(methodValue)
        ? methodValue
        : "";
    if (methodServer !== methodBaseline.value) {
      if (methodDraft.value === methodBaseline.value) {
        methodDraft.value = methodServer;
        methodBaseline.value = methodServer;
      } else if (methodServer === methodDraft.value) methodBaseline.value = methodServer;
    }
  },
  { immediate: true, deep: true },
);
function useServerValue(field: string) {
  if (field in serverChanged) {
    draft[field] = serverChanged[field];
    baseline[field] = serverChanged[field];
    delete serverChanged[field];
  }
}
const dirtyFields = computed(() =>
  fieldKeys.value.filter((field) => text(field) !== baseline[field]),
);
const dirty = computed(
  () =>
    dirtyFields.value.length > 0 ||
    translationDraft.value !== translationBaseline.value ||
    methodDraft.value !== methodBaseline.value,
);
const changedCount = computed(
  () =>
    dirtyFields.value.length +
    (translationDraft.value !== translationBaseline.value ? 1 : 0) +
    (methodDraft.value !== methodBaseline.value ? 1 : 0),
);
function normalized(field: string, raw: string): unknown {
  const value = raw.trim();
  if (field === "main_text_start_page" || field === "main_text_end_page")
    return value ? Number(value) : null;
  if (field === "publication_year")
    return value && /^\d{4}$/.test(value) ? Number(value) : value || null;
  return value || null;
}
function save() {
  const changes: Record<string, unknown> = {};
  for (const field of fieldKeys.value)
    if (text(field) !== baseline[field]) changes[field] = normalized(field, text(field));
  if (translationDraft.value !== translationBaseline.value)
    changes.document_is_translation =
      translationDraft.value === "yes" ? true : translationDraft.value === "no" ? false : null;
  if (methodDraft.value !== methodBaseline.value)
    changes.translation_method = methodDraft.value || null;
  if (Object.keys(changes).length) emit("save", changes);
}
function reset() {
  for (const field of fieldKeys.value) draft[field] = baseline[field];
  translationDraft.value = translationBaseline.value;
  methodDraft.value = methodBaseline.value;
}
</script>

<template>
  <form
    class="manifest-editor"
    :aria-label="i18n.t('pdf_corpus.document_manifest')"
    @submit.prevent="save"
  >
    <section
      v-if="props.showImpactHeader"
      class="manifest-impact"
      aria-labelledby="manifest-impact-title"
    >
      <div>
        <span class="eyebrow">{{ i18n.t("pdf_corpus.document_defaults") }}</span>
        <h3 id="manifest-impact-title">
          {{ i18n.t("pdf_corpus.document_defaults_title") }}
        </h3>
        <p>
          {{ i18n.t("pdf_corpus.manifest_help") }}
        </p>
      </div>
      <div class="manifest-impact-side">
        <UiButton
          v-if="props.showReanalyze"
          :label="i18n.t('pdf_corpus.reanalyze_document')"
          :disabled="props.disabled"
          :title="i18n.t('pdf_corpus.reanalyze_document_help')"
          @click="emit('reanalyze')"
        />
        <UiStatusBadge
          v-if="props.affectedRecords > 0"
          tone="info"
          :label="i18n.tf('pdf_corpus.document_defaults_records', { count: props.affectedRecords })"
          :show-dot="false"
        />
      </div>
    </section>

    <MetadataFormSection
      v-for="group in visibleGroups"
      :key="group.key"
      :title="group.title"
      :description="group.description"
    >
      <UiField
        v-for="field in group.fields"
        :key="field.key"
        :wide="field.wide"
        :label="field.label"
        :hint="field.hint || ''"
      >
        <textarea
          v-if="field.type === 'textarea'"
          v-model="draft[field.key]"
          class="control"
          rows="4"
          :disabled="props.disabled"
        ></textarea>
        <input
          v-else
          v-model="draft[field.key]"
          class="control"
          :type="field.type === 'number' ? 'number' : 'text'"
          :inputmode="field.type === 'number' ? 'numeric' : undefined"
          :min="field.type === 'number' ? 1 : undefined"
          :disabled="props.disabled"
        />
        <div v-if="ingestOrigin(field.key)" class="manifest-origin">
          <span
            v-if="String(ingestOrigin(field.key)?.value) === text(field.key)"
            class="origin-chip"
            :data-kind="ingestOrigin(field.key)?.derivation"
            :title="ingestOrigin(field.key)?.reason"
            >{{
              i18n.t(
                ingestOrigin(field.key)?.derivation === "nlp_derived"
                  ? "pdf_corpus.origin_nlp"
                  : "pdf_corpus.origin_computed",
              )
            }}
            · {{ Math.round(Number(ingestOrigin(field.key)?.confidence || 0) * 100) }}%</span
          >
          <span v-if="ingestOrigin(field.key)?.alternatives?.length" class="origin-alternatives">
            <small>{{ i18n.t("pdf_corpus.origin_alternatives") }}</small>
            <button
              v-for="alt in ingestOrigin(field.key)?.alternatives"
              :key="String(alt.value)"
              type="button"
              class="origin-alt"
              :disabled="props.disabled"
              @click="draft[field.key] = String(alt.value)"
            >
              {{ alt.value }} <small>{{ Math.round(Number(alt.confidence || 0) * 100) }}%</small>
            </button>
          </span>
        </div>
        <p
          v-if="serverChanged[field.key] !== undefined"
          class="manifest-server-change"
          role="status"
        >
          <span>{{
            i18n.tf("pdf_corpus.manifest_changed_elsewhere", {
              value: serverChanged[field.key] || i18n.t("pdf_corpus.manifest_empty_value"),
            })
          }}</span>
          <button
            type="button"
            class="manifest-use-server"
            :disabled="props.disabled"
            @click="useServerValue(field.key)"
          >
            {{ i18n.t("pdf_corpus.manifest_use_server_value") }}
          </button>
        </p>
        <div
          v-if="field.key === 'main_text_start_page' && startInference"
          class="manifest-inference"
          role="note"
        >
          <b>{{
            i18n.tf("pdf_corpus.manifest_start_inferred", {
              percent: Math.round(startInference.confidence * 100),
            })
          }}</b>
          <ul>
            <li v-for="clue in startInference.clues" :key="clue.kind">{{ clue.detail }}</li>
          </ul>
        </div>
      </UiField>
      <UiField v-if="group.key === 'language'" :label="i18n.t('pdf_corpus.manifest_translation')">
        <select v-model="translationDraft" class="control" :disabled="props.disabled">
          <option value="">{{ i18n.t("pdf_corpus.manifest_unknown") }}</option>
          <option value="yes">{{ i18n.t("ui.yes") }}</option>
          <option value="no">{{ i18n.t("ui.no") }}</option>
        </select>
      </UiField>
      <UiField
        v-if="group.key === 'language'"
        :label="i18n.t('pdf_corpus.manifest_translation_method')"
      >
        <select v-model="methodDraft" class="control" :disabled="props.disabled">
          <option value="">{{ i18n.t("pdf_corpus.manifest_unknown") }}</option>
          <option value="original">{{ i18n.t("pdf_corpus.manifest_method_original") }}</option>
          <option value="human_translation">
            {{ i18n.t("pdf_corpus.manifest_method_human") }}
          </option>
          <option value="machine_translation">
            {{ i18n.t("pdf_corpus.manifest_method_machine") }}
          </option>
        </select>
      </UiField>
    </MetadataFormSection>

    <MetadataFormFooter
      sticky
      :summary="
        dirty
          ? i18n.tf('pdf_corpus.manifest_changes_count', {
              count: changedCount,
            })
          : i18n.t('pdf_corpus.manifest_no_changes')
      "
      :detail="
        dirty && props.affectedRecords
          ? i18n.tf('pdf_corpus.manifest_propagation_preview', { count: props.affectedRecords })
          : ''
      "
    >
      <UiButton
        :label="i18n.t('ui.reset')"
        :disabled="props.disabled || !dirty"
        @click="reset"
      /><UiButton
        type="submit"
        variant="primary"
        :label="i18n.t('pdf_corpus.save_manifest_changes')"
        :disabled="props.disabled || !dirty"
      />
    </MetadataFormFooter>
  </form>
</template>

<style scoped>
.manifest-impact-side {
  display: grid;
  gap: 8px;
  justify-items: end;
  flex: none;
}
.manifest-server-change {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.25rem 0.5rem;
  margin: 0.375rem 0 0;
  padding: 0.375rem 0.625rem;
  border: 1px solid var(--tone-info-border);
  border-radius: 8px;
  background: var(--tone-info-bg);
  color: var(--tone-info-fg);
  font-size: 0.8125rem;
  line-height: 1.45;
}
.manifest-inference {
  margin: 0.375rem 0 0;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--tone-info-border);
  border-radius: 8px;
  background: var(--tone-info-bg);
  color: var(--tone-info-fg);
  font-size: 0.8125rem;
  line-height: 1.45;
}
.manifest-inference ul {
  margin: 0.25rem 0 0;
  padding-inline-start: 1.125rem;
}
.manifest-use-server {
  border: 0;
  background: none;
  padding: 0.125rem 0;
  color: var(--accent-fg);
  font: inherit;
  font-weight: 700;
  text-decoration: underline;
  cursor: pointer;
}
.manifest-use-server:focus-visible {
  outline: 3px solid var(--focus-ring);
  outline-offset: 2px;
}
.manifest-editor {
  display: grid;
  gap: 18px;
  max-width: 900px;
  margin: 0 auto;
}
.manifest-editor :deep(.metadata-form-footer.is-sticky) {
  /* The shared footer can bleed into a padded panel. This editor is itself the
     width-constrained surface, so negative inline margins create real horizontal
     overflow in Storybook and narrow containers. Keep the sticky behavior without
     extending beyond the manifest form's inline bounds. */
  margin-inline: 0;
}
.manifest-impact {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 18px;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel-2, var(--soft));
}
.manifest-impact > div {
  display: grid;
  gap: 4px;
}
.eyebrow {
  font-size: 0.8125rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
  font-weight: 800;
}
.manifest-impact h3,
.manifest-section h3 {
  margin: 0;
  font-size: 1rem;
}
.manifest-impact p,
.manifest-section header p {
  margin: 0;
  color: var(--muted);
  font-size: 0.875rem;
  line-height: 1.5;
}
.manifest-section {
  display: grid;
  gap: 12px;
}
.manifest-section > header {
  display: grid;
  gap: 4px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
}
.manifest-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px 16px;
}
.manifest-grid .wide {
  grid-column: 1/-1;
}
.manifest-grid textarea {
  resize: vertical;
  min-height: 96px;
}
.control {
  width: 100%;
  min-height: 42px;
}
.manifest-actions {
  position: sticky;
  bottom: -20px;
  z-index: 3;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  margin: 2px -22px -20px;
  padding: 14px 22px;
  border-top: 1px solid var(--line);
  background: var(--panel);
  box-shadow: 0 -10px 24px rgba(20, 30, 24, 0.05);
}
.manifest-change-summary {
  display: grid;
  gap: 3px;
  min-width: 0;
}
.manifest-change-summary b {
  font-size: 0.875rem;
}
.manifest-change-summary span {
  color: var(--muted);
  font-size: 0.8125rem;
  line-height: 1.4;
}
.manifest-action-buttons {
  display: flex;
  gap: 8px;
  flex: none;
}
@media (max-width: 700px) {
  .manifest-impact {
    align-items: stretch;
    flex-direction: column;
  }
  .manifest-grid {
    grid-template-columns: 1fr;
  }
  .manifest-actions {
    position: static;
    margin: 0;
    padding: 14px 0 0;
    align-items: stretch;
    flex-direction: column;
  }
  .manifest-action-buttons {
    display: grid;
    grid-template-columns: 1fr 1fr;
  }
  .manifest-action-buttons :deep(.ui-button-wrap),
  .manifest-action-buttons :deep(.ui-button) {
    width: 100%;
  }
}
.manifest-editor :is(input, select, textarea):focus-visible {
  outline: 3px solid var(--focus-ring, var(--accent));
  outline-offset: 2px;
}
.manifest-origin {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-top: 4px;
}
.origin-chip {
  padding: 1px 8px;
  border: 1px solid var(--tone-info-edge);
  border-radius: var(--radius-pill);
  color: var(--tone-info-fg);
  background: var(--tone-info-bg);
  font-size: var(--fs-xs);
  font-weight: var(--fw-bold);
}
.origin-chip[data-kind="computed"] {
  border-color: var(--tone-ok-edge);
  color: var(--tone-ok-fg);
  background: var(--tone-ok-bg);
}
.origin-alternatives {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.origin-alternatives > small {
  color: var(--text-tertiary);
  font-size: var(--fs-xs);
}
.origin-alt {
  padding: 1px 10px;
  border: 1px dashed var(--border-interactive);
  border-radius: var(--radius-pill);
  color: var(--text-secondary);
  background: var(--surface-card);
  font-size: var(--fs-sm);
  cursor: pointer;
}
.origin-alt:hover {
  color: var(--accent-fg);
  border-style: solid;
}
.origin-alt small {
  color: var(--text-tertiary);
}
</style>
