<script setup lang="ts">
import {computed} from 'vue'
import {type Report,pct,pp,gates,gateHint,limit,comparablePair} from './research'
import Icon from './Icon.vue'
const props=defineProps<{report:Report}>()
defineEmits<{profit:[];rules:[]}>()
const rows=computed(()=>{
  const r=props.report,d=r.diagnostics,dd=r.backtest.strategies.ensemble.metrics.max_drawdown
  return [
    ['账本一致性',r.reconciled?'已对平':'异常',r.reconciled],
    ['方向验证',d.direction_ok==null?'无记录':d.direction_ok?'已通过':d.hit_rate<=(d.majority_accuracy??0)?'未超过基线':'方向退化',d.direction_ok],
    ['回撤低于 '+pct(limit(r)).replace('.00%','%'),pct(dd),dd<limit(r)],
    ['95% 区间下界',comparablePair(r.backtest)?pp(r.interval.low)+' pp':'不可比',comparablePair(r.backtest)&&r.interval.low>0],
    ['真实前瞻',r.forward_days+' / 126 日',r.forward_days>=126],
  ] as const
})
</script>
<template>
<section class="card gate">
<div class="top"><h2>准入检查</h2><span class="badge" :class="['rejected','quarantined'].includes(report.gate.status)?'danger':'pending'"><i class="dot"/>{{gates[report.gate.status]||report.gate.status}}</span></div>
<div class="tests">
<div v-for="[label,value,ok] of rows" :key="label" :class="{fail:!ok}" :title="label==='真实前瞻'?'实验报告生成时登记的前瞻交易日，不含历史模拟。':undefined"><Icon :name="ok?'check':'warn'"/>{{label}}<b>{{value}}</b></div>
</div>
<div class="hint" :title="report.gate.reason">{{gateHint(report)}}</div>
<div class="top"><button class="link" @click="$emit('profit')">盈利分析 <Icon name="arrow"/></button><button class="link" @click="$emit('rules')">准入规则 <Icon name="arrow"/></button></div>
</section>
</template>
