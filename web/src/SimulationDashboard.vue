<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { computed,ref,shallowRef,watch,onMounted,onBeforeUnmount } from 'vue'
import { type Api,pct,money,decimal,tone } from './research'
import { type KPI, type Period,type Health } from './simulation-feed'
import { useNumber } from './display'
import SimulationCurve from './SimulationCurve.vue'
import {useSimulationBus} from './simulation-bus'
import SimulationAnalysis from './SimulationAnalysis.vue'
import './simulation-dashboard.css'

const props=defineProps<{api:Api;live:KPI;book:Record<string,any>;channel:string;stale:boolean;blocked:string;refreshKey?:number}>()
const emit=defineEmits<{inspect:[value:Record<string,any>];section:[value:string]}>()
const numberOf=useNumber()
const period=ref('20'),start=ref(''),end=ref(''),windowDays=ref('20')
const bus=useSimulationBus()
const selectStats=ref('all'),compare=ref(false),profile=ref(0)
const analysis=shallowRef<Period>(),error=ref(''),expanded=ref(false)
const accountStatus:Record<string,string>={NORMAL:'运行中',PAUSED:'已暂停',EMERGENCY_STOP:'紧急停止',REDUCE_ONLY:'仅减仓',RESTRICTED:'限制新增',ARCHIVED:'已归档',RECONCILING:'待对账'}
const historical=computed(()=>props.live.mode==='replay'||props.live.day!==props.live.asof_day)
const t=computed(()=>props.live.metrics)
const execution=computed(()=>props.live.execution)
const c=computed(()=>execution.value.counts)
const selected=computed(()=>analysis.value?.profiles[profile.value])
const outcomes=computed(()=>selected.value?.metrics)
const drift=computed(()=>selected.value?.drift)
const stats=computed(()=>{
 const trades=analysis.value?.trades
 if(!trades||selectStats.value!=='all')return trades
 const {closed,win_rate,payoff,profit_factor,expectation,streak}=props.live
 return {...trades,closed,win_rate,payoff,profit_factor,expectation,streak}
})
const excess=computed(()=>selectStats.value==='all'?props.live.comparison?.excess:stats.value?.excess)
const health=shallowRef<Health>()
const service=computed(()=>health.value||analysis.value)
const staleHealth=ref(false)
const modes:Record<string,string>={auto:'自主模拟',manual:'手动模拟',shadow:'影子观察',assisted:'辅助决策',replay:'历史回放'}
const rules=computed(()=>props.live.limits.filter(v=>v.level==='预警'||v.level==='超限'||v.level==='达限'))
const fullTime=(stamp?:number|string)=>stamp?new Date(stamp).toLocaleString('zh-CN',{timeZone:marketInfo.zone,hour12:false}):'—'
const usd=(v?:number|null,signed=false)=>v==null?'—':(v<0?'−':signed&&v>0?'+':'')+marketInfo.prefix+money(Math.abs(v)/100)
const time=(value?:number|null)=>value?new Date(value).toLocaleTimeString('zh-CN',{timeZone:marketInfo.zone,hour12:false}):'—'
const fmt=(v?:number|null)=>v==null?'—':decimal(v,2)
const riskTone=(level?:string)=>level==='正常'?'ok':level==='关注'?'watch':level==='预警'?'warn':'danger'
const ruleTone=(code:string)=>riskTone(props.live.limits.find(r=>r.code===code)?.level)
const scaled=(v:number)=>Math.max(0,Math.min(100,v*100))+'%'
const authorization=computed(()=>{
  const k=props.live
  if(k.mode==='replay')return '只读回放'
  if(props.stale)return '授权待核验'
  if(k.stop.frozen)return '全局冻结'
  if(k.mode==='shadow')return k.permission==='OFF'?'影子暂停':'仅影子观察'
  return k.permission==='PAPER_ENABLED'?'允许模拟交易':k.permission==='REDUCE_ONLY'?'仅可减仓':'交易锁定'
})
const ai=computed(()=>{
  const k=props.live
  if(k.mode==='manual')return '手动决策'
  if(k.mode==='replay')return '历史决策'
  if(!k.simulation||k.status!=='NORMAL')return '决策暂停'
  if(props.blocked)return '准入受限'
  if(props.stale)return '决策状态待核验'
  if(!Object.keys(props.book.signals||{}).length&&!k.last_decision)return '等待预测'
  if(!Object.values(k.signals).some(s=>s.valid))return '等待有效预测'
  return k.funnel.opportunities?'已有调仓信号':'暂无调仓机会'
})
const cards=computed(()=>{
 const k=props.live,m=k.metrics,day=historical.value?'当日':'今日'
 return [
  ['账户总资产',usd(m.nav),'初始 '+usd(k.initial),'净入金 '+usd(k.net_deposits,true),'asset'],
  [day+'净盈亏',usd(m.today,true),'收益 '+pct(k.today_rate,true),'成本 '+usd(c.value.cost),tone(m.today)],
  ['累计净收益',usd(m.pnl,true),'时间加权 '+pct(m.net_return,true),'成立 '+(k.started_at?fullTime(k.started_at).split(' ')[0]:'—'),tone(m.pnl)],
  ['可用资金',usd(m.available),'冻结 '+usd(k.frozen),'未结算 '+usd(m.unsettled),'asset'],
  ['持仓市值',usd(m.market),'仓位 '+pct(m.exposure)+' · '+k.position_count+'/'+k.position_limit+' 只','浮动 '+usd(m.unrealized,true),'holding'],
  ['当前回撤',pct(m.current_dd),'最大 '+pct(k.max_dd),'距下一限制 '+pct(k.drawdown_room),ruleTone(m.current_dd>=k.drawdown_limit?'freeze':'reduce')],
  [day+'亏损额度',pct(k.daily_use),'上限 '+usd(k.daily_amount),'剩余 '+usd(k.remaining_daily),ruleTone('daily')],
  ['综合风险状态',props.stale?'待核验':k.level,props.stale?'数据暂不可用':k.reason||'按账户规则监控','关注规则 '+rules.value.length+' 项',props.stale?'warn':k.level==='正常'?'ok':k.level==='预警'?'warn':'danger']
 ]
})
const weights=computed(()=>Object.entries(props.live.weights).sort((a,b)=>b[1]-a[1]))
const rows=computed(()=>props.live.limits.filter(v=>expanded.value||['gross','single','daily','weekly','freeze','reserve'].includes(v.code)||rules.value.includes(v)))
const flow=computed(()=>[['有效预测','valid'],['调仓机会','opportunities'],['风控通过','approved'],['已提交','placed'],['已受理','submitted'],['已成交','filled'],['已平仓','closed'],['已核验','verified']])
const risks=computed(()=>Object.entries(props.live.positions).filter(([,p])=>p.floor>0&&p.mark<=p.floor*1.03).map(([s])=>s))
const streams=computed(()=>Object.entries(service.value?.streams??{}).map(([key,v])=>key.toUpperCase()+(v.connected?' 已连接':' 断开')).join(' · '))
let gen=0
let current:AbortController|undefined
async function refresh(clear=false){
 const id=++gen, requested=props.live
 current?.abort()
 if(clear)analysis.value=undefined
 if(period.value==='custom'&&(!start.value||!end.value||start.value>end.value)){error.value='请选择完整且有效的日期区间';return}
 const query=new URLSearchParams({window:period.value,period:selectStats.value,quality_window:windowDays.value,compare:String(compare.value)})
 if(period.value==='custom'){query.set('start',start.value);query.set('end',end.value)}
 current=new AbortController()
 try{
  const r=await props.api<Period>('simulation/accounts/'+encodeURIComponent(props.live.account)+'/kpi/history?'+query,{signal:AbortSignal.any([current.signal,AbortSignal.timeout(20000)])})
  if(id===gen&&r.account===props.live.account&&r.model===props.live.model&&r.version===props.live.version&&r.seq>=requested.seq&&r.revision>=Math.max(requested.revision,analysis.value?.revision??0)){
    const prior=selected.value
    if(prior)profile.value=Math.max(0,r.profiles.findIndex(p=>p.model===prior.model&&p.version===prior.version&&p.strategy===prior.strategy&&p.strategy_version===prior.strategy_version&&p.horizon===prior.horizon))
    analysis.value=r;error.value=''
    if(r.generated>=(health.value?.generated??0))health.value=r
    if(profile.value>=r.profiles.length)profile.value=0
  }
 }catch(e){if(id===gen)error.value=e instanceof Error?e.message:'统计暂不可用'}
}
let pending=0,healthRequest:AbortController|undefined,closed=false,loading=false,dirty=false
function schedule(){
 dirty=true
 if(pending||loading||closed||document.hidden)return
 pending=window.setTimeout(async()=>{
   pending=0;loading=true;dirty=false
   try{await refresh()}finally{loading=false;if(dirty)schedule()}
 },500)
}
async function syncHealth(){
 if(healthRequest||closed||document.hidden)return
 const controller=new AbortController()
 healthRequest=controller
 try{
  const r=await props.api<Health>('simulation/accounts/'+encodeURIComponent(props.live.account)+'/kpi/health',{signal:AbortSignal.any([controller.signal,AbortSignal.timeout(6500)])})
  if(!closed&&r.account===props.live.account&&r.generated>=(health.value?.generated??0)){health.value=r;staleHealth.value=false}
 }catch{staleHealth.value=true}finally{healthRequest=undefined}
}
bus.on(['curve','execution','forecast','snapshot','holdings','statistics','risk'],(item,topics)=>{
 if(item.account!==props.live.account)return
 const data=analysis.value
 const advanced=!data||item.seq>data.seq
 const important=topics.has('execution')||topics.has('forecast')||topics.has('curve')||topics.has('risk')&&period.value==='today'
 if(topics.has('snapshot')||topics.has('statistics')||(advanced&&important)||
    topics.has('holdings')&&(!data||Date.now()-data.generated>30000))schedule()
})
bus.on(['health'],()=>void syncHealth())
watch([period,start,end,selectStats,windowDays],()=>{profile.value=0;void refresh(true)})
watch([()=>props.refreshKey,()=>props.live.model,()=>props.live.version,()=>props.live.strategy,()=>props.live.day],()=>{profile.value=0;void refresh(true)})
watch(compare,()=>{if(compare.value)void refresh()})
onMounted(()=>refresh())
onBeforeUnmount(()=>{closed=true;gen++;current?.abort();healthRequest?.abort();clearTimeout(pending)})
</script>
<template>
<div class="sim-dashboard" :class="{offline:stale}" :data-revision="live.revision" :data-seq="live.seq">
 <div class="sim-state" aria-label="模拟交易运行状态">
  <strong :class="live.simulation&&live.status==='NORMAL'&&!stale?'ok':'warn'">{{live.mode==='replay'?'历史回放':!live.simulation?'监控停用':accountStatus[live.status]||'状态待核验'}}</strong>
  <span>{{modes[live.mode]}}</span><span :class="stale||live.permission!=='PAPER_ENABLED'?'warn':'ok'">{{authorization}}</span><span>{{live.market}}</span><span>{{ai}}</span>
  <span v-if="live.mode!=='replay'&&live.market==='交易中'">行情有效 {{live.covered}} / {{live.watched}}</span>
  <span :class="live.stale.length?'warn':''">持仓行情 {{live.covered_positions}} / {{live.position_count}}</span>
  <span>{{live.mode==='replay'?'虚拟时钟':channel}} · {{live.asof_day}} {{time(live.asof)}} {{marketInfo.time}}</span>
  <a href="#/runtime?tab=trade" v-if="live.mode!=='replay'">交易控制与紧急停止</a>
 </div>
 <div v-if="stale" role="alert" class="sim-alert">快照待更新 · 当前为上次核验结果，交易操作已锁定。</div>
 <div v-if="historical&&live.mode!=='replay'" class="sim-alert">最近账务日为 {{live.day}}，当日盈亏、成交和持仓按该日最后记录显示。</div>
 <div v-if="live.market==='交易中'&&live.stale.length" class="alert" role="alert">持仓行情失效或缺失 · {{live.stale.join('、')}}　净资产与盈亏沿用最后估值。</div>
 <div v-if="live.level!=='正常'||blocked" class="sim-alert">{{live.level}}　{{live.reason||blocked||'请检查风险额度和账户状态'}} <a href="#/risk">查看风险控制</a></div>
 <div v-if="live.unknown||live.attribution.unassigned||live.attribution.day_gap||staleHealth" role="alert" class="sim-alert">
  <span v-if="live.unknown">待核对订单 {{live.unknown}} 笔　</span>
  <span v-if="live.attribution.unassigned||live.attribution.day_gap">存在未归因金额，请检查收益归因。　</span>
  <span v-if="staleHealth">健康数据更新失败，沿用最后一次记录。</span>
 </div>
 <div class="sim-metrics" aria-label="账户核心指标">
  <div v-for="([label,value,caption,extra,color],i) in cards" :data-core-kpi="i<4?true:undefined" :key="label" class="sim-metric" :data-tone="stale?'stale':color">
   <span>{{label}}</span><b :class="color" :title="value">{{value}}</b>
   <small tabindex="0" :title="caption">{{caption}}</small><small tabindex="0" :title="extra">{{extra}}</small>
  </div>
 </div>
 <div class="sim-summary" :data-version="analysis?.revision">
  <select v-model="selectStats" aria-label="绩效摘要区间"><option value="all">成立以来</option><option v-for="n in [20,60,120]" :key="n" :value="String(n)">近 {{n}} 个交易日</option></select>
  <template v-if="stats">
   <span>胜率 <b>{{pct(stats.win_rate)}}</b></span>
   <span>盈亏比 <b>{{fmt(stats.payoff)}}</b></span>
   <span>盈利因子 <b>{{fmt(stats.profit_factor)}}</b></span>
   <span>单笔期望 <b :class="tone(stats.expectation)">{{usd(stats.expectation,true)}}</b></span>
   <span>平仓 <b>{{stats.closed}} 笔</b></span>
   <span>{{stats.streak>0?'连盈':stats.streak<0?'连亏':'连续盈亏'}} <b :class="tone(stats.streak)">{{Math.abs(stats.streak)}} 笔</b></span>
   <span :title="selectStats==='all'?'与同期有效基准对齐':'日结至 '+(stats.asof||'暂无')">超额 <b :class="tone(excess)">{{pct(excess,true)}}</b></span>
   <span>夏普 <b :class="tone(stats.sharpe)">{{fmt(stats.sharpe)}}</b></span>
  </template>
  <span v-else>等待绩效数据</span>
 </div>
 <small v-if="stats">交易统计至 {{stats.end}}，平仓含 {{stats.flat}} 笔持平。夏普按 {{stats.samples}} 个收益样本统计至 {{stats.asof||'—'}}，{{selectStats==='all'?'超额随有效基准行情更新':'超额按同期日结计算'}}。无亏损样本、缺少基准或样本不足时相应指标显示横线。</small>
 <div class="sim-split">
  <section class="sim-area">
   <div class="sim-line"><h3>账户表现</h3>
    <select v-model="period" aria-label="收益统计区间">
      <option value="today">当日分时</option><option value="5">近 5 日</option><option value="20">近 20 日</option><option value="60">近 60 日</option>
      <option value="120">近 120 日</option><option value="year">今年以来</option><option value="all">全部日结</option><option value="custom">自定义</option>
    </select>
   </div>
   <div class="sim-line" v-if="period==='custom'"><input type="date" aria-label="开始日" v-model="start"/><input type="date" aria-label="结束日" v-model="end"/></div>
   <p v-if="error" role="alert">{{error}} <button class="link" @click="refresh()">重试</button></p>
   <SimulationCurve v-else-if="analysis" :data="analysis" :intraday="period==='today'" @inspect="v=>emit('inspect',v)"/>
   <p v-else>正在读取账户曲线…</p>
  </section>
  <section class="sim-area">
   <div class="sim-line"><h3>资金与持仓</h3><button class="link" @click="emit('section','持仓')">查看持仓</button></div>
   <div class="sim-stack" aria-label="持仓、可用和待结资金">
     <i v-for="(n,i) in [t.market,t.available,live.frozen,t.unsettled,live.credit]" :key="i" :style="{width:scaled(n/t.nav)}"/>
   </div>
   <div class="sim-pair"><span>持仓 {{pct(t.exposure)}}</span><span>可用 {{pct(t.available/t.nav)}}</span><span>未结算 {{usd(t.unsettled)}}</span></div>
   <div class="sim-pair"><span>初始 {{usd(book.initial)}}</span><span>结算 T+{{book.lag}}</span><span>{{book.costing==='fifo'?'先进先出':'平均成本'}}</span></div>
   <div class="sim-pair"><span>现金 {{usd(live.cash)}}</span><span>应收 {{usd(live.credit)}}</span><span>已实现 {{usd(live.realized,true)}}</span></div>
   <div v-for="[s,w] in weights.slice(0,5)" :key="s" class="sim-weight"><b>{{s}}</b><div class="sim-rail"><i :style="{width:scaled(w/live.single_limit)}"/></div><span>{{pct(w)}}</span></div>
   <p v-if="!weights.length">当前空仓</p>
   <small v-else>前五大仓位合计 {{pct(live.top5)}} · 进度条按单股上限 {{pct(live.single_limit)}} 计</small>
   <div v-if="analysis&&weights.length" class="sim-pair">
    <span>下跌 10% 压力损失 {{usd(live.gap10)}}</span>
    <span>估计日波动 {{pct(analysis.portfolio.volatility)}} · {{analysis.portfolio.samples}} 个样本</span>
   </div>
   <div v-if="analysis?.portfolio.correlated.length" class="sim-pair">
    <span v-for="[a,b,r] in analysis.portfolio.correlated" :key="a+'-'+b">{{a}} 与 {{b}} 相关系数 {{fmt(r)}}</span>
   </div>
   <div v-if="Object.keys(live.sectors).length" class="sim-pair"><span v-for="(w,sector) in live.sectors" :key="sector">{{sector}} {{pct(w)}}</span></div>
   <p v-if="risks.length" class="warn">距离止损价不足 3% 或已触及 · {{risks.join('、')}}</p>
  </section>
  <section class="sim-area">
   <div class="sim-line"><h3>AI（人工智能）决策监控</h3><button class="link" @click="emit('section','行情与决策')">查看依据</button></div>
   <div class="sim-pair"><span>{{book.strategy==='ensemble'?'融合策略':book.strategy==='manual'?'手动模拟':book.strategy==='ai'?'AI（人工智能）策略':book.strategy}}</span>
    <span v-if="book.model" :title="book.model">模型 {{numberOf(book.model)}} · 第 {{book.version}} 版</span>
    <span>{{live.recent[0]?.regime||'暂无市场判断'}}</span></div>
   <div class="sim-flow"><span v-for="[label,key] in flow" :key="key">{{label}}<b>{{live.funnel[key]}}</b></span></div>
   <small>核验按当日信号独立统计，含未交易信号。监控 {{live.watched}} 只 · 有效行情 {{live.covered}} 只 · 唯一信号 {{live.funnel.predicted}} 个 · 持有 {{live.funnel.holds}} · 买入 {{live.funnel.buy}} · 卖出 {{live.funnel.sell}} · 未通过 {{live.funnel.blocked}} · 弃权 {{live.funnel.abstained}} · 待到期核验 {{live.funnel.pending}}</small>
   <p v-if="live.decision_at">最后决策 {{fullTime(live.decision_at)}} {{marketInfo.time}} · 处理耗时 {{live.last_inference_us!=null?fmt(live.last_inference_us/1000)+' 毫秒':'未记录'}}</p>
   <div class="sim-pair" v-if="Object.keys(live.reasons).length"><span v-for="(n,why) in live.reasons" :key="why">{{why}} × {{n}}</span></div>
   <div class="scroll" v-if="live.recent.length"><table aria-label="最近决策"><thead><tr><th>决策时间 · {{marketInfo.time}}</th><th>代码</th><th>版本</th><th>期限</th><th>参考价</th><th>持有</th><th>目标</th><th>建议数量</th><th>预期收益</th><th>正收益概率</th><th>预估成本</th><th>结果</th><th>最近成交价</th><th>原因</th><th>依据</th></tr></thead>
    <tbody><tr v-for="r in live.recent.slice(0,4)" :key="r.seq"><td>{{new Date(r.at).toLocaleString('zh-CN',{timeZone:marketInfo.zone,hour12:false})}}</td><td>{{r.symbol}}</td><td>{{r.version??'—'}}</td><td>{{r.horizon??'—'}}</td><td class="af-number">{{usd(r.price)}}</td><td>{{r.held??'—'}}</td><td>{{r.target??'—'}}</td><td :class="tone(r.delta)">{{r.delta}}</td><td class="af-number">{{pct(r.expected,true)}}</td><td class="af-number">{{pct(r.probability)}}</td><td class="af-number">{{usd(r.cost)}}</td><td>{{r.fill?'已成交':r.approved?'通过':'未执行'}}</td><td class="af-number">{{usd(r.fill)}}</td><td><span class="sim-ellipsis" tabindex="0" :title="r.reason">{{r.reason||'—'}}</span></td><td><button class="link" :title="r.reason" @click="emit('inspect',r)">查看原因</button></td></tr></tbody>
   </table></div>
   <p v-else>{{live.mode==='manual'?'手动账户未绑定预测模型。':'还没有已记录的决策。'}}</p>
  </section>
  <section class="sim-area">
   <div class="sim-line"><h3>风险额度</h3><button class="link" @click="expanded=!expanded">{{expanded?'收起':'全部限制'}}</button></div>
   <div class="sim-limit" v-for="v in rows" :key="v.label">
    <div><span>{{v.label}} <b :class="riskTone(v.level)">{{v.level}}</b></span><span>{{v.percent?pct(v.value):v.value}} / {{v.percent?pct(v.limit):v.limit}}</span></div>
    <div class="sim-rail"><i :class="riskTone(v.level)" :style="{width:scaled(v.use??1)}"/></div>
    <small v-if="expanded">{{v.minimum?'储备余量':'剩余'}} {{v.percent?pct(v.remaining):v.remaining}} · 最近触发 {{fullTime(v.triggered)}}</small>
   </div>
   <div v-if="expanded" class="sim-pair"><span>持仓止损 {{usd(live.stop_loss)}}</span><span>挂买风险 {{usd(live.pending_loss)}}</span><span>预留挂买 {{usd(live.pending_buy)}}</span></div>
   <small v-if="live.risk_event">{{time(live.risk_event.at)}}　{{live.risk_event.symbol}} {{live.risk_event.reason}}</small>
  </section>
 </div>
 <details class="sim-fold">
  <summary>当日执行质量与交易成本　成交 {{c.FILL}} 笔 · 活动委托 {{live.active}} · 部分成交 {{live.partial}} · 风控拒单 {{c.RISK_REJECTED}}</summary>
  <div class="sim-values">
   <span>开日延续 / 当日受理<b>{{execution.opening}} / {{c.ACCEPTED}}</b></span>
   <span>部分完成率<b>{{pct(execution.partial_rate)}}</b></span><span>撤单率<b>{{pct(execution.cancel_rate)}}</b></span>
   <span>拒单率<b>{{pct(execution.reject_rate)}}</b></span><span>风控拦截率<b :class="execution.risk_rate?'warn':''">{{pct(execution.risk_rate)}}</b></span>
   <span>双边换手率<b>{{pct(execution.turnover)}}</b></span>
   <span>等待中位数（毫秒）<b>{{fmt(execution.waiting_ms[0])}}</b></span><span>等待第99百分位（毫秒）<b>{{fmt(execution.waiting_ms[2])}}</b></span>
   <span>委托创建<b>{{c.CREATED}}</b></span><span>提交被拒<b>{{c.REJECTED}}</b></span><span>完全成交<b>{{c.FILLED}}</b></span><span>撤单 / 过期<b>{{c.CANCELLED}} / {{c.EXPIRED}}</b></span>
   <span>委托成交率<b>{{pct(execution.fill_rate)}}</b></span><span>数量完成率<b>{{pct(execution.qty_rate)}}</b></span>
   <span>买入金额<b>{{usd(c.buy)}}</b></span><span>卖出金额<b>{{usd(c.sell)}}</b></span><span>净买入<b :class="tone(c.buy-c.sell)">{{usd(c.buy-c.sell,true)}}</b></span>
   <span>佣金<b>{{usd(c.fee)}}</b></span><span>滑点<b>{{usd(c.slippage)}}</b></span><span>价差<b>{{usd(c.spread)}}</b></span><span>冲击<b>{{usd(c.impact)}}</b></span>
   <span>加权滑点（基点）<b>{{fmt(execution.weighted_slip_bp)}}</b></span><span>成本占成交额<b>{{pct(execution.cost_rate)}}</b></span>
   <span>平均等待（毫秒）<b>{{fmt(execution.average_wait)}}</b></span><span>等待第95百分位（毫秒）<b>{{fmt(execution.waiting_ms[1])}}</b></span>
   <span>当日成本<b :class="{warn:c.cost>0}">{{usd(c.cost)}}</b></span><span>累计成本<b :class="{warn:t.cost>0}">{{usd(t.cost)}}</b></span>
  </div>
  <div class="sim-pair" v-if="Object.keys(execution.by_symbol).length"><span>当日已实现盈亏</span><span v-for="(value,symbol) in execution.by_symbol" :key="symbol">{{symbol}} {{usd(value,true)}}</span></div>
  <small>按{{marketInfo.time}}账务日汇总。成交率以当日结束的完全成交、已撤销和已过期委托为分母，部分完成率和撤单率使用相同分母。拒单率按当日受理与拒绝总数计算，风控拦截率含建单前否决。双边换手率为买卖额合计除以日初调整净资产。</small>
 </details>
 <details class="sim-fold" v-if="analysis">
  <summary>预测到期与投资贡献　{{live.mode==='replay'?'历史回放':live.mode==='shadow'?'独立影子':'账户到期反馈'}}</summary>
  <div class="sim-line">
   <select v-model="windowDays" aria-label="预测核验窗口"><option v-for="n in [20,60,120]" :key="n" :value="String(n)">近 {{n}} 个账务日</option><option value="version">当前模型版本</option><option value="all">全部到期结果</option></select>
   <select v-if="analysis.profiles.length" v-model="profile" aria-label="模型版本与预测期限"><option v-for="(group,i) in analysis.profiles" :key="i" :value="i">{{group.model?numberOf(group.model):'未记录模型'}} · 版本 {{group.version??'未知'}} · {{group.strategy||'未记录策略'}} {{group.strategy_version||''}} · 期限 {{group.horizon??'未知'}}</option></select>
   <a href="#/model-center">独立模型对照与准入</a>
  </div>
  <div v-if="outcomes?.samples" class="sim-values">
    <span>到期样本<b>{{outcomes.samples}}</b></span><span>方向准确率<b>{{pct(outcomes.accuracy)}}</b></span>
    <span>Rank IC（秩信息系数）<b>{{decimal(outcomes.rank_ic,4)}}</b></span>
    <span>ICIR（信息系数稳定性）<b>{{decimal(outcomes.icir,3)}}</b></span><span>RMSE（均方根误差）<b>{{pct(outcomes.rmse)}}</b></span><span>Brier（布里尔分数）<b>{{decimal(outcomes.brier,4)}}</b></span>
    <span>MAE（平均绝对误差）<b>{{pct(outcomes.mae)}}</b></span><span>ECE（期望校准误差）<b>{{pct(outcomes.ece)}}</b></span>
    <span>高置信命中率 · {{outcomes.confidence_n}} 条<b>{{pct(outcomes.confident)}}</b></span>
    <span>通过信号平均收益<b :class="tone(outcomes.selected)">{{pct(outcomes.selected,true)}}</b></span><span>未通过平均收益<b :class="tone(outcomes.skipped)">{{pct(outcomes.skipped,true)}}</b></span>
  </div>
  <p v-else>暂无已到期、可核验的预测样本。</p>
  <div class="scroll" v-if="outcomes"><table aria-label="到期分组"><thead><tr><th>分组</th><th>样本</th><th>方向准确率</th><th>高置信命中</th><th>平均绝对误差</th><th>校准误差</th></tr></thead><tbody>
   <tr v-for="(g,name) in analysis.profiles[profile].segments" :key="name"><td>{{name}}</td><td>{{g.samples}}</td><td class="af-number">{{pct(g.accuracy)}}</td><td class="af-number">{{pct(g.confident)}}</td><td class="af-number">{{pct(g.mae)}}</td><td class="af-number">{{pct(g.ece)}}</td></tr>
  </tbody></table></div>
  <p>窗口核验 {{analysis.settled}} 条 · 累计无效反馈 {{analysis.invalid_outcomes}} 条 · 待到期 {{live.funnel.pending}} 条 · 当前有效预测覆盖 {{pct(live.prediction_coverage)}}。</p>
  <p v-if="drift?.psi!=null">预测分布漂移 · PSI（群体稳定性指数） <b>{{decimal(drift.psi,4)}}</b>　同模型、同预测期限的冻结回放截至 {{drift.through}}，共 {{drift.count}} 条参考预测。</p>
  <p v-else>模型漂移暂不可评估 · {{drift?.reason||'等待有效前瞻样本'}}</p>
  <small>高置信指预测方向概率至少 70%。信号分组收益未计成交成本，独立增益须使用同期、同风险对照验证。</small>
  <div class="sim-pair"><span>累计盈利因子 {{fmt(live.profit_factor)}}</span><span>单笔平仓期望 {{usd(live.expectation)}}</span>
    <span>同期超额 {{pct(live.comparison?.excess,true)}}</span><span v-if="live.comparison">{{live.comparison.start}} 至 {{live.comparison.end}}</span></div>
 </details>
 <SimulationAnalysis :live="live" :data="analysis" :health="service" :period="period" @compare="compare=$event"/>
 <details class="sim-fold" v-if="service">
  <summary>运行与对账　行情覆盖 {{live.covered}} / {{live.watched}} · 待核对订单 {{live.unknown}} · {{Object.values(live.checks).some(Boolean)?'存在差异':'资金及持仓相符'}}</summary>
  <div class="sim-values">
   <span>冻结差异<b>{{usd(live.checks.frozen)}}</b></span><span>成交笔数差异<b>{{live.checks.fills}}</b></span><span>委托余量差异<b>{{live.checks.orders}}</b></span><span>现金差异<b>{{usd(live.checks.cash)}}</b></span><span>持仓差异（股）<b>{{live.checks.positions}}</b></span>
   <span>手续费差异<b>{{usd(live.checks.fees)}}</b></span><span>最近账本核对<b>{{time(live.checked)}}</b></span>
   <span>最后行情 · {{marketInfo.time}}<b>{{time(live.latest)}}</b></span><span>行情年龄（秒）<b>{{live.latest?fmt((live.asof-live.latest)/1000):'—'}}</b></span>
   <span>接收第95百分位（毫秒）<b>{{fmt(live.latencies[1])}}</b></span><span>决策第95百分位（毫秒）<b>{{fmt(live.decision_us.length?live.decision_us[1]/1000:null)}}</b></span>
   <span>最后日结<b>{{live.last_review||'—'}}</b></span><span>服务运行（小时）<b>{{fmt(service.uptime/3600)}}</b></span><span>系统待处理 / 异常批次<b>{{service.queues.incoming}} / {{service.queues.invalid}}</b></span>
   <span>账户待恢复 / 待发送<b>{{service.queues.recovery}} / {{service.queues.outbox}}</b></span>
   <span v-if="service.provider">外部分析调用（全局）<b>{{service.provider.calls}} 次</b></span>
  </div>
  <p>数据流 {{streams||'暂无连接记录'}} · {{live.mode==='replay'?'回放使用虚拟时间':'行情有效期 '+live.ttl/1000+' 秒'}} · <a href="#/sources">行情配置</a></p>
  <small v-if="service.provider">全局外部分析费用（协调世界时当日）　已确认 ${{decimal(service.provider.cost,6)}}　预留 ${{decimal(service.provider.held,6)}}　日预算 {{service.provider.limit?'$'+service.provider.limit:'未启用'}}</small>
 </details>
</div>
</template>
