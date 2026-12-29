<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch } from "vue";
import { init, use, type ECharts } from "echarts/core";
import { LineChart } from "echarts/charts";
import {
  TooltipComponent,
  GridComponent,
  LegendComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
use([
  LineChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  CanvasRenderer,
]);
const props = defineProps<{
  days: string[];
  series: Record<string, number[]>;
  label?: string;
  precision?: number;
}>();
const box = ref<HTMLElement>();
let chart: ECharts | undefined, observer: ResizeObserver;
function draw() {
  if (!box.value?.clientWidth) return;
  chart ??= init(box.value);
  chart.resize();
  chart.setOption(
    {
      animation: false,
      color: ["#32d3e5", "#e7b75a", "#7b91ff"],
      tooltip: {
        trigger: "axis",
        confine: true,
        valueFormatter: (n: number) => n == null ? '—' : n.toFixed(props.precision ?? 2),
      },
      legend: { textStyle: { color: "#bdddf5" }, top: 6 },
      grid: { top: 54, bottom: 30, left: 75, right: 20 },
      xAxis: {
        data: props.days,
        type: "category",
        boundaryGap: false,
        axisLabel: { color: "#b6cfea", hideOverlap: true },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: "#b6cfea" },
        splitLine: { lineStyle: { color: "#224974" } },
      },
      series: Object.entries(props.series).map(([name, data]) => ({
        type: "line",
        name,
        data,
        showSymbol: data.length === 1,
      })),
    },
    true,
  );
}
onMounted(() => {
  observer = new ResizeObserver(draw);
  observer.observe(box.value!);
});
watch(() => props.series, draw);
onBeforeUnmount(() => {
  observer.disconnect();
  chart?.dispose();
});
</script>
<template>
  <div
    ref="box"
    role="img"
    :aria-label="label ?? '历史策略与基准对比'"
    style="height: 290px; min-width: 0"
  />
</template>
