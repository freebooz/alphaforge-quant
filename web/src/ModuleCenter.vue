<script setup lang="ts">
import { useNumber, timeNo } from "./display"
const numberOf = useNumber()
import {computed} from 'vue'
import {useActivity} from './workspaceActivity'
const activity=useActivity()
import Icon from './Icon.vue'
import {menuLabel} from './centers'
import type {Job,Report,Ops,GlobalRisk,Page} from './research'
const props=defineProps<{
 group:{label:string;icon:string;items:readonly (readonly [Page,string])[]}
 jobs:Job[];report?:Report;ops?:Ops;risk?:GlobalRisk
}>()
const status=computed(()=>{
 switch(props.group.icon){
  case 'data': return {label:'实验数据快照',value:props.report?timeNo(props.report.snapshot.snapshot,props.report.snapshot.created):'暂无',href:'#/snapshots'}
  case 'model': return {label:'训练任务',value:props.jobs.filter(j=>['queued','running'].includes(j.state)).length+' 项进行中',href:'#/jobs'}
  case 'chart': return {label:'组合研究',value:'查看日结与版本进度',href:'#/portfolio'}
  case 'wallet': return {label:'全局风险',value:props.risk?.frozen?'已停止':props.risk?'正常':'待核验',href:'#/risk'}
  default: return {label:'训练资源',value:props.ops?.training_concurrency==null?'待核验':props.ops.training_concurrency+' 个并发位',href:'#/resources'}
 }
})
const tone=computed(()=>{
 if(activity.status.value!=='已连接'||status.value.value==='待核验')return 'unknown'
 if(props.group.icon==='wallet')return props.risk?.frozen?'critical':'healthy'
 if(props.group.icon==='panel'&&props.ops?.training_concurrency===0)return 'caution'
 return 'info'
})
const descriptions:Record<string,string>={
 data:'管理市场、采集、行情质量与可复现的数据快照。',
 model:'从因子和样本开始，跟踪训练、版本与预测核验。',
 chart:'比较策略、复核历史证据，跟踪连续组合的日结和候选版本。模拟账户准入单独审核。',
 wallet:'查看模拟账户、交易计划、委托、对账与风险控制。',
 panel:'管理资源、审计记录和系统运行设置。'
}
const details:Record<string,string>={
 portfolio:'查看持仓、资金分配、前瞻配对与版本变化',
 runtime:'系统启停、中心调度、双 Agent、模拟账户与交易授权',
 market:'维护证券范围与市场规则',sources:'登记和检查数据来源',prices:'查看行情及事件',quality:'检查时序数据质量',snapshots:'管理冻结快照',
 factors:'研究可用因子',samples:'检查样本与标签',jobs:'提交并跟踪训练任务',models:'核对模型版本',forecast:'验证预测结果',
 strategy:'设置与比较交易策略',backtest:'检查历史回测',profit:'核对收益与成本',shadow:'跟踪影子运行',admission:'审查策略准入',
 account:'查看模拟账户',plan:'管理自动交易计划',signals:'核查信号与委托',journal:'查看成交与对账',risk:'检查全局风险',
 resources:'监测任务与资源',audit:'查看权限与审计',settings:'维护系统设置'
}
</script>
<template>
 <div class="module-center">
  <section class="card module-intro">
   <div><small>功能中心 / {{props.group.items.length-1}} 个工作区</small><h1>{{props.group.label}}</h1><p>{{descriptions[props.group.icon]}}</p></div>
   <a class="module-status" :href="status.href"><span>{{status.label}} <b :data-emphasis="tone">{{status.value}}</b></span><Icon name="right"/></a>
  </section>
  <h2 class="module-section-title">工作区</h2>
  <div class="module-grid">
   <a v-for="[id,title] in props.group.items.slice(1)" :key="id" class="card module-link" :href="'#/'+id">
    <span class="module-link-head"><Icon :name="props.group.icon"/><Icon name="right"/></span>
    <strong :title="title">{{menuLabel(id,title)}}</strong><small :title="details[id]">{{details[id]}}</small>
   </a>
  </div>
 </div>
</template>
