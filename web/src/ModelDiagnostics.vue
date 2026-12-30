<script setup lang="ts">
import {ref,watch} from "vue"
import {type Api,type Report,pct,decimal} from "./research"
import HistoricalPlot from "./HistoricalPlot.vue"
export type Detail={
  count:number;dates:number;start:string;end:string;reason?:string;accuracy:number;mae:number
  auc:number|null;roc:number[];confusion:number[][];valid_count:number;valid_accuracy:number|null
  raw_brier:number;up_brier:number;confidence_gap:number;coverage:number;bias:number
  ic:number|null;rank_ic:number|null;drift:{ks?:number;psi?:number;wasserstein?:number}
  rolling:{days:string[];series:Record<string,number[]>}
  calibration:{bin:number;count:number;probability:number;observed:number}[]
  reasons:Record<string,number>;failures:Record<string,number>
  risk:Record<string,{frequency:number;probability:number;brier:number;auc:number|null}>
}
const props=defineProps<{api:Api;report:Report;symbol?:string;period?:number;variant?:string;observed?:Detail}>()
const trend=ref("排序能力")
const horizon=ref(props.period||20)
const scope=ref(props.variant==='forward'?'forward':props.variant==='incremental'?'incremental':'historical')
const view=ref<Detail>(),error=ref("")
const types:Record<string,string>={extreme:"期内低点亏损 ≥ 10%",stop:"先触止损",illiquid:"成交金额低于前 20 日均值的 30%"}
const periods=props.report.protocol.learning?.periods
let generation=0
async function fetchDetails(){
  const n=++generation
  if(props.observed){view.value=props.observed;return}
  view.value=undefined
  error.value=""
  const params=new URLSearchParams({horizon:String(horizon.value),scope:scope.value})
  if(props.symbol)params.set("symbol",props.symbol)
  try{
    const response=await props.api<Detail>("models/"+props.report.run_id+"/diagnostics?"+params)
    if(generation===n)view.value=response
  }catch(e){if(generation===n)error.value=e instanceof Error?e.message:"诊断不可用"}
}
watch([horizon,scope,()=>props.observed],fetchDetails,{immediate:true})
</script>
<template>
  <section class="card model-diagnostics" aria-label="样本外诊断">
    <div class="top">
      <h2>{{symbol||'预测质量'}} · 到期核验</h2>
      <div class="row" v-if="!observed">
        <label>验证范围 <select v-model="scope">
          <option value="historical">滚动样本外</option><option value="paper-replay">留出回放</option>
          <option value="incremental">增量候选回放</option><option value="forward">准入后真实前瞻</option>
        </select></label>
        <label v-if="!period">预测周期 <select v-model="horizon"><option v-for="h in periods" :key="h" :value="h">{{h}} 日</option></select></label>
      </div>
    </div>
    <p v-if="error" role="alert" class="alert">{{error}}</p>
    <p v-else-if="!view" role="status">核对预测编号、到期日与封存记录…</p>
    <p v-else-if="!view.count">{{view.reason}}。{{scope==='forward'?'只计入通过准入、按时登记且到期日收据有效的虚拟账户预测。':'只统计在所选区间内到期的预测。'}}</p>
    <template v-else>
      <p>{{view.start}} 至 {{view.end}} · {{view.dates}} 个决策日 · 到期 {{view.count}} 条，可用 {{view.valid_count}} 条</p>
      <div class="metric-line">
        <span>三分类准确率（含弃权）<b>{{pct(view.accuracy)}}</b></span>
        <span>可用三分类准确率 <b>{{pct(view.valid_accuracy)}}</b></span>
        <span>平均绝对误差 <b>{{pct(view.mae)}}</b></span>
        <span>预测偏差 <b>{{pct(view.bias,true)}}</b></span>
        <span>区间覆盖率 <b>{{pct(view.coverage)}}</b></span>
      </div>
      <template v-if="symbol">
        <HistoricalPlot :days="view.rolling.days" :series="{'预测收益':view.rolling.series.predicted,'实际收益':view.rolling.series.actual,'实际减预测':view.rolling.series.error}" label="预测与到期实际收益" :precision="4"/>
      </template>
      <template v-else>
        <p>收益 IC（信息系数） {{decimal(view.ic)}} · Rank IC（秩信息系数） {{decimal(view.rank_ic)}} · 最近 {{view.rolling.days.length}} 个决策日，按 20 日滚动均值展示</p>
        <select v-model="trend" aria-label="趋势指标"><option>排序能力</option><option>三分类准确率</option><option>上涨 Brier</option><option>收益 MAE</option></select>
        <HistoricalPlot :days="view.rolling.days" :series="trend==='排序能力'?{'收益 IC（信息系数）':view.rolling.series.ic,'Rank IC（秩信息系数）':view.rolling.series.rank_ic}:{[trend]:view.rolling.series[trend==='上涨 Brier'?'brier':trend==='收益 MAE'?'mae':'accuracy']}" label="多周期预测质量趋势" :precision="4"/>
      </template>
      <details><summary>校准曲线、ROC（受试者工作特征曲线）与混淆矩阵 · 上涨 AUC（曲线下面积） {{decimal(view.auc)}}</summary>
        <p>上涨 Brier（布里尔分数）校准前 {{decimal(view.raw_brier)}}，校准后 {{decimal(view.up_brier)}} · ECE（期望校准误差） {{pct(view.confidence_gap)}}</p>
        <p>横轴按预测上涨概率分箱，仅显示有观测的分箱。</p>
        <HistoricalPlot :days="view.calibration.map(v=>v.bin*10+'–'+(v.bin+1)*10+'% · '+v.count+' 条')" :series="{'预测概率':view.calibration.map(v=>v.probability),'实际频率':view.calibration.map(v=>v.observed)}" label="概率校准曲线" :precision="3"/>
        <template v-if="view.roc.length">
          <p>ROC（受试者工作特征曲线）横轴为假阳性率，纵轴为真阳性率。</p>
          <HistoricalPlot :days="view.roc.map((_,i)=>i*2+'%')" :series="{'真阳性率':view.roc,'随机基准':view.roc.map((_,i)=>i/50)}" label="上涨 ROC（受试者工作特征曲线）" :precision="3"/>
        </template>
        <p v-else>缺少正样本或负样本，无法计算 ROC（受试者工作特征曲线）。</p>
        <div class="scroll"><table aria-label="到期混淆矩阵"><thead><tr><th>实际方向</th><th>预测下跌</th><th>预测震荡</th><th>预测上涨</th></tr></thead>
          <tbody><tr v-for="(row,i) in view.confusion" :key="i"><td>{{['下跌','震荡','上涨'][i]}}</td><td v-for="(n,j) in row" :key="j">{{n}}</td></tr></tbody>
        </table></div>
      </details>
      <details><summary>弃权原因、错误分类与风险校验</summary>
        <p>状态分布　<span v-for="(n,k) in view.reasons" :key="k">{{k}} {{n}}　</span></p>
        <p>到期复核　<span v-for="(n,k) in view.failures" :key="k">{{k}} {{n}}　</span></p>
        <p>每条记录优先标记尾部风险、流动性收缩、区间失覆盖及方向偏差中首个符合项。分类用于排查，不能单独证明原因。</p>
        <p v-if="view.drift.psi!=null">上涨概率分布 · 首尾各 60 个决策日 · PSI（群体稳定性指数） {{decimal(view.drift.psi)}} · KS（最大分布差） {{decimal(view.drift.ks)}} · Wasserstein（瓦瑟斯坦距离） {{decimal(view.drift.wasserstein)}}</p>
        <div class="scroll"><table aria-label="风险概率验证"><thead><tr><th>风险事件</th><th>平均预测概率</th><th>发生频率</th><th>Brier（布里尔分数）</th><th>AUC（曲线下面积）</th></tr></thead>
          <tbody><tr v-for="(r,k) in view.risk" :key="k"><td>{{types[k]}}</td><td class="af-number">{{pct(r.probability)}}</td><td class="af-number">{{pct(r.frequency)}}</td><td class="af-number">{{decimal(r.brier)}}</td><td class="af-number">{{decimal(r.auc)}}</td></tr></tbody>
        </table></div>
      </details>
    </template>
  </section>
</template>
