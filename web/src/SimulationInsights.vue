<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import {computed,ref,watch} from "vue"
import {type Api,money,pct,tone} from "./research"
import HistoricalPlot from "./HistoricalPlot.vue"
import HistoricalCandles from "./HistoricalCandles.vue"

type Item=Record<string,any>
type Trace={seq:number,audit:Item,events:Item[],journals:Item[],fills:Item[],orders:Record<string,Item[]>,decisions:Record<string,Item>,related:Record<string,Item[]>,before?:number}
const props=defineProps<{data:{book:Item,days:Item[],insights:Item},api:Api,trace:boolean}>()
const emit=defineEmits<{detail:[row:Item]}>()
const book=computed(()=>props.data.book),stats=computed(()=>props.data.insights)
const pf=computed(()=>stats.value.portfolio),risk=computed(()=>stats.value.risk)
const outcome=computed(()=>stats.value.outcomes),comparison=computed(()=>stats.value.comparison)
const proc=computed(()=>stats.value.process)
const timings:Record<string,string>={cycle:"事件循环",risk:"风险审核",order:"委托提交",transition:"订单状态转换",fill:"成交处理",save:"账务写入",transaction:"指令事务含提交",reconcile:"独立对账"}
const pipeline=computed(()=>stats.value.recent_decisions[0]?.pipeline_us)
const days=computed(()=>props.data.days.map(d=>d.day))
const curves=computed(()=>{
 const d=props.data.days
 const series:Record<string,number[]>={}
 if(d.length&&d[0].net_return>-1)series["账户 %"]=d.map(v=>100*((1+v.net_return)/(1+d[0].net_return)-1))
 if(d.length&&d.every(v=>v.benchmark>0))series[marketInfo.benchmark+' %']=d.map(v=>100*(v.benchmark/d[0].benchmark-1))
 series["回撤 %"]=d.map(v=>-100*v.current_dd)
 return series
})
const time=(n:number)=>new Date(n).toLocaleString("zh-CN",{timeZone:marketInfo.zone,hour12:false})
const intraday=computed(()=>stats.value.intraday.filter((v:Item)=>new Date(v.at).toLocaleDateString("sv-SE",{timeZone:marketInfo.zone})===book.value.day))
const usd=(n?:number)=>n==null?"—":(n<0?"−":"")+marketInfo.prefix+money(Math.abs(n/100))
const decimal=(n?:number,places=2)=>n==null?"—":n.toFixed(places)
const symbols=computed<string[]>(()=>[...new Set<string>([...book.value.watch,...Object.keys(book.value.quotes),...props.data.days.flatMap(d=>Object.keys(d.candles||{}))])].sort())
const selected=ref(""),page=ref<Trace>(),error=ref(""),loading=ref(false)
const symbol=computed(()=>selected.value||page.value?.fills[0]?.symbol||stats.value.last_fill?.symbol||symbols.value[0])
const ledger:Record<string,string>={available:"可用资金",reserved:"冻结资金",unsettled:"待结算",capital:"投入本金",fees:"佣金",receivable:"应收股息",securities:"证券本金",realized_gross:"已实现毛收益",dividends:"股息收入"}
const events:Record<string,string>={PREDICTION:"预测",DECISION:"策略决策",RISK_REJECTED:"风控拒绝",ACCEPTED:"审核通过",TRIGGER:"条件触发",EXIT_SIGNAL:"风险退出",FILL:"成交与持仓",REVIEW:"平仓复盘",OUTCOME:"预测到期",CANCELLED:"撤销",EXPIRED:"到期",MARK:"估值",BAR:"分钟线",CREATED:"委托创建",WAIT:"等待",HALT:"停牌",RISK:"风控",DIAGNOSTIC:"诊断"}
let request=0
async function query(before?:number) {
 const id=++request
 error.value="";loading.value=true
 const args=new URLSearchParams({symbol:selected.value})
 if(before)args.set("before",String(before))
 try{
  const next=await props.api<Trace>("simulation/accounts/"+book.value.id+"/trace?"+args)
  if(id===request)page.value=next
 }catch(e){if(id===request){error.value=String(e);page.value=undefined}}
 finally{if(id===request)loading.value=false}
}
watch([()=>props.trace,selected],()=>{page.value=undefined;if(props.trace)query()},{immediate:true})
const steps=computed(()=>page.value?.events.filter(x=>events[x.kind])||[])
const entries=computed(()=>page.value?.journals.flatMap(x=>x.entries.map((v:Item)=>({...v,event:x})))||[])
const holding=computed(()=>props.data.days.filter(d=>d.positions?.[symbol.value]))
const prices=computed(()=>{
 const p=holding.value.map(d=>d.positions[symbol.value])
 return {"持仓均价":p.map(v=>v.basis/v.qty/100),"止损":p.map(v=>v.floor/100),"止盈":p.map(v=>v.take/100),"收盘":p.map(v=>v.mark/100)}
})
const candles=computed(()=>{
 const fill=page.value?.fills.filter(v=>v.symbol===symbol.value)||[]
 const bars=steps.value.filter(v=>v.kind==="BAR"&&v.symbol===symbol.value).reverse()
 const bar=(a:number[])=>[a[0],a[3],a[2],a[1],a[4]]
 if(bars.length)return bars.map(v=>({day:time(v.bar_start),bar:bar([...v.ohlc,v.volume]),trades:fill.filter(f=>time(barTime(f))===time(v.bar_start)).map(f=>f.quantity)}))
 return props.data.days.map(d=>{
  const c=d.candles?.[symbol.value]
  return {day:d.day,bar:c?bar(c):null,trades:fill.filter(f=>f.day===d.day).map(f=>f.quantity)}
 })
})
const signals=computed(()=>steps.value.filter(x=>x.symbol===symbol.value&&["PREDICTION","OUTCOME","DECISION"].includes(x.kind)))
function interval(v:Item){
 const s=v.signal
 if(!s?.close_cents||s.return_interval?.length!==2||!s.return_interval.every(Number.isFinite))return "—"
 return s.return_interval.map((x:number)=>usd(s.close_cents*(1+x))).join(" 至 ")
}
function lineage(v:Item) {
 const p=page.value!
 const rows=new Map<number,Item>()
 const include=(items:Item[]=[])=>items.forEach(row=>rows.set(row.seq,row))
 const keys=new Set<string>([v.signal,v.origin_signal])
 for(const id of [...v.entry_orders,v.order_id]){
  include(p.orders[id])
  for(const event of p.orders[id]||[])if(event.kind==="FILL"&&event.signal)keys.add(event.signal)
 }
 include(p.related[v.submitted+"/"+v.symbol])
 for(const key of keys){
  const d=p.decisions[key]
  if(!d)continue
  include([d])
  include(p.related[d.at+"/"+d.symbol])
  include(p.related[key]||p.related[d.decision_day+"/"+d.symbol])
 }
 const timeline=[...rows.values()].sort((a,b)=>a.seq-b.seq).map(x=>({...x,stage:events[x.kind]||x.kind}))
 return {成交:v,原始决策:p.decisions[v.signal]||p.decisions[v.origin_signal]||"无模型信号",建仓决策:p.decisions[v.origin_signal]||"—",委托时间线:timeline}
}
function barTime(x:Item){return x.precision==="L2"?x.market_at-60000:Math.floor(x.market_at/60000)*60000}
function selectFill(day:string){
 const fills=page.value?.fills.filter(x=>x.symbol===symbol.value&&(x.day===day||time(barTime(x))===day))||[]
 if(fills.length)emit("detail",fills.length===1?lineage(fills[0]):Object.fromEntries(fills.map(v=>[v.execution_id||v.seq,lineage(v)])))
}
</script>
<template>
 <div class="insights" v-if="!trace">
  <div class="facts">
   <span>最大单股权重<b>{{pct(pf.largest)}}</b></span><span>止损计划损失<b>{{usd(pf.stop_loss)}}</b></span>
   <span>待买计划损失<b>{{usd(pf.pending_loss)}}</b></span><span>风险预算<b>{{usd(pf.budget)}}</b></span>
   <span>全仓及挂买下跌 10%<b>{{usd(pf.gap10)}}</b></span><span>组合日波动<b>{{pct(pf.volatility)}}</b></span>
   <span>同期超额收益<b>{{pct(stats.excess,true)}}</b></span><span>最大连续亏损<b>{{stats.streak}} 笔</b></span>
  </div>
  <p>持仓收益样本 {{pf.samples}} 日，至少 20 个共同交易日后估算协方差。高相关组合 {{pf.correlated.length}} 对。
   <button class="link" @click="emit('detail',pf)">风险明细</button></p>
  <template v-if="Object.keys(pf.weights).length">
   <p>{{book.strategy}} 持仓分配　<span v-for="(w,s) in pf.weights" :key="s">{{s}} {{pct(Number(w))}}　</span></p>
   <p>历史 SIC 分组敞口　<span v-for="(w,s) in pf.sectors" :key="s">{{s}} {{pct(Number(w))}}　</span>未核验的证券合并管理。</p>
  </template>
  <div class="plots">
   <div v-if="days.length>1"><h3>首个日结点以来的收益与回撤</h3>
    <HistoricalPlot :days="days" :series="curves" label="账户与同期市场收益百分比"/>
    <p v-if="!curves[marketInfo.benchmark+' %']">缺少完整同期基准，已留空。</p>
   </div>
   <div v-if="intraday.length"><h3>盘中盈亏 · {{marketInfo.currency}}</h3>
    <HistoricalPlot :days="intraday.map((v:Item)=>time(v.at))" :series="{'当日盈亏':intraday.map((v:Item)=>v.today/100)}" label="盘中盈亏"/>
   </div>
  </div>
  <p v-if="!intraday.length">暂无当日盘中估值，日线回放不推算分时走势。</p>
  <p v-if="comparison">{{comparison.start}} 至 {{comparison.end}} · 同目标历史回测盈亏 {{usd(comparison.pnl)}}，模拟减回测 {{usd(comparison.delta)}}，含保护、流动性、现金结算与成交假设差异。
   <button class="link" @click="emit('detail',comparison)">核对快照</button></p>
  <h3>收益质量与交易成本</h3>
  <div class="scroll"><table><thead><tr><th>年化收益</th><th>年化波动</th><th>夏普</th><th>索提诺</th><th>卡玛</th><th>VaR 95%</th><th>CVaR 95%</th><th>最差单日</th></tr></thead>
   <tbody><tr><td class="af-number">{{pct(risk.cagr)}}</td><td class="af-number">{{pct(risk.volatility)}}</td><td class="af-number">{{decimal(risk.sharpe)}}</td><td class="af-number">{{decimal(risk.sortino)}}</td><td class="af-number">{{decimal(risk.calmar)}}</td><td class="af-number">{{pct(risk.var95)}}</td><td class="af-number">{{pct(risk.cvar95)}}</td><td class="af-number">{{pct(risk.worst)}}</td></tr></tbody></table></div>
  <p>收益风险指标至少需要 20 个日结点，年化收益和卡玛比率至少需要 252 个。复盘和执行均值各取最近 500 条。</p>
  <div class="scroll"><table><thead><tr><th>平仓次数</th><th>胜率</th><th>平均盈利</th><th>平均亏损</th><th>盈亏比</th><th>利润因子</th><th>每次期望</th><th>最差单笔</th><th>平均等待 ms</th><th>平均滑点 bp</th><th>平均佣金</th></tr></thead>
   <tbody><tr><td>{{stats.samples}}</td><td class="af-number">{{pct(stats.win_rate)}}</td><td class="af-number">{{usd(stats.average_win)}}</td><td class="af-number">{{usd(stats.average_loss)}}</td><td class="af-number">{{decimal(stats.payoff)}}</td><td class="af-number">{{decimal(stats.profit_factor)}}</td><td class="af-number">{{usd(stats.expectation)}}</td><td class="af-number">{{usd(stats.worst_trade)}}</td><td class="af-number">{{decimal(stats.waiting_ms)}}</td><td class="af-number">{{decimal(stats.slippage_bp)}}</td><td class="af-number">{{usd(stats.actual_fees)}}</td></tr></tbody></table></div>
  <p>共收到 {{stats.requests}} 次委托请求　全部成交 {{pct(stats.rates.FILLED)}}　曾部分成交 {{pct(stats.rates.PARTIALLY_FILLED)}}　风控拒绝 {{pct(stats.rates.RISK_REJECTED)}}　撤单 {{pct(stats.rates.CANCELLED)}}　过期 {{pct(stats.rates.EXPIRED)}}</p>
  <h3>预测到期与研究反馈</h3>
  <p>样本 {{outcome.samples}}　方向命中 {{pct(outcome.direction)}}　Brier（布里尔分数） {{decimal(outcome.brier,4)}}　平均绝对误差 {{pct(outcome.mae)}}　入选标的平均收益 {{pct(outcome.selected)}}　未入选 {{pct(outcome.skipped)}}</p>
  <div class="row"><button class="plain" v-for="x in stats.diagnostics" :key="x.seq" @click="emit('detail',x)">{{x.destination}} · {{x.suggestion}}</button></div>
  <h3>运行监控与最近决策</h3>
  <p v-if="pipeline">最近一次预测批次耗时（微秒）　因子 {{pipeline.features}}　模型 {{pipeline.inference}}　策略 {{pipeline.strategy}}</p>
  <details v-if="proc">
   <summary>当前服务性能 · 进程运行 {{proc.uptime_s}} 秒</summary>
   <p>进程平均占用 {{proc.cpu_cores??'—'}} 个 CPU 核　内存 {{proc.resident_mib??'—'}} MiB　工作进程 {{proc.worker_mib??'—'}} MiB　整卡 GPU 利用率 {{pct(proc.gpu_utilization)}}　可用磁盘 {{proc.free_gib??'—'}} GiB</p>
   <p>以下数据取自当前 API 进程，每项保留最近 512 个样本，重启后重新统计。</p>
   <div class="scroll"><table><thead><tr><th>处理步骤</th><th>样本</th><th>P50 μs</th><th>P95 μs</th><th>P99 μs</th><th>累计异常</th></tr></thead>
    <tbody><tr v-for="(v,k) in proc.timings" :key="k"><td>{{timings[k]||k}}</td><td>{{v.n}}</td><td v-for="(n,i) in v.us" :key="i">{{n}}</td><td>{{proc.failures[k]||0}}</td></tr></tbody></table></div>
   <p v-if="!Object.keys(proc.streams).length">本进程暂无 WebSocket 连接记录。</p>
   <p v-for="(stream,feed) in proc.streams" :key="feed">{{feed}} {{stream.connected?'连接中':'已断开'}}　累计连接 {{stream.connections}}　异常 {{stream.errors}}</p>
  </details>
  <p>已处理行情 {{stats.processed}} 条　接收延迟 P50 / P95 / P99（毫秒） {{stats.latencies.join(' / ')||'—'}}　决策耗时（微秒） {{stats.decision_us.join(' / ')||'—'}}</p>
  <p>全局行情待处理 {{stats.queues.incoming}} 批　累计隔离 {{stats.queues.invalid}} 批　账户待恢复 {{stats.queues.recovery}} 批　待投递研究反馈 {{stats.queues.outbox}} 条</p>
  <div class="scroll"><table><thead><tr><th>{{marketInfo.time}}时间</th><th>代码</th><th>目标股数</th><th>净变动</th><th>判断依据</th><th>复核</th></tr></thead>
   <tbody><tr v-for="v in stats.recent_decisions" :key="v.seq"><td>{{time(v.at)}}</td><td>{{v.symbol}}</td><td>{{v.signal?.context?.position?.target_qty??v.target}}</td><td>{{v.signal?.delta??v.delta}}</td><td>{{v.signal?.reason||v.reason||'—'}}</td><td><button class="link" @click="emit('detail',v)">决策快照</button></td></tr></tbody></table></div>
 </div>
 <div class="insights" v-else>
  <div class="row">
   <label>追溯代码 <select v-model="selected"><option value="">全部代码</option><option v-for="s in symbols" :key="s">{{s}}</option></select></label>
   <button class="plain" :disabled="loading" @click="query()">最新记录</button>
   <button class="plain" v-if="page?.before" :disabled="loading" @click="query(page.before)">更早 300 条</button>
   <span v-if="loading">正在独立核对账本…</span><span v-if="error" role="alert">{{error}}</span>
  </div>
  <template v-if="page">
   <p>账户已核对至序号 {{page.seq}}，共 {{page.audit.fills}} 笔成交，净资产 {{usd(page.audit.nav)}}。
    <button class="link" @click="emit('detail',page.audit)">{{page.audit.ledger?'分类账余额':'旧版账本余额'}}</button>
    <span v-if="page.seq!==book.seq">账户已有新记录，可刷新复核。</span>
   </p>
   <p>本页显示 {{page.events.length}} 条事件。图中标出本页 {{symbol}} 成交，点击买卖标记查看决策和订单时间线。</p>
   <HistoricalCandles v-if="candles.some(v=>v.bar)" :candles="candles" :symbol="symbol" :interval="book.mode==='replay'?'日线':'分钟线'" interactive @select="selectFill"/>
   <p v-else>暂无该代码的完整 K 线，不从零散报价补画。</p>
   <details v-if="holding.length"><summary>{{symbol}} 持仓成本与保护水平</summary>
    <HistoricalPlot :days="holding.map(d=>d.day)" :series="prices" label="持仓日均价、止损、止盈与收盘价"/>
    <HistoricalPlot :days="holding.map(d=>d.day)" :series="{['浮动盈亏 '+marketInfo.currency]:holding.map(d=>(d.positions[symbol].mark*d.positions[symbol].qty-d.positions[symbol].basis)/100)}" label="持仓日浮动盈亏"/>
   </details>
   <h3>成交与原始决策</h3>
   <div class="scroll"><table><thead><tr><th>序号</th><th>成交时间 · {{marketInfo.time}}</th><th>代码</th><th>精度</th><th>成交股数</th><th>参考价</th><th>成交价</th><th>成本</th><th>成交后持股</th><th>已实现盈亏</th><th>关联记录</th></tr></thead>
    <tbody><tr v-for="v in page.fills" :key="v.seq"><td>{{v.seq}}</td><td>{{time(v.market_at)}}</td><td>{{v.symbol}}</td><td>{{v.precision||'—'}} {{v.estimated?'估算':v.feed}}</td><td>{{v.quantity}}</td><td class="af-number">{{usd(v.reference)}}</td><td class="af-number">{{usd(v.price)}}</td><td class="af-number">{{usd(v.cost)}}</td><td>{{v.held}}</td><td :class="tone(v.realized)">{{usd(v.realized)}}</td><td><button class="link" @click="emit('detail',lineage(v))">追溯成交</button></td></tr></tbody></table></div>
   <p v-if="!page.fills.length">当前事件页没有成交。</p>
   <details v-if="signals.length"><summary>{{symbol}} 预测、因子与实际结果</summary>
    <div class="scroll"><table><thead><tr><th>{{marketInfo.time}}时间</th><th>阶段</th><th>预测日期</th><th>上涨概率</th><th>预期收益</th><th>收盘价对应的预测区间</th><th>到期收益</th><th>原始输入</th></tr></thead>
     <tbody><tr v-for="v in signals" :key="v.seq"><td>{{time(v.at)}}</td><td>{{events[v.kind]}}</td><td>{{v.decision||v.context?.decision||v.signal?.decision||'—'}}</td><td class="af-number">{{pct(v.probability??v.context?.probability??v.signal?.probability??v.factors?.prob)}}</td><td class="af-number">{{pct(v.expected??v.prediction??v.context?.expected??v.signal?.expected_return??v.factors?.mu)}}</td><td>{{interval(v)}}</td><td class="af-number">{{pct(v.actual)}}</td><td><button class="link" @click="emit('detail',v)">展开快照</button></td></tr></tbody></table></div>
   </details>
   <h3>借贷分录 · {{marketInfo.currency}}</h3>
   <div class="scroll"><table><thead><tr><th>序号</th><th>代码</th><th>事件</th><th>科目</th><th>借方</th><th>贷方</th><th>委托编号</th><th>原始记录</th></tr></thead>
    <tbody><tr v-for="v in entries" :key="v.event.seq+v.ledger_account"><td>{{v.event.seq}}</td><td>{{v.event.symbol||'—'}}</td><td>{{v.event.kind}}</td><td>{{ledger[v.ledger_account]||v.ledger_account}}</td><td class="af-number">{{usd(v.debit)}}</td><td class="af-number">{{usd(v.credit)}}</td><td>{{v.event.order_id||'—'}}</td><td><button class="link" @click="emit('detail',v.event)">分录明细</button></td></tr></tbody></table></div>
   <h3>执行过程 · 按实际发生顺序倒排</h3>
   <div class="scroll"><table><thead><tr><th>序号</th><th>业务时间 · {{marketInfo.time}}</th><th>代码</th><th>节点</th><th>耗时 μs</th><th>原因</th><th>数据与版本</th></tr></thead>
    <tbody><tr v-for="v in steps" :key="v.seq"><td>{{v.seq}}</td><td>{{time(v.at)}}</td><td>{{v.symbol||'—'}}</td><td>{{events[v.kind]}}</td><td>{{v.duration_us??'—'}}</td><td>{{v.reason||v.signal?.reason||'—'}}</td><td><button class="link" @click="emit('detail',v)">节点详情</button></td></tr></tbody></table></div>
  </template>
 </div>
</template>
<style scoped>
.insights{min-width:0;max-width:100%}
.insights .row{flex-wrap:wrap;margin:.8rem 0;align-items:center}
.insights .scroll{max-height:390px}
.insights h3{margin-top:1.2rem}
.plots{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,470px),1fr));gap:1rem}
.plots>div{min-width:0}
</style>
