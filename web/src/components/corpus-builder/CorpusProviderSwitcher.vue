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
import type { ProviderProfile } from "../../api/system";
import { systemApi } from "../../api/system";
import { useI18nStore } from "../../stores/i18n";
const props = withDefaults(
  defineProps<{
    profiles: ProviderProfile[];
    activeProfileId: string;
    activeModel?: string;
    disabled?: boolean;
    history?: Array<{
      at?: string;
      provider_profile_id?: string;
      provider?: string;
      model?: string;
      metadata_completed?: number;
      note?: string;
    }>;
  }>(),
  { activeModel: "", disabled: false, history: () => [] },
);
const emit = defineEmits<{ change: [profileId: string, model: string] }>();
const i18n = useI18nStore();
const selectedId = ref("");
const model = ref("");
const models = ref<string[]>([]);
const loading = ref(false);
const error = ref("");
const selected = computed(() => props.profiles.find((p) => p.id === selectedId.value) || null);
watch(
  () => [props.activeProfileId, props.activeModel] as const,
  ([id, m]) => {
    selectedId.value = id;
    model.value = m || String(props.profiles.find((p) => p.id === id)?.model || "");
    void loadModels();
  },
  { immediate: true },
);
async function loadModels() {
  models.value = [];
  error.value = "";
  const p = selected.value;
  if (!p) return;
  loading.value = true;
  try {
    const result = await systemApi.researcherProviderStatus({
      id: p.id,
      type: p.type,
      base_url: p.base_url,
    });
    models.value = (result.models || []).map((x) => String(x.name || "")).filter(Boolean);
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    loading.value = false;
  }
}
async function profileChanged() {
  const p = selected.value;
  model.value = String(p?.model || "");
  await loadModels();
}
function apply() {
  if (selectedId.value) emit("change", selectedId.value, model.value.trim());
}
</script>
<template>
  <section class="provider-switcher" aria-labelledby="corpus-provider-switcher-title">
    <p class="sr-only" aria-live="polite">
      {{ i18n.tf("pdf_corpus.active_enrichment_model", { model: activeModel || "—" }) }}
    </p>
    <div class="provider-switcher-copy">
      <span class="eyebrow">{{ i18n.t("pdf_corpus.live_enrichment") }}</span
      ><b id="corpus-provider-switcher-title">{{ i18n.t("pdf_corpus.enrichment_profile_model") }}</b
      ><span>{{ i18n.t("pdf_corpus.enrichment_profile_model_help") }}</span>
    </div>
    <div class="switch-controls">
      <label
        ><span>{{ i18n.t("pdf_corpus.provider_profile") }}</span
        ><select
          v-model="selectedId"
          class="control"
          :disabled="disabled || !profiles.length"
          @change="profileChanged"
        >
          <option v-for="profile in profiles" :key="profile.id" :value="profile.id">
            {{ profile.name || profile.id }}
          </option>
        </select></label
      ><label
        ><span>{{ i18n.t("pdf_corpus.model_for_new_tasks") }}</span
        ><input
          v-model="model"
          class="control"
          :list="`live-models-${selectedId}`"
          :disabled="disabled"
          :placeholder="
            loading
              ? i18n.t('pdf_corpus.loading_models')
              : i18n.t('pdf_corpus.custom_model_allowed')
          " /><datalist :id="`live-models-${selectedId}`">
          <option v-for="name in models" :key="name" :value="name" /></datalist></label
      ><button
        class="btn"
        type="button"
        :disabled="
          disabled ||
          !selectedId ||
          !model.trim() ||
          (selectedId === activeProfileId && model.trim() === activeModel)
        "
        @click="apply"
      >
        {{ i18n.t("pdf_corpus.apply_to_new_tasks") }}</button
      ><small v-if="error" role="status"
        >{{ i18n.t("pdf_corpus.model_discovery_failed_custom_ok") }} {{ error }}</small
      >
    </div>
    <details v-if="history.length > 1" class="provider-history">
      <summary>{{ i18n.t("pdf_corpus.provider_history") }}</summary>
      <ol>
        <li
          v-for="(item, index) in history.slice().reverse().slice(0, 8)"
          :key="`${item.at || index}-${item.provider_profile_id || index}`"
        >
          <b>{{ item.provider_profile_id || item.provider || "—" }}</b
          ><span v-if="item.model">{{ item.model }}</span
          ><span v-if="item.metadata_completed !== undefined">{{
            i18n.tf("pdf_corpus.profile_switched_after_records", { count: item.metadata_completed })
          }}</span>
        </li>
      </ol>
    </details>
  </section>
</template>
<style scoped>
.provider-switcher {
  display: grid;
  grid-template-columns: minmax(220px, 0.8fr) minmax(420px, 1.2fr) auto;
  align-items: center;
  gap: 14px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--card);
}
.provider-switcher-copy {
  display: grid;
  gap: 3px;
  min-width: 0;
}
.provider-switcher-copy > b {
  font-size: 0.9375rem;
}
.provider-switcher-copy > span:last-child,
.switch-controls small {
  color: var(--muted);
  font-size: 0.8125rem;
  line-height: 1.45;
}
.eyebrow {
  font-size: 0.8125rem;
  letter-spacing: 0.07em;
  text-transform: uppercase;
  color: var(--muted);
  font-weight: 800;
}
.switch-controls {
  display: grid;
  grid-template-columns: 1fr 1fr auto;
  gap: 8px;
  align-items: end;
}
.switch-controls label {
  display: grid;
  gap: 4px;
  font-size: 0.8125rem;
  font-weight: 750;
}
.switch-controls small {
  grid-column: 1/-1;
}
.provider-history {
  font-size: 0.8125rem;
}
.provider-history summary {
  min-height: 40px;
  display: flex;
  align-items: center;
  cursor: pointer;
  font-weight: 750;
}
.provider-history ol {
  position: absolute;
  z-index: 20;
  right: 18px;
  width: min(420px, calc(100vw - 36px));
  margin: 6px 0 0;
  padding: 12px 12px 12px 30px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--card);
  box-shadow: 0 14px 38px rgb(0 0 0/0.18);
}
.provider-history li {
  padding: 4px 0;
}
.provider-history li span {
  display: block;
  color: var(--muted);
}
.provider-switcher :is(select, input, button, summary):focus-visible {
  outline: 3px solid var(--accent);
  outline-offset: 2px;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
@media (max-width: 1000px) {
  .provider-switcher {
    grid-template-columns: 1fr;
  }
  .switch-controls {
    grid-template-columns: 1fr;
  }
  .provider-history ol {
    position: static;
    width: auto;
  }
}
</style>
