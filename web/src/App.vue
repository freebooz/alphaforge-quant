<script setup lang="ts">
import { provideNumbers, timeNo } from "./display"
import {computed, ref, onMounted, onBeforeUnmount, watch} from 'vue'
import CenterActivity from './CenterActivity.vue'
import {changes,useActivity} from './workspaceActivity'
import Icon from './Icon.vue'
import ModuleCenter from './ModuleCenter.vue'
import DataCenterOverview from './DataCenterOverview.vue'
import IndependentCenter from './IndependentCenter.vue'
import ValidationDashboard from './ValidationDashboard.vue'
import WorkspaceMenu from './WorkspaceMenu.vue'
import { centerPages } from './centers'
import StudioCopyright from './StudioCopyright.vue'
import TerminalBar from './TerminalBar.vue'
import RuntimeControl from './RuntimeControl.vue'
import AutonomousPanel from './AutonomousPanel.vue'
import CollectionCenter from './CollectionCenter.vue'
import type {Trading} from './runtime'
import MarketOverview from './MarketOverview.vue'
import Overview from './Overview.vue'
import SystemOverview from './SystemOverview.vue'
import DataWorkbench from './Workbench.vue'
import AutomationPanel from './AutomationPanel.vue'
import BacktestPanel from './BacktestPanel.vue'
import HistoricalCenter from './HistoricalCenter.vue'
import ModelPanel from './ModelPanel.vue'
import ModelCenterV5 from './ModelCenterV5.vue'
import ModelTrainingLive from './ModelTrainingLive.vue'
import ModelNetwork from './ModelNetwork.vue'
import FactorLab from './FactorLab.vue'
import StrategyCenter from './StrategyCenter.vue'
import StrategyContinuous from './StrategyContinuous.vue'
import './workflow.css'
import ValidationPanel from './ValidationPanel.vue'
import ProfitCenter from './ProfitCenter.vue'
import AccountPanel from './AccountPanel.vue'
import SimulationCenter from './SimulationCenter.vue'
import Operations from './Operations.vue'
import JobsTable from './JobsTable.vue'
import DecisionReview from './DecisionReview.vue'
import {groups,pages,states,exportRun,pct,money,type Workbench,type Job,type Page,type Run,type Report,type Evidence,type Ledger,type Archive,type GlobalRisk,type Ops} from './research'
import './theme.css'
import './validation.css'
import './terminal.css'
import './workspace.css'
import './motion.css'
import './shell.css'
import './overview-shell.css'
import './model-workspace.css'

const props=defineProps<{token:string; username:string; environment:string; role:Workbench["role"]}>()
const emit=defineEmits<{home:[];logout:[];expired:[]}>()
const workspaceMenu=ref<InstanceType<typeof WorkspaceMenu>>()
const contentArea=ref<HTMLElement>()
const online=ref(false),busy=ref(false),error=ref("")
const {status:feedStatus,snapshot:live}=useActivity()
const liveOps=computed(()=>live.value?.resources||ops.value)
watch(changes('training'),next=>{
 if(next&&online.value&&!standalone.value)requestRefresh()
})
watch(()=>live.value?.trading.stop,stop=>{
 if(stop&&(!risk.value||stop.version>=risk.value.version))risk.value=stop
})
const lifetime=new AbortController()
function authHeaders(): Record<string,string> {
 return props.token ? {Authorization:"Bearer "+props.token} : {}
}
function expire(response:Response){
 if(response.status===401 && !lifetime.signal.aborted){
  lifetime.abort()
  emit("expired")
 }
 return response
}
const epochs=ref(5), annualCost=ref(""),offline=ref(false),useArchive=ref(true),selected=ref("")
const lookback=ref(60), bandBp=ref(12)
const selectedCreated=ref<string>()
function selectSnapshot(id:string, created?:string){
 selected.value=id
 selectedCreated.value=created
}
const network=ref('auto')
const cost=computed(()=>annualCost.value.trim()===""?null:Number(annualCost.value))
const jobs=ref<Job[]>([]),history=ref<Archive>(),workbench=ref<Workbench>(),ops=ref<Ops>(),risk=ref<GlobalRisk>()
const numberOf=provideNumbers(jobs)
const run=ref<Run>(),report=computed(()=>run.value?.report),wall=ref(false)
const editable=computed(()=>['dev','research'].includes(workbench.value?.role||''))
const active=computed(()=>jobs.value.find(j=>['running','queued'].includes(j.state)))
const success=computed(()=>jobs.value.filter(j=>j.state==='done'&&j.run_id))
const currentJob=ref("")
const page=ref<Page>("overview")
const selectedPage=computed(()=>pages.find(item=>item[0]===page.value)!)
const group=computed(()=>groups.find(g=>g.items.some(([id])=>id===page.value))!)
const link=(id:Page)=>"#/"+id
const runtimeBar=ref<InstanceType<typeof RuntimeControl>>()
const trading=ref<Trading>()
const panelSection=ref('')
const studyId=ref(''),portfolioId=ref('')
const standalone=computed(()=>['data-center','strategy','portfolio','validation-center'].includes(page.value))
function go(id:Page){location.hash=link(id)}
function openTraining(){location.hash='#/runtime?tab=training'}
function route(){
 const [raw,query]=location.hash.slice(2).split('?')
 const legacy=raw==='trade-control'?'trade':raw==='schedule'?'schedule':''
 const id=legacy?'runtime':raw
 if(!pages.some(([key])=>key===id))return
 const params=new URLSearchParams(query)
 panelSection.value=legacy||params.get('tab')||''
 const identifier=(field:string)=>{const value=params.get(field)||'';return !value||/^[0-9a-f]{32}$/.test(value)?value:'invalid'}
 studyId.value=identifier('study')
 portfolioId.value=identifier('book')
 if(legacy)window.history.replaceState(null,'','#/runtime?tab='+legacy)
 page.value=pages.find(p=>p[0]===id)?.[0]??"overview"
 requestRefresh()
 document.title=selectedPage.value[1]+" · AlphaForge Quant"
 contentArea.value?.scrollTo(0,0)
}
let generation=0,latest=""
function openDataEvents(signal:AbortSignal){
 return fetch('/api/v1/center/kpis/events',{signal:AbortSignal.any([signal,lifetime.signal]),cache:'no-store',headers:{
   Accept:'text/event-stream',...authHeaders()
 }}).then(expire)
}
async function api<T>(url:string,options:RequestInit={}):Promise<T>{
 const res=await fetch('/api/v1/'+url,{cache:'no-store',...options,
  signal:options.signal ? AbortSignal.any([options.signal,lifetime.signal]) : lifetime.signal,headers:{
  ...authHeaders(),
  "Content-Type":"application/json",...options.headers,
 }}).then(expire)
 if(!res.ok){
  const body=await res.json().catch(()=>({}))
  const details=Array.isArray(body.detail)?body.detail.map((v:{loc?:string[],msg?:string})=>[v.loc?.slice(1).join('.'),v.msg].filter(Boolean).join(' · ')).join('，'):''
  throw Error(typeof body.detail==='string'?body.detail:details||'请求失败 '+res.status+' · '+url.split('?')[0])
 }
 if(new Headers(options.headers).get('Accept')==='text/event-stream')return res as T
 return res.json()
}
// A fast route change must not miss the new page's snapshot while another request finishes.
let refreshPending=false
function requestRefresh(){
 if(busy.value)refreshPending=true
 else void guard(refresh)
}
async function guard(action:()=>Promise<void>){
 if(busy.value)return
 busy.value=true;error.value=""
 try{await action()}catch(e){error.value=e instanceof Error?e.message:String(e)}
 finally{
  busy.value=false
  if(refreshPending && !lifetime.signal.aborted){
   refreshPending=false
   void guard(refresh)
  }
 }
}
async function openReport(id:string){
 if(report.value?.run_id===id)return
 const seq=++generation
 const [item,ledger,evidence]=await Promise.all([
  api<Report>("evaluations/"+id),api<Ledger>("paper/"+id+"/ledger"),api<Evidence>("evaluations/"+id+"/evidence")
 ])
 if(seq===generation)run.value={report:item,ledger,evidence}
}
async function inspect(id:string){
 await openReport(id)
 location.hash=link('backtest')
}
async function refresh(){
 if(page.value==='data-center'){
  workbench.value=await api<Workbench>("workbench")
  online.value=true
  return
 }
 if((page.value==='overview'||standalone.value)||page.value==='runtime'&&['strategy','portfolio'].includes(panelSection.value)){
  workbench.value=await api<Workbench>("workbench")
  online.value=true
  if(page.value!=='overview')risk.value=await api<GlobalRisk>("risk/global").catch(()=>undefined)
  return
 }
 const [list,archive,bench]=await Promise.all([api<Job[]>("jobs"),api<Archive>("history"),api<Workbench>("workbench")])
 jobs.value=list;history.value=archive;workbench.value=bench;online.value=true
 const id=success.value[0]?.run_id
 if(id&&id!==latest&&!standalone.value){
  if(!latest||currentJob.value===success.value[0]?.id||report.value?.run_id===latest)await openReport(id)
  latest=id
 }
 const [sys,stop]=await Promise.allSettled([api<Ops>("operations"),api<GlobalRisk>("risk/global")])
 ops.value=sys.status==='fulfilled'?sys.value:undefined
 risk.value=stop.status==='fulfilled'?stop.value:undefined
 if(!ops.value||!risk.value)throw Error('运维或全局风控状态不可用，请刷新检查服务。')
}
async function start(){
 const job=await api<{id:string}>("training-runs",{method:"POST",headers:{"Idempotency-Key":crypto.randomUUID()},body:JSON.stringify({
  epochs:epochs.value,network:network.value||null,window:lookback.value,band_bp:bandBp.value,annual_cost_usd:cost.value,offline:offline.value,archive:!selected.value&&!!history.value?.available&&useArchive.value,snapshot_id:selected.value||null
 })})
 currentJob.value=job.id; location.hash=link("jobs")
 await refresh()
}
async function stop(id:string){
 if(!confirm("取消这次训练任务？已封存的实验和账户将保留。"))return
 await api("jobs/"+id+"/cancel",{method:"POST"})
 await refresh()
}
async function trainingControl(id:string,action:string){
 await api("jobs/"+id+"/training/"+action,{method:"POST"})
 await refresh()
}
async function fullscreen(){
 if(document.fullscreenElement)await document.exitFullscreen()
 else await document.documentElement.requestFullscreen()
}
function onFullscreen(){wall.value=!!document.fullscreenElement}
function resume(){
 if(!document.hidden && online.value)requestRefresh()
}
onMounted(()=>{
 route()
 window.addEventListener("hashchange",route)
 document.addEventListener("fullscreenchange",onFullscreen)
 document.addEventListener("visibilitychange",resume)
})
onBeforeUnmount(()=>{
 generation++
 lifetime.abort()
 window.removeEventListener("hashchange",route)
 document.removeEventListener("fullscreenchange",onFullscreen)
 document.removeEventListener("visibilitychange",resume)
})
</script>
<template>
<div class="dq-shell">
  <WorkspaceMenu ref="workspaceMenu" :current="page" @choose="go"/>
  <TerminalBar :page="page" :wall="wall" :role="role" :username="username" :api="api"
    @menu="workspaceMenu?.open()" @home="emit('home')" @logout="emit('logout')"
    @fullscreen="guard(fullscreen)"/>
  <main class="dq-workspace terminal" ref="contentArea" tabindex="0" aria-label="中心内容"
    :class="{wall,overview:page==='overview'}">
  <CenterActivity v-if="online" :key="group.icon" :icon="page==='runtime'?'grid':group.icon"/>
  <RuntimeControl v-if="online&&workbench&&['runtime','account','signals','journal'].includes(page)"
    ref="runtimeBar" :api="api" :role="workbench.role" :page="page" :section="panelSection"
    @trading="trading=$event" @refresh="guard(refresh)" v-slot="{tab,offline:unavailable,runtime}">
   <AutonomousPanel v-if="tab==='agents'" :api="api" :editable="editable"/>
   <CollectionCenter v-if="tab==='collect'" :api="api" :editable="editable" control-panel @ready="selectSnapshot"/>
   <FactorLab v-if="tab==='factors'" :api="api" :editable="editable" control-panel/>
   <StrategyCenter v-if="tab==='strategy'" :api="api" :editable="editable" :seed="selected||report?.snapshot.snapshot||''" :runtime="runtime" :unavailable="unavailable" control-panel/>
   <StrategyContinuous v-if="tab==='portfolio'" :key="studyId+portfolioId" :api="api" :study="studyId" :portfolio="portfolioId" :editable="editable" :unavailable="unavailable" control-panel/>
   <SimulationCenter v-if="tab==='accounts'" :api="api" page="account" :trade="trading" :editable="editable||workbench.role==='trader'" :can-trade="['trader','dev'].includes(workbench.role)" control-panel @changed="runtimeBar?.refresh()"/>
   <template v-if="tab==='risk'">
    <select v-if="success.length&&report" aria-label="选择风控实验" :disabled="busy" :value="report.run_id" @change="(e)=>guard(()=>openReport((e.target as HTMLSelectElement).value))">
     <option v-for="j in success" :key="j.id" :value="j.run_id!">{{numberOf(j.id)}}</option>
    </select>
    <DecisionReview page="risk" control-panel :key="report?.run_id" :api="api" :bench="workbench" :report="report" :risk="risk" @changed="runtimeBar?.refresh();guard(refresh)"/>
   </template>
   <AutomationPanel v-if="tab==='plan'" :api="api" :seed="selected||report?.snapshot.snapshot||''" :epochs="epochs" :annual-cost="cost" :expand="true" :editable="editable" @changed="guard(refresh)"/>
   <template v-if="tab==='training'">
    <section class="card training-form">
     <div class="top"><h2>实验参数</h2><a href="#/snapshots" class="link">选择训练快照 <Icon name="right"/></a></div>
     <p v-if="selected">已选训练输入 <span :title="selected" tabindex="0">{{timeNo(selected,selectedCreated)}}</span> <button class="link" @click="selected=''">取消选择</button></p>
     <form v-if="editable" class="row" @submit.prevent="guard(start)">
      <label>训练轮数 <input type="number" v-model.number="epochs" min="1" max="50" required/></label>
      <ModelNetwork v-model="network"/>
      <label>时序窗口（日） <input type="number" v-model.number="lookback" min="5" max="60" required/></label>
      <label>震荡阈值（±基点） <input type="number" v-model.number="bandBp" min="12" max="500" required/></label>
      <label>年度运营费（美元） <input aria-label="年度增量运营费" v-model="annualCost" inputmode="numeric" placeholder="未登记" size="9" maxlength="9" pattern="[0-9]{1,9}"/></label>
      <label v-if="!selected&&history?.available"><input type="checkbox" v-model="useArchive"/> 归档子集</label>
      <label v-if="!selected&&(!history?.available||!useArchive)"><input type="checkbox" v-model="offline"/> 仅用缓存</label>
      <button :disabled="busy||!!active||!!cost&&cost>100000000||!!(!selected&&useArchive&&history?.training_restriction)" :title="active?'已有训练任务进行中':busy?'正在处理请求':cost!=null&&cost>100000000?'年度增量运营费超出允许范围':'启动实验'">启动实验</button>
     </form>
     <p v-else>需要研究权限才能提交新任务。</p>
     <p v-if="!selected&&useArchive&&history?.training_restriction" class="notice">归档仅供浏览，{{history.training_restriction}}。<a href="#/sources" class="link">核对数据来源</a></p>
     <p v-else-if="!selected"><small>{{history?.available&&useArchive?'使用历史归档的预选研究池。':'使用 LEAN（引擎示例）样本。'}} 启动时冻结参数，已有结果不受影响。</small></p>
    </section>
    <section class="card training-form"><h2>实验队列</h2><div v-if="active" class="row"><strong>{{states[active.state]}} · {{active.note}}</strong><button v-if="editable" class="plain" :disabled="busy" @click="guard(()=>stop(active!.id))">取消任务</button></div>
     <p>{{network?'V5 核验 1、3、5、10、20、60、120、250 日预测，至少需要 2100 个交易日。相同快照与配置复用已登记任务。':'兼容训练核验 1、3、5、10、20、60 日预测，至少需要 1437 个交易日。'}} 恢复前会核验最近完整轮次的检查点。</p>
     <JobsTable :jobs="jobs" :rid="report?.run_id" :editable="editable&&!busy" @control="(id,action)=>guard(()=>trainingControl(id,action))" @open="id=>guard(()=>inspect(id))"/></section>
   </template>
  </RuntimeControl>
  <div class="wrap" :class="{'model-workspace':group.icon==='model'}" :key="page">
   <section v-if="!online" class="card login">
     <h1>{{selectedPage[1]}}</h1>
     <button v-if="error" :disabled="busy" @click="guard(refresh)">重新连接</button>
     <p v-else>正在读取本机实验…</p>
   </section>
   <p v-if="error" class="alert" role="alert">{{error}}</p>
   <SystemOverview v-if="online&&workbench&&page==='overview'" :api="api" :environment="environment"/>
   <template v-else-if="online&&workbench&&page!=='runtime'">
    <div class="top title" v-if="!centerPages.has(page)">
     <div>
      <h1>{{selectedPage[1]}}</h1>
      <small v-if="page==='factors'">全局实验选择仅用于底部封存记录，研究使用工作台内的快照。</small>
      <small v-else-if="page==='strategy'">按封存研究批次核对规则、验证区间和决策记录</small>
      <small v-else-if="page==='portfolio'">独立虚拟账本 · 不会向模拟交易账户发单</small>
      <small v-else-if="report" :title="report.snapshot.snapshot" tabindex="0">实验快照 {{timeNo(report.snapshot.snapshot,report.snapshot.created)}}　截至 {{report.snapshot.end}}</small>
     </div>
     <div v-if="!standalone&&success.length&&report" class="row tools">
      <select aria-label="选择实验" :disabled="busy" :value="report?.run_id" @change="(e)=>guard(()=>openReport((e.target as HTMLSelectElement).value))">
       <option v-for="j in success" :key="j.id" :title="j.run_id!" :value="j.run_id!">{{numberOf(j.id)}}</option>
      </select>
      <button v-if="run" class="plain" @click="exportRun(run)"><Icon name="downfile"/>{{page==='factors'?'导出实验报告':'导出报告'}}</button>
     </div>
    </div>
    <p v-if="risk?.frozen" class="alert"><a href="#/risk">全局紧急停止已生效 · {{risk.reason}}　查看风险控制</a></p>
    <div v-if="active&&!standalone&&page!=='model-center'&&page!=='jobs'" class="card top notice" role="status">
     <strong>{{states[active.state]}} · {{active.note}}</strong><a class="link" href="#/runtime?tab=training">前往控制面板</a>
    </div>
    <p class="alert" v-if="!standalone&&jobs[0]?.state==='failed'">最近训练任务失败 · {{jobs[0].note}}</p>
    <DataCenterOverview v-if="page==='data-center'" :api="api" :open-events="openDataEvents"/>
    <SimulationCenter v-else-if="page==='trading-center'" :api="api" :page="page" :trade="trading" :editable="editable||workbench.role==='trader'" :can-trade="['trader','dev'].includes(workbench.role)" @changed="runtimeBar?.refresh()"/>
    <ValidationDashboard v-else-if="page==='validation-center'" :api="api"/>
    <ModuleCenter v-else-if="centerPages.has(page)&&page!=='model-center'" :group="group" :jobs="jobs" :report="report" :ops="liveOps" :risk="risk"/>
    <IndependentCenter v-if="page==='validation-center'" :api="api"/>
    <ModelCenterV5 v-if="page==='model-center'" :key="report?.run_id" :report="report" :api="api" :ops="liveOps" :completed="success" @open="id=>guard(()=>openReport(id))"/>
    <StrategyCenter v-if="page==='strategy'" :key="studyId+panelSection" :api="api" :editable="editable" :seed="selected" :initial-study="studyId" :section="panelSection"/>
    <StrategyContinuous v-if="page==='portfolio'" :key="studyId+portfolioId" :api="api" :study="studyId" :portfolio="portfolioId" :editable="editable"/>
    <ModelTrainingLive v-if="page==='jobs'" :api="api" compact/>
    <section v-if="page==='jobs'" class="card training-form">
     <div class="top"><h2>实验队列</h2><a class="link" href="#/runtime?tab=training">控制面板 · 模型训练</a></div>
     <JobsTable :jobs="jobs" :rid="report?.run_id" @open="id=>guard(()=>inspect(id))"/>
    </section>
    <DataWorkbench v-if="group.icon==='data'&&!centerPages.has(page)" :key="page" :page="page" :api="api" :archive="history" :selected="selected" :report="report" :editable="editable" @select="selectSnapshot" @create="openTraining"/>
    <Operations v-else-if="group.icon==='panel'&&!centerPages.has(page)" :key="page" :page="page" :jobs="jobs" :api="api" :bench="workbench" :ops="liveOps" @open="id=>guard(()=>inspect(id))"/>
    <FactorLab v-else-if="page==='factors'" :api="api" :editable="editable"/>
    <ProfitCenter v-else-if="page==='profit'" :api="api" :editable="editable"/>
    <template v-else-if="page==='plan'">
     <a class="link" href="#/runtime?tab=plan">控制面板 · 模拟计划</a>
     <AutomationPanel :api="api" :seed="selected||report?.snapshot.snapshot||''" :epochs="epochs" :annual-cost="cost" :expand="true" :editable="false"/>
    </template>
    <DecisionReview v-else-if="page==='risk'||page==='admission'" :key="page+report?.run_id" :page="page" :api="api" :bench="workbench" :report="report" :risk="risk" @changed="runtimeBar?.refresh();guard(refresh)"/>
    <HistoricalCenter v-else-if="page==='backtest'" :api="api" :editable="editable">
      <BacktestPanel v-if="report&&run" :key="report.run_id" :api="api" :report="report" :selected="selected" :editable="editable&&report.protocol.version===workbench.protocol" :fills="run.ledger.events.filter(e=>e.quantity)"/>
    </HistoricalCenter>
    <template v-else-if="['account','signals','journal'].includes(page)">
     <SimulationCenter :key="page" :trade="trading" @changed="runtimeBar?.refresh()" :api="api" :page="page" :editable="editable||workbench.role==='trader'" :can-trade="['trader','dev'].includes(workbench.role)"/>
     <h2 v-if="report&&run">日线实验与原始前瞻记录</h2>
     <AccountPanel v-if="report&&run" :key="page+report.run_id" :api="api" :page="page" :run="run" :selected="selected" :editable="editable" :bench="workbench"/>
    </template>
    <template v-else-if="centerPages.has(page)"></template>
    <template v-else-if="page==='strategy'||page==='portfolio'"></template>
    <p v-else-if="!report&&success.length" role="status">{{busy?'正在核验实验记录…':'实验读取失败，请刷新重试。'}}</p>
    <section v-else-if="(!report||!run)" class="card">
     <h2>暂无完成的实验</h2><p>先导入获授权的日线快照或启动训练。完成后将显示实验结果。</p>
     <div class="row"><a class="link" href="#/sources">导入日线</a><a class="link" href="#/jobs">训练任务</a></div>
    </section>
    <template v-else-if="report&&run">
     <ModelPanel v-if="group.icon==='model'&&!centerPages.has(page)" :key="page+report.run_id" :page="page" :report="report" :api="api" :bench="workbench"/>
     <AccountPanel v-else-if="group.icon==='wallet'&&!centerPages.has(page)" :key="page+report.run_id" :api="api" :page="page" :run="run" :selected="selected" :editable="editable" :bench="workbench"/>
    </template>
     <details class="drilldown" v-if="page==='backtest'&&report&&run">
       <summary>分段收益、策略筛选与近期实验</summary>
     <section class="card">
      <h2>已选实验的冻结策略</h2>
      <div class="facts"><span>起始资金 · USD<b>{{money(report.protocol.capital_usd)}}</b></span><span>目标敞口<b>{{pct(report.protocol.target_exposure)}}</b></span><span>总上限<b>{{pct(report.protocol.gross_budget)}}</b></span><span>单股上限<b>{{pct(report.protocol.weight_cap)}}</b></span><span>回撤冻结线<b>{{pct(report.protocol.max_drawdown_freeze)}}</b></span></div>
      <p>{{report.protocol.primary}} 对照 {{report.protocol.benchmark}} · 选取前 {{report.protocol.top_k}} 名 · 单笔佣金 {{report.protocol.fee_usd}} 美元 · 不利偏移 {{report.protocol.adverse_bps}} bp。月末决策，次日开盘撮合。</p>
      <p>风险预算和准入规则不随本次训练修改。<a class="link" href="#/profit">核对成本压力及增益</a></p>
     </section>
     <MarketOverview :key="'market-'+report.run_id" :api="api" :report="report" :bench="workbench" :risk="risk"/>
     <Overview :key="report.run_id" :report="report" :jobs="jobs" :wall="wall" @profit="go('profit')" @rules="go('admission')" @open="id=>guard(()=>inspect(id))"/>
     </details>
    <details class="drilldown" v-if="page==='factors'&&report"><summary>已封存实验的输入因子与分布漂移</summary><ModelPanel :page="page" :report="report" :api="api" :bench="workbench"/></details>
    <ValidationPanel v-if="run&&['samples','profit','shadow','risk','jobs'].includes(page)" :key="page+run.report.run_id" :page="page" :api="api" :report="run.report" :evidence="run.evidence"/>
   </template>
  </div>
  </main>
  <footer class="wrap dq-footer">
    <span class="dq-feed" role="status" :class="{subscribed:online&&!error&&feedStatus==='已连接'}">{{error?'请求异常':busy?'正在更新':online?feedStatus:'正在连接'}}</span>
    <span class="dq-clock">美股交易日 · 纽约时间</span>
    <span class="dq-mode"><Icon name="lock"/>{{environment==='paper'?'模拟环境':'研究环境'}} · 实盘关闭</span>
    <StudioCopyright class="dq-copyright"/>
  </footer>
</div>
</template>
