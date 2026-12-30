<script setup lang="ts">
import {computed,ref,shallowRef,onMounted,onUnmounted,watch} from 'vue'
import {groups, type Api} from './research'
import Grid from './ProfitTable.vue'
import DataTrend from './DataTrend.vue'
import './data-center.css'

const props=defineProps<{api:Api;openEvents:(signal:AbortSignal)=>Promise<Response>;refreshKey?:number}>()
type RecordRow=Record<string,any>
type Point=Record<string,number|null>
type Snapshot={
 as_of:string;assessed:string;enabled:boolean;configured:boolean;tasks:RecordRow;flow:RecordRow
 feed:RecordRow;providers:RecordRow[];incidents:RecordRow;open:number|null;stock:RecordRow
 valid:number|null;total:number|null;checked:number;last_commit:string|null;quarantined:number|null
 archive:RecordRow|null;windows:RecordRow[];quality:RecordRow|null;weights:Record<string,number>
 uses:RecordRow[];readiness:number|null
}
const state=shallowRef<Snapshot>(),busy=ref(false),error=ref(''),trendError=ref(''),push=ref(false)
const periods=[['15m','15分钟'],['1h','1小时'],['24h','24小时'],['7d','7天'],['30d','30天']]
const period=ref('1h'),points=shallowRef<Point[]>([]),step=ref(1),metric=ref('rate')
const primary=[['rate','有效入库'],['rx','接收']]
const series:Record<string,string[][]>={
 rate:primary,lag:[['lag','接收延迟 P95']],fresh:[['fresh','实时有效覆盖率']],
 complete:[['complete','完整 OHLCV 覆盖率']],readiness:[['readiness','业务数据可用率']],
 issues:[['issues','待处理异常']],score:[['score','数据质量评分']]
}
const units:Record<string,string>={rate:'条/s',lag:'ms',fresh:'%',complete:'%',readiness:'%',issues:'项',score:'分'}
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
const pair=(n?:number,d?:number)=>fmt(n)+' / '+fmt(d)
const time=(s?:string|number|null)=>s==null?'—':new Date(s).toLocaleString('zh-CN',{hour12:false})
const ms=(n?:number|null)=>n==null?'暂无样本':fmt(n)+' ms'
const duration=(n?:number|null)=>n==null?'—':n>3600?fmt(n/3600)+' 小时':n>60?fmt(n/60)+' 分钟':fmt(n)+' 秒'
const names=(v:string[])=>v.length?v.join('、'):'—'
const overall=computed(()=>state.value?.windows.at(-1))
const active=ref(''),pool=ref('归档代码')
const poolView=computed(()=>state.value?.stock.pools.find((p:RecordRow)=>p.name===pool.value))
function jump(id:string){
 active.value=id
 const el=document.getElementById('dc-'+id)
 el?.focus({preventScroll:true})
 el?.scrollIntoView({behavior:'instant',block:'start'})
}
const cards=computed(()=>{
 const s=state.value
 if(!s)return []
 const f=s.feed,a=overall.value,q=s.quality,w=s.stock
 return [
  {name:'归档有效覆盖证券',key:'covered',target:'assets',value:fmt(w.covered),hint:'至少 1 条完整日线 · 共 '+fmt(w.target)+' 个代码'},
  {name:'采集分区有效记录',key:'valid',target:'volume',value:fmt(s.valid),hint:'不含独立浏览库 · 今日新增 '+fmt(s.flow.added)},
  {name:'实时采集速度',key:'rate',target:'flow',value:s.flow.rate==null?'暂无样本':fmt(s.flow.rate)+' 条/s',hint:'近60秒 · 接收 '+fmt(s.flow.rx)+' 条/s'},
  {name:'实时行情状态',key:'fresh',target:'live',value:f.status,hint:'有效 '+pct(f.ratio)+' · P95 '+ms(f.latency[1]),warn:f.alert},
  {name:'历史数据完整率',key:'complete',target:'history',value:pct(ratio(a?.observed,a?.expected)),hint:'50年成分 OHLCV · 未知 '+fmt(a?.unknown_days)+' 天',warn:a&&a.observed<a.expected},
  {name:'数据质量评分',key:'score',target:'quality',value:q?fmt(q.score)+' 分 · '+q.grade:'待核验',hint:'归档回测 · 否决 '+fmt(q?.veto.length)+' 项',warn:q&&!q.admitted},
  {name:'业务数据可用率',key:'readiness',target:'uses',value:pct(s.readiness),hint:'完全可用 '+s.uses.filter(r=>r.status==='可用').length+' / 6 个用途',warn:s.readiness!=null&&s.readiness<1},
  {name:'待处理事项',key:'issues',target:'issues',value:fmt(s.open),hint:'等额度 '+fmt(s.tasks.states?.quota??0)+' · 授权受限 '+fmt(s.tasks.states?.locked??0)+' · 其他 '+fmt(s.open==null?null:s.open-(s.tasks.states?.quota??0)-(s.tasks.states?.locked??0)),warn:!!s.open}
 ]
})
function line(key:string){
 const data=points.value.map(p=>p[key]),valid=data.filter((v):v is number=>v!=null)
 if(valid.length<2)return ''
 const lo=Math.min(...valid),span=Math.max(...valid)-lo
 return data.map((v,i)=>v==null?'':(i&&data[i-1]!=null?'L':'M')+(i/(data.length-1)*88).toFixed(2)+' '+(span?22-20*(v-lo)/span:12).toFixed(2)).join(' ')
}
function delta(key:string){
 const last=points.value.at(-1)?.[key],before=points.value.at(-2)?.[key]
 if(last==null||before==null)return '暂无对比'
 const v=last-before
 if(v===0)return '持平'
 return (v>0?'↑ ':'↓ ')+(['fresh','complete','readiness'].includes(key)?fmt(Math.abs(v)*100)+' 个百分点':fmt(Math.abs(v)))
}
let controller:AbortController|undefined,alerts:AbortController|undefined,historyRequest:AbortController|undefined
import {changes} from './workspaceActivity'
let queued=false,retry=0,destroyed=false
const notice=ref(''),lastAlert=ref('')
async function refresh(){
 if(destroyed||document.hidden)return
 if(busy.value){queued=true;return}
 queued=false
 busy.value=true
 controller=new AbortController()
 const timeout=window.setTimeout(()=>controller?.abort(),18000)
 try{
  const d=await props.api<Snapshot>('center/kpis',{signal:controller.signal})
  const signature=JSON.stringify([d.open,d.feed.status,d.incidents.items.slice(0,5).map((r:RecordRow)=>r.id),d.tasks.problems.filter((r:RecordRow)=>r.state!=='running').map((r:RecordRow)=>r.key_id)])
  if(lastAlert.value&&signature!==lastAlert.value)notice.value=time(d.as_of)+' · 行情'+d.feed.status+' · 待处理 '+fmt(d.open)+' 项'
  lastAlert.value=signature
  state.value=d
  error.value=''
 }catch{if(!destroyed)error.value=state.value?'指标更新失败，当前显示上次有效结果，数据已过期。':'暂时无法读取监控指标，请重试。'}
 finally{clearTimeout(timeout);busy.value=false;if(queued)void refresh()}
}
async function trends(){
 if(destroyed||document.hidden)return
 historyRequest?.abort()
 const request=historyRequest=new AbortController()
 try{
  const r=await props.api<{points:Point[];step:number}>('center/kpis/trends?period='+period.value,{signal:request.signal})
  if(request!==historyRequest)return
  points.value=r.points;step.value=r.step;trendError.value=''
 }catch{if(!request.signal.aborted)trendError.value='趋势更新失败'}
}
async function listen(){
 if(document.hidden||destroyed||alerts)return
 const request=alerts=new AbortController()
 try{
  const response=await props.openEvents(request.signal)
  if(!response.ok||!response.body)throw Error()
  const reader=response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer=''
  while(!request.signal.aborted){
   const {value,done}=await reader.read()
   if(done)break
   buffer+=value
   if(buffer.includes('\n\n')){
    push.value=true
    if(buffer.includes('event: status'))void refresh()
    buffer=buffer.slice(buffer.lastIndexOf('\n\n')+2)
   }
  }
 }catch{/* The workspace feed still delivers collector changes during reconnection. */}
 finally{
  if(alerts===request){alerts=undefined;push.value=false}
  if(!destroyed&&!document.hidden&&!request.signal.aborted)retry=window.setTimeout(listen,12000)
 }
}
function sync(){void refresh();void trends()}
function visibility(){
 window.clearTimeout(retry)
 if(document.hidden){alerts?.abort();alerts=undefined;push.value=false;historyRequest?.abort()}
 else {sync();void listen()}
}
watch(period,()=>{points.value=[];void trends()})
watch(()=>props.refreshKey,sync)
watch(changes('data'),next=>{if(next)sync()})
onMounted(()=>{
 visibility()
 document.addEventListener('visibilitychange',visibility)
})
onUnmounted(()=>{
 destroyed=true;clearTimeout(retry)
 document.removeEventListener('visibilitychange',visibility)
 controller?.abort();alerts?.abort();historyRequest?.abort()
})
</script>

<template>
<div class="module-center dc" data-testid="data-dashboard">
 <header class="dc-head">
  <div><h1>数据管理中心</h1><small>美股 · 研究与模拟　{{state?.feed.regular?'正常交易时段':state?'非正常交易时段':'市场时段待核验'}}</small></div>
  <div class="dc-tools">
   <span v-if="state" class="dc-pill" :class="{positive:state.enabled&&!error}">{{error?'状态过期':state.enabled?'采集已启用':state.configured?'调度受限':'采集已暂停'}}</span>
   <small>{{push?'事件推送':'告警推送待连接'}} · {{time(state?.as_of)}}</small>
   <button class="plain" :disabled="busy" @click="sync">{{busy?'更新中…':'刷新'}}</button>
  </div>
 </header>
 <p v-if="error" class="alert" role="alert">{{error}}</p>
 <div v-if="!state&&!error" class="card" role="status">正在读取采集、行情和准入状态…</div>
 <template v-if="state">
  <div class="dc-gates" aria-label="业务准入">
   <button v-for="u in state.uses" :key="u.key" class="dc-gate" :title="u.reasons.join(' · ')||'已满足当前数据要求'" @click="jump('uses')">
    {{label(u.key)}} <strong :data-state="error?'待核验':u.status">{{error?'已过期':u.status}}</strong>
   </button>
  </div>
  <div role="status" aria-live="polite" v-if="notice" class="dc-notice">
   <button class="link" @click="jump('issues')">{{notice}}　查看变化 ›</button><button class="plain" aria-label="关闭通知" @click="notice=''">×</button>
  </div>
  <div class="dc-cards">
   <button v-for="c in cards" :key="c.key" class="dc-metric" :data-kpi="c.key" :class="{warning:c.warn,current:active===c.target}" :aria-label="c.name+' '+c.value+'，查看明细'" @click="jump(c.target)">
    <span class="dc-title">{{c.name}} <span>↘</span></span>
    <strong>{{c.value}}</strong><small>{{c.hint}}</small>
    <span class="dc-delta" :title="'与上一采样周期对比 · '+time(state.assessed)">{{delta(c.key)}}
     <svg viewBox="0 0 88 24" aria-hidden="true" v-if="line(c.key)"><path :d="line(c.key)" fill="none" stroke="currentColor" stroke-width="1.7"/></svg>
    </span>
   </button>
  </div>
  <div class="dc-split">
   <section class="card" id="dc-flow" tabindex="-1">
    <header><h2>采集与质量趋势</h2>
     <select v-model="period" aria-label="趋势时间范围"><option v-for="[value,name] in periods" :key="value" :value="value">{{name}}</option></select>
    </header>
    <div class="dc-tools">
     <select v-model="metric" aria-label="趋势指标"><option v-for="(v,k) in series" :value="k" :key="k">{{v[0][1]}}</option></select>
     <small>{{trendError||('每 '+step+' 分钟取样 · '+points.length+' 个点')}}</small>
    </div>
    <DataTrend :points="points" :series="series[metric]" :unit="units[metric]" :step="step"/>
    <small>近60秒有效入库 {{fmt(state.flow.rate)}} 条/s　下载 {{fmt(state.flow.bytes_s)}} B/s　最近提交 {{time(state.last_commit)}}</small>
   </section>
   <section class="card" id="dc-live" tabindex="-1">
    <header><h2>实时行情</h2><small>{{state.feed.feed}} · {{state.feed.connected?'已连接':state.feed.status}}</small></header>
    <div class="dc-funnel">
     <div v-for="[k,name] in [['target','目标'],['selected','计划'],['confirmed','确认'],['received','接收'],['fresh','时效有效']]" :key="k">
      <strong>{{!state.feed.enabled&&k!=='target'?'—':fmt(state.feed[k])}}</strong><small>{{name}}</small>
     </div>
    </div>
    <Grid :headers="['延迟 · 近60秒','P50','P95','P99']" :rows="[['行情接收',...([0,1,2].map(i=>ms(state!.feed.latency[i])))],['提交入库',...([0,1,2].map(i=>ms(state!.feed.commit[i])))]]"/>
    <p>有效覆盖 {{pct(state.feed.ratio)}}　持仓 {{pair(state.feed.held_fresh,state.feed.held)}}　重连 {{fmt(state.feed.reconnects)}} 次</p>
    <small>双边报价及成交均在 {{fmt(state.feed.age_limit_ms/1000)}} 秒内 · 延迟样本 {{fmt(state.feed.samples)}} 条</small>
    <details><summary>订阅缺口与断流</summary>
     <p>未计划 {{names(state.feed.unplanned)}}　未确认 {{names(state.feed.unconfirmed)}}　未达时效 {{names(state.feed.missing)}}</p>
     <p>停牌 {{names(state.feed.halted)}}　持仓缺口 {{names(state.feed.held_missing)}}　影响模拟账户 {{fmt(state.feed.affected_accounts)}} 个</p>
     <p>断连 {{ms(state.feed.outage_ms)}}　距最近接收 {{ms(state.feed.silence_ms)}}　最大行情年龄 {{ms(state.feed.max_age_ms)}}</p>
    </details>
   </section>
  </div>
  <section class="card" id="dc-history" tabindex="-1">
   <header><h2>历史数据覆盖矩阵</h2><strong>最新完整交易日　{{overall?.last_complete||'待核验'}}</strong></header>
   <small>历史指数当日成分 · 已结束的交易日 · 覆盖率按已知应有记录计算，未知天数单列</small>
   <Grid :headers="['回溯区间','交易日','记录覆盖率','有效价格率','完整 OHLCV 率','完整交易日率','缺失或不完整','未知天数','最近完整日']"
    :rows="state.windows.map(r=>[r.years+' 年',fmt(r.days),pct(ratio(r.records,r.expected)),pct(ratio(r.priced,r.expected)),pct(ratio(r.observed,r.expected)),pct(ratio(r.complete,r.days)),r.expected?fmt(r.expected-r.observed):'—',fmt(r.unknown_days),r.latest||'—'])"/>
   <small v-if="!state.windows.length">等待归档版本与历史覆盖摘要核验。数据未通过时不推算覆盖率。</small>
  </section>
  <div class="dc-split">
   <section id="dc-assets" class="card" tabindex="-1">
    <header><h2>证券与数据资产</h2><a href="#/market">市场与证券 ›</a></header>
    <p>当前名录 {{fmt(state.stock.listed)}}　其中 ETF {{fmt(state.stock.etfs)}}　归档代码 {{fmt(state.stock.target)}}</p>
    <p v-if="state.stock.browse?.error" role="alert">{{state.stock.browse.error}}</p>
    <template v-else-if="state.stock.browse">
     <p>美股历史浏览库　<strong>{{fmt(state.stock.browse.instruments)}}</strong> 个代码 · {{fmt(state.stock.browse.rows)}} 条日线</p>
     <small>截至 {{state.stock.browse.last}}。仅供查询，与研究归档重叠，未合并计数。</small>
    </template>
    <label v-if="state.stock.pools.length">证券池　<select v-model="pool"><option v-for="p in state.stock.pools" :key="p.name">{{p.name}}</option></select></label>
    <p v-if="poolView">有完整日线的代码 {{pair(poolView.covered,poolView.target)}}　未匹配 {{fmt(poolView.unknown)}}　区间完整率 {{pct(ratio(poolView.full,poolView.expected))}}</p>
    <small>按代码在归档首尾观测区间统计，跨期身份和授权另行核验。</small>
    <p>公司行为 {{fmt(state.archive?.actions)}}　非常规拆股 {{fmt(state.archive?.unusual)}}　缺口 {{fmt(state.archive?.gaps)}} 段</p>
    <a href="#/sources">核对证券和数据版本 ›</a>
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
    <small>归档评分 · 最新分区检查覆盖 {{pct(ratio(state.checked,state.total))}} · {{time(state.assessed)}}</small>
   </section>
  </div>
  <section id="dc-uses" class="card" tabindex="-1">
   <header><h2>业务准入与数据需求</h2><strong>{{pct(state.readiness)}}</strong></header>
   <Grid :headers="['业务用途','数据准入','评分','门槛','满足 / 已登记','受限原因']" :rows="state.uses.map(u=>[label(u.key),error?'已过期':u.status,fmt(u.score),u.minimum,u.required?pair(u.ok,u.required):'待核验',u.reasons.join('、')||'—'])"/>
   <small>统计已核验的归档或实时分区及登记需求。缺证用途单列。此处只评估数据条件，模拟账户授权另行核对。</small>
  </section>
  <section class="card" id="dc-volume" tabindex="-1">
   <header><h2>数据入库与采集任务</h2><a href="#/sources">调度与额度 ›</a></header>
   <Grid :headers="['今日 UTC','新增','修订','重复','隔离','已计量 / 批次','已核验有效量','最新分区总量']"
    :rows="[['记录数',fmt(state.flow.added),fmt(state.flow.revised),fmt(state.flow.duplicates),fmt(state.flow.rejected),pair(state.flow.measured,state.flow.batches),fmt(state.valid),fmt(state.total)]]"/>
   <small>有效量按各数据流最新分区求和，归档仅计完整日线。跨来源独立计量。缺少行级对比的替换批次不计新增。</small>
   <p v-if="state.tasks.today">今日成功 {{pair(state.tasks.today.succeeded,state.tasks.today.finished)}} 次　成功率 {{pct(ratio(state.tasks.today.succeeded,state.tasks.today.finished))}}　权限或质量阻塞 {{fmt(state.tasks.today.stopped)}} 次　补采执行 {{fmt(state.tasks.today.repairs)}} 次</p>
   <div class="dc-tools"><span v-for="(n,key) in state.tasks.states" :key="key" class="dc-pill">{{label(String(key))}} {{fmt(Number(n))}}</span><span>超期 {{fmt(state.tasks.overdue)}} 项</span></div>
   <div class="dc-tools">
    <strong>已规划日线回填　{{pair(state.tasks.backfill.done,state.tasks.backfill.planned)}}</strong>
    <progress v-if="state.tasks.backfill.planned" :max="state.tasks.backfill.planned" :value="state.tasks.backfill.done"/>
    <small>剩余时间 {{state.tasks.backfill.eta_s==null?'暂不可估算':duration(state.tasks.backfill.eta_s)}} · 近15分钟速度估算</small>
   </div>
   <Grid :headers="['采集任务','状态','尝试','说明','最近检查','下次调度']" :rows="state.tasks.problems.map((t:RecordRow)=>[t.key_id,label(t.state),t.attempts,t.state==='quota'?'等待额度恢复后自动调度':t.message||'—',time(t.checked),t.due?time(t.due*1000):'—'])"/>
  </section>
  <section class="card" id="dc-providers" tabindex="-1">
   <header><h2>数据源健康与额度</h2><small>本地预算 · 每日 UTC 重置 · 供应商实际余额未知</small></header>
   <Grid :headers="['来源','配置','今日任务成功率','任务 P95','分钟用量 / 上限','今日用量 / 上限','本地剩余','限流','超时','今日最近成功']"
    :rows="state.providers.map(p=>[p.provider,p.ready?'已配置':p.authorized?'待配置':'授权受限',p.tasks?pct(ratio(p.ok,p.tasks)):'暂无样本',ms(p.p95),pair(p.current,p.minute),pair(p.used,p.limit),fmt(p.remaining),p.tasks?p.throttled:'—',p.tasks?p.timeouts:'—',time(p.last_ok)])"/>
  </section>
  <section class="card" id="dc-issues" tabindex="-1">
   <header><h2>异常与自动修复</h2><a href="#/sources">查看阻塞任务 ›</a></header>
   <div class="dc-tools"><span>今日新增 {{fmt(state.incidents.new)}} 项</span><span>正在补采 {{fmt(state.incidents.repairing)}} 项</span><span>阻塞任务 {{fmt(state.tasks.blocked)}} 项</span><span v-if="state.feed.alert">行情告警 · {{state.feed.status}}</span></div>
   <p>数据隔离 {{fmt(state.quarantined)}} 条　待修复 {{fmt(state.incidents.counts.repair??0)}} 项　待复核 {{fmt(state.incidents.counts.quarantine??0)}} 项　今日恢复 {{fmt(state.incidents.recovered)}} 项　平均恢复 {{duration(state.incidents.mttr_s)}}</p>
   <small>待处理按分区事件、阻塞任务和行情告警分别计数。下表列出最近 50 个未解决分区事件。</small>
   <Grid :headers="['数据流','状态','问题','发现时间','分区']" :rows="state.incidents.items.map((r:RecordRow)=>[r.stream,label(r.state),r.reason,time(r.opened),r.part_id])"/>
   <div class="dc-tools"><strong>已确认下游影响</strong><span v-if="!state.incidents.effects.length">暂无已登记依赖</span><span v-for="r in state.incidents.effects" :key="r.consumer">{{label(r.consumer)}} {{fmt(r.n)}}</span><span>持仓行情缺口 {{names(state.feed.held_missing)}}</span></div>
   <details><summary>复验与下游通知记录</summary>
    <Grid :headers="['发生时间','核验事件','用途','目标','冲突数']" :rows="state.incidents.notices.map((r:RecordRow)=>[time(r.stamp),label(r.kind),label(r.consumer)||'—',r.target,fmt(r.conflicts)])"/>
   </details>
  </section>
 </template>
 <nav class="module-grid" aria-label="数据工作区"><a v-for="[id,name] in pages" :key="id" :href="'#/'+id">{{name}}　›</a></nav>
</div>
</template>
