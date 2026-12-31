<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {ref,onMounted} from 'vue'
import Drawer from './Drawer.vue'
import {type Api,type Trace,type Refusal,pct,when} from './research'
const props=defineProps<{api:Api;rid:string;event:Refusal;fallback:string}>()
defineEmits<{close:[]}>()
const trace=ref<Trace>(),error=ref('')
async function load(){
  error.value=''
  const e=props.event
  try{trace.value=await props.api<Trace>("predictions/"+[props.rid,e.decision,e.symbol||props.fallback].join("-")+"/trace")}
  catch(e){error.value=String(e)}
}
onMounted(load)
</script>
<template>
<Drawer title="预测与决策追溯" @close="$emit('close')">
<p>{{event.decision}} 决策　{{event.day}} 执行　{{event.symbol||'全组合 · 首只标的输入示例'}}</p>
<p v-if="event.reason" class="alert">{{event.reason}}</p>
<p v-if="error" role="alert">{{error}} <button class="plain" @click="load">重试</button></p>
<template v-else-if="trace">
<h3>{{trace.raw.symbol}} · {{trace.prediction.model}}</h3>
<p>数据可见时间 {{when(trace.prediction.as_of)}}　{{trace.decision?.reason}}</p>
<div class="facts"><span>上行概率<b>{{pct(trace.prediction.probability)}}</b></span><span>预期收益<b>{{pct(trace.prediction.expected_return,true)}}</b></span><span>实际收益<b>{{trace.prediction.observed_return==null?'待到期核验':pct(trace.prediction.observed_return,true)}}</b></span></div>
<p v-if="trace.prediction.ready_at">标签可见时间 {{when(trace.prediction.ready_at)}}</p>
<h3>决策日行情 · {{marketInfo.currency}}</h3>
<div class="scroll"><table><thead><tr><th>标的</th><th>开盘</th><th>最高</th><th>最低</th><th>收盘</th><th>成交量</th></tr></thead>
<tbody><tr><td>{{trace.raw.symbol}}</td><td>{{trace.raw.open}}</td><td>{{trace.raw.high}}</td><td>{{trace.raw.low}}</td><td>{{trace.raw.close}}</td><td>{{trace.raw.volume.toLocaleString()}}</td></tr></tbody></table></div>
<details><summary>查看决策日特征</summary>
<div class="scroll"><table><thead><tr><th>特征</th><th>输入值</th></tr></thead><tbody><tr v-for="(val,key) in trace.factors" :key="key"><td>{{key}}</td><td>{{typeof val==='number'?val.toFixed(6):val}}</td></tr></tbody></table></div>
</details></template>
<p v-else>正在读取决策证据…</p>
</Drawer>
</template>
