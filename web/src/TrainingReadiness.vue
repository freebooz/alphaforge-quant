<script setup lang="ts">
import {useMarket} from './marketContext'
const roomMarket=useMarket()
import {onKpi,useActivity} from "./workspaceActivity"
import {onBeforeUnmount,onMounted,ref,computed} from "vue"
import {type Api,when} from "./research"
import type {Backlog} from './modelMetrics'
import MarketBacklog from './MarketBacklog.vue'
import Grid from "./ProfitTable.vue"
type Check={legacy_restriction?:string|null;sample?:{through:string;first_test:string;missing:number;labeled:number;positive:number|null};snapshot:string;end?:string;symbols?:number;days?:number;ready:boolean;reasons:string[]}
type Result={backlog?:Backlog|null;input_restrictions?:Record<string,string|null>;disk_mb:number|null;gpu?:string;gpu_free_mb?:number;memory_mb?:number;budget_left:number;factors:number;version:string;as_of:string;ready:boolean;blockers:string[];snapshots:Check[];missing:boolean;next_day?:string;enabled:boolean;automatic_blockers:string[]}
const props=defineProps<{api:Api;selected?:string;source?:'archive'|'lean';v5?:boolean}>()
const state=ref<Result & {evidence?:string[]}>(),error=ref(""),busy=ref(false)
const eligible=computed(()=>state.value?.snapshots.filter(s=>s.ready).length)
const {snapshot,status}=useActivity()
const resources=computed(()=>{
 const s=snapshot.value
 if(!s||status.value!=="已连接")return null
 const d=s.resources
 const valid=d.collector==="rust"&&d.time!=null&&Date.parse(s.observed)/1000-d.time<=90
 return {gpu:valid?d.gpu_name:null,vram:valid?d.gpu_free_mb:null,memory:valid?d.memory_free_mb:null,
   disk:d.free_bytes==null?null:Math.floor(d.free_bytes/1048576)}
})
let pending=false, disposed=false, controller:AbortController|undefined
async function refresh(){
 if(busy.value){pending=true;return}
 pending=false
 busy.value=true
 error.value=""
 controller=new AbortController()
 const timeout=window.setTimeout(()=>controller?.abort(),60000)
 try{state.value=await props.api<Result>("model-center/readiness",{signal:controller.signal})}
 catch{state.value=undefined;error.value="训练条件无法核验，请重试"}
 finally{
   window.clearTimeout(timeout)
   busy.value=false
   if(pending&&!disposed&&!document.hidden)void refresh()
 }
}
onMounted(refresh)
onBeforeUnmount(()=>{disposed=true;controller?.abort()})
const restriction=computed(()=>{
 const r=state.value
 if(!r)return error.value||'正在核验训练输入'
 if(props.selected){
  const item=r.snapshots.find(s=>s.snapshot===props.selected)
  if(!item)return '所选快照无法核验，请重新选择'
  if(props.v5&&!item.ready)return item.reasons.join(' · ')||'当前快照不满足 V5 训练条件'
  if(!props.v5&&(item.days??0)<1437)return '兼容训练至少需要 1437 个交易日'
  if(!props.v5)return item.legacy_restriction===undefined?'当前快照授权待核验':item.legacy_restriction||''
 }else if(props.source){
  const reason=r.input_restrictions?.[props.source+(props.v5?'_v5':'_legacy')]
  if(reason===undefined)return '当前来源授权待核验'
  if(reason)return reason
 }
 return ''
})
defineExpose({refresh,restriction})
onKpi(['model_readiness'],refresh)
</script>
<template>
<section aria-label="训练就绪检查">
 <p role="status" v-if="!state&&busy">正在检查训练条件…</p>
 <p role="status" v-if="status==='重连中'">消息连接中断，以下为上次就绪检查结果。</p>
 <p role="alert" v-if="error">{{error}} <button class="link" @click="refresh">重试</button></p>
 <template v-if="state">
  <details class="readiness">
   <summary><span class="check-line">
    <b v-if="source" :data-emphasis="restriction?'critical':'info'">{{restriction?'所选输入受限':'所选输入预检通过'}}</b>
    <b v-else :data-emphasis="state.ready?'healthy':'critical'">{{state.ready?'训练条件已满足':'训练条件未满足'}}</b>
    <span>V5 可用快照 {{eligible}} / {{state.snapshots.length}}</span>
    <span v-if="state.blockers.length">{{state.blockers[0]}}{{state.blockers.length>1?' 等 '+state.blockers.length+' 项':''}}</span>
    <span class="check-link">检查详情</span>
   </span></summary>
   <div class="check-line">
    <strong>V5 训练就绪检查</strong><small>{{when(state.as_of)}}</small>
    <a href="#/data-center">数据管理中心</a>
    <button class="link" :disabled="busy" @click="refresh">{{busy?'检查中…':'重新检查'}}</button>
   </div>
   <p v-if="state.blockers.length">阻塞原因 · {{state.blockers.join(' · ')}}</p>
   <p v-for="line in state.evidence" :key="line">{{line}}</p>
   <p>{{state.version}} · 核对 {{state.factors}} 个因子绑定 · 剩余研究预算 {{state.budget_left}} 次 · {{resources?.gpu||'GPU 待核验'}} · 可用显存 {{resources?.vram??'—'}} MiB · 可用内存 {{resources?.memory??'—'}} MiB · 可用磁盘 {{resources?.disk??'—'}} MiB</p>
   <Grid :headers="['快照','截止日','证券数','交易日','预检','阻塞原因']" :rows="state.snapshots.map(s=>[s.snapshot,s.end??'—',s.symbols??'—',s.days??'—',s.ready?'通过':'受限',s.reasons.join('、')||'—'])"/>
   <p v-for="r in state.snapshots.filter(s=>s.sample)" :key="r.snapshot">{{r.snapshot}} · 训练前缀截至 {{r.sample?.through}} · 首折测试 {{r.sample?.first_test}} · 特征缺失 {{r.sample?.missing}} · 20 日成熟标签 {{r.sample?.labeled}} · 正收益占比 {{r.sample?.positive==null?'—':(r.sample.positive*100).toFixed(2)+'%'}}</p>
   <p>至少 2,100 个交易日，含 {{roomMarket.benchmark}} 和历史成分。先检查父链授权，再核验摘要、日历、量价和公司行为。提交时另行核验训练参数，样本外验证与模型准入独立执行。</p>
   <p><a href="#/snapshots">选择数据快照</a> · <a href="#/sources">查看采集任务</a> · <a href="#/factors">检查因子版本</a></p>
   <MarketBacklog v-if="state.enabled&&state.backlog" :plan="state.backlog"/>
   <p v-if="state.enabled&&state.automatic_blockers.length">自动计划 · {{state.automatic_blockers.join('、')}}</p>
  </details>
 </template>
</section>
</template>
<style scoped>
.readiness{margin:8px 0 12px;background:#789bce0e;border-radius:6px;padding:8px 12px}
.readiness summary{display:flex;align-items:baseline;cursor:pointer}
.readiness summary::before{content:"▸";margin-right:8px}
.readiness[open] summary::before{content:"▾"}
.readiness[open] summary{margin-bottom:12px}
.check-line{display:flex;align-items:center;gap:4px 16px;flex:1;flex-wrap:wrap;font-size:13px}
.check-link{color:var(--dq-text-link);margin-left:auto}
@media(max-width:640px){.check-line{gap:3px 10px}.check-link{margin-left:0}.readiness{padding:7px 8px}}
</style>
