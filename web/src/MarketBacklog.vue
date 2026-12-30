<script setup lang="ts">
import type {Backlog} from './modelMetrics'
import {when} from './research'
defineProps<{plan:Backlog}>()
</script>
<template>
 <div class="market-backlog">
  <span>下一交易日 {{plan.next_day}} · <b :data-emphasis="plan.missing||plan.state==='证据冲突'?'critical':plan.pending?'caution':'info'">{{plan.state}}</b></span>
  <span>收盘核验时间 {{when(plan.deadline)}}</span>
  <template v-if="plan.pending">
   <span>截至 {{plan.through}}，待推进 {{plan.pending}} 日，完整批次已登记 {{plan.received_days}} 日，待补 <b :data-emphasis="plan.missing_days?'critical':'healthy'">{{plan.missing_days}} 日</b></span>
   <span v-if="plan.free_daily">Market History 免费量价
    <b v-if="plan.free_daily.expected" :data-emphasis="plan.free_daily.rows===plan.free_daily.expected?'healthy':'caution'">{{plan.free_daily.rows}} / {{plan.free_daily.expected}} 条</b>
    · {{plan.free_daily.note}}<template v-if="plan.free_daily.next_check"> · 下次核验 {{when(plan.free_daily.next_check)}}</template>
   </span>
   <span v-if="plan.first_missing">最早缺口 {{plan.first_missing}} · 按交易日顺序补采，补录不计入及时行情</span>
   <span v-if="plan.repair_blockers.length">原归档补采受限 · {{plan.repair_blockers.join(' · ')}}　<a class="link" href="#/data-center">查看来源授权</a></span>
  </template>
  <span v-if="plan.gpu_research"><b :data-emphasis="plan.gpu_research.state==='waiting'?'caution':'info'">V5 GPU 自动训练</b> · {{plan.gpu_research.note}}</span>
 </div>
</template>
<style scoped>
.market-backlog{display:flex;flex-wrap:wrap;gap:6px 18px;margin:10px 0;font-size:13px;line-height:1.6}
</style>
