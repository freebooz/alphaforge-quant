<script setup lang="ts">
import { computed,ref,shallowRef,watch,onMounted,onBeforeUnmount } from 'vue'
import { type Api,pct,money,decimal,tone } from './research'
import { type KPI, type Period } from './simulation-feed'
import { useNumber } from './display'
import SimulationCurve from './SimulationCurve.vue'
import './simulation-dashboard.css'

const props=defineProps<{api:Api;live:KPI;book:Record<string,any>;channel:string;stale:boolean;blocked:string;refreshKey?:number}>()
const emit=defineEmits<{inspect:[value:Record<string,any>];section:[value:string]}>()
const numberOf=useNumber()
const period=ref('20'),start=ref(''),end=ref(''),windowDays=ref('20')
const analysis=shallowRef<Period>(),error=ref(''),expanded=ref(false)
const accountStatus:Record<string,string>={NORMAL:'运行中',PAUSED:'已暂停',EMERGENCY_STOP:'紧急停止',REDUCE_ONLY:'仅减仓',RESTRICTED:'限制新增',ARCHIVED:'已归档',RECONCILING:'待对账'}
const historical=computed(()=>props.live.mode==='replay'||props.live.day!==props.live.asof_day)
const t=computed(()=>props.live.metrics)
const execution=computed(()=>props.live.execution)
const c=computed(()=>execution.value.counts)
const outcomes=computed(()=>analysis.value?.quality[windowDays.value])
const usd=(v?:number|null,signed=false)=>v==null?'—':(v<0?'−':signed&&v>0?'+':'')+'$'+money(Math.abs(v)/100)
const time=(value?:number|null)=>value?new Date(value).toLocaleTimeString('zh-CN',{timeZone:'America/New_York',hour12:false}):'—'
const fmt=(v?:number|null)=>v==null?'—':decimal(v,2)
const dot=(n:number)=>n>=1?'danger':n>=.8?'warn':n>=.6?'watch':'ok'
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
  return '已接收预测'
})
const cards=computed(()=>{
  const k=props.live,m=k.metrics
  const sample=k.closed?'已平仓 '+k.closed+' 笔':'暂无平仓'
  const day=historical.value?'当日':'今日'
  return [
    ['账户总资产',usd(m.nav),'美元 · 净资产',''],
    [day+'盈亏',usd(m.today,true),'扣除交易成本',tone(m.today)],
    [day+'收益率',pct(k.today_rate,true),'剔除出入金',tone(k.today_rate)],
    ['累计净收益',usd(m.pnl,true),'账户成立以来',tone(m.pnl)],
    ['累计收益率',pct(m.net_return,true),'时间加权收益',tone(m.net_return)],
    ['可用资金',usd(m.available),'冻结 '+usd(k.frozen),''],
    ['持仓市值',usd(m.market),'浮盈亏 '+usd(m.unrealized,true),''],
    ['总仓位',pct(m.exposure),'不含未成交买单',''],
    ['当前回撤',pct(m.current_dd),'风控口径',dot(m.current_dd/k.drawdown_limit)],
    ['最大回撤',pct(k.max_dd),'账户历史峰值',''],
    [day+'风险额度使用率',pct(k.daily_use),'日限额 '+pct(k.daily_limit),dot(k.daily_use)],
    ['持仓股票数量',k.position_count+' / '+k.position_limit,'当前 / 上限',''],
    ['交易胜率',pct(k.win_rate),sample,''],
    ['盈亏比',fmt(k.payoff),k.payoff==null?'盈亏样本不足':'平均盈利 / 平均亏损',''],
    ['超额收益率',pct(k.comparison?.excess,true),k.comparison?'相对 SPY（标普500基金）':'缺少同期基准',tone(k.comparison?.excess)],
    ['当前风险状态',props.stale?'待核验':k.level,k.reason||'按账户规则监控',props.stale?'warn':k.level==='正常'?'ok':k.level==='预警'?'warn':'danger']
  ]
})
const weights=computed(()=>Object.entries(props.live.weights).sort((a,b)=>b[1]-a[1]))
const rows=computed(()=>props.live.limits.filter((_,i)=>expanded.value||[0,1,4,5,8,11].includes(i)))
const flow=computed(()=>[['预测信号', 'predicted'],['调仓机会','opportunities'],['风控通过','approved'],['已受理','submitted'],['已成交','filled']])
const risks=computed(()=>Object.entries(props.live.positions).filter(([,p])=>p.floor>0&&p.mark<=p.floor*1.03).map(([s])=>s))
const streams=computed(()=>Object.entries(analysis.value?.streams??{}).map(([key,v])=>key.toUpperCase()+(v.connected?' 已连接':' 断开')).join(' · '))
let timer=0,gen=0
let current:AbortController|undefined
async function refresh(clear=false){
 const id=++gen
 current?.abort()
 if(clear)analysis.value=undefined
 if(period.value==='custom'&&(!start.value||!end.value||start.value>end.value)){error.value='请选择完整且有效的日期区间';return}
 const query=new URLSearchParams({window:period.value})
 if(period.value==='custom'){query.set('start',start.value);query.set('end',end.value)}
 current=new AbortController()
 try{
  const r=await props.api<Period>('simulation/accounts/'+encodeURIComponent(props.live.account)+'/kpi/history?'+query,{signal:current.signal})
  if(id===gen&&r.account===props.live.account){analysis.value=r;error.value=''}
 }catch(e){if(id===gen)error.value=e instanceof Error?e.message:'统计暂不可用'}
}
watch([period,start,end],()=>refresh(true))
watch(()=>[props.refreshKey,props.live.day,props.live.last_review,props.live.latest_mark?.at,props.live.closed,props.live.funnel.pending].join('/'),()=>refresh())
onMounted(()=>{refresh();timer=window.setInterval(()=>{if(!document.hidden)refresh()},30000)})
onBeforeUnmount(()=>{gen++;current?.abort();clearInterval(timer)})
</script>
<template>
<div class="sim-dashboard" :class="{offline:stale}">
 <div class="sim-state" aria-label="模拟交易运行状态">
  <strong :class="live.simulation&&live.status==='NORMAL'&&!stale?'ok':'warn'">{{live.mode==='replay'?'历史回放':!live.simulation?'监控停用':accountStatus[live.status]||'状态待核验'}}</strong>
  <span>{{authorization}}</span><span>{{live.market}}</span><span>{{ai}}</span>
  <span v-if="live.mode!=='replay'&&live.market==='交易中'">行情有效 {{live.covered}} / {{live.watched}}</span>
  <span>{{live.mode==='replay'?'虚拟时钟':channel}} · {{live.asof_day}} {{time(live.asof)}} 美东</span>
  <a href="#/runtime?tab=trade" v-if="live.mode!=='replay'">交易控制与紧急停止</a>
 </div>
 <div v-if="historical&&live.mode!=='replay'" class="sim-alert">最近账务日为 {{live.day}}，当日盈亏、成交和持仓按该日最后记录显示。</div>
 <div v-if="live.market==='交易中'&&live.stale.length" class="alert" role="alert">持仓行情失效或缺失 · {{live.stale.join('、')}}　净资产与盈亏沿用最后估值。</div>
 <div v-if="live.level!=='正常'||blocked" class="sim-alert">{{live.level}}　{{live.reason||blocked||'请检查风险额度和账户状态'}} <a href="#/risk">查看风险控制</a></div>
 <div class="sim-metrics" aria-label="账户核心指标">
  <div v-for="[label,value,caption,color] in cards" :key="label" class="sim-metric">
   <span>{{label}}</span><b :class="color">{{value}}</b><small tabindex="0" :title="caption">{{caption}}</small>
  </div>
 </div>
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
    <span>下跌 10% 压力损失 {{usd(analysis.portfolio.gap10)}}</span>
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
   <small>按账务日内唯一信号计 · 买入 {{live.funnel.buy}} · 卖出 {{live.funnel.sell}} · 未通过 {{live.funnel.blocked}} · 弃权 {{live.funnel.abstained}} · 待到期核验 {{live.funnel.pending}}</small>
   <div class="scroll" v-if="live.recent.length"><table aria-label="最近决策"><thead><tr><th>决策时间 · 美东</th><th>代码</th><th>建议数量</th><th>预期收益</th><th>正收益概率</th><th>结果</th><th>依据</th></tr></thead>
    <tbody><tr v-for="r in live.recent.slice(0,4)" :key="r.seq"><td>{{new Date(r.at).toLocaleString('zh-CN',{timeZone:'America/New_York',hour12:false})}}</td><td>{{r.symbol}}</td><td>{{r.delta}}</td><td>{{pct(r.expected,true)}}</td><td>{{pct(r.probability)}}</td><td>{{r.approved?'通过':'未执行'}}</td><td><button class="link" :title="r.reason" @click="emit('inspect',r)">查看原因</button></td></tr></tbody>
   </table></div>
   <p v-else>{{live.mode==='manual'?'手动账户未绑定预测模型。':'还没有已记录的决策。'}}</p>
  </section>
  <section class="sim-area">
   <div class="sim-line"><h3>风险额度</h3><button class="link" @click="expanded=!expanded">{{expanded?'收起':'全部限制'}}</button></div>
   <div class="sim-limit" v-for="v in rows" :key="v.label">
    <div><span>{{v.label}}</span><span>{{v.percent?pct(v.value):v.value}} / {{v.percent?pct(v.limit):v.limit}}</span></div>
    <div class="sim-rail"><i :class="v.use==null?'danger':dot(v.use)" :style="{width:scaled(v.use??1)}"/></div>
   </div>
   <small v-if="live.risk_event">{{time(live.risk_event.at)}}　{{live.risk_event.symbol}} {{live.risk_event.reason}}</small>
  </section>
 </div>
 <details class="sim-fold">
  <summary>当日执行质量与交易成本　成交 {{c.FILL}} 笔 · 活动委托 {{live.active}} · 部分成交 {{live.partial}} · 风控拒单 {{c.RISK_REJECTED}}</summary>
  <div class="sim-values">
   <span>委托创建<b>{{c.CREATED}}</b></span><span>提交被拒<b>{{c.REJECTED}}</b></span><span>完全成交<b>{{c.FILLED}}</b></span><span>撤单 / 过期<b>{{c.CANCELLED}} / {{c.EXPIRED}}</b></span>
   <span>委托成交率<b>{{pct(execution.fill_rate)}}</b></span><span>数量完成率<b>{{pct(execution.qty_rate)}}</b></span>
   <span>买入金额<b>{{usd(c.buy)}}</b></span><span>卖出金额<b>{{usd(c.sell)}}</b></span><span>净买入<b>{{usd(c.buy-c.sell,true)}}</b></span>
   <span>佣金<b>{{usd(c.fee)}}</b></span><span>滑点<b>{{usd(c.slippage)}}</b></span><span>价差<b>{{usd(c.spread)}}</b></span><span>冲击<b>{{usd(c.impact)}}</b></span>
   <span>加权滑点（基点）<b>{{fmt(execution.weighted_slip_bp)}}</b></span><span>成本占成交额<b>{{pct(execution.cost_rate)}}</b></span>
   <span>平均等待（毫秒）<b>{{fmt(execution.average_wait)}}</b></span><span>等待第95百分位（毫秒）<b>{{fmt(execution.waiting_ms[1])}}</b></span>
   <span>当日成本<b>{{usd(c.cost)}}</b></span><span>累计成本<b>{{usd(t.cost)}}</b></span>
  </div>
  <div class="sim-pair" v-if="Object.keys(execution.by_symbol).length"><span>当日已实现盈亏</span><span v-for="(value,symbol) in execution.by_symbol" :key="symbol">{{symbol}} {{usd(value,true)}}</span></div>
  <small>按美东账务日汇总。成交率以当日结束的完全成交、已撤销和已过期委托为分母，数量完成率包含其中已成交的份额。</small>
 </details>
 <details class="sim-fold" v-if="analysis">
  <summary>预测到期与投资贡献　{{live.mode==='replay'?'历史回放':live.mode==='shadow'?'独立影子':'账户到期反馈'}}</summary>
  <div class="sim-line">
   <select v-model="windowDays" aria-label="预测核验窗口"><option v-for="n in [20,60,120]" :key="n" :value="String(n)">近 {{n}} 个账务日</option></select>
   <a href="#/model-center">独立模型对照与准入</a>
  </div>
  <div v-if="outcomes?.samples" class="sim-values">
    <span>到期样本<b>{{outcomes.samples}}</b></span><span>方向准确率<b>{{pct(outcomes.accuracy)}}</b></span>
    <span>Rank IC（秩信息系数）<b>{{decimal(outcomes.rank_ic,4)}}</b></span>
    <span>Brier（布里尔分数）<b>{{decimal(outcomes.brier,4)}}</b></span>
    <span>MAE（平均绝对误差）<b>{{pct(outcomes.mae)}}</b></span><span>ECE（期望校准误差）<b>{{pct(outcomes.ece)}}</b></span>
    <span>高置信命中率 · {{outcomes.confidence_n}} 条<b>{{pct(outcomes.confident)}}</b></span>
    <span>通过信号平均收益<b>{{pct(outcomes.selected,true)}}</b></span><span>未通过平均收益<b>{{pct(outcomes.skipped,true)}}</b></span>
  </div>
  <p v-else>暂无已到期、可核验的预测样本。</p>
  <small>高置信指预测方向概率至少 70%。信号分组收益未计成交成本，独立增益须使用同期、同风险对照验证。</small>
  <div class="sim-pair"><span>累计盈利因子 {{fmt(live.profit_factor)}}</span><span>单笔平仓期望 {{usd(live.expectation)}}</span>
    <span>同期超额 {{pct(live.comparison?.excess,true)}}</span><span v-if="live.comparison">{{live.comparison.start}} 至 {{live.comparison.end}}</span></div>
 </details>
 <details class="sim-fold" v-if="analysis">
  <summary>运行与对账　行情覆盖 {{live.covered}} / {{live.watched}} · 待核对订单 {{live.unknown}} · {{Object.values(live.checks).some(Boolean)?'存在差异':'资金及持仓相符'}}</summary>
  <div class="sim-values">
   <span>现金差异<b>{{usd(live.checks.cash)}}</b></span><span>持仓差异（股）<b>{{live.checks.positions}}</b></span>
   <span>手续费差异<b>{{usd(live.checks.fees)}}</b></span><span>最近账本核对<b>{{time(live.checked)}}</b></span>
   <span>最后行情 · 美东<b>{{time(live.latest)}}</b></span><span>行情年龄（秒）<b>{{live.latest?fmt((live.asof-live.latest)/1000):'—'}}</b></span>
   <span>接收第95百分位（毫秒）<b>{{fmt(live.latencies[1])}}</b></span><span>决策第95百分位（毫秒）<b>{{fmt(live.decision_us.length?live.decision_us[1]/1000:null)}}</b></span>
   <span>最后日结<b>{{live.last_review||'—'}}</b></span><span>服务运行（小时）<b>{{fmt(analysis.uptime/3600)}}</b></span><span>系统待处理 / 异常批次<b>{{analysis.queues.incoming}} / {{analysis.queues.invalid}}</b></span>
   <span>账户待恢复 / 待发送<b>{{analysis.queues.recovery}} / {{analysis.queues.outbox}}</b></span>
   <span v-if="analysis.provider">外部分析调用（全局）<b>{{analysis.provider.calls}} 次</b></span>
  </div>
  <p>数据流 {{streams||'暂无连接记录'}} · {{live.mode==='replay'?'回放使用虚拟时间':'行情有效期 '+live.ttl/1000+' 秒'}} · <a href="#/sources">行情配置</a></p>
  <small v-if="analysis.provider">全局外部分析费用（协调世界时当日）　已确认 ${{decimal(analysis.provider.cost,6)}}　预留 ${{decimal(analysis.provider.held,6)}}　日预算 {{analysis.provider.limit?'$'+analysis.provider.limit:'未启用'}}</small>
 </details>
</div>
</template>
