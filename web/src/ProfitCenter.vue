<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {onKpi} from "./workspaceActivity"
import { timeNo } from "./display"
import {computed,onBeforeUnmount,onMounted,ref} from 'vue'
import {type Api,pct,decimal,when,money} from './research'
import Grid from './ProfitTable.vue'
import Plot from './ProfitChart.vue'
import Drawer from './Drawer.vue'
type Row=Record<string,any>
type Run={id:string,state:string,note:string,source:string,settings:Row,created:string,progress:number,progress_note:string,upstream:string,stale:boolean}
type Home={runs:Run[],names:Record<string,string>,dataset:string,rule_version:string,rules:Row,defaults:Row,registry:Row[],watch:Row[],feedback:Row[],holdouts:Row[],events:Row[],risk:Row,independent:Row}
type Evidence={validation_id:string,validation_rule_version:string,actual:string[],sessions:number,stocks:number,results:Record<string,Row>,config:Row,
 plan:Row,coverage:Row,model:Row,models:string[],folds:Row[],factors:Record<string,Row>,opex:Row,experiments:number,trial_budget:number,next_validation_at:string}
const props=defineProps<{api:Api,editable:boolean}>()
const home=ref<Home>(),report=ref<Evidence>(),plan=ref<Row>(),busy=ref(false),error=ref(''),tab=ref(0),key=ref(''),detail=ref<Row>()
const tabs=['验证工作台','验证任务','长期稳定性','样本外与过拟合','风险与压力','交易价值','准入与淘汰','持续监测']
const statuses:Record<string,string>={waiting:'等待回测',running:'验证中',failed:'验证失败',done:'已封存',REJECTED:'拒绝准入',RESEARCH:'研究对照',
 INSUFFICIENT_EVIDENCE:'证据不足',HISTORICAL_PASSED:'历史通过',WATCHLIST:'观察',DEGRADED:'已降级',SUSPENDED:'暂停',RETIRED:'已淘汰',NORMAL:'正常',PAPER_TRIAL:'受限模拟'}
const methods:Record<string,string>={complete:'完整验证',strategy:'单策略',factor:'因子贡献',model:'模型预测',portfolio:'组合',rolling:'滚动',stress:'压力',competition:'版本竞争'}
const labels:Record<string,string>={zero:'零成本',high:'1.5 倍成本',double:'双倍成本',extreme:'五倍成本',thin:'成交量减半',delay:'延迟一日',spread:'三倍价差',slippage3:'三倍滑点',combined:'价差、滑点与缩量'}
const factors:Record<string,string>={oos:'滚动净收益',risk_adjusted:'风险调整',capital:'本金保护',stability:'稳定性',paper:'实时模拟',statistics:'统计可信度',stress:'压力',capacity:'容量',regimes:'市场适应性'}
const results=computed(()=>Object.values(report.value?.results||{})),v=computed(()=>report.value?.results[key.value])
const selected=computed(()=>home.value?.runs.find(x=>x.id===report.value?.validation_id))
const pendingId=ref('')
const pendingRun=computed(()=>home.value?.runs.find(x=>x.id===pendingId.value))
const active=computed(()=>home.value?.runs.filter(x=>['waiting','running'].includes(x.state))||[])
const entries=(x:Row|undefined):[string,any][]=>Object.entries(x||{})
const interval=(a?:number[]|null,unit='')=>a?.length?a.map(x=>unit==='%'?pct(x):decimal(x,3)).join(' 至 '):'—'
const cash=(x:number|null|undefined)=>x==null?'—':money(x)
const matrix=computed(()=>results.value.map(x=>[x.name,pct(x.metrics.net_return),pct(x.cumulative_excess),pct(x.metrics.max_drawdown),decimal(x.metrics.sharpe,2),x.effective_sample_size,x.profitability_score+' / '+x.available_points,x.risk_level,x.evidence_confidence,statuses[x.admission_status]]))
const scatter=computed(()=>Object.fromEntries(results.value.map(x=>[x.name,[+(100*x.metrics.max_drawdown).toFixed(2),+(100*x.metrics.net_return).toFixed(2)]])))
const curve=computed(()=>(v.value?.curve||[]) as (string|number)[][])
const quantiles=computed(()=>{
 const simulation=v.value?.simulation
 if(!simulation)return []
 return ['5%','50%','95%'].map((p,i)=>[p,cash(simulation.terminal_usd[i]),
  pct(simulation.drawdowns[i]),decimal(simulation.losing_streak[i],1),decimal(simulation.recovery?.[i],1)])
})
async function downloadEvidence(){
 if(!report.value||busy.value)return
 const id=report.value.validation_id
 busy.value=true
 try{
  const data=await props.api<{document:string}>('profit/'+id+'/export')
  const link=document.createElement('a')
  link.href=URL.createObjectURL(new Blob([data.document],{type:'application/json'}))
  link.download='profit-'+id+'.json'
  link.click()
  window.setTimeout(()=>URL.revokeObjectURL(link.href),1000)
 }catch(e){error.value=String(e)}finally{busy.value=false}
}
let sequence=0
async function open(id:string){
 pendingId.value=''
 detail.value=undefined
 const seq=++sequence
 try{
  const data=await props.api<Evidence>('profit/'+id)
  if(seq!==sequence)return
  report.value=data
  if(!data.results[key.value])key.value=Object.keys(data.results).find(x=>!['cash','spy','equal'].includes(x))||Object.keys(data.results)[0]
  error.value=''
 }catch(e){error.value=String(e)}
}
async function refresh(){
 try{
  home.value=await props.api<Home>('profit')
  if(!plan.value)plan.value=JSON.parse(JSON.stringify(home.value.defaults))
  const run=home.value.runs.find(x=>x.state==='done')
  if(pendingRun.value?.state==='done')await open(pendingRun.value.id)
  else if(!pendingId.value&&run&&!report.value)await open(run.id)
 }catch(e){error.value=String(e)}
}
async function submit(repeat=false){
 if(!plan.value||busy.value)return
 busy.value=true;error.value=''
 try{
  const job=await props.api<{id:string}>('profit?repeat='+repeat,{method:'POST',body:JSON.stringify(plan.value)})
  pendingId.value=job.id
  tab.value=1
  await refresh()
 }catch(e){error.value=String(e)}finally{busy.value=false}
}
onMounted(()=>{refresh()})
onBeforeUnmount(()=>{sequence++})
onKpi(['backtest', 'profit'],refresh)
</script>
<template>
<div class="profit-center">
 <section class="card">
  <div class="top"><h2>独立验证中心 <small>{{home?.rule_version}}</small></h2>
   <div class="row"><button class="plain" @click="refresh">刷新</button><button v-if="editable" @click="tab=1">新建验证</button></div>
  </div>
  <div class="tabs row"><button v-for="(name,i) of tabs" :key="name" :aria-pressed="i===tab" @click="tab=i">{{name}}</button></div>
  <p class="alert" v-if="error" role="alert">{{error}}</p>
  <p v-if="pendingRun?.state==='failed'" class="alert" role="alert">当前验证未完成 · {{pendingRun.note}}</p>
  <p v-else-if="active.length" role="status">{{active.length}} 个任务待完成　{{active[0].state==='waiting'?active[0].progress_note:active[0].note}}</p>
  <div v-if="report" class="row filters">
   <label>验证批次 <select :value="report.validation_id" @change="open(($event.target as HTMLSelectElement).value)"><option v-for="r of home?.runs.filter(x=>x.state==='done')" :key="r.id" :value="r.id">{{timeNo(r.id,r.created)}}</option></select></label>
   <label>对象 <select v-model="key"><option v-for="s in results" :key="s.strategy_id" :value="s.strategy_id">{{s.name}}</option></select></label>
   <small>{{report.actual.join(' 至 ')}} · {{report.sessions}} 日 · {{report.stocks}} 只历史证券 · 对照 {{home?.names[report.config.settings.benchmark]}}</small>
   <button class="plain" :disabled="busy" @click="downloadEvidence">导出验证记录</button>
  </div>
  <p class="alert" v-if="selected?.stale">数据或规则版本已变化，旧结论仅用于追溯。</p>
  <p v-if="!report&&home&&tab!==1">暂无封存的独立验证。可在验证任务中选择已归档数据与研究对象。</p>
 </section>
 <template v-if="home">
 <p v-if="home.independent?.audit?.state==='INVALID_EVIDENCE'" class="alert">最近复核的历史任务 {{home.independent.audit.backtest_id}} 存在无效证据。{{home.independent.audit.error||('成交量超限 '+home.independent.audit.volume_breaches+' 次。')}} <a class="link" href="#/validation-center">查看逐账户复算</a></p>
 <template v-if="tab===1">
  <form v-if="editable&&plan" class="card" @submit.prevent="submit()">
   <h2>冻结验证计划</h2><p>数据版本 {{home.dataset||'未找到历史归档'}} · 只使用日线与已成熟标签 · 复用相同回测，重新验证追加记录</p>
   <div class="row">
    <label>验证方法 <select v-model="plan.method"><option v-for="(n,k) in methods" :key="k" :value="k">{{n}}</option></select></label>
    <label>对照 <select v-model="plan.benchmark"><option v-for="k in ['equal','cash','spy']" :key="k" :value="k">{{home.names[k]}}</option></select></label>
    <label>历史区间 <select v-model="plan.period" @change="plan.start=plan.end=null"><option v-for="p of ['1m','3m','6m','1y','3y','5y','10y','15y','20y','30y','40y','50y','max','custom']" :key="p" :value="p">{{p==='custom'?'自定义':p==='max'?'全部':p}}</option></select></label>
    <template v-if="plan.period==='custom'"><label>开始 <input type="date" v-model="plan.start" required></label><label>截止 <input type="date" v-model="plan.end" required></label></template>
    <label>资金 {{marketInfo.currency}} <input type="number" min="1000" max="100000000" v-model.number="plan.capital" required></label>
    <label>每日股票池 <select v-model.number="plan.pool"><option v-for="p in [30,100,300,0]" :key="p" :value="p">{{p||'全部'}}</option></select></label>
    <label>回撤上限 <input type="number" min=".01" :max="home.rules.max_drawdown" step=".01" v-model.number="plan.drawdown" required></label>
    <label>滚动方式 <select v-model="plan.window"><option value="fixed">固定训练</option><option value="expanding">扩展训练</option></select></label>
    <label v-for="[name,k] in [['训练日','train'],['前推日','test'],['调仓日','step'],['模拟路径','paths'],['秒数预算','seconds'],['实验上限','max_experiments']]" :key="k">{{name}} <input type="number" v-model.number="plan[k]" min="1" required></label>
   </div>
   <p>选择候选，可多选。系统会补齐对照和所选方法需要的策略。</p>
   <div class="row"><label v-for="(name,k) in home.names" :key="k"><input type="checkbox" v-model="plan.strategies" :value="k"> {{name}}</label></div>
   <div class="row filters"><button :disabled="busy||!plan.strategies.length||!home.dataset">提交验证</button><button type="button" class="plain" :disabled="busy||!home.dataset" @click="submit(true)">按当前配置重新验证</button></div>
  </form>
  <section class="card"><h2>任务与历史版本</h2>
   <div class="scroll"><table><thead><tr><th>验证编号</th><th>登记</th><th>来源</th><th>状态</th><th>回测进度</th><th>最新记录</th><th>操作</th></tr></thead>
   <tbody><tr v-for="r in home.runs" :key="r.id"><td>{{r.id}}</td><td>{{when(r.created)}}</td><td>{{r.source}}</td><td>{{statuses[r.state]}}</td><td>{{r.progress}}%</td><td>{{r.state==='waiting'?r.progress_note:r.note}}</td><td><button v-if="r.state==='done'" class="link" @click="open(r.id);tab=0">查看</button><button v-if="editable" class="link" @click="plan=JSON.parse(JSON.stringify(r.settings))">载入配置</button></td></tr></tbody></table></div>
  </section>
 </template>
 <template v-if="report&&v">
  <template v-if="tab===0">
   <section class="card"><h2>同批候选与基准</h2>
    <div class="facts"><span>历史通过<b>{{results.filter(r=>r.historical_passed).length}}</b></span><span>证据不足<b>{{results.filter(r=>r.admission_status==='INSUFFICIENT_EVIDENCE').length}}</b></span><span>拒绝准入<b>{{results.filter(r=>r.admission_status==='REJECTED').length}}</b></span><span>全库正式模拟准入<b>{{home.independent?.approved??'待核验'}}</b></span><span>研究对照<b>{{results.filter(r=>r.admission_status==='RESEARCH').length}}</b></span></div>
    <p class="alert" v-if="results.some(r=>r.metrics.unresolved)">存在未结清敞口，账面收益可能高估可收回金额。请在风险与压力页核对全损情景。</p>
    <p>阶段分按已验证维度列出已得分与可得分。冻结账户的收益差仅供描述，无法证明可持续增益。</p>
    <p v-if="report.coverage.spy_total_return!=null">同区间 {{marketInfo.benchmark}} 含息参考累计 {{pct(report.coverage.spy_total_return)}} · 年化 {{pct(report.coverage.spy_total_cagr)}} · 最大回撤 {{pct(report.coverage.spy_total_drawdown)}}。参考序列未计执行费用，未应用账户风控。</p>
    <Grid :headers="['策略','累计净收益','收益差','最大回撤','Sharpe','有效样本','阶段分','风险','可信度','准入']" :rows="matrix"/>
   </section>
   <div class="plots"><Plot title="回撤与累计净收益（%）" kind="scatter" :axis="[]" :values="scatter"/>
    <Plot title="成本后净值倍数" :axis="curve.map(p=>String(p[0]))" :values="{策略:curve.map(p=>+p[1]),基准:curve.map(p=>+p[2])}"/></div>
   <section class="card"><h2>{{v.name}} · {{statuses[v.admission_status]}}</h2><p>{{v.reasons.join('。')}}</p><button class="plain" @click="detail=v">检查九层证据</button></section>
  </template>
  <template v-if="tab===2">
   <div class="plots"><Plot title="年度执行净收益（%）" kind="bar" :axis="Object.keys(v.annual)" :values="{收益:entries(v.annual).map(([,x])=>+(x*100).toFixed(2))}"/>
    <Plot title="滚动 250 日收益（%）" :axis="curve.map(p=>String(p[0]))" :values="{收益:curve.map(p=>p[4]==null?null:+p[4]*100)}"/></div>
   <section class="card"><h2>连续账户 · 重叠窗口仅作描述</h2>
    <Grid :headers="['持有期','窗口数','中位数','盈利比例','最差起点','最差收益','最佳起点','最佳收益','最近']" :rows="entries(v.rolling).map(([k,x])=>[k,x.count,pct(x.median),pct(x.positive),x.worst_start,pct(x.worst),x.best_start,pct(x.best),pct(x.latest)])"/>
    <h2>不同起点重新入场</h2><Grid :headers="['区间','开始日','累计收益','年化','回撤','成交','冻结']" :rows="entries(v.horizons).map(([k,x])=>[k,x.from_day,pct(x.net_return),pct(x.cagr),pct(x.max_drawdown),x.trades,x.frozen?'是':'否'])"/>
    <h2>市场环境 · 前一日 {{marketInfo.benchmark}} 特征</h2><Grid :headers="['环境','天数','日均收益','条件复合收益']" :rows="entries(v.regimes).map(([k,x])=>[k,x.days,pct(x.mean),pct(x.net)])"/>
    <h2>完整往返净盈利集中度</h2><Grid :headers="['最大单笔','前五笔','前十笔','最强股票','最强年份','移除前五笔后 '+marketInfo.currency]" :rows="[[pct(v.trade_stats.contribution?.top1),pct(v.trade_stats.contribution?.top5),pct(v.trade_stats.contribution?.top10),pct(v.trade_stats.contribution?.stock),pct(v.trade_stats.contribution?.year),cash(v.trade_stats.removed?.top5)]]"/>
   </section>
  </template>
  <template v-if="tab===3">
   <section class="card"><h2>滚动验证与独立性</h2><p>{{report.plan.requested.join(' 至 ')}} 为目标范围。成分行情不足 {{report.plan.incomplete_days}} 日，实际执行 {{report.sessions}} 日。滚动样本外属于已查看的历史研究。</p>
   <p>实际实验 {{report.experiments}} 次 · 多重检验预算 {{report.trial_budget}} · DSR {{decimal(v.overfitting.dsr)}} · PBO {{pct(v.overfitting.pbo)}} · 日超额校正区间 {{interval(v.statistics.excess?.adjusted,'%')}}</p>
   <p v-if="v.statistics.comparison_days!=null">与基准可比 {{v.statistics.comparison_days}} 日 · 主动策略共同未冻结 {{v.overfitting.common_sessions}} 日　{{v.overfitting.reason}}</p>
    <h2 v-if="entries(v.nearby).length">相邻持股数敏感性</h2>
    <Grid v-if="entries(v.nearby).length" :headers="['持股数','累计净收益','最大回撤','执行费用 '+marketInfo.currency,'冻结']" :rows="entries(v.nearby).map(([n,x])=>[n,pct(x.net_return),pct(x.max_drawdown),cash(x.cost_usd),x.frozen?'是':'否'])"/>
    <h2>逐段前推</h2>
   <Grid :headers="['训练','训练标签成熟','内部验证','验证标签成熟','测试段','持仓日','净收益','收益差']" :rows="v.folds.map((x:Row,i:number)=>[report?.folds[i]?.training.join(' 至 '),report?.folds[i]?.maturity,report?.folds[i]?.validation.join(' 至 '),report?.folds[i]?.validation_maturity,x.start+' 至 '+x.end,x.invested,pct(x.net),pct(x.excess)])"/>
   <h2>模型及因子</h2><p>{{report.models.join(' + ')||'未使用预测模型'}} · 方向准确率 {{pct(report.model.accuracy)}} · 多数类 {{pct(report.model.majority)}} · 有效预测 {{report.model.count??'—'}}</p>
   <Grid :headers="['特征','Rank IC','校正区间','证据','交易价值']" :rows="entries(report.factors).map(([k,x])=>[k,decimal(x.rank_ic?.mean),interval(x.rank_ic?.adjusted),x.status,x.economic_value])"/>
   <h2>终检登记</h2><Grid :headers="['研究族','登记时间','起止区间','终检次数']" :rows="home.holdouts.map(r=>[r.family,when(r.registered_at),r.first_day+' 至 '+r.last_day,r.uses])"/>
   </section>
  </template>
  <template v-if="tab===4">
   <section class="card"><h2>风险与本金恢复</h2>
    <Grid :headers="['冻结日','最大回撤','恢复所需收益','谷底恢复日数','VaR 95%','CVaR 95%','Sortino','Calmar','Beta','Alpha','跟踪误差']" :rows="[[v.freeze_date,pct(v.metrics.max_drawdown),pct(v.risk.required_gain),v.risk.max_recovery,pct(v.metrics.var95),pct(v.metrics.cvar95),decimal(v.metrics.sortino),decimal(v.metrics.calmar),decimal(v.risk.beta),pct(v.risk.alpha),pct(v.risk.tracking_error)]]"/>
    <p>{{v.reverse.basis}}。市场下跌边界 {{pct(v.reverse.market_drop)}} · 单股边界 {{pct(v.reverse.single_drop)}} · 成本倍数 {{decimal(v.reverse.cost_multiple,2)}}</p>
    <p :class="{alert:v.metrics.unresolved}">未结清敞口 {{cash(v.metrics.unresolved)}} · 假设全部损失后的累计收益 {{pct(v.metrics.unresolved_loss_return)}}</p>
    <template v-if="entries(v.quarantined).length">
     <h2>隔离持仓与末次估值</h2>
     <Grid :headers="['证券','隔离日期','股数','末价 '+marketInfo.currency,'账面金额 '+marketInfo.currency,'隔离原因']" :rows="entries(v.quarantined).map(([k,x])=>[k,x.day,x.shares,cash(x.last_price),cash(x.value),x.reason])"/>
     <p>隔离证券沿用末次可核实价格。未结清金额还包括零股权益 {{cash(v.metrics.fractional)}}。</p>
    </template>
    <h2>连续账户的历史冲击</h2><Grid :headers="['历史区间','前 63 日','期间','后 63 日','持仓天数']" :rows="entries(v.crises).map(([k,x])=>[k,pct(x?.before),pct(x?.during),pct(x?.after),x?.invested])"/>
    <template v-if="entries(v.crisis_probes).length">
     <h2>危机前独立建仓</h2>
     <p>每个窗口从危机前 63 个交易日空仓启动，延续至危机后 63 日。持仓天数为危机期收盘有敞口的天数。提前冻结会缩短实际风险暴露。</p>
     <Grid :headers="['事件','完整窗口','前 63 日','危机期间','后 63 日','持仓日 / 危机日','全窗回撤','冻结','未结清 '+marketInfo.currency]" :rows="entries(v.crisis_probes).map(([k,x])=>[k,x.start+' 至 '+x.end,pct(x.before),pct(x.during),pct(x.after),x.invested+' / '+x.sessions,pct(x.drawdown),x.frozen?'是':'否',cash(x.unresolved)])"/>
    </template>
    <template v-if="v.simulation"><h2>区块重采样 · {{v.simulation.paths}} 条路径</h2><p>{{v.simulation.method}} · 样本 {{v.simulation.observations??'—'}} 日</p>
     <Grid :headers="['期末亏损','亏损超过 10%','超过 20%','超过 50%','触及回撤线','期末未恢复','中位资产 '+marketInfo.currency]" :rows="[[pct(v.simulation.loss),pct(v.simulation.loss_above['10']),pct(v.simulation.loss_above['20']),pct(v.simulation.loss_above['50']),pct(v.simulation.breach),pct(v.simulation.underwater),cash(v.simulation.terminal_usd[1])]]"/>
     <Grid :headers="['分位数','期末资产 '+marketInfo.currency,'最大回撤','最长连续亏损日','最长已完成恢复日数']" :rows="quantiles"/>
     <p>恢复天数只统计已回到原高点的区间。尚未恢复的路径计入期末未恢复比例。</p>
    </template>
   </section>
   <Plot v-if="v.simulation" title="模拟净值路径示例 · 每七个交易日" :axis="v.simulation.examples[0].map((_:unknown,i:number)=>String(7*(i+1)))" :values="Object.fromEntries(v.simulation.examples.map((s:number[],i:number)=>['路径 '+(i+1),s]))"/>
  </template>
  <section v-if="tab===5" class="card"><h2>真实交易价值 · {{marketInfo.currency}}</h2>
   <Grid :headers="['毛收益','执行净收益','运营后收益','执行费用','完整往返','期望','期望 95% 区间','毛胜率','盈亏平衡胜率','模拟偏差']" :rows="[[pct(v.metrics.gross_return),pct(v.metrics.net_return),pct(v.after_operations),cash(v.metrics.cost_usd),v.trade_stats.count,cash(v.trade_stats.expectation),interval(v.trade_stats.ci),pct(v.trade_stats.gross_win),pct(v.trade_stats.break_even),pct(v.paper_difference)]]"/>
   <p>佣金 {{cash(v.costs.commission)}} · 滑点 {{cash(v.costs.slippage)}} · 价差 {{cash(v.costs.spread)}} · 冲击 {{cash(v.costs.impact)}} · {{report.opex.complete?'运营凭据齐全':'运营凭据不全，未作零费用假设'}}</p>
   <h2>资金容量重放</h2>
   <p>{{v.reverse.largest_tested?'满足执行和风险约束的最高测试档为 '+cash(v.reverse.largest_tested):'没有同时满足执行和风险约束的资金档位'}}。仅统计已测试档位，未核定实际可用容量。</p>
   <Grid :headers="['初始资金','净利润','年化','回撤','利用率','成交率','费用','未结清 '+marketInfo.currency,'冻结']" :rows="entries(v.capital).map(([k,x])=>[money(+k),cash(x.profit_usd),pct(x.cagr),pct(x.max_drawdown),pct(x.utilization),pct(x.fill_rate),cash(x.cost_usd),cash(x.unresolved),x.frozen?'是':'否'])"/>
   <h2>人工执行压力</h2><Grid :headers="['情景','累计净收益','费用','最大回撤','成交率']" :rows="entries(v.stress).map(([k,x])=>[labels[k]||k,pct(x.net_return),cash(x.cost_usd),pct(x.max_drawdown),pct(x.fill_rate)])"/>
  </section>
  <section v-if="tab===6" class="card"><h2>{{v.name}} · {{statuses[v.admission_status]}}</h2>
   <p>验证编号 {{report.validation_id}} · 规则 {{report.validation_rule_version}} · 下次复验 {{when(report.next_validation_at)}}</p>
   <p>回撤限制 {{pct(report.config.settings.drawdown)}} · 最少完整往返 {{report.config.policy.min_trips}} 笔 · 最低 Sharpe {{report.config.policy.sharpe}} · 前瞻 {{report.config.policy.forward_sessions}} 个交易日</p>
   <button class="plain" @click="detail=v">检查九层证据</button>
   <Grid :headers="['维度','权重','达成度']" :rows="entries(v.components).map(([k,x])=>[factors[k],report?.config.policy.weights[k],pct(x)])"/>
   <h2>当前版本的改进任务</h2>
   <Grid :headers="['层级','接收中心','任务']" :rows="v.feedback.map((x:Row)=>['L'+x.layer,x.center,x.task])"/>
   <p>历史研究不授予下单权限。<a class="link" href="#/admission">查看登记版本与独立审批</a></p>
  </section>
 </template>
 <template v-if="tab===7||tab===0">
  <section class="card" v-if="tab===7"><h2>前瞻监测</h2>
   <Grid :headers="['日期','模型','状态','连续日','近 20 日','30 日','60 日','120 日','250 日','252 日']" :rows="home.watch.map(x=>[x.day,x.run_id,statuses[x.state],x.body.days,...[20,30,60,120,250,252].map(n=>pct(x.body.windows?.[n]?.net))])"/>
   <h2>同版本模拟偏差</h2>
   <p>以同一模型观察前的等长滚动窗口中位数为基准。模拟收益减去该中位数得到收益差。历史窗口相互重叠，百分位仅供描述。</p>
   <Grid :headers="['日期','模型','交易日','模拟收益','历史中位数','收益差','历史百分位','模拟回撤','模拟费用 '+marketInfo.currency]" :rows="home.watch.flatMap(x=>entries(x.body.windows).map(([days,w])=>[x.day,x.run_id,days,pct(w.net),pct(w.comparison?.median),pct(w.comparison?.delta),pct(w.comparison?.percentile),pct(w.drawdown),cash(w.cost_usd)]))"/>
   <h2>反馈任务</h2><Grid :headers="['登记时间','对象','接收中心','改进任务','验证编号']" :rows="home.feedback.map(x=>[when(x.created),x.strategy,x.center,x.task,x.validation_id])"/>
  </section>
  <section class="card"><h2>上游实验复核</h2>
   <Grid :headers="['复核项目','实验编号','对象数','结论','登记时间']" :rows="home.events.map(x=>[x.summary,x.source_id,x.count,x.status,when(x.created)])"/>
  </section>
 </template>
 </template>
 <Drawer v-if="detail" :title="detail.name+' · 分层审查'" @close="detail=undefined">
   <Grid :headers="['层级','方法','结论','核验结果','下一步']" :rows="detail.layers.map((x:Row)=>[x.layer,x.name,x.status,x.reasons.join('。')||'未发现阻断项',x.recommendation])"/>
 </Drawer>
</div>
</template>
<style scoped>
.profit-center,.plots{min-width:0;display:grid;gap:14px;grid-template-columns:minmax(0,1fr)}
.plots{grid-template-columns:repeat(auto-fit,minmax(min(100%,370px),1fr))}
.profit-center :deep(.card){min-width:0;margin:0}
.filters,.scroll+h2,.profit-center :deep(.scroll+h2){margin-top:16px}
.profit-center input[type=number]{width:106px}
.profit-center label,.profit-center select{max-width:100%}
.profit-center p{overflow-wrap:anywhere}
</style>
