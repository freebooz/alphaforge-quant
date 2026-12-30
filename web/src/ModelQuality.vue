<script setup lang="ts">
import {computed, onBeforeUnmount,ref,shallowRef,watch} from "vue"
import { type Api, type Report, decimal, pct, pp, tone, when } from "./research"
import {type Cohort} from "./modelMetrics"
import {onKpi} from "./workspaceActivity"
import { useNumber } from "./display"
import ModelDiagnostics, {type Detail} from "./ModelDiagnostics.vue"
type Row=Detail & {
  horizon:number;scope:string;sufficient:boolean;warnings:string[];review_version?:number
  direction_accuracy:number;always_up:number;prior_brier:number|null;mean_mae:number|null;skill:number|null;error_gain:number|null
  rank_days:number;rank_std:number|null;icir:number|null;positive_rank:number|null;flat_days:number;symbols_per_day:number;ece_raw:number
  width:number|null;volatility_mae:number|null;drawdown_mae:number|null;excess_mae:number|null
}
type Legacy={metrics:Record<string,number|null>;protocol:string;horizon:number;folds:{name:string;count:number;share:number|null;accuracy:number|null;issues:string[]}[];suggestions:string[];blockers:string[]}
type Quality=Partial<Legacy>&{run_id:string;legacy?:boolean;registration:{state:string;version:number;reason:string}|null;selected:Row|null;matrix:Row[];minimum:number;coverage_target:number;comparison?:Row;mismatch?:string;as_of:string}
const props=defineProps<{api:Api;report?:Report;tab:string;history:{run_id:string;previous_run?:string}[];cohorts:Cohort[];warning?:string}>()
const numberOf=useNumber()
const scopes:Record<string,string>={historical:"滚动样本外","paper-replay":"留出回放",incremental:"增量候选回放",shadow:"影子观察",forward:"准入后真实前瞻"}
const horizon=ref(20),scope=ref("historical"),windowDays=ref(60),regime=ref(-1),other=ref("")
const result=shallowRef<Quality>(),error=ref(""),busy=ref(false)
const rid=computed(()=>props.report?.run_id)
const plan=computed(()=>props.report?.protocol.learning)
const rows=computed(()=>props.cohorts.filter(c=>c.run_id===rid.value))
const cohort=computed(()=>rows.value.length===1?rows.value[0]:undefined)
const selected=computed(()=>result.value?.selected?.count?result.value.selected:undefined)
const paired=computed(()=>["paper-replay","incremental"].includes(scope.value))
const prospective=computed(()=>["shadow","forward"].includes(scope.value))
const comparing=computed(()=>props.tab==="模型对比")
const details=computed(()=>["质量核验","前瞻核验"].includes(props.tab))
watch(()=>props.tab,(tab,old)=>{
  if(tab==="前瞻核验")scope.value="forward"
  else if(old==="前瞻核验")scope.value="historical"
  if(tab==="模型对比"&&prospective.value)scope.value="historical"
})
watch([comparing,scope],()=>{
  const prev=props.history.find(r=>r.run_id===rid.value)?.previous_run
  other.value=paired.value?rid.value||"":prev||props.history.find(r=>r.run_id!==rid.value)?.run_id||""
})
const query=computed(()=>{
 if(!rid.value)return ""
 if(!plan.value?.network)return "model-center/quality?"+new URLSearchParams({rid:rid.value,horizon:String(props.report?.protocol.horizon||20),scope:"historical",window:"0"})
 const params=new URLSearchParams({rid:rid.value,horizon:String(horizon.value),scope:scope.value,window:String(windowDays.value),regime:String(regime.value)})
 if(comparing.value&&other.value)params.set("compare",other.value)
 return "model-center/quality?"+params
})
let request:AbortController|undefined, pending=false
async function refresh(reset=false){
  pending=false
  request?.abort()
  request=undefined
  busy.value=false
  if(reset)result.value=undefined
  error.value=""
  if(!query.value)return
  const local=new AbortController()
  request=local
  busy.value=true
  const timeout=window.setTimeout(()=>local.abort(),30000)
  try{
    const value=await props.api<Quality>(query.value,{signal:local.signal})
    if(request===local)result.value=value
  }catch(e){
    if(request===local){
      result.value=undefined
      error.value=local.signal.aborted?"质量核验超时，请重试":e instanceof Error?e.message:"质量核验不可用"
    }
  }finally{
    window.clearTimeout(timeout)
    if(request===local){
      busy.value=false
      if(pending&&!document.hidden)void refresh()
    }
  }
}
watch(query,()=>refresh(true),{immediate:true})
onKpi(["model_quality"],()=>{
 if(busy.value){pending=true;return}
 return refresh()
})
onBeforeUnmount(()=>{request?.abort();request=undefined})
const registration=computed(()=>result.value&&result.value.run_id===rid.value?{rid:rid.value,record:result.value.registration}:undefined)
defineExpose({refresh,registration})
const legacyCards=computed(()=>{
 const m=result.value?.metrics
 if(!m)return []
 return [
  ["成熟样本",m.count?.toLocaleString()??"—"],["方向准确率",pct(m.hit_rate)],["多数类基线",pct(m.majority_accuracy)],
  ["预测上涨",pct(m.predicted_up_share)],["实际上涨",pct(m.up_share)],["平衡准确率",pct(m.balanced_accuracy)],
  ["MCC",decimal(m.mcc)],["AUC",decimal(m.auc)],["Rank IC",decimal(m.rank_ic)],["Brier",decimal(m.brier)],
  ["收益 MAE",pct(m.mae)],["对数损失",decimal(m.logloss)]
 ]
})
const comparison=computed(()=>{
 const a=selected.value,b=result.value?.comparison
 if(!a||!b)return []
 return [
   ["Rank IC",a.rank_ic,b.rank_ic,null,1,false],
   ["方向准确率",a.direction_accuracy,b.direction_accuracy,a.always_up,1,true],
   ["三分类准确率",a.accuracy,b.accuracy,null,1,true],
   ["上涨 Brier",a.up_brier,b.up_brier,a.prior_brier,-1,false],
   ["收益 MAE",a.mae,b.mae,a.mean_mae,-1,true],
   ["上涨 ECE",a.confidence_gap,b.confidence_gap,null,-1,true]
 ].map(v=>{
   const [name,x,y,base,sign,percent]=v as [string,number|null,number|null,number|null,number,boolean]
   const format=percent?pct:decimal
   const change=x!=null&&y!=null?x-y:null
   return {name,x:format(x),y:format(y),base:format(base),delta:change==null?"—":percent?pp(change)+" 个百分点":decimal(change),
     improvement:change==null?null:change*sign}
 })
})
const cards=computed(()=>{
 const q=selected.value, c=cohort.value
 const noData=busy.value?"核验中":error.value?"不可用":"无到期样本"
 return [
   {label:"选股排序 · Rank IC",value:decimal(q?.rank_ic),sub:q?"有效截面 "+q.rank_days+" / "+q.dates+" 日":noData,
    title:"按决策日计算排序分数与到期收益的秩相关，再对有效截面等权平均"},
   {label:"方向准确率",value:pct(q?.direction_accuracy),sub:q?"较全涨 "+pp(q.direction_accuracy-q.always_up)+" 个百分点":noData,change:q?q.direction_accuracy-q.always_up:null,
    title:"上涨概率大于 50% 视为预测上涨，实际上涨由冻结的三分类标签定义"},
   {label:"上涨概率 · Brier",value:decimal(q?.up_brier),sub:q?"基准改善 "+pct(q.skill,true):noData,change:q?.skill,
    title:"上涨概率与实际上涨标签的均方误差，改善率以训练期上涨比例为基准"},
   {label:"收益误差 · MAE",value:pct(q?.mae),sub:q?"基准改善 "+pct(q.error_gain,true):noData,change:q?.error_gain,
    title:"预测收益与到期实际收益之差的绝对值均值，基准为训练期平均收益"},
   {label:"上涨校准 · ECE",value:pct(q?.confidence_gap),sub:q?"校准前 "+pct(q.ece_raw):noData,change:q?q.ece_raw-q.confidence_gap:null,
    title:"按概率分箱，以样本量加权计算平均预测概率与实际上涨比例的绝对距离"},
   {label:"前瞻核验 · 固定 20 日",value:props.warning||!rid.value||rows.value.length>1?"—":(c?.samples??0)+" 条",
    sub:props.warning?"前瞻统计待核验":rows.value.length>1?"按审查版本分列":c?c.mature_days+" 个到期决策日":"暂无前瞻证据",
    title:"所选实验准入后通过收据复核的累计主周期标签，独立于左侧筛选"}
 ]
})
function spark(index:number){
 const key=["rank_ic","direction","brier","mae"][index]
 const values=selected.value?.rolling.series[key]?.slice(-60)??[]
 const finite=values.filter(Number.isFinite)
 if(finite.length<2)return ""
 const low=Math.min(...finite),span=Math.max(...finite)-low
 return values.map((v,i)=>Number.isFinite(v)?
   (i&&Number.isFinite(values[i-1])?"L":"M")+(100*i/(values.length-1)).toFixed(1)+" "+(span?20-18*(v-low)/span:11).toFixed(1):"").join(" ")
}
</script>
<template>
<section class="card kpi-quality" aria-label="模型预测质量">
 <div class="top"><h2>模型质量</h2><small v-if="result">{{when(result.as_of)}} 核验 · 仅统计已到期样本</small></div>
 <div class="quality-options" v-if="plan?.network">
   <label>验证范围<select v-model="scope">
     <option v-for="(name,id) in scopes" :key="id" :value="id" :disabled="tab==='前瞻核验'?!['forward','shadow'].includes(id):comparing&&['forward','shadow'].includes(id)">{{name}}</option>
   </select></label>
   <label>预测周期<select v-model.number="horizon"><option v-for="h in plan.periods" :key="h" :value="h">{{h}} 日</option></select></label>
   <label>统计窗口<select v-model.number="windowDays"><option v-for="n in [20,60,120,250,0]" :key="n" :value="n">{{n?'近 '+n+' 个决策日':'全部决策日'}}</option></select></label>
   <label>市场状态<select v-model.number="regime"><option v-for="(name,i) in ['全部','下跌','上涨','高波动']" :key="name" :value="i-1">{{name}}</option></select></label>
   <label v-if="comparing">对照实验<select v-model="other">
    <option value="">请选择</option><option v-if="paired" :value="rid">同实验 · {{scope==='incremental'?'全量回放':'增量回放'}}</option>
    <option v-for="r in history.filter(r=>r.run_id!==rid)" :key="r.run_id" :value="r.run_id">{{numberOf(r.run_id)}}</option>
   </select></label>
 </div>
 <template v-if="result?.legacy&&tab!=='前瞻核验'">
  <p>封存历史回测 · {{result.protocol}} · {{result.horizon}} 日 · 全样本。横线表示原协议未记录该指标。</p>
  <div class="kpi-row">
   <div v-for="[label,value] in legacyCards" :key="label"><small>{{label}}</small><strong :data-emphasis="value==='—'?'unknown':label==='预测上涨'&&[0,1].includes(result.metrics?.predicted_up_share??-1)?'critical':label==='方向准确率'&&result.metrics?.majority_accuracy!=null&&(result.metrics.hit_rate??1)<=result.metrics.majority_accuracy?'caution':'info'">{{value}}</strong></div>
  </div>
  <details v-if="result.folds?.length" class="fold-review">
   <summary>分折诊断与改进建议 · {{result.folds.length}} 折
    <b v-if="result.folds.some(f=>f.issues.length)" data-emphasis="caution">{{result.folds.filter(f=>f.issues.length).length}} 折有告警</b>
   </summary>
   <div class="scroll"><table aria-label="分折诊断">
    <thead><tr><th>折次</th><th>样本数</th><th>预测上涨</th><th>准确率</th><th>方向诊断</th></tr></thead>
    <tbody><tr v-for="f in result.folds" :key="f.name">
     <td>{{f.name}}</td><td>{{f.count??'—'}}</td><td class="af-number">{{pct(f.share)}}</td><td class="af-number">{{pct(f.accuracy)}}</td>
     <td :class="{minus:f.issues.length}">{{f.issues.join('、')||(f.share==null?'方向分布未记录':'未触发方向告警')}}</td>
    </tr></tbody>
   </table></div>
   <p v-for="issue in result.blockers" :key="issue" class="minus">{{issue}}</p>
   <p v-for="idea in result.suggestions" :key="idea">建议 · {{idea}}</p>
  </details>
 </template>
 <div v-else-if="plan?.network" class="kpi-row" :aria-busy="busy">
   <div v-for="(c,i) in cards" :key="c.label" :title="c.title" tabindex="0">
     <small>{{c.label}}</small><strong :data-emphasis="c.value==='—'?'unknown':i===5?'info':!selected?.sufficient?'caution':c.change==null||c.change===0?'info':c.change>0?'healthy':'caution'">{{c.value}}</strong><small :class="tone(c.change)">{{c.sub}}</small>
     <svg v-if="spark(i)" class="kpi-spark" viewBox="0 0 100 22" preserveAspectRatio="none" role="img" :aria-label="c.label+'近 60 个决策日内的 20 日滚动趋势'">
       <path :d="spark(i)" stroke="currentColor" stroke-width="1.5" fill="none" vector-effect="non-scaling-stroke"/>
     </svg>
   </div>
 </div>
 <p v-if="error" role="alert" class="alert">{{error}} <button class="link" @click="refresh()">重新核验</button></p>
 <p v-else-if="!plan?.network">{{!rid?'请选择实验':busy?'正在核对封存结果…':tab==='前瞻核验'?'历史回测不计入影子观察或准入后前瞻。':'原协议不支持八周期、滚动窗口和分市场重新评估。'}}</p>
 <p v-else-if="busy" role="status">正在核对封存记录与到期样本…</p>
 <p v-else-if="!selected">{{result?.selected?.reason}}。{{prospective?'等待按时登记且通过复核的到期预测。':'请检查所选周期和窗口。'}}</p>
 <div v-else class="quality-meta">
   <span>{{scopes[scope]}} · {{selected.start}} 至 {{selected.end}}</span>
   <span>{{selected.count}} 条 · {{selected.dates}} 个决策日</span><span>可用预测 {{pct(selected.valid_count/selected.count)}}</span>
   <span v-if="selected.review_version!=null">审查版本 {{selected.review_version}}</span>
   <span v-if="!selected.sufficient" class="minus">样本不足 {{result?.minimum}} 条，仅作观察</span>
 </div>
 <slot/>
 <template v-if="tab==='前瞻核验'">
   <h3>准入后主周期证据 · 20 日累计</h3>
   <p>按审查版本独立统计，排除历史回放、影子观察和逾期登记记录。各周期的质量核验还要求证券具备资格、到期行情有效。</p>
   <div class="scroll" v-if="rows.length"><table aria-label="前瞻证据分组"><thead><tr><th>版本</th><th>首日</th><th>最近日</th><th>今日证券</th><th>登记条数</th><th>已核验</th><th>未核验</th><th>到期决策日</th></tr></thead>
     <tbody><tr v-for="c in rows" :key="c.version"><td>{{c.version}}</td><td>{{c.start}}</td><td>{{c.end}}</td><td>{{c.today}}</td><td>{{c.total}}</td><td>{{c.samples}}</td><td>{{c.total-c.samples}}</td><td>{{c.mature_days}}</td></tr></tbody>
   </table></div><p v-else>{{warning||'所选版本尚无准入后有效记录。'}}</p>
 </template>
 <p v-if="comparing&&result?.legacy">该协议缺少同样本配对证据，无法验证版本改善。</p>
 <template v-if="comparing&&plan?.network">
   <h3>同样本版本对比</h3>
   <p v-if="!other">请选择同协议的对照版本。只有一个实验时，可选择留出回放与增量候选配对。</p>
   <p v-if="result?.mismatch" class="alert">{{result.mismatch}}</p>
   <template v-if="result?.comparison">
    <p>{{numberOf(rid)}} · {{scopes[scope]}} 与 {{numberOf(other)}} · {{scopes[result.comparison.scope]}}，共 {{selected?.count}} 条配对记录。单项变化仅供研究。</p>
    <div class="scroll"><table aria-label="配对模型比较"><thead><tr><th>指标</th><th>所选模型</th><th>对照模型</th><th>简单基准</th><th>所选减对照</th><th>变化方向</th></tr></thead>
     <tbody><tr v-for="r in comparison" :key="r.name"><td>{{r.name}}</td><td>{{r.x}}</td><td>{{r.y}}</td><td>{{r.base}}</td><td>{{r.delta}}</td><td :class="tone(r.improvement)">{{r.improvement==null?'不可比':r.improvement>0?'改善':r.improvement<0?'退化':'持平'}}</td></tr></tbody>
    </table></div>
    <p>方向基准为全部预测上涨，Brier 基准为训练期上涨比例，收益 MAE 基准为训练期均值。</p>
   </template>
 </template>
 <template v-if="details&&result&&!result.legacy">
  <div class="quality-split" v-if="selected&&report">
   <ModelDiagnostics :report="report" :api="api" :observed="selected"/>
   <section class="quality-health" aria-label="模型健康检查">
    <h3>预测健康检查</h3>
    <p v-if="!selected.sufficient">证据不足，暂不判断退化。</p>
    <p v-else-if="!selected.warnings.length">本窗口未触发概率和排序警告。</p>
    <p class="alert" v-for="w in selected.warnings" :key="w">{{w}}</p>
    <dl>
     <dt>日均证券数</dt><dd>{{decimal(selected.symbols_per_day,1)}}</dd>
     <dt>无差异排序</dt><dd>{{selected.flat_days}} 日</dd>
     <dt>正 Rank IC 占比</dt><dd>{{pct(selected.positive_rank)}}</dd>
     <dt>Rank IC 标准差</dt><dd>{{decimal(selected.rank_std)}}</dd>
     <dt>ICIR（未年化）</dt><dd>{{decimal(selected.icir)}}</dd>
     <dt>全涨基准准确率</dt><dd>{{pct(selected.always_up)}}</dd>
     <dt>基准 Brier</dt><dd>{{decimal(selected.prior_brier)}}</dd>
     <dt>基准收益 MAE</dt><dd>{{pct(selected.mean_mae)}}</dd>
     <dt>目标区间覆盖率</dt><dd>{{pct(result.coverage_target)}}</dd>
     <dt>平均区间宽度</dt><dd>{{pct(selected.width)}}</dd>
    </dl>
    <small>方向采用上涨概率大于 50% 的二分类。三分类另含震荡。多日预测窗口可能重叠，样本条数不代表独立次数。</small>
   </section>
  </div>
  <div class="top"><h3>八周期预测质量</h3><a class="link" href="#/forecast">逐股预测与归因</a></div>
  <div class="scroll"><table aria-label="八周期验证概览"><thead><tr>
   <th>预测周期</th><th>Rank IC（秩信息系数）</th><th>方向准确率</th><th>全涨基准</th><th>三分类准确率</th><th>上涨 Brier</th><th>上涨 ECE</th><th>收益 MAE</th><th>超额 MAE</th><th>波动 MAE</th><th>回撤 MAE</th><th>区间覆盖率</th><th>有效 / 到期</th><th>决策日</th><th>样本状态</th>
  </tr></thead><tbody><tr v-for="r in result.matrix" :key="r.horizon" :class="{chosen:r.horizon===horizon}">
   <td><button class="link" :aria-pressed="r.horizon===horizon" @click="horizon=r.horizon">{{r.horizon}} 日</button></td>
   <td class="af-number">{{decimal(r.rank_ic)}}</td><td class="af-number">{{pct(r.direction_accuracy)}}</td><td class="af-number">{{pct(r.always_up)}}</td><td class="af-number">{{pct(r.accuracy)}}</td>
   <td class="af-number">{{decimal(r.up_brier)}}</td><td class="af-number">{{pct(r.confidence_gap)}}</td><td class="af-number">{{pct(r.mae)}}</td><td class="af-number">{{pct(r.excess_mae)}}</td><td class="af-number">{{pct(r.volatility_mae)}}</td><td class="af-number">{{pct(r.drawdown_mae)}}</td><td class="af-number">{{pct(r.coverage)}}</td>
   <td>{{r.valid_count??'—'}} / {{r.count}}</td><td>{{r.dates??'—'}}</td><td>{{!r.count?'无到期样本':r.sufficient?'达到最低数量':'证据不足'}}</td>
  </tr></tbody></table></div>
 </template>
</section>
</template>
<style scoped>
.kpi-spark{height:22px;width:100%;color:#66bdff}
.fold-review summary b{margin-left:8px}
.fold-review .scroll{margin-top:8px}
.quality-options,.quality-meta{display:flex;gap:8px 16px;flex-wrap:wrap;color:var(--muted);font-size:13px;margin:12px 0}
.quality-options label{display:flex;align-items:center;gap:8px;max-width:100%}
.quality-options select{min-width:0}
.quality-split{display:grid;grid-template-columns:minmax(0,2fr) minmax(265px,1fr);gap:26px;align-items:start}
.quality-health{position:static;width:auto;height:auto;min-width:0;background:transparent;padding:14px 0;display:block}
.quality-health dl{display:grid;grid-template-columns:1fr auto;font-size:14px;gap:12px}
.quality-health dd{margin:0;font-variant-numeric:tabular-nums;color:var(--text)}
.quality-health dt{color:var(--muted)}
@media(max-width:1160px){.quality-split{grid-template-columns:minmax(0,1fr)}}
</style>
