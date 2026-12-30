<script setup lang="ts">
import {computed,ref,shallowRef,watch} from 'vue'
import type {Api,Job} from './research'
import type {Epoch} from './modelMetrics'
import HistoricalPlot from './HistoricalPlot.vue'
import {useNumber} from './display'
const numberOf=useNumber()
const props=defineProps<{api:Api;job?:Job}>()
const opened=ref(false),error=ref(''),busy=ref(false),segment=ref(0),mode=ref('loss')
const epochs=shallowRef<Epoch[]>([])
// Completed attempts are immutable. Never join curves across folds, restarts or missing steps.
watch([opened,()=>props.job?.id],async([show,id],_,cleanup)=>{
  epochs.value=[];segment.value=0;error.value='';busy.value=false
  if(!show||!id)return
  const request=new AbortController()
  cleanup(()=>request.abort())
  busy.value=true
  try{
    const result=await props.api<{id:string;epochs:Epoch[]}>('model-center/training/'+encodeURIComponent(id)+'/metrics',{
      signal:AbortSignal.any([request.signal,AbortSignal.timeout(15000)])})
    if(!request.signal.aborted&&result.id===id)epochs.value=result.epochs
  }catch{if(!request.signal.aborted)error.value='训练记录读取失败，请收起后重试。'}
  finally{if(!request.signal.aborted)busy.value=false}
})
const segments=computed(()=>{
 const groups:Epoch[][]=[]
 for(const e of epochs.value){
  const prev=groups.at(-1)?.at(-1)
  if(!prev||prev.fold!==e.fold||prev.network!==e.network||prev.device!==e.device||
     prev.epochs!==e.epochs||prev.step+1!==e.step||prev.epoch+1!==e.epoch)groups.push([])
  groups.at(-1)!.push(e)
 }
 return groups
})
const rows=computed(()=>segments.value[segment.value]||[])
const curves=computed(()=>{
 const lines:Record<string,number[]>={}
 function add(label:string,key:keyof Epoch){
  const values=rows.value.map(e=>e[key])
  if(values.length&&values.every(Number.isFinite))lines[label]=values as number[]
 }
 if(mode.value==='loss'){add('训练损失','training');add('验证损失','validation')}
 else if(mode.value==='memory'){add('进程内存 MiB','memory_mb');add('显存 MiB','gpu_mb')}
 else add('样本 / 秒','samples_per_second')
 return lines
})
</script>
<template>
 <details v-if="job" class="card replay" @toggle="opened=($event.target as HTMLDetailsElement).open">
  <summary>训练历史与资源回放 · {{numberOf(job.id)}}</summary>
  <p v-if="busy">读取封存轮次…</p>
  <p v-else-if="error" role="alert">{{error}}</p>
  <p v-else-if="!epochs.length">此实验未留存逐轮遥测，无法回放训练资源。</p>
  <template v-else-if="opened">
   <div class="row">
    <label>训练分段 <select v-model.number="segment">
     <option v-for="(g,i) in segments" :key="i" :value="i">{{i+1}} · {{g[0].fold}} · {{g[0].network}} · {{g[0].device}}</option>
    </select></label>
    <label>历史曲线 <select v-model="mode">
     <option value="loss">收敛</option><option value="memory">资源</option><option value="speed">吞吐</option>
    </select></label>
    <small>最近 {{epochs.length}} 轮记录 · 最多 800 轮 · 分段展示</small>
   </div>
   <HistoricalPlot v-if="Object.keys(curves).length" :days="rows.map(e=>'第 '+e.epoch+' 轮')" :series="curves" :precision="mode==='loss'?6:2" label="训练历史回放"/>
   <p v-else>本段缺少完整读数。</p>
  </template>
 </details>
</template>
<style scoped>
.replay summary{cursor:pointer;overflow-wrap:anywhere}
.replay label,.replay select{max-width:100%;min-width:0}
</style>
