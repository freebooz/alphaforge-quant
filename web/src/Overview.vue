<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {ref,computed} from 'vue'
import {type Job,type Report,limit,names,money,pct,pp,excess,tone,segments,comparablePair} from './research'
import JobsTable from './JobsTable.vue'
import Icon from './Icon.vue'
import Drawer from './Drawer.vue'
import EquityChart from './EquityChart.vue'
import Gate from './Gate.vue'
import Metrics from './Metrics.vue'
const props=defineProps<{report:Report;jobs:Job[];wall:boolean}>()
defineEmits<{open:[id:string];profit:[];rules:[]}>()
const tab=ref(0),filter=ref(0),segment=ref(-1),strategy=ref('')
const rows=computed(()=>segments(props.report))
const current=computed(()=>rows.value[segment.value])
const count=computed(()=>rows.value.slice(0,-1).filter(v=>v.diff!=null&&v.diff>0).length)
const pool=computed(()=>{
 const {backtest:b,paper:p}=props.report
 return ['ensemble','tcn','lightgbm','momentum'].map(key=>{
   const a=b.strategies[key].metrics,z=p.strategies[key].metrics
   return {key,a,z,back:excess(b,key),paper:excess(p,key)}
 }).filter(({a,z,back,paper})=>{
   if(filter.value===1)return a.net_return>0&&z.net_return>0
   if(filter.value===2)return (back??0)>0&&(paper??0)>0
   if(filter.value===3)return Math.max(a.max_drawdown,z.max_drawdown)<limit(props.report)
   return true
 })
})
</script>
<template>
<Metrics :report="report" @info="$emit('profit')"/>
<div class="main-split">
  <EquityChart :period="report.backtest" more/>
  <Gate :report="report" @profit="$emit('profit')" @rules="$emit('rules')"/>
</div>
<section class="card split-table">
<div class="top">
<h2>{{['分段表现','策略筛选','近期实验'][tab]}}</h2>
<div class="tabs"><button v-for="(item,i) of ['收益验证','策略筛选','近期实验']" :key="i" :aria-pressed="tab===i" @click="tab=i">{{item}}</button></div>
</div>
<template v-if="tab===0">
<div class="scroll"><table>
<thead><tr><th>阶段</th><th>样本外区间</th><th>净盈亏 ({{marketInfo.currency}})</th><th>净收益</th><th>同池等权</th><th>超额 (pp)</th><th>区间回撤</th><th>操作</th></tr></thead>
<tbody><tr v-for="(s,i) in rows" :key="i">
<td>{{s.title}}</td><td>{{s.first}} 至 {{s.last}}</td>
<td :class="tone(s.gain)">{{s.gain>0?'+':''}}{{money(s.gain)}}</td><td class="af-number">{{pct(s.net,true)}}</td>
<td>{{s.equal==null?'不可比':pct(s.equal,true)}}</td><td :class="tone(s.diff)">{{pp(s.diff)}}</td><td class="af-number">{{pct(s.dd)}}</td>
<td><button class="link" @click="segment=i">查看 <Icon name="right"/></button></td></tr></tbody></table></div>
<div class="top footnote"><small>{{comparablePair(report.backtest)?(rows.length-1)+' 段回测中有 '+count+' 段跑赢等权':'组合冻结或无成交，回测超额不可比'}}，历史模拟独立计算。</small><button class="link" @click="$emit('profit')">计算口径 <Icon name="help"/></button></div>
</template>
<template v-else-if="tab===1">
<div class="scroll"><table>
<thead><tr><th><select aria-label="筛选策略" v-model="filter"><option v-for="(item,i) in ['全部策略','两期盈利','两期跑赢等权','两期回撤低于冻结线']" :key="i" :value="i">{{item}}</option></select></th><th>回测净收益</th><th>回测超额 (pp)</th><th>回测回撤</th><th>模拟净收益</th><th>模拟超额 (pp)</th><th>模拟回撤</th><th>操作</th></tr></thead>
<tbody><tr v-for="s in pool" :key="s.key"><td>{{names[s.key]}}</td><td :class="tone(s.a.net_return)">{{pct(s.a.net_return,true)}}</td><td class="af-number">{{pp(s.back)}}</td><td class="af-number">{{pct(s.a.max_drawdown)}}</td><td :class="tone(s.z.net_return)">{{pct(s.z.net_return,true)}}</td><td class="af-number">{{pp(s.paper)}}</td><td class="af-number">{{pct(s.z.max_drawdown)}}</td><td><button class="link" @click="strategy=s.key">曲线 ›</button></td></tr></tbody>
</table></div><p v-if="!pool.length">没有同时满足条件的策略。</p>
</template>
<JobsTable v-else :jobs="jobs.slice(0,4)" :rid="report.run_id" @open="$emit('open',$event)"/>
</section>
<Drawer v-if="current" :title="current.title" @close="segment=-1">
<p>{{current.first}} 至 {{current.last}}</p>
<div class="facts"><span>期初净值<b>${{money(current.initial)}}</b></span><span>期末净值<b>${{money(current.nav.at(-1)!)}}</b></span><span>净收益<b>{{pct(current.net,true)}}</b></span><span>区间回撤<b>{{pct(current.dd)}}</b></span></div>
<p>{{segment===rows.length-1?'历史模拟使用独立本金，不计入回测和真实前瞻。':'区间首日承接上一交易日净值，第一段从初始本金起算。'}}</p>
<a :href="segment===rows.length-1?'#/journal':'#/backtest'" class="link" @click="segment=-1">查看完整区间 <Icon name="arrow"/></a>
</Drawer>
<Drawer v-if="strategy" :title="names[strategy]+' · 收益对比'" @close="strategy=''">
<h3>滚动回测</h3><EquityChart :period="report.backtest" :focus="strategy"/>
<h3>独立历史模拟</h3><EquityChart :period="report.paper" :focus="strategy"/>
</Drawer>
</template>
