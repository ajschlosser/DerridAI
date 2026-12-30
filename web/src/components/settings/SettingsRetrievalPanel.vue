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
import type { ProviderProfile, SystemEmbeddingStatus } from "../../api/system";
import type {
  EmbeddingProvider,
  EmbeddingSettingsDraft,
  RagDraftPatch,
  RagSettingsDraft,
  SaveStatus,
} from "../../domain/settings";
import type {
  PipelineConfigOverrideSet,
  PipelineDefinition,
  ResearchPipelineOptions,
} from "../../types/pipelines";
import { useI18nStore } from "../../stores/i18n";
import PipelineConfigOverridesEditor from "../pipelines/PipelineConfigOverridesEditor.vue";
import UiButton from "../ui/UiButton.vue";
import UiField from "../ui/UiField.vue";
import SettingsSection from "./SettingsSection.vue";

const props = defineProps<{
  embeddingDraft: EmbeddingSettingsDraft;
  ragDraft: RagSettingsDraft;
  ragErrors: Record<string, string>;
  chromaPath: string;
  profiles: ProviderProfile[];
  groupStatus: Record<string, SaveStatus>;
  isAdmin: boolean;
  researchPipelineOptions: ResearchPipelineOptions | null;
  researchPipelineError: string;
  overridePipelineKey: string;
  overridePipeline: PipelineDefinition | null;
  assignedPipeline?: PipelineDefinition | null;
  overrideDraft: PipelineConfigOverrideSet | null;
  embeddingProbe: SystemEmbeddingStatus | null;
  embeddingProbing: boolean;
}>();
const emit = defineEmits<{
  "update-embedding-draft": [value: EmbeddingSettingsDraft];
  "sync-embedding-model": [];
  "test-embedding": [];
  "save-embedding": [];
  "update-rag-draft": [patch: RagDraftPatch];
  "save-rag": [];
  "reset-rag": [];
  "update-override-pipeline-key": [value: string];
  "update-override-draft": [value: PipelineConfigOverrideSet | null];
  navigate: [path: string, view?: string];
}>();

const i18n = useI18nStore();

function persistKind(kind: "browser" | "readonly" | "link" | "backend") {
  if (kind === "readonly") return i18n.t("settings.persist.readonly");
  if (kind === "link") return i18n.t("settings.persist.link");
  if (kind === "backend") return i18n.t("settings.persist.backend");
  return i18n.t("settings.persist.browser");
}
function statusLabel(status: SaveStatus) {
  if (status === "dirty") return i18n.t("settings.status.unsaved");
  if (status === "saving") return i18n.t("settings.status.saving");
  if (status === "success") return i18n.t("settings.status.saved_ok");
  if (status === "failed") return i18n.t("settings.status.save_failed");
  if (status === "readonly") return i18n.t("settings.status.readonly");
  return i18n.t("settings.status.saved");
}
function updateEmbedding(patch: Partial<EmbeddingSettingsDraft>) {
  emit("update-embedding-draft", { ...props.embeddingDraft, ...patch });
}
function onProviderChange(event: Event) {
  updateEmbedding({
    embedding_provider: (event.target as HTMLSelectElement).value as EmbeddingProvider,
  });
  // The provider sync reads the updated draft, so it must run after the
  // draft replacement above (emits are handled synchronously, in order).
  emit("sync-embedding-model");
}
/** Mirrors v-model.number: a parsed number flows through, while unparseable
 * mid-edit input travels as the raw string so the field never snaps back
 * under the cursor. The view merges patches, and validation rejects
 * non-numeric drafts on save. */
function kFromInput(event: Event): number | string {
  const raw = (event.target as HTMLInputElement).value;
  const parsed = Number.parseFloat(raw);
  return Number.isNaN(parsed) ? raw : parsed;
}
/** Retrieval edits travel as patches: the route view merges them into the
 * shared rag draft, whose numeric `k` field keeps v-model.number semantics. */
function updateRag(patch: RagDraftPatch) {
  emit("update-rag-draft", patch);
}
</script>

<template>
  <div id="settings-section-retrieval">
    <SettingsSection
      section-id="retrieval"
      :title="i18n.t('settings.vector_title')"
      :description="i18n.t('settings.vector_help')"
      :persistence="persistKind('backend')"
      :status="groupStatus.embedding"
      :status-label="statusLabel(groupStatus.embedding)"
    >
      <div class="config-grid">
        <UiField :label="i18n.t('settings.embedding_provider')">
          <select
            id="settings-field-embedding-provider"
            class="control"
            :value="embeddingDraft.embedding_provider"
            @change="onProviderChange($event)"
          >
            <option value="ollama">{{ i18n.t("settings.provider_ollama") }}</option>
            <option value="chroma">{{ i18n.t("vector.provider_chroma") }}</option>
            <option value="precomputed">{{ i18n.t("vector.provider_precomputed") }}</option>
            <option
              v-for="profile in profiles"
              :key="`embedding-${profile.id}`"
              :value="`profile:${profile.id}`"
            >
              {{ profile.name || profile.id }} ·
              {{ profile.model || i18n.t("language.model_not_set") }}
            </option>
          </select>
        </UiField>
        <UiField :label="i18n.t('settings.embedding_model')">
          <input
            id="settings-field-embedding-model"
            class="control"
            :value="embeddingDraft.embedding_model"
            @input="updateEmbedding({ embedding_model: ($event.target as HTMLInputElement).value })"
            :disabled="
              embeddingDraft.embedding_provider === 'chroma' ||
              embeddingDraft.embedding_provider === 'precomputed'
            "
          />
        </UiField>
        <UiField
          wide
          :label="i18n.t('settings.chroma_path')"
          :hint="i18n.t('settings.chroma_path_help')"
          :persistence="persistKind('readonly')"
        >
          <input id="settings-field-chroma-path" class="control" :value="chromaPath" readonly />
        </UiField>
      </div>
      <div
        v-if="isAdmin"
        class="embedding-probe"
        :data-state="embeddingProbing ? 'checking' : embeddingProbe?.reachable ? 'ok' : 'failed'"
        role="status"
        aria-live="polite"
      >
        <strong v-if="embeddingProbing">{{ i18n.t("settings.embedding_checking") }}</strong>
        <template v-else-if="embeddingProbe?.reachable">
          <strong>{{ i18n.t("settings.embedding_reachable") }}</strong>
          <span>{{
            i18n.tf("settings.embedding_reachable_detail", {
              provider: embeddingProbe.provider,
              model: embeddingProbe.model || "—",
              dimension: embeddingProbe.dimension ?? "—",
              ms: embeddingProbe.latency_ms ?? "—",
            })
          }}</span>
        </template>
        <template v-else-if="embeddingProbe">
          <strong>{{ i18n.t("settings.embedding_unreachable") }}</strong>
          <span>{{ embeddingProbe.error }}</span>
          <span v-if="embeddingProbe.hint">{{ embeddingProbe.hint }}</span>
        </template>
        <span v-else>{{ i18n.t("settings.embedding_untested") }}</span>
        <span class="embedding-probe-scope">{{ i18n.t("settings.embedding_probe_scope") }}</span>
      </div>
      <template #actions>
        <UiButton
          v-if="isAdmin"
          :disabled="embeddingProbing"
          :label="i18n.t('settings.embedding_test')"
          @click="emit('test-embedding')"
        />
        <UiButton
          variant="primary"
          :label="i18n.t('settings.save_embedding', 'Save embedding defaults')"
          @click="emit('save-embedding')"
        />
        <UiButton
          icon="database"
          :label="i18n.t('nav.vector', 'Corpus Data')"
          @click="emit('navigate', '/databases', 'vector')"
        />
      </template>
    </SettingsSection>
    <SettingsSection
      section-id="rag"
      :title="i18n.t('settings.rag_title')"
      :description="i18n.t('settings.rag_help')"
      :persistence="persistKind('browser')"
      :status="groupStatus.rag"
      :status-label="statusLabel(groupStatus.rag)"
    >
      <p v-if="Object.keys(ragErrors).length" class="info error" role="alert">
        {{ i18n.t("settings.validation_summary") }}
      </p>

      <div
        id="settings-field-pipeline-overrides"
        class="settings-pipeline-overrides"
        aria-labelledby="settings-pipeline-overrides-title"
      >
        <div class="settings-group-label">
          <h3 id="settings-pipeline-overrides-title">
            {{ i18n.t("settings.pipeline_overrides_title", "Global pipeline overrides") }}
          </h3>
          <p>
            {{
              i18n.t(
                "settings.pipeline_overrides_help",
                "Pipeline Studio defines the baseline configuration. Values enabled here override the named stage setting for this exact pipeline version. Research run overrides take precedence over these Settings values.",
              )
            }}
          </p>
        </div>

        <div v-if="researchPipelineError" class="info error" role="alert">
          {{ researchPipelineError }}
        </div>
        <template v-else-if="researchPipelineOptions">
          <UiField
            :label="i18n.t('settings.pipeline_to_override', 'Pipeline to override')"
            :hint="
              i18n.t(
                'settings.pipeline_to_override_help',
                'Choose which immutable Research pipeline version these global overrides belong to. This does not change the Pipeline Studio assignment.',
              )
            "
            wide
          >
            <select
              id="settings-field-pipeline-override-target"
              :value="overridePipelineKey"
              class="control"
              @change="
                emit('update-override-pipeline-key', ($event.target as HTMLSelectElement).value)
              "
            >
              <option value="">
                {{
                  assignedPipeline
                    ? `${i18n.t("settings.pipeline_system_assignment", "System assignment")} · ${assignedPipeline.name} v${assignedPipeline.version}`
                    : i18n.t("settings.pipeline_system_assignment", "System assignment")
                }}
              </option>
              <option
                v-for="pipeline in researchPipelineOptions.pipelines"
                :key="`${pipeline.pipeline_id}@${pipeline.version}`"
                :value="`${pipeline.pipeline_id}@${pipeline.version}`"
              >
                {{ pipeline.name }} · v{{ pipeline.version }}
              </option>
            </select>
          </UiField>

          <p v-if="overridePipeline" class="pipeline-override-identity">
            <span>{{ i18n.t("settings.pipeline_baseline", "Pipeline Studio baseline") }}</span>
            <code> {{ overridePipeline.pipeline_id }}@{{ overridePipeline.version }} </code>
          </p>

          <PipelineConfigOverridesEditor
            :model-value="overrideDraft"
            @update:model-value="emit('update-override-draft', $event)"
            :pipeline="overridePipeline"
            :strategies="researchPipelineOptions.strategies"
            layer="settings"
          />

          <UiButton
            icon="compare"
            :label="i18n.t('settings.open_pipeline_studio', 'Open Pipeline Studio')"
            @click="emit('navigate', '/pipelines', 'pipelines')"
          />
        </template>
        <p v-else class="note" role="status">
          {{ i18n.t("settings.pipeline_overrides_loading", "Loading Research pipelines…") }}
        </p>
      </div>

      <div class="config-grid settings-request-defaults">
        <div class="settings-group-label field-full">
          <h3>
            {{ i18n.t("settings.research_request_defaults_title", "Research request defaults") }}
          </h3>
          <p>
            {{
              i18n.t(
                "settings.research_request_defaults_help",
                "These are run inputs rather than Pipeline Studio stage configuration. They become the starting values for Research and may be changed for one run without altering Settings.",
              )
            }}
          </p>
        </div>
        <UiField
          :label="i18n.t('settings.rag_k')"
          :tooltip="i18n.t('help.glossary.top_k.definition')"
          :error="ragErrors.k"
        >
          <input
            id="settings-field-rag-k"
            :value="ragDraft.k"
            @input="updateRag({ k: kFromInput($event) })"
            class="control"
            type="number"
            min="1"
            max="500"
            :aria-invalid="Boolean(ragErrors.k)"
          />
        </UiField>
        <UiField
          :label="i18n.t('settings.rag_automatic_sizing', 'Automatic sizing')"
          :hint="
            i18n.t(
              'settings.rag_automatic_sizing_help',
              'Adapt retrieval depth to Record size without changing Pipeline Studio stage configuration.',
            )
          "
        >
          <label class="language-checks">
            <input
              id="settings-field-rag-automatic-sizing"
              :checked="ragDraft.automatic_sizing"
              @change="updateRag({ automatic_sizing: ($event.target as HTMLInputElement).checked })"
              type="checkbox"
            />
            <span>{{
              i18n.t("settings.rag_automatic_sizing_control", "Adjust retrieval to Record size")
            }}</span>
          </label>
        </UiField>
        <fieldset id="settings-field-rag-locales" class="field field-full">
          <legend>{{ i18n.t("settings.rag_locales") }}</legend>
          <div class="language-checks">
            <label>
              <input
                id="settings-field-rag-locale-en"
                type="checkbox"
                value="en"
                :checked="ragDraft.locales.includes('en')"
                @change="
                  updateRag({
                    locales: ($event.target as HTMLInputElement).checked
                      ? [...new Set([...ragDraft.locales, 'en'])]
                      : ragDraft.locales.filter((code) => code !== 'en'),
                  })
                "
              />
              <span>{{ i18n.t("settings.lang_en") }}</span>
            </label>
            <label>
              <input
                id="settings-field-rag-locale-fr"
                type="checkbox"
                value="fr"
                :checked="ragDraft.locales.includes('fr')"
                @change="
                  updateRag({
                    locales: ($event.target as HTMLInputElement).checked
                      ? [...new Set([...ragDraft.locales, 'fr'])]
                      : ragDraft.locales.filter((code) => code !== 'fr'),
                  })
                "
              />
              <span>{{ i18n.t("settings.lang_fr") }}</span>
            </label>
          </div>
          <p v-if="ragErrors.locales" class="ui-field-error" role="alert">
            {{ ragErrors.locales }}
          </p>
        </fieldset>
        <fieldset id="settings-field-rag-routes" class="field field-full">
          <legend>{{ i18n.t("settings.rag_routes") }}</legend>
          <div class="language-checks">
            <label>
              <input
                type="checkbox"
                :checked="ragDraft.search_types.includes('similarity')"
                @change="
                  updateRag({
                    search_types: ($event.target as HTMLInputElement).checked
                      ? [...new Set([...ragDraft.search_types, 'similarity' as const])]
                      : ragDraft.search_types.filter((item) => item !== 'similarity'),
                  })
                "
              />
              <span>{{ i18n.t("research.similarity") }}</span>
            </label>
            <label>
              <input
                type="checkbox"
                :checked="ragDraft.search_types.includes('lexical')"
                @change="
                  updateRag({
                    search_types: ($event.target as HTMLInputElement).checked
                      ? [...new Set([...ragDraft.search_types, 'lexical' as const])]
                      : ragDraft.search_types.filter((item) => item !== 'lexical'),
                  })
                "
              />
              <span>{{ i18n.t("settings.route_lexical") }}</span>
            </label>
            <label>
              <input
                type="checkbox"
                :checked="ragDraft.search_types.includes('mmr')"
                @change="
                  updateRag({
                    search_types: ($event.target as HTMLInputElement).checked
                      ? [...new Set([...ragDraft.search_types, 'mmr' as const])]
                      : ragDraft.search_types.filter((item) => item !== 'mmr'),
                  })
                "
              />
              <span>{{ i18n.t("settings.route_mmr") }}</span>
            </label>
          </div>
          <p v-if="ragErrors.search_types" class="ui-field-error" role="alert">
            {{ ragErrors.search_types }}
          </p>
        </fieldset>
      </div>

      <template #actions>
        <UiButton
          variant="primary"
          :label="i18n.t('settings.save_rag')"
          @click="emit('save-rag')"
        />
        <UiButton :label="i18n.t('settings.reset_rag')" @click="emit('reset-rag')" />
        <UiButton
          icon="spark"
          :label="i18n.t('nav.rag')"
          @click="emit('navigate', '/rag', 'rag')"
        />
      </template>
    </SettingsSection>
  </div>
</template>

<style scoped>
.settings-pipeline-overrides {
  display: grid;
  gap: var(--space-3);
  margin-bottom: var(--space-4);
  padding: var(--space-4);
  border: 1px solid var(--line);
  border-radius: var(--radius-card);
  background: var(--panel-2);
}
.pipeline-override-identity {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--space-2);
  margin: 0;
  color: var(--muted);
  font-size: 0.8125rem;
}
.pipeline-override-identity code {
  color: var(--text-primary);
}
.settings-request-defaults {
  padding-top: var(--space-3);
  border-top: 1px solid var(--line);
}
.field-full {
  grid-column: 1/-1;
}
.settings-group-label {
  display: grid;
  gap: 4px;
  padding-top: 8px;
}
.settings-group-label:not(:first-child) {
  margin-top: 8px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
}
.settings-group-label h3,
.settings-group-label p {
  margin: 0;
}
.settings-group-label h3 {
  font-size: 0.9375rem;
}
.settings-group-label p {
  max-width: 68ch;
  color: var(--muted);
  font-size: 0.8125rem;
  line-height: 1.5;
}
.ui-field-error {
  color: var(--danger);
  font-size: 0.8125rem;
  font-weight: 700;
}
@media (max-width: 640px) {
  .config-grid {
    grid-template-columns: 1fr;
  }
}
.embedding-probe {
  display: grid;
  gap: 4px;
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--soft);
  font-size: 0.875rem;
  overflow-wrap: anywhere;
}
.embedding-probe[data-state="ok"] {
  border-color: var(--tone-ok-fg, var(--line));
}
.embedding-probe[data-state="failed"] {
  border-color: var(--tone-warn-fg, var(--line));
}
.embedding-probe-scope {
  color: var(--muted);
  font-size: 0.8125rem;
}
@media (prefers-reduced-motion: reduce) {
  * {
    transition: none !important;
  }
}
</style>
