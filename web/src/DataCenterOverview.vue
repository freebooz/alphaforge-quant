<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed,nextTick,ref,shallowRef,onMounted,onUnmounted,watch} from 'vue'
import {groups, type Api} from './research'
import Icon from './Icon.vue'
import Drawer from './Drawer.vue'
import Grid from './ProfitTable.vue'
import AssetInventory from './AssetInventory.vue'
import DataTrend from './DataTrend.vue'
import './data-center.css'
import './access-board.css'

import {issueText,sections,tabName} from './dataNav'
const props=defineProps<{api:Api;openEvents:(signal:AbortSignal)=>Promise<Response>;refreshKey?:number}>()
type RecordRow=Record<string,any>
type Point=Record<string,number|null>
type Snapshot={
 as_of:string;assessed:string;enabled:boolean;configured:boolean;tasks:RecordRow;flow:RecordRow
 feed:RecordRow;providers:RecordRow[];incidents:RecordRow;open:number|null;stock:RecordRow
 valid:number|null;total:number|null;checked:number;last_commit:string|null;quarantined:number|null
 supply?:{sources:RecordRow[];push_blockers:string[];archive_download:boolean;repair_sources:string[]};archive:RecordRow|null;windows:RecordRow[];quality:RecordRow|null;weights:Record<string,number>
 uses:RecordRow[];readiness:number|null;metrics:Record<string,RecordRow>;scheduled:boolean;admitted:number;partitions:RecordRow[]
}
const state=shallowRef<Snapshot>(),busy=ref(false),error=ref(''),trendError=ref(''),push=ref(false)
const periods=[['15m','15分钟'],['1h','1小时'],['24h','24小时'],['7d','7天'],['30d','30天']]
const period=ref('1h'),points=shallowRef<Point[]>([]),step=ref(1),metric=ref('rate')
const primary=[['rate','有效入库'],['rx','接收']]
const series:Record<string,string[][]>={
 rate:primary,lag:[['lag','接收延迟 P95'],['commit','提交延迟 P95']],fresh:[['fresh','实时有效覆盖率']],
 complete:[['complete','完整 OHLCV 覆盖率']],readiness:[['readiness','业务数据可用率']],
 added:[['added','今日新增累计']],success:[['success','执行尝试成功率']],duplicates:[['duplicates','今日重复'],['rejected','今日拒绝']],
 backlog:[['backlog','阻塞任务']],quota:[['quota','本地日额度用量']],new:[['new','今日新增事件'],['recovered','今日恢复事件']],
 issues:[['issues','待处理异常']],score:[['score','数据质量评分']]
}
const units:Record<string,string>={added:'条',success:'%',duplicates:'条',backlog:'项',quota:'次',new:'项',rate:'条/s',lag:'ms',fresh:'%',complete:'%',readiness:'%',issues:'项',score:'分'}
const pages=groups.find(g=>g.icon==='data')!.items.slice(1)
const labels:Record<string,string>={
 factor:'因子研究',training:'模型训练',backtest:'历史回测',validation:'独立验证',paper:'模拟交易',risk:'风险控制',
 completeness:'完整性',accuracy:'准确性',consistency:'一致性',timeliness:'及时性',continuity:'连续性',
 authorization:'授权',traceability:'可追溯性',version:'版本管理',running:'采集中',queued:'待执行',done:'已完成',
 ok:'等待增量',quota:'等待额度',locked:'权限受限',retry:'等待重试',quarantine:'隔离复核',resource:'等待资源',
 paused:'已暂停',repair:'待修复',revalidation:'下游复验',recovery_verified:'修复复验通过',crosscheck:'交叉核验',
 independent_blocked:'独立证据不足',independent_pass:'独立复验通过',profit:'收益验证',strategy:'策略研究',dataset:'快照'
}
const label=(s:string)=>labels[s]||s
const fmt=(n?:number|null)=>n==null?'—':Number(n).toLocaleString('zh-CN',{maximumFractionDigits:2})
const pct=(n?:number|null)=>n==null?'待核验':(n*100).toFixed(2)+'%'
const ratio=(n?:number|null,d?:number|null)=>d&&n!=null?n/d:null
const pair=(n?:number|null,d?:number|null)=>fmt(n)+' / '+fmt(d)
const time=(s?:string|number|null)=>s==null?'—':new Date(s).toLocaleString('zh-CN',{hour12:false})
const ms=(n?:number|null)=>n==null?'暂无样本':fmt(n)+' ms'
const duration=(n?:number|null)=>n==null?'—':n>3600?fmt(n/3600)+' 小时':n>60?fmt(n/60)+' 分钟':fmt(n)+' 秒'
const names=(v:string[])=>v.length?v.join('、'):'—'
const gapTypes=[
 ['absent','应有记录未入库','核对成分与证券身份，按缺失日期补采'],
 ['unpriced','缺少有效成交价','先核实停牌和无成交状态，禁止用前值补齐'],
 ['incomplete','有成交价但量价不完整','核实开高低收与成交量，取得授权后交叉复验']
]
const overall=computed(()=>state.value?.windows.at(-1))
const horizon=ref(''),assetKind=ref(''),source=ref(''),clock=ref(Date.now())
const eastern=computed(()=>new Date(clock.value).toLocaleTimeString('zh-CN',{timeZone:marketInfo.zone,hour12:false}))
const localTime=computed(()=>new Date(clock.value).toLocaleTimeString('zh-CN',{hour12:false}))
const yearRow=(years:number)=>state.value?.windows.find(r=>r.years===years)
const historyRows=computed(()=>state.value?.windows.filter(r=>!horizon.value||r.period===horizon.value)||[])
const partitionRows=computed(()=>state.value?.partitions?.filter(r=>(!assetKind.value||r.kind===assetKind.value)&&(!source.value||r.provider===source.value))||[])
const grant=(name:string)=>state.value?.providers.find(p=>p.provider===name)
const active=ref('kpi'),pool=ref('归档代码')
const poolView=computed(()=>state.value?.stock.pools.find((p:RecordRow)=>p.name===pool.value))
const tabs={...sections['data-center'],inventory:'资产盘点'}
const detailTabs:Record<string,string>={assets:'inventory',quality:'uses',flow:'kpi',live:'kpi'}
async function openDetail(id:string){
 active.value=detailTabs[id]??id
 await nextTick()
 const el=document.getElementById('dc-'+id)
 el?.focus({preventScroll:true})
 el?.scrollIntoView({block:'nearest'})
}
function moveTab(event:KeyboardEvent){
 const keys=Object.keys(tabs)
 const i=keys.indexOf(active.value)
 const target=({ArrowLeft:(i+keys.length-1)%keys.length,ArrowRight:(i+1)%keys.length,Home:0,End:keys.length-1} as Record<string,number>)[event.key]
 if(target===undefined)return
 event.preventDefault()
 active.value=keys[target]
 document.getElementById('tab-'+active.value)?.focus()
}
const primaryNames:Record<string,string>={
 covered:'有效覆盖证券',valid:'有效数据总量',rate:'实时采集速度',fresh:'实时行情状态',
 complete:'历史数据完整率',score:'数据质量评分',readiness:'业务数据可用率',issues:'待处理异常'
}
const selectedUse=ref('')
const detailUse=computed(()=>state.value?.uses.find(u=>u.key===selectedUse.value))
const symbols:Record<string,string>={factor:'flask',training:'layers',backtest:'clock',validation:'shield',paper:'wallet',risk:'shield',covered:'layers',valid:'data',rate:'bolt',fresh:'signal',complete:'data',score:'check',readiness:'grid',issues:'info',added:'file',lag:'signal',last_day:'calendar',success:'check'}
const scoreText=(v?:number|null)=>v==null?'—':Number(v).toFixed(2)
function difference(u:RecordRow){
 if(u.score==null||u.minimum==null)return '—'
 const d=u.score-u.minimum
 return (d>0?'+':'')+scoreText(d)
}
const primaryKpis=Object.keys(primaryNames)
const supplemental=['added','lag','last_day','success']
const cards=computed(()=>{
 const s=state.value
 if(!s)return []
 const f=s.feed,a=overall.value,q=s.quality,w=s.stock,t=s.tasks,flow=s.flow,i=s.incidents
 const yr=yearRow(1),n=(key:string)=>s.uses.filter(r=>r.status===key).length
 const hints:Record<string,[string,string]>={
  covered:['assets','目标 '+fmt(w.target)+' · 覆盖 '+pct(ratio(w.covered,w.target))],
  valid:['volume','已核验 '+pair(s.checked,s.total)+' · 有效 '+pct(ratio(s.valid,s.total))],
  added:['volume',(s.metrics.added.value==null&&flow.measured?'已计量新增 '+fmt(flow.added)+' · ':'')+'修订 '+fmt(flow.revised)+' · 重复 '+fmt(flow.duplicates)+' · 拒绝 '+fmt(flow.rejected)+' · 计量 '+pct(ratio(flow.measured,flow.batches))],
  rate:['flow',(s.metrics.rate.value==null?(s.metrics.rate.reason||'暂无样本'):'有效入库')+' · 接收 '+fmt(flow.rx)+' 条/s · 下载 '+fmt(flow.bytes_s)+' B/s'],
  fresh:['live',f.status+' · 实时有效覆盖 '+pair(f.fresh,f.eligible)+' · 计划 '+fmt(f.selected)+' · 确认 '+fmt(f.confirmed)+' · 缺口 '+(f.ratio==null?'待核验':fmt(f.missing.length))],
  lag:['live','P50 / P99 / 最大 '+[f.latency?.[0],f.latency?.[2],f.max_latency].map(fmt).join(' / ')+' ms · '+fmt(f.samples)+' 样本'],
  complete:['history','近一年完整 OHLCV · 5 / 10 / 50 年 '+[5,10,50].map(y=>pct(ratio(yearRow(y)?.observed,yearRow(y)?.expected))).join(' / ')+' · 未知 '+fmt(yr?.unknown_days)+' 天'],
  last_day:['history','应完成 '+(a?.due||'待核验')+' · 滞后 '+fmt(a?.lag)+' 个交易日'+(a?.lag?' · '+(yr?.unknown_days?'成分待核验':'量价缺口'):'')],
  score:['quality','历史回测 · '+(q?.grade||'待核验')+' · 否决 '+fmt(q?.veto.length)+' 项'],
  readiness:['uses','完全 '+pair(s.admitted,s.uses.length)+' · 部分 '+n('部分可用')+' · 禁止 '+n('禁止使用')+' · 待核 '+n('待核验')],
  success:['volume','成功 '+pair(t.today?.succeeded,t.today?.finished)+' · 待重试 '+fmt(t.states?.retry??0)+' · 阻塞 '+fmt(t.blocked)],
  issues:['issues','P0 / P1 / P2 根因 '+['P0','P1','P2'].map(k=>fmt(i.levels?.[k])).join(' / ')+' · 修复 '+fmt(i.repairing)+' · 待验 '+fmt(i.counts.quarantine??0)+' · 恢复 '+fmt(i.recovered)]
 }
 return [...primaryKpis,...supplemental].map(key=>{
  const [target,hint]=hints[key]
  const m=s.metrics[key],value=m.value==null?'待核验':m.unit==='%'?pct(m.value):m.unit==='日'?m.value:fmt(m.value)+' '+m.unit
  return {key,target,name:primaryNames[key]||m.name,hint,value,stamp:time(m.raw_time??m.calculated_at),status:error.value?'已过期':m.status,
   warn:m.status==='需关注',title:[m.name,m.source,m.scope,m.window,m.reason,'计算 '+time(m.calculated_at),'口径 '+m.version].filter(Boolean).join(' · ')}
 })
})
function emphasis(key:string){
 const s=state.value
 if(error.value||!s||s.metrics[key]?.value==null)return 'unknown'
 const a=yearRow(1)
 switch(key){
  case 'fresh':return s.feed.alert?'critical':s.feed.ratio==null?'unknown':s.feed.ratio===1?'healthy':'caution'
  case 'complete':return !a?.expected?'unknown':a.observed<a.expected||a.unknown_days?'caution':'healthy'
  case 'readiness':return s.readiness==null?'unknown':s.readiness===0?'critical':s.readiness<1?'caution':'healthy'
  case 'issues':return s.open==null?'unknown':s.open?'caution':'healthy'
  case 'score':return !s.quality?'unknown':s.quality.veto.length?'critical':s.quality.admitted?'healthy':'caution'
  default:return s.metrics[key].status==='需关注'?'caution':'info'
 }
}
function line(key:string){
 const data=points.value.map(p=>p[key==="last_day"?"lag_days":key]),valid=data.filter((v):v is number=>v!=null)
 if(valid.length<2)return ''
 const lo=Math.min(...valid),span=Math.max(...valid)-lo
 return data.map((v,i)=>v==null?'':(i&&data[i-1]!=null?'L':'M')+(i/(data.length-1)*88).toFixed(2)+' '+(span?22-20*(v-lo)/span:12).toFixed(2)).join(' ')
}
function delta(key:string){
 const v=state.value?.metrics[key]?.delta
 if(v==null)return '暂无对比'
 if(v===0)return '持平'
 return (v>0?'↑ ':'↓ ')+(['fresh','complete','readiness','success'].includes(key)?fmt(Math.abs(v)*100)+' 个百分点':fmt(Math.abs(v)))
}
let controller:AbortController|undefined,alerts:AbortController|undefined,historyRequest:AbortController|undefined
import {useActivity,onKpi} from './workspaceActivity'
const activity=useActivity()
let queued=false,retry=0,destroyed=false,watchdog=0,backoff=1500,lastEvent=0,lastCheck=0,minute=-1
const notice=ref(''),lastAlert=ref('')
async function refresh(){
 if(destroyed||document.hidden)return
 if(busy.value){queued=true;return}
 queued=false
 busy.value=true
 controller=new AbortController()
 const current=controller
 lastCheck=Date.now()
 const timeout=window.setTimeout(()=>current.abort(),8500)
 try{
  const d=await props.api<Snapshot>('center/kpis',{signal:controller.signal})
  if(destroyed||current!==controller||document.hidden)return
  if(current.signal.aborted||!d.metrics||!Number.isFinite(Date.parse(d.as_of))||state.value&&Date.parse(d.as_of)<Date.parse(state.value.as_of))throw Error()
  const signature=JSON.stringify([d.open,d.feed.status,d.incidents.items.slice(0,5).map((r:RecordRow)=>r.id),d.tasks.problems.filter((r:RecordRow)=>r.state!=='running').map((r:RecordRow)=>r.key_id)])
  if(lastAlert.value&&signature!==lastAlert.value)notice.value=time(d.as_of)+' · 行情'+d.feed.status+' · 待处理 '+fmt(d.open)+' 项'
  lastAlert.value=signature
  state.value=d
  error.value=Date.now()-Date.parse(d.as_of)>12000?'指标时间已过期，保留上次有效结果。':''
 }catch{if(!destroyed&&!document.hidden)error.value=state.value?'指标更新失败，当前显示上次有效结果，数据已过期。':'暂时无法读取监控指标，请重试。'}
 finally{clearTimeout(timeout);busy.value=false;if(queued)void refresh()}
}
async function trends(){
 if(destroyed||document.hidden)return
 historyRequest?.abort()
 const request=historyRequest=new AbortController()
 minute=Math.floor(Date.now()/60000)
 try{
  const r=await props.api<{points:Point[];step:number}>('center/kpis/trends?period='+period.value,{signal:AbortSignal.any([request.signal,AbortSignal.timeout(12000)])})
  if(request!==historyRequest||request.signal.aborted)return
  points.value=r.points;step.value=r.step;trendError.value=''
 }catch{if(!request.signal.aborted)trendError.value='趋势更新失败'}
}
async function listen(){
 if(document.hidden||destroyed||alerts||activity.status.value!=='重连中')return
 const request=alerts=new AbortController()
 lastEvent=Date.now()
 try{
  const response=await props.openEvents(request.signal)
  if(!response.ok||!response.body)throw Error()
  const reader=response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer=''
  while(!request.signal.aborted){
   const {value,done}=await reader.read()
   if(done||request.signal.aborted)break
   buffer+=value
   if(buffer.includes('\n\n')){
    push.value=true;lastEvent=Date.now();backoff=1500
    if(buffer.includes('event: status')&&Date.now()-lastCheck>600)void refresh()
    buffer=buffer.slice(buffer.lastIndexOf('\n\n')+2)
   }
  }
 }catch{/* The workspace feed still delivers collector changes during reconnection. */}
 finally{
  if(alerts===request){alerts=undefined;push.value=false}
  if(!destroyed&&!document.hidden&&!request.signal.aborted){retry=window.setTimeout(listen,backoff);backoff=Math.min(30000,backoff*2)}
 }
}
function sync(){void refresh();void trends()}
function visibility(){
 window.clearTimeout(retry)
 if(document.hidden){controller?.abort();alerts?.abort();alerts=undefined;push.value=false;historyRequest?.abort()}
 else {sync();void listen()}
}
watch(period,()=>{points.value=[];void trends()})
watch(()=>props.refreshKey,sync)
onKpi(['data'],refresh)
watch(()=>activity.snapshot.value?.trend_bucket,(next,previous)=>{
 if(next!=null&&previous!==undefined)void trends()
})
watch(activity.status,status=>{
 clearTimeout(retry)
 if(status==='已连接'){
  alerts?.abort();alerts=undefined;push.value=false;lastEvent=Date.now()
  if(Math.floor(lastEvent/60000)!==minute)void trends()
 }else if(status==='重连中')void listen()
})
onMounted(()=>{
 visibility()
 watchdog=window.setInterval(()=>{
  if(document.hidden)return
  const now=clock.value=Date.now()
  if(alerts&&now-lastEvent>8500){alerts.abort();alerts=undefined;push.value=false;void listen()}
  if(activity.status.value!=='已连接'){
   if(!busy.value&&now-lastCheck>(push.value?5500:3000))void refresh()
   if(Math.floor(now/60000)!==minute)void trends()
  }
  if(state.value&&now-Date.parse(state.value.as_of)>12000&&!error.value)error.value='指标时间已过期，保留上次有效结果。'
 },1000)
 document.addEventListener('visibilitychange',visibility)
})
onUnmounted(()=>{
 destroyed=true;clearTimeout(retry);clearInterval(watchdog)
 document.removeEventListener('visibilitychange',visibility)
 controller?.abort();alerts?.abort();historyRequest?.abort()
})
</script>

<template>
<div class="module-center dc" data-testid="data-dashboard">
 <header class="dc-head">
  <div><h1>数据管理中心</h1><small>{{marketInfo.label}} · 研究与模拟　{{state?.feed.regular?'正常交易时段':state?'非正常交易时段':'市场时段待核验'}}</small></div>
  <div class="dc-tools">
   <span v-if="state" class="dc-pill" :class="{positive:state.enabled&&!error}">{{error?'状态过期':state.enabled?'采集已启用':state.configured?'调度受限':'采集已暂停'}}</span>
   <small>{{activity.status.value==='已连接'?'共享事件推送':push?'行情事件推送':'备用轮询'}} · {{time(state?.as_of)}}</small>
   <button class="plain" :disabled="busy" @click="sync">{{busy?'更新中…':'刷新'}}</button>
   <a class="dc-browse" href="#/browser">浏览数据 ›</a>
  </div>
 </header>
 <nav class="db-tabs" role="tablist" aria-label="总览明细" @keydown="moveTab">
  <button v-for="(title,key) in tabs" :key="key" class="dc-tab" role="tab" :id="'tab-'+key"
    :aria-controls="'panel-'+key" :aria-selected="active===key" :tabindex="active===key?0:-1"
    :title="title" @click="active=String(key)">{{tabName(title)}}</button>
 </nav>
 <p v-if="error" class="alert" role="alert">{{error}}</p>
 <div v-if="!state&&!error" class="card" role="status">正在读取采集、行情和准入状态…</div>
 <template v-if="state">
  <div class="dc-tools dc-strip">
   <span>{{marketInfo.time}} {{eastern}} · 本地 {{localTime}}</span><span>自动采集 {{state.configured?'已配置启用':'已关闭'}}</span>
   <span>调度 {{state.scheduled?'允许':'受限'}}</span>
   <span>{{error?'数据过期':state.tasks.leased?'采集中 · '+state.tasks.leased+' 个有效租约':!state.enabled?'未调度':state.tasks.states.running?'任务租约异常':state.tasks.states.quota?'等待额度 · 无活动租约':'等待任务 · 无活动租约'}}</span>
   <span>{{state.feed.feed}} · {{error?'过期':state.feed.status}}</span>
   <span>获准采集 {{state.providers.filter(p=>p.authorized).length}} / {{state.providers.length}}</span>
   <span>质量 {{state.quality?.grade||'待核验'}} · {{state.incidents.level||'未发现分级异常'}}</span>
   <span>有效行情 {{time(state.feed.last_valid)}} · 入库 {{time(state.last_commit)}}</span>
  </div>
  <div role="status" aria-live="polite" v-if="notice" class="dc-notice">
   <button class="link" @click="openDetail('issues')">{{notice}}　查看变化 ›</button><button class="plain" aria-label="关闭通知" title="关闭通知" @click="notice=''">×</button>
  </div>
  <div v-show="active==='kpi'" role="tabpanel" class="dc-panel" id="panel-kpi" aria-labelledby="tab-kpi">
  <div class="access-board" id="dc-kpi" tabindex="-1">
   <div class="dc-gates" aria-label="业务准入">
    <button v-for="u in state.uses" :key="u.key" class="dc-gate" :title="u.reasons.join(' · ')||u.status" @click="selectedUse=u.key">
     <span><b><Icon :name="symbols[u.key]"/>{{label(u.key)}}</b></span>
     <strong :data-state="error?'待核验':u.status"><Icon :name="error?'clock':u.status==='禁止使用'?'lock':u.status==='可用'?'check':'clock'"/>{{error?'已过期':u.status}}</strong>
     <small>评分 <b>{{scoreText(u.score)}} / {{fmt(u.minimum)}}</b></small>
     <small><span>需求 {{pair(u.ok,u.required)}}</span><span>否决 {{fmt(u.veto_count)}}</span></small>
    </button>
   </div>
   <section class="card access-table">
    <header><h2><Icon name="bars"/>业务准入评分与门槛对比表（{{state.uses.length}} 行）</h2><button class="link" @click="openDetail('uses')">完整要求 ›</button></header>
    <div class="scroll" tabindex="0" role="region" aria-label="准入评分对比">
     <table><thead><tr><th v-for="h in ['#','业务模块','准入评分','评分门槛','评分差值','准入结果','完整性要求','当前完整性','门槛对比','数据需求','当前进度','否决项']" :key="h">{{h}}</th></tr></thead>
      <tbody><tr v-for="(u,i) in state.uses" :key="u.key" @click="selectedUse=u.key">
       <td>{{i+1}}</td><td><button class="link"><Icon :name="symbols[u.key]"/>{{label(u.key)}}</button></td>
       <td><b>{{scoreText(u.score)}}</b></td><td>{{u.minimum==null?'—':'≥ '+scoreText(u.minimum)}}</td><td>{{difference(u)}}</td>
       <td :data-state="error?'待核验':u.status">{{error?'已过期':u.status}}</td>
       <td>—</td><td>—</td><td>待核验</td><td>{{pair(u.ok,u.required)}}</td><td>{{pct(ratio(u.ok,u.required))}}</td><td>{{fmt(u.veto_count)}}</td>
      </tr></tbody>
     </table>
    </div>
    <small>逐用途完整性门槛与实测值未提供，门槛对比待核验。<a href="#/quality?tab=uses">按用途核验 ›</a></small>
   </section>
   <Drawer v-if="detailUse" :title="label(detailUse.key)+' · 准入详情'" @close="selectedUse=''">
    <h3>{{error?'已过期':detailUse.status}} · 评分 {{scoreText(detailUse.score)}} / {{fmt(detailUse.minimum)}}</h3>
    <p>需求 {{pair(detailUse.ok,detailUse.required)}} · 否决 {{fmt(detailUse.veto_count)}} · 最近核验 {{time(detailUse.checked_at)}}</p>
    <ul><li v-for="reason in detailUse.reasons" :key="reason">{{reason}}</li></ul>
    <a class="link" href="#/quality?tab=uses">查看业务准入 ›</a>
   </Drawer>
  <div v-for="(group,index) in [cards.slice(0,4),cards.slice(4,8),cards.slice(8)]" :key="index" class="dc-cards" :class="['access-core','access-side','access-extra'][index]">
   <button v-for="c in group" :key="c.key" class="dc-metric" :data-tier="primaryKpis.includes(c.key)?1:2" :data-kpi="c.key" :title="[c.title,c.hint,c.stamp,delta(c.key)].join(' · ')" :data-emphasis="emphasis(c.key)" :class="{warning:c.warn,current:active===c.target}" :aria-label="c.name+' '+c.value+'，查看明细'" @click="openDetail(c.target)">
    <span class="dc-title">{{c.name}}<Icon :name="symbols[c.key]"/> <small>{{primaryKpis.includes(c.key)?'':'补充 · '}}{{c.status}}</small></span>
    <strong>{{c.value}}</strong><small class="access-hint">{{c.hint}}</small>
    <span v-if="c.key==='complete'" class="history-bars">
     <span v-for="y in [5,10,50]" :key="y">{{y}} 年 <progress v-if="yearRow(y)?.expected && yearRow(y)?.observed!=null" :value="yearRow(y)?.observed" :max="yearRow(y)?.expected"/>{{pct(ratio(yearRow(y)?.observed,yearRow(y)?.expected))}}</span>
    </span>
    <svg v-if="c.key==='score' && state.metrics.score.value!=null" class="dial" viewBox="0 0 110 62" aria-hidden="true">
     <path d="M6 55a49 49 0 0 1 98 0" pathLength="100"/>
     <path d="M6 55a49 49 0 0 1 98 0" pathLength="100" :stroke-dasharray="state.metrics.score.value+' 100'"/>
     <path d="M55 55H15" :transform="'rotate('+state.metrics.score.value*1.8+' 55 55)'"/>
    </svg>
    <span class="cover-ring" v-if="c.key==='covered'&&state.stock.target&&state.stock.covered!=null" :style="{'--coverage':pct(ratio(state.stock.covered,state.stock.target))}">{{pct(ratio(state.stock.covered,state.stock.target))}}</span>
    <progress v-if="c.key==='valid'&&state.total&&state.valid!=null" :max="state.total" :value="state.valid"/>

    <span class="access-meta"><small class="dc-stamp">{{c.stamp}} · 本地</small>
    <span class="dc-delta" :title="'与前一分钟采样对比 · '+c.title">{{delta(c.key)}}
     <svg viewBox="0 0 88 24" aria-hidden="true" v-if="line(c.key)"><path :d="line(c.key)" fill="none" stroke="currentColor" stroke-width="1.7"/></svg>
    </span></span>
   </button>
  </div>
  </div>
  <div class="dc-split">
   <section class="card" id="dc-flow" tabindex="-1">
    <header><h2>采集与质量趋势</h2>
     <select v-model="period" aria-label="趋势时间范围"><option v-for="[value,name] in periods" :key="value" :value="value">{{name}}</option></select>
    </header>
    <div class="dc-tools">
     <select v-model="metric" aria-label="趋势指标"><option v-for="(v,k) in series" :value="k" :key="k">{{v[0][1]}}</option></select>
     <small>{{trendError||('每 '+step+' 分钟聚合 · '+points.filter(p=>!p.gap).length+' 个点')}} · 缺样断开</small>
    </div>
    <DataTrend :points="points" :series="series[metric]" :unit="units[metric]" :step="step"/>
    <small>近60秒有效入库 {{fmt(state.flow.rate)}} 条/s　下载 {{fmt(state.flow.bytes_s)}} B/s　最近提交 {{time(state.last_commit)}}</small>
   </section>
   <section class="card" id="dc-live" tabindex="-1">
    <header><h2>实时行情</h2><a href="#/prices?tab=live">订阅明细 ›</a><small>{{state.feed.feed}} · {{state.feed.connected?'已连接':state.feed.status}}</small></header>
    <div class="dc-funnel">
     <div v-for="[k,name] in [['target','目标'],['selected','计划'],['sent','发送'],['confirmed','确认'],['received','接收'],['fresh','时效有效']]" :key="k">
      <strong>{{!state.feed.enabled&&k!=='target'?'—':fmt(state.feed[k])}}</strong><small>{{name}}</small>
     </div>
    </div>
    <Grid :headers="['延迟 · 近60秒','P50','P95','P99']" :rows="[['行情接收',...([0,1,2].map(i=>ms(state!.feed.latency[i])))],['提交入库',...([0,1,2].map(i=>ms(state!.feed.commit[i])))],['端到端',...([0,1,2].map(i=>ms(state!.feed.end_to_end?.[i])))]]"/>
    <p>有效覆盖 {{pct(state.feed.ratio)}}　持仓 {{pair(state.feed.held_fresh,state.feed.held)}}　重连 {{fmt(state.feed.reconnects)}} 次</p>
    <p>确认 / 计划 {{pct(state.feed.confirmed_ratio)}} · 接收 / 确认 {{pct(state.feed.receive_ratio)}} · 持仓 {{pct(state.feed.held_ratio)}} · 委托 {{pct(state.feed.order_ratio)}} · 今日错误 {{fmt(state.feed.errors)}}</p>
    <small>双边报价及成交均在 {{fmt(state.feed.age_limit_ms/1000)}} 秒内 · 延迟样本 {{fmt(state.feed.samples)}} 条</small>
    <details><summary>订阅缺口与断流</summary>
     <p>未计划 {{names(state.feed.unplanned)}}　未确认 {{names(state.feed.unconfirmed)}}　未达时效 {{names(state.feed.missing)}}</p>
     <p>未接收 {{names(state.feed.unreceived||[])}}　过期 {{names(state.feed.stale||[])}}　委托缺口 {{names(state.feed.order_missing||[])}}</p>
     <p>停牌 {{names(state.feed.halted)}}　持仓缺口 {{names(state.feed.held_missing)}}　影响模拟账户 {{fmt(state.feed.affected_accounts)}} 个</p>
     <p>断连 {{ms(state.feed.outage_ms)}}　距最近接收 {{ms(state.feed.silence_ms)}}　最大行情年龄 {{ms(state.feed.max_age_ms)}}</p>
    </details>
   </section>
  </div>
  <section class="card" id="dc-symbols" tabindex="-1">
   <header><h2>重点证券 · {{state.feed.feed}}</h2><small>成交与报价同时有效 · 时间为本地时区</small></header>
   <p v-if="state.feed.held_missing.length||state.feed.order_missing?.length" class="alert">持仓缺口 {{names(state.feed.held_missing)}} · 委托缺口 {{names(state.feed.order_missing||[])}}</p>
   <Grid :headers="['代码','名称','监控原因','来源','计划','发送','确认','60 秒接收','质量与原因','模拟数据准入','成交价','买一','卖一','成交时间','报价时间','接收时间','提交时间','年龄','接收延迟','入库延迟']"
    :rows="(state.feed.symbols||[]).map((r:RecordRow)=>[r.symbol,r.name||'待核验',names(r.reasons),state!.feed.feed,...[r.planned,r.sent,r.confirmed,r.received].map(v=>v==null?'待核验':v?'是':'否'),error?'已过期':r.status,error?'已过期':r.valid?state!.uses.find(u=>u.key==='paper')?.status:'未满足',r.trade,r.bid,r.ask,time(r.t),time(r.q),time(r.received_at),time(r.committed),ms(r.age_ms),ms(r.delay),ms(r.write_ms)])"/>
  </section>
  </div>
  <div v-show="active==='history'" role="tabpanel" class="dc-panel" id="panel-history" aria-labelledby="tab-history">
  <section class="card" id="dc-history" tabindex="-1">
   <header><h2>历史数据覆盖矩阵</h2><a href="#/quality?tab=gaps">缺失区间 ›</a><strong>最新完整交易日　{{overall?.last_complete||'待核验'}}</strong></header>
   <small>历史指数当日成分 · 已结束的交易日 · 覆盖率按已知应有记录计算，未知天数单列</small>
   <div class="dc-tools">
    <label>区间　<select v-model="horizon"><option value="">全部区间</option><option v-for="r in state.windows" :key="r.period">{{r.period}}</option></select></label>
    <small>{{marketInfo.label}} · 历史指数成分 · {{state.archive?.archive||'归档版本待核验'}} · 其他证券池见下方资产统计</small>
   </div>
   <Grid :headers="['回溯区间','应有交易日','覆盖交易日','实际 / 应有记录','记录覆盖率','有效价格率','完整 OHLCV 率','完整交易日率','缺失或不完整','未知天数','缺失证券','缺失区间','最长连续缺失','最近完整日','应完成日','滞后交易日']"
    :rows="historyRows.map(r=>[r.period,fmt(r.days),fmt(r.observed_days),r.expected?pair(r.records,r.expected):'待核验',pct(ratio(r.records,r.expected)),pct(ratio(r.priced,r.expected)),pct(ratio(r.observed,r.expected)),pct(ratio(r.complete,r.days)),r.expected?fmt(r.expected-r.observed):'—',fmt(r.unknown_days),r.missing_securities??'待核验',fmt(r.gap_intervals),fmt(r.longest_gap),r.latest||'—',r.due,fmt(r.lag)])"/>
   <details v-if="historyRows.at(-1)?.gap_causes">
    <summary>缺口分类与恢复建议 · {{historyRows.at(-1)?.period}}</summary>
    <Grid :headers="['缺口类型','证券日记录','涉及交易日','最早日期','最近日期','恢复建议']"
     :rows="gapTypes.map(([key,title,action])=>{const c=historyRows.at(-1)!.gap_causes[key];return [title,fmt(c.records),fmt(c.days),c.first||'—',c.last||'—',action]})"/>
    <small>按已知成分范围分类，同一条记录只计一次。另有 {{fmt(historyRows.at(-1)?.unknown_days)}} 个交易日的成分待核验，各类涉及的交易日可能重叠。</small>
   </details>
   <small v-if="!state.windows.length">等待归档版本与历史覆盖摘要核验。数据未通过时不推算覆盖率。</small>
  </section>
  </div>
  <div v-show="active==='uses'" role="tabpanel" class="dc-panel" id="panel-uses" aria-labelledby="tab-uses">
  <section id="dc-uses" class="card" tabindex="-1">
   <header><h2>业务准入与数据需求</h2><a href="#/quality?tab=uses">按用途核验 ›</a><strong>{{pct(state.readiness)}}</strong></header>
   <Grid :headers="['业务用途','数据准入','评分','门槛','满足 / 已登记','否决项','受限原因','最近核验','数据版本','恢复条件']" :rows="state.uses.map(u=>[label(u.key),error?'已过期':u.status,fmt(u.score),u.minimum,u.required?pair(u.ok,u.required):'待核验',u.veto_count,u.reasons.join('、')||'—',time(u.checked_at),u.part_id||'待核验',u.status==='可用'?'持续满足门槛':(['risk','paper'].includes(u.key)?'确认订阅、行情有效且用途复验通过':'消除阻塞、授权及版本复验通过')])"/>
   <details v-if="state.supply">
    <summary>来源授权与恢复条件 · {{state.supply.repair_sources.length}} 个可补采来源</summary>
    <p>历史归档需同时满足 local 和 yahoo 的用途授权。自动下载{{state.supply.archive_download?'已就绪':'受限'}}。补采来源 {{state.supply.repair_sources.join('、')||'暂无'}}，补采结果须完成身份核对和独立复验。</p>
    <p>实时订阅 · {{state.supply.push_blockers.join('、')||state.feed.status}}。行情接收与模拟、风控用途分别核验。</p>
    <Grid :headers="['来源','用途依据','缺少的权限','有效期','自动采集']" :rows="state.supply.sources.map(s=>[s.provider,s.registered?'已登记':'待核验',s.missing.map((k:string)=>({local:'本地使用',retention:'留存',free:'免费采集',automated:'自动采集'}[k]||label(k))).join('、')||'无',s.expires?time(s.expires):'—',s.connected_source?'已配置':'未启用'])"/>
   </details>
   <small>统计已核验的归档或实时分区及登记需求。缺证用途单列。此处只评估数据条件，模拟账户授权另行核对。</small>
  </section>
   <section class="card" id="dc-quality" tabindex="-1">
    <header><h2>数据质量 · 历史回测</h2><a href="#/quality">时序数据治理 ›</a></header>
    <div class="dc-scores">
     <div v-for="(weight,key) in state.weights" :key="key">
      <div class="dc-title"><small>{{label(key)}}</small><span>{{pair(state.quality?.points[key],weight)}}</span></div>
      <progress v-if="state.quality?.points[key]!=null" :value="state.quality.points[key]" :max="weight"/>
      <small v-else>证据不足</small>
     </div>
    </div>
    <p v-if="state.quality?.veto.length" class="alert">否决项 · {{names(state.quality.veto)}}</p>
    <small>归档评分 · 最新分区检查覆盖 {{pct(ratio(state.checked,state.total))}} · {{time(state.assessed)}}</small>
   </section>
  <section class="card">
   <header><h2>质量核验明细</h2><small>最新分区证据 · 缺少检查记录时保留空值</small></header>
   <Grid :headers="['数据流','状态','时点泄漏','污染','身份冲突','跨源冲突','复权异常','非常规拆股','公司行动异常','价格错误','成交量异常','重复','拒绝','缺口','起始','截至','分区版本']"
    :rows="state.partitions.map(r=>[r.stream,r.status,...['leakage','contaminated','identity_conflict','unresolved_conflicts','invalid_adjustment','unusual','invalid_actions','invalid_price','invalid_volume','duplicates','rejected','gaps'].map(k=>fmt(r.checks?.[k])),r.first,r.last,r.part_id])"/>
  </section>
  </div>
  <div v-show="active==='volume'" role="tabpanel" class="dc-panel" id="panel-volume" aria-labelledby="tab-volume">
  <section class="card" id="dc-volume" tabindex="-1">
   <header><h2>数据入库与采集任务</h2><a href="#/sources?tab=parts">最新入库 ›</a><a href="#/sources?tab=quota">调度与额度 ›</a></header>
   <Grid :headers="['今日 UTC','已计量新增','修订','重复','拒绝','已计量 / 批次','已核验有效量','最新分区总量']"
    :rows="[['记录数',fmt(state.flow.added),fmt(state.flow.revised),fmt(state.flow.duplicates),fmt(state.flow.rejected),pair(state.flow.measured,state.flow.batches),fmt(state.valid),fmt(state.total)]]"/>
   <small>有效量按各数据流最新分区求和，归档仅计完整日线。跨来源独立计量。缺少行级对比的替换批次不计新增。</small>
   <Grid :headers="['执行窗口','不同任务','结束尝试','成功','未成功','转重试','成功率','平均耗时','耗时 P95','最近成功']"
    :rows="['5m','1h','24h','today'].map(k=>{const t=state!.tasks.windows?.[k]||{};return [k==='today'?'今日 UTC':k,fmt(t.distinct),fmt(t.attempts),fmt(t.ok),fmt(t.failed),fmt(t.retries),pct(t.success),ms(t.avg),ms(t.elapsed?.[1]),time(t.last_ok)]})"/>
   <small>今日批次提交 / 已记录批次 {{pct(state.tasks.batch_success)}} · 队列最长逾期 {{duration(state.tasks.wait_seconds)}} · 最大连续失败 {{fmt(state.tasks.failures)}} 次 · 回填剩余 {{fmt(state.tasks.backfill.planned-state.tasks.backfill.done)}} · 距上次提交 {{state.last_commit?duration(Math.max(0,clock-Date.parse(state.last_commit))/1000):'待核验'}}</small>
   <p v-if="state.tasks.today">今日成功 {{pair(state.tasks.today.succeeded,state.tasks.today.finished)}} 次　成功率 {{pct(ratio(state.tasks.today.succeeded,state.tasks.today.finished))}}　权限或质量阻塞 {{fmt(state.tasks.today.stopped)}} 次　补采执行 {{fmt(state.tasks.today.repairs)}} 次</p>
   <div class="dc-tools"><span v-for="(n,key) in state.tasks.states" :key="key" class="dc-pill">{{label(String(key))}} {{fmt(Number(n))}}</span><span>超期 {{fmt(state.tasks.overdue)}} 项</span></div>
   <div class="dc-tools">
    <strong>已规划日线回填　{{pair(state.tasks.backfill.done,state.tasks.backfill.planned)}}</strong>
    <progress v-if="state.tasks.backfill.planned" :max="state.tasks.backfill.planned" :value="state.tasks.backfill.done"/>
    <small>剩余时间 {{state.tasks.backfill.eta_s==null?'暂不可估算':duration(state.tasks.backfill.eta_s)}} · 近15分钟速度估算</small>
   </div>
   <Grid :headers="['采集任务','状态','尝试','说明','最近检查','下次调度']" :rows="state.tasks.problems.map((t:RecordRow)=>[t.key_id,label(t.state),t.attempts,t.state==='quota'?'等待额度恢复后自动调度':issueText(t.message)||'—',time(t.checked),t.due?time(t.due*1000):'—'])"/>
  </section>
  <section class="card" id="dc-providers" tabindex="-1">
   <header><h2>数据源健康与额度</h2><small>本地预算 · 每日 UTC 重置 · 供应商实际余额未知</small></header>
   <small>HTTP 仅统计已接入请求计量的采集调用，响应时间计至响应头。未观测到请求时不推算成功率。额度来自本地预留。</small>
   <Grid :headers="['来源','接入','运行','今日 HTTP','分钟 HTTP','HTTP 成功率','响应 P95','HTTP 限流','超时','连续失败','最近成功响应','分钟预留 / 上限','分钟使用率','今日预留 / 上限','日使用率','本地日剩余','供应商余额','任务成功 / 尝试','任务 P95','最近任务成功','数据类型','用途授权','有效期','免费许可','可补采']"
    :rows="state.providers.map(p=>[p.provider,p.ready?'已配置':p.authorized?'待配置':'授权受限',p.consecutive?'请求异常':p.requests?'已响应':p.tasks?'有任务记录':'待核验',fmt(p.requests),fmt(p.minute_requests),pct(p.http_success),ms(p.http_latency?.[1]),fmt(p.http_throttled),fmt(p.http_timeouts),fmt(p.consecutive),time(p.last_http_ok),pair(p.current,p.minute),pct(p.minute_ratio),pair(p.used,p.limit),pct(p.daily_ratio),fmt(p.remaining),p.vendor_remaining??'未知',pair(p.ok,p.tasks),ms(p.p95),time(p.last_ok),names(p.assets||[]),names(p.permissions||[]),time(p.expires),p.free?'已登记':'未确认',state!.supply?.repair_sources.includes(p.provider)?'是':'—'])"/>
  </section>
  </div>
  <div v-show="active==='issues'" role="tabpanel" class="dc-panel" id="panel-issues" aria-labelledby="tab-issues">
  <section class="card" id="dc-issues" tabindex="-1">
   <header><h2>异常与自动修复</h2><a href="#/quality?tab=repair">修复记录 ›</a><a href="#/sources?tab=tasks">查看阻塞任务 ›</a></header>
   <div class="dc-tools"><span>今日新增 {{fmt(state.incidents.new)}} 项</span><span>正在补采 {{fmt(state.incidents.repairing)}} 项</span><span>阻塞任务 {{fmt(state.tasks.blocked)}} 项</span><span v-if="state.feed.alert">行情告警 · {{state.feed.status}}</span></div>
   <p>数据隔离 {{fmt(state.quarantined)}} 条　待修复 {{fmt(state.incidents.counts.repair??0)}} 项　待复核 {{fmt(state.incidents.counts.quarantine??0)}} 项　今日恢复 {{fmt(state.incidents.recovered)}} 项　平均恢复 {{duration(state.incidents.mttr_s)}}</p>
   <p>最高等级 {{state.incidents.level||'—'}} · 重复事项 {{fmt(state.incidents.repeated)}} · 最早未恢复 {{time(state.incidents.oldest)}} · 补采执行成功率 {{pct(state.incidents.repair_rate)}}</p>
   <Grid :headers="['等级','按来源与状态或分区原因归组','关联项']" :rows="(state.incidents.groups||[]).map((r:RecordRow)=>[r.level,issueText(r.reason),fmt(r.count)])"/>
   <small>待处理按分区事件、阻塞任务和行情告警分别计数。下表列出最近 50 个未解决分区事件。</small>
   <Grid :headers="['数据流','状态','问题','发现时间','分区']" :rows="state.incidents.items.map((r:RecordRow)=>[r.stream,label(r.state),issueText(r.reason),time(r.opened),r.part_id])"/>
  </section>
  <section class="card">
   <header><h2>下游影响与数据版本</h2><a href="#/snapshots">数据快照与版本 ›</a></header>
   <p>历史归档 {{state.archive?.id||'待核验'}} · 受影响模拟账户 {{fmt(state.feed.affected_accounts)}} 个 · 委托行情缺口 {{names(state.feed.order_missing||[])}}</p>
   <div class="dc-tools"><strong>已确认下游影响</strong><span v-if="!state.incidents.effects.length">暂无已登记依赖</span><span v-for="r in state.incidents.effects" :key="r.consumer">{{label(r.consumer)}} {{fmt(r.n)}}</span><span>持仓行情缺口 {{names(state.feed.held_missing)}}</span></div>
   <details><summary>复验与下游通知记录</summary>
    <Grid :headers="['发生时间','核验事件','用途','目标','冲突数']" :rows="state.incidents.notices.map((r:RecordRow)=>[time(r.stamp),label(r.kind),label(r.consumer)||'—',r.target,fmt(r.conflicts)])"/>
   </details>
  </section>
  </div>
  <div v-show="active==='inventory'" role="tabpanel" class="dc-panel" id="panel-inventory" aria-labelledby="tab-inventory">
   <section id="dc-assets" class="card" tabindex="-1">
    <header><h2>证券与数据资产</h2><a href="#/market">市场与证券 ›</a></header>
    <p>当前名录 {{fmt(state.stock.listed)}}　其中 ETF {{fmt(state.stock.etfs)}}　归档代码 {{fmt(state.stock.target)}}</p>
    <p v-if="marketInfo.code==='US'&&state.stock.browse?.error" role="alert">{{state.stock.browse.error}}</p>
    <template v-else-if="marketInfo.code==='US'&&state.stock.browse">
     <p>美股历史浏览库　<strong>{{fmt(state.stock.browse.instruments)}}</strong> 个代码 · {{fmt(state.stock.browse.rows)}} 条日线</p>
     <small>截至 {{state.stock.browse.last}}。仅供查询，与研究归档重叠，未合并计数。</small>
    </template>
    <label v-if="state.stock.pools.length">证券池　<select v-model="pool"><option v-for="p in state.stock.pools" :key="p.name">{{p.name}}</option></select></label>
    <p v-if="poolView">有完整日线的代码 {{pair(poolView.covered,poolView.target)}}　未匹配 {{fmt(poolView.unknown)}}　区间完整率 {{pct(ratio(poolView.full,poolView.expected))}}</p>
    <small>按代码在归档首尾观测区间统计，跨期身份和授权另行核验。</small>
    <p>公司行为 {{fmt(state.archive?.actions)}}　非常规拆股 {{fmt(state.archive?.unusual)}}　缺口 {{fmt(state.archive?.gaps)}} 段</p>
    <a href="#/quality?tab=gaps">定位缺失区间 ›</a>
   </section>
  <section class="card" id="dc-partitions" tabindex="-1">
   <header><h2>数据资产分类 · 最新分区</h2>
    <label>来源　<select v-model="source"><option value="">全部来源</option><option v-for="v in new Set(state.partitions.map(r=>r.provider).filter(Boolean))" :key="v">{{v}}</option></select></label>
    <label>类别　<select v-model="assetKind"><option value="">全部类别</option><option v-for="v in new Set(state.partitions.map(r=>r.kind))" :key="v">{{v}}</option></select></label>
   </header>
   <small>各来源及采集流分别列出，跨源重叠不合并。新增与修订按 UTC 今日批次，缺少行级证据的批次单列。实际文件占用见资产盘点。</small>
   <Grid :headers="['数据类型','采集流','来源','核验','采集授权','证券数','总记录','有效记录','完整率','新增','修订','重复','拒绝','计量 / 批次','起始','截至','最近入库','分区版本']"
    :rows="partitionRows.map(r=>[r.kind,r.stream,r.provider,r.status,grant(r.provider)?.authorized?'获准':'待核验',fmt(r.securities),fmt(r.total),fmt(r.valid),pct(ratio(r.valid,r.expected)),fmt(r.added),fmt(r.revised),fmt(r.duplicates),fmt(r.rejected),pair(r.measured,r.batches),r.first,r.last,time(r.updated),r.part_id])"/>
  </section>
  </div>
 </template>
 <nav class="module-grid" aria-label="数据工作区"><a v-for="[id,name] in pages" :key="id" :href="'#/'+id">{{name}}　›</a></nav>
</div>
</template>
