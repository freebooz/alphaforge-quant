<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {chartTheme,chartInk} from "./chartTheme"
import {computed,onMounted,onBeforeUnmount,ref,watch} from "vue";
import {init,use,type ECharts, graphic} from "echarts/core";
import {LineChart} from "echarts/charts";
import {GridComponent,TooltipComponent} from "echarts/components";
import {CanvasRenderer} from "echarts/renderers";
import {comparable,names,money,type Period} from "./research";
import Icon from "./Icon.vue";
use([LineChart,GridComponent,TooltipComponent,CanvasRenderer]);
const props=defineProps<{period:Period;more?:boolean;focus?:string;labels?:Record<string,string>}>();
const label=(key:string)=>props.labels?.[key]??names[key]
const box=ref<HTMLElement>();
const range=ref(0),hidden=ref<string[]>([]);
const dates=computed(()=>props.period.dates.slice(-range.value));
const ink=chartInk()
const series=computed(()=>[
  {key:props.focus||"ensemble",color:ink.strategy},
  {key:"equal",color:ink.benchmark},{key:"spy",color:ink.alternative}
].filter((s,i)=>!i||comparable(props.period,s.key)));
function toggle(key:string){
  hidden.value=hidden.value.includes(key)?hidden.value.filter(k=>k!==key):
  hidden.value.length < series.value.length-1 ? [...hidden.value,key] : [];
}
let chart:ECharts|undefined, observer:ResizeObserver;
function draw(){
  if(!box.value?.clientWidth||!box.value.clientHeight)return;
  const entering = !chart && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  chart??=init(box.value,chartTheme());
  chart.resize();
  const w=box.value.clientWidth, h=box.value.clientHeight;
  const fontSize=w>500?14:13;
  const line={lineStyle:{color:ink.grid,type:"dashed"}};
  chart.setOption({
    animation:entering,animationDuration:160,animationEasing:"cubicOut",animationDurationUpdate:0,
    grid:{left:w<500?45:54,right:36,top:12,bottom:27},
    tooltip:{trigger:"axis",confine:true,renderMode:"richText",valueFormatter:(v:number)=>"$"+money(v)},
    xAxis:{type:"category",boundaryGap:false,data:dates.value,axisTick:{show:false},axisLine:{show:false},splitLine:{show:true,...line},
      axisLabel:{color:ink.axis,fontSize,showMinLabel:true,showMaxLabel:true,hideOverlap:true,
        interval:Math.ceil(dates.value.length / Math.max(2,Math.floor((w-70)/95)))-1,
        formatter:(d:string)=>dates.value.length<=126?d.slice(5):d.slice(0,7)}},
    yAxis:{type:"value",scale:true,splitNumber:h<170?3:5,splitLine:line,axisLabel:{color:ink.axis,fontSize,
      formatter:(x:number)=>Math.abs(x)>=1000?+(x/1000).toFixed(2)+"k":x}},
    series:series.value.map(({key,color},i)=>hidden.value.includes(key)?null:{
      type:"line",name:label(key),z:5-i,data:props.period.strategies[key].nav.slice(-range.value),
      showSymbol:false,symbol:"circle",symbolSize:6,itemStyle:{color},
      lineStyle:{width:2,color,type:i===2?"dashed":"solid"},
      areaStyle:i?undefined:{color:new graphic.LinearGradient(0,0,0,1,[
        {offset:0,color:"#0fc7ff69"},{offset:.6,color:"#006dff32"},{offset:1,color:"#0065ff04"}])}
    }).filter(Boolean)
  },true);
}
onMounted(()=>{observer=new ResizeObserver(draw);observer.observe(box.value!);});
watch([range,hidden],draw);
watch(()=>[props.period,props.focus],()=>{hidden.value=[];range.value=0;draw();});
onBeforeUnmount(()=>{observer?.disconnect();chart?.dispose();});
</script>
<template>
<section class="card equity">
  <div class="top"><h2>{{more?'滚动样本外净值':'账户净值'}} <small>{{marketInfo.currency}}</small></h2>
    <div class="tabs" aria-label="曲线区间"><button v-for="[label,n] of ([['近 3 月',63],['近 1 年',252],['全部',0]] as const)" :key="n" v-show="n<period.dates.length" :aria-pressed="range===n" @click="range=n">{{label}}</button></div>
  </div>
  <div class="legend row"><button v-for="s in series" :key="s.key" :aria-pressed="!hidden.includes(s.key)" @click="toggle(s.key)"><i :style="{borderColor:s.color,borderStyle:s.key==='spy'?'dashed':'solid'}"/>{{label(s.key)}}</button></div>
  <div class="chart" ref="box" role="img" :aria-label="label(focus||'ensemble')+'与已成交基准的'+marketInfo.currency+'净值对比'"></div>
  <div class="top chart-foot"><span>{{dates[0]}} 至 {{dates.at(-1)}}　{{dates.length}} 个交易日</span><a v-if="more" class="link" href="#/backtest">查看回测 <Icon name="arrow"/></a></div>
</section>
</template>
