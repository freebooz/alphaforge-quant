<script setup lang="ts">
import { ref, watch } from 'vue'
import { type Api, type Evidence, type Refusal, type Report, pct, pp, money } from './research'
import TradeTrace from './TradeTrace.vue'
type TrialSummary={family:string;attempts:number;legacy_jobs:number;budget:number;states:Record<string,number>}
type Review={qualified:number;required:number;sealed?:boolean;plan?:{first_day:string;last_day:string};reason:string;periods?:number}
const review=ref<Review>()
const titles:Record<string,string>={capacity_half:"容量减半",open_gap_100bp:"开盘价上移 1%",one_session_late:"延迟一交易日"}
const props=defineProps<{api:Api;report?:Report;selected:string}>()
const view=ref(""), evidence=ref<Evidence>(), trials=ref<TrialSummary>(), detail=ref<Refusal>(), error=ref("")
const tabs=[["data","数据与快照"],["training","训练与切分"],["validation","盈利验证"],["risk","风控与账本"]]
function toggle(tab:string){
 view.value=view.value===tab?"":tab;detail.value=undefined
 if(view.value==="validation"||view.value==="training")load()
}
let request=0
async function load(){
  const id=props.report?.run_id, seq=++request
  error.value="";detail.value=undefined;review.value=undefined
  if(!id)evidence.value=undefined
  try {
    const [summary,record]=await Promise.all([props.api<TrialSummary>("research/trials"),id?props.api<Evidence>("evaluations/"+id+"/evidence"):undefined])
    if(seq!==request)return
    trials.value=summary;evidence.value=record
    if(id && view.value==="validation" && props.report?.validation){
      const forward=await props.api<Review>("paper/"+id+"/review")
      if(seq===request)review.value=forward
    }
  }catch(e){if(seq===request)error.value=String(e)}
}
watch(()=>props.report?.run_id,()=>{evidence.value=undefined;load()},{immediate:true})
function download(){
 if(!evidence.value||!props.report)return
 const link=document.createElement("a")
 link.href=URL.createObjectURL(new Blob([evidence.value.report],{type:"text/markdown;charset=utf-8"}))
 link.download="AFQ-"+props.report.run_id+".md"; link.click()
 setTimeout(()=>URL.revokeObjectURL(link.href),2000)
}
</script>
<template>
<div class="top module-nav">
 <div class="row"><button v-for="[id,label] in tabs" :key="id" :aria-pressed="view===id" :class="{plain:view!==id}" @click="toggle(id)">{{label}}</button></div>
 <button v-if="report" class="plain" :disabled="!evidence" @click="download">导出报告</button>
</div>
<p class="alert" v-if="error">{{error}} <button @click="load">重试</button></p>
<p v-if="selected && view!=='data'" class="notice">训练输入已选 {{selected}}。切换输入不会更改已封存的结果。</p>
<slot v-if="view==='data'"/>
<section v-if="view && view!=='data'" class="card" data-testid="validation">
<template v-if="view==='training'">
 <div class="top"><h2>训练与切分</h2><button class="plain" @click="load">刷新登记</button></div>
 <p v-if="trials">研究族 {{trials.family}} · 尝试 {{trials.attempts}} / {{trials.budget}} 次 · 旧协议任务 {{trials.legacy_jobs}} 次。滚动回放仅作研究，超出预算的试验不具备晋升资格。</p>
 <div class="scroll" v-if="evidence"><table><thead><tr><th>模型</th><th>父版本</th><th>训练日期</th><th>验证日期</th><th>概率校准</th><th>样本外日期</th></tr></thead>
 <tbody><tr v-for="m in evidence.models" :key="m.model"><td>{{m.model}}</td><td>{{m.parent||'独立拟合'}}</td>
 <td v-for="key in ['train','valid','calibrate','test']" :key="key">{{m.boundaries[key]?.slice(0,2).join(' 至 ')}}</td></tr></tbody></table></div>
 <template v-if="report?.coverage">
 <p>当日有效成分 {{ report.coverage.eligible_cells.toLocaleString() }} / {{ report.coverage.total_cells.toLocaleString() }}，排除 {{ report.coverage.excluded_cells.toLocaleString() }} 条非成分记录。样本外有效成熟标签 {{report.coverage.mature_oos.toLocaleString()}} 条。</p>
 <p v-for="m in report.models.filter(x=>x.update)" :key="m.model">新增 {{m.update?.recent}} 个成熟决策日，回放 {{m.update?.replay}} 日。最后消费日期 {{m.update?.last_consumed}}。神经网络微调，优化器重置，树模型重训。</p>
 </template>
</template>
<template v-else-if="view==='validation'">
 <h2>成本、风险与模型增益</h2>
 <template v-if="report?.validation">
 <p>计划仓位 {{pct(report.protocol.target_exposure)}}，总敞口上限 {{pct(report.protocol.gross_budget)}}。融合与等权按相同费率重新撮合。</p>
 <div class="scroll"><table><thead><tr><th>成本</th><th>融合收益</th><th>等权收益</th><th>相差（百分点）</th><th>融合拒单</th><th>检验</th></tr></thead>
 <tbody><tr v-for="(g,m) in report.validation.costs" :key="m">
 <td>{{m}} 倍</td><td>{{pct(g.strategies.ensemble.metrics.net_return)}}</td><td>{{pct(g.strategies.equal.metrics.net_return)}}</td>
 <td>{{pp(g.excess)}}</td><td>{{g.strategies.ensemble.metrics.rejects}}</td><td>{{!g.comparable?'冻结或无成交':m==='0'?'仅作对照':g.passed?'通过':'未通过'}}</td></tr></tbody></table></div>
 <p>研究族校正区间 {{pct(report.validation.adjusted_interval.low)}} 至 {{pct(report.validation.adjusted_interval.high)}}，月末成熟决策 {{report.validation.mature_decisions}} 次。</p>
 <div class="facts" v-if="report.validation.execution">
  <span v-for="(scenario,code) in report.validation.execution" :key="code">{{titles[code]}} · 对等权
    <b>{{scenario.comparable?pp(scenario.excess)+" 个百分点":"不可比较"}}</b>
  </span>
 </div>
 <p v-if="report.validation.operational_costs_included">按每年 {{report.validation.annual_cost_usd}} 美元另扣运营费，融合收益 {{pct(report.validation.after_operations_return)}}，相对等权 {{pp(report.validation.after_operations_excess)}} 个百分点。按 252 个交易日折算。</p>
 <p v-else>本次未登记增量运营费，不能据此判断全成本盈利。</p>
 <p>历史模拟 · 全量 {{pct(report.validation.evolution.full)}}，增量 {{pct(report.validation.evolution.incremental)}}，增量相对全量 {{pp(report.validation.evolution.difference)}} 个百分点。无自动晋升。</p>
 <p v-for="reason in report.validation.blockers" :key="reason" class="minus">{{reason}}</p>
 <h3>独立影子终检</h3>
 <p v-if="review">合格交易日 {{review.qualified}} / {{review.required}} · {{review.sealed?"已封存":review.plan?"观察中":"尚未登记窗口"}} · {{review.reason}}</p>
 <p v-if="review?.plan">冻结窗口 {{review.plan.first_day}} 至 {{review.plan.last_day}}，成熟且互不重叠的持有期 {{review.periods??"待核验"}}。</p>
 <small>历史模拟不能代替独立终检。仅使用冻结版本登记后的连续合格影子交易日。</small>
 </template>
 <p v-else>此实验尚无新版对称成本报告。请使用新版训练，旧实验保留原有结论。</p>
</template>
<template v-else-if="evidence && report">
<h2>历史模拟期末账本</h2>
<p>现金 {{money(evidence.cash)}} 美元 · {{evidence.ledger_ok?"账本一致":"需核对"}}。持续账户另见计划与信号。</p>
<div class="row"><b v-for="(q,k) in evidence.positions" :key="k">{{k}}　{{q}} 股</b></div>
<h3>滚动回测拒单 · {{evidence.rejected.length}} 笔</h3>
<div v-for="(r,i) in evidence.rejected" :key="i" class="row rejected">
<span>{{r.day}}　{{r.symbol||'组合'}}　{{r.reason}}</span><button class="plain" @click="detail=r">查看输入</button></div>
<TradeTrace v-if="detail" :rid="report.run_id" :api="api" :fallback="evidence.instruments[0]" :event="detail" @close="detail=undefined"/>
</template>
<p v-else>暂无可用实验结果。</p>
</section>
</template>
<style scoped>
.module-nav{margin-bottom:18px;gap:10px}.module-nav .row{gap:8px}.rejected{padding:8px 0;border-top:1px solid #e7ebed;justify-content:space-between}.card{overflow-wrap:anywhere}
</style>
