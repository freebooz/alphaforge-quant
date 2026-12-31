<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed,onMounted,onBeforeUnmount,ref,watch} from 'vue'
import {type Api,pct,decimal,when,money} from './research'
import Grid from './ProfitTable.vue'
import Drawer from './Drawer.vue'
type Row=Record<string,any>
const props=defineProps<{api:Api;refreshKey?:number}>()
const view=ref<Row>(),error=ref(''),busy=ref(false),open=ref(false)
const audit=computed(()=>view.value?.audit)
const archive=computed(()=>view.value?.archive)
const labels:Record<string,string>={
 RESEARCH_ONLY:'仅限研究',BACKTEST_APPROVED:'可历史验证',SHADOW_APPROVED:'影子观察',
 AWAITING_APPROVAL:'等待独立审批',PAPER_APPROVED:'正式模拟',LIMITED_PAPER:'受限模拟',WARNING:'衰退预警',
 RESTRICTED:'限制新增风险',SUSPENDED:'暂停使用',REJECTED:'拒绝准入',RETIRED:'已淘汰',
 INSUFFICIENT_EVIDENCE:'证据不足',INVALID_EVIDENCE:'证据无效'
}
const rows=computed(()=>Object.entries(audit.value?.strategies||{}).map(([k,item])=>{
 const r=item as Row,b=r.first_volume_breach
 return [view.value?.names[k]||k,r.fills,money(r.fees_cents/100),money(r.execution_cost_cents/100),
   money(r.final_nav_cents/100),r.unresolved_cents==null?'待核验':money(r.unresolved_cents/100),
   pct(r.zero_recovery_return),pct(r.max_drawdown),r.volume_breaches,b?.day,b?.symbol,b?.filled,b?.cap,
   r.invalid_reasons.join('、')||'未见账务差异']
}))
const observed=computed(()=>view.value?.candidates.filter((v:Row)=>v.required)||[])
const number=(n:number)=>n.toLocaleString('zh-CN')
import {changes} from './workspaceActivity'
let queued=false
const lifetime=new AbortController()
async function refresh(){
 if(busy.value){queued=true;return}
 queued=false
 busy.value=true
 try{view.value=await props.api<Row>('profit/independent',{signal:lifetime.signal});error.value=''}
 catch(e){error.value=String(e)}
 finally{busy.value=false;if(queued&&!lifetime.signal.aborted)void refresh()}
}
onMounted(refresh)
watch(changes('profit','backtest','strategy'),next=>{if(next)void refresh()})
watch(()=>props.refreshKey,refresh)
onBeforeUnmount(()=>lifetime.abort())
</script>
<template>
<div class="independent" data-testid="independent">
 <section class="card">
  <div class="top"><h2>独立验证工作台</h2><button class="plain" :disabled="busy" @click="refresh">{{busy?'核查中…':'刷新状态'}}</button></div>
  <p class="alert" v-if="error" role="alert">{{error}}</p>
  <template v-else-if="view">
   <div class="facts">
    <span>已复核因子记录<b>{{view.reviewed.factor}}</b></span><span>已复核模型记录<b>{{view.reviewed.model}}</b></span>
    <span>已复核策略记录<b>{{view.reviewed.strategy}}</b></span><span>影子观察<b>{{view.shadow}}</b></span>
    <span>受限模拟<b>{{view.limited}}</b></span><span>正式模拟准入<b>{{view.approved}}</b></span><span>未通过模型<b>{{view.rejected}}</b></span><span>失效预警与限制<b>{{view.alerts}}</b></span>
   </div>
   <p>仅限虚拟资金。新候选在第 {{view.milestones.join('、')}} 个合格交易日核查。终检结束前仅展示进度。通过模型准入后，模拟账户仍需单独授权。</p>
   <p v-if="view.minimum_excess==null" class="alert">尚未预登记最低投资改善幅度，禁止通过长期盈利验收。</p>
   <p v-else>扣除运营费后的超额收益置信下界须超过 {{pct(view.minimum_excess)}}。终检以登记时冻结的规则为准。</p>
   <Grid :headers="['模型编号','版本','准入状态','可申请模拟授权','限制或审批依据']"
    :rows="view.candidates.map((v:Row)=>[v.run,v.version,labels[v.state],v.executable?'是':'否',v.reason])"/>
  </template>
 </section>
 <section class="card" v-if="view">
  <div class="top"><h2>长期前瞻验证</h2><a class="link" href="#/shadow">影子观察</a></div>
  <p v-if="!observed.length">尚无预登记的影子窗口。真实前瞻收益、超额收益和最大回撤均待验证。</p>
  <Grid v-else :headers="['模型编号','起始日','截止日','已封存交易日','目标日数','有效周期','净收益','最大回撤','Sharpe','超额置信区间','按登记运营费扣减后']"
    :rows="observed.map((v:Row)=>[v.run,v.first,v.last,v.sessions,v.required,v.periods,pct(v.observed?.net_return),pct(v.observed?.max_drawdown),decimal(v.observed?.sharpe,2),v.excess?pct(v.excess.low)+' 至 '+pct(v.excess.high):'待验证',pct(v.economic_net)])"/>
  <p>按日计算，年化采用 252 个交易日，无风险利率假设为零。基准为同股票池等权账户，历史与压力情景不计入前瞻。</p>
  <h3>正式模拟账户日结</h3>
  <p>模拟准入有效期为 {{view.expiry_days}} 个自然日。连续日结满 30 日后每 {{view.review_days}} 个交易日复核，近 30 日无成交不能续期。</p>
  <p v-if="!view.candidates.some((v:Row)=>v.paper)">尚无经授权并完成对账的正式模拟交易日。</p>
  <Grid v-else :headers="['模型编号','模拟账户','最近交易日','连续日数','近 30 日成交','近 30 日净收益','近 30 日最大回撤','近 30 日成本','最近权益']"
    :rows="view.candidates.filter((v:Row)=>v.paper).map((v:Row)=>[v.run,v.paper.account,v.paper.day,v.paper.days,v.paper.recent_fills,pct(v.paper.windows['30']?.net),pct(v.paper.windows['30']?.drawdown),v.paper.windows['30']?money(v.paper.windows['30'].cost_usd):'待验证',money(v.paper.receipt.nav/100)])"/>
 </section>
 <section class="card" v-if="view">
  <div class="top"><h2>历史覆盖与账务复核</h2><a class="link" href="#/backtest">历史回测</a></div>
  <template v-if="archive?.expected">
   <p>价格指数 {{archive.index.join(' 至 ')}}　·　个股日线可用区间 {{archive.full.join(' 至 ')}}　·　{{number(archive.tickers)}} 个历史成分代码</p>
   <div class="facts">
    <span>成分记录缺口<b>{{number(archive.missing)}}</b></span>
    <span v-if="archive.excluded!=null">已隔离记录<b>{{number(archive.excluded)}}</b></span>
    <span>有效价格覆盖率<b>{{pct(archive.observed/archive.expected)}}</b></span>
    <span>完整日线覆盖率<b>{{pct(archive.full_ohlcv/archive.expected)}}</b></span>
    <span>退市对价覆盖率<b>待验证</b></span><span>公司行为覆盖率<b>待验证</b></span>
   </div>
   <p>以上为全归档期，分母 {{number(archive.expected)}} 条。完整日线仍须通过单位、历史时点和用途核验。</p>
   <p v-if="archive.rolling">与数据中心同口径 · 历史指数成分 {{archive.rolling.first}} 至 {{archive.rolling.through}} · 完整 OHLCV {{number(archive.rolling.observed)}} / {{number(archive.rolling.expected)}} · {{archive.rolling.expected?pct(archive.rolling.observed/archive.rolling.expected):'待核验'}} · 未知 {{archive.rolling.unknown_days}} 天 · 版本 {{archive.rolling.dataset}}</p>
   <p v-if="archive.index_checked">两来源核对指数 {{number(archive.index_checked)}} 日，其中 {{number(archive.index_divergent)}} 日差异大于 0.05 点。</p>
  </template>
  <p class="alert" v-if="archive?.limitation">新回测受限 · {{archive.limitation}}</p>
  <p v-if="!audit">等待首次封存流水复算。</p>
  <p class="alert" v-else-if="audit.error">{{audit.error}}</p>
  <template v-else>
   <h3>最近复核 · {{audit.actual.join(' 至 ')}}</h3>
   <p>{{number(audit.days)}} 个交易日 · {{audit.folds}} 个滚动窗口 · {{number(audit.events)}} 条事件 · {{number(audit.fills)}} 笔成交</p>
   <p>未来信息抽检 · {{audit.causality?.passed?'截断行情后复算一致，抽检日 '+audit.causality.prefix_dates.join('、'):'原任务缺少截断行情复算证据，不能据此认定通过'}}</p>
   <p :class="{alert:audit.invalid_strategies.length}">成交量超限 {{audit.volume_breaches}} 次，{{audit.invalid_strategies.length}} 个方案的执行证据无效。触发冻结 {{audit.frozen_strategies.length}} 个，存在未结清敞口 {{audit.unresolved_strategies.length}} 个。</p>
   <button class="plain" @click="open=true">逐账户复算明细</button>
  </template>
 </section>
 <Drawer v-if="open&&audit" title="逐账户复算明细" @close="open=false">
  <p>任务 {{audit.backtest_id}} · {{when(audit.created)}} · {{marketInfo.currency}}</p>
  <p>各策略独立计算。超限展示首次发生的日期、证券和数量。账务一致不能证明成交可实现或长期盈利。</p>
  <p>零回收情景从期末权益中扣除全部未结清敞口，再与初始本金比较。这是压力假设，实际回收金额未知。</p>
  <Grid :headers="['策略','成交笔数','佣金','价差及冲击等','期末权益','未结清敞口','零回收情景收益','最大回撤','超限次数','首次超限','证券','成交股数','上限股数','检查结果']" :rows="rows"/>
  <p>证据摘要 {{audit.seal}}</p>
 </Drawer>
</div>
</template>
<style scoped>
.independent{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;margin-top:20px;min-width:0}
.independent .card{margin:0;min-width:0}
.independent p{overflow-wrap:anywhere}
</style>
