<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { type Api, pct, decimal, when } from "./research";
import HistoricalPlot from "./HistoricalPlot.vue";
import {onKpi} from './workspaceActivity'

type Metric = {
  accuracy: number; balanced_accuracy: number; majority: number; predicted_up_share: number;
  auc: number; brier: number; ece: number; rank_ic: number; count: number; direction_ok: boolean;
  calibration: { probability: number; observed: number; count: number }[];
};
type ClassResult = { accuracy: number; macro_recall: number; recall: number[]; predicted: number[] };
type Method = { direction?: Metric; spaced?: Metric; net_return: number | null; max_drawdown: number | null;
  frozen: boolean; blocked: string; trades: number };
type Period = {
  start: string; end: string; sessions: number; min_pool: number; max_pool: number;
  symbols: number; predicted: number; mature: number; pending: number; missing: number;
  methods: Record<string, Method>; classes: {decision: ClassResult; balanced: ClassResult};
};
type Report = {
  sha256: string; checked: string; unique_symbols: number; seconds: number; peak_allocated_mib: number;
  phases: { backtest: Period; paper: Period };
  protocol: { device: string; spec: { seeds: number[]; horizon: number; band_bp: number } };
  folds: {first: string; last: string; n: number; trained_until: string; calibrated_until: string;
    disagreement: number; metrics: Metric}[];
  blocked: string[];
};
type Stock = {
  symbol:string; up:number; flat:number; down:number; mean_positive:number; mean_return:number;
  decision:number; balanced:number; observed:number|null;
};
type Batch = { day:string; fold:number; sha256:string; rows:Stock[] };
const props = defineProps<{api:Api}>();
const study = ref<Report>();
const phase = ref<"backtest"|"paper">("backtest");
const period = computed(()=>study.value?.phases[phase.value]);
const methodNames = computed(()=>[
  {key:"mean",name:"三种子平均"}, {key:"linear",name:"线性基准"},
  ...(study.value?.protocol.spec.seeds ?? []).map(s=>({key:"seed_"+s,name:"种子 "+s})),
  {key:"equal",name:"等权组合"},
]);
const repeated = ref(false);
const foldChart = computed(()=>({
  "平衡准确率 %": study.value?.folds.map(f=>f.metrics.balanced_accuracy*100) ?? [],
  "种子方向分歧 %": study.value?.folds.map(f=>f.disagreement*100) ?? [],
}));
const names = ["下跌","震荡","上涨"];
const lookup = ref(false), day=ref(""), query=ref(""), error=ref(""), lookupError=ref("");
const batch = ref<Batch>();
const stocks = computed(()=>batch.value?.rows.filter(s=>s.symbol.includes(query.value.toUpperCase())) ?? []);
let seq=0;
let studyRequest=0
async function refreshStudy(){
  const request=++studyRequest
  try {
    const result=await props.api<Report & {available:boolean}>("research/stability");
    if(request!==studyRequest)return
    error.value=""
    if(!result.available)study.value=undefined
    else if(study.value?.sha256!==result.sha256)study.value=result
  } catch(e) {
    if(request===studyRequest)error.value=e instanceof Error? e.message:"研究证据读取失败";
  }
}
onMounted(refreshStudy)
onKpi(['training','model_quality'],refreshStudy)
watch(phase,()=>{day.value="";query.value=""});
watch([lookup,day,period],async()=>{
  const id=++seq;
  batch.value=undefined;
  lookupError.value="";
  if(!lookup.value||!period.value)return;
  try {
    const result=await props.api<Batch>("research/stability/predictions?day="+(day.value||period.value.end));
    if(result.sha256!==study.value?.sha256)throw new Error("研究版本已更新，请刷新页面");
    if(id===seq)batch.value=result;
  }catch(e){
    if(id===seq)lookupError.value=e instanceof Error?e.message:"预测复核失败";
  }
});
</script>
<template>
  <p v-if="error" role="alert" class="alert">{{error}}</p>
  <section class="card" v-if="study && period" aria-label="动态股票池稳定性">
    <div class="top">
      <h2>动态股票池 · GPU 稳定性研究</h2>
      <span class="badge">仅研究 · 禁止晋级</span>
    </div>
    <p>独立于上方固定池实验。按每个决策日的成分向前滚动，三组随机种子等权合并。累计 {{study.unique_symbols}} 只证券 · {{study.protocol.device}} · 峰值分配 {{study.peak_allocated_mib}} MiB · {{decimal(study.seconds,2)}} 秒</p>
    <div class="row">
      <label>对照区间 <select v-model="phase"><option value="backtest">滚动样本外</option><option value="paper">末段历史模拟</option></select></label>
      <label><input type="checkbox" v-model="repeated"/> 方向指标仅取每 20 日一组</label>
    </div>
    <p>{{period.start}} 至 {{period.end}} · {{period.sessions}} 个交易日 · 每日 {{period.min_pool}} 至 {{period.max_pool}} 只 · {{period.predicted}} 条预测 · 区间内已到期 {{period.mature}} 条 · 跨界 {{period.pending}} 条 · 缺行情 {{period.missing}} 条</p>
    <p class="alert" v-if="period.methods.equal.blocked">等权账本中断，不能确认全期超额。{{period.methods.equal.blocked}}</p>
    <div class="scroll">
      <table aria-label="动态池多种子对照">
        <thead><tr><th>模型</th><th>方向样本</th><th>看涨占比</th><th>准确率</th><th>多数类</th><th>平衡准确率</th><th>AUC</th><th>Brier</th><th>校准误差</th><th>Rank IC</th><th>全期收益</th><th>最大回撤</th><th>成交</th><th>账本</th></tr></thead>
        <tbody><template v-for="item in methodNames" :key="item.key">
          <template v-for="book in [period.methods[item.key]]">
            <tr v-for="m in [repeated ? book.spaced : book.direction]">
              <td>{{item.name}}</td><td>{{m?.count ?? "—"}}</td><td class="af-number">{{pct(m?.predicted_up_share)}}</td>
              <td class="af-number">{{pct(m?.accuracy)}}</td><td class="af-number">{{pct(m?.majority)}}</td><td class="af-number">{{pct(m?.balanced_accuracy)}}</td>
              <td class="af-number">{{decimal(m?.auc)}}</td><td class="af-number">{{decimal(m?.brier)}}</td><td class="af-number">{{pct(m?.ece)}}</td><td class="af-number">{{decimal(m?.rank_ic)}}</td>
              <td class="af-number">{{pct(book.net_return,true)}}</td><td class="af-number">{{pct(book.max_drawdown)}}</td><td>{{book.trades}}</td>
              <td>{{book.blocked?"中断":book.frozen?"风险冻结":"已对账"}}</td>
            </tr>
          </template>
        </template></tbody>
      </table>
    </div>
    <h3>三分类诊断</h3>
    <p>震荡带为正负 {{study.protocol.spec.band_bp}} 基点。频率校正仅用于识别少数类别，不修改模型概率、交易排序和准入规则。下表使用全部到期记录。</p>
    <div class="scroll">
      <table aria-label="动态池类别召回率">
        <thead><tr><th>判别方式</th><th>下跌召回率</th><th>震荡召回率</th><th>上涨召回率</th><th>平均召回率</th><th>准确率</th><th>判为震荡</th></tr></thead>
        <tbody><tr v-for="(m,k) in period.classes" :key="k"><td>{{k==="balanced"?"按训练频率校正":"最高概率"}}</td>
          <td v-for="(v,i) in m.recall" :key="i">{{pct(v)}}</td><td class="af-number">{{pct(m.macro_recall)}}</td><td class="af-number">{{pct(m.accuracy)}}</td><td>{{m.predicted[1]}}</td></tr></tbody>
      </table>
    </div>
    <details>
      <summary>查看四折训练边界与种子分歧</summary>
      <HistoricalPlot :days="study.folds.map(f=>f.first)" :series="foldChart" label="各折平衡准确率与方向分歧"/>
      <div class="scroll">
        <table aria-label="动态池时间边界">
          <thead><tr><th>折次</th><th>训练样本</th><th>训练标签截止</th><th>校准标签截止</th><th>测试开始</th><th>测试结束</th><th>方向分歧</th><th>平衡准确率</th></tr></thead>
          <tbody><tr v-for="(f,i) in study.folds" :key="f.first">
            <td>{{i+1}}</td><td>{{f.n}}</td><td>{{f.trained_until}}</td><td>{{f.calibrated_until}}</td><td>{{f.first}}</td><td>{{f.last}}</td><td class="af-number">{{pct(f.disagreement)}}</td><td class="af-number">{{pct(f.metrics.balanced_accuracy)}}</td>
          </tr></tbody>
        </table>
      </div>
    </details>
    <button class="link" :aria-expanded="lookup" @click="lookup=!lookup">{{lookup?"收起逐股复核":"动态池逐股复核"}}</button>
    <div v-if="lookup">
      <div class="row">
        <label>决策日 <input type="date" v-model="day" :min="period.start" :max="period.end"/></label>
        <button class="link" @click="day=''">区间末日</button>
        <input type="search" size="12" aria-label="动态池代码筛选" v-model.trim="query" placeholder="股票代码"/>
      </div>
      <p v-if="lookupError" role="alert">{{lookupError}}</p>
      <p v-else-if="!batch">正在核对逐股预测文件…</p>
      <template v-else>
        <p>{{batch.day}} · 第 {{batch.fold}} 折 · {{stocks.length}} 条。正收益概率包含震荡带内的小幅上涨。跨折到期或行情不完整的实际收益显示为未核验。</p>
        <div class="scroll stock-list">
          <table aria-label="动态池逐股预测"><thead><tr><th>代码</th><th>20 日预期收益</th><th>正收益概率</th><th>上涨</th><th>震荡</th><th>下跌</th><th>最高概率</th><th>频率校正</th><th>本折真实收益</th></tr></thead>
          <tbody><tr v-for="s in stocks" :key="s.symbol">
            <td>{{s.symbol}}</td><td class="af-number">{{pct(s.mean_return,true)}}</td><td class="af-number">{{pct(s.mean_positive)}}</td>
            <td class="af-number">{{pct(s.up)}}</td><td class="af-number">{{pct(s.flat)}}</td><td class="af-number">{{pct(s.down)}}</td>
            <td>{{names[s.decision]}}</td><td>{{names[s.balanced]}}</td>
            <td>{{s.observed==null?"未核验":pct(s.observed,true)}}</td>
          </tr></tbody></table>
        </div>
      </template>
    </div>
    <p>{{study.blocked.join(" · ")}}</p>
    <small>独立进程复核 {{when(study.checked)}} · 证据 {{study.sha256.slice(0,16)}}</small>
  </section>
</template>
<style scoped>
.stock-list {max-height: 420px;overflow:auto}
summary {cursor:pointer}
details {margin-block: 1rem}
</style>
