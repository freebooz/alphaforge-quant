<script setup lang="ts">
import {computed,ref} from 'vue'
import type {BusinessFlow} from './runtime'
import {when} from './research'
const props=defineProps<{flow:BusinessFlow; offline:boolean}>()
const selected=ref('')
const active=computed(()=>props.flow.stages.find(s=>s.key===selected.value)
  ?? props.flow.stages.find(s=>s.status==='fault')
  ?? props.flow.stages.find(s=>s.status==='waiting') ?? props.flow.stages[0])
const labels={ok:'已核验',fault:'需复核',waiting:'等待条件',paused:'已暂停',running:'运行中'}
</script>

<template>
 <div class="business-flow" aria-label="业务流程实时诊断" v-if="active">
  <div class="line">
   <strong>业务流程</strong>
   <span :class="flow.faults?'fault':flow.blocked?'waiting':'ok'">{{offline?'推送中断 · 上次观测':flow.blocked+' 项待处理 · '+flow.faults+' 项异常'}}</span>
   <span v-if="flow.continuous_seconds!=null">连续健康 {{Math.floor(flow.continuous_seconds/3600)}} 小时 {{Math.floor(flow.continuous_seconds%3600/60)}} 分</span>
   <span v-if="flow.next_collection">下次补采 {{when(flow.next_collection)}}</span>
  </div>
  <div class="stage-list" role="group" aria-label="选择环节查看原因">
   <a v-for="s in flow.stages" :key="s.key" :href="'#/'+s.page" :class="s.status"
      :title="s.name+' · '+labels[s.status]+' · '+s.detail" :data-selected="s.key===active.key"
      @focus="selected=s.key" @mouseenter="selected=s.key">
     <span>{{s.name}}</span><b>{{s.value}}</b>
   </a>
  </div>
  <div class="diagnosis"><strong :class="active.status">{{active.name}} · {{labels[active.status]}}</strong>
    <span>{{active.detail}}</span><a class="wf-nav" :href="'#/'+active.page">查看详情 ›</a></div>
 </div>
</template>

<style scoped>
.business-flow{display:grid;gap:7px;padding:10px var(--dq-card-padding);min-width:0;background:var(--panel);border-radius:8px;color:#c5dbfa;grid-template-columns:minmax(0,1fr)}
.line,.diagnosis{display:flex;align-items:center;gap:5px 16px;flex-wrap:wrap;min-width:0}
.line strong,.stage-list span{color:#dceafb}
.line span:last-child:not(:nth-child(2)),.diagnosis a{margin-left:auto}
.stage-list{display:grid;grid-auto-flow:column;grid-auto-columns:minmax(94px,1fr);gap:4px;overflow-x:auto;padding-bottom:3px}
.terminal .stage-list a{text-decoration:none;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;height:auto;min-width:0;white-space:nowrap;padding:6px 3px;background:#112941;border:1px solid #29435f;border-radius:5px;line-height:1.35}
.terminal .stage-list a[data-selected=true],.terminal .stage-list a:hover,.terminal .stage-list a:focus-visible{border-color:currentColor;background:#183957}
.stage-list b,.stage-list span{font-size:10pt}
.business-flow .ok,.business-flow .running{color:#8be8c7}
.business-flow .waiting{color:#ffda96}
.business-flow .paused{color:#adc4dd}
.business-flow .fault{color:#ffafba}
.diagnosis{gap:6px 12px}.diagnosis span{overflow-wrap:anywhere;flex:1 1 280px}.diagnosis a{color:var(--ice)}
</style>
