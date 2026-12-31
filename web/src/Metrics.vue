<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed} from 'vue'
import Icon from './Icon.vue'
import {type Report,money,pct,pp,excess,drawdowns,limit,dollars,costs} from './research'
const props=defineProps<{report:Report}>()
defineEmits<{info:[]}>()
function line(values:number[]){
  const lo=Math.min(...values),span=Math.max(...values)-lo||1
  const n=Math.min(values.length,66)
  return Array.from({length:n},(_,i)=>{
    const v=values[Math.round(i*(values.length-1)/(n-1))]
    return (i?'L':'M')+(100*i/(n-1)).toFixed(1)+' '+(34-30*(v-lo)/span).toFixed(2)
  }).join(' ')
}
const cards=computed(()=>{
  const r=props.report,p=r.backtest,{ensemble:a,equal:b}=p.strategies,m=a.metrics,diff=excess(p)
  const charges=[m,r.stress["2"],r.stress["3"]].map(costs)
  return [
    {name:'回测净盈亏 · '+marketInfo.currency,value:dollars(m.final_usd-a.nav[0]),detail:'净收益 '+pct(m.net_return,true),line:line(a.nav),color:m.net_return<0?'coral':'ice'},
    {name:'超额收益',value:pp(diff),unit:diff==null?'':'个百分点',detail:diff==null?'冻结或无成交，不可比':'等权 '+pct(b.metrics.net_return,true),
      line:diff==null?'':line(a.nav.map((v,i)=>v/a.nav[0]-b.nav[i]/b.nav[0])), color:diff!=null&&diff<0?'coral':'aqua'},
    {name:'最大回撤',value:pct(m.max_drawdown),detail:'冻结线 '+pct(limit(r)).replace('.00%','%'),line:line(drawdowns(a.nav).map(x=>-x)),color:'coral'},
    {name:'三倍成本净收益',value:pct(r.stress["3"].net_return,true),detail:'常规成本 $'+money(costs(m)),
      bars:charges.map(x=>x/Math.max(1,...charges)),color:r.stress["3"].net_return<0?'coral':'mint'}
  ]
})
</script>
<template>
<div class="stats">
  <section v-for="(k,i) in cards" :key="k.name" class="card kpi" :class="k.color">
    <button class="explain" @click="$emit('info')" :aria-label="k.name+'计算口径'">{{k.name}} <Icon name="help"/></button>
    <b :class="{long:k.value.length>12}">{{k.value}}<small v-if="k.unit"> {{k.unit}}</small></b>
    <span>{{k.detail}}</span>
    <svg viewBox="0 0 100 40" class="spark" aria-hidden="true">
      <defs><linearGradient :id="'fill'+i" x2="0%" y2="100%"><stop stop-color="currentColor" :stop-opacity="k.bars?1:.55"/><stop offset="100%" stop-color="currentColor" :stop-opacity="k.bars?.32:0"/></linearGradient></defs>
      <g v-if="k.line"><path :d="k.line+'L100 40H0Z'" :fill="'url(#fill'+i+')'"/><path :d="k.line" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linejoin="round"/></g>
      <rect v-for="(v,j) in k.bars" :key="j" :x="40+j*21" :y="40-v*38" width="13" :height="v*38" :fill="'url(#fill'+i+')'"/>
    </svg>
  </section>
</div></template>
