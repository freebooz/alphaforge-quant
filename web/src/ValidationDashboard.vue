<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed, onMounted, onBeforeUnmount, ref, shallowRef, watch, useId} from 'vue'
import {decimal, pct, when, type Api} from './research'
import {basis, costs, environments, historical, labels, points, progress, risks, short, status, target,
  type Environment, type Observation, type Snapshot, type Value} from './validationKpi'
import Grid from './ProfitTable.vue'
import Drawer from './Drawer.vue'
import Analytics from './ValidationAnalytics.vue'
import {connect,disconnect} from 'echarts/core'
import Plot from './ValidationPlot.vue'
import CenterActivity from './CenterActivity.vue'
import Icon from './Icon.vue'
import './validation-kpis.css'

const props=defineProps<{api:Api;refreshKey?:number}>()
const data=shallowRef<Snapshot>()
const env=ref<Environment|''>(''), source=ref(''), strategy=ref(''), benchmark=ref(''), days=ref(0), period=ref(30)
const customDays=ref(90), custom=ref(false)
const loading=ref(false), error=ref(''), drawer=ref(''), search=ref(''), filter=ref(''), state=ref('')
const onlyAlerts=ref(false), currentPage=ref(1), pageSize=12
const selected=computed(()=>data.value?.selected)
const detail=computed(()=>data.value?.detail)
const options=computed(()=>data.value?.objects.filter(o=>o.env===env.value)||[])
const sources=computed(()=>Array.from(new Map(options.value.map(o=>[o.id,o])).values()))
const versions=computed(()=>options.value.filter(o=>o.id===source.value))
const isHistory=computed(()=>!!env.value&&historical(env.value))
const uniqueStates=computed(()=>Array.from(new Set(data.value?.objects.map(o=>o.state))))
const asDate=(s?:string|null)=>s?when(s):'—'
const unavailable=computed(()=>!selected.value?'暂无记录':selected.value.sealed?'封存中':detail.value?.error?'证据异常':
  days.value&&days.value>(detail.value?.available||0)?'样本不足':'待核验')
const format=(x:Value,fn:(x:number)=>string)=>x==null?unavailable.value:fn(x)
const signed=(v:number)=>pct(v,true)
const dataLabel=computed(()=>selected.value?environments[selected.value.env]+' · '+selected.value.name:'尚无已选验证对象')
const checks=computed(()=>Object.entries(detail.value?.checks||{}))
const flag=(o:Observation)=>data.value?.alerts.some(v=>v.id===o.id&&(v.env===o.env||o.env==='paper'&&v.env==='forward'||v.env==='evidence'))
const rows=computed(()=>data.value?.objects.filter(o=>(!filter.value||o.env===filter.value)&&(!state.value||state.value===o.state)
  &&(!onlyAlerts.value||flag(o))&&[o.name,o.key,o.id,o.version,o.reason].join(' ').toLowerCase().includes(search.value.trim().toLowerCase()))||[])
const pages=computed(()=>Math.max(1,Math.ceil(rows.value.length/pageSize)))
const visible=computed(()=>rows.value.slice((currentPage.value-1)*pageSize,currentPage.value*pageSize))
watch([search,filter,state,onlyAlerts],()=>currentPage.value=1)
watch(pages,n=>currentPage.value=Math.min(n,currentPage.value))

import {onKpi,useActivity} from './workspaceActivity'
const stream=useActivity()
const streamState=computed(()=>stream.status.value)
let pending:AbortController|undefined, queued=false
async function refresh(background=false){
  if(background&&document.hidden)return
  if(background&&loading.value){queued=true;return}
  queued=false
  pending?.abort()
  const request=new AbortController()
  pending=request
  loading.value=true
  const query=new URLSearchParams({environment:env.value,source:source.value,strategy_id:strategy.value,
    benchmark:benchmark.value,window:String(days.value),period:String(period.value)})
  const deadline=window.setTimeout(()=>request.abort(),30000)
  try{
    const next=await props.api<Snapshot>('validation-center/kpis?'+query,{signal:request.signal})
    if(request!==pending)return
    if(data.value && next.detail.seal && data.value.detail.seal===next.detail.seal&&
      data.value.selected?.version===next.selected?.version && data.value.selected?.key===next.selected?.key&&
      data.value.environment===next.environment && data.value.window===next.window &&
      data.value.detail.benchmark===next.detail.benchmark)next.detail=data.value.detail
    data.value=next
    env.value=next.environment
    source.value=next.selected?.id||''
    strategy.value=next.selected?.key||''
    benchmark.value=next.detail.benchmark||''
    error.value=''
  }catch(e){
    if(request===pending){
      error.value=request.signal.aborted?'核验超时':String(e)
      const prior=data.value
      if(prior){
        env.value=prior.environment;source.value=prior.selected?.id||'';strategy.value=prior.selected?.key||''
        benchmark.value=prior.detail.benchmark||'';days.value=prior.window;period.value=prior.period
      }
    }
  }finally{
    clearTimeout(deadline)
    if(request===pending){loading.value=false;if(queued)void refresh(true)}
  }
}
function change(scope:'env'|'source'|'key'|'window'){
  if(scope==='env'){source.value='';days.value=0;custom.value=false}
  if(scope==='source'||scope==='env')strategy.value=''
  if(scope!=='window')benchmark.value=''
  drawer.value=''
  refresh()
}
function reset(){env.value='';period.value=30;change('env')}
function chooseDays(value:string){
  custom.value=value==='custom'
  days.value=custom.value?customDays.value:Number(value)
  change('window')
}
function focus(o:Observation){
  env.value=o.env;source.value=o.id;strategy.value=o.key;days.value=0;custom.value=false
  change('key')
  document.getElementById('validation-summary')?.scrollIntoView({block:'start'})
}
onKpi(['strategy','backtest','profit','simulation','training'],()=>refresh(true))
watch(()=>props.refreshKey,()=>refresh())
const chartGroup='validation-'+useId()
onMounted(()=>{connect(chartGroup);refresh()})
onBeforeUnmount(()=>disconnect(chartGroup))
onBeforeUnmount(()=>{const prev=pending;pending=undefined;prev?.abort()})

const cards=computed(()=>{
  const s=data.value
  if(!s)return []
  const a=s.summary,d=s.detail,m=d.metrics,p=d.prior
  const oos=a.oos
  const rate=checks.value.filter(([,x])=>x===true).length
  const wait=checks.value.filter(([,x])=>x==null).length
  const compare=(v:Value,old:Value,alt:string)=>v!=null&&old!=null?'较前期 '+points(v-old):alt
  function emphasis(key:string,value:string|number,tone:string){
    if(error.value)return 'unknown'
    if(tone==='bad'||value==='证据异常')return 'critical'
    if(tone==='warn'||value==='样本不足'||key==='oos'&&oos.rate===0)return 'caution'
    if(['暂无','待核','—','不可计算','封存中'].some(t=>String(value).startsWith(t)))return 'unknown'
    if(tone==='verified'||['failed','alerts'].includes(key)&&value===0)return 'healthy'
    const measured=key==='net'?(m.economic_net??m.net):key==='excess'?m.excess:key==='sharpe'?m.sharpe:key==='lower'?d.margin:null
    if(measured!=null&&measured!==0)return measured<0?'caution':'healthy'
    if(key==='robust'&&rate+wait<checks.value.length)return 'caution'
    return 'info'
  }
  const metric=(key:string,title:string,value:string|number,caption:string,help:string,series:number[]=[],tone='')=>
    ({key,title,value,caption,help,series,tone,
      emphasis:emphasis(key,value,tone)})
  return [
    metric('active','有效策略数',a.active,'自定义 · 共 '+s.catalog.length+' 条','按策略编号去重，取最新启用版本。内置对照规则不计入。'),
    metric('tasks','研究中任务',a.running,'排队 '+a.queued+' · 已封存 '+a.study_count,'运行中的研究任务数。一个任务可能同时验证多个版本。',[],a.running?'active':''),
    metric('paused','暂停任务',a.paused,'当前持久化任务状态','来源：strategy_runs；当前 state=paused 的研究任务。',[],a.paused?'warn':''),
    metric('failed','近 24 小时失败',a.failed_24h,'按失败状态变更时间统计','来源：strategy_runs；近 24 小时 state=failed 的研究任务，点击查看最近失败原因。',[],a.failed_24h?'bad':''),
    metric('lastSuccess','最近成功完成',a.last_success?asDate(a.last_success):'暂无记录','研究任务完成时间','来源：strategy_runs；最近一条 state=done 的任务 changed 时间，并非接口请求时间。',[],a.last_success?'verified':''),
    metric('evidence','最新封存研究证据',s.evidence.research?asDate(s.evidence.research.stamped):'暂无数据',
      s.evidence.research?'数据截至 '+(s.evidence.research.day||'未记录'):'来源：strategy_evidence',
      '来源：已签章且可读取的 strategy_evidence。时间是证据封存时间，数据日期单独显示。',[],s.evidence.research?'evidence':''),
    metric('oos','样本外验证通过率',oos.rate==null?'暂无样本':pct(oos.rate),oos.passed+' / '+oos.total+' 个版本 · '+(period.value?'近 '+period.value+' 天':'全部'),
      '按封存时间筛选，按规则指纹保留最新研究结论，排除买入持有基准。采用研究通过标志，不授予模拟资格。'),
    metric('forward','独立前瞻观察',a.observing,'仅统计已登记的影子窗口','只统计独立前瞻在观察的候选。历史模拟与连续组合配对另行展示。'),
    metric('forwardEvidence','最近公开前瞻终检',s.evidence.forward?asDate(s.evidence.forward.stamped):'暂无数据',
      s.evidence.forward?'数据截至 '+(s.evidence.forward.day||'未记录'):'封存期间仅展示进度',
      '来源：已公开的独立前瞻终检；未公开的终检结果不计入。',[],s.evidence.forward?'evidence':''),
    metric('net',m.economic_net!=null?'完全成本净收益率':'交易净收益率',format(m.economic_net??m.net,signed),
      m.economic_net!=null?'已扣登记运营费':compare(m.net,p.net,'未扣运营费 · 费用待核验'),
      '交易净收益已含成交成本。仅完整覆盖且费用凭据齐全时进一步扣除增量运营费。趋势线为交易净值。',
      d.curve.map(v=>v.nav)),
    metric('excess','相对基准超额收益',format(m.excess,signed),
      compare(m.excess,p.excess,d.benchmark?'交易净收益 − '+d.benchmarks?.[d.benchmark]:'无同期基准'),
      '策略与基准同窗累计收益之差。切换对照只改变展示，不改变登记的独立终检基准。',
      d.curve.filter(v=>v.benchmark!=null).map(v=>v.nav-v.benchmark!)),
    metric('sharpe','夏普比率',m.net!=null&&m.sharpe==null?'不可计算':format(m.sharpe,v=>decimal(v,2)),m.sharpe!=null&&p.sharpe!=null?'较前期 '+decimal(m.sharpe-p.sharpe,2):'日收益 · 252 日年化',
      '日均收益除以日波动率，按 252 个交易日年化，无风险利率假设为零。小图展示截至各日的累计夏普比率，波动接近零时不计算。',
      sharpeTrend(d.curve,s.environment)),
    metric('risk','最大回撤',format(m.drawdown,pct),compare(m.drawdown,p.drawdown,'窗口当前回撤 '+pct(m.current_dd)),
      '所选时间窗口内从净值高点到其后低点的最大跌幅。账户风控仍按原账本判断。',
      d.curve.map(v=>-v.drawdown),d.freeze!=null&&m.drawdown!=null&&m.drawdown>=d.freeze?'bad':''),
    metric('lower','扣运营费后超额下界',format(d.lower,signed),d.lower!=null?(d.minimum==null?'门槛未登记':'验收余量 '+points(d.margin)):'独立终检 · 完整窗口',
      '仅独立终检公开后展示。验收余量等于超额置信下界减运营费影响，再减登记门槛。通过此项不会自动准入。'),
    metric('robust','稳健性测试',checks.value.length?rate+' / '+checks.value.length:unavailable.value,
      checks.value.length?'未通过 '+(checks.value.length-rate-wait)+' · 待验证 '+wait:'历史研究全段',
      '历史研究预设检查，待验证项目保留在分母。独立终检与准入要求另行判断。'),
    metric('approved','正式模拟准入',a.approved,'待审批 '+a.pending+' · 受限/暂停 '+((a.stages.LIMITED_PAPER||0)+(a.stages.RESTRICTED||0)+(a.stages.SUSPENDED||0)),
      '来源：模型登记与独立准入记录。仅统计当前正式模拟准入，受限、暂停与待审批分别列示；账户仍需单独授权。'),
    metric('alerts','风险预警与限制',a.alert_count,'研究失败 '+a.failed_24h+' · 查看原因','连续观察的异常、独立候选的预警与限制以及无法复核的证据；研究任务失败另计。',[],a.alert_count?'warn':'')
  ]
})
// Reconstruct daily returns from the same normalized NAV used in validation_metrics.calc.
function sharpeTrend(curve:Snapshot['detail']['curve'],environment:Environment){
  const sample=environment!=='observe'&&environment!=='rehearsal'
  const values:number[]=[]
  let prior=1,mean=0,sum=0
  for(const [i,point] of curve.entries()){
    const r=point.nav/prior-1,delta=r-mean
    prior=point.nav
    mean+=delta/(i+1)
    sum+=delta*(r-mean)
    const deviation=i?Math.sqrt(sum/(sample?i:i+1)):0
    if(deviation>1e-10)values.push(mean*Math.sqrt(252)/deviation)
  }
  return values
}
function spark(values:number[]){
  const lo=Math.min(...values),range=Math.max(...values)-lo
  return values.map((v,i)=>[i*96/(values.length-1),range?32-29*(v-lo)/range:16].join(',')).join(' ')
}
const chosen=computed(()=>cards.value.find(c=>c.key===drawer.value))
const executionCards=computed(()=>cards.value.filter(c=>['tasks','paused','failed','lastSuccess'].includes(c.key)))
const evidenceCards=computed(()=>['oos','active','evidence','forward','forwardEvidence','approved','alerts','lower','robust']
  .map(key=>cards.value.find(c=>c.key===key)!))
const performanceCards=computed(()=>cards.value.filter(c=>['net','excess','sharpe','risk'].includes(c.key)))
const taskIcons:Record<string,string>={tasks:'flask',paused:'pause',failed:'triangle',lastSuccess:'check'}
const alertItems=computed(()=>{
  const failures=(data.value?.recent_failures||[]).map(t=>({id:t.id,state:'研究失败',reason:t.note,at:t.changed,rank:2,href:'#/runtime?tab=strategy'}))
  const alerts=(data.value?.alerts||[]).map(a=>({id:a.id,state:labels[a.state]||a.state,reason:a.reason,at:a.day||'',
    rank:['INVALID_EVIDENCE','SUSPENDED','RESTRICTED'].includes(a.state)?0:1,
    href:alertTarget(a.source_env||a.env,a.id)}))
  return [...alerts,...failures].sort((a,b)=>a.rank-b.rank||b.at.localeCompare(a.at))
})
function alertTarget(env:string,id:string){
  const obj=data.value?.objects.find(o=>o.id===id&&o.env===env)
  if(obj)return target(obj)
  if(env==='validation'||env==='replay'||env==='rehearsal'||env==='observe'||env==='forward')return target({env,id})
  return ''
}
const admissionRows=computed(()=>data.value?.objects.filter(o=>o.env==='forward'&&
  (drawer.value==='approved'?['PAPER_APPROVED','LIMITED_PAPER','AWAITING_APPROVAL','WARNING'].includes(o.state):o.required))
  .map(o=>[o.id,o.version,o.registry_version,status(o),progress(o),o.pending,asDate(o.expires_at),o.reason])||[])
const reviewRows=computed(()=>{
  const seen=new Set<string>(),s=data.value
  if(!s)return []
  return s.objects.filter(o=>{
    if(o.env!=='validation'||o.research==null||!o.version||seen.has(o.version)||!s.summary.oos.versions.includes(o.version))return false
    seen.add(o.version);return true
  }).map(o=>[o.name,short(o.version),asDate(o.stamp),o.research?'研究通过':'未通过',o.reason])
})
</script>
<template>
<div id="validation-summary" class="module-center validation-kpis" data-testid="validation-kpis">
  <div class="validation-head">
    <h1>策略研究与验证中心</h1>
    <CenterActivity icon="chart" read-only/>
    <span class="paper-only">仅限虚拟资金</span>
    <small role="status" :class="{warn:error||streamState!=='已连接'}">
      {{error&&data?'上次成功快照 · 已过期':streamState!=='已连接'&&data?'消息流'+streamState+' · 上次快照':loading?'正在核验':'消息驱动 · 接口快照'}} {{asDate(data?.as_of)}}
    </small>
    <div class="row">
      <select v-model.number="period" aria-label="研究统计" :disabled="loading" @change="refresh()">
        <option v-for="n in [7,30,90,0]" :key="n" :value="n">{{n?'近 '+n+' 天':'全部时间'}}</option>
      </select>
      <button class="refresh-kpis" :disabled="loading" @click="refresh()"><Icon name="refresh"/>刷新指标</button>
    </div>
  </div>
  <div v-if="error" class="alert" role="alert">{{error}} <button class="plain" @click="refresh()">重试</button><button class="plain" @click="reset">恢复默认筛选</button></div>
  <div v-if="!data&&!error" class="card">正在读取研究签章、日结和独立准入状态…</div>
  <template v-if="data&&detail">
    <section class="task-strip" aria-labelledby="validation-execution">
      <h2 id="validation-execution" class="validation-label">当前执行</h2>
      <div class="kpi-grid" :aria-busy="loading">
        <button v-for="card in executionCards" :key="card.key" type="button" class="metric" :class="card.tone"
          :data-emphasis="card.emphasis" :data-metric="card.key" :title="card.help+' '+card.caption" @click="drawer=card.key">
          <Icon :name="taskIcons[card.key]"/><span>{{card.title}}</span><strong>{{card.value}}</strong>
        </button>
      </div>
    </section>
    <section class="validation-board" aria-labelledby="validation-performance">
      <h2 id="validation-performance" class="validation-label">所选验证对象表现</h2>
      <div class="kpi-scope">
          <div class="kpi-filters">
            <label>验证环境<select :title="env ? environments[env] : undefined" v-model="env" @change="change('env')">
              <option v-for="(label,key) in environments" :value="key" :key="key">{{label}}</option>
            </select></label>
            <label>{{isHistory?'研究批次':'验证对象'}}<select :title="isHistory?asDate(selected?.stamp)+' · '+selected?.id:selected?.name" v-model="source"  :disabled="!sources.length" @change="change('source')">
              <option v-if="!sources.length" value="">暂无记录</option>
              <option v-for="o in sources" :value="o.id" :key="o.id" :title="o.id">{{isHistory?asDate(o.stamp)+' · '+short(o.id):o.name}}</option>
            </select></label>
            <label v-if="isHistory">策略与版本<select :title="selected?.name+' · '+selected?.version" v-model="strategy"  :disabled="!versions.length" @change="change('key')">
              <option v-if="!versions.length" value="">暂无版本</option>
              <option v-for="o in versions" :value="o.key" :key="o.key" :title="o.name+' · '+o.version">{{o.name}} · {{short(o.version)}}</option>
            </select></label>
            <label>统计窗口<select :title="custom?'自定义交易日数':days?'近 '+days+' 日':'完整窗口'" :value="custom?'custom':days" @change="chooseDays(($event.target as HTMLSelectElement).value)">
              <option v-for="n in [0,20,30,60,120,250]" :key="n" :value="n">{{n?'近 '+n+' 日':'完整窗口'}}</option>
              <option value="custom">自定义交易日数</option>
            </select></label>
            <label v-if="custom">交易日数<input type="number" min="1" max="10000" step="1" :value="customDays"
              @change="e=>{const input=e.target as HTMLInputElement;if(input.checkValidity()&&input.value){customDays=input.valueAsNumber;chooseDays('custom')}else input.value=String(customDays)}"/></label>
            <label>对照基准<select :title="detail.benchmarks?.[benchmark]||'无可比基准'" v-model="benchmark" :disabled="!isHistory||!detail.benchmark" @change="refresh()">
              <option v-if="!detail.benchmark" value="">无可比基准</option>
              <option v-for="(name,key) in detail.benchmarks" :value="key" :key="key">{{name}}</option>
            </select></label>
          </div>
      </div>
      <Plot :group="chartGroup" :detail="detail" :empty="unavailable" class="return-plot"/>
      <div class="kpi-grid performance-grid" :aria-busy="loading">
        <button v-for="card in performanceCards" :key="card.key" type="button" class="metric important"
          :class="card.tone" :data-emphasis="card.emphasis" :data-metric="card.key"
          :title="card.help+' 当前值：'+card.value" @click="drawer=card.key">
          <span>{{card.title}}<Icon name="info"/></span><strong>{{card.value}}</strong>
          <svg v-if="card.series.length>1" viewBox="0 0 96 46" class="kpi-spark" aria-hidden="true">
            <defs><linearGradient :id="'trend-'+card.key" x1="0" x2="0" y1="0" y2="1">
              <stop stop-color="currentColor" stop-opacity=".3"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/>
            </linearGradient></defs>
            <polygon :points="'0,46 '+spark(card.series)+' 96,46'" :fill="'url(#trend-'+card.key+')'"/>
            <polyline :points="spark(card.series)" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>
          </svg>
          <small>{{card.caption}}</small>
        </button>
      </div>
      <Plot :group="chartGroup" :detail="detail" :empty="unavailable" drawdown class="drawdown-plot" @risk="drawer='risk'"/>
      <section class="evidence-panel" aria-labelledby="validation-evidence">
        <h2 id="validation-evidence">验证证据与结论</h2>
        <div class="kpi-grid evidence-list" :aria-busy="loading">
          <button v-for="card in evidenceCards" :key="card.key" type="button" class="metric"
            :data-emphasis="card.emphasis" :data-metric="card.key" :title="card.help+' '+card.caption" @click="drawer=card.key">
            <span>{{card.title}}</span>
            <strong>{{card.value}}<template v-if="card.key==='oos'&&data.summary.oos.total"> ({{data.summary.oos.passed}}/{{data.summary.oos.total}})</template></strong>
            <span v-if="card.key==='robust'&&checks.length" class="check-strip">
              <i v-for="[name,result] in checks" :key="name" :data-result="result==null?'pending':result?'pass':'fail'"
                :title="name+' · '+(result==null?'待验证':result?'通过':'未通过')"/>
            </span>
          </button>
        </div>
      </section>
          <div class="top scope-note" :class="{warning:!selected||selected.sealed||detail.error||days>detail.available}"><span>{{dataLabel}} · {{short(selected?.version)}}　{{selected?.day?'数据截至 '+selected.day:'待日结'}}</span>
            <span v-if="selected?.sealed" class="warn">独立窗口封存中 · 仅展示进度</span>
            <span v-else-if="detail.error" class="bad">{{detail.error}}</span>
            <span v-else-if="selected">{{detail.available}} 个可用收益区间 · {{days>detail.available?'样本不足':marketInfo.currency+'计价'}}</span>
            <span v-else-if="!data.objects.length">当前{{marketInfo.label}}工作区暂无验证对象。<a class="link" href="#/strategy">查看策略研究任务</a></span>
            <span v-else>当前环境暂无数据，可切换验证环境</span>
          </div>
    </section>
      <div v-if="data.tasks.length" class="scroll lifecycle-table" tabindex="0"><table>
        <thead><tr><th>任务</th><th>状态</th><th>当前阶段或进度</th><th>已用时间</th><th>最近更新</th><th>入口</th></tr></thead>
        <tbody><tr v-for="task in data.tasks" :key="task.id"><td :title="task.id">{{short(task.id)}}</td>
          <td>{{labels[task.state]||task.state}}</td><td :title="task.note">{{task.note}}</td>
          <td class="af-number">{{decimal(task.elapsed,1)}} 秒</td><td>{{asDate(task.changed)}}</td><td><a class="link" href="#/runtime?tab=strategy">查看任务</a></td>
        </tr></tbody></table></div>
    <section aria-labelledby="validation-alerts" class="card">
      <div class="top"><h2 id="validation-alerts">异常与待办</h2><small>{{alertItems.length}} 项 · 按严重程度和时间排序</small></div>
      <div v-if="alertItems.length" class="scroll lifecycle-table" tabindex="0"><table>
        <thead><tr><th>对象</th><th>状态</th><th>数据日期或发生时间</th><th>原因</th><th>入口</th></tr></thead>
        <tbody><tr v-for="(item,index) in alertItems" :key="item.id+item.state+index">
          <td :title="item.id">{{short(item.id)}}</td><td class="warn">{{item.state}}</td><td>{{item.at||'未记录'}}</td>
          <td :title="item.reason"><span class="reason" tabindex="0">{{item.reason}}</span></td>
          <td><a v-if="item.href" class="link" :href="item.href">查看详情</a><span v-else>来源待核验</span></td>
        </tr></tbody></table></div>
      <p v-else class="muted">当前没有已记录的异常或待办。</p>
    </section>
    <Analytics :snapshot="data" :empty="unavailable" @open="key=>drawer=key" @focus="focus"/>
    <section class="card">
      <div class="top"><h2>策略全生命周期监控</h2><small>{{rows.length}} 条 · 收益按各行注明的窗口展示</small></div>
      <div class="row lifecycle">
        <input v-model="search" type="search" placeholder="搜索名称、版本、原因" aria-label="搜索策略"/>
        <select v-model="filter" aria-label="筛选验证阶段"><option value="">全部阶段</option><option v-for="(label,key) in environments" :key="key" :value="key">{{label}}</option></select>
        <select v-model="state" aria-label="筛选状态"><option value="">全部状态</option><option v-for="item in uniqueStates" :key="item" :value="item">{{labels[item]||item}}</option></select>
        <label><input type="checkbox" v-model="onlyAlerts"/>仅看异常</label>
      </div>
      <div class="scroll lifecycle-table" tabindex="0"><table>
        <thead><tr><th v-for="title in ['策略或账户','版本','验证阶段','统计口径','数据日期','交易净收益','超额收益','最大回撤','Sharpe','验证进度','状态','研究结论','限制或依据','操作']" :key="title">{{title}}</th></tr></thead>
        <tbody><tr v-for="o in visible" :key="o.env+o.id+o.key">
          <td :title="o.id">{{o.name}}</td><td :title="o.version||''">{{short(o.version)}}</td><td>{{environments[o.env]}}</td><td>{{basis(o)}}</td><td>{{o.day||'—'}}</td>
          <td>{{o.sealed?'封存中':pct(o.net,true)}}</td><td>{{o.sealed?'封存中':pct(o.excess,true)}}</td>
          <td>{{o.sealed?'封存中':pct(o.drawdown)}}</td><td>{{o.sealed?'封存中':decimal(o.sharpe,2)}}</td>
          <td>{{progress(o)}}</td><td :class="{warn:flag(o)}">{{status(o)}}</td><td>{{o.research==null?'—':o.research?'研究通过':'未通过'}}</td>
          <td><span class="reason" :title="o.reason" tabindex="0">{{o.reason||'—'}}</span></td>
          <td><button class="plain" @click="focus(o)">分析</button>　<a :href="target(o)" class="link">详情</a></td>
        </tr></tbody>
      </table></div>
      <p v-if="!rows.length" class="muted">没有符合筛选条件的记录</p>
      <div class="top pager"><small>同一策略不同阶段分列记录。研究通过和正式模拟准入分别核验。</small>
        <div class="row"><button class="plain" :disabled="currentPage<=1" @click="currentPage--">上一页</button>
        {{currentPage}} / {{pages}} <button class="plain" :disabled="currentPage>=pages" @click="currentPage++">下一页</button></div>
      </div>
    </section>
    <Drawer v-if="chosen" :title="chosen.title" @close="drawer=''">
      <p>{{chosen.help}}</p>
      <Grid v-if="drawer==='active'" :headers="['策略名称','策略编号','版本','状态','时间']"
        :rows="data.catalog.map(o=>[o.name,o.code,o.revision,o.enabled?'启用':'停用',asDate(o.stamp)])"/>
      <template v-else-if="drawer==='tasks'">
        <Grid :headers="['任务','状态','进度','已用秒','最近更新','快照']" :rows="data.tasks.map(t=>[t.id,labels[t.state],t.note,decimal(t.elapsed,1),asDate(t.changed),t.sid])"/>
        <a href="#/runtime?tab=strategy" class="link">进入研究调度</a>
      </template>
      <template v-else-if="drawer==='paused'||drawer==='lastSuccess'">
        <p v-if="drawer==='lastSuccess'">最近成功完成：{{asDate(data.summary.last_success)}}</p>
        <Grid :headers="['任务','状态','阶段或进度','已用秒','最近更新']" :rows="data.tasks.filter(t=>drawer!=='paused'||t.state==='paused').map(t=>[t.id,labels[t.state]||t.state,t.note,decimal(t.elapsed,1),asDate(t.changed)])"/>
        <a href="#/runtime?tab=strategy" class="link">进入研究调度</a>
      </template>
      <template v-else-if="drawer==='failed'">
        <Grid :headers="['任务','失败时间','已用秒','原因']" :rows="data.recent_failures.map(t=>[t.id,asDate(t.changed),decimal(t.elapsed,1),t.note])"/>
        <a href="#/runtime?tab=strategy" class="link">查看研究任务</a>
      </template>
      <Grid v-else-if="drawer==='evidence'||drawer==='forwardEvidence'" :headers="['证据阶段','证据时间','数据截止日']"
        :rows="[['封存研究',asDate(data.evidence.research?.stamped),data.evidence.research?.day],['公开前瞻终检',asDate(data.evidence.forward?.stamped),data.evidence.forward?.day],['正式模拟日结','按日结更新',data.evidence.paper?.day]]"/>
      <Grid v-else-if="drawer==='oos'" :headers="['策略','规则版本','封存时间','研究结论','验证依据']" :rows="reviewRows"/>
      <template v-else-if="drawer==='alerts'">
        <Grid :headers="['对象','状态','最近交易日','原因']" :rows="data.alerts.map(a=>[a.id,labels[a.state]||a.state,a.day,a.reason])"/>
        <p>证据异常需重新核对签章和日结。持续退化请复评在用版本及回退条件。</p>
        <a class="link" href="#/admission">检查准入与回退</a>
      </template>
      <template v-else-if="drawer==='approved'||drawer==='forward'">
        <Grid :headers="['独立验证编号','登记版本','当前版本','状态','进度','下次核查日数','准入到期时间','依据']" :rows="admissionRows"/>
        <a class="link" :href="drawer==='approved'?'#/admission':'#/shadow'">查看验证与审批记录</a>
      </template>
      <template v-else>
        <p>{{dataLabel}} · {{selected?.version}} · {{detail.metrics.first||'—'}} 至 {{detail.metrics.day||'—'}}</p>
        <p v-if="selected?.sealed||detail.error" class="warn">{{detail.error||'终检结束前仅展示登记进度'}}</p>
        <Grid v-if="drawer==='net'" :headers="['费用与盈利','数值']" :rows="costs(detail.metrics)"/>
        <Grid v-else-if="drawer==='risk'||drawer==='sharpe'" :headers="['风险指标','数值']" :rows="risks(detail)"/>
        <Grid v-else-if="drawer==='robust'" :headers="['全段检查','结果']" :rows="checks.map(([k,v])=>[k,v==null?'待验证':v?'通过':'未通过'])"/>
        <Grid v-else :headers="['统计口径','核验结果']" :rows="[
          ['交易净收益',pct(detail.metrics.net,true)],['超额收益',pct(detail.metrics.excess,true)],
          ['超额置信区间',detail.interval?pct(detail.interval.low)+' 至 '+pct(detail.interval.high):'—'],
          ['扣运营费后超额下界',pct(detail.lower,true)],['预登记门槛',pct(detail.minimum)],['验收余量',points(detail.margin)]]"/>
        <p v-if="selected?.reason">{{selected.reason}}</p>
        <h3>验证证据</h3>
        <Grid :headers="['来源','标识']" :rows="[['对象',selected?.id],['快照',detail.snapshot],['研究引擎',detail.version],['签章或日结链',detail.seal],['终检时间',asDate(detail.reviewed)]]"/>
        <a v-if="selected" class="link" :href="target(selected)">前往来源工作区</a>
      </template>
    </Drawer>
  </template>
</div>
</template>
