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
import { computed, ref } from "vue";
import { recordPresenters } from "../../domain/sharedRecordPresenters";
import { useI18nStore } from "../../stores/i18n";
import AppIcon from "../AppIcon.vue";
import UiLoadingState from "../ui/UiLoadingState.vue";

// The dashboard metric carousel pages through the work charts (rankings and
// share pies). The pager and the dot strip only mean something when the charts
// hold data: on an empty corpus every chart renders the same "no works" note,
// and a "1 / 5" pager over that reads like broken pagination. The view owns
// the selected index and persists it; the component owns the interactions.
const props = defineProps<{
  /** Charts to page through, in display order. */
  metrics: Record<string, unknown>[];
  /** Index of the chart currently shown. */
  activeIndex: number;
  /** True while the dashboard's first read is still in flight. */
  loading: boolean;
}>();
const emit = defineEmits<{
  step: [delta: number];
  select: [index: number];
  "body-click": [event: MouseEvent];
}>();

const i18n = useI18nStore();
const dotEls = ref<HTMLButtonElement[]>([]);

const activeMetric = computed(
  () => props.metrics[props.activeIndex] as Record<string, unknown> | undefined,
);
const hasValues = computed(() =>
  props.metrics.some(
    (metric) => Array.isArray(metric.values) && (metric.values as unknown[]).length > 0,
  ),
);
// Paging only means something once the charts hold data and the first read
// has landed: the pager, the arrows and the dots all stand down otherwise.
const canPage = computed(() => !props.loading && props.metrics.length > 0 && hasValues.value);
const title = computed(() => {
  if (props.loading) return i18n.t("ui.loading");
  const metricTitle = activeMetric.value?.title;
  return metricTitle ? String(metricTitle) : "";
});
const bodyHtml = computed(() =>
  activeMetric.value ? recordPresenters.dashboardMetricBody(activeMetric.value) : "",
);

function onDotKeydown(event: KeyboardEvent) {
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const count = props.metrics.length;
  let next = props.activeIndex;
  if (event.key === "Home") next = 0;
  else if (event.key === "End") next = count - 1;
  else next = (props.activeIndex + (event.key === "ArrowRight" ? 1 : -1) + count) % count;
  emit("select", next);
  queueMicrotask(() => dotEls.value[next]?.focus());
}
</script>

<template>
  <article
    class="card dashboard-average-card dashboard-metric-carousel"
    aria-roledescription="carousel"
  >
    <div class="dashboard-metric-head">
      <div class="dashboard-card-title">
        <span class="dashboard-title-icon"><AppIcon name="chart" /></span>
        <b>{{ title }}</b>
      </div>
      <div class="dashboard-metric-controls">
        <button
          class="dashboard-metric-arrow"
          id="dashMetricPrev"
          type="button"
          :aria-label="i18n.t('dashboard.previous_chart')"
          :disabled="!canPage"
          @click="emit('step', -1)"
          v-text="'←'"
        ></button>
        <span>
          {{ canPage ? `${activeIndex + 1} / ${metrics.length}` : "—" }}
        </span>
        <button
          class="dashboard-metric-arrow"
          id="dashMetricNext"
          type="button"
          :aria-label="i18n.t('dashboard.next_chart')"
          :disabled="!canPage"
          @click="emit('step', 1)"
          v-text="'→'"
        ></button>
      </div>
    </div>
    <UiLoadingState v-if="loading" variant="status" :label="i18n.t('ui.loading')" />
    <div
      v-else
      class="dashboard-metric-body"
      v-html="bodyHtml"
      @click="emit('body-click', $event)"
    ></div>
    <div
      v-if="canPage"
      class="dashboard-metric-dots"
      role="tablist"
      :aria-label="i18n.t('dashboard.work_charts')"
    >
      <button
        v-for="(metric, index) in metrics"
        :key="String(metric.id)"
        ref="dotEls"
        type="button"
        role="tab"
        :data-dashboard-metric="index"
        :class="{ active: index === activeIndex }"
        :aria-label="String(metric.title)"
        :aria-selected="index === activeIndex"
        :tabindex="index === activeIndex ? 0 : -1"
        @click="emit('select', index)"
        @keydown="onDotKeydown"
      ></button>
    </div>
  </article>
</template>
