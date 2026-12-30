<script setup lang="ts">
import {onMounted, ref} from "vue"
import {onKpi} from './workspaceActivity'
import type { Api } from "./research"
import Grid from "./ProfitTable.vue"

type Row=Record<string,any>
import {issueText} from './dataNav'
const props=defineProps<{api:Api;editable:boolean;controlPanel?:boolean}>()
const data=ref<Row>(),purpose=ref("factor"),error=ref(""),busy=ref(false)
const labels:Record<string,string>={
 factor:"因子研究",training:"模型训练",backtest:"历史回测",validation:"盈利验证",paper:"模拟交易",risk:"风险控制",
 completeness:"完整",accuracy:"准确",consistency:"一致",timeliness:"及时",continuity:"连续",authorization:"授权",traceability:"溯源",version:"版本",
 free:"免费",automated:"自动采集",local:"本机存储",retention:"长期留存",external_ai:"外部 AI",commercial:"商用",redistribution:"再分发",
 macro:"宏观",bars:"历史行情",actions:"公司行动与停牌",securities:"证券主档",environment:"市场环境",volume:"市场成交",realtime:"实时行情",news:"资讯",fundamentals:"财务",
 audit:"质量巡检",profit:"盈利验证",simulation:"模拟交易",development:"待开发处理",integrity:"完整性检查",independent_review_requested:"已提交独立复核",independent_blocked:"独立复核未通过",restored:"分区已恢复",revalidation:"下游复验"
}
const label=(key:string)=>labels[key]||key
const fmt=(v:number)=>v.toLocaleString("zh-CN")
const uses=["free","automated","local","retention","factor","training","backtest","validation","risk","paper","commercial","external_ai","redistribution"]
const why=(r:Row)=>r.evidence.field||r.evidence.task||r.evidence.stream||r.evidence.kind||r.target
async function load(audit=false){
 if(audit&&(!props.editable||!props.controlPanel||busy.value))return
 busy.value=true;error.value=""
 try{
   if(audit)await props.api("center/audit",{method:"POST"})
   data.value=await props.api<Row>("center/governance?purpose="+purpose.value)
 }catch(e){data.value=undefined;error.value=String(e)}
 finally{busy.value=false}
}
onMounted(()=>load())
onKpi(['data'],()=>{if(!busy.value)return load()})
</script>
<template>
<section class="checks" data-testid="center-governance">
 <div class="row">
  <label>业务用途 <select v-model="purpose" :disabled="busy" @change="load()">
   <option v-for="key in ['factor','training','backtest','validation','paper','risk']" :key="key" :value="key">{{label(key)}}</option>
  </select></label>
  <button :disabled="busy" @click="load()">刷新核验</button>
  <button v-if="editable&&controlPanel" :disabled="busy" @click="load(true)">巡检分区并同步需求</button>
  <a v-else-if="editable" class="link" href="#/runtime?tab=collect&operation=audit">控制面板 · 分区巡检</a>
  <small v-if="busy">正在核验…</small>
 </div>
 <p v-if="error" role="alert">{{error}}</p>
 <template v-if="data">
  <h3>{{label(purpose)}}准入 · 最低 {{data.purposes[purpose]}} 分</h3>
  <p>分项缺少证据时显示「—」并按零分计算。身份、时点、冲突或授权存在问题时禁止使用。独立复核另行判定。</p>
  <Grid :headers="['数据分区','记录数','评级','总分','准入','限制原因',...Object.keys(data.weights).map(k=>label(k)+' / '+data!.weights[k]),'版本']"
   :rows="data.scores.map((r:Row)=>[r.stream,fmt(r.rows),r.grade,r.score,r.admitted?'满足分区门槛':'禁止',r.veto.join(' · ')||(r.admitted?'—':'分数不足'),...Object.keys(data!.weights).map(k=>r.points[k]),r.id])"/>
  <h3>历史指数成分覆盖 · 非全市场</h3>
  <Grid :headers="['回溯','起始日','完整交易日','应有交易日','无成分证据天数','完整行情条数','应有条数（已知）','最近完整交易日']"
   :rows="data.windows.map((r:Row)=>[r.years+' 年',r.first,fmt(r.complete),fmt(r.days),r.unknown_days,fmt(r.observed),fmt(r.expected),r.last_complete])"/>
  <h3>来源与权限</h3>
  <p>「未确认」包括缺少权限凭证、过期和明确受限。接口密钥只用于连接。候选来源仍须核实字段和实际覆盖。</p>
  <Grid :headers="['来源','覆盖方向','采集配置','成功任务','异常任务','最近检查',...uses.map(label),'凭证','到期日']"
   :rows="data.sources.map((r:Row)=>[r.provider,r.assets.map(label).join(' · '),r.ready?'就绪':'受限',r.health?.succeeded,r.health?.failed,r.health?.last_check?.slice(0,10),...uses.map(k=>r.uses[k]?'允许':'未确认'),r.evidence||'—',r.expires?.slice(0,10)])"/>
  <h3>待处理数据需求</h3>
  <div class="row"><strong v-for="r in data.counts" :key="[r.origin,r.priority,r.state].join('/')">P{{r.priority}} {{label(r.origin)}} · {{r.state==='blocked'?'来源受限':'待核验'}} {{r.n}}</strong></div>
  <Grid :headers="['优先级','来源','用途','数据类别','字段或问题','候选来源','关联记录']"
   :rows="data.demands.map((r:Row)=>['P'+r.priority,label(r.origin),label(r.purpose),label(r.asset),why(r),r.evidence.candidates.join(' · ')||'受限',r.target])"/>
  <h3>巡检与独立复核队列</h3>
  <Grid :headers="['记录时间','类型','关联版本或任务','证据']" :rows="data.events.map((r:Row)=>[new Date(r.stamp).toLocaleString('zh-CN'),label(r.kind),r.reference,issueText(r.evidence.reason||r.evidence.message)||r.evidence.stream||r.evidence.sha||'—'])"/>
 </template>
</section>
</template>
<style scoped>
.checks{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;gap:12px}
.checks h3,.checks p{margin:0}
.checks :deep(.scroll){max-height:350px;overflow:auto}
</style>
