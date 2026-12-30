<script setup lang="ts">
import {ref,computed,watch,onMounted,onUnmounted} from 'vue'
import type { Api } from './research'

type Use={key:string;status:string;score:number|null;minimum:number;records?:number|null;
 authorized?:boolean|null;completeness?:number|null;last?:string;part_id?:string;checked_at?:string;
 reasons:string[];ok:number;required:number;veto_count:number|null}
type Gap={symbol:string;day:string;reason:string}
type Report={items:Gap[];total:number;expected:number;complete:number;missing_dates:string[];start:string;due:string}
const props=defineProps<{api:Api;uses:Use[];version?:string;stale:boolean}>()
const titles:Record<string,string>={factor:'因子研究',training:'模型研发',backtest:'策略回测',validation:'独立验证',paper:'模拟交易',risk:'风险管理'}
const actions:Record<string,string>={
 factor:'核对历史成分、财务披露时点及因子用途',training:'核对训练授权、特征窗口和成熟标签',
 backtest:'补齐价格、公司行为和成交成本证据',validation:'补齐独立样本和样本外复验证据',
 paper:'检查订阅、双边报价与成交时效',risk:'复核持仓与委托覆盖、行情时钟和风险授权'}
const selected=ref(''),query=ref(''),symbol=ref(''),page=ref(0)
defineExpose({openUse(key:string){selected.value=key}})
const current=computed(()=>props.uses.find(u=>u.key===selected.value))
const live=computed(()=>['paper','risk'].includes(selected.value))
const report=ref<Report>(),busy=ref(false),failure=ref('')
let request:AbortController|undefined
const fmt=(v?:number|null)=>v==null?'—':v.toLocaleString('zh-CN',{maximumFractionDigits:2})
function blockers(reasons:string[]){
 const names:Record<string,string>={...titles,local:'本地使用',retention:'留存'}
 const seen=new Set<string>()
 for(const reason of reasons){
  const grant=reason.match(/^数据用途授权不足 · (\S+) \/ (.*)$/)
  if(grant){
   const source=grant[1]==='local'?'本地归档':grant[1]==='yahoo'?'雅虎财经':grant[1]
   seen.delete('用途未授权')
   seen.add(source+'缺少'+grant[2].split(', ').map(k=>names[k]||k).join('、')+'授权')
  }else if(['历史缺口','历史覆盖有缺口','日线缺口待补采'].includes(reason)){
   seen.add('日线缺口待补采')
  }else seen.add(reason)
 }
 return [...seen].join(' · ')
}
function localTime(value?:string){
 if(!value||!Number.isFinite(Date.parse(value)))return '未核验'
 return new Date(value).toLocaleString('zh-CN',{hour12:false})
}
function cancel(){
 request?.abort(); request=undefined; busy.value=false; report.value=undefined; failure.value=''
}
async function load(){
 cancel()
 if(!current.value||live.value||!props.version||props.stale||document.hidden)return
 const c=request=new AbortController()
 busy.value=true
 const params=new URLSearchParams({version:props.version,symbol:symbol.value,page:String(page.value)})
 try{
  const result=await props.api<Report>('center/member-gaps?'+params,{signal:AbortSignal.any([c.signal,AbortSignal.timeout(30000)])})
  if(request===c)report.value=result
 }catch{if(request===c)failure.value='缺口清单加载失败，请核对归档版本或重试。'}
 finally{if(request===c)busy.value=false}
}
function search(){symbol.value=query.value.trim().toUpperCase();page.value=0;void load()}
function move(n:number){page.value+=n;void load()}
watch([selected,()=>props.version,()=>props.stale],()=>{query.value='';search()})
function visibility(){if(document.hidden)cancel();else void load()}
onMounted(()=>document.addEventListener('visibilitychange',visibility))
onUnmounted(()=>{cancel();document.removeEventListener('visibilitychange',visibility)})
</script>
<template>
<div class="admissions">
 <p>选择业务查看准入依据。历史数据按归档量价完整率统计，模拟交易和风险管理按实时行情有效覆盖率统计。</p>
 <div class="scroll ad-list" tabindex="0" aria-label="业务准入明细">
  <table>
   <thead><tr><th>业务用途</th><th>准入状态</th><th>用途授权</th><th class="af-number">记录数</th><th class="af-number">完整率 / 覆盖率</th><th class="af-number">评分 / 门槛</th><th class="af-number">满足需求</th><th class="af-number">否决项</th><th>数据截至</th></tr></thead>
   <tbody><tr v-for="u in uses" :key="u.key" :class="{chosen:selected===u.key}">
    <td><button class="link" type="button" :aria-expanded="selected===u.key" @click="selected=selected===u.key?'':u.key">{{titles[u.key]}} <span aria-hidden="true">{{selected===u.key?'▾':'›'}}</span></button></td>
    <td><strong :data-state="stale?'待核验':u.status">{{stale?'已过期':u.status}}</strong></td>
    <td><span :data-state="stale||u.authorized==null?'待核验':u.authorized?'可用':'禁止使用'">{{stale||u.authorized==null?'待核验':u.authorized?'已授权':'未授权'}}</span></td>
    <td class="af-number">{{fmt(u.records)}}</td>
    <td class="af-number">{{u.completeness==null?'待核验':(u.completeness*100).toFixed(2)+'%'}}</td>
    <td class="af-number">{{fmt(u.score)}} / {{u.minimum}}</td>
    <td class="af-number">{{u.ok}} / {{u.required}}</td>
    <td class="af-number">{{fmt(u.veto_count)}}</td><td>{{u.last||'—'}}</td>
   </tr></tbody>
  </table>
 </div>
 <div v-if="current" class="ad-detail">
  <header><h3>{{titles[current.key]}} · 核验依据</h3><small>最近核验 {{localTime(current.checked_at)}}</small></header>
  <p v-if="stale" class="wait" role="alert">已显示上次记录，当前准入状态无法确认。</p>
  <p>{{actions[current.key]}}　分区 {{current.part_id||'尚未登记'}}</p>
  <p v-if="current.reasons.length" class="wait">{{blockers(current.reasons)}}</p>
  <nav class="dc-tools"><a href="#/sources?tab=quota">核对来源授权</a><a :href="live?'#/prices?tab=live':'#/sources?tab=backfill'">{{live?'查看实时行情':'查看历史补采'}}</a><a href="#/quality?tab=uses">查看质量证据</a></nav>
  <template v-if="!live&&version&&!stale">
   <header><h3>近十年历史指数成分缺口</h3>
   <form class="dc-tools" @submit.prevent="search"><input v-model="query" maxlength="24" pattern="[A-Za-z0-9.\-]*" placeholder="证券代码，如 AAPL" aria-label="缺口证券代码"><button>查询</button></form></header>
   <p v-if="busy" role="status">正在核对成分区间与交易日…</p>
   <p v-else-if="failure" role="alert">{{failure}} <button class="plain" @click="load">重试</button></p>
   <template v-else-if="report">
    <p>{{report.start}} 至 {{report.due}} · 已知成分日量价完整 {{fmt(report.complete)}} / {{fmt(report.expected)}}，不含成分未知日期。</p>
    <p v-if="report.missing_dates.length" class="wait">整日覆盖待核 {{report.missing_dates.length}} 天 · {{report.missing_dates.slice(0,10).join('、')}}{{report.missing_dates.length>10?' 等':''}}</p>
    <div v-if="report.items.length" class="scroll" tabindex="0" aria-label="成分缺口明细">
     <table>
      <thead><tr><th>证券代码</th><th>交易日</th><th>缺口原因</th></tr></thead>
      <tbody><tr v-for="g in report.items" :key="g.symbol+g.day" class="ad-row"><td>{{g.symbol}}</td><td>{{g.day}}</td><td>{{g.reason}}</td></tr></tbody>
     </table>
    </div>
    <p v-else role="status">已知成分日中没有匹配的缺口记录。</p>
    <nav v-if="report.total>25" class="dc-tools">共 {{fmt(report.total)}} 条 <button class="plain" :disabled="!page" @click="move(-1)">上一页</button>{{page+1}} / {{Math.max(1,Math.ceil(report.total/25))}}<button class="plain" :disabled="(page+1)*25>=report.total" @click="move(1)">下一页</button></nav>
   </template>
  </template>
 </div>
</div>
</template>
<style scoped>
.admissions,.ad-detail{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;gap:var(--gap);overflow-wrap:anywhere}
.admissions{margin-block:var(--gap)}
.admissions h3{margin:0;font-size:var(--dq-ui-size)}
.admissions .wait{color:var(--amber)}
.ad-detail form,.ad-detail input{min-width:0;max-width:100%}
</style>
