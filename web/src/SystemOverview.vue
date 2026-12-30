<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref,watch} from 'vue'
import {changes,useActivity} from './workspaceActivity'
import Icon from './Icon.vue'
import BusinessFlow from './BusinessFlow.vue'
import {groups, money, pct, tone, when, type Api, type GlobalRisk, type Job, type Ops} from './research'
import {stateNames, tradeNames, type Runtime} from './runtime'
import './overview.css'

type Collection = {
 metrics:Record<string,{value:number|null}>
 tasks:{states:Record<string,number>;blocked:number}
 feed:{status:string;alert:boolean;target:number;selected:number}
 as_of:string;last_commit?:string;level?:string;admitted:number;businesses:number
}
type Account = {id:string;name:string;mode:string;status:string}
type Metrics = {nav:number;today:number;pnl:number;net_return:number;available:number;market:number;unrealized:number;cost:number}
type Book = {id:string;mode:string;seq:number;chain:string;cash:number;fills:number;realized:number;status:string}
type Reading = Account & {metrics?:Metrics;book?:Book}
type Reconciliation = {nav_cents:number;available_cents:number;market_cents:number;realized_cents:number;unrealized_cents:number;execution_cost_cents:number;retained_marks:number}
type Evidence = {account:string;mode:string;seq:number;chain:string;cash_cents:number;pnl_cents:number;fills:number;reconciliation?:Reconciliation}
type Evaluation = {evaluation_time:string;observations:{accounts:Evidence[];account_errors:string[];account_faults:string[]}}
type Source = {
 runtime: Runtime
 portfolios:{id:string;mode:string;enabled:number;note:string;health?:string;day?:string;sessions:number;request?:string;comparison?:string}[]
 center: Collection
 jobs: Job[]
 model: {counts?:Record<string,number>;warning?:string;enabled:boolean}
 validation: {candidates:unknown[];approved:number;shadow:number;rejected:number;limited:number;alerts:number}
 simulation: Reading[]
 plan: {configured:boolean;enabled:boolean;missing:boolean;note:string}
 risk: GlobalRisk
 operations: Ops
 autonomous: {scheduler:{state:string;heartbeat?:string};agents:{agent_id:string;status:string}[];evaluation?:Evaluation}
}
type Key=keyof Source
const props=defineProps<{api:Api;environment:string}>()
const sources:Record<Key,[string,string]>={
 portfolios:['strategies/continuous','连续组合'],runtime:['runtime','系统调度'],center:['center/kpis/summary','采集'],jobs:['jobs','训练任务'],
 model:['model-center','模型版本'],validation:['profit/independent','验证'],
 simulation:['simulation','模拟账户'],plan:['automation','模拟计划'],risk:['risk/global','风险状态'],
 operations:['operations','运维'],autonomous:['autonomous','双 Agent']
}
const modules=[
 {id:'data-center',units:['data'],sources:['center']},
 {id:'model-center',units:['factor','training','model_summary'],sources:['model','jobs']},
 {id:'validation-center',units:['strategy','backtest','profit'],sources:['validation','portfolios']},
 {id:'trading-center',units:['simulation'],sources:['simulation','risk','plan']},
 {id:'system-center',units:['evolution'],sources:['operations','autonomous']}
] satisfies {id:string;units:string[];sources:Key[]}[]
const keys=Object.keys(sources) as Key[]
const readings=ref<Partial<Source>>({})
const checks=ref<Partial<Record<Key,{busy:boolean;failed:boolean;time?:string}>>>({})
const lifecycle=new AbortController()
const feed=useActivity()
const pending=new Set<Key>()
// Each source owns its request and timeout. A slow account must not hold up the other centers.
async function accounts(signal:AbortSignal){
 const directory=await props.api<{accounts:Account[]}>('simulation',{signal})
 const active=directory.accounts.filter(a=>a.status!=='ARCHIVED'&&['manual','auto','assisted'].includes(a.mode))
 return Promise.all(active.map(async a=>{
  try{
   const {metrics,book}=await props.api<{metrics:Metrics;book:Book}>('simulation/accounts/'+encodeURIComponent(a.id),{signal})
   return {...a,metrics,book,status:book?.status||a.status}
  }catch{return {...a,metrics:undefined}}
 }))
}
async function sample(key:Key){
 const previous=checks.value[key]
 if(previous?.busy){pending.add(key);return}
 checks.value[key]={failed:false,...previous,busy:true}
 const signal=AbortSignal.any([lifecycle.signal,AbortSignal.timeout(9000)])
 let failed=false
 try{
  const value=key==='simulation'?await accounts(signal):await props.api<Source[Key]>(sources[key][0],{signal})
  if(value==null)throw Error('empty response')
  if(!lifecycle.signal.aborted && !(key==='runtime'&&feed.snapshot.value))readings.value={...readings.value,[key]:value}
 }catch{
  failed=true
  if(key!=='center'&&(key!=='runtime'||!feed.snapshot.value))delete readings.value[key]
 }finally{
  if(key!=='runtime'||!feed.snapshot.value)checks.value[key]={busy:false,failed,time:new Date().toISOString()}
  if(pending.delete(key)&&!lifecycle.signal.aborted&&!document.hidden)void sample(key)
 }
}
function refresh(){if(!document.hidden)keys.filter(k=>k!=='runtime'||!feed.snapshot.value).forEach(sample)}
watch([feed.snapshot,feed.status],([value,state])=>{
 if(value){
  readings.value.runtime=value
  checks.value.runtime={busy:false,failed:state!=='已连接',time:value.observed}
 }
},{immediate:true})
for(const group of modules){
 watch(changes(...group.units),value=>{
  if(value&&!document.hidden)group.sources.forEach(sample)
 })
}
let centerTimer=0
const clock=ref(Date.now())
onMounted(()=>{
 centerTimer=window.setInterval(()=>{
  clock.value=Date.now()
  if(!document.hidden&&feed.status.value!=='已连接'&&!checks.value.center?.busy)void sample('center')
 },3000)
 refresh()
 document.addEventListener('visibilitychange',refresh)
})
onBeforeUnmount(()=>{
 window.clearInterval(centerTimer)
 lifecycle.abort()
 document.removeEventListener('visibilitychange',refresh)
})
const label:Record<string,string>={
 NORMAL:'运行中',PAUSED:'暂停',REDUCE_ONLY:'仅减仓',RESTRICTED:'限制新增',EMERGENCY_STOP:'冻结',
 RECONCILING:'待对账',manual:'手动',auto:'自主',assisted:'辅助',RUNNING:'运行中',IDLE:'空闲',
 WAITING_FOR_BUDGET:'等待额度',WAITING_FOR_APPROVAL:'等待审批',WAITING_FOR_AUTH:'等待认证',
 WAITING_FOR_DATA:'等待数据',STOPPED:'已停止',OFFLINE:'离线',FAILED:'失败',BLOCKED:'阻塞'
}
const display=(s?:string)=>s?label[s]||s:'—'
const count=(v?:number|null)=>v==null?'—':v.toLocaleString('zh-CN')
const usd=(v?:number)=>v==null?'—':(v<0?'-':'')+'$'+money(Math.abs(v)/100)
// The directory, book and scheduled evaluation refresh independently.
function auditStatus(a:Reading){
 const obs=readings.value.autonomous?.evaluation?.observations
 const {book:b,metrics:m}=a
 if(obs?.account_errors?.includes(a.id))return '核对异常'
 if(obs?.account_faults?.includes(a.id)||a.status==='RECONCILING')return '隔离中'
 const proof=obs?.accounts?.find(item=>item.account===a.id)
 if(!b||!m||!proof||b.id!==a.id||!b.chain||b.mode!==a.mode||proof.mode!==b.mode||
    proof.seq!==b.seq||proof.chain!==b.chain||proof.cash_cents!==b.cash||
    proof.fills!==b.fills||proof.pnl_cents!==m.pnl)return '待核对'
 const r=proof.reconciliation
 if(!r)return '基础核对相符'
 if(r.nav_cents!==m.nav||r.available_cents!==m.available||r.market_cents!==m.market||
    r.unrealized_cents!==m.unrealized||r.realized_cents!==b.realized||r.execution_cost_cents!==m.cost)return '待核对'
 if(r.retained_marks)return '沿用上次估值'
 return b.fills?'逐笔核对相符':'余额相符'
}
const accountRows=computed(()=>readings.value.simulation?.map(a=>{
 const result=auditStatus(a)
 const time=readings.value.autonomous?.evaluation?.evaluation_time
 return {...a,result,verifiedAt:time&&result.endsWith('相符')?when(time):'—'}
}))
const rt=computed(()=>readings.value.runtime)
const cards=computed(()=>modules.map(module=>{
 const {center,jobs,model,validation,portfolios,simulation,plan,risk,operations,autonomous}=readings.value
 const group=groups.find(g=>g.items[0][0]===module.id)!
 const units=rt.value?.centers.filter(c=>module.units.includes(c.key))||[]
 const running=units.some(c=>c.running>0)
 const waiting=units.some(c=>c.waiting>0)
 const concerns:string[]=[]
 for(const c of units)if(c.state.endsWith('离线')||c.state==='原调度已停')concerns.push(c.name+' · '+c.state)
 const metrics:[string,string][]=[]
 switch(module.id){
  case 'data-center':{
   const value=(key:string)=>center?.metrics?.[key]?.value
   const expired=checks.value.center?.failed||!!center&&clock.value-Date.parse(center.as_of)>12000
   metrics.push(['实时行情',expired?'数据过期':center?.feed?.status||'—'],
    ['行情有效覆盖',value('fresh')==null?(center?'待核验':'—'):pct(value('fresh'))],
    ['有效入库 / 秒',value('rate')==null&&center?'暂无样本':count(value('rate'))],['今日新增 UTC',value('added')==null&&center?'待核验':count(value('added'))],
    ['近一年 OHLCV',pct(value('complete'))],['回测质量评分',value('score')?.toLocaleString('zh-CN',{maximumFractionDigits:2})??'—'],
    ['完全可用业务',center?count(center.admitted)+' / '+count(center.businesses):'—'],['阻塞任务',count(center?.tasks?.blocked)])
   if(expired)concerns.push('数据过期，保留上次有效结果')
   if(center?.feed?.alert||center?.level&&center.level!=='P3')concerns.push([center?.level,center.feed?.status].filter(Boolean).join(' · '))
   break
  }
  case 'model-center':{
   const versions=(state:string)=>model?.counts?count(model.counts[state]??0):'—'
   metrics.push(['正在训练',count(jobs?.filter(j=>j.state==='running').length)],['等待训练',count(jobs?.filter(j=>j.state==='queued').length)],
    ['候选版本',versions('candidate')],['已验证版本',versions('validated')],['模拟准入',versions('paper')],['训练计划配置',model?(model.enabled?'已启用':'未启用'):'—'])
   if(model?.warning)concerns.push(model.warning)
   break
  }
  case 'validation-center':
   metrics.push(['验证候选',count(validation?.candidates?.length)],['已批准',count(validation?.approved)],
    ['影子观察',count(validation?.shadow)],['受限',count(validation?.limited)],['已拒绝',count(validation?.rejected)],['预警',count(validation?.alerts)])
   if(portfolios?.some(p=>p.note?.startsWith('组合暂停')||p.enabled&&p.health==='suspended'))concerns.push('组合运行受限，请检查日结和风控记录')
   if(portfolios?.some(p=>p.comparison==='awaiting_cost'))concerns.push('前瞻对照已封存，等待运营费用凭据')
   if(validation?.alerts)concerns.push('有 '+validation.alerts+' 项验证预警')
   break
  case 'trading-center':
   metrics.push(['模拟账户',count(simulation?.length)],['交易授权',rt.value?tradeNames[rt.value.trading.mode]:'—'],
    ['风险状态',risk?(risk.frozen?'全局冻结':'未冻结'):'—'],['模拟计划',plan?(!plan.configured?'未配置':plan.enabled?'已启用':'已暂停'):'—'])
   if(plan?.missing)concerns.push(plan.note||'计划等待行情')
   if(simulation?.some(a=>!a.metrics))concerns.push('部分账户数据不可用')
   if(accountRows.value?.some(a=>['核对异常','隔离中'].includes(a.result)))concerns.push('存在账务异常或隔离账户')
   break
  case 'system-center':{
   const resources=rt.value?.resources
   const agent=(id:string)=>display(autonomous?.agents.find(a=>a.agent_id===id)?.status)
   metrics.push(['工程调度',display(autonomous?.scheduler.state)],['Agent A · 开发',agent('AGENT_A')],['Agent B · 验收',agent('AGENT_B')],
    ['训练并发位',count(operations?.training_concurrency)],['可用磁盘',resources?.free_bytes!=null?(resources.free_bytes/2**30).toFixed(1)+' GiB':'—'],
    ['备份核验',operations?.backup?(operations.backup.available?'已核验':'未登记'):'—'])
   if(autonomous?.agents.some(a=>a.status==='WAITING_FOR_BUDGET'))concerns.push('工程任务等待额度恢复')
   if(operations?.backup&&!operations.backup.available)concerns.push('未登记可核验备份')
   break
  }
 }
 const inputs:Key[]=['runtime',...module.sources]
 const failures=inputs.filter(k=>checks.value[k]?.failed)
 const initial=inputs.some(k=>!checks.value[k]?.time)
 const checking=inputs.some(k=>checks.value[k]?.busy)
 const stamp=inputs.map(k=>checks.value[k]?.time||'').filter(Boolean).sort()[0]
 const closed=units.filter(c=>!c.enabled)
 const failed=units.find(c=>c.enabled&&c.failed)
 const restricted=units.find(c=>c.enabled&&(!c.permitted||c.native===false||['等待数据','等待条件'].includes(c.state)))
 if(restricted?.state.startsWith('等待')&&restricted.note)concerns.unshift(restricted.note)
 const frozen=module.id==='trading-center'&&risk?.frozen
 let status=running?'运行中':waiting?'排队中':'空闲',level='normal'
 if(failed||frozen){
  status='异常';level='error'
  concerns.unshift(frozen?risk?.reason||'全局冻结已生效':failed?.note||'任务执行失败')
 }else if(closed.length===units.length&&units.length){
  status=running?'收尾中':'已关闭';level='pending'
  concerns.unshift('该中心已停止领取新任务')
 }else if(restricted||closed.length||concerns.length){
  status='需关注';level='warning'
  if(closed.length)concerns.unshift(closed.map(c=>c.name).join('、')+'已关闭')
  if(restricted&&!restricted.state.startsWith('等待'))concerns.unshift(restricted.name+' · '+restricted.state)
 }
 if(failures.length){
  concerns.unshift(failures.map(k=>sources[k][1]).join('、')+'读取失败，等待自动重试')
  if(!frozen){status='数据受限';level='error'}
 }else if(initial&&!frozen){status='读取中';level='pending'}
 return {id:module.id,name:group.label,icon:group.icon,metrics,units,status,level,
  checking,stamp,issue:[...new Set(concerns)].join(' · ')}
}))
</script>

<template>
 <section class="system-overview" aria-label="各中心运行状态">
  <div class="overview-strip" :class="{limited:rt?.state!=='RUNNING'}">
   <strong><i/>{{rt?stateNames[rt.state]:'系统状态待核验'}}</strong>
   <span>{{props.environment==='paper'?'模拟环境':props.environment==='research'?'研究环境':'环境待核验'}}</span>
   <span>运行 {{count(rt?.centers.reduce((n,c)=>n+c.running,0))}} · 排队 {{count(rt?.centers.reduce((n,c)=>n+c.waiting,0))}}</span>
   <span>系统采样 {{rt?.observed?when(rt.observed):'—'}}</span>
   <small>运行推送 · {{feed.status.value}}</small>
  </div>
  <BusinessFlow v-if="rt?.pipeline" :flow="rt.pipeline" :offline="feed.status.value!=='已连接'"/>
  <div class="overview-center-grid">
   <article v-for="card in cards" :key="card.id" class="card overview-center" :data-center="card.id" :aria-busy="card.checking" :aria-label="card.name" :class="card.level">
    <header><Icon :name="card.icon"/><h3><a class="wf-nav" :href="'#/'+card.id">{{card.name}} <Icon name="right"/></a></h3><span class="center-state">{{card.status}}</span></header>
    <dl>
     <div v-for="[title,val] in card.metrics" :key="title"><dt>{{title}}</dt><dd :title="val">{{val}}</dd></div>
    </dl>
    <div v-if="card.id==='validation-center'" class="wf-portfolio-link">
     <a class="wf-nav" href="#/portfolio">连续组合与进化 <Icon name="right"/></a>
     <span v-if="readings.portfolios">演练 {{readings.portfolios.filter(p=>p.mode==='rehearsal').length}} · 前瞻 {{readings.portfolios.filter(p=>p.mode==='observe').length}}</span>
     <span v-else>{{checks.portfolios?.failed?'组合状态不可用':'正在核验'}}</span>
    </div>
    <template v-if="card.id==='trading-center'">
     <div v-if="readings.simulation?.length" class="scroll" tabindex="0">
      <table aria-label="模拟账户实时指标">
       <thead><tr><th>账户</th><th>模式</th><th>状态</th><th>独立核对</th><th>净资产</th><th>可用资金</th><th>当日盈亏</th><th>累计净收益</th><th>净收益率</th><th>核对时间</th></tr></thead>
       <tbody><tr v-for="a in accountRows" :key="a.id">
        <td>{{a.name}}</td><td>{{display(a.mode)}}</td><td>{{a.metrics?display(a.status):'数据不可用'}}</td>
        <td>{{a.result}}</td><td class="af-number">{{usd(a.metrics?.nav)}}</td><td class="af-number">{{usd(a.metrics?.available)}}</td><td :class="tone(a.metrics?.today)">{{usd(a.metrics?.today)}}</td>
        <td :class="tone(a.metrics?.pnl)">{{usd(a.metrics?.pnl)}}</td><td :class="tone(a.metrics?.net_return)">{{pct(a.metrics?.net_return,true)}}</td><td>{{a.verifiedAt}}</td>
       </tr></tbody>
      </table>
     </div>
     <p v-else-if="readings.simulation">暂无在用模拟账户</p>
    </template>
    <template v-if="card.id==='data-center'&&readings.center">
     <p>最近入库 {{readings.center.last_commit?when(readings.center.last_commit):'—'}} · 指标 {{readings.center.as_of?when(readings.center.as_of):'—'}} · 最高等级 {{readings.center.level||'无'}}</p>
     <p>权限受限 {{readings.center.tasks?.states?.locked??0}} · 等额度 {{readings.center.tasks?.states?.quota??0}} · 待重试 {{readings.center.tasks?.states?.retry??0}}</p>
    </template>
    <p v-if="card.id==='system-center'">调度器心跳 {{readings.autonomous?.scheduler.heartbeat?when(readings.autonomous.scheduler.heartbeat):'—'}}</p>
    <div class="live-units" v-for="unit in card.units" :key="unit.key">
     <div><span>{{unit.name}}</span><b>{{unit.state}}</b><span>运行 {{unit.running}} · 排队 {{unit.waiting}}</span></div>
     <p v-if="unit.running||unit.waiting">{{unit.task||unit.note||'任务待更新'}} <strong v-if="unit.progress!=null">{{Math.round(unit.progress)}}%</strong></p>
     <progress v-if="unit.running&&unit.progress!=null" :value="unit.progress" max="100" :aria-label="unit.name+'进度'"/>
    </div>
    <p class="center-issue" v-if="card.issue">{{card.issue}}</p>
    <div class="center-meta"><span>{{card.checking?'正在更新':card.level==='error'?'最近检查':'数据读取'}} {{card.stamp?when(card.stamp):'—'}}</span></div>
   </article>
  </div>
 </section>
</template>
