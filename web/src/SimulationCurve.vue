<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { computed,ref } from 'vue'
import { decimal,pct } from './research'
import type { Period } from './simulation-feed'
import HistoricalPlot from './HistoricalPlot.vue'
const props=defineProps<{data:Period;intraday:boolean}>()
const emit=defineEmits<{inspect:[value:Record<string,unknown>]}>()
const tabs={gain:'收益率',nav:'净资产',profit:'当日盈亏',drawdown:'回撤',excess:'超额收益',exposure:'仓位',cost:'累计成本'}
const metric=ref<keyof typeof tabs>('gain')
const stats=computed(()=>props.data.performance)
const series=computed(()=>{
 const key=metric.value
 const currency=key==='nav'||key==='profit'||key==='cost'
 const lines:Record<string,number[]>={}
 if((key!=='excess'||props.data.benchmark)&&props.data.curve.every(v=>v[key]!=null))
  lines[tabs[key]+(currency?'（'+marketInfo.currency+'）':'（%）')]=props.data.curve.map(v=>currency?v[key]!/100:v[key]!*100)
 if(key==='gain'&&props.data.benchmark)
  lines[marketInfo.benchmark]=props.data.curve.map(v=>v.benchmark!*100)
 return lines
})
const eventTypes:Record<string,string>={CONTROL:'控制',DEPOSIT:'入金',WITHDRAWAL:'出金',ROTATION:'切换',DIVIDEND_RECEIVABLE:'分红',SPLIT:'拆股',RENAME:'更名',HALT:'停牌',RISK:'风险',RISK_REJECTED:'风控拒单',FILL:'成交',TRIGGER:'触发',RESTRICT:'限制',DECISION:'决策'}
const clock=(at:number)=>new Date(at).toLocaleTimeString('zh-CN',{timeZone:marketInfo.zone,hour12:false})
const groups=computed(()=>{
 const map=new Map<string,Period['events']>()
 for(const e of props.data.events){
  const day=props.intraday?clock(e.at).slice(0,5):e.day
  if(!map.has(day))map.set(day,[])
  map.get(day)!.push(e)
 }
 return map
})
const label=(e:Period['events'][number])=>e.kind==='FILL'?((e.quantity||0)>0?'买入':'卖出'):eventTypes[e.kind]||e.kind
const markers=computed(()=>Object.fromEntries([...groups.value].map(([day,list])=>[day,list.length>1?list.length+' 事件':label(list[0])])))
function inspect(day:string){
 const list=groups.value.get(day)
 if(list?.length)emit('inspect',list.length===1?list[0]:{委托时间线:list.map(e=>({...e,stage:label(e)}))})
}
</script>
<template>
 <div class="sim-line">
  <button v-for="(v,k) in tabs" :key="k" :aria-pressed="metric===k" :class="{plain:metric!==k,chosen:metric===k}" @click="metric=k">{{v}}</button>
 </div>
 <div class="sim-empty" v-if="!data.curve.length">{{intraday?'暂无当日估值记录':'所选区间暂无日结记录'}}</div>
 <div class="sim-empty" v-else-if="!Object.keys(series).length">{{metric==='excess'?'缺少同期基准，无法计算超额收益。':'所选区间缺少完整估值字段。'}}</div>
 <HistoricalPlot v-else :days="data.curve.map(v=>v.day)" :series="series" :bars="metric==='profit'&&!intraday" :markers="markers" @inspect="inspect" :label="'模拟账户'+tabs[metric]"/>
 <small v-if="data.curve.length">{{intraday?'按'+marketInfo.time+'分钟取最后估值':'按账务日收盘统计'}} · 基准 {{data.baseline}} {{data.prior?'（前置净值）':'（首个有效点）'}}{{!data.continuous?' · 日结不连续':''}}{{data.benchmark?'':' · 同期基准不完整'}}</small>
 <details v-if="data.events.length" class="sim-events">
  <summary>{{intraday?'分时事件':'区间事件'}} · 最近 {{data.events.length}} 条</summary>
  <div class="sim-line">
   <button class="plain" v-for="e in data.events.slice().reverse()" :key="e.seq" @click="emit('inspect',e)">{{intraday?clock(e.at):e.day}} {{e.symbol}} {{label(e)}}</button>
  </div>
 </details>
 <details v-if="!intraday" class="sim-events">
  <summary>区间绩效 · {{data.samples}} 个收益样本</summary>
  <div class="sim-values" v-if="stats.volatility!=null">
    <span>年化波动率<b>{{pct(stats.volatility)}}</b></span><span>夏普比率<b>{{decimal(stats.sharpe,2)}}</b></span>
    <span>年化跟踪误差<b>{{pct(stats.tracking)}}</b></span><span>信息比率<b>{{decimal(stats.ir,2)}}</b></span>
    <span>Alpha（年化截距）<b>{{pct(stats.alpha,true)}}</b></span><span>Beta（市场敏感度）<b>{{decimal(stats.beta,2)}}</b></span>
  </div>
  <small>至少需要 20 个连续交易日收益样本，按 252 个交易日年化，无风险利率假设为零。基准缺失或分母为零时显示横线。</small>
 </details>
</template>
