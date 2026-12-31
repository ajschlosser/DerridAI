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

import type { Meta, StoryObj } from "@storybook/vue3-vite";
import DashboardMetricCarousel from "./DashboardMetricCarousel.vue";

function barChart(id: string, title: string, values: { key: string; value: number }[]) {
  return {
    id,
    type: "bars",
    title,
    values,
    format: (value: number) => Number(value).toLocaleString(),
  };
}

const works = [
  { key: "Of Grammatology", value: 1240 },
  { key: "Of Hospitality", value: 860 },
  { key: "Glas", value: 610 },
];

const meta = {
  title: "Dashboard/Metric Carousel",
  component: DashboardMetricCarousel,
  args: {
    metrics: [
      barChart("average", "Top 5 works by average record length", works),
      barChart("words", "Top 5 works by total words", works),
      barChart("records", "Top 5 works by record count", works),
    ],
    activeIndex: 0,
    loading: false,
  },
} satisfies Meta<typeof DashboardMetricCarousel>;
export default meta;
type Story = StoryObj<typeof meta>;

export const WithData: Story = {};
export const EmptyCorpus: Story = {
  // An empty corpus still builds the five chart definitions, but every chart
  // is empty; the pager and dots must stand down instead of paging through
  // nothing.
  args: {
    metrics: [
      barChart("average", "Top 5 works by average record length", []),
      barChart("words", "Top 5 works by total words", []),
      barChart("records", "Top 5 works by record count", []),
    ],
  },
};
export const Loading: Story = { args: { loading: true } };
