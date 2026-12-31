<script setup lang="ts">
import { useMarket } from "./marketContext"
const marketInfo=useMarket()
import { useNumber, term, decisionText } from "./display"
const numberOf = useNumber()
import {ref, computed} from 'vue'
import {type Api,type Report,type Ops,type Job,pct,decimal,when} from "./research"
import ModelTrainingLive from "./ModelTrainingLive.vue"
import TrainingReadiness from "./TrainingReadiness.vue"
import ModelQuality from "./ModelQuality.vue"
import {duration,useModelFeed,type Efficiency,type Cohort} from "./modelMetrics"
import HistoricalPlot from "./HistoricalPlot.vue"
type Hypothesis={idea:string;criteria:string;reasons:string[];causes:Record<string,number>}
type History={run_id:string;state:string;version:number;reason:string;updated_at:string;hypothesis?:Hypothesis;previous_run?:string}
type Summary={
  efficiency:Efficiency;cohorts:Cohort[];updated_at:string
  counts:Record<string,number>;today:string;verified_symbols:number;settled:number;warning?:string
  attempts:number;budget:number;job?:{note:string};history:History[];enabled:boolean;note:string
  monitor?:{regime?:string;blockers?:string[];drift?:number};hypothesis?:Hypothesis
  recovery?:{day:string;source:string;target?:string;reason:string}
  provider:{reason:string;model?:string;day_usd:number;month_usd:number;held_usd:number;day_limit_usd:number;month_limit_usd:number;calls:number;
    events:{analysis_id:string;instrument_id:string;analysis_time?:string;event_type?:string;fundamental_change?:number;expected_direction?:string;state:string;evidence_count?:number;cost_usd?:number}[]}
  comparison:{reason:string;samples:number;incremental_return?:number;incremental_cost_usd?:number;proxy_net_after_api?:number;ledger_days?:number;ledger_day?:string
    latest?:{day:string;weight:number;calibration_n:number};groups:Record<string,{accuracy:number|null;brier:number|null;rank_ic:number|null;ece:number|null;paper_return:number|null;proxy_return:number|null;proxy_drawdown:number|null;missing_rate?:number;abstention_rate?:number;max_drawdown?:number;transaction_cost?:number;trades?:number;mean_exposure?:number}>}
}
const props=defineProps<{report?:Report;api:Api;ops?:Ops;completed:Job[];evaluation?:boolean}>()
defineEmits<{open:[id:string]}>()
const {value:state,error,refresh:reload}=useModelFeed<Summary>(props.api,"model-center")
const tab=ref("质量核验"),fold=ref("fold-4"),statusFilter=ref("")
const runtime=ref<InstanceType<typeof ModelTrainingLive>>(),quality=ref<InstanceType<typeof ModelQuality>>()
const current=computed(()=>props.report?.models.find(m=>m.model===fold.value))
const readiness=ref<InstanceType<typeof TrainingReadiness>>()
const selected=computed(()=>quality.value?.registration?.rid===props.report?.run_id?quality.value?.registration?.record:undefined)
const tabs=["质量核验","时序训练","模型对比","混合分析","版本演进","前瞻核验"]
const names:Record<string,string>={rejected:"已拒绝",candidate:"候选",validated:"已验证",shadow:"影子",paper:"模拟准入",quarantined:"已隔离"}
const groups:Record<string,string>={A:"A · 本地",B:"B · 外部事件",C:"C · 融合"}
const average=(v:number[])=>v.reduce((x,y)=>x+y,0)/v.length
const curve=computed(()=>current.value?.sequence?.trials.find(v=>v.kind===current.value?.sequence?.kind)?.epochs)
const lifecycle=["candidate","validated","shadow","paper","rejected","quarantined"]
const warnings=computed(()=>{
 const s=state.value
 if(!s)return error.value?[error.value]:[]
 return [...s.efficiency.warnings,...(s.warning?[s.warning]:[]),...(s.attempts>=s.budget?["研究预算已用完，后续尝试仅供探索"]:s.attempts>=s.budget*0.8?["研究预算已使用八成以上"]:[])]
})
const filtered=computed(()=>state.value?.history.filter(v=>!statusFilter.value||v.state===statusFilter.value)||[])
function refresh(){reload();readiness.value?.refresh();runtime.value?.refresh();quality.value?.refresh()}
</script>
<template>
<section class="card models-v5" aria-label="模型运行概况">
  <div class="top model-heading">
    <h1>{{evaluation?'实验评估':'模型研发中心'}}</h1>
    <div class="row">
      <label v-if="completed.length">实验版本 <select aria-label="选择实验" :value="report?.run_id||''" @change="$emit('open',($event.target as HTMLSelectElement).value)">
        <option value="" disabled>选择版本</option><option v-for="j in completed" :key="j.id" :value="j.run_id!">{{numberOf(j.id)}}</option>
      </select></label>
      <a class="link" href="#/jobs?tab=create">创建实验</a>
      <button class="link" @click="refresh">刷新状态</button>
    </div>
  </div>
  <p v-if="error" class="alert" role="alert">{{error}}</p>
  <TrainingReadiness v-if="!evaluation" ref="readiness" :api="api"/>
  <ModelTrainingLive v-if="!evaluation" ref="runtime" :api="api" :efficiency="state?.efficiency" :warnings="warnings"/>
  <template v-if="state">
    <div v-if="report" class="model-line">
      <span :title="report.run_id" tabindex="0">实验 {{numberOf(report.run_id)}}</span>
      <b :data-emphasis="!selected?'unknown':['rejected','quarantined'].includes(selected.state)?'critical':selected.state==='candidate'?'info':'healthy'">当前准入 · {{selected===undefined?'待核验':selected?(names[selected.state]||selected.state):'无准入资格'}}</b>
      <span>{{decisionText(selected?.reason||report.gate.reason)}}</span>
    </div>
    <details class="model-more">
      <summary>版本与准入详情　近 30 日登记模型通过率 <b :data-emphasis="!state.efficiency.registered?'unknown':state.efficiency.passed?'info':'critical'">{{state.efficiency.registered?pct(state.efficiency.passed/state.efficiency.registered):'待核验'}}</b> · 研究尝试 <b :data-emphasis="state.attempts>=state.budget?'critical':state.attempts>=state.budget*0.8?'caution':'info'">{{state.attempts}} / {{state.budget}}</b></summary>
      <p>近 30 日自动提交 {{state.efficiency.windows.find(w=>w.days===30)?.automatic??'—'}} 个任务 · 已验证、影子或模拟准入 {{state.efficiency.passed}} / 已登记 {{state.efficiency.registered}}</p>
      <div class="life-line">
      <button v-for="s in lifecycle" :key="s" class="link" @click="tab='版本演进';statusFilter=s">{{names[s]}} {{state.counts[s]||0}}</button>
      <span>{{state.today}} {{marketInfo.time}} · 全局前瞻证券 {{state.warning?'—':state.verified_symbols}}</span>
    </div>
      <p v-if="report" class="model-source">
      <span>历史评估 · {{names[report.gate.status]||report.gate.status}}</span>
      <span>{{selected===undefined?'登记待核验':selected?'已登记 · 版本 '+selected.version:'未登记 · 历史只读'}}</span>
      <span :title="report.snapshot.snapshot" tabindex="0">快照 {{numberOf(report.snapshot.snapshot,report.snapshot.created)}}</span>
      <span class="origin" tabindex="0" :title="report.snapshot.source">{{report.snapshot.source}}</span>
      <span>{{report.snapshot.start}} 至 {{report.snapshot.end}}</span>
      <span>{{report.validation?.operational_costs_included?'已计入运营成本':'运营成本未计入或待核实'}}</span>
      <span>{{term(report.protocol.learning?.version||'早期版本')}}</span>
    </p>
      <small v-if="state.monitor?.regime">自动计划监测 {{numberOf(state.efficiency.monitored_run)}} · {{state.monitor.regime}} · 特征偏移 <b :data-emphasis="state.monitor.drift==null?'unknown':state.monitor.drift>=state.efficiency.drift_limit?'caution':'info'">{{decimal(state.monitor.drift)}} / {{state.efficiency.drift_limit}}</b></small>
    </details>
  </template>
  <p v-else-if="!error" role="status">正在核对训练登记与前瞻证据…</p>
</section>
<ModelQuality ref="quality" :api="api" :report="report" :tab="tab" :history="state?.history||[]" :cohorts="state?.cohorts||[]" :warning="state?.warning||error||(!state?'核验中':'')">
  <div class="model-tabs" aria-label="模型工作区"><button v-for="item in tabs" :key="item" class="plain" :aria-pressed="tab===item" @click="tab=item;statusFilter=''">{{item}}</button></div>
</ModelQuality>
<template v-if="state">
  <template v-if="tab==='混合分析'">
    <section class="card">
      <h2>本地模型与外部事件对照</h2>
      <p>{{state.provider.model||'外部分析'}} · {{state.provider.reason}} · 本月调用 {{state.provider.calls}} 次 · 今日 {{decimal(state.provider.day_usd,6)}} / {{state.provider.day_limit_usd}} 美元 · 本月 {{decimal(state.provider.month_usd,6)}} / {{state.provider.month_limit_usd}} 美元 · 待对账预留 {{decimal(state.provider.held_usd,6)}} 美元</p>
      <p>{{state.comparison.reason}} · 可配对 {{state.comparison.samples}} 条 · 正式决策保留本地模型 · 外部权重 0%</p>
      <p v-if="state.comparison.latest">最近影子对照 {{state.comparison.latest.day}} · 事件校准 {{state.comparison.latest.calibration_n}} 条 · 研究融合权重 {{pct(state.comparison.latest.weight)}}</p>
      <div class="scroll"><table aria-label="混合模型独立对照"><thead><tr><th>组别</th><th>方向准确率</th><th>Brier（布里尔分数）</th><th>Rank IC（秩信息系数）</th><th>ECE（期望校准误差）</th><th>缺失率</th><th>弃权率</th><th>估算收益</th><th>估算回撤</th><th>模拟成交收益</th></tr></thead>
        <tbody><tr v-for="(v,k) in state.comparison.groups" :key="k"><td>{{groups[k]}}</td><td class="af-number">{{pct(v.accuracy)}}</td><td class="af-number">{{decimal(v.brier)}}</td><td class="af-number">{{decimal(v.rank_ic)}}</td><td class="af-number">{{pct(v.ece)}}</td><td class="af-number">{{pct(v.missing_rate)}}</td><td class="af-number">{{pct(v.abstention_rate)}}</td><td class="af-number">{{pct(v.proxy_return)}}</td><td class="af-number">{{pct(v.proxy_drawdown)}}</td><td class="af-number">{{pct(v.paper_return)}}</td></tr></tbody>
      </table></div>
      <p>外部增量费用 {{decimal(state.comparison.incremental_cost_usd,6)}} 美元 · 扣除调用费后的研究增量 {{pct(state.comparison.proxy_net_after_api)}} · 独立模拟成交增量 {{pct(state.comparison.incremental_return)}}。估算仅用于研究。</p>
      <template v-if="state.comparison.ledger_days">
        <p>影子账本已对账 {{state.comparison.ledger_days}} 个交易日，截止 {{state.comparison.ledger_day}}。</p>
        <div class="scroll"><table aria-label="独立影子账本"><thead><tr><th>组别</th><th>成交</th><th>滑点及手续费 {{marketInfo.currency}}</th><th>最大回撤</th><th>平均敞口</th></tr></thead><tbody>
          <tr v-for="(v,k) in state.comparison.groups" :key="k"><td>{{groups[k]}}</td><td>{{v.trades}}</td><td class="af-number">{{decimal(v.transaction_cost,2)}}</td><td class="af-number">{{pct(v.max_drawdown)}}</td><td class="af-number">{{pct(v.mean_exposure)}}</td></tr>
        </tbody></table></div>
      </template>
      <p v-else>尚无完整的影子账本记录。三组均取得授权、完成校准且在开盘前冻结后，按同一成本和风险约束分别模拟。</p>
      <a class="link" href="#/runtime?tab=ai">AI 服务管理 · 授权与预算</a>
      <div class="scroll" v-if="state.provider.events.length"><table aria-label="外部事件分析"><thead><tr><th>证券</th><th>分析时间</th><th>状态</th><th>事件</th><th>基本面变化</th><th>方向</th><th>证据数</th><th>费用 美元</th></tr></thead>
        <tbody><tr v-for="e in state.provider.events" :key="e.analysis_id"><td>{{e.instrument_id}}</td><td>{{e.analysis_time?when(e.analysis_time):'—'}}</td><td>{{term(e.state)}}</td><td>{{term(e.event_type)}}</td><td class="af-number">{{decimal(e.fundamental_change)}}</td><td>{{term(e.expected_direction)}}</td><td>{{e.evidence_count??'—'}}</td><td class="af-number">{{decimal(e.cost_usd,6)}}</td></tr></tbody></table></div>
      <p v-else>没有已授权且可核验的事件结论。</p>
    </section>
  </template>
  <section v-else-if="tab==='版本演进'" class="card">
    <h2>候选、拒绝与回退</h2>
    <div class="life-line">
     <template v-for="(label,k) in {'incremental-screen':'增量筛选','holdout':'独立终检'}" :key="k">
       <span v-if="state.efficiency.reviews[k]">近 30 日{{label}}通过率 {{pct(state.efficiency.reviews[k].passed/(state.efficiency.reviews[k].passed+state.efficiency.reviews[k].blocked))}} · 通过 {{state.efficiency.reviews[k].passed}} · 拒绝 {{state.efficiency.reviews[k].blocked}} <span v-if="state.efficiency.reviews[k].last_pass">· 最近通过 {{when(state.efficiency.reviews[k].last_pass!)}}</span></span>
       <span v-else>近 30 日{{label}} · 暂无审计记录</span>
     </template>
    </div>
    <div class="life-line"><span v-for="w in state.efficiency.windows" :key="w.days">近 {{w.days}} 日 · 自动训练 {{w.automatic}} 次 · 完成 {{w.done}} · 失败 {{w.failed}}</span><span>近 30 日平均研发耗时 {{duration(state.efficiency.mean_seconds)}}</span></div>
    <label>版本状态 <select v-model="statusFilter"><option value="">全部状态</option><option v-for="s in lifecycle" :key="s" :value="s">{{names[s]}}</option></select></label>
    <p v-if="state.recovery">{{state.recovery.day}} · {{numberOf(state.recovery.source)}} → {{state.recovery.target?numberOf(state.recovery.target):'暂停模拟'}} · {{state.recovery.reason}}</p>
    <p v-if="state.hypothesis">{{state.hypothesis.idea}} · {{state.hypothesis.criteria}}</p>
    <p v-if="state.hypothesis?.reasons?.length">研究原因 · {{state.hypothesis.reasons.join('、')}}</p>
    <div class="life-line" v-if="state.hypothesis?.causes"><span v-for="(count,cause) in state.hypothesis.causes" :key="cause">{{cause}} {{count}} 次</span></div>
    <div v-if="filtered.length" class="scroll"><table aria-label="模型演进记录"><thead><tr><th>实验版本</th><th>完成时间</th><th>上轮实验</th><th>状态</th><th>审查版本</th><th>决定依据</th><th>改进假设</th></tr></thead><tbody>
      <tr v-for="row in filtered" :key="row.run_id"><td><button class="link" :title="row.run_id" @click="$emit('open',row.run_id)">{{numberOf(row.run_id)}}</button></td><td>{{when(row.updated_at)}}</td><td>{{numberOf(row.previous_run)}}</td><td>{{names[row.state]||row.state}}</td><td>{{row.version}}</td><td :title="row.reason">{{decisionText(row.reason)}}</td><td>{{row.hypothesis?.idea||'—'}}</td></tr>
    </tbody></table></div><p v-else>暂无已复核版本。</p>
    <p v-if="report?.validation">留出回放 · 全量 {{pct(report.validation.evolution.full)}} · 增量 {{pct(report.validation.evolution.incremental)}} · 差额 {{pct(report.validation.evolution.difference,true)}} · {{report.competition?.incremental_eligible?'增量候选可继续验证':'未通过增量筛选'}}</p>
    <p v-for="reason in report?.competition?.blockers" :key="reason">{{reason}}</p>
    <a class="link" href="#/admission">查看独立准入与回退控制</a>
  </section>
  <template v-else-if="tab==='模型对比'||tab==='前瞻核验'"></template>
  <section v-else-if="!report?.protocol.learning?.network" class="card">
    <p v-if="!completed.length">当前{{marketInfo.label}}工作区尚无完成的训练实验。<a href="#/samples" class="link">检查样本与标签</a> · <a href="#/jobs" class="link">查看训练任务</a></p>
    <p v-else>当前没有选中八周期实验。<a href="#/jobs" class="link">选择 V5 时序候选并提交训练</a></p>
  </section>
  <template v-else-if="tab==='质量核验'">
    <section class="card">
    <div class="top"><h2>封存历史回测 · 全期固定口径</h2><a class="link" href="#/forecast">逐股预测与归因</a></div>
      <div class="metric-line" aria-label="同成本历史回测">
        <span>融合净收益 <b>{{pct(report.backtest.strategies.ensemble.metrics.net_return,true)}}</b></span>
        <span>等权基准 <b>{{pct(report.backtest.strategies.equal.metrics.net_return,true)}}</b></span>
        <span>最大回撤 <b>{{pct(report.backtest.strategies.ensemble.metrics.max_drawdown)}}</b></span>
        <span>历史成交 <b>{{report.backtest.strategies.ensemble.metrics.trades}} 笔</b></span>
      </div>
    </section>
  </template>
  <section class="card" v-else-if="current?.sequence && current.mixture">
    <div class="top"><h2>时序候选与融合权重</h2><label>模型折次 <select v-model="fold"><option v-for="m in report.models" :key="m.model" :value="m.model">{{term(m.model)}}</option></select></label></div>
    <p>{{term(current.sequence.kind)}} · 输入 {{report.protocol.learning.window}} 日 × {{report.protocol.names?.length}} 项 · 训练 {{current.samples?.train}} 条 · 神经网络合计 {{current.parameters}} 参数 · 训练 {{decimal(current.fit_seconds,2)}} 秒 · {{current.resources?.gpu||term(current.resources?.device)}} · 峰值显存 {{current.resources?.peak_gpu_mb??'—'}} MiB</p>
    <p>当前资源上限 {{ops?.cpu_limit??ops?.cpu_count??'—'}} 核 · {{ops?.max_memory_mb??'—'}} MiB · {{ops?.gpu_name||'GPU 未采样'}} · 整卡利用率 {{pct(ops?.gpu_utilization)}} · <a class="link" href="#/resources">资源监测</a></p>
    <div class="scroll"><table aria-label="时序架构筛选"><thead><tr><th>候选</th><th>参数量</th><th>验证损失</th><th>最佳轮次</th><th>恢复轮数</th><th>结果</th></tr></thead>
      <tbody><tr v-for="t in current.sequence.trials" :key="t.kind"><td>{{term(t.kind)}}</td><td>{{t.parameters}}</td><td class="af-number">{{decimal(t.loss,6)}}</td><td>{{t.best_epoch}}</td><td>{{t.resumed_epochs}}</td><td>{{t.kind===current.sequence.kind?'选中':'未选中'}}</td></tr></tbody>
    </table></div>
    <HistoricalPlot v-if="curve" :days="curve.map((_,i)=>'第 '+(i+1)+' 轮')" :series="{'训练损失':curve.map(v=>average(v.training)),'验证损失':curve.map(v=>average(v.validation))}" label="时序候选训练损失" :precision="5"/>
    <p>20 日融合 · 定权 {{current.mixture.weight_samples}} 条 · 隔离 20 日后校准 {{current.mixture.calibration_samples}} 条。状态样本少于 {{report.protocol.learning.min_regime_days}} 日时沿用全局权重。</p>
    <p v-if="current.mixture.penalty">交易机会分 = 预期净收益 − {{current.mixture.penalty.risk}} × 20 日波动 − {{current.mixture.penalty.dispersion}} × 模型收益标准差。定权期 Rank IC（秩信息系数） {{decimal(current.mixture.penalty.rank_ic)}}。20 日 GARCH（广义自回归条件异方差）波动基准滚动样本外 MAE（平均绝对误差） {{pct(report.competition?.horizons['20']?.garch_mae)}}。</p>
    <div class="scroll"><table aria-label="市场分组权重"><thead><tr><th>市场状态</th><th>定权日数</th><th v-for="k in current.mixture.experts" :key="k">{{term(k==='sequence'?current.sequence.kind:k)}}</th></tr></thead>
      <tbody><tr v-for="(m,i) in current.mixture.regions" :key="i"><td>{{['下跌','上涨','高波动'][i]}}</td><td>{{m.days}}</td><td v-for="(w,j) in m.weights" :key="j">{{pct(w)}}</td></tr></tbody>
    </table></div>
  </section>
</template>
</template>
<style scoped>
.life-line{display:flex;align-items:center;gap:6px 20px;flex-wrap:wrap;font-size:13px;color:var(--muted);margin:14px 0}
.model-heading h1{margin:0;font-size:22px}
.model-line{display:flex;align-items:center;gap:4px 16px;flex-wrap:wrap}
.model-more summary{cursor:pointer}
.model-source{font-size:13px;overflow-wrap:anywhere}
.model-tabs{display:flex;gap:4px;margin:10px 0;flex-wrap:wrap}
.terminal .model-tabs button.plain{border:0;background:transparent;box-shadow:none;color:var(--sub);padding:8px 16px}
.terminal .model-tabs button[aria-pressed=true],.terminal .model-tabs button:hover{background:var(--primary);color:white}
@media(max-width:580px){
  .model-tabs{display:grid;grid-template-columns:1fr 1fr}
  .model-line{gap:6px 12px}
}
</style>
