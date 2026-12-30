<script setup lang="ts">
import {chartTheme,chartInk} from "./chartTheme"
import { ref, onMounted, onBeforeUnmount, watch } from "vue";
import { init, use, type ECharts } from "echarts/core";
import { LineChart,BarChart } from "echarts/charts";
import {
  TooltipComponent,
  GridComponent,
  LegendComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
use([
  LineChart, BarChart,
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
  bars?:boolean;
  markers?:Record<string,string>;
}>();
const emit=defineEmits<{inspect:[day:string]}>()
const box = ref<HTMLElement>();
let chart: ECharts | undefined, observer: ResizeObserver;
function draw() {
  if (!box.value?.clientWidth) return;
  if(!chart){
    chart=init(box.value,chartTheme())
    chart.on("click",event=>{if(props.markers?.[event.name])emit('inspect',event.name)})
  }
  chart.resize();
  const ink=chartInk()
  chart.setOption(
    {
      animation: false,
      ...(props.label?.includes('回撤')?{color:[ink.drawdown]}:{}),
      tooltip: {
        trigger: "axis",renderMode:"richText",
        confine: true,
        valueFormatter: (n: number) => n == null ? '—' : n.toFixed(props.precision ?? 2),
      },
      legend: { type:"scroll", top: 6 },
      grid: { top: 54, bottom: 30, left: 75, right: 44 },
      xAxis: {
        data: props.days,
        type: "category",
        boundaryGap: !!props.bars,
        axisLabel: { color: ink.axis, hideOverlap: true },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: ink.axis },
        splitLine: { lineStyle: { color: ink.grid } },
      },
      series: Object.entries(props.series).map(([name, data],line) => ({
        type: props.bars?"bar":"line",
        name,
        data: props.markers&&line===0?data.map((value,i)=>{
          const label=props.markers?.[props.days[i]]
          const color=value<0?ink.negative:ink.positive
          return {value,symbolSize:label?10:data.length===1?6:0,itemStyle:label?{color:ink.warning}:props.bars?{color}:undefined,
                  label:label?{show:true,formatter:label,color:ink.warning,position:'top',fontSize:14}:undefined}
        }):data,
        labelLayout:{hideOverlap:true},
        showSymbol:!!props.markers&&line===0||data.length===1,
      })),
    },
    true,
  );
}
onMounted(() => {
  observer = new ResizeObserver(draw);
  observer.observe(box.value!);
});
watch([() => props.series,()=>props.markers,()=>props.days,()=>props.bars,()=>props.label], draw);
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
